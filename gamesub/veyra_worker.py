"""GameSub VASR sidecar: legacy mono or negotiated native multichannel PCM."""

from collections import deque
from enum import IntEnum
import json
import os
import struct
import sys
import threading
import time

from .config import Config

try:
    import numpy as np
    from .fingerprint import Library, resample_audio
    from .live import Display, Engine
    from .web import Server
except Exception as _heavy_import_error:  # 原生精简包不带 numpy/scipy，纯探针模式用不到
    np = Library = resample_audio = Display = Engine = Server = None


class FrameType(IntEnum):
    CONFIG = 1
    RESET = 2
    AUDIO = 3
    QUIT = 4
    GAP = 5


HEADER = struct.Struct('<IIQqII')
MAGIC = 0x52534156
PROTOCOL_VERSION = 1
AUDIO_PROTOCOL_VERSION = 2
MAX_PAYLOAD = 16384
RATE = 16000
MAX_AUDIO_AGE_US = 500_000
# Tap-only capture can schedule PCM up to 1500 ms ahead (CaptureAudioSession's
# automatic compensation). Keep that audio plus headroom; still match only
# windows whose scheduled playback time has passed.
MAX_FUTURE_US = 2_000_000
GAP_US = 120_000
OBS_HOST = '127.0.0.1'
OBS_PORT_ENV = 'GAMESUB_OBS_PORT'
OBS_DEFAULT_PORT = 8765


class ProtocolError(ValueError):
    pass


def _read_exact(fd, size, *, eof=False):
    # The reader is allowed to be blocked when the recognition thread fails.
    # An unbuffered OS read does not leave a Python buffered I/O lock held.
    data = bytearray()
    while len(data) < size:
        chunk = os.read(fd, size-len(data))
        if not chunk:
            if eof and not data:
                return None
            raise ProtocolError('truncated VASR frame')
        data.extend(chunk)
    return data


def _read_frame(fd):
    raw = _read_exact(fd, HEADER.size, eof=True)
    if raw is None:
        return None
    magic, kind, epoch, playout_us, size, reserved = HEADER.unpack(raw)
    if magic != MAGIC or reserved or size > MAX_PAYLOAD:
        raise ProtocolError('invalid VASR header')
    try:
        kind = FrameType(kind)
    except ValueError as exc:
        raise ProtocolError('unknown VASR frame type') from exc
    if kind == FrameType.AUDIO:
        if not size or size % 4:
            raise ProtocolError('Audio requires whole float32 PCM samples')
    elif kind != FrameType.CONFIG and size:
        raise ProtocolError(f'{kind.name} must not carry a payload')
    return kind, epoch, playout_us, _read_exact(fd, size)


def _clock_us():
    # On Windows CPython 3.12's perf_counter uses QPC, like the WASAPI tap.
    # monotonic instead uses GetTickCount64 and must not be used for these PTS.
    clock = time.perf_counter_ns if sys.platform == 'win32' else time.monotonic_ns
    return clock()//1000


def _write(event, **fields):
    print(json.dumps(dict(event=event, **fields), allow_nan=False, separators=(',', ':')), flush=True)


def _police_reading_us(source, translation):
    # One current caption, no queue. Allow measured two-line pages to be read;
    # new confirmed speech preempts this hold, and RESET/GAP clear it.
    return round(min(60., max(4., 2.5+len((translation or source).strip())/4))*1_000_000)


class _ObsView:
    """Read-only browser snapshot of the caption accepted for the Veyra pipe."""

    def __init__(self):
        self.lock = threading.Lock()
        self.state = self.empty()
        self.until = None
        self.size, self.position = 1, 0
        self.radio_label = '电台:\u00a0'
        self.podcast_label = '播客:\u00a0'

    @staticmethod
    def empty(state='SEARCHING'):
        return dict(state=state, audio_id=None, source_text='', translated_text='', source_kind='', is_radio=False)

    def publish(self, source, translation, audio_id, offset_ms, fields):
        with self.lock:
            self.until = fields.get('valid_until_us')
            self.state = self.empty(fields.get('state', 'SEARCHING'))
            self.state['subtitle_offset_ms'] = offset_ms
            if self.until is not None and (source or translation):
                kind = fields.get('source_kind', '')
                self.state.update(audio_id=audio_id, source_text=source, translated_text=translation,
                                  source_kind=kind, is_radio=kind=='radio',
                                  cue_start_seconds=fields.get('cue_start_seconds'),
                                  cue_end_seconds=fields.get('cue_end_seconds'), speaker=fields.get('speaker'))
                if 'channels' in fields:
                    self.state['channels'] = fields['channels']

    def clear(self):
        with self.lock:
            self.until = None
            self.state = self.empty()

    def set_appearance(self, size, position, radio_label=None, podcast_label=None):
        with self.lock:
            if size is not None:
                self.size = size
            if position is not None:
                self.position = position
            if radio_label is not None:
                self.radio_label = radio_label
            if podcast_label is not None:
                self.podcast_label = podcast_label

    def snapshot(self):
        with self.lock:
            expired = self.until is not None and _clock_us() >= self.until
            return dict(self.empty('LOST') if expired else self.state,
                        caption_size=self.size, caption_position=self.position, caption_top=self.position==1,
                        radio_label=self.radio_label, podcast_label=self.podcast_label)


