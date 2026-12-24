"""Native ViceHook speech events -> GtaSub police / NPC captions.

AudioProbe.asi appends one JSON line per new speech context to
AudioProbe.speech.  We resolve (voice, partial, take) through the VSNAT03
catalog and drive captions from the event arrival time.
"""
import glob
import json
import math
import mmap
import os
import re
import sqlite3
import struct
import time
import zlib
from pathlib import Path

from .probe_catalog import Catalog, STREAM_MASK, default_catalog_path
from .probe_state import resolve_probe_state

DEFAULT_CATALOG = ''
NPC_MAX_DIST = 8.0  # 米：原生版默认只显示玩家 8 米内的路人闲聊（可由 GAMESUB_NPC_DIST 覆盖，<=0 为不限）
try:
    _nd = float(os.environ.get('GAMESUB_NPC_DIST', '8') or 8)
    NPC_MAX_DIST = _nd if _nd > 0 else float('inf')
except ValueError:
    pass
# 已入组/聚焦锁定的组也必须实时检测范围：超过普通可见范围（默认 8 米）就停，
# 不再因为“曾经入组”而豁免距离检查（否则说话人走远后仍会出听不见的幻听字幕）。
NPC_ADMITTED_MAX_DIST = NPC_MAX_DIST
# 同时只关注几组路人闲聊：按声源坐标把 4.5 米内的说话人归为同一组，默认最多 3 组，0=不限
NPC_LANES = 3          # 路人字幕固定车道数：npc / npc2 / npc3
NPC_MAX_GROUPS = 3
try:
    _ng = int(os.environ.get('GAMESUB_NPC_GROUPS', '3') or 3)
    NPC_MAX_GROUPS = _ng if _ng > 0 else 0
except ValueError:
    pass
NPC_GROUP_RADIUS = 4.5
# 一个闲聊组最多收几个声音身份：实际游戏里有 2 人对话带一个旁边搭话的，上限 2 会把第三个人
# 挡到新组（同组却换车道）。放宽到 3；第 3 个人必须紧贴刚说话的人（2.5 米内、4 秒内接话），
# 避免把路过的或旁边另一组的人吸进来。
NPC_GROUP_MAX_SPEAKERS = 3
NPC_GROUP_NEAR_RADIUS = 2.5
NPC_GROUP_NEAR_JOIN_SEC = 4.0
# 同一段对话的组身份保留久一点：跟着路人走时他可能隔十几秒才说下一句，
# 不能因为这段空档就换新组、从路人1重新编号。
NPC_GROUP_TTL = 60.0
# 内部最多跟踪 16 组；不再按 NPC_MAX_GROUPS 把正在跟的那组删掉，
# 否则旁边路过的人一说话，他的字幕会断、下一句又从路人1重新编号。
NPC_KEEP_GROUPS = max(16, NPC_MAX_GROUPS if NPC_MAX_GROUPS else 16)
# 原生版方位聚焦：不再用固定的左右角度窗口硬切（人可能在中心略偏右，也可能因站位/镜头偏差落在左右 20° 内）。
# 改为“锁定目标”：在镜头前方 FOCUS_CAPTURE_DEG 范围内，选离镜头中心方向最近的那一路正在说话的 NPC，
# 只显示这个人的字幕；左右都兼容，旁边的人仍然会被过滤。35° 已排除侧面路人（实测旁边约 60~100°）。
FOCUS_CAPTURE_DEG = 55.0
# 前方捕获范围内没有正在说话的组时，若玩家身边这个距离内就有正在说话的组，直接锁最近那组：
# 解决“就站在说话人旁边/身后一点，横向差一点角度就超出锥角”导致选不到、锁空组的问题。
FOCUS_NEAR_FALLBACK_DIST = 10.0
# 身边兜底只兜“前方半球”（侧面/略偏后），完全在身后的（夹角接近 180°）仍过滤，避免把背后路人锁成目标。
FOCUS_NEAR_FALLBACK_DEG = 90.0
# 锁定组连续没人说话超过这个时长，就释放并重新锁定当前正前方正在说话的组；
# 防止长按聚焦时原来那组聊完散了，一直死锁在空组上导致后面谁说话都没字幕。组内说话时的
# 几秒停顿小于这个值，不会中途换组。
FOCUS_GROUP_SILENCE_SEC = 4.0
# 松开聚焦后再按、或目标组暂时没说话时，按“人/组”而不是“当前谁正在开口”来找：
# 记住上一组 45 秒，按最后说话位置参与选组；刚刚说过话随后安静下来的组 20 秒内也还能按位置锁定。
# 这样跟着一组人走、他们隔十几秒再聊下一段，聚焦仍然认他们，不会被正前方插话的旁人抢走。
FOCUS_REMEMBER_SEC = 45.0
FOCUS_RECENT_SILENT_SEC = 20.0
# 附近这么多米内、最近 FOCUS_RECENT_SILENT_SEC 秒内说过话的组都算“镜头可以锁的人”（含句间停顿的组）
FOCUS_RECENT_GROUP_DIST = 15.0
# 句间停顿/刚说完（此刻没在出字幕）的组选组时偏离角加这么多惩罚：明显正对着时仍选它，稍微偏点就让给正在说话的组
FOCUS_SILENT_PENALTY_DEG = 12.0
FOCUS_REMEMBER_BONUS_DEG = 8.0
FOCUS_RECENT_SILENT_PENALTY_DEG = 5.0
FOCUS_RETARGET_MARGIN_DEG = 8.0
# 走近说话人以后，横向差半米就可能是 60°~80°，不再按 35° 硬切：
# 上一轮锁定的组还在身边 FOCUS_REMEMBER_KEEP_DIST 米内就继续认；没锁过但正前方没人时，身边 FOCUS_CLOSE_ACTIVE_DIST 米内正在说话的组兜底。
FOCUS_REMEMBER_KEEP_DIST = 6.0
# 刚松开后在这个时间内快速再按：如果刚才锁的组还在前方说话，就换到下一组前方的对话（可循环换）
FOCUS_CYCLE_SEC = 3.0
# 已经聚焦锁定（或刚松开记住）的那一组也受普通路人可见范围限制；
# 说话人超出范围（听不见）后同样停掉，不再额外放宽。
FOCUS_LOCKED_MAX_DIST = NPC_MAX_DIST


def focus_delta_deg(hx, hy, aim):
    """说话人相对镜头的水平夹角（度，右侧为负、左侧为正）；无有效方向返回 None。"""
    if aim is None:
        return None
    if math.hypot(hx, hy) <= 0.05:
        return 0.0
    a_sp = math.degrees(math.atan2(-hx, hy))
    a_aim = math.degrees(math.atan2(-aim[0], aim[1]))
    return (a_sp - a_aim + 180.0) % 360.0 - 180.0


def focus_in_cone(hx, hy, aim):
    """是否在聚焦捕获范围内（仅用于没有其它候选时的保底/测试）。"""
    d = focus_delta_deg(hx, hy, aim)
    return d is None or abs(d) <= FOCUS_CAPTURE_DEG
# 语音事件扫描间隔：worker 仍按 80ms 取字幕缓存，但只按这个频率去读语音文件/状态/重算字幕。
# 从 80ms 放宽到 400ms：扫描和 JSON 解析次数约降到 1/5，同时 NPC/警用字幕自然延后一点，不再提前抢话。
SPEECH_SCAN_INTERVAL = 0.12
# 按住聚焦期间只临时加快到约 8Hz，让方位过滤跟得上准星转动；松开立即恢复 0.4s 空闲节奏。
FOCUS_SCAN_INTERVAL = 0.12
# AudioProbe 语音事件要连续确认约 160ms 才落盘；电台主持人时间轴从事件出现时起算，
# 需要把这 160ms 确认延迟补回，否则主持人字幕会整段晚于声音。
RADIO_HOOK_CONFIRM_SEC = 0.16
# 所有说话人（不限于聚焦目标）字幕该消失时，若被打断/突然停话，额外在屏幕上多停留这么久再清掉。
CAPTION_END_HOLD_SEC = 0.3
# 新对话如果从短句开头，先不显示；等同一组出现正常完整句再开始显示。
# 同组停话超过这个间隔后再次开口，也算一段新对话。
DIALOGUE_NEW_GAP_SEC = 8.0
# 一句路人字幕在音频分段结束后，至少给这么久的阅读停留；拥挤场景里也不能被下一组立刻顶掉。
NPC_READ_HOLD_MAX_SEC = 3.8


def reading_hold_seconds(text):
    """按当前字幕长度估算阅读停留，短句子也保留最低时间，避免字幕条快速跳动。"""
    n = len((text or '').strip())
    return max(1.2, min(NPC_READ_HOLD_MAX_SEC, 1.05 + 0.075 * n))


def is_short_line(text):
    """判断是不是“短句开头”：中文约 10 个字以内（含几字完整短句，不只是语气词），英文约 5 个词以内。"""
    t = (text or '').strip()
    if not t:
        return True
    cjk = sum(1 for ch in t if '\u4e00' <= ch <= '\u9fff')
    if cjk > 0:
        core = re.sub(r'[\s\W_]+', '', t, flags=re.UNICODE)
        return len(core) <= 10
    words = re.findall(r"[A-Za-z0-9']+", t)
    return len(words) <= 5

# catalog Category: NPC=0 OFFICER=1 CENTRAL=2 HELI=3 AVIATION=4 OFFICER_RADIO=5
POLICE_KINDS = {1, 2, 3, 4, 5}
ROLE_BY_KIND = {1: 'officer', 5: 'officer', 2: 'dispatcher', 3: 'air_dispatch', 4: 'air_dispatch'}
# 警频纯应答/回执短句（整句只说“收到/明白/好的/Copy that”这类）不出字幕；
# 必须整句都是回执才算，带后续内容的（“收到，正在前往现场”）照常出字幕。
_ACK_TOKEN = (
    r'(?:收到了?|明白了?|了解了?|知道了?|好的?|好嘞|行(?:吧|了)?|可以|没问题|嗯+|哦+'
    r'|okay|ok|copy(?:\s+that)?|roger(?:\s+that)?|received|acknowledged|affirmative'
    r'|ten[-\s]?four|10[-\s]?4|got\s+it|understood|i\s+copy|all\s+right|alright|sure|yeah|yes|yep)'
)
POLICE_ACK_RE = re.compile(
    r'^\s*(?:' + _ACK_TOKEN + r'[\s，,。.！!、…~～]*)+$', re.I)

def is_police_ack(cues):
    zh = ' '.join((c[2] or '').strip() for c in cues if len(c) > 2 and c[2])
    en = ' '.join((c[3] or c[2] or '').strip() for c in cues if len(c) > 3 and (c[3] or c[2]))
    if not zh and not en:
        return False
    # 中英两边都得是纯回执才过滤；任意一边还有实际内容就放行。
    if zh and not POLICE_ACK_RE.match(zh):
        return False
    if en and not POLICE_ACK_RE.match(en):
        return False
    return True


def audio_context(value):
    value = (value * 9) & 0xFFFFFFFF
    value ^= value >> 11
    return (value * 32769) & 0xFFFFFFFF


def audio_candidate(partial, take):
    if not partial or not take or take > 9999:
        return 0
    h = partial
    for c in ('_%02u' % take).encode():
        h = ((h + c) * 1025) & 0xFFFFFFFF
        h ^= h >> 6
    return audio_context(h) & STREAM_MASK


