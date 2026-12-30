"""Native ViceHook probe -> GtaSub music snapshot.

AudioProbe.asi writes AudioProbe.state every 500 ms with the game's own
track hash and playback clock.  This module maps that hash to GtaSub's
existing music database and produces the same dict as Engine.music().
"""
import json
import os
import re
import sqlite3
import time
import zlib
from bisect import bisect_right
from pathlib import Path
from .probe_state import resolve_probe_state

_FINAL_PERIODS = re.compile(r'''[.。．]+(?=[\s.。．"'”’」』）)\]】》〉}»]*$)''')


def lyric_text(value):
    """Format lyric line endings without changing stored text or cue timing."""
    return '\n'.join(_FINAL_PERIODS.sub('', line).rstrip()
                     for line in str(value or '').splitlines())


# 全球FM「Gilles Peterson / Worldwide FM」2 小时节目是一段预混 DJ 串烧流，
# 游戏 TRACK 只给节目 hash(248a04d7)，不暴露其中的单曲。
# 以下表由节目整轨音频(wwfm_mix_full.awc)对 40 首游戏原曲做音频指纹逐段比对得到：
#   (节目内开始秒, 节目内结束秒, 单曲 id, 该时刻曲内偏移秒, 曲内播放速率)
# 节目会对单曲淡入淡出、跳剪、重排和轻微变速，不能按 markers 或整曲时长线性推算；
# 没有列出的空档是开场/串场/纯人声，故意留空 = 清空歌词。
_PROGRAM_SONGS = {
    (0xacbc6409, '248a04d7'): [
        (12.1, 203.0, '9f7b785f', 0.0, 1.0),  # McDonald's Drug Money — Roy Ayers / Thundercat
        (203.0, 447.2, 'ad8988fa', 2.19, 0.9907),  # Rebirth of Slick — Kassa Overall / Digable Planets
        (447.2, 478.0, 'ad8988fa', 180.36, 1.0),  # Rebirth of Slick — Kassa Overall / Digable Planets
        (478.0, 596.0, 'b8471022', 0.0, 1.0105),  # Free as the Wind — The Crusaders
        (596.0, 603.0, 'b8471022', 53.77, 1.0),  # Free as the Wind — The Crusaders
        (603.0, 606.5, 'b8471022', 53.68, 1.0),  # Free as the Wind — The Crusaders
        (606.5, 753.5, 'dfe95c01', 0.42, 0.9855),  # Brasil da Capoeira — Fejão & Samtheman
        (753.5, 778.0, 'dfe95c01', 201.19, 1.0),  # Brasil da Capoeira — Fejão & Samtheman
        (778.0, 963.5, '19b5fc7f', 1.15, 0.9674),  # Japan Greatly — IZCO ft. Reek0 & S.I
        (978.5, 1160.0, 'bb5b51d7', 2.28, 0.9724),  # Yoppa Ratta — DONGURIZU
        (1160.0, 1215.0, 'a2b8ffa2', 33.54, 1.0226),  # Moral Tem Hora (Ray Mang Edit) — Cristina Camargo
        (1215.0, 1256.0, 'a2b8ffa2', 252.9, 1.0229),  # Moral Tem Hora (Ray Mang Edit) — Cristina Camargo
        (1256.0, 1346.5, 'a2b8ffa2', 243.35, 1.0243),  # Moral Tem Hora (Ray Mang Edit) — Cristina Camargo
        (1346.5, 1532.0, 'dd99ab5c', 1.47, 0.9844),  # Aaj Shanibar — Rupa
        (1532.0, 1685.5, '4ee823c1', 6.16, 1.0027),  # SAMURAI (Samba House Remix) — Jazztronik
        (1685.5, 1732.0, '4ee823c1', 220.95, 1.0),  # SAMURAI (Samba House Remix) — Jazztronik
        (1732.0, 1900.0, 'e978dea5', 30.79, 1.0039),  # Fanga — Narasimha
        (1900.0, 2143.0, 'be9dabbe', 16.09, 0.9777),  # Del Oro — Floating Points
        (2143.0, 2372.0, '5c9a1e5b', 0.33, 1.008),  # SLoPE VIP — Facta ft. Warrior Queen & Killa P
        (2372.0, 2487.5, 'ee4cc2ec', 29.41, 1.0),  # International Man — Champion / BAKEY / Jamakabi
        (2487.5, 2625.2, 'f170376a', 1.63, 1.0),  # MILITANT DON — Mala & Magugu
        (2625.2, 2758.0, '1a27073c', 1.5, 1.0),  # NO ME BUSQUES — Omar Apollo
        (2761.5, 2910.0, '758e9986', 0.03, 1.0),  # Maktoub — Alewya
        (2910.0, 3090.0, '6fa7d8fa', 0.0, 1.0392),  # Lion — Little Simz & Obongjayar
        (3092.3, 3285.5, '6b616d69', 0.0, 1.0),  # Kamikazi — D’Angelo & Slingbaum (waveform fitted 1:1)
        (3285.5, 3462.0, 'c6a3f2b1', 0.04, 1.0),  # Stone Kold Krazy Luuv — DâM-FunK / Jesse Johnson
        (3556.0, 3754.0, 'd2cd3d72', 2.12, 0.9756),  # Thank You Deeply — Mystery Tiime
        (3754.0, 3938.2, '40389bb2', 16.83, 1.0283),  # Atmosphere Strut — Cloud One
        (3938.2, 4120.0, '31b5e591', 9.12, 0.9988),  # Ain't It Time — Queen Yahna
        (4120.0, 4220.5, '6ddc367b', 0.0, 1.0223),  # If There Are Health Food Stores, Then What Is Everything Else — Food Courts
        (4220.5, 4281.5, '6ddc367b', 215.76, 1.0218),  # If There Are Health Food Stores, Then What Is Everything Else — Food Courts
        (4281.5, 4490.7, '8b0b431d', 0.0, 1.0001),  # Do It For You — Moses Ideka & Phil
        (4490.7, 4600.0, 'c9cce455', 19.0, 1.0),  # The First Time Ever I Saw Your Face — Roberta Flack
        (4600.0, 4859.0, '8d396ff1', 79.81, 1.0159),  # Skhaftin' Saka Fonque — Atmos Blaq
        (4859.0, 4882.0, '927d72d6', 0.14, 1.0),  # MY LOVE YOUR LOVE — ZENA
        (4882.0, 4898.5, '927d72d6', 29.85, 1.0),  # MY LOVE YOUR LOVE — ZENA
        (4898.5, 4953.2, '927d72d6', 59.82, 1.0),  # MY LOVE YOUR LOVE — ZENA
        (4953.2, 5068.2, '927d72d6', 125.31, 1.0),  # MY LOVE YOUR LOVE — ZENA
        (5068.2, 5079.5, '927d72d6', 251.09, 1.0),  # MY LOVE YOUR LOVE — ZENA
        (5079.5, 5228.0, 'ad16ee6c', 1.99, 1.0),  # Don't You Know — Jan Hammer Group
        (5228.0, 5290.8, '17e5a191', 5.34, 1.0),  # Si Phan Don Lovers Rock — Srirajah Sound System
        (5290.8, 5436.0, '17e5a191', 158.13, 1.0),  # Si Phan Don Lovers Rock — Srirajah Sound System
        (5436.0, 5530.7, '41cf086d', 0.16, 1.0),  # Qué es lo que Haré para Amarte — Luis Antonio Diaz y Su Sol Banda
        (5530.7, 5622.5, '98f5a27d', 95.1, 1.0),  # What You Won't Do for Love — Bobby Caldwell
        (5622.5, 5634.0, 'e3411b7d', 4.42, 1.0),  # Love from the Sun — Elements of Life
        (5634.0, 5640.5, 'e3411b7d', 58.9, 1.0),  # Love from the Sun — Elements of Life
        (5640.5, 5668.5, 'e3411b7d', 79.73, 1.0),  # Love from the Sun — Elements of Life
        (5668.5, 5763.5, 'e3411b7d', 122.05, 1.0),  # Love from the Sun — Elements of Life
        (5763.5, 5865.0, 'e3411b7d', 392.58, 0.9999),  # Love from the Sun — Elements of Life
        (5865.0, 6068.0, 'ea24e08c', 69.75, 0.9986),  # Glad to Know You (Todd Terje Re-Edit) — Chaz Jankel
        (6068.0, 6274.0, '10acab71', 5.2, 1.004),  # Hold Tight — Change
        (6274.0, 6491.5, 'd2c9bbfb', 0.0, 0.9956),  # I'm a Sucker for Your Love — Teena Marie
        (6503.3, 6746.0, '207ca455', 0.0, 1.0352),  # Don't Send Me Away — Garfield Fleming
        (6752.6, 6828.2, '0a612c0a', 0.0, 0.9998),  # Think Twice (4hero Remix) — Gilles Peterson’s Havana Cultura Band
        (6828.2, 6926.0, '0a612c0a', 128.88, 0.9999),  # Think Twice (4hero Remix) — Gilles Peterson’s Havana Cultura Band
        (6926.0, 7231.75, '076a49f6', 4.56, 1.0),  # Smile — Jamiroquai
    ],
    # 皆您电台「Radio On-U」50 分钟混音节目(整条流 3004.699s, 游戏 TRACK 只给
    # 节目 hash b339be6c，不暴露其中单曲)。以下表由节目整轨音频
    # (radio_on_u_mix_full.awc)对游戏隐藏单曲做离线音频指纹逐段比对得到：
    #   (节目内开始秒, 节目内结束秒, 单曲 id, 该时刻曲内偏移秒, 曲内播放速率)
    # 节目存在硬切/局部跳接/淡入淡出叠混和轻微变速；未列出的空档是主持人口播、
    # 台宣以及两段无法匹配到游戏曲库的达布/雷鬼段落（故意留空 = 清空歌词）。
    (0x2d31ab60, 'b339be6c'): [
        (11.59, 146.5, 'd8879bf4', 0.0, 0.99973),    # Ragnampaiza Version — The Revolutionaries
        (146.5, 157.0, 'd8879bf4', 161.4, 1.0),      # Ragnampaiza Version（跳接后半段）
        (157.03, 385.9, '4b7c7484', 0.0, 0.98977),   # Silly Games — Janet Kay
        (537.4, 724.27, 'bc0e26cb', 0.0, 1.00335),   # Big Ship — Freddie McGregor
        (724.27, 891.0, '786a3346', 0.0, 1.0),       # Jah Jah Dub The Conqueror
        (891.0, 1057.42, 'eadfa7ec', 15.45, 1.00605),  # Everything I Own — Ken Boothe
        (1057.42, 1244.5, '1a6fa8b2', 0.0, 1.00005),  # Mr. Cop — Gregory Isaacs
        (1244.5, 1443.83, '786b2596', 6.17, 1.00002),  # Under Mi Sleng Teng — King Jammy
        (1443.84, 1562.0, '6a0823dd', 0.0, 1.0),     # Black Panta — Lee Perry & The Upsetters
        (1562.0, 1605.8, '6a0823dd', 139.55, 1.0),   # Black Panta（跳接段）
        (1605.8, 1627.1, '6a0823dd', 226.25, 1.0),   # Black Panta（跳接到结尾）
        (1630.14, 1806.0, '6bc31067', 0.0, 1.01242),  # I Am In Love — Jennifer Lara
        (1842.0, 2009.39, 'onu_louisa', 0.0, 1.0),   # Caught You In A Lie — Louisa Mark（混音另版，见 _BUILTIN_TRACKS）
        (2009.39, 2189.98, '2938ad71', 0.0, 1.0),    # Hurt So Good — Susan Cadogan
        (2189.98, 2364.51, 'c9ee0656', 0.0, 1.0),    # Frontline Dub — Creation Rebel
        (2364.51, 2527.7, '202d908d', 0.0, 1.0),     # Dub Inspector — Adrian Sherwood
        (2527.7, 2788.0, '1e91087b', 0.0, 1.00017),  # I'm So Sorry — Carroll Thompson
        (2802.02, 2971.0, 'a7cd8184', 0.0, 0.99998),  # Skylarking — Horace Andy
    ],
}

# 节目混音里与游戏曲库单曲版本对不上、但有同一首歌歌词的段落：用混音音频本身
# 离线听写（whisper large-v3-turbo，带歌词提示词取词级时间戳）对齐后手工整理的
# 内嵌曲目，不经字幕包数据库。item 结构同 _track 返回值：
# (title, artist, instrumental, duration, [(开始秒, 结束秒, 原文, 译文, None), ...])
_BUILTIN_TRACKS = {
    # 皆您电台第 1842.0–2009.39 秒（节目 30:42–33:29）：混音放的是另一版
    # 《Caught You In A Lie》（比游戏隐藏单曲慢、也更短，所以指纹对不上）。
    'onu_louisa': (
        'Caught You In A Lie', 'LOUISA MARK', False, 167.4,
        [
            (0.9, 12.5, 'You said she was your cousin', '说她是你的表亲', None),
            (12.5, 24.8, "But I found out that she wasn't", '但我发现她并不是', None),
            (25.5, 34.8, "Two cousins don't kiss", '两个表亲哪会接吻', None),
            (34.8, 38.7, 'Especially like this', '更不会吻成这样', None),
            (38.7, 45.6, "Oh, but I'm afraid", '哦，可恐怕', None),
            (45.6, 52.6, 'I caught you in a lie', '你的谎言被我拆穿了', None),
            (52.6, 59.2, "Oh, but I'm afraid", '哦，可恐怕', None),
            (59.2, 78.3, 'I caught you in a lie', '你的谎言被我拆穿了', None),
            (78.3, 100.9, 'Never thought that I would see the day that you would deceive me',
             '我从没想过，竟会等到有一天你会这样欺骗我', None),
            (100.9, 106.2, 'I had faith in you', '我曾那么信任你', None),
            (106.2, 112.8, 'I thought that you were true', '我以为你是真心的', None),
            (112.8, 119.8, "Oh, but I'm afraid", '哦，可恐怕', None),
            (119.8, 126.9, 'I caught you in a lie', '你的谎言被我拆穿了', None),
            (126.9, 133.3, "Oh, but I'm afraid", '哦，可恐怕', None),
            (133.3, 141.2, 'I caught you in a lie', '你的谎言被我拆穿了', None),
            (141.2, 148.0, 'I even went out of my way', '我甚至费尽心思', None),
            (148.0, 151.7, 'To treat you nice, but', '只想对你好，可', None),
            (151.7, 154.4, "it doesn't pay", '到头来全白费', None),
            (154.4, 158.0, 'She wore my clothes', '她穿着我的衣服', None),
            (158.0, 161.3, 'To take you out', '和你出门约会', None),
            (161.3, 164.4, "I'd been a fool", '我真是个彻头彻尾的傻瓜', None),
            (164.4, 167.4, 'without a doubt', '这一点毫无疑问', None),
        ],
    ),
}

class ProbeMusic:
    def __init__(self, resource, state_path=None):
        self.database = Path(resource.database).resolve()
        self.subtitles = Path(resource.subtitles).resolve() if resource.subtitles else None
        if state_path is None:
            state_path = resolve_probe_state(Path(__file__).resolve().parents[2])
        self.state_path = Path(state_path)
        self._state_mtime = None
        self._state = None
        self._track_cache = {}
        self._db = None
        self._sub_db = None
        self._pack_path = Path(__file__).resolve().parents[2] / 'gtasub_subs.pack.sqlite'
        self._pack_db = None
        self._pack_tracks = None
        self._stream_tracks = None
        self._program_stations = None
        self._program_durs = None
        self._last_good = 0.0
        self._last_snapshot = None
        self._last_ns = 0
        self._last_track = 0
        self._blocked_track = 0
        self._blocked_ns = 0

    def close(self):
        for db in (self._db, self._sub_db, self._pack_db):
            if db is not None:
                try:
                    db.close()
                except Exception:
                    pass
        self._db = self._sub_db = self._pack_db = None

    def _open(self):
        if self._pack_db is None and self._pack_path.is_file():
            self._pack_db = sqlite3.connect(self._pack_path.as_uri() + '?mode=ro', uri=True)
        if self._sub_db is None and self.subtitles is not None and self.subtitles.is_file():
            self._sub_db = sqlite3.connect(self.subtitles.as_uri() + '?mode=ro', uri=True)
        if self._db is None and self._pack_db is None and self.database.is_file():
            self._db = sqlite3.connect(self.database.as_uri() + '?mode=ro', uri=True)

    def _read_state(self):
        try:
            st = self.state_path.stat()
            if self._state_mtime != st.st_mtime_ns:
                self._state = json.loads(self.state_path.read_text('utf-8'))
                self._state_mtime = st.st_mtime_ns
            return self._state
        except (OSError, ValueError):
            return self._state

    def _track(self, track_hex):
        builtin = _BUILTIN_TRACKS.get(track_hex)
        if builtin is not None:
            return builtin
        cached = self._track_cache.get(track_hex)
        if cached is not None:
            return cached
        self._open()
        row = None
        if self._pack_db is not None:
            try:
                if self._pack_tracks is None:
                    blob = self._pack_db.execute("SELECT data FROM track_data WHERE cat='music'").fetchone()
                    if blob:
                        self._pack_tracks = {
                            r[0]: (r[1], r[2], r[3])
                            for r in json.loads(zlib.decompress(blob[0]).decode('utf-8'))
                        }
                    else:
                        self._pack_tracks = {}
                row = self._pack_tracks.get(track_hex)
            except (sqlite3.Error, ValueError, zlib.error):
                row = None
        if row is None and self._db is not None:
            row = self._db.execute('SELECT title, duration, info FROM tracks WHERE id=?', (track_hex,)).fetchone()
        if not row:
            self._track_cache[track_hex] = False
            return None
        title, duration, info = row
        try:
            meta = json.loads(info or '{}')
        except ValueError:
            meta = {}
        if not isinstance(meta, dict):
            meta = {}
        title_text = str(meta.get('title') or title or track_hex).strip()
        artist = str(meta.get('artist') or '').strip()
        instrumental = meta.get('instrumental') is True
        cues = []
        if self._pack_db is not None:
            try:
                row = self._pack_db.execute(
                    "SELECT data FROM cues WHERE cat='music' AND audio_id=?", (track_hex,)).fetchone()
                if row:
                    rows = json.loads(zlib.decompress(row[0]).decode('utf-8'))
                    cues = [(float(a), float(b), src or '', zh or '', None) for a, b, src, zh in rows]
            except (sqlite3.Error, ValueError, zlib.error):
                cues = []
        elif self._sub_db is not None:
            rows = self._sub_db.execute(
                'SELECT a, b, src, zh FROM subtitle_cue WHERE audio_id=? ORDER BY a, b', (track_hex,)).fetchall()
            # Keep tuple layout compatible with music.song_snapshot: (a, b, original, translation, dur)
            cues = [(float(a), float(b), src or '', zh or '', None) for a, b, src, zh in rows]
        item = (title_text, artist, instrumental, float(duration or 0), cues)
        self._track_cache[track_hex] = item
        return item

    def _program_song(self, station_id, track_hex, program_pos):
        entries = _PROGRAM_SONGS.get((station_id, track_hex))
        if not entries or program_pos < 0:
            return None
        for start, end, tid, offset, rate in entries:
            if start <= program_pos < end:
                item = self._track(tid)
                if not item:
                    return None
                position = offset + (program_pos - start) * rate
                return tid, max(0.0, position)
        return None

    def _ensure_program_map(self):
        if self._program_stations is not None:
            return
        self._open()
        mapping = {}
        durs = {}
        if self._pack_db is not None:
            try:
                rows = self._pack_db.execute(
                    'SELECT s.stream, s.sig, p.station, p.duration_ms FROM program_stem s '
                    'JOIN radio_programs p ON p.addr = s.addr').fetchall()
                for stream, sig, station, dur in rows:
                    key = (int(stream), int(sig))
                    st = int(station)
                    mapping.setdefault(key, set()).add(st)
                    durs.setdefault(key, {}).setdefault(st, set()).add(int(dur) / 1000.0)
            except sqlite3.Error:
                mapping = {}
                durs = {}
        self._program_stations = mapping
        self._program_durs = durs

    def _entry_durs_for_station(self, stream, sig, station_id):
        """某条活动流对应当前电台哪些节目时长（秒）；sigs=0 的行是流级兜底映射。"""
        durs = self._program_durs or {}
        dd = durs.get((stream, sig), {}).get(station_id)
        if dd:
            return dd
        return durs.get((stream, 0), {}).get(station_id)

    def _song_channel_playing(self, state, station_id=None, track_length=None):
        """当前 TRACK/CLOCK 对应的歌曲流是否真的在输出。

        playing[] 里同时会出现别的电台/环境广播的流；同一支广告节目 addr 还可能被
        多个电台共享。只要有一条活动通道的播放位置和当前歌曲 clock 对齐，就说明
        玩家自己的电台仍在放这首歌，不能因为别的电台在放共享广告就掐掉歌词。
        但插播广告时下一首歌的 clock 从 0 走，广告流位置可能恰好与 clock 对齐；
        如果这条流映射到当前台另一个时长的节目，就不是歌曲流本身，不能算作歌曲在播。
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
        if station_id and track_length and track_length > 0:
            self._ensure_program_map()
        for entry in plays:
            try:
                t = int(entry.get('t') if entry.get('t') is not None else now_tick)
                p = float(entry.get('p') or 0)
            except (AttributeError, TypeError, ValueError):
                continue
            if now_tick and (now_tick - t > 3 or now_tick - t < -1):
                continue
            if abs(p - clock_ms) <= 1500.0:
                if station_id and track_length and track_length > 0:
                    try:
                        stream = int(entry.get('s'))
                        sig = int(entry.get('g'))
                    except (AttributeError, TypeError, ValueError):
                        return True
                    dd = self._entry_durs_for_station(stream, sig, station_id)
                    if dd and all(abs(d - float(track_length)) > 0.15 for d in dd):
                        continue
                return True
        return False

    def _active_program_playing(self, state, station_id):
        """True when an active audio channel maps to a radio program of this station.

        GTA radio switches TRACK/CLOCK/LENGTH to the NEXT song while an inserted
        ad/talk program is still audibly playing. AudioProbe playing[] exposes the
        real active channel stream, so suppress song lyrics during that window.
        """
        self._ensure_program_map()
        track_len = 0.0
        try:
            track_len = float(state.get('length') or 0)
        except (TypeError, ValueError):
            track_len = 0.0
        if self._song_channel_playing(state, station_id, track_len):
            return False
        plays = state.get('playing')
        if not isinstance(plays, list) or not plays or not station_id:
            return False
        if not self._program_stations:
            return False
        try:
            now_tick = int(state.get('tick') or 0)
        except (TypeError, ValueError):
            now_tick = 0
        for entry in plays:
            try:
                t = int(entry.get('t') if entry.get('t') is not None else now_tick)
                stream = int(entry.get('s'))
                sig = int(entry.get('g'))
            except (AttributeError, TypeError, ValueError):
                continue
            if now_tick and (now_tick - t > 3 or now_tick - t < -1):
                continue
            key = (stream, sig)
            dd = self._entry_durs_for_station(stream, sig, station_id)
            if dd:
                if track_len > 0 and all(abs(d - track_len) <= 0.15 for d in dd):
                    continue  # 与 TRACK 同时长的节目流就是当前歌曲本身
                return True
        return False

    def _ensure_stream_map(self):
        """stream hash -> 单曲 id；曲库 game_recording.audio[].stream 与 WAVE_POOL 流头一致。"""
        if self._stream_tracks is not None:
            return
        self._open()
        mapping = {}
        if self._pack_db is not None:
            try:
                blob = self._pack_db.execute(
                    "SELECT data FROM track_data WHERE cat='music'").fetchone()
                rows = json.loads(zlib.decompress(blob[0]).decode('utf-8')) if blob else []
                for aid, _title, _dur, meta_raw in rows:
                    try:
                        meta = json.loads(meta_raw or '{}')
                    except (TypeError, ValueError):
                        continue
                    for audio in ((meta.get('game_recording') or {}).get('audio') or []):
                        try:
                            stream = int(str(audio.get('stream') or ''), 16)
                        except (TypeError, ValueError):
                            continue
                        if stream in mapping and mapping[stream] != aid:
                            mapping[stream] = None  # 哈希碰撞，宁可不认
                        else:
                            mapping[stream] = aid
            except (sqlite3.Error, ValueError, zlib.error):
                mapping = {}
        self._stream_tracks = mapping

    def _world_snapshot(self, state, now_us):
        """步行/场景音响：没有玩家自己的电台时，用绑定了语音通道的活跃流识别歌曲。"""
        plays = state.get('playing')
        if not isinstance(plays, list) or not plays:
            return None
        self._ensure_stream_map()
        if not self._stream_tracks:
            return None
        try:
            now_tick = int(state.get('tick') or 0)
        except (TypeError, ValueError):
            now_tick = 0
        candidates = {}
        for entry in plays:
            try:
                if int(entry.get('b') or 0) != 1:
                    continue  # 仅后台预读/未绑定出声的通道不能拿来报歌
                t = int(entry.get('t') if entry.get('t') is not None else now_tick)
                if now_tick and (now_tick - t > 4 or now_tick - t < -1):
                    continue
                stream = int(entry.get('s'))
                pos = float(entry.get('p') or 0) / 1000.0
            except (AttributeError, TypeError, ValueError):
                continue
            tid = self._stream_tracks.get(stream)
            if tid:
                candidates.setdefault(tid, []).append(pos)
        if len(candidates) != 1:
            return None  # 同时有多路不同歌曲时不猜，避免串台
        track_hex, positions = next(iter(candidates.items()))
        item = self._track(track_hex)
        if not item:
            return None
        position = min(positions)
        duration = max(float(item[3] or 0), position)
        if not item[4] or position < 0 or position > duration + 2.0:
            return None
        return self._snapshot_from_item(track_hex, item, position, duration,
                                        False, True, now_us)

    def _snapshot_from_item(self, track_hex, item, position, length,
                            own_radio, native_audible, now_us):
        title, artist, instrumental, duration, cues = item
        duration = max(duration, length)
        if not cues or position > duration + 2.0:
            return None
        following = bisect_right(cues, position, key=lambda cue: cue[0])

        def has_text(i):
            return any((text or '').strip() for text in cues[i][2:4])

        current = next((i for i in range(following - 1, -1, -1)
                        if position < cues[i][1] and has_text(i)), -1)
        if current >= 0:
            indices = range(max(0, current - 1), min(len(cues), current + 2))
        else:
            before = next((i for i in range(following - 1, -1, -1) if has_text(i)), None)
            after = next((i for i in range(following, len(cues)) if has_text(i)), None)
            indices = [i for i in (before, after) if i is not None]
        window = []
        for i in indices:
            a, b, original, translation, _ = cues[i]
            window.append(dict(index=i, start_seconds=a, end_seconds=b,
                               original=lyric_text(original), translation=lyric_text(translation)))
        remaining = max(0.0, duration - position)
        self._last_snapshot = dict(
            title=title, artist=artist, instrumental=instrumental, audio_id=track_hex,
            current_index=current, cues=window, position_seconds=round(position, 3),
            native_own=own_radio, native_audible=native_audible,
            playout_us=now_us, valid_until_us=round(now_us + remaining * 1_000_000))
        return self._last_snapshot

    def snapshot(self, now_us=None):
        """Return a music snapshot dict, or None when no radio song is playing."""
        now_us = int(now_us if now_us is not None else time.perf_counter_ns() // 1000)
        state = self._read_state()
        if not isinstance(state, dict):
            return None
        try:
            age = time.time() - self.state_path.stat().st_mtime
        except OSError:
            return None
        if age > 2.5:
            return None
        station_id = int(state.get('ns') or 0)
        track = int(state.get('track') or 0)
        # 切台：旧电台的歌曲 hash 常在新电台真正开始前还残留一两帧，
        # 检测到 station 变了而 track 还是上一首时，先把旧歌封掉，避免旧歌词挂在新电台上。
        if station_id and self._last_ns and station_id != self._last_ns and track and track == self._last_track:
            self._blocked_track = track
            self._blocked_ns = self._last_ns
        if station_id:
            self._last_ns = station_id
        if track and track != self._blocked_track:
            self._blocked_track = 0
        if track:
            self._last_track = track
        if track and track == self._blocked_track and station_id != self._blocked_ns:
            return None
        if not station_id or not state.get('started'):
            return self._world_snapshot(state, now_us)
        if state.get('retune') and state.get('tuned') != state.get('ns'):
            return None
        position = float(state.get('clock', -1))
        length = float(state.get('length', 0))
        track_hex = f'{track:08x}' if track > 0 else ''
        item = self._track(track_hex) if track_hex else None
        if item:
            if self._active_program_playing(state, station_id):
                return None
            if position < 0 or length <= 0 or position > length + 2.0:
                return None
        else:
            # 节目/混音流没有单曲 hash（如全球FM的 Gilles Peterson 节目）。
            # playing[] 里其他活动歌曲流属于别的电台，不能拿来兜底，否则会显示完全不相关的歌词；
            # 只按节目时间表匹配已知单曲。
            matched = self._program_song(station_id, track_hex, position)
            if not matched:
                return None
            track_hex, position = matched
            item = self._track(track_hex)
            if not item:
                return None
            length = max(float(item[3] or 0), position)
        # 是否玩家自己放的：车内电台，或步行用耳机听电台（步行时 station/on 为 0，
        # 但玩家自己的耳机电台仍会给出 ns + started）；下车后电台停止时 started 会变 0
        try:
            own_radio = bool((int(state.get('ns') or 0) and state.get('started'))
                             or (state.get('station') and state.get('on')
                                 and int(state.get('station')) == int(state.get('ns') or 0)))
        except (TypeError, ValueError):
            own_radio = False
        # 游戏里真的有一条电台音频流在输出（不是下车/停播后残留的全局电台时钟）
        plays = state.get('playing')
        native_audible = isinstance(plays, list) and len(plays) > 0
        return self._snapshot_from_item(track_hex, item, position, length,
                                        own_radio, native_audible, now_us)