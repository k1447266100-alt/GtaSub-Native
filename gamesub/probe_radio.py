"""Native ViceHook probe -> GtaSub radio program captions.

Primary path: the VSNAT03 catalog used by ViceSub native edition carries a
per-station program table (station hash + exact duration in ms + subtitle
address).  The game's native station hash and length identify the program
uniquely, including short ads whose durations collide across the radio DB.

Fallback: when the catalog is missing or has no program for this station,
keep the old radio/tracks.sqlite duration matcher.
"""
import json
import os
import sqlite3
import struct
import time
import zlib
from bisect import bisect_left, bisect_right
from pathlib import Path
from .probe_state import resolve_probe_state

from .probe_catalog import Catalog, default_catalog_path

# 切台后本台节目很快出字幕；共享广告/跨台兜底仍等选台稳定一段时间，避免轮盘快速切台时串台。
STATION_SETTLE_SEC = 0.25
SHARED_STATION_SETTLE_SEC = 1.2


class ProbeRadio:
    def __init__(self, resource, state_path=None, catalog_path=None):
        self.database = Path(resource.database).resolve()
        self.subtitles = Path(resource.subtitles).resolve() if resource.subtitles else None
        if state_path is None:
            state_path = resolve_probe_state(Path(__file__).resolve().parents[2])
        self.state_path = Path(state_path)
        self._state_mtime = None
        self._state = None
        self._db = None
        self._sub_db = None
        self._tracks = None
        self._durations = None
        self._cue_cache = {}
        self._sub_mtime = None
        self._pack_path = Path(__file__).resolve().parents[2] / 'gtasub_subs.pack.sqlite'
        self._pack_db = None
        self._map_radio = {}
        self._map_db = None
        self.cat = None
        self._prog_by_station = None
        self._shared_addrs = set()
        self._dur_by_aid = None
        self._dbg_last = 0.0
        self._dbg_key = None
        self._global_durs = None
        self._global_dur_vals = None
        try:
            if not self._pack_path.is_file():
                cp = catalog_path or default_catalog_path()
                if Path(cp).is_file():
                    self.cat = Catalog(cp)
        except Exception:
            self.cat = None
        try:
            mp = os.environ.get('GAMESUB_PROBE_MAP', '') or str(
                Path(__file__).resolve().parents[2] / 'probe_map.sqlite')
            if Path(mp).is_file():
                self._map_db = sqlite3.connect(Path(mp).resolve().as_uri() + '?mode=ro', uri=True)
                self._map_radio = {int(a): aid for a, aid in
                                   self._map_db.execute('SELECT addr, audio_id FROM radio')}
        except Exception:
            self._map_radio = {}
            self._map_db = None

    def close(self):
        for db in (self._db, self._sub_db, self._pack_db):
            if db is not None:
                try:
                    db.close()
                except Exception:
                    pass
        self._db = self._sub_db = self._pack_db = None
        if self._map_db is not None:
            try:
                self._map_db.close()
            except Exception:
                pass
            self._map_db = None
        if self.cat is not None:
            try:
                self.cat.mm.close()
                self.cat.f.close()
            except Exception:
                pass
            self.cat = None

    def _open(self):
        self._open_sub()
        if self._tracks is None:
            rows = None
            if self._pack_path.is_file():
                try:
                    if self._pack_db is None:
                        self._pack_db = sqlite3.connect(self._pack_path.as_uri() + '?mode=ro', uri=True)
                    blob = self._pack_db.execute("SELECT data FROM track_data WHERE cat='radio'").fetchone()
                    if blob:
                        rows = [tuple(r) for r in json.loads(zlib.decompress(blob[0]).decode('utf-8'))]
                except (sqlite3.Error, ValueError, zlib.error):
                    rows = None
            if rows is None:
                if self._db is None and self.database.is_file():
                    self._db = sqlite3.connect(self.database.as_uri() + '?mode=ro', uri=True)
                if self._db is not None:
                    rows = self._db.execute('SELECT id, title, duration FROM tracks ORDER BY duration').fetchall()
                else:
                    rows = []
            self._tracks = rows
            self._durations = [float(r[2] or 0) for r in rows]

    def _open_sub(self):
        if self._sub_db is None and self.subtitles is not None and self.subtitles.is_file():
            self._sub_db = sqlite3.connect(self.subtitles.as_uri() + '?mode=ro', uri=True)

    def _read_state(self):
        try:
            st = self.state_path.stat()
            if self._state_mtime != st.st_mtime_ns:
                self._state = json.loads(self.state_path.read_text('utf-8'))
                self._state_mtime = st.st_mtime_ns
            return self._state
        except (OSError, ValueError):
            return self._state

    def _debug(self, key, text):
        """记录电台节目/插播命中与异常候选，便于复现漏字幕事件。"""
        try:
            now = time.time()
            if key == self._dbg_key and now - self._dbg_last < 0.8:
                return
            self._dbg_key, self._dbg_last = key, now
            path = self.state_path.parent / 'GtaSub' / 'radio-debug.log'
            with open(path, 'a', encoding='utf-8') as fh:
                fh.write(time.strftime('[%H:%M:%S] ') + text + '\n')
        except OSError:
            pass

    def _debug_station_streams(self, state, station):
        """列出当前台在 playing[] 中的节目流（仅诊断用）。"""
        plays = state.get('playing')
        if not isinstance(plays, list) or not station:
            return ''
        if not self._ensure_program_index():
            return ''
        entries = self._prog_by_station.get(station) if self._prog_by_station else None
        if not entries:
            return ''
        addrs = {addr: dur for dur, addr in entries}
        try:
            now_tick = int(state.get('tick') or 0)
        except (TypeError, ValueError):
            now_tick = 0
        out = []
        for e in plays:
            try:
                stream = int(e.get('s'))
                sig = int(e.get('g'))
                pos_ms = int(e.get('p') or 0)
                t = int(e.get('t') if e.get('t') is not None else now_tick)
            except (AttributeError, TypeError, ValueError):
                continue
            if now_tick and (now_tick - t > 3 or now_tick - t < -1):
                continue
            hit = self._resolve_stem_addrs(stream, sig) & set(addrs)
            if hit:
                out.append('%08x@%.2f(%s)' % (
                    stream, pos_ms / 1000.0,
                    ','.join('%x:%.2f' % (a, addrs[a] / 1000.0) for a in hit)))
        return ' '.join(out)

    # ---------- catalog exact matching ----------
    def _build_program_index(self):
        by_st = {}
        owners = {}
        cat = self.cat
        for i in range(cat.programs_n):
            _stream, _sig, dur, station, _mode, addr = struct.unpack_from(
                '<6I', cat.view, cat.programs_off + 24 * i)
            if station and dur:
                by_st.setdefault(station, []).append((dur, addr))
                owners.setdefault(addr, set()).add(station)
        for entries in by_st.values():
            entries.sort()
        self._shared_addrs = {a for a, ss in owners.items() if len(ss) > 1}
        self._prog_by_station = by_st

    def _ensure_program_index(self):
        if self._prog_by_station is not None:
            return True
        try:
            if self.cat is not None:
                self._build_program_index()
            elif self._pack_path.is_file():
                db = self._pack_db
                if db is None:
                    db = self._pack_db = sqlite3.connect(self._pack_path.as_uri() + '?mode=ro', uri=True)
                by_st = {}
                owners = {}
                for station_id, dur, addr in db.execute('SELECT station, duration_ms, addr FROM radio_programs'):
                    by_st.setdefault(station_id, []).append((dur, addr))
                    owners.setdefault(addr, set()).add(station_id)
                for entries in by_st.values():
                    entries.sort()
                self._shared_addrs = {a for a, ss in owners.items() if len(ss) > 1}
                self._prog_by_station = by_st
            else:
                return False
        except Exception:
            return False
        return True

    def _catalog_match(self, station, length):
        """Return (handled, address).

        handled=True means the catalog owns this station's programs:
          address is an int  -> unique exact program
          address is None    -> ambiguous / not found, do not guess
        handled=False -> catalog unavailable or station absent; try radio DB.
        """
        if not station:
            return False, None
        if self.cat is None and not self._pack_path.is_file():
            return False, None
        if not self._ensure_program_index():
            return False, None
        entries = self._prog_by_station.get(station)
        if not entries:
            return False, None
        target = length * 1000.0
        # Native length is printed with 3 decimals; catalog duration is integer ms.
        addrs = {addr for dur, addr in entries if abs(dur - target) <= 5.0}
        if len(addrs) == 1:
            return True, next(iter(addrs))
        return True, None

    def _resolve_stem_addrs(self, stream, sig):
        if self.cat is not None:
            try:
                return self.cat.catalog_stem_addrs(stream, sig)
            except Exception:
                return set()
        if self._pack_path.is_file():
            try:
                if self._pack_db is None:
                    self._pack_db = sqlite3.connect(self._pack_path.as_uri() + '?mode=ro', uri=True)
                rows = self._pack_db.execute(
                    'SELECT DISTINCT addr FROM program_stem WHERE stream=? AND (sig=? OR sig=0)',
                    (stream, sig)).fetchall()
                return {r[0] for r in rows}
            except sqlite3.Error:
                return set()
        return set()

    def _stem_pick(self, state, station, length):
        entries = (self._prog_by_station or {}).get(station)
        if not entries:
            return None
        target = length * 1000.0
        candidates = {addr for dur, addr in entries if abs(dur - target) <= 5.0}
        if not candidates:
            return None
        stems = state.get('stems')
        if not isinstance(stems, list):
            return None
        try:
            now_tick = int(state.get('tick') or 0)
        except (TypeError, ValueError):
            return None
        found = {}
        for e in stems:
            try:
                t = int(e.get('t'))
                stream = int(e.get('s'))
                sig = int(e.get('g'))
            except (AttributeError, TypeError, ValueError):
                continue
            age = now_tick - t
            if age < -1 or age > 32:
                continue
            addrs = self._resolve_stem_addrs(stream, sig)
            hit = addrs & candidates
            if len(hit) != 1:
                continue
            addr = next(iter(hit))
            if addr not in found or t > found[addr]:
                found[addr] = t
        if not found:
            return None
        if len(found) == 1:
            return next(iter(found))
        ranked = sorted(found.items(), key=lambda kv: kv[1], reverse=True)
        if ranked[0][1] - ranked[1][1] >= 3:
            return ranked[0][0]
        return None

    def _global_program_durations(self):
        """addr -> duration_s for every radio track with captions.

        Weazel News bulletins and syndicated talk shows are shared by all
        stations and have no radio_programs row for any station, so they are
        only reachable through probe_map.radio + track_data.
        """
        if self._global_durs is not None:
            return self._global_durs
        if self._dur_by_aid is None:
            self._open()
            dur = {}
            for row in self._tracks or []:
                try:
                    dur[str(row[0])] = float(row[2] or 0)
                except (IndexError, TypeError, ValueError):
                    continue
            self._dur_by_aid = dur
        known = {}
        for addr, aid in self._map_radio.items():
            d = self._dur_by_aid.get(str(aid))
            if d and d > 0:
                known[int(addr)] = d
        if self._ensure_program_index():
            for entries in (self._prog_by_station or {}).values():
                for dur_ms, addr in entries:
                    try:
                        known.setdefault(int(addr), float(dur_ms) / 1000.0)
                    except (TypeError, ValueError):
                        continue
        self._global_durs = known
        self._global_dur_vals = sorted(known.values())
        return known

    def _global_radio_playing(self, state, track_length, clock):
        """Resolve a shared radio program from the live playing[] streams."""
        if track_length is None or track_length <= 0 or clock is None or clock < 0:
            return None
        plays = state.get('playing')
        if not isinstance(plays, list) or not plays:
            return None
        known = self._global_program_durations()
        if not known:
            return None
        dvals = self._global_dur_vals or []
        i = bisect_left(dvals, float(track_length) - 0.25)
        if i >= len(dvals) or dvals[i] > float(track_length) + 0.25:
            return None
        try:
            now_tick = int(state.get('tick') or 0)
        except (TypeError, ValueError):
            now_tick = 0
        best = None
        for e in plays:
            try:
                stream = int(e.get('s'))
                sig = int(e.get('g'))
                pos_ms = int(e.get('p') or 0)
                t = int(e.get('t') if e.get('t') is not None else now_tick)
            except (AttributeError, TypeError, ValueError):
                continue
            if now_tick and (now_tick - t > 3 or now_tick - t < -1):
                continue
            hit = self._resolve_stem_addrs(stream & 0xffffffff,
                                           sig & 0xffffffff) & set(known)
            if not hit:
                continue
            pos_s = max(0.0, pos_ms / 1000.0)
            for addr in hit:
                dur = known[addr]
                if abs(dur - float(track_length)) > 0.25:
                    continue
                if abs(pos_s - float(clock)) > 2.5:
                    continue
                if pos_s > dur + 2.0:
                    continue
                rank = (t, -abs(dur - float(track_length)),
                        -abs(pos_s - float(clock)), pos_ms)
                if best is None or rank > best[0]:
                    best = (rank, addr, pos_s, dur)
        if best is None:
            return None
        return best[1], best[2], best[3]

    def _song_channel_playing(self, state, station=None, track_length=None):
        """当前 TRACK/CLOCK 对应的歌曲流是否仍在输出，避免把别的电台的共享广告算到当前台头上。

        插播广告时 TRACK/CLOCK 可能指向下一首歌且 clock 从 0 开始，广告流的位置恰好也
        和 clock 对齐；若这条对齐的流本身映射到当前台另一个时长的节目（广告/资讯），
        它就不是歌曲流，不能拿来挡住插播识别。
        """
        plays = state.get('playing')
        if not isinstance(plays, list) or not plays:
            return False
        try:
            clock_ms = float(state.get('clock', -1)) * 1000.0
            length_ms = float(state.get('length', 0)) * 1000.0
            now_tick = int(state.get('tick') or 0)
        except (TypeError, ValueError):
            return False
        if clock_ms < 0 or length_ms <= 0 or clock_ms > length_ms + 2000.0:
            return False
        station_durs = None
        if station and track_length and track_length > 0 and self._ensure_program_index():
            entries = self._prog_by_station.get(station) or []
            station_durs = {}
            for dur, addr in entries:
                station_durs.setdefault(addr, []).append(dur / 1000.0)
        for e in plays:
            try:
                t = int(e.get('t') if e.get('t') is not None else now_tick)
                p = float(e.get('p') or 0)
            except (AttributeError, TypeError, ValueError):
                continue
            if now_tick and (now_tick - t > 3 or now_tick - t < -1):
                continue
            if abs(p - clock_ms) <= 1500.0:
                if station_durs is not None:
                    try:
                        stream = int(e.get('s'))
                        sig = int(e.get('g'))
                    except (AttributeError, TypeError, ValueError):
                        return True
                    hit = self._resolve_stem_addrs(stream, sig) & set(station_durs)
                    durs = [d for a in hit for d in station_durs[a]]
                    if durs and all(abs(d - float(track_length)) > 0.15 for d in durs):
                        continue
                return True
        return False

    def _playing_candidates(self, state, station, expect_duration=None, expect_position=None,
                            track_length=None, exclusive_only=False):
        """Return matching active-channel programs as [(addr, position_s, duration_s), ...].

        During a tune-in/inserted ad, the native TRACK/CLOCK/LENGTH APIs can point
        at the NEXT song. AudioProbe's lightweight channel scan exposes the
        actually-playing stream; map it back to this station's catalog program.

        When TRACK/CLOCK/LENGTH itself is already a station program (ad/jingle, a
        short non-song TRACK), the stream whose position matches clock is that ad
        itself — NOT a song channel.  Only apply the "song channel still playing"
        guard when the current track is a song; otherwise the guard would disable
        exact stream resolution for every ambiguous-duration ad.
        """
        plays = state.get('playing')
        if not isinstance(plays, list) or not plays or not station:
            return []
        if not self._ensure_program_index():
            return []
        entries = self._prog_by_station.get(station)
        if not entries:
            return []
        station_addrs = {}
        for dur, addr in entries:
            if addr not in station_addrs or dur > station_addrs[addr]:
                station_addrs[addr] = dur
        if not station_addrs:
            return []
        shared_addrs = self._shared_addrs or set()
        song_len = track_length if track_length else expect_duration
        if not song_len:
            try:
                song_len = float(state.get('length') or 0)
            except (TypeError, ValueError):
                song_len = 0
        song_alive = None
        try:
            now_tick = int(state.get('tick') or 0)
        except (TypeError, ValueError):
            now_tick = 0
        found = []
        for e in plays:
            try:
                stream = int(e.get('s'))
                sig = int(e.get('g'))
                pos_ms = int(e.get('p') or 0)
                t = int(e.get('t') if e.get('t') is not None else now_tick)
            except (AttributeError, TypeError, ValueError):
                continue
            if now_tick and (now_tick - t > 3 or now_tick - t < -1):
                continue
            pos_s = max(0.0, pos_ms / 1000.0)
            hit = self._resolve_stem_addrs(stream, sig) & set(station_addrs)
            # 共享节目（多台共用的广告/串场）无法只凭音频流判断属于哪个台：
            # 当前歌曲流还在按 CLOCK 正常输出时，这条共享流是别的台在播，不能算到当前台；
            # 当前歌曲流已停（插播广告）时，才允许当前台自己的共享节目出字幕。
            if hit & shared_addrs:
                if song_alive is None:
                    song_alive = self._song_channel_playing(state, station, song_len)
                if song_alive:
                    hit = hit - shared_addrs
            if expect_duration is not None:
                hit = {a for a in hit
                       if abs(station_addrs[a] / 1000.0 - expect_duration) <= 0.08}
            if len(hit) > 1 and expect_duration is None:
                # 一条共享流挂着同一电台多段短节目（如 DJ 串场），
                # 用播放位置排除已经比当前进度还短的候选。
                valid = {a for a in hit if station_addrs[a] / 1000.0 >= pos_s - 0.25}
                if len(valid) == 1:
                    hit = valid
            if len(hit) != 1:
                continue
            addr = next(iter(hit))
            duration = station_addrs[addr] / 1000.0
            position = pos_s
            if duration <= 0 or position > duration + 2.0:
                continue
            if expect_duration is not None:
                if abs(duration - expect_duration) > 0.08:
                    continue
                if expect_position is not None and abs(position - expect_position) > 2.5:
                    continue
            if expect_position is not None:
                rank = (t, -int(abs(pos_ms - expect_position * 1000.0)))
            else:
                rank = (t, pos_ms)
            found.append((rank, addr, position, duration))
        found.sort(key=lambda item: item[0], reverse=True)
        return [(addr, position, duration) for _rank, addr, position, duration in found]

    def _playing_program(self, state, station, expect_duration=None, expect_position=None,
                         track_length=None):
        cands = self._playing_candidates(state, station, expect_duration=expect_duration,
                                         expect_position=expect_position)
        return cands[0] if cands else None

    def _caption_for_addr(self, addr, position, now_us):
        mapped = self._map_radio.get(addr)
        cues = self._cues(mapped) if mapped else []
        if mapped and cues:
            audio_id = mapped
        else:
            audio_id = 'cat_%08x' % addr
            cues = self._catalog_cues(addr)
        if not cues:
            return None
        idx = bisect_right(cues, position, key=lambda c: c[0]) - 1
        if idx < 0:
            return None
        a, b, src, zh, speaker = cues[idx]
        if not (a <= position < b):
            return None
        if not (src.strip() or zh.strip()):
            return None
        remaining_us = round(max(0.0, b - position) * 1_000_000)
        return dict(
            source=src, translation=zh, audio_id=audio_id, state='LOCKED',
            valid_until_us=now_us + remaining_us, playout_us=now_us,
            source_kind='radio', channel='radio', priority=100,
            capture_timestamp=now_us / 1_000_000.0,
            cue_start_seconds=a, cue_end_seconds=b, offset_seconds=position,
            matched_offset_seconds=position, speaker=speaker, confidence=1.0,
            voice='', view='', speaker_role='', source_text=src, translated_text=zh,
        )

    def _catalog_cues(self, addr):
        key = 'cat_%08x' % addr
        if key in self._cue_cache:
            return self._cue_cache[key]
        cues = []
        try:
            rec = self.cat.read(addr) if self.cat is not None else None
        except Exception:
            rec = None
        if rec:
            kind, raw = rec
            if kind == 6:  # RADIO
                cues = [(a / 1000.0, b / 1000.0, orig or '', zh or '', '')
                        for a, b, zh, orig in raw if (zh or orig)]
        self._cue_cache[key] = cues
        return cues

    # ---------- legacy radio DB fallback ----------
    def _match_track(self, length):
        self._open()
        ds = self._durations
        i = bisect_left(ds, length)
        best = None
        for j in range(max(0, i - 2), min(len(ds), i + 3)):
            diff = abs(ds[j] - length)
            if diff <= 0.12 and (best is None or diff < best[0]):
                best = (diff, self._tracks[j])
        if best is None:
            return None
        # Ambiguous near-identical durations -> skip rather than show wrong text.
        diff, row = best
        for j in range(max(0, i - 3), min(len(ds), i + 4)):
            if self._tracks[j][0] != row[0] and abs(ds[j] - length) <= 0.12:
                if abs(abs(ds[j] - length) - diff) < 0.02:
                    return None
        return row

    def _cues(self, audio_id):
        # 字幕库被外部更新后，丢掉旧缓存直接读新内容
        try:
            mt = self.subtitles.stat().st_mtime_ns if self.subtitles else None
            if mt != self._sub_mtime:
                self._sub_mtime = mt
                self._cue_cache = {}
        except OSError:
            pass
        if audio_id in self._cue_cache:
            return self._cue_cache[audio_id]
        cues = []
        if self._pack_path.is_file():
            try:
                if self._pack_db is None:
                    self._pack_db = sqlite3.connect(self._pack_path.as_uri() + '?mode=ro', uri=True)
                row = self._pack_db.execute(
                    "SELECT data FROM cues WHERE cat='radio' AND audio_id=?", (audio_id,)).fetchone()
                if row:
                    rows = json.loads(zlib.decompress(row[0]).decode('utf-8'))
                    cues = [(float(a), float(b), src or '', zh or '', speaker or '')
                            for a, b, src, zh, speaker in rows]
            except (sqlite3.Error, ValueError, zlib.error):
                cues = []
        else:
            self._open_sub()
            if self._sub_db is not None:
                rows = self._sub_db.execute(
                    'SELECT a, b, src, zh, speaker FROM subtitle_cue WHERE audio_id=? ORDER BY a, b',
                    (audio_id,)).fetchall()
                cues = [(float(a), float(b), src or '', zh or '', speaker or '') for a, b, src, zh, speaker in rows]
        self._cue_cache[audio_id] = cues
        return cues

    def caption(self, now_us=None, allow_shared=True):
        now_us = int(now_us if now_us is not None else time.perf_counter_ns() // 1000)
        state = self._read_state()
        if not isinstance(state, dict):
            return None
        try:
            if time.time() - self.state_path.stat().st_mtime > 2.5:
                return None
        except OSError:
            return None
        if not state.get('ns') or not state.get('started'):
            return None
        station = int(state.get('ns') or 0)
        # 切台/轮盘快速切台期间，多个电台的音频流会同时短暂存活；本台节目只等很短的稳定时间就出字幕，
        # 共享广告兜底仍等 STATION_SETTLE_SEC 之后更长的 SHARED_STATION_SETTLE_SEC，避免把别的台共享广告算到当前台。
        mono = time.monotonic()
        if getattr(self, '_station_prev', None) != station:
            self._station_prev = station
            self._station_since = mono
        if mono - getattr(self, '_station_since', mono) < STATION_SETTLE_SEC:
            return None
        if state.get('retune') and state.get('tuned') != state.get('ns'):
            return None
        position = float(state.get('clock', -1))
        length = float(state.get('length', 0))
        if position < 0 or length <= 0 or position > length + 2.0:
            streams = self._debug_station_streams(state, station)
            if streams:
                self._debug(('badmeta', station, streams[:80]),
                            'BADMETA ns=%x track=%s clock=%.2f len=%.2f retune=%s tuned=%s streams=%s' % (
                                station, state.get('track'), position, length,
                                state.get('retune'), state.get('tuned'), streams))
            return None

        handled, cat_addr = self._catalog_match(station, length)
        # Songs are not in a station's program catalog.  When an ad cuts into a
        # song, native TRACK/LENGTH can keep pointing at the song, so filtering
        # playing streams by the song's duration would discard the ad stream.
        non_catalog_track = False
        if handled and cat_addr is None:
            entries = self._prog_by_station.get(station) if self._prog_by_station else None
            target = length * 1000.0
            if not entries or not any(abs(dur - target) <= 5.0 for dur, _ in entries):
                non_catalog_track = True
        if handled and not non_catalog_track:
            candidates = self._playing_candidates(state, station, expect_duration=length,
                                                  expect_position=position)
            if not candidates:
                # TRACK 指向的节目流并没有真正在播：可能是插播广告/资讯占了音频通道，
                # 而 TRACK/CLOCK/LENGTH 仍停留在当前歌曲或下一首歌上。
                candidates = self._playing_candidates(state, station, track_length=length)
        else:
            candidates = self._playing_candidates(state, station, track_length=length)
        if candidates:
            for addr, active_pos, _duration in candidates:
                result = self._caption_for_addr(addr, active_pos, now_us)
                self._debug(('active', addr, int(active_pos // 1.5)),
                            '%s ns=%x track=%s clock=%.2f len=%.2f addr=%x pos=%.2f streams=%s' % (
                                'SHOW' if result is not None else 'GAP', station,
                                state.get('track'), position, length, addr, active_pos,
                                self._debug_station_streams(state, station)))
                if result is not None:
                    return result
        if non_catalog_track:
            streams = self._debug_station_streams(state, station)
            if streams:
                self._debug(('miss', station, streams[:80]),
                            'MISS ns=%x track=%s clock=%.2f len=%.2f streams=%s' % (
                                station, state.get('track'), position, length, streams))

        shared = self._global_radio_playing(state, length, position)
        if (allow_shared and shared is not None
                and mono - getattr(self, '_station_since', mono) >= SHARED_STATION_SETTLE_SEC):
            return self._caption_for_addr(shared[0], shared[1], now_us)

        if handled:
            addr = cat_addr
            if addr is None:
                addr = self._stem_pick(state, station, length)
            if addr is None:
                self._debug(('unresolved', station, int(length * 10)),
                            'MISS2 ns=%x track=%s clock=%.2f len=%.2f streams=%s' % (
                                station, state.get('track'), position, length,
                                self._debug_station_streams(state, station)))
                return None
            return self._caption_for_addr(addr, position, now_us)
        else:
            row = self._match_track(length)
            if not row:
                return None
            audio_id, _title, _duration = row
            cues = self._cues(audio_id)
        if not cues:
            return None
        idx = bisect_right(cues, position, key=lambda c: c[0]) - 1
        if idx < 0:
            return None
        a, b, src, zh, speaker = cues[idx]
        if not (a <= position < b):
            return None
        if not (src.strip() or zh.strip()):
            return None
        remaining_us = round(max(0.0, b - position) * 1_000_000)
        return dict(
            source=src, translation=zh, audio_id=audio_id, state='LOCKED',
            valid_until_us=now_us + remaining_us, playout_us=now_us,
            source_kind='radio', channel='radio', priority=100,
            capture_timestamp=now_us / 1_000_000.0,
            cue_start_seconds=a, cue_end_seconds=b, offset_seconds=position,
            matched_offset_seconds=position, speaker=speaker,
            confidence=1.0, voice='', view='', speaker_role='',
            source_text=src, translated_text=zh,
        )