def resolve_police_subtitles(root):
    """Find the currently active police subtitle DB from the latest resource manifest."""
    root = Path(root)
    manifests = []
    for pat in ('resources.gtasub.*.json', 'resources.json'):
        manifests.extend(Path(p) for p in glob.glob(str(root / pat)))
    manifests.sort(key=lambda p: p.stat().st_mtime if p.is_file() else 0, reverse=True)
    for mp in manifests:
        try:
            data = json.loads(mp.read_text('utf-8'))
            for res in data.get('resources', []):
                if res.get('id') not in ('police_unified', 'police'):
                    continue
                subs = res.get('subtitles') or {}
                rel = subs.get('zh-Hans') or subs.get('default')
                if rel:
                    p = root / rel
                    if p.is_file():
                        return p
        except (OSError, ValueError, TypeError):
            continue
    # 原生精简包不带完整警察识别库，只带当前版本的 unified.subtitles.zh-Hans.sqlite
    found = []
    for p in (root / 'police').glob('*/unified.subtitles.zh-Hans.sqlite'):
        try:
            found.append((p.stat().st_mtime, p))
        except OSError:
            pass
    if found:
        found.sort(reverse=True)
        return found[0][1]
    fallback = root / 'police' / 'unified.subtitles.zh-Hans.sqlite'
    return fallback