def _start_obs(view):
    try:
        port = int(os.environ.get(OBS_PORT_ENV, OBS_DEFAULT_PORT))
        if not 0 <= port <= 65535:
            raise ValueError
    except ValueError:
        print(f'GameSub OBS disabled: {OBS_PORT_ENV} must be 0–65535.', file=sys.stderr, flush=True)
        return None
    if port == 0:
        return None
    try:
        return Server(view, OBS_HOST, port)
    except (OSError, RuntimeError) as exc:
        print(f'GameSub OBS disabled: could not bind {OBS_HOST}:{port}: {exc}', file=sys.stderr, flush=True)
        return None


class _Stream:
    """Receive/credit audio independently of fingerprint and SQLite work."""

    def __init__(self, cfg, obs=None):
        self.cv = threading.Condition()
        self.obs = obs
        self.epoch = None
        self.generation = 0
        self.offset_ms = 0
        self.npc_mode = 'precision'
        self.npc_mode_revision = 0
        self.closed = False
        self.error = None
        self.blocks = deque()
        self.frames = 0
        self.last_end_us = None
        self.previous_caption = None
        self.previous_music = None
        self.previous_police = None
        self.presented_cue = None  # (timeline and cue identity, scheduled end in µs)
        self.presented_police = None
        self.rate, self.audio_channels, self.channel_mask = RATE, 1, 4
        self.audio_protocol = PROTOCOL_VERSION
        self.configure_window(cfg)

    def configure_window(self, cfg):
        self.cfg = cfg
        self.warmup = round(cfg.warmup*self.rate)
        self.interval = max(1, round(cfg.interval*self.rate))
        self.width = round(cfg.window*self.rate)
        self.retained = self.width + MAX_FUTURE_US*self.rate//1_000_000

    def _music(self, music, reason='update'):
        if music is None and self.previous_music is None:
            return
        from .music import presentation_key
        key = (self.epoch, self.offset_ms, self.npc_mode, self.npc_mode_revision, presentation_key(music))
        if key == self.previous_music:
            return
        self.previous_music = key
        _write('music', epoch=self.epoch, offset_ms=self.offset_ms, npc_mode=self.npc_mode,
               npc_mode_revision=self.npc_mode_revision, music=music, reason=reason)

    def _police(self, status, reason='update'):
        key=(self.epoch,self.offset_ms,self.npc_mode,self.npc_mode_revision,
             json.dumps(status,sort_keys=True,separators=(',',':')))
        if status is None and self.previous_police is None:
            return
        if key==self.previous_police:
            return
        self.previous_police=key
        _write('police',epoch=self.epoch,offset_ms=self.offset_ms,npc_mode=self.npc_mode,
               npc_mode_revision=self.npc_mode_revision,status=status,reason=reason)

    def _caption(self, *, reason, source='', translation='', audio_id='', **fields):
        valid_until = fields.get('valid_until_us')
        if not (source or translation):
            audio_id = ''
        key = (self.epoch, self.offset_ms, self.npc_mode, self.npc_mode_revision, source, translation, audio_id, valid_until,
               fields.get('cue_start_seconds'), fields.get('source_kind'), reason == 'lost',
               fields.get('presentation_id'), tuple((c.get('channel'),c.get('presentation_id'),c.get('valid_until_us'))
                   for c in fields.get('channels', [])))
        if key == self.previous_caption and reason in ('update', 'lost'):
            return
        self.previous_caption = key
        if self.obs is not None:
            self.obs.publish(source, translation, audio_id, self.offset_ms, fields)
        _write('caption', epoch=self.epoch, offset_ms=self.offset_ms, npc_mode=self.npc_mode, npc_mode_revision=self.npc_mode_revision, source=source,
               translation=translation, audio_id=audio_id, reason=reason, **fields)

    def _clear(self, reason):
        self.generation += 1
        self.blocks.clear()
        self.frames = 0
        self.last_end_us = None
        self.presented_cue = None
        self.presented_police = None
        if self.epoch is not None:
            self._caption(reason=reason, valid_until_us=None, playout_us=None)
            self._music(None, reason)
            self._police(None, reason)

    def _receive_audio(self, epoch, playout_us, samples):
        if self.epoch is None:
            self.epoch = epoch
        if epoch != self.epoch:
            return
        now = _clock_us()
        if not now-MAX_AUDIO_AGE_US <= playout_us <= now+MAX_FUTURE_US:
            if self.last_end_us is not None:
                self._clear('stale_pcm')
            return
        if self.last_end_us is not None and (playout_us < self.last_end_us-GAP_US
                                              or playout_us > self.last_end_us+GAP_US):
            self._clear('gap')
        end_us = playout_us + len(samples)*1_000_000//self.rate
        if self.last_end_us is not None and end_us <= self.last_end_us:
            self._clear('gap')
        self.last_end_us = end_us
        self.frames += len(samples)
        self.blocks.append((end_us, self.frames, samples))
        while self.blocks and self.frames-self.blocks[0][1] >= self.retained:
            self.blocks.popleft()

    def _accept(self, kind, epoch, playout_us, payload):
        if kind == FrameType.CONFIG:
            if self.epoch is not None and epoch != self.epoch:
                return
            try:
                settings = json.loads(payload) if payload else {}
            except (UnicodeError, ValueError) as exc:
                raise ProtocolError('invalid Config JSON') from exc
            if not isinstance(settings, dict):
                raise ProtocolError('Config must be an object')
            protocol = settings.get('protocol', self.audio_protocol)
            if type(protocol) is not int or protocol not in (PROTOCOL_VERSION, AUDIO_PROTOCOL_VERSION):
                raise ProtocolError(f'unsupported audio protocol: {protocol!r}')
            rate, channels, mask = RATE, 1, 4
            if protocol == AUDIO_PROTOCOL_VERSION:
                current = self.audio_protocol == AUDIO_PROTOCOL_VERSION
                rate = settings.get('sample_rate', self.rate if current else None)
                channels = settings.get('channels', self.audio_channels if current else None)
                mask = settings.get('channel_mask', self.channel_mask if current else None)
                fmt = settings.get('sample_format', 'f32le' if current else None)
                if (type(rate) is not int or not 6000 <= rate <= 192000
                        or type(channels) is not int or not 1 <= channels <= 8
                        or type(mask) is not int or mask <= 0 or mask & ~0x3ffff
                        or mask.bit_count() != channels or fmt != 'f32le'):
                    raise ProtocolError('unsupported audio protocol 2 PCM format')
            offset = settings.get('offset_ms', self.offset_ms)
            if type(offset) is not int or not -5000 <= offset <= 5000:
                raise ProtocolError('Config offset_ms must be an integer from -5000 to 5000')
            mode = settings.get('npc_mode', self.npc_mode)
            if mode not in ('precision', 'completion'):
                raise ProtocolError('Config npc_mode must be precision or completion')
            revision = settings.get('npc_mode_revision', self.npc_mode_revision+int(mode != self.npc_mode))
            if type(revision) is not int or not 0 <= revision < 2**63:
                raise ProtocolError('Config npc_mode_revision must be a nonnegative integer')
            if revision < self.npc_mode_revision:
                return
            size, position = settings.get('caption_size'), settings.get('caption_position')
            if ('caption_size' in settings and (type(size) is not int or not 0 <= size <= 2)
                    or 'caption_position' in settings and (type(position) is not int or not 0 <= position <= 2)):
                raise ProtocolError('invalid caption size or position')
            radio_label = settings.get('radio_label')
            podcast_label = settings.get('podcast_label')
            if (('radio_label' in settings and not isinstance(radio_label, str))
                    or ('podcast_label' in settings and not isinstance(podcast_label, str))):
                raise ProtocolError('Config source labels must be strings')
            if self.obs is not None and (size is not None or position is not None
                                         or radio_label is not None or podcast_label is not None):
                self.obs.set_appearance(size, position, radio_label, podcast_label)
            if self.offset_ms != offset:
                self.presented_cue = None
                self.presented_police = None
                if self.obs is not None:
                    self.obs.clear()
            if mode != self.npc_mode or revision != self.npc_mode_revision:
                self.npc_mode = mode
                self.npc_mode_revision = revision
                self.previous_caption = None
                if self.obs is not None:
                    self.obs.clear()
            if (rate, channels, mask) != (self.rate, self.audio_channels, self.channel_mask):
                self._clear('audio_format')
                self.rate, self.audio_channels, self.channel_mask = rate, channels, mask
                self.configure_window(self.cfg)
            self.audio_protocol = protocol
            self.offset_ms = offset
            self.epoch = epoch
        elif kind == FrameType.RESET:
            if self.epoch is None or epoch >= self.epoch:
                self.epoch = epoch
                self._clear('reset')
        elif kind == FrameType.GAP:
            if epoch == self.epoch:
                self._clear('gap')
        elif kind == FrameType.AUDIO:
            if self.epoch is not None and epoch != self.epoch:
                _write('credit', bytes=len(payload))
                return
            if len(payload) % (4*self.audio_channels):
                raise ProtocolError('Audio requires whole interleaved PCM frames')
            samples = np.frombuffer(payload, dtype='<f4')
            if not np.isfinite(samples).all():
                raise ProtocolError('Audio contains nonfinite PCM')
            if self.audio_channels > 1:
                samples = samples.reshape(-1, self.audio_channels)
            self._receive_audio(epoch, playout_us, samples)
            # Refund each consumed Audio payload regardless of whether it is
            # from the current epoch. Recognition does not hold this credit.
            _write('credit', bytes=len(payload))

    def read(self, fd):
        reason = 'eof'
        error = None
        try:
            while (frame := _read_frame(fd)) is not None:
                if frame[0] == FrameType.QUIT:
                    reason = 'quit'
                    break
                with self.cv:
                    self._accept(*frame)
                    self.cv.notify()
        except (OSError, ProtocolError) as exc:
            reason, error = 'error', exc
        finally:
            with self.cv:
                self.closed, self.error = True, error
                try:
                    self._clear(reason)
                finally:
                    self.cv.notify()

    def window(self, now_us, consumed):
        """Capture the newest complete window scheduled to have played."""
        parts = []
        end_us = count = size = 0
        selected = False
        for block_end, block_count, samples in reversed(self.blocks):
            if not selected:
                # The Veyra timestamp already includes its audio-sync compensation.
                # Do not lock/publish a window before its scheduled playout.
                if block_end > now_us:
                    continue
                count = block_count
                if self.audio_protocol == AUDIO_PROTOCOL_VERSION:
                    # A slow query may skip a grid point, but must never move
                    # every later STFT window according to its completion time.
                    count -= count % self.interval
                if count < self.warmup or count-consumed < self.interval:
                    return None
                selected = True
            trim = max(0, block_count-count)
            if trim >= len(samples):
                continue
            stop = len(samples)-trim
            if not parts:
                end_us = block_end-trim*1_000_000//self.rate
                if now_us-end_us > MAX_AUDIO_AGE_US:
                    return None
            parts.append(samples[max(0, stop-(self.width-size)):stop])
            size += len(parts[-1])
            if size >= self.width:
                break
        return (parts, end_us, count) if size >= self.warmup else None

    def publish(self, display, now_us):
        if self.epoch is None:
            return
        now = now_us/1_000_000
        # The receiver updates this value under cv. Apply it on the publisher
        # thread so cue selection and expiry always use the same setting.
        display.offset = self.offset_ms/1000
        snapshot = display.snapshot(now)
        self._music(snapshot.get('music'))
        self._police(snapshot.get('police_status'))
        if 'captions' in snapshot:
            captions = snapshot['captions']
            for _c in captions:
                if _c.get('source_kind') == 'police' or _c.get('channel') == 'police':
                    _n = getattr(self, '_pub_log', 0)
                    if _n < 60:
                        self._pub_log = _n+1
                        print('[pub] audio=%s role=%s spk=%s src=%s' % (_c.get('audio_id'), _c.get('speaker_role'),
                              _c.get('speaker'), (_c.get('source_text') or '')[:60]), file=sys.stderr, flush=True)
            self._caption(reason='update', source=snapshot['source_text'], translation=snapshot['translated_text'],
                          audio_id=snapshot['audio_id'], state=snapshot['state'],
                          valid_until_us=snapshot['valid_until_us'],
                          playout_us=round(max((c['capture_timestamp'] for c in captions), default=now)*1e6),
                          source_kind=captions[0].get('source_kind', captions[0]['channel']) if len(captions)==1 else 'mixed',
                          channels=captions)
            return
        line = display.line
        if (not (snapshot['source_text'] or snapshot['translated_text'])
                and getattr(display, 'source_kind', '') == 'police'
                and line.state == 'LOCKED' and line.match is not None
                and 0 <= now-line.match.capture_timestamp <= MAX_AUDIO_AGE_US/1e6):
            # A short source may first lock at its final sample. Select its
            # last cue for reading without changing the actual match/PTS.
            terminal = display.duration
            if display.cues:
                # The stored cue ends at the source rate; the track duration
                # may round up by one sample at the fingerprint rate.
                last_end = display.cues[-1][1]
                if 0 <= terminal-last_end <= 1/self.cfg.rate:
                    terminal = last_end
            cue_time = min(line.match.capture_timestamp,
                           line.stamp + terminal-line.pos-1e-6)
            snapshot = display.snapshot(cue_time)
        cue = ((line.revision, line.audio_id, snapshot['cue_start_seconds'], snapshot['cue_end_seconds'])
               if snapshot['source_text'] or snapshot['translated_text'] else None)
        if cue is None and snapshot['source_kind'] == 'police':
            # 警用轨道认出来了却没有字幕文本：要么这条录音在字幕库里没有条目，
            # 要么 cue 还没落定。记一条，方便区分「没认出来」和「有词没字」。
            miss = getattr(self, '_cue_missing', None)
            if miss is None:
                miss = self._cue_missing = set()
            key = (line.audio_id, getattr(line, 'revision', 0))
            if key not in miss and len(miss) < 40:
                miss.add(key)
                print('[caps] police cue missing audio=%s state=%s' % (line.audio_id, line.state),
                      file=sys.stderr, flush=True)
        old_cue, old_end = self.presented_cue or (None, 0)
        if self.presented_police is not None and now_us < old_end and (cue is None or cue == old_cue):
            self._caption(reason='update', **self.presented_police)
            return
        if now_us < old_end and cue != old_cue and self.presented_police is None:
            # 警情播报是抢话的：上一句（路人 / 电台 / NPC）还挂着的时候，
            # 空中支援和调度中心这种对话一句接一句，新句会被整条丢掉。
            # 屏幕上不能同时挂两句，但可以换成新句，而不是把它吞掉。
            if snapshot['source_kind'] == 'police':
                logged = getattr(self, '_preempt_logged', 0)
                if logged < 30:
                    self._preempt_logged = logged + 1
                    print('[caps] police preempt old_cue=%s' % (old_cue,), file=sys.stderr, flush=True)
            else:
                # Recognition may lose or switch tracks while a line is on screen.
                # The visible line keeps its own deadline; never queue stale cues.
                return
        if cue is not None and not (cue == old_cue and now_us >= old_end):
            cue_end = line.stamp + snapshot['cue_end_seconds']-line.pos-display.offset
            valid_until = round(cue_end*1_000_000)
            police = snapshot['source_kind'] == 'police'
            if police and cue != old_cue:
                valid_until = max(valid_until, now_us+_police_reading_us(snapshot['source_text'], snapshot['translated_text']))
            if cue == old_cue:
                # A small clock correction must not cut this line short or bring
                # it back after it has ended. A confirmed replay has a new revision.
                valid_until = max(valid_until, old_end)
            if valid_until > now_us:
                self.presented_cue = cue, valid_until
                fields = dict(source=snapshot['source_text'], translation=snapshot['translated_text'],
                              audio_id=snapshot['audio_id'], state=snapshot['state'], valid_until_us=valid_until,
                              playout_us=round(snapshot['capture_timestamp']*1_000_000),
                              offset_seconds=snapshot['offset_seconds'], matched_offset_seconds=snapshot['matched_offset_seconds'],
                              cue_start_seconds=snapshot['cue_start_seconds'], cue_end_seconds=snapshot['cue_end_seconds'],
                              speaker=snapshot['speaker'], confidence=snapshot['confidence'],
                              voice=snapshot.get('voice',''),
                              source_kind=snapshot['source_kind'],
                              speaker_role=snapshot.get('speaker_role','') or (getattr(display,'police_report',None) or {}).get('speaker_role','')
                                  if (getattr(display,'police_report',None) or {}).get('asset_id')==snapshot['audio_id'] else '')
                self.presented_police = dict(fields, presentation_id=json.dumps(cue, separators=(',', ':'))) if police else None
                self._caption(reason='update', **(self.presented_police or fields))
                return
        self.presented_police = None
        reason = 'lost' if snapshot['state'] == 'LOST' else 'update'
        self._caption(reason=reason, state=snapshot['state'], valid_until_us=None, playout_us=None)


def _serve(lib, fd):
    obs = _ObsView()
    server = _start_obs(obs)
    try:
        _serve_stream(lib, fd, obs if server else None)
    finally:
        if server:
            obs.clear()
            server.close()


def _serve_stream(lib, fd, obs):
    cfg = lib.cfg
    display = Display()
    engine = Engine(lib, display)
    stream = _Stream(cfg, obs)
    _write('ready', protocol=PROTOCOL_VERSION, audio_protocols=[PROTOCOL_VERSION, AUDIO_PROTOCOL_VERSION])
    threading.Thread(target=stream.read, args=(fd,), daemon=True).start()
    generation = consumed = 0
    while True:
        with stream.cv:
            if stream.closed:
                if stream.error:
                    raise stream.error
                return
            if generation != stream.generation:
                engine.reset()
                generation, consumed = stream.generation, 0
            now_us = _clock_us()
            window = stream.window(now_us, consumed)
            rate = stream.rate
            channel_mask = stream.channel_mask
            if not window:
                stream.publish(display, now_us)
                stream.cv.wait(timeout=.025)
                continue
        parts, end_us, consumed = window
        lib.audio_channel_mask = channel_mask
        y = resample_audio(np.concatenate(parts[::-1]), rate, cfg.rate)
        engine.step(y, end_us/1_000_000)
        watch = getattr(engine, 'feed_audio', None)
        if watch is not None:
            # 死亡/被捕的音效看门狗：和识别走同一段 PCM，命中就立刻清警情档
            try:
                watch(y, cfg.rate)
            except Exception as exc:
                print('[复位音效] %s: %s' % (type(exc).__name__, exc), file=sys.stderr, flush=True)
        with stream.cv:
            if not stream.closed and generation == stream.generation:
                stream.publish(display, _clock_us())


def _serve_resources(resources, fd, manifest=None, language='zh-Hans', path_issues=None):
    from .multi import MultiEngine
    from .resources import capture_config, load_resources
    obs = _ObsView()
    server = _start_obs(obs)
    engine = MultiEngine(resources)
    def cadence(resources):
        cfg=capture_config(resources)
        broadcast = next((c for c in getattr(engine,'channels',()) if getattr(c,'broadcast',None)), None)
        if broadcast is not None:
            from dataclasses import replace
            cfg=replace(cfg, interval=min(cfg.interval,broadcast.interval), warmup=min(cfg.warmup,broadcast.warmup))
        if getattr(getattr(engine,'provider',None),'fast_scan',False):
            from dataclasses import replace
            # Only the police discovery owner examines the extra ticks.
            # The other channels retain their own independent resource intervals.
            return replace(cfg,interval=min(.125,cfg.interval))
        return cfg
    stream = _Stream(cadence(resources), obs if server else None)
    try:
        _write('ready', protocol=PROTOCOL_VERSION, audio_protocols=[PROTOCOL_VERSION, AUDIO_PROTOCOL_VERSION],
               channels=[r.id for r in resources], npc_modes=['precision', 'completion'],
               reports_resource_status=True)
        probe_tracker = None
        probe_radio = None
        probe_speech = None
        try:
            from .probe_music import ProbeMusic
            from .probe_radio import ProbeRadio
            from .probe_speech import ProbeSpeech
            music_resource = next((r for r in resources if r.id == 'music'), None)
            radio_resource = next((r for r in resources if r.id == 'radio'), None)
            if music_resource is not None:
                probe_tracker = ProbeMusic(music_resource)
            if radio_resource is not None:
                probe_radio = ProbeRadio(radio_resource)
            probe_speech = ProbeSpeech()
        except Exception as exc:
            print(f'[原生探针] 衔接不可用: {type(exc).__name__}: {exc}', file=sys.stderr, flush=True)
        threading.Thread(target=stream.read, args=(fd,), daemon=True).start()
        generation = consumed = 0
        errors = {}
        reported_status = None
        last_check = 0.
        manifest_stamp = manifest.stat().st_mtime_ns if manifest else None
        path_issues = path_issues or []
        while True:
            if manifest and time.monotonic()-last_check >= 1:
                last_check = time.monotonic()
                try:
                    stamp = manifest.stat().st_mtime_ns
                    if stamp != manifest_stamp or path_issues:
                        revised_issues = []
                        revised = load_resources(manifest, language, issues=revised_issues)
                        changed = bool(revised) and revised != [c.resource for c in engine.channels]
                        if changed:
                            engine.reconfigure(revised)
                            with stream.cv:
                                stream.configure_window(cadence(revised))
                        if revised and (changed or stamp != manifest_stamp):
                            _write('resources_reloaded', channels=[r.id for r in revised])
                        manifest_stamp = stamp
                        path_issues = revised_issues
                except (OSError, ValueError, KeyError, TypeError, RuntimeError) as exc:
                    issue = dict(channel='manifest', message=str(exc))
                    if path_issues != [issue]:
                        _write('resource_error', **issue)
                    path_issues = [issue]
            with stream.cv:
                if stream.closed:
                    if stream.error:
                        raise stream.error
                    return
                if (engine.npc_mode, engine.npc_mode_revision) != (stream.npc_mode, stream.npc_mode_revision):
                    engine.set_npc_mode(stream.npc_mode, stream.npc_mode_revision)
                if generation != stream.generation:
                    engine.reset()
                    generation, consumed = stream.generation, 0
                now_us = _clock_us()
                if probe_tracker is not None:
                    try:
                        engine.probe_music = probe_tracker.snapshot(now_us)
                    except Exception:
                        engine.probe_music = None
                if engine.probe_music is None and probe_radio is not None:
                    try:
                        engine.probe_caption = probe_radio.caption(now_us)
                    except Exception:
                        engine.probe_caption = None
                else:
                    engine.probe_caption = None
                engine.probe_captions = []
                if probe_speech is not None:
                    try:
                        cap = probe_speech.caption(now_us)
                        if cap is not None:
                            engine.probe_captions = [cap]
                    except Exception:
                        engine.probe_captions = []
                window = stream.window(now_us, consumed)
                if window:
                    parts, end_us, consumed = window
                    engine.submit(np.concatenate(parts[::-1]), stream.rate, end_us/1e6, stream.channel_mask,
                                  sample_end=consumed)
                stream.publish(engine, now_us)
                channel_issues = []
                loaded = loading = 0
                for channel in engine.channels:
                    opened = channel.ready.is_set()
                    issue = channel.error
                    if issue:
                        channel_issues.append(dict(channel=channel.resource.id, message=issue))
                        if errors.get(channel.resource.id) != issue:
                            errors[channel.resource.id] = issue
                            _write('resource_error', **channel_issues[-1])
                    elif opened:
                        loaded += 1
                    else:
                        loading += 1
                status = dict(loaded=loaded, loading=loading, issues=path_issues + channel_issues)
                if not (loaded or loading):
                    _write('error', message='All recognition resources failed to load or query', issues=status['issues'])
                    return 1
                if status != reported_status:
                    _write('resource_status', **status)
                    reported_status = status
                stream.cv.wait(timeout=.025)
    finally:
        for tracker in (probe_tracker, probe_radio, probe_speech):
            if tracker is not None:
                try:
                    tracker.close()
                except Exception:
                    pass
        engine.close()
        if server:
            obs.clear()
            server.close()


def _serve_native_probe(fd, language='zh-Hans'):
    """原生版专用：不加载外部识别引擎，只跑 ViceHook 音频探针 + 本地字幕库。"""
    from pathlib import Path
    from types import SimpleNamespace
    from .probe_music import ProbeMusic
    from .probe_radio import ProbeRadio
    from .probe_speech import ProbeSpeech
    from .police_metadata import PoliceState, update_from_audio_id
    from .police_slim import PoliceSlimCatalog

    def presentation_key(music):
        if music is None:
            return None
        return (music['audio_id'], music['title'], music['artist'], music['instrumental'],
                music.get('native_own'), music.get('native_audible'),
                music['current_index'], music['valid_until_us'],
                tuple((c['index'], c['start_seconds'], c['end_seconds'], c['original'], c['translation'])
                      for c in music['cues']))

    root = Path(__file__).resolve().parents[2]
    lang = language or 'zh-Hans'
    music_res = SimpleNamespace(database=root / 'music' / 'tracks.sqlite',
                                subtitles=root / 'music' / ('subtitles.%s.sqlite' % lang))
    radio_res = SimpleNamespace(database=root / 'radio' / 'tracks.sqlite',
                                subtitles=root / 'radio' / ('subtitles.%s.sqlite' % lang))
    pack_path = root / 'gtasub_subs.pack.sqlite'
    music = ProbeMusic(music_res) if (music_res.database.is_file() or pack_path.is_file()) else None
    radio = ProbeRadio(radio_res) if (radio_res.database.is_file() or pack_path.is_file()) else None
    speech = ProbeSpeech()
    police_catalog = None
    police_state = PoliceState()
    slim_path = os.environ.get('GAMESUB_POLICE_SLIM', '') or str(root / 'police' / 'police-slim.pack')
    if Path(slim_path).is_file():
        try:
            police_catalog = PoliceSlimCatalog(slim_path)
        except Exception:
            police_catalog = None
    stopped = threading.Event()

    def drain():
        try:
            while not stopped.is_set():
                frame = _read_frame(fd)
                if frame is None:
                    break
                if frame[0] == FrameType.QUIT:
                    break
        except Exception:
            pass
        stopped.set()

    threading.Thread(target=drain, daemon=True, name='native-stdin').start()
    _write('ready', protocol=PROTOCOL_VERSION, audio_protocols=[PROTOCOL_VERSION, AUDIO_PROTOCOL_VERSION],
           channels=['native'], npc_modes=['precision', 'completion'], reports_resource_status=True)

    prev_music_key = None
    prev_cap_key = None
    last_cap_ident = None
    last_cap_until = 0
    last_cap_kind = None
    last_had_npc = False
    prev_police_key = None
    # 电台短句最少停留时间：只防极端一闪而过，尽量不拖慢正常上下句衔接。
    RADIO_MIN_DWELL_US = 250_000
    radio_dwell_cap = None
    radio_dwell_key = None
    radio_dwell_us = 0
    try:
        while not stopped.is_set():
            now_us = _clock_us()
            snap = None
            if music is not None:
                try:
                    snap = music.snapshot(now_us)
                except Exception:
                    snap = None
            mk = presentation_key(snap)
            if mk != prev_music_key:
                prev_music_key = mk
                _write('music', epoch=1, offset_ms=0, npc_mode='precision', npc_mode_revision=0,
                       music=snap, reason='update')

            caps = []
            range_drop = False
            drop_slots = set()
            radio_clear = False
            if radio is not None or speech is not None:
                cap = None
                try:
                    radio_sc = getattr(speech, 'radio_caption', None) if speech is not None else None
                    if callable(radio_sc):
                        cap = radio_sc(now_us)
                except Exception:
                    cap = None
                if cap is None and radio is not None:
                    try:
                        cap = radio.caption(now_us, allow_shared=(snap is None))
                    except TypeError:
                        # 旧版 probe_radio 没有 allow_shared 参数
                        if snap is None:
                            try:
                                cap = radio.caption(now_us)
                            except Exception:
                                cap = None
                    except Exception:
                        cap = None
                if cap is not None:
                    if cap.get('source_kind') == 'radio':
                        rkey = (cap.get('audio_id'), cap.get('cue_start_seconds'), cap.get('cue_end_seconds'),
                                cap.get('source_text'), cap.get('translation'))
                        if (radio_dwell_cap is not None and rkey != radio_dwell_key
                                and cap.get('audio_id') == radio_dwell_cap.get('audio_id')
                                and now_us - radio_dwell_us < RADIO_MIN_DWELL_US):
                            cap = dict(radio_dwell_cap)
                        else:
                            radio_dwell_cap = dict(cap)
                            radio_dwell_key = rkey
                            radio_dwell_us = now_us
                    else:
                        radio_dwell_cap = None
                        radio_dwell_key = None
                    caps.append(cap)
                else:
                    radio_dwell_cap = None
                    radio_dwell_key = None
                if speech is not None:
                    _take_clear = getattr(speech, 'take_radio_clear', None)
                    if callable(_take_clear):
                        try:
                            radio_clear = bool(_take_clear())
                        except Exception:
                            radio_clear = False
            try:
                scaps = speech.captions(now_us)
                range_drop = bool(getattr(speech, '_range_drop', False))
                drop_slots = set(getattr(speech, '_range_drop_slots', set()) or ())
                take_drops = getattr(speech, 'take_drop_slots', None)
                if callable(take_drops):
                    consumed_slots = set(take_drops() or ())
                    drop_slots |= consumed_slots
                    range_drop = range_drop or bool(consumed_slots)
                if scaps:
                    caps.extend(scaps)
            except Exception:
                pass
            starts = speech.take_police_starts()
            if police_catalog is not None:
                for item in starts:
                    try:
                        before_status = dict(police_state.status or {})
                        before_phase = getattr(police_state, 'phase', '')
                        result = update_from_audio_id(
                            police_catalog, police_state, item['audio_id'], confirmed=True,
                            timestamp=now_us / 1_000_000.0, occurrence=item['occurrence'])
                    except Exception:
                        continue
                    if result.get('report') is None:
                        continue
                    status = result['status']
                    # 非空间化调度语音只有“旧描述/旁观者描述”而没有活跃警情时，不能让它激活警情卡。
                    if item.get('dispatch') and not any(
                            status.get(k) for k in ('deployments', 'wantedPhase', 'location', 'majorEvent', 'threat')):
                        police_state.status.clear()
                        police_state.status.update(before_status)
                        try:
                            police_state.phase = before_phase
                        except Exception:
                            pass
                        continue
                    pkey = json.dumps(status, sort_keys=True, separators=(',', ':'))
                    if pkey != prev_police_key:
                        prev_police_key = pkey
                        _write('police', epoch=1, offset_ms=0, npc_mode='precision',
                               npc_mode_revision=0, status=status, reason='update')
            # 警情卡没有任何单位/报告时，不把孤立的调度回执单独挂成字幕（避免没听到的警频声却出字）。
            if police_catalog is not None and police_state is not None:
                st = police_state.status or {}
                if not st.get('deployments') and not st.get('lastReport'):
                    caps = [c for c in caps if c.get('source_kind') != 'police']
                elif not any(st.get(k) for k in ('deployments', 'wantedPhase', 'location', 'majorEvent', 'threat')):
                    # 只剩旧的 lastReport、现场没有出警/追捕等活跃警情时，玩家听不到非空间化调度频道；
                    # 这时只保留附近警员真正说出来的空间化语音，不显示孤立调度字幕。
                    caps = [c for c in caps
                            if not (c.get('source_kind') == 'police' and c.get('dispatch'))]
            if caps:
                main = max(caps, key=lambda c: int(c.get('priority', 0)))
                chans = []
                for c in caps:
                    chans.append(dict(channel=c.get('channel'), source_kind=c.get('source_kind'),
                                      source_text=c.get('source_text'), translated_text=c.get('translated_text'),
                                      speaker=c.get('speaker', ''), speaker_role=c.get('speaker_role', ''),
                                      voice=c.get('voice', ''), view=c.get('view', ''),
                                      npc_group=c.get('npc_group', ''),
                                      npc_slot=c.get('npc_slot'),
                                      held=bool(c.get('held')),
                                      valid_until_us=c.get('valid_until_us'),
                                      presentation_id='%s:%s' % (c.get('audio_id'), c.get('cue_start_seconds'))))
                key = (main.get('source_text'), main.get('translated_text'), main.get('audio_id'),
                       main.get('cue_start_seconds'), main.get('source_kind'), main.get('speaker_role'))
                # 主句没变但路人的两条车道内容变了（新组加入/换句/一组结束）也必须下发，
                # 否则第二条路人字幕永远不会更新。各通道用 cue/组标识比较，不用每秒变化的到期时间。
                chan_key = tuple(
                    (c.get('source_kind'), c.get('npc_group'), c.get('npc_slot'),
                     c.get('source_text'), c.get('translated_text'),
                     c.get('cue_start_seconds'), c.get('cue_end_seconds'),
                     bool(c.get('held')))
                    for c in caps)
                ident = (key, chan_key)
                try:
                    if main.get('held'):
                        until = int(main.get('valid_until_us') or now_us)
                    else:
                        cue_end = float(main.get('cue_end_seconds') or 0.0)
                        elapsed = float(main.get('offset_seconds') or 0.0)
                        until = now_us + int(max(0.0, cue_end - elapsed + 0.4) * 1_000_000)
                except (TypeError, ValueError):
                    until = int(main.get('valid_until_us') or now_us)
                try:
                    cap_until = max([until] + [int(c.get('valid_until_us') or 0) for c in caps])
                except (TypeError, ValueError):
                    cap_until = until
                active_npc_slots = set(c.get('npc_slot') for c in caps
                                       if c.get('source_kind') == 'npc' and c.get('npc_slot') in (0, 1, 2))
                clear_slots = sorted(int(s) for s in drop_slots
                                     if s in (0, 1, 2) and s not in active_npc_slots)
                npc_clear = ','.join(str(s) for s in clear_slots)
                same_active = (not clear_slots) and (ident == last_cap_ident and now_us < last_cap_until)
                if not same_active:
                    prev_cap_key = ident
                    last_cap_ident = ident
                    last_cap_until = cap_until
                    last_had_npc = any(c.get('source_kind') == 'npc' for c in caps)
                    last_cap_kind = main.get('source_kind', '')
                    _write('caption', epoch=1, offset_ms=0, npc_mode='precision', npc_mode_revision=0,
                           source=main.get('source', ''), translation=main.get('translation', ''),
                           audio_id=main.get('audio_id', ''), reason='update', state=main.get('state', 'LOCKED'),
                           valid_until_us=cap_until, playout_us=main.get('playout_us'),
                           offset_seconds=main.get('offset_seconds'), matched_offset_seconds=main.get('matched_offset_seconds'),
                           cue_start_seconds=main.get('cue_start_seconds'), cue_end_seconds=main.get('cue_end_seconds'),
                           speaker=main.get('speaker', ''), confidence=main.get('confidence', 1.0),
                           voice=main.get('voice', ''), source_kind=main.get('source_kind', ''),
                           speaker_role=main.get('speaker_role', ''), npc_group=main.get('npc_group', ''),
                           channels=chans, npc_clear=npc_clear,
                           presentation_id='%s:%s' % (main.get('audio_id'), main.get('cue_start_seconds')))
            elif prev_cap_key is not None and ((last_had_npc and range_drop) or now_us >= last_cap_until
                                               or (radio_clear and last_cap_kind == 'radio')):
                # 路人走远/离开范围：立即发 lost 并指定要清掉的路人车道，不等读完时间；
                # 自然说完的仍等读完时间再清屏，避免最后一句一闪就没。
                clear_slots = sorted(int(s) for s in drop_slots if s in (0, 1, 2))
                npc_clear = ','.join(str(s) for s in clear_slots)
                prev_cap_key = None
                last_had_npc = False
                last_cap_kind = None
                _write('caption', epoch=1, offset_ms=0, npc_mode='precision', npc_mode_revision=0,
                       source='', translation='', audio_id='', reason='lost', state='LOST',
                       valid_until_us=None, playout_us=None, npc_clear=npc_clear)
            stopped.wait(0.05)
    finally:
        for probe in (music, radio, speech):
            if probe is not None:
                try:
                    probe.close()
                except Exception:
                    pass
        if police_catalog is not None:
            try:
                police_catalog.close()
            except Exception:
                pass
    return 0


def run(db, config_path, resources_path=None, language='zh-Hans'):
    fd = sys.stdin.fileno()
    if sys.platform == 'win32':
        import msvcrt
        msvcrt.setmode(fd, os.O_BINARY)
    lib = None
    try:
        from pathlib import Path
        if (Path(__file__).resolve().parents[2] / 'native.mode').is_file():
            return _serve_native_probe(fd, language)
        if resources_path:
            from .resources import load_resources
            from pathlib import Path
            issues = []
            try:
                resources = load_resources(resources_path, language, issues=issues)
            except (OSError, ValueError, KeyError, TypeError) as exc:
                _write('error', message=str(exc), issues=[dict(channel='manifest', message=str(exc))])
                return 1
            if not resources:
                _write('error', message='No recognition resources available', issues=issues)
                return 1
            return _serve_resources(resources, fd, Path(resources_path), language, issues) or 0
        else:
            lib = Library(db, Config.load(config_path), readonly=True)
            if not lib.tracks:
                raise ValueError('empty GameSub library')
            lib.db.execute('SELECT n,a,b,src,zh,speaker FROM cue LIMIT 0')
            _serve(lib, fd)
    except BrokenPipeError:
        return 0
    except Exception as exc:
        _write('error', message=str(exc))
        return 2 if isinstance(exc, ProtocolError) else 1
    finally:
        if lib is not None:
            lib.close()
    return 0