class ProbeSpeech:
    def __init__(self, state_path=None, catalog_path=None):
        if state_path is None:
            state_path = resolve_probe_state(Path(__file__).resolve().parents[2])
        self.state_path = Path(state_path)
        self.speech_path = self.state_path.with_suffix('.speech')
        self.lookup_path = self.state_path.with_suffix('.lookups')
        self.aim_path = self.state_path.with_name('AudioProbe.aim')
        root = Path(__file__).resolve().parents[2]
        self._pack_path = root / 'gtasub_subs.pack.sqlite'
        self._pack_db = None
        self.catalog_path = catalog_path or default_catalog_path()
        self.cat = None
        try:
            # 需要 catalog 来解析 AudioProbe.lookups 的调度中心/空中单位（kind 2/3/4）以及兜底字幕
            if Path(self.catalog_path).is_file():
                self.cat = Catalog(self.catalog_path)
        except Exception:
            self.cat = None
        self._bank_size_map = {}
        # 纯警用 AWC 的 bank 没有 voice -> bank 映射（voices 表只收了带 kind0 的 bank）。
        # 这些 bank 的台词只能按 stream hash 回查，首次需要时再枚举 bank 列表。
        self._police_bank_list = None
        self._police_voice_bank = {}
        if self.cat is not None:
            try:
                off = self.cat.banks_off
                slots_off = self.cat.slots_off
                view = self.cat.view
                for bi in range(self.cat.banks_n):
                    b = struct.unpack_from('<8I', view, off + 40 * bi)
                    cnt, base = b[0], b[7]
                    if cnt <= 0 or base + cnt > self.cat.slots_n:
                        continue
                    first = self.cat.entry(slots_off, base)[1]
                    rec = self.cat.read(first) if first != 0xffffffff else None
                    if rec and rec[0] in (1, 2, 3, 4, 5):
                        # 用 (count,size,minHash) 三元组定位音频库；仅用 (count,size) 会撞上大量通用 AWC 头
                        self._bank_size_map.setdefault((b[0], b[1], b[2]), []).append(bi)
            except Exception:
                self._bank_size_map = {}
        self._offset = None
        self._last_seq = 0
        self._probe_tick = None
        self._lookup_offset = None
        self._lookup_partial = b''
        self._lookup_seen = {}
        self._audio_seen = {}
        self._pending_lookup = {}
        # 实际说话事件里带 query、但没有等到通道绑定 play 的调度语音（stream -> (mono, seq)）
        self._deferred_dispatch = {}
        self._police_starts = []
        self._partial = b''
        self._events = []
        self._radio_events = []
        self._radio_cues = None
        self._radio_cue_by_aid = None
        self._radio_st_cues = None
        self._radio_voice_stream = None
        self._radio_stream_stations = None
        self._radio_meta = None
        self._radio_state_key = None
        self._radio_st_name = None
        self._radio_last_st = None
        self._radio_switched = False
        self._radio_pending = []
        self._map_db = None
        self._local_db = {}
        try:
            mp = os.environ.get('GAMESUB_PROBE_MAP', '') or str(root / 'probe_map.sqlite')
            if Path(mp).is_file():
                self._map_db = sqlite3.connect(Path(mp).resolve().as_uri() + '?mode=ro', uri=True)
        except Exception:
            self._map_db = None
        self._sub_paths = {
            'npc': root / 'npc' / 'subtitles.zh-Hans.sqlite',
            'police': resolve_police_subtitles(root),
        }
        # 与完整引擎共用的路人角色身份表：audio_id -> voiceKey（分人/固定标签）
        self._speaker_keys = {}
        try:
            sk_path = root / 'npc' / 'speaker_keys.json'
            if sk_path.is_file():
                self._speaker_keys = json.loads(sk_path.read_text('utf-8'))
        except Exception:
            self._speaker_keys = {}
        self._groups = {}
        self._next_gid = 1
        self._slot_groups = [None] * NPC_LANES   # 三条路人字幕车道的固定组（同一组说话时始终留在同一条车道）
        self._group_lane = {}              # 组 -> 上次所在车道；同组暂停后回来优先回到原车道
        self._slot_last_pos = [None] * NPC_LANES  # 每条车道最后一句的 (坐标, 到期us)，读完停留期间也能判断玩家是否已走远
        self._pos_key = None
        self._pos = None
        self._aim = None
        self._focus_path = Path(os.environ.get('GAMESUB_FOCUS_STATE', '') or (root.parent / 'native-focus.state'))
        self._focus_key = None
        self._focus_on = False
        self._focus_check_t = 0.0
        self._focus_prev = False
        # 一次按住聚焦期间只锁定一个说话人（voice+附近坐标）；中途别人插话/自己短暂停顿都不换目标，
        # 松开聚焦才清空。避免以前每帧重新选“离准星最近的人”导致目标字幕被顶掉/闪没。
        self._focus_target = None
        self._focus_target_gid = None
        self._focus_target_last_seen = 0.0
        self._focus_remember = None
        self._focus_log_key = None
        self._aim_file_key = None
        self._aim_file = None
        self._range_drop = False
        self._range_drop_slots = set()
        self._next_scan_t = 0.0
        self._cached_caps = []
        self._cached_range_drop = False
        self._cached_drop_slots = set()
        self._cap_hold = {}      # key -> {cap, until}：字幕消失后按阅读时长短暂停留
        self._slot_read_until = [0.0] * NPC_LANES
        self._slot_shown_pres = [None] * NPC_LANES
        self._talk_state = {}    # gid -> {shown, last_mono}：新对话短句开头先压住，出现正常句后开始显示

    def close(self):
        if self.cat is not None:
            try:
                self.cat.mm.close()
                self.cat.f.close()
            except Exception:
                pass
            self.cat = None
        for db in list(self._local_db.values()) + ([self._map_db] if self._map_db is not None else []) + ([self._pack_db] if self._pack_db is not None else []):
            try:
                db.close()
            except Exception:
                pass
        self._local_db = {}
        self._map_db = None
        self._pack_db = None

    def _pack_cues(self, audio_id):
        if self._pack_db is None:
            if not self._pack_path.is_file():
                return None
            self._pack_db = sqlite3.connect(self._pack_path.as_uri() + '?mode=ro', uri=True)
        try:
            row = self._pack_db.execute(
                "SELECT data FROM cues WHERE cat='speech' AND audio_id=?", (audio_id,)).fetchone()
        except sqlite3.Error:
            return []
        if not row:
            return []
        rows = json.loads(zlib.decompress(row[0]).decode('utf-8'))
        return [(float(a), float(b), zh or '', src or '') for a, b, zh, src in rows]

    def _local_cues(self, source_kind, audio_id):
        if not audio_id:
            return []
        if self._pack_path.is_file():
            packed = self._pack_cues(audio_id)
            if packed is not None:
                return packed
        db = self._local_db.get(source_kind)
        if db is None:
            p = self._sub_paths.get(source_kind)
            if p is None or not p.is_file():
                return []
            db = sqlite3.connect(p.resolve().as_uri() + '?mode=ro', uri=True)
            self._local_db[source_kind] = db
        try:
            rows = db.execute(
                'SELECT a, b, src, zh FROM subtitle_cue WHERE audio_id=? ORDER BY a, b',
                (audio_id,)).fetchall()
        except sqlite3.Error:
            return []
        return [(float(a), float(b), zh or '', src or '') for a, b, src, zh in rows]

    def _pure_police_banks(self):
        """枚举未被 voices 表收录的纯警用 bank（首个槽位为 kind 1/4/5）。
        与 voices 表任一映射无关，只用于 catalog_speech 找不到 voice 时的最后兜底；
        因此不会改变正常语音路径。"""
        cached = self._police_bank_list
        if cached is not None:
            return cached
        out = []
        cat = self.cat
        if cat is not None:
            try:
                mapped = set()
                for i in range(cat.voices_n):
                    e = cat.entry(cat.voices_off, i)
                    if e and e[1] < cat.banks_n:
                        mapped.add(e[1])
                seen = set()
                for group in self._bank_size_map.values():
                    for bi in group:
                        if bi in seen:
                            continue
                        seen.add(bi)
                        b = cat.bank(bi)
                        cnt, base = b[0], b[7]
                        if cnt <= 0 or base + cnt > cat.slots_n:
                            continue
                        first = cat.entry(cat.slots_off, base)[1]
                        rec = cat.read(first) if first != 0xffffffff else None
                        if rec and rec[0] in (1, 4, 5):
                            out.append((bi, bi not in mapped, cnt, base))
            except Exception:
                out = []
        self._police_bank_list = out
        return out

    def _pure_police_fallback(self, voice, stream):
        """voice 不在 catalog.voices 表时，按 stream hash 在纯警用 bank 中找台词。
        同一句台词可能同时存在于多个版本 bank（例如 585/586），优先复用这个 voice
        最近命中的 bank，否则选未映射 bank 中编号最小的一条，保证同一句稳定不跳变。"""
        cat = self.cat
        if cat is None:
            return None
        cands = []
        try:
            for bi, unmapped, cnt, base in self._pure_police_banks():
                slot = cat.lookup(cat.slots_off + 8 * base, cnt, stream & STREAM_MASK, STREAM_MASK)
                if not slot or slot[1] == 0xffffffff:
                    continue
                rec = cat.read(slot[1])
                if not rec or rec[0] not in (1, 4, 5) or not rec[1]:
                    continue
                cues = [(a / 1000.0, b / 1000.0, zh or '', orig or '')
                        for a, b, zh, orig in rec[1] if (zh or orig)]
                if cues:
                    cands.append((bi, unmapped, slot[1], rec[0], cues))
        except Exception:
            return None
        if not cands:
            return None
        want = self._police_voice_bank.get(voice)
        chosen = next((c for c in cands if c[0] == want), None)
        if chosen is None:
            chosen = min(cands, key=lambda c: (not c[1], c[0]))
        self._police_voice_bank[voice] = chosen[0]
        return chosen[2], chosen[3], chosen[4]

    def _placeholder_fallback(self, voice, stream):
        """路人贴身反应短句（如撞到人时的 Hey!/Whoa!）在 catalog 里当前 voice 的槽位是占位符
        （addr=0xffffffff，没有自己的字幕记录），但同一 stream 在其他 voice 下有同义变体。
        只有确认「该 voice 的 bank 里确实有这个 stream，只是地址为空」才回退，普通缺条目仍返回 None。
        回退结果按 NPC 闲聊处理，绝不送进警用通道。
        """
        # 应激/反应短句没有自己的字幕就直接不显示，不再拿同流其他语音的译文兜底。
        return None
        cache = getattr(self, '_bark_fallback', None)
        if cache is None:
            cache = self._bark_fallback = {}
        if stream in cache:
            return cache[stream]
        res = None
        cat = self.cat
        try:
            if self._pack_db is None and self._pack_path.is_file():
                self._pack_db = sqlite3.connect(self._pack_path.as_uri() + '?mode=ro', uri=True)
            if cat is not None and self._pack_db is not None and self._map_db is not None:
                e = cat.lookup(cat.voices_off, cat.voices_n, voice, 0xffffffff)
                if e and e[1] < cat.banks_n:
                    b = struct.unpack_from('<8I', cat.view, cat.banks_off + 40 * e[1])
                    cnt, base = b[0], b[7]
                    hit = False
                    live = False
                    for i in range(cnt):
                        sh, sa = cat.entry(cat.slots_off + 8 * base, i)
                        if (sh & STREAM_MASK) == stream:
                            hit = True
                            if sa != 0xffffffff:
                                live = True
                                break
                    if hit and not live:
                        rows = self._pack_db.execute(
                            'SELECT addr FROM speech_addr WHERE stream=? ORDER BY voice LIMIT 64', (stream,)).fetchall()
                        for (a,) in rows:
                            row = self._map_db.execute(
                                'SELECT kind, source_kind, audio_id FROM speech WHERE addr=?', (a,)).fetchone()
                            if not row:
                                continue
                            # 占位槽回退只用于路人闲聊反应短句；警用 bank（kind=1）的
                            # 巡逻/无线电口白绝不能当成路人台词塞进附近闲聊组。
                            if int(row[0] or 0) != 0:
                                continue
                            cues = self._local_cues(row[1], row[2])
                            if cues:
                                res = (cues, row[2])
                                break
        except sqlite3.Error:
            res = None
        cache[stream] = res
        return res

    def _read_new(self):
        try:
            st = self.speech_path.stat()
        except OSError:
            return
        if self._offset is None:
            # 新 worker 启动时从文件尾部开始，不重放历史语音
            self._offset = st.st_size
            return
        if st.st_size < self._offset:
            self._offset = 0
        if st.st_size == self._offset:
            return
        try:
            with self.speech_path.open('rb') as f:
                f.seek(self._offset)
                data = f.read(st.st_size - self._offset)
            self._offset = st.st_size
        except OSError:
            return
        data = self._partial + data
        lines = data.split(b'\n')
        self._partial = lines.pop()
        for line in lines:
            if not line.strip():
                continue
            try:
                item = json.loads(line.decode('utf-8', 'replace'))
            except ValueError:
                continue
            self._add_event(item)

    def _read_lookup_new(self):
        try:
            st = self.lookup_path.stat()
        except OSError:
            return
        if self._lookup_offset is None:
            self._lookup_offset = st.st_size
            return
        if st.st_size < self._lookup_offset:
            self._lookup_offset = 0
        if st.st_size == self._lookup_offset:
            return
        try:
            with self.lookup_path.open('rb') as f:
                f.seek(self._lookup_offset)
                data = f.read(st.st_size - self._lookup_offset)
            self._lookup_offset = st.st_size
        except OSError:
            return
        data = self._lookup_partial + data
        lines = data.split(b'\n')
        self._lookup_partial = lines.pop()
        for line in lines:
            if not line.strip():
                continue
            try:
                item = json.loads(line.decode('utf-8', 'replace'))
            except ValueError:
                continue
            self._add_lookup_event(item)

    def _resolve_lookup_text(self, item):
        """强签名三元组定位音频库，用 hash 找到 slot 并读取 catalog 字幕。"""
        if self.cat is None or not self._bank_size_map:
            return None
        try:
            hdr = item.get('h')
            if not isinstance(hdr, list) or len(hdr) < 5:
                return None
            sig = (int(hdr[2]) & 0xffffffff, int(hdr[3]) & 0xffffffff, int(hdr[4]) & 0xffffffff)
            h = int(item.get('hash') or 0) & STREAM_MASK
        except (TypeError, ValueError):
            return None
        if not h:
            return None
        banks = self._bank_size_map.get(sig)
        if not banks:
            return None
        try:
            idx = int(item.get('idx') if item.get('idx') is not None else -1)
        except (TypeError, ValueError):
            idx = -1
        for bi in banks:
            rec = None
            slot = None
            try:
                b = struct.unpack_from('<8I', self.cat.view, self.cat.banks_off + 40 * bi)
                # 普通警员库存在多个库共用同一 (count,size,minHash) 签名的情况，
                # 此时槽位索引 idx 比 hash 更能唯一定位到正确的那个库。
                if 0 <= idx < b[0]:
                    sh, sa = self.cat.entry(self.cat.slots_off + 8 * b[7], idx)
                    if sa == 0xffffffff or (sh & STREAM_MASK) != h:
                        continue
                    rec = self.cat.read(sa)
                    slot = (sh, sa)
                else:
                    slot = self.cat.lookup(self.cat.slots_off + 8 * b[7], b[0], h, STREAM_MASK)
                    if not slot or slot[1] == 0xffffffff:
                        continue
                    rec = self.cat.read(slot[1])
            except Exception:
                continue
            if rec and rec[0] in POLICE_KINDS:
                cues = [(a / 1000.0, b_ / 1000.0, zh or '', orig or '')
                        for a, b_, zh, orig in rec[1] if (zh or orig)]
                if cues:
                    bank_rec = self.cat.bank(bi)
                    audio_id = 'audio_%x_%08x' % (bank_rec[8], slot[0] & STREAM_MASK)
                    return rec[0], cues, slot[1], audio_id
        return None

    def _emit_dispatch_resolved(self, resolved, occurrence, seq=0, live=False):
        """把一条已解析的调度语音挂进字幕/警情事件；lookup play 与直出说话事件共用去重。"""
        kind, cues, addr, audio_id = resolved
        now = time.perf_counter()
        last = self._lookup_seen.get(addr)
        if last is not None and now - last < 0.4:
            return False
        shared = self._audio_seen.get(audio_id)
        if shared is not None and now - shared < 5.0:
            return False
        self._lookup_seen[addr] = now
        self._audio_seen[audio_id] = now
        if len(self._lookup_seen) > 512:
            cutoff = now - 30.0
            self._lookup_seen = {k: v for k, v in self._lookup_seen.items() if v > cutoff}
        if len(self._audio_seen) > 512:
            cutoff = now - 30.0
            self._audio_seen = {k: v for k, v in self._audio_seen.items() if v > cutoff}
        self._events.append(dict(
            seq=seq, kind=kind, cues=cues, start=now,
            audio_id=audio_id, voice='dispatch_%08x' % addr,
            dist=None, gid=None, ack=is_police_ack(cues),
            live=bool(live), dispatch=True))
        if kind in POLICE_KINDS:
            self._police_starts.append(dict(
                audio_id=audio_id, kind=kind, start=now,
                occurrence=occurrence,
                dispatch=True))
        return True

    def _dispatch_query_event(self, item):
        """调度语音直出事件（voice=7adf9b10, partial=0, query=流号）作为播放证据。

        AudioProbe 的通道扫描有时把真正在播的调度流当成未绑定通道（只写 DISPSKIP），
        不会写 lookup play；但说话钩子已经实际触发并带 query。这里用 query 关联最近一次
        已解析的 dispatch lookup，避免完全依赖 play 而漏整句字幕。
        """
        try:
            query = int(item.get('query') or 0)
            partial = int(item.get('partial') or 0)
            take = int(item.get('take') or 0)
        except (TypeError, ValueError):
            return False
        if not query or partial or not take:
            return False
        try:
            dist = float(item.get('dist'))
        except (TypeError, ValueError):
            dist = -1.0
        if dist >= 0:
            return False
        stream = query & STREAM_MASK
        seq = int(item.get('seq') or 0)
        now = time.perf_counter()
        chosen = None
        for key, (ts, resolved) in list(self._pending_lookup.items()):
            if key[3] != stream or now - ts > 600.0:
                continue
            if chosen is None or ts > chosen[0]:
                chosen = (ts, resolved)
        if chosen is None:
            self._deferred_dispatch[stream] = (now, seq)
            if len(self._deferred_dispatch) > 128:
                self._deferred_dispatch = {k: v for k, v in self._deferred_dispatch.items()
                                           if now - v[0] <= 10.0}
            return False
        self._deferred_dispatch.pop(stream, None)
        self._emit_dispatch_resolved(
            chosen[1], 'speechq:%08x:%d' % (stream, int(now * 1000)),
            seq=seq, live=True)
        return True

    def _add_lookup_event(self, item):
        if self.cat is None or not self._bank_size_map:
            return
        try:
            hdr = item.get('h')
            if not isinstance(hdr, list) or len(hdr) < 5:
                return
            h2, h3, h4 = int(hdr[2]) & 0xffffffff, int(hdr[3]) & 0xffffffff, int(hdr[4]) & 0xffffffff
            h = int(item.get('hash') or 0) & STREAM_MASK
            idx = int(item.get('idx') or 0)
        except (TypeError, ValueError):
            return
        if not h:
            return
        ev = item.get('ev')
        now = time.perf_counter()
        # 新协议：lookup 只登记待确认；AudioProbe 扫描到调度音频库真正占用出声通道后才写 play。
        # 旧格式（无 ev、无 act 或旧 rva 格式）不直接出字幕，避免再次被后台预读误触发。
        if ev == 'lookup':
            key = (h2, h3, h4, h, idx)
            resolved = self._resolve_lookup_text(item)
            if resolved is not None:
                self._pending_lookup[key] = (now, resolved)
                deferred = self._deferred_dispatch.pop(h, None)
                if deferred is not None and now - deferred[0] <= 5.0:
                    seq = deferred[1] if len(deferred) > 1 else 0
                    self._emit_dispatch_resolved(
                        resolved, 'speechq:%08x:%d' % (h, int(now * 1000)),
                        seq=seq, live=bool(seq))
            if len(self._pending_lookup) > 512:
                cutoff = now - 600.0
                self._pending_lookup = {k: v for k, v in self._pending_lookup.items() if v[0] > cutoff}
            return
        if ev != 'play':
            return
        key = (h2, h3, h4, h, idx)
        pending = self._pending_lookup.pop(key, None)
        if pending is not None and now - pending[0] <= 600.0:
            resolved = pending[1]
        else:
            resolved = self._resolve_lookup_text(item)
            if resolved is None:
                return
        kind, cues, addr, audio_id = resolved
        start = time.perf_counter()
        self._emit_dispatch_resolved(
            resolved, 'lookup:%08x:%d' % (addr, int(start * 1000)))

    def _radio_metadata(self):
        if self._radio_meta is not None:
            return self._radio_meta
        try:
            p = self._pack_path.with_name('radio_stations.json')
            self._radio_meta = json.loads(p.read_text('utf-8')) if p.is_file() else {}
        except Exception:
            self._radio_meta = {}
        return self._radio_meta

    def _current_station_name(self):
        """当前玩家所选电台名；所有电台流同时存在时，靠电台名把主持人台词限定在当前台。"""
        try:
            st = self.state_path.stat()
            key = (st.st_mtime_ns, st.st_size)
            if key != self._radio_state_key:
                self._radio_state_key = key
                data = json.loads(self.state_path.read_text('utf-8'))
                ns = int(data.get('ns') or 0)
                meta = self._radio_metadata() or {}
                ent = (meta.get('stations') or {}).get('%08x' % ns) or {}
                self._radio_st_name = ent.get('name') if isinstance(ent, dict) else None
        except Exception:
            pass
        return self._radio_st_name

    def _ensure_radio_cues(self):
        """电台主持人串场/介绍词/停台等短句的字幕（按音频流号索引）。"""
        if self._radio_cues is not None:
            return self._radio_cues
        cues = {}
        by_aid = {}
        try:
            if self._pack_db is None and self._pack_path.is_file():
                self._pack_db = sqlite3.connect(self._pack_path.as_uri() + '?mode=ro', uri=True)
            if self._pack_db is not None:
                for audio_id, data in self._pack_db.execute("SELECT audio_id, data FROM cues WHERE cat='radio'"):
                    key = audio_id.rsplit('_', 1)[-1].lower()
                    try:
                        arr = json.loads(zlib.decompress(data).decode('utf-8'))
                    except Exception:
                        continue
                    cl = []
                    for c in arr:
                        if not c or len(c) < 4:
                            continue
                        try:
                            a, b = float(c[0]), float(c[1])
                        except (TypeError, ValueError):
                            continue
                        src, zh = (c[2] or ''), (c[3] or '')
                        if b > a and (str(src).strip() or str(zh).strip()):
                            cl.append((a, b, str(src), str(zh)))
                    if cl:
                        cues[key] = (audio_id, cl)
                        by_aid[audio_id] = cl
        except Exception:
            cues = {}
            by_aid = {}
        self._radio_cues = cues
        self._radio_cue_by_aid = by_aid
        return cues

    def _ensure_radio_st_cues(self):
        """按“电台名 -> 流号 -> [(voice, audio_id, cues, station), ...]”精确索引。

        同一个 29 位流号在不同电台语音库里会重复（如 19177667 在每个台都是不同的
        主持人 intro）。只按流号索引会把别台的台词顶掉或误判成别台，必须按当前
        电台取条目；同一电台有多组声线时再用 voice 区分。
        """
        if self._radio_st_cues is not None:
            return self._radio_st_cues, self._radio_voice_stream, self._radio_stream_stations
        self._ensure_radio_cues()
        by_aid = self._radio_cue_by_aid or {}
        meta = self._radio_metadata() or {}
        raw = meta.get('station_cues') or {}
        st_cues = {}
        voice_stream = {}
        stream_stations = {}
        for station, smap in raw.items():
            if not isinstance(smap, dict):
                continue
            for stream, items in smap.items():
                if not isinstance(items, list):
                    items = [items]
                for pair in items:
                    try:
                        aid, voice = pair[0], pair[1]
                    except Exception:
                        continue
                    cl = by_aid.get(aid)
                    if not cl:
                        continue
                    vh = str(voice or '').lower()
                    rec = (vh, aid, cl, station)
                    sh = stream.lower()
                    st_cues.setdefault(station, {}).setdefault(sh, []).append(rec)
                    if vh:
                        old = voice_stream.get((vh, sh))
                        if old is None:
                            voice_stream[(vh, sh)] = rec
                        elif old is not False and old[1] != aid:
                            voice_stream[(vh, sh)] = False
                    stream_stations.setdefault(sh, set()).add(station)
        self._radio_st_cues = st_cues
        self._radio_voice_stream = voice_stream
        self._radio_stream_stations = stream_stations
        return st_cues, voice_stream, stream_stations

    @staticmethod
    def _radio_pick_entry(entries, voice_hex):
        if not entries:
            return None
        if voice_hex:
            for rec in entries:
                if rec[0] and rec[0] == voice_hex:
                    return rec
            # 条目自带声线信息但和本次语音声线对不上：这是别台的预读，不能退回第一条
            if any(rec[0] for rec in entries):
                return None
        return entries[0]

    def _radio_event(self, item):
        """语音钩子里的非空间化电台语音：query 低 29 位就是电台音频流号。"""
        try:
            query = int(item.get('query') or 0)
        except (TypeError, ValueError):
            query = 0
        if not query:
            return False
        try:
            dist = float(item.get('dist'))
        except (TypeError, ValueError):
            dist = -1.0
        if dist >= 0:
            return False
        stream = query & STREAM_MASK
        sh = '%08x' % stream
        try:
            voice = int(item.get('voice') or 0)
        except (TypeError, ValueError):
            voice = 0
        vh = '%08x' % voice
        st_cues, voice_map, stream_stations = self._ensure_radio_st_cues()
        legacy = self._ensure_radio_cues()
        st_name = self._current_station_name()
        chosen = None
        # 1) voice+stream 全局唯一时直接确定条目（同台多声线也能区分）
        vrec = voice_map.get((vh, sh))
        if vrec:
            chosen = vrec
        # 2) 用当前电台 + 流号精确取条目，不再按单台名单过滤
        if chosen is None and st_name:
            chosen = self._radio_pick_entry((st_cues.get(st_name) or {}).get(sh), vh)
        # 3) 不在 station_cues 里的旧/通用电台条目：沿用旧索引兜底
        legacy_hit = None
        if chosen is None and sh not in stream_stations:
            legacy_hit = legacy.get(sh)
            if legacy_hit is not None:
                chosen = ('', legacy_hit[0], legacy_hit[1], None)
        if chosen is None and sh not in stream_stations and legacy_hit is None:
            return False
        if st_name and self._radio_last_st is not None and st_name != self._radio_last_st:
            self._radio_events = []
            self._radio_switched = True
        if st_name:
            self._radio_last_st = st_name
        names = [chosen[3]] if chosen and chosen[3] else []
        if not names:
            names = list((self._radio_metadata().get('cues') or {}).get(sh) or [])
        if not names:
            names = sorted(stream_stations.get(sh) or [])
        if chosen is not None:
            audio_id, cues, ent_st = chosen[1], chosen[2], chosen[3]
        else:
            audio_id, cues, ent_st = '', [], None
        now = time.perf_counter()
        # 同一段主持人音频在句间停顿超过探针 700ms 重复间隔时，语音钩子会把同一个流
        # 再上报一次。不能把它当成新一段从 0 开始计时，否则停顿多久，后面的字幕就整体慢多久。
        for evs in (self._radio_events, self._radio_pending):
            for ev in reversed(evs):
                if audio_id:
                    same = ev.get('audio_id') == audio_id
                else:
                    same = (not ev.get('audio_id')) and ev.get('stream') == sh
                if not same:
                    continue
                ev_cues = ev.get('cues') or []
                ev_end = ev_cues[-1][1] if ev_cues else 0.0
                if now - ev['start'] <= ev_end + 0.5 or (not ev_cues and now - ev['start'] <= 3.0):
                    if audio_id and st_name and ent_st == st_name:
                        ev['st'] = st_name
                        ev['cues'] = cues
                        ev['names'] = [st_name]
                    return True
        entry = dict(audio_id=audio_id, cues=cues, start=now - RADIO_HOOK_CONFIRM_SEC,
                     voice=vh, stream=sh, st=None, names=list(names))
        direct = False
        if st_name and audio_id:
            if ent_st:
                direct = (ent_st == st_name)
            else:
                direct = (not names) or (st_name in names)
        if direct:
            entry['st'] = st_name
            self._radio_events.append(entry)
            if len(self._radio_events) > 16:
                del self._radio_events[:-16]
            return True
        if names:
            # 调台瞬间 state 里的 ns 还停留在旧台/尚未就绪，或这是别台的预读语音：
            # 先挂起，只有 state 真的同步到台词所属台才在海报阶段放行。
            self._radio_pending.append(entry)
            if len(self._radio_pending) > 16:
                del self._radio_pending[:-16]
            return True
        return False

    def take_radio_clear(self):
        flag = self._radio_switched
        self._radio_switched = False
        return flag

    def radio_caption(self, now_us=None):
        """当前正在播报的电台主持人短句，直接进电台主字幕车道。"""
        now = time.perf_counter()
        cur_st = self._current_station_name()
        if cur_st:
            if self._radio_last_st is None:
                self._radio_last_st = cur_st
            elif cur_st != self._radio_last_st:
                self._radio_last_st = cur_st
                self._radio_events = []
                self._radio_switched = True
                return None
        if self._radio_pending:
            st_cues, _, _ = self._ensure_radio_st_cues()
            keep_p = []
            for p in self._radio_pending:
                rec = None
                if cur_st:
                    rec = self._radio_pick_entry((st_cues.get(cur_st) or {}).get(p.get('stream') or ''), p.get('voice') or '')
                if rec is not None and rec[3] == cur_st:
                    p['audio_id'], p['cues'], p['st'] = rec[1], rec[2], cur_st
                    p['names'] = [cur_st]
                    if not any(ev.get('audio_id') == rec[1] for ev in self._radio_events):
                        self._radio_events.append(p)
                elif now - p['start'] <= 2.5:
                    keep_p.append(p)
            self._radio_pending = keep_p
        evs = self._radio_events
        if not evs:
            return None
        keep = []
        for ev in evs:
            end = ev['cues'][-1][1] if ev['cues'] else 0.0
            if cur_st and ev.get('st') and ev.get('st') != cur_st:
                continue
            if now - ev['start'] <= end + 0.8:
                keep.append(ev)
        self._radio_events = keep
        for ev in reversed(keep):
            elapsed = now - ev['start']
            for (a, b, src, zh) in ev['cues']:
                if a <= elapsed < b:
                    if not (src.strip() or zh.strip()):
                        continue
                    if now_us is None:
                        now_us = int(now * 1_000_000)
                    return dict(
                        source=src, translation=zh, audio_id=ev['audio_id'], state='LOCKED',
                        valid_until_us=int((now + max(0.0, b - elapsed)) * 1_000_000), playout_us=now_us,
                        source_kind='radio', channel='radio', priority=100,
                        capture_timestamp=now, cue_start_seconds=a, cue_end_seconds=b,
                        offset_seconds=elapsed, matched_offset_seconds=elapsed, speaker='',
                        confidence=1.0, voice='', view='', speaker_role='',
                        source_text=src, translated_text=zh)
        return None

    def _add_event(self, item):
        evt = str(item.get('event') or '')
        if evt == 'move':
            move_of = int(item.get('move_of') or 0)
            if move_of:
                try:
                    sx = float(item.get('sx') or 0.0)
                    sy = float(item.get('sy') or 0.0)
                    sz = float(item.get('sz') or 0.0)
                except (TypeError, ValueError):
                    return
                if sx or sy or sz:
                    for ev in reversed(self._events):
                        if ev.get('seq') == move_of:
                            ev['pos'] = (sx, sy, sz)
                            try:
                                md = float(item.get('dist'))
                                if md == md and 0.0 <= md <= 1000.0:
                                    ev['dist'] = md
                            except (TypeError, ValueError):
                                pass
                            break
            return
        if evt == 'stop':
            stop_of = int(item.get('stop_of') or 0)
            if stop_of:
                now_m = time.perf_counter()
                for ev in reversed(self._events):
                    if ev.get('seq') == stop_of:
                        ev['stop_mono'] = now_m
                        break
            return
        if self.cat is None and not self._pack_path.is_file():
            return
        seq = int(item.get('seq') or 0)
        if seq and seq <= self._last_seq:
            # 探针重载后 seq 从 1 重新计数（speech 文件是追加写的）：旧会话的 _last_seq 很大，
            # 不能把新会话的第一批事件当重复全丢掉；检测到 seq 跳回开头就重置游标收下它。
            if seq <= 2 or self._last_seq - seq >= 64:
                self._last_seq = 0
            else:
                return
        if seq:
            self._last_seq = seq
        # 非空间化电台主持人语音：query 低 29 位直接对应电台字幕包的音频流号
        if self._radio_event(item):
            return
        # 调度语音直出事件（partial=0）没有走普通 partial 路径；用 query 关联 dispatch lookup 兜底
        if self._dispatch_query_event(item):
            return
        voice = int(item.get('voice') or 0)
        partial = int(item.get('partial') or 0)
        take = int(item.get('take') or 0)
        if not voice or not partial or not take:
            return
        stream = audio_candidate(partial, take)
        if self.cat is not None:
            addr = self.cat.catalog_speech(voice, stream)
        else:
            addr = None
            try:
                if self._pack_db is None:
                    self._pack_db = sqlite3.connect(self._pack_path.as_uri() + '?mode=ro', uri=True)
                row = self._pack_db.execute(
                    'SELECT addr FROM speech_addr WHERE voice=? AND stream=?', (voice, stream)).fetchone()
                addr = row[0] if row else None
            except sqlite3.Error:
                addr = None
        kind = None
        cues = []
        audio_id = None
        bark = False
        if addr is None:
            # 纯警用 bank 没有 voice->bank 映射：按 stream hash 找到同一句的警用台词
            pure = self._pure_police_fallback(voice, stream) if self.cat is not None else None
            if pure is not None:
                addr, kind, cues = pure
        if addr is None:
            # 当前 voice 的 bank 对这个 stream 只有占位槽：按同 stream 的已有译文当路人反应短句显示
            fb = self._placeholder_fallback(voice, stream)
            if fb is not None:
                cues, audio_id = fb
                kind = 0
                addr = -1
                bark = True
            else:
                return
        # 优先走 catalog -> 本地 audio_id 映射，字幕文本从我们自己的库读
        if kind is None and self._map_db is not None:
            try:
                row = self._map_db.execute(
                    'SELECT kind, source_kind, audio_id FROM speech WHERE addr=?', (addr,)).fetchone()
            except sqlite3.Error:
                row = None
            if row:
                kind, source_kind, audio_id = row
                cues = self._local_cues(source_kind, audio_id)
        if not cues and kind is None and self.cat is not None and addr != -1:
            # 本地库没有映射时，才退回 catalog 里冻结的字幕兜底
            rec = self.cat.read(addr)
            if not rec:
                return
            kind, raw_cues = rec
            cues = [(a / 1000.0, b / 1000.0, zh or '', orig or '')
                    for a, b, zh, orig in raw_cues if (zh or orig)]
            audio_id = None
        if not cues or kind is None:
            return
        dist = item.get('dist')
        try:
            dist = float(dist) if dist is not None and float(dist) >= 0 else None
        except (TypeError, ValueError):
            dist = None
        pos = None
        try:
            sx, sy, sz = float(item['sx']), float(item['sy']), float(item['sz'])
            # 探针拿不到声源坐标时会写 dist=-1 且 sx=sy=sz=0，这不是世界原点，必须当作“无坐标”
            if sx == sx and sy == sy and sz == sz and not (sx == 0.0 and sy == 0.0 and sz == 0.0):
                pos = (sx, sy, sz)
        except (KeyError, TypeError, ValueError):
            pos = None
        # 远处路人的语音不直接丢弃：仍保留事件直到说完，玩家中途走进范围时还能补出字幕。
        # 远距离事件先不分组，等真正进入范围再分组，避免远处路人占用闲聊组名额。
        cur_pos = self._player_pos()
        ev_dist0 = dist
        if kind not in POLICE_KINDS and cur_pos is not None and pos is not None:
            dx0 = pos[0] - cur_pos[0]
            dy0 = pos[1] - cur_pos[1]
            dz0 = pos[2] - cur_pos[2]
            ev_dist0 = (dx0 * dx0 + dy0 * dy0 + dz0 * dz0) ** 0.5
        voice_key = self._speaker_keys.get(str(audio_id)) if audio_id else None
        # 同一个反应短句被旁边几个人同时喊出来时按短句合并成一组，只占一条字幕车道
        voice_out = ('bark:%s' % audio_id) if (bark and audio_id) else (voice_key or ('%08x' % voice))
        gid = None
        gdist = None
        if kind not in POLICE_KINDS and (ev_dist0 is None or ev_dist0 <= NPC_MAX_DIST):
            gid = self._assign_group(voice_out, pos, dist)
            gdist = ev_dist0
        start = time.perf_counter()
        if kind in POLICE_KINDS and audio_id:
            shared = self._audio_seen.get(audio_id)
            if shared is not None and start - shared < 5.0:
                return
            self._audio_seen[audio_id] = start
            if len(self._audio_seen) > 512:
                cutoff = start - 30.0
                self._audio_seen = {k: v for k, v in self._audio_seen.items() if v > cutoff}
        self._events.append(dict(
            seq=seq, kind=kind, cues=cues, start=start,
            audio_id=audio_id or ('%08x_%02u' % (voice, take)),
            voice=voice_out, dist=dist, gid=gid, gdist=gdist, pos=pos,
            ack=is_police_ack(cues) if kind in POLICE_KINDS else False,
            dispatch=(dist is None) if kind in POLICE_KINDS else False))
        if kind in POLICE_KINDS and audio_id:
            self._police_starts.append(dict(
                audio_id=audio_id, kind=kind, start=start,
                occurrence='speech:%d:%s' % (seq, audio_id),
                dispatch=(dist is None)))

    def take_police_starts(self):
        """取出自上次调用以来新确认播放的警用语音，供警用卡片状态机消费。"""
        out = self._police_starts
        self._police_starts = []
        return out

    def _assign_group(self, key, pos, dist=None):
        """按「同一说话人 或 声源相距 <=4.5 米」把路人归到同一组闲聊；内部保留 NPC_KEEP_GROUPS 组、最长 60 秒。"""
        now = time.perf_counter()
        for gid in [g for g, v in self._groups.items() if now - v['last'] > NPC_GROUP_TTL]:
            del self._groups[gid]
            self._group_lane.pop(gid, None)
            self._talk_state.pop(gid, None)
        gid = None
        for g, v in self._groups.items():
            if key in v['keys']:
                gid = g
                break
        # 还没凑满上限的组可以按位置吸收新说话人；一个闲聊组最多 NPC_GROUP_MAX_SPEAKERS 个声音。
        # 否则街上人多时，4.5 米范围会把隔壁好几组人连锁并进同一组，出现路人1、2、3…一直往上加。
        # 并且只允许并入最近 12 秒内还在说话的组，避免把早已结束的旧组重新并起来。
        # 位置只用于给「新声音」和「刚开口的单独一人」配对，并且每次开口都会刷新该说话人的最新坐标；
        # 玩家走动不影响这里（比较的是两个路人彼此的位置），已经配好对的组之后直接认声音，不再看距离。
        if gid is None and pos is not None:
            best = NPC_GROUP_RADIUS * NPC_GROUP_RADIUS
            x, y, z = pos
            for g, v in self._groups.items():
                nkeys = len(v['keys'])
                if nkeys >= NPC_GROUP_MAX_SPEAKERS:
                    continue
                # 第 2 个人沿用 4.5 米/12 秒；第 3 个人必须紧贴刚说话的人，
                # 且是紧接在 4 秒内开口，防止路人经过或被另一组吸进来。
                if nkeys == 1:
                    if now - v['last'] > 12.0:
                        continue
                    limit = NPC_GROUP_RADIUS
                else:
                    if now - v['last'] > NPC_GROUP_NEAR_JOIN_SEC:
                        continue
                    limit = NPC_GROUP_NEAR_RADIUS
                pts_t = v.get('pt_t') or {}
                for k2, (px, py, pz) in v['pts'].items():
                    if now - pts_t.get(k2, 0.0) > 15.0:
                        continue
                    d2 = (x - px) ** 2 + (y - py) ** 2 + (z - pz) ** 2
                    if d2 <= limit * limit and d2 < best:
                        best = d2
                        gid = g
        # 没在 4.5 米内找到人，但附近有一个刚说完、还没配对的单人会话：按“接话”时间配对。
        # 这样两人边走边聊、坐标刷新跟不上或被别人隔开时，第二个人仍能接到同一组，不会另开新组。
        if gid is None:
            recent = [(v['last'], g) for g, v in self._groups.items()
                      if len(v['keys']) == 1 and 0.0 <= now - v['last'] <= 6.0]
            if recent:
                recent.sort(reverse=True)
                gid = recent[0][1]
        if gid is None:
            gid = self._next_gid
            self._next_gid += 1
            self._groups[gid] = dict(keys=set(), pts={}, pt_t={}, last=now, dist=None)
        g = self._groups[gid]
        g['last'] = now
        g['keys'].add(key)
        if not isinstance(g.get('pt_t'), dict):
            g['pt_t'] = {}
        if pos is not None:
            g['pts'][key] = pos
            g['pt_t'][key] = now
        if dist is not None:
            g['dist'] = dist
        if len(self._groups) > NPC_KEEP_GROUPS:
            old = min(self._groups, key=lambda k: self._groups[k]['last'])
            del self._groups[old]
            self._group_lane.pop(old, None)
            self._talk_state.pop(old, None)
        return gid

    def _focus_active(self):
        """原生版聚焦开关由 HUD 进程写 native-focus.state；文件不存在按关闭处理。
        关着的时候也最多每 0.08 秒看一次文件，按下/松开约一个 worker 周期内生效。"""
        now = time.monotonic()
        if not self._focus_on and self._focus_check_t and now - self._focus_check_t < 0.08:
            return False
        self._focus_check_t = now
        try:
            st = self._focus_path.stat()
            key = (st.st_mtime_ns, st.st_size)
            if key != self._focus_key:
                self._focus_key = key
                txt = self._focus_path.read_text('utf-8', errors='ignore').strip().lower()
                self._focus_on = txt in ('on', '1', 'true')
        except OSError:
            self._focus_key = None
            self._focus_on = False
        return self._focus_on

    def _player_pos(self):
        """读 AudioProbe.state 里的玩家实时坐标与镜头水平前向；旧版探针没有字段时返回 None。"""
        try:
            st = self.state_path.stat()
            key = (st.st_mtime_ns, st.st_size)
            if key == self._pos_key:
                return self._pos
            self._pos_key = key
            data = json.loads(self.state_path.read_text('utf-8'))
            # 探针每次加载（重开游戏/回主菜单再进）tick 从 1 重新计数：说明新的一局开始了，
            # speech 文件是追加写的且 seq 也从 1 重来，必须清掉上一局的 _last_seq，
            # 否则新局事件全被当成“seq 重复”丢掉，路人字幕一条都不会出。
            try:
                tk = int(data.get('tick'))
            except (TypeError, ValueError):
                tk = None
            if tk is not None:
                prev_tk = getattr(self, '_probe_tick', None)
                if prev_tk is not None and tk < prev_tk:
                    self._on_probe_restart()
                self._probe_tick = tk
            if data.get('posok'):
                self._pos = (float(data.get('px', 0.0)), float(data.get('py', 0.0)), float(data.get('pz', 0.0)))
            else:
                self._pos = None
            aim = None
            if data.get('camok'):
                try:
                    fx = float(data.get('fx', 0.0))
                    fy = float(data.get('fy', 0.0))
                    n = math.hypot(fx, fy)
                    if n > 1e-4 and fx == fx and fy == fy:
                        aim = (fx / n, fy / n)
                except (TypeError, ValueError):
                    aim = None
            self._aim = aim
        except Exception:
            self._pos = None
            self._aim = None
        return self._pos

    def _on_probe_restart(self):
        """探针重新加载 = 新一局（GtaSub 常驻不退出、游戏重开时会走到这里）。
        清掉上一局的会话状态：事件、分组、seq 去重游标、缓存字幕。"""
        self._last_seq = 0
        self._events = []
        self._groups = {}
        self._slot_groups = [None] * NPC_LANES
        self._group_lane = {}
        self._slot_last_pos = [None] * NPC_LANES
        self._audio_seen = {}
        self._lookup_seen = {}
        self._pending_lookup = {}
        self._police_starts = []
        self._focus_target = None
        self._focus_target_gid = None
        self._focus_remember = None
        self._focus_log_key = None
        self._cached_caps = []
        self._cached_range_drop = False
        self._cached_drop_slots = set()
        self._cap_hold = {}
        self._slot_read_until = [0.0] * NPC_LANES
        self._slot_shown_pres = [None] * NPC_LANES
        self._talk_state = {}
        self._next_scan_t = 0.0

    def _live_aim(self):
        """聚焦按住期间读探针 8Hz 单独写的 AudioProbe.aim（不动电台时钟）。
        文件不存在/超过 2 秒没刷新一律返回 None（此时本轮不做方位过滤，绝不拿上一次聚焦的旧方向误删字幕）。"""
        try:
            p = getattr(self, 'aim_path', None)
            if p is None:
                p = self.state_path.with_name('AudioProbe.aim')
            st = p.stat()
            if time.time() - st.st_mtime > 2.0:
                self._aim_file_key = None
                self._aim_file = None
                return None
            key = (st.st_mtime_ns, st.st_size)
            if key != getattr(self, '_aim_file_key', None):
                self._aim_file_key = key
                data = json.loads(p.read_text('utf-8'))
                aim = None
                if data.get('camok'):
                    fx = float(data.get('fx', 0.0))
                    fy = float(data.get('fy', 0.0))
                    n = math.hypot(fx, fy)
                    if n > 1e-4 and fx == fx and fy == fy:
                        aim = (fx / n, fy / n)
                self._aim_file = aim
        except Exception:
            self._aim_file_key = None
            self._aim_file = None
        return getattr(self, '_aim_file', None)

    def _focus_note(self, msg):
        """聚焦选目标时写一行调试日志（仅锁定/无候选时调用，不影响 8Hz 扫描性能）。"""
        try:
            p = self._focus_path.parent / 'focus-debug.log'
            if p.is_file() and p.stat().st_size > 2 * 1024 * 1024:
                return
            with p.open('a', encoding='utf-8') as f:
                f.write(time.strftime('%H:%M:%S ') + msg + '\n')
        except Exception:
            pass

    def _focus_group_keys(self, gid, entries=None):
        keys = set()
        g = (getattr(self, '_groups', None) or {}).get(gid)
        if g:
            keys |= set(g.get('keys') or ())
        for ent in entries or ():
            try:
                v = ent[0].get('voice')
            except Exception:
                v = None
            if v:
                keys.add(v)
        return keys

    def _focus_group_anchor(self, gid, entries=None):
        """组最近一次说话的位置；活跃事件优先，否则用组里保存的最后坐标。"""
        best_t = None
        best_pos = None
        for ent in entries or ():
            ev = ent[0]
            p = ev.get('pos')
            if p is None:
                continue
            st = ev.get('start', 0.0) or 0.0
            if best_t is None or st >= best_t:
                best_t = st
                best_pos = tuple(p)
        if best_pos is not None:
            return best_pos
        g = (getattr(self, '_groups', None) or {}).get(gid)
        if not g:
            return None
        pts = g.get('pts') or {}
        pt_t = g.get('pt_t') or {}
        if not pts:
            return None
        k = max(pts, key=lambda x: pt_t.get(x, 0.0))
        p = pts.get(k)
        return tuple(p) if p is not None else None

    def _focus_save_remember(self, ft, mono):
        if not ft:
            return
        keys = list(ft.get('keys') or ())
        anchor = ft.get('anchor')
        if ft.get('gid') is None and not keys and anchor is None:
            return
        self._focus_remember = dict(gid=ft.get('gid'), keys=keys, anchor=anchor, mono=mono)

    def _focus_anchor_delta(self, anchor, live_pos, aim):
        if anchor is None or live_pos is None or aim is None:
            return None
        return focus_delta_deg(anchor[0] - live_pos[0], anchor[1] - live_pos[1], aim)

    def _focus_anchor_dist(self, anchor, live_pos):
        if anchor is None or live_pos is None:
            return None
        return math.hypot(anchor[0] - live_pos[0], anchor[1] - live_pos[1])

    def caption(self, now_us):
        caps = self.captions(now_us)
        return caps[0] if caps else None

    def _finish_caps(self, caps):
        self._cached_caps = caps
        self._cached_range_drop = bool(self._range_drop)
        self._cached_drop_slots = set(self._range_drop_slots)
        return list(caps)

    def take_drop_slots(self):
        """worker 取走本轮待清车道；清理集合不能留在缓存里每 80ms 重复下发。"""
        slots = set(getattr(self, '_range_drop_slots', set()) or ())
        self._range_drop = False
        self._range_drop_slots = set()
        self._cached_range_drop = False
        self._cached_drop_slots = set()
        return slots

    def _release_slot_state(self, slot, drop=True):
        if slot not in range(NPC_LANES):
            return
        if drop:
            self._range_drop = True
            self._range_drop_slots.add(slot)
        self._slot_groups[slot] = None
        self._slot_last_pos[slot] = None
        self._slot_read_until[slot] = 0.0
        self._slot_shown_pres[slot] = None
        self._cap_hold.pop(('slot', slot), None)

    @staticmethod
    def _cap_rank(cap):
        try:
            until = int(cap.get('valid_until_us') or 0)
        except (TypeError, ValueError):
            until = 0
        slot = cap.get('npc_slot')
        slot = slot if slot in (0, 1, 2) else 99
        return (1 if cap.get('held') else 0, -until, slot)

    def _collapse_duplicate_caps(self, caps):
        """同一声纹的同一句不能因为 gid 分裂/旧车道停留而同时占两条。"""
        grouped = {}
        order = []
        passthrough = []
        for cap in caps:
            slot = cap.get('npc_slot')
            voice = (cap.get('voice') or '').strip()
            text = (cap.get('source_text') or '').strip().lower()
            if cap.get('source_kind') != 'npc' or slot not in (0, 1, 2) or not voice or not text:
                passthrough.append(cap)
                continue
            key = (voice, text)
            if key not in grouped:
                grouped[key] = []
                order.append(key)
            grouped[key].append(cap)
        out = list(passthrough)
        for key in order:
            items = grouped[key]
            winner = min(items, key=self._cap_rank)
            out.append(winner)
            for loser in items:
                if loser is winner:
                    continue
                slot = loser.get('npc_slot')
                if slot in (0, 1, 2):
                    self._release_slot_state(slot, drop=True)
        return out

    def _finish_caps_hold(self, caps, mono, now_us):
        """所有字幕统一收尾：本来该消失的字幕（停话/被打断/换句）额外保留 CAPTION_END_HOLD_SEC 再清掉。"""
        active = set()
        for cap in caps:
            slot = cap.get('npc_slot')
            key = ('slot', slot) if slot is not None else ('card', cap.get('source_kind') or cap.get('channel') or 'x')
            active.add(key)
            cap['held'] = False
            self._cap_hold[key] = dict(cap=dict(cap), until=None)
        out = list(caps)
        for key, rec in list(self._cap_hold.items()):
            if key in active:
                continue
            if rec.get('until') is None:
                hold_sec = CAPTION_END_HOLD_SEC
                held_cap = rec.get('cap') or {}
                if key[0] == 'slot' and held_cap.get('source_kind') == 'npc':
                    try:
                        hold_sec = max(hold_sec, float(held_cap.get('reading_sec') or hold_sec))
                    except (TypeError, ValueError):
                        pass
                rec['until'] = mono + hold_sec
            left = rec['until'] - mono
            if left > 0.0:
                cap = dict(rec['cap'])
                cap['held'] = True
                cap['valid_until_us'] = int(now_us + left * 1_000_000)
                out.append(cap)
            else:
                # 停留到期：把该车道明确标成待清，worker 发 npc_clear 让 HUD 立刻收掉。
                slot = rec['cap'].get('npc_slot')
                if slot in (0, 1, 2):
                    self._release_slot_state(slot, drop=True)
                else:
                    del self._cap_hold[key]
        out = self._collapse_duplicate_caps(out)
        return self._finish_caps(out)

    def _prune_held_caps(self, caps, mono, now_us):
        """扫描间隔内也要及时收掉到期的 0.3 秒停留字幕，并标记对应车道待清。"""
        out = []
        for cap in caps:
            if not cap.get('held'):
                out.append(cap)
                continue
            slot = cap.get('npc_slot')
            key = ('slot', slot) if slot is not None else ('card', cap.get('source_kind') or cap.get('channel') or 'x')
            rec = self._cap_hold.get(key)
            if rec is None:
                continue
            left = (rec.get('until') or 0.0) - mono
            if left > 0.0:
                c = dict(cap)
                c['valid_until_us'] = int(now_us + left * 1_000_000)
                out.append(c)
            else:
                if slot in (0, 1, 2):
                    self._release_slot_state(slot, drop=True)
                else:
                    self._cap_hold.pop(key, None)
        return self._collapse_duplicate_caps(out)

    def captions(self, now_us):
        """返回本轮应显示的字幕：警用 1 条；路人只取离玩家最近的两组，各 1 条。"""
        mono = time.monotonic()
        focus = self._focus_active()
        was_focus = getattr(self, '_focus_prev', False)
        if focus != was_focus:
            self._focus_prev = focus
            self._next_scan_t = 0.0          # 聚焦开/关立即重算，不等下一次慢扫
            if not focus and was_focus:
                self._focus_save_remember(getattr(self, '_focus_target', None), mono)
            if not focus or not was_focus:
                self._focus_target = None
                self._focus_target_gid = None
                self._focus_log_key = None
        if not focus:
            self._focus_target = None
            self._focus_target_gid = None
        if mono < self._next_scan_t:
            self._range_drop = self._cached_range_drop
            self._range_drop_slots = set(self._cached_drop_slots)
            pruned = self._prune_held_caps(self._cached_caps, mono, now_us)
            self._cached_caps = pruned
            return list(pruned)
        self._next_scan_t = mono + (FOCUS_SCAN_INTERVAL if focus else SPEECH_SCAN_INTERVAL)
        self._read_new()
        self._read_lookup_new()
        now = now_us / 1_000_000.0
        live_pos = self._player_pos()
        # 聚焦只用本局按住期间探针新写的 AudioProbe.aim；没拿到就不做方位过滤，避免旧方向误伤。
        aim = self._live_aim() if focus else None
        self._range_drop = False
        self._range_drop_slots = set()
        # 句尾“读完停留”只按到期时间清理；聚焦时不再拿说话人旧坐标和实时镜头方向去清字幕，
        # 否则玩家边走边聚焦时目标会被误判出扇形而闪没。聚焦换目标时的清理在下面按 gid 做。
        for si in range(len(self._slot_last_pos)):
            lp = self._slot_last_pos[si]
            if lp is None:
                continue
            spos, exp_us = lp
            if now_us > exp_us:
                self._slot_last_pos[si] = None
        alive = []
        police_cues = []
        by_gid = {}
        # 聚焦锁定目标（或松开后刚记住的同组）不受普通 npc_dist 限制，30 米内继续接收它的新语音
        focus_watch_keys = set()
        if focus and aim is not None:
            ftw = getattr(self, '_focus_target', None)
            if ftw:
                focus_watch_keys |= set(ftw.get('keys') or ())
            remw = getattr(self, '_focus_remember', None)
            if remw and mono - (remw.get('mono') or 0.0) <= FOCUS_REMEMBER_SEC:
                focus_watch_keys |= set(remw.get('keys') or ())
        for ev in self._events:
            elapsed = max(0.0, now - ev['start'])
            is_live = bool(ev.get('live'))
            live_stop = ev.get('stop_mono') if is_live else None
            live_end = (max(ev['cues'][-1][1], live_stop - ev['start'])
                        if live_stop is not None else ev['cues'][-1][1])
            if is_live:
                if live_stop is None and elapsed > 15.0:
                    continue
                if live_stop is not None and elapsed > live_end + 0.3:
                    continue
            elif elapsed > ev['cues'][-1][1] + 0.3:
                continue
            is_police = ev['kind'] in POLICE_KINDS
            if is_police and ev.get('ack'):
                continue
            # 探针确认该语音已停止/被打断：立刻退出活跃列表，交给 _finish_caps_hold
            # 把屏幕上最后一条字幕再停 0.3 秒后清掉；警频不受影响。
            if not is_police and ev.get('stop_mono') is not None:
                continue
            # 用玩家实时坐标重新算当前距离：不在范围时不显示，但事件仍保留到说完，
            # 这样玩家中途走进正在说话的人的范围能立刻补出当前这句字幕。
            ev_dist = ev.get('dist')
            if not is_police:
                ep = ev.get('pos')
                if live_pos is not None and ep is not None:
                    dx = ep[0] - live_pos[0]
                    dy = ep[1] - live_pos[1]
                    dz = ep[2] - live_pos[2]
                    ev_dist = (dx * dx + dy * dy + dz * dz) ** 0.5
                if focus and aim is not None:
                    fd = None
                    if ep is not None and live_pos is not None:
                        hx, hy = ep[0] - live_pos[0], ep[1] - live_pos[1]
                        fd = focus_delta_deg(hx, hy, aim)
                    # 这里只记录角度，不在事件循环里按角度直接丢：
                    # 目标一旦锁定，镜头/玩家稍微移动也不能把它的字幕甩掉；角度只在选新目标时用。
                    ev['_fdelta'] = fd
                gid0 = ev.get('gid')
                admitted = gid0 is not None and gid0 in self._groups
                vkey0 = ev.get('voice') or ''
                # 已入组的路人和普通路人一样必须实时检测范围（默认 8 米），
                # 聚焦锁定组也不豁免；超出范围就清掉字幕车道，不再显示听不见的剩余分段。
                focus_allow = (focus and aim is not None and vkey0 in focus_watch_keys and
                               (ev_dist is None or ev_dist <= FOCUS_LOCKED_MAX_DIST))
                max_show_dist = NPC_MAX_DIST
                far_skip = (not focus_allow and ev_dist is not None
                            and ev_dist > max_show_dist)
                if far_skip:
                    if live_pos is not None and gid0 in self._slot_groups:
                        self._release_slot_state(self._slot_groups.index(gid0), drop=True)
                    alive.append(ev)
                    continue
                if not admitted:
                    # 远处开始的语音先保留；玩家中途靠近（进入范围）再入组补字幕。
                    ev['gid'] = self._assign_group(vkey0, ep, ev_dist)
                    ev['gdist'] = ev_dist
                # 入组不再豁免实时距离检查：上面已按 8 米过滤，这里的 gdist 只用于车道排序稳定性。
                if ev.get('gdist') is None:
                    ev['gdist'] = ev_dist
                ev['dist'] = ev_dist
            alive.append(ev)
            # 同一句音频常常拆成多条分段字幕，分段之间可能有零点几秒到两秒的空隙；
            # 空隙里继续显示上一条，不要判成“没字幕了”把整句清掉。
            cues = ev['cues']
            cue = None
            hold_until = None
            prev = None
            for ci, c in enumerate(cues):
                if c[0] <= elapsed < c[1]:
                    cue = c
                    hold_until = cues[ci + 1][0] if ci + 1 < len(cues) else c[1]
                    break
                if elapsed < c[0]:
                    if prev is not None and cues[ci][0] - elapsed <= 2.0:
                        cue = prev
                        hold_until = c[0]
                    break
                prev = c
            if cue is None and is_live and elapsed >= cues[-1][1]:
                if live_stop is None or elapsed <= live_end + 0.3:
                    lc = cues[-1]
                    cue = (lc[0], max(lc[1], live_end), lc[2], lc[3])
                    hold_until = max(lc[1], live_end)
            if cue is None:
                continue
            if is_police:
                police_cues.append((ev, cue, hold_until))
            else:
                gid = ev.get('gid')
                # 新对话若从短句开头先压住：不显示也不占字幕车道；等同一组出现正常完整句才开始显示。
                if gid is not None:
                    ts = self._talk_state.get(gid)
                    if ts is not None and mono - (ts.get('last_mono') or mono) > DIALOGUE_NEW_GAP_SEC:
                        ts = None
                    if ts is None:
                        ts = dict(shown=False, last_mono=mono)
                        self._talk_state[gid] = ts
                    if not ts.get('shown'):
                        ctext = cue[2] or cue[3]
                        # 走到一半才进入范围接上的对话，不是“新对话的开头”：
                        # 不应用短句压住规则，当前正在说的这句直接出字幕。
                        joined_midway = ci > 0 or elapsed > cue[0] + 1.0
                        if not joined_midway and is_short_line(ctext):
                            ts['last_mono'] = mono
                            continue
                        ts['shown'] = True
                    ts['last_mono'] = mono
                gd0 = ev.get('gdist')
                if gd0 is None:
                    gd0 = ev_dist
                by_gid.setdefault(gid, []).append((ev, cue, hold_until, gd0))
        self._events = alive
        if police_cues:
            police_cues.sort(key=lambda x: x[0]['start'], reverse=True)
            ev, cue, hold_until = police_cues[0]
            self._cap_hold = {}
            return self._finish_caps([self._build_caption(ev, cue, hold_until, now, now_us, None)])
        if not by_gid:
            return self._finish_caps_hold([], mono, now_us)
        # 原生聚焦：一次按住期间只锁定一个“对话组”（同组最多两个人的对白都算这一组）。
        # 锁定前：在镜头前方 FOCUS_CAPTURE_DEG 内选离中心最近的那一路所在的组（左右/偏右都兼容）；
        # 锁定后：只显示这个组的字幕，同组搭子说话也照常显示；目标组短暂停顿/别人插话/镜头晃动都不换组，
        # 松开聚焦才清空。
        focus_locked = False
        if focus and aim is not None:
            ft = getattr(self, '_focus_target', None)
            if ft is not None:
                tg0 = ft.get('gid')
                tkeys = set(ft.get('keys') or ())
                if not tkeys:
                    tkeys = self._focus_group_keys(tg0, by_gid.get(tg0))
                    ft['keys'] = list(tkeys)
                # 同一组人隔久了被重新分成新 gid：按说话人身份接回新组，不丢目标
                if tg0 not in by_gid and tkeys:
                    for gid1, ents1 in by_gid.items():
                        if tkeys & self._focus_group_keys(gid1, ents1):
                            old_g = tg0
                            tg0 = gid1
                            ft['gid'] = gid1
                            ft['keys'] = list(tkeys | self._focus_group_keys(gid1, ents1))
                            ft['seq'] = ents1[0][0].get('seq')
                            ft['voice'] = ents1[0][0].get('voice')
                            anchor1 = self._focus_group_anchor(gid1, ents1)
                            if anchor1 is not None:
                                ft['anchor'] = anchor1
                            self._focus_target_gid = gid1
                            self._focus_target_last_seen = mono
                            self._focus_note('relock group=%s->%s voice=%s seq=%s text=%s'
                                             % (old_g, gid1, ft.get('voice'), ft.get('seq'),
                                                (ents1[0][0].get('cues') and ents1[0][0]['cues'][0][2] or '')[:20]))
                            break
                if tg0 not in by_gid:
                    # 目标组当前没在说话（句间空档/短暂停顿）：保持锁定，不清空、不换组。
                    # 之前这里按“静默 4 秒 / 转头超 35° / 旁组更近准星”主动释放，结果目标组一顿
                    # 就被释放、重锁到别的组或空组，字幕直接消失，用户看到“聚焦没用、编号乱换”。
                    # 现在只在目标组真的走远（anchor 距玩家超过 30m）时才释放，其余情况死等它下一句。
                    anchor_dist = self._focus_anchor_dist(ft.get('anchor'), live_pos)
                    if anchor_dist is not None and anchor_dist > FOCUS_LOCKED_MAX_DIST:
                        self._focus_note('unlock far group=%s (dist=%.1f)' % (tg0, anchor_dist))
                        self._focus_remember = None
                        self._focus_target = None
                        self._focus_target_gid = None
                        self._focus_log_key = None
                        ft = None
            if ft is None:
                # 聚焦选组 = “锁我镜头正对着的那组人”，候选不再只限“此刻正在出字幕的组”：
                # 附近 FOCUS_RECENT_SILENT_SEC 秒内说过话的组（包括正在句间停顿、刚说完的组）都参与，
                # 用组最后说话的位置算它相对镜头的偏离角。之前只看当前有字幕的组：对准的人刚好在
                # 停顿就进不了候选，结果锁到 40~50° 外碰巧在说话的旁组，看着就是“老锁不到想锁的人”。
                # 句间停顿的组偏离角加一点 FOCUS_SILENT_PENALTY_DEG 惩罚：明显对着它（更靠中间）时仍选它，
                # 只是稍微偏一点就让给正在说话、更接近准星的组。
                # 前方锥（FOCUS_CAPTURE_DEG）为主；身边 FOCUS_NEAR_FALLBACK_DIST 米内的侧面组兜底。
                best = None   # (score, gid, ev, anchor, keys, active, dist, fd, note)
                unified = []  # (key, gid, evx, entries, ad, fd, active)：前方锥 + 身边，按 key 从小到大
                active_unpos = []  # 正在说话但这一轮没拿到有效坐标的组，作为最后的活跃兜底
                seen_gids = set()
                if aim is not None and live_pos is not None:
                    for gid, entries in list(by_gid.items()):
                        evx = entries[0][0]
                        anc = self._focus_group_anchor(gid, entries)
                        use = anc if anc is not None else evx.get('pos')
                        fd = None
                        ad = None
                        if use is not None:
                            fd = focus_delta_deg(use[0] - live_pos[0], use[1] - live_pos[1], aim)
                            ad = self._focus_anchor_dist(anc if anc is not None else use, live_pos)
                        if ad is None:
                            gds = [d for _, _, _, d in entries if d is not None]
                            ad = min(gds) if gds else self._groups.get(gid, {}).get('dist')
                        if fd is None:
                            fd = evx.get('_fdelta')
                        seen_gids.add(gid)
                        if fd is None or ad is None:
                            active_unpos.append((evx.get('start', 0.0) or 0.0, gid, evx, entries))
                            continue
                        if abs(fd) <= FOCUS_CAPTURE_DEG or (
                                abs(fd) <= FOCUS_NEAR_FALLBACK_DEG and ad <= FOCUS_NEAR_FALLBACK_DIST):
                            unified.append((abs(fd), gid, evx, entries, ad, fd, True))
                    # 正在说话的组先把声音身份占住；同一个声音残留的旧组（新 gid 已接手）不再当静默候选
                    key_owner = set()
                    for gid in seen_gids:
                        key_owner |= set((self._groups.get(gid) or {}).get('keys') or ())
                        key_owner |= self._focus_group_keys(gid, by_gid.get(gid))
                    sil = []
                    for gid, g in list((getattr(self, '_groups', None) or {}).items()):
                        if gid in seen_gids:
                            continue
                        ts_sil = self._talk_state.get(gid)
                        if ts_sil is not None and not ts_sil.get('shown'):
                            continue
                        last = g.get('last')
                        if last is None or mono - last > FOCUS_RECENT_SILENT_SEC:
                            continue
                        anc = self._focus_group_anchor(gid)
                        if anc is None:
                            continue
                        ad = self._focus_anchor_dist(anc, live_pos)
                        if ad is None or ad > FOCUS_RECENT_GROUP_DIST:
                            continue
                        fd = focus_delta_deg(anc[0] - live_pos[0], anc[1] - live_pos[1], aim)
                        if fd is None:
                            continue
                        sil.append((last, gid, g, ad, fd))
                    sil.sort(key=lambda x: x[0], reverse=True)
                    for last, gid, g, ad, fd in sil:
                        gkeys = set(g.get('keys') or ())
                        if gkeys & key_owner:
                            continue
                        if abs(fd) <= FOCUS_CAPTURE_DEG or (
                                abs(fd) <= FOCUS_NEAR_FALLBACK_DEG and ad <= FOCUS_NEAR_FALLBACK_DIST):
                            key_owner |= gkeys
                            unified.append((abs(fd) + FOCUS_SILENT_PENALTY_DEG, gid, None, None, ad, fd, False))
                unified.sort(key=lambda x: (x[0], x[1]))
                active_unpos.sort(key=lambda x: (x[0], -x[1]), reverse=True)
                unified_gids = [c[1] for c in unified]
                active_u = [c for c in unified if c[6]]
                rem = getattr(self, '_focus_remember', None)
                pick = None   # (key, gid, evx, entries, ad, fd, active)
                pick_note = ''
                # 重新按下一律按准星重选（最接近镜头正前方的那组），不再自动跳到“下一组”：
                # 自动轮换会在你明明对着想听的那组时还切到别的组，得点好几次才回去。
                # 唯一例外：上次锁的组此刻没在出字（句间停顿的静默组，屏幕空白）→ 改锁当前正在说话的组。
                if rem and mono - (rem.get('mono') or 0.0) <= FOCUS_CYCLE_SEC:
                    rg = rem.get('gid')
                    ag = [c[1] for c in active_u]
                    if rg not in ag and active_u and rg in unified_gids:
                        pick = active_u[0]
                        pick_note = ' cycle=1'
                # 正常聚焦：优先锁“此刻正在说话”的组；只有前方没有活跃说话组时，才退而锁附近刚说过话的静默组等待下一句。
                # 以前静默组加 12° 惩罚后仍可能赢过偏一点的活跃组，结果按下去锁了个安静组，真正面前说话的人反而被屏蔽。
                if pick is None and active_u:
                    pick = active_u[0]
                    pick_note = ' active=1'
                elif pick is None and active_unpos:
                    _, ugid, uev, uents = active_unpos[0]
                    ustart = uev.get('start', 0.0) or 0.0
                    ugd = self._groups.get(ugid, {}).get('dist')
                    pick = (0.0, ugid, uev, uents, ugd, 0.0, True)
                    pick_note = ' unpos=1'
                elif pick is None and unified:
                    pick = unified[0]
                # 前方锥里没有候选、上一组还有字在放：松开再按沿用上一组，保持稳定。
                # 但上一组已经转到身后（偏离准星 >120°）时不再沿用——那等于锁着背后的人说话。
                if pick is None and rem:
                    rg = rem.get('gid')
                    if (mono - (rem.get('mono') or 0.0) <= FOCUS_REMEMBER_SEC
                            and rg in by_gid):
                        rent = by_gid[rg]
                        revx = rent[0][0]
                        rfd = revx.get('_fdelta')
                        if rfd is not None and abs(rfd) > 120.0:
                            pass
                        else:
                            rds = [d for _, _, _, d in rent if d is not None]
                            rgd = min(rds) if rds else float('inf')
                            pick = (abs(rfd) if rfd is not None else 180.0,
                                    rg, revx, rent, rgd, rfd, True)
                            pick_note = ' keep=1'
                if pick is not None:
                    angle_key, tgid, tev, tents, tgd, tfd, tact = pick
                    best = ((angle_key, 0, tgd if tgd is not None else float('inf')),
                            tgid, tev, (self._focus_group_anchor(tgid, tents) if tents is not None
                                        else self._focus_group_anchor(tgid)),
                            self._focus_group_keys(tgid, tents), True,
                            tgd if tgd is not None else float('inf'), tfd, pick_note)
                if best is not None:
                    _, tgid, tev, tanchor, tkeys2, tactive, tdist, tfd, tnote = best
                    ft = dict(gid=tgid, seq=(tev.get('seq') if tev is not None else None),
                              voice=(tev.get('voice') if tev is not None else None),
                              keys=list(tkeys2 or ()), anchor=tanchor)
                    self._focus_target = ft
                    self._focus_target_gid = tgid
                    self._focus_target_last_seen = mono
                    a_aim = math.degrees(math.atan2(-aim[0], aim[1]))
                    txt = ((tev.get('cues') and tev['cues'][0][2] or '')[:20]) if tev is not None else ''
                    self._focus_note('lock group=%s aim=(%.3f,%.3f) a=%.1f voice=%s d=%+.1f dist=%s seq=%s%s text=%s'
                                     % (tgid, aim[0], aim[1], a_aim,
                                        (tev.get('voice') if tev is not None else '-'),
                                        tfd or 0.0,
                                        ('%.1f' % tdist) if tdist != float('inf') else '?',
                                        (tev.get('seq') if tev is not None else '-'), tnote, txt))
                elif any(ent[0].get('_fdelta') is not None for entries in by_gid.values() for ent in entries):
                    # 准星对着空处，前方捕获范围内没人说话：聚焦期间保持空白，不把侧面路人放出来
                    if getattr(self, '_focus_log_key', None) != 'none':
                        self._focus_log_key = 'none'
                        self._focus_note('no group in %.0f deg (aim=(%.3f,%.3f))'
                                         % (FOCUS_CAPTURE_DEG, aim[0], aim[1]))
                    for si, g in enumerate(self._slot_groups):
                        if g is not None:
                            self._release_slot_state(si, drop=True)
                    by_gid = {}
                    focus_locked = True
            if getattr(self, '_focus_target', None) is not None:
                focus_locked = True
                tg = self._focus_target.get('gid')
                if tg in by_gid:
                    self._focus_target_last_seen = mono
                    # 记录这一组的全部声音身份与位置：以后换新 gid/短暂静默还能认回来
                    try:
                        cur_keys = set(self._focus_target.get('keys') or ())
                        cur_keys |= self._focus_group_keys(tg, by_gid[tg])
                        self._focus_target['keys'] = list(cur_keys)
                        anc = self._focus_group_anchor(tg, by_gid[tg])
                        if anc is not None:
                            self._focus_target['anchor'] = anc
                    except Exception:
                        pass
                    # 同组两人的对白都保留，只看这一组
                    by_gid = {tg: by_gid[tg]}
                    for si, g in enumerate(self._slot_groups):
                        if g is not None and g != tg:
                            self._release_slot_state(si, drop=True)
                else:
                    # 目标组暂时没人说话/在句间空档：不换成旁边组；非目标车道清掉，目标上一句按 reading hold 自然停留
                    for si, g in enumerate(self._slot_groups):
                        if g is not None and g != tg:
                            self._release_slot_state(si, drop=True)
                    by_gid = {}
        if focus_locked and not by_gid:
            return self._finish_caps_hold([], mono, now_us)
        # 选离玩家最近的组；同时最多显示 NPC_LANES 组（对应 3 条路人字幕车道）
        if focus_locked:
            limit = 1
        else:
            limit = NPC_MAX_GROUPS if NPC_MAX_GROUPS > 0 else NPC_LANES
            limit = max(1, min(NPC_LANES, limit))
        cand = []
        for gid, entries in by_gid.items():
            entries.sort(key=lambda x: x[0]['start'], reverse=True)
            ev0 = entries[0][0]
            dists = [d for _, _, _, d in entries if d is not None]
            if dists:
                gd = min(dists)
            else:
                gd = self._groups.get(gid, {}).get('dist')
            if gd is None:
                gd = float('inf')
            cand.append((gd, -ev0['start'], gid, entries))
        cand.sort(key=lambda x: (x[0], x[1]))
        chosen = cand[:limit]
        chosen_gids = [gid for _, _, gid, _ in chosen]
        # 固定车道：同一组固定留在同一条车道，避免它换到另一条时和别人的字幕串行。
        # 记住每组上次所在车道；即使中间被更近的组暂时挤掉，回来时也优先回原车道。
        slots = self._slot_groups
        group_lane = getattr(self, '_group_lane', None)
        if group_lane is None:
            group_lane = self._group_lane = {}
        def slot_reading(si):
            return slots[si] is not None and mono < float(self._slot_read_until[si] or 0.0)

        assigned = []
        used_slots = set()
        for item in chosen:
            gd, negstart, gid, entries = item
            if gid in slots:
                slot = slots.index(gid)
            else:
                pref = group_lane.get(gid)
                free = None
                if (pref in tuple(range(NPC_LANES)) and pref not in used_slots
                        and slots[pref] not in chosen_gids and not slot_reading(pref)):
                    free = pref
                if free is None:
                    free = next((i for i, g in enumerate(slots)
                                 if g is None and i not in used_slots), None)
                if free is None:
                    free = next((i for i, g in enumerate(slots)
                                 if i not in used_slots and g not in chosen_gids
                                 and not slot_reading(i)), None)
                # 三条车道都还在阅读停留时，不硬把新一组塞进来顶掉当前句子。
                if free is None:
                    continue
                slots[free] = gid
                group_lane[gid] = free
                slot = free
            used_slots.add(slot)
            assigned.append((slot, entries))
        out = []
        for slot, entries in assigned:
            ev, cue, hold_until, _ = entries[0]
            cap = self._build_caption(ev, cue, hold_until, now, now_us, slot)
            if slot in range(NPC_LANES):
                if ev.get('pos') is not None:
                    self._slot_last_pos[slot] = (ev.get('pos'), int(cap.get('valid_until_us') or now_us))
                presentation = (cap.get('audio_id'), cap.get('cue_start_seconds'), cap.get('source_text'))
                if self._slot_shown_pres[slot] != presentation:
                    self._slot_shown_pres[slot] = presentation
                    self._slot_read_until[slot] = mono + float(cap.get('reading_sec') or NPC_READ_HOLD_MAX_SEC)
            out.append(cap)
        return self._finish_caps_hold(out, mono, now_us)

    def _build_caption(self, ev, cue, hold_until, now, now_us, slot):
        start, end, zh, orig = cue
        elapsed = max(0.0, now - ev['start'])
        # 有效期至少覆盖到下一段字幕开始；句尾再按字数保留一段阅读时间。
        remaining = max(0.0, (hold_until if hold_until is not None else end) - elapsed)
        reading = reading_hold_seconds(zh or orig)
        valid_us = now_us + round(max(remaining, reading) * 1_000_000)
        police = ev['kind'] in POLICE_KINDS
        kind_name = 'police' if police else 'npc'
        role = ROLE_BY_KIND.get(ev['kind'], '')
        d = dict(
            source=orig, translation=zh, audio_id=ev['audio_id'], state='LOCKED',
            valid_until_us=valid_us, playout_us=now_us,
            source_kind=kind_name, channel=kind_name,
            priority=30 if police else 20, capture_timestamp=ev['start'],
            cue_start_seconds=start, cue_end_seconds=end,
            offset_seconds=elapsed, matched_offset_seconds=elapsed,
            speaker='', confidence=1.0, voice=ev['voice'], view='',
            speaker_role=role, source_text=orig, translated_text=zh,
            npc_group=('' if police else str(ev.get('gid', '') or '')),
            held=False, reading_sec=reading, dispatch=bool(ev.get('dispatch')),
        )
        if slot is not None:
            d['npc_slot'] = slot
        return d