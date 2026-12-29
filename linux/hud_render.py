# -*- coding: utf-8 -*-
"""Pillow HUD renderer for the GtaSub Linux port.

The visual language follows the Windows native HUD (`native/GtaSubNative.cs` /
`ui/README.md`):
  * captions: plain text, white with black outline, no dark rounded box;
  * police plate: small translucent dark card at the left (400 logical px wide,
    16 px radius) + compact 300-500 px wide channel caption plates;
  * lyrics: right side, 23% screen width, white/green text over a faint
    right-edge contrast veil, no card background.

Design coordinates are 1920x1080 with a 2x raster on the 3840x2160 PengVIn
canvas; `hud_scale` multiplies both text size and layout.
"""
from __future__ import annotations

import math
import re
import time
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

CANVAS_W = 3840
CANVAS_H = 2160
DESIGN_W = 1920
DESIGN_H = 1080

# ---- native palette ---------------------------------------------------------
SUB_COLOR = (250, 250, 250, 255)          # #FAFAFA
SUB_EN_COLOR = (226, 230, 236, 235)
SPEAKER_PINK = (243, 141, 189, 255)       # #F38DBD 电台/播客
NPC_YELLOW = (247, 230, 165, 255)         # #F7E6A5 路人（默认/第一组）
# Windows NpcTagPalette：不同对话组轮流取色，同组同色
NPC_TAG_PALETTE = [
    (247, 230, 165, 255),   # 暖黄
    (168, 226, 255, 255),   # 天蓝
    (186, 240, 200, 255),   # 薄荷
    (235, 197, 255, 255),   # 淡紫
    (255, 203, 176, 255),   # 蜜桃
    (190, 235, 235, 255),   # 青灰
    (255, 178, 178, 255),   # 珊瑚
    (200, 240, 170, 255),   # 嫩绿
    (203, 203, 255, 255),   # 蓝紫
    (255, 180, 220, 255),   # 玫粉
]
NPC_GROUP_EXPIRE_S = 30.0
CARD_BG = (16, 16, 16, 153)               # rgba(16,16,16,0.60)
PLATE_BG = (14, 14, 14, 153)              # rgba(14,14,14,0.60)
CARD_DIVIDER = (255, 255, 255, 38)
META_GRAY = (181, 185, 192, 255)          # #B5B9C0
TEXT_WHITE = (255, 255, 255, 255)
TEXT_SOFT = (240, 240, 240, 255)
WANTED_RED = (237, 41, 57, 255)           # #ED2939
WANTED_GREY = (153, 153, 153, 255)
WANTED_INACTIVE = (59, 59, 59, 255)
MUSIC_GREEN = (0, 255, 128, 255)          # #00FF80
MUSIC_WHITE = (255, 255, 255, 255)
MUSIC_NEIGHBOR = (230, 234, 240, 155)
INK_DISPATCH = (233, 224, 198, 255)       # 调度中心
INK_OFFICER = (145, 182, 223, 255)        # 警员
INK_AIR = (127, 199, 208, 255)            # 空中支援
INK_OTHER = (190, 196, 202, 255)          # 其他
CHIP_BG = (255, 255, 255, 16)
CHIP_BORDER = (255, 255, 255, 52)
CHIP_TEXT = (200, 200, 200, 255)
CHIP_ALARM_BG = (74, 18, 20, 168)
CHIP_ALARM_BORDER = (214, 60, 62, 219)
CHIP_ALARM_TEXT = (233, 120, 118, 255)
OUTLINE = (0, 0, 0, 200)


def _norm_side(v, default: str = "center") -> str:
    """Normalize a left/center/right lane alignment (also accepts 0/1/2 from PengVIn ints)."""
    t = str(v if v is not None else "").strip().lower()
    if t in ("left", "0"):
        return "left"
    if t in ("right", "2"):
        return "right"
    if t in ("center", "centre", "middle", "1"):
        return "center"
    return default


def _norm_en_side(v, default: str = "follow") -> str:
    t = str(v if v is not None else "").strip().lower()
    if t in ("left", "1"):
        return "left"
    if t in ("center", "centre", "middle", "2"):
        return "center"
    if t in ("right", "3"):
        return "right"
    if t in ("follow", "0"):
        return "follow"
    return default


def _find_font(bold: bool) -> tuple[str | None, int]:
    """Locate a CJK-capable font. Returns (path, ttc_index)."""
    candidates = []
    if bold:
        candidates += [
            "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
            "/usr/share/fonts/truetype/noto/NotoSansCJK-Bold.ttc",
            "/usr/share/fonts/google-noto-cjk/NotoSansCJK-Bold.ttc",
        ]
    candidates += [
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/google-noto-cjk/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
        "/usr/share/fonts/truetype/wenquanyi/wqy-microhei.ttc",
        "/usr/share/fonts/truetype/arphic/uming.ttc",
    ]
    for p in candidates:
        if Path(p).is_file():
            idx = 2 if "NotoSansCJK" in p else 0
            return p, idx
    try:
        import subprocess
        q = subprocess.run(["fc-match", "-f", "%{file}", "sans:lang=zh-cn"],
                           capture_output=True, text=True, timeout=3)
        p = q.stdout.strip()
        if p and Path(p).is_file():
            return p, 2 if "NotoSansCJK" in p else 0
    except Exception:
        pass
    return None, 0


class HudRenderer:
    def __init__(self, mod_dir: Path, cfg: dict, logger=None):
        self.mod_dir = Path(mod_dir)
        self.cfg = cfg
        self.log = logger or (lambda *_: None)
        self.font_regular, self.font_regular_idx = _find_font(False)
        self.font_bold, self.font_bold_idx = _find_font(True)
        if not self.font_regular:
            self.log("WARN: no CJK font found; install fonts-noto-cjk or put a font under linux/fonts/")
        self._fonts: dict[tuple[int, bool], ImageFont.FreeTypeFont] = {}
        self.scale = max(0.5, min(2.0, float(cfg.get("hud_scale", 1.0) or 1.0)))
        # 1 logical pixel on the 1920x1080 design canvas = 2 canvas px, times user scale.
        self.unit = 2.0 * self.scale
        self.show_captions = bool(cfg.get("show_captions", 1))
        self.show_police = bool(cfg.get("show_police", 1))
        self.show_music = bool(cfg.get("show_music", 1))
        self.music_en = bool(cfg.get("music_en", 1))
        self.police_extra = bool(cfg.get("police_extra", 1))
        self.police_max_caps = max(0, min(3, int(cfg.get("police_max_captions", 3) if cfg.get("police_max_captions") is not None else 3)))
        self.police_cap_split = bool(cfg.get("police_cap_split", 0))
        try:
            self.police_cap_x = max(0, min(CANVAS_W, int(float(cfg.get("police_cap_x", 64)))))
        except Exception:
            self.police_cap_x = 64
        try:
            self.police_cap_y = max(0, min(CANVAS_H, int(float(cfg.get("police_cap_y", 1642)))))
        except Exception:
            self.police_cap_y = 1642
        # spacing between stacked caption lanes (native uses a few logical px)
        self.stack_gap = max(2, int(round(3 * self.unit)))
        # NPC dialog-group -> palette slot (same group keeps color, new group rotates; 30s TTL)
        self._npc_group_colors: dict[str, tuple[int, float]] = {}
        self._npc_color_cursor = 0
        # 1.6.9 lyric mechanics: fixed box/pagination, English ticker, vertical arc wheel.
        self.music_fixed_box = bool(cfg.get("music_fixed_box", 1))
        try:
            self.music_box_lines = max(1, min(3, int(cfg.get("music_box_lines", 3) or 3)))
        except Exception:
            self.music_box_lines = 3
        self.music_en_scroll = bool(cfg.get("music_en_scroll", 1))
        try:
            self.music_arc = max(0, min(100, int(cfg.get("music_arc", 30))))
        except Exception:
            self.music_arc = 30
        # Horizontal alignment (Windows: sub_side / npc_side / en_side / music_side / police_extra_side)
        self.sub_side = _norm_side(cfg.get("sub_side"), "center")
        self.npc_side = _norm_side(cfg.get("npc_side"), "center")
        self.en_side = _norm_en_side(cfg.get("en_side"), "follow")
        self.music_side = _norm_side(cfg.get("music_side"), "right")
        self.police_extra_side = _norm_side(cfg.get("police_extra_side"), "center")
        self._music_cache_key = None
        self._music_cache_res = None
        self.last_music_key = ""
        self._music_seen_key = None
        self._music_seen_cue = None
        self._music_seen_prev = None
        self._music_seen_audio = None
        self._music_anim_from = None
        self._music_anim_start_us = 0
        self._music_ticker_key = None
        self._music_ticker_start_us = 0
        self._music_pos_key = None
        self._music_pos_anchor_pos = 0.0
        self._music_pos_anchor_us = 0

    # ---------- fonts / text helpers ----------
    def font(self, logical_px: float, bold: bool = False) -> ImageFont.FreeTypeFont:
        size = max(10, int(round(logical_px * self.unit)))
        key = (size, bold)
        if key not in self._fonts:
            path = self.font_bold if bold and self.font_bold else self.font_regular
            idx = self.font_bold_idx if bold and self.font_bold else self.font_regular_idx
            try:
                self._fonts[key] = ImageFont.truetype(path, size, index=idx)
            except Exception:
                self._fonts[key] = ImageFont.load_default()
        return self._fonts[key]

    @staticmethod
    def tokens(text: str):
        # CJK breaks anywhere; Latin words stay together.
        return re.findall(r"[A-Za-z0-9][A-Za-z0-9'’\-\.]*|\s+|.", text or "")

    def wrap(self, draw: ImageDraw.ImageDraw, text: str, font, max_w: float, max_lines: int = 2):
        text = (text or "").strip()
        if not text:
            return []
        lines: list[str] = []
        for para in text.split("\n"):
            para = para.strip()
            if not para:
                continue
            cur = ""
            for tok in self.tokens(para):
                if tok.isspace():
                    if cur and not cur.endswith(" "):
                        cand = cur + " "
                        if draw.textlength(cand, font=font) <= max_w:
                            cur = cand
                    continue
                cand = cur + tok
                if draw.textlength(cand, font=font) <= max_w or not cur:
                    cur = cand
                else:
                    lines.append(cur.rstrip())
                    cur = tok
            if cur.strip():
                lines.append(cur.rstrip())
        if len(lines) > max_lines:
            lines = lines[:max_lines]
            lines[-1] = lines[-1].rstrip()
            while lines[-1] and draw.textlength(lines[-1] + "…", font=font) > max_w:
                lines[-1] = lines[-1][:-1]
            lines[-1] = (lines[-1].rstrip() + "…") if lines[-1] else "…"
        return lines

    @staticmethod
    def ellipsis(draw, text: str, font, max_w: float) -> str:
        text = (text or "").strip().replace("\n", " ")
        if draw.textlength(text, font=font) <= max_w:
            return text
        while text and draw.textlength(text + "…", font=font) > max_w:
            text = text[:-1]
        return (text.rstrip() + "…") if text else "…"

    def line_h(self, logical_px: float, factor: float = 1.32) -> int:
        return max(4, int(round(logical_px * self.unit * factor)))

    def _wrap_tagged(self, d, tag: str, body: str, font, max_w: float, max_lines: int = 2):
        """Greedy wrap a tag+body line. Returns [(tag_on_this_line, body_text)]."""
        body = (body or "").strip()
        if not body:
            return [(tag, "")] if tag else []
        lines: list[tuple[str, str]] = []
        cur_tag = tag
        cur = ""
        for tok in self.tokens(body):
            if tok.isspace():
                if cur and not cur.endswith(" "):
                    cand = cur + " "
                    if d.textlength(cur_tag, font=font) + d.textlength(cand, font=font) <= max_w:
                        cur = cand
                continue
            cand = cur + tok
            if d.textlength(cur_tag, font=font) + d.textlength(cand, font=font) <= max_w or not cur:
                cur = cand
            else:
                lines.append((cur_tag, cur.rstrip()))
                cur_tag = ""
                cur = tok
        if cur.strip() or not lines:
            lines.append((cur_tag, cur.rstrip()))
        if len(lines) > max_lines:
            lines = lines[:max_lines]
            tg, tx = lines[-1]
            avail = max_w - d.textlength(tg, font=font)
            while tx and d.textlength(tx + "…", font=font) > avail:
                tx = tx[:-1]
            lines[-1] = (tg, (tx.rstrip() + "…") if tx else "…")
        return lines

    def _npc_group_color(self, item: dict):
        """Windows PickNpcTag behavior: color follows the NPC dialog group (same group same color,
        new group takes the next unused palette color; groups expire after 30s idle)."""
        now = time.monotonic()
        if self._npc_group_colors:
            for gk, (idx, last) in list(self._npc_group_colors.items()):
                if now - last > NPC_GROUP_EXPIRE_S:
                    self._npc_group_colors.pop(gk, None)
        gk = str(item.get("npc_group") or "").strip()
        if not gk:
            voice = str(item.get("voice") or "").strip()
            if voice:
                h = 5381
                for ch in voice:
                    h = ((h << 5) + h + ord(ch)) & 0x7FFFFFFF
                return NPC_TAG_PALETTE[h % len(NPC_TAG_PALETTE)]
            # No group/voice: stay stable for the same utterance, otherwise rotate.
            gk = "s:" + str(item.get("presentation_id") or item.get("translated_text") or item.get("source_text") or "")
        cur = self._npc_group_colors.get(gk)
        if cur is not None:
            self._npc_group_colors[gk] = (cur[0], now)
            return NPC_TAG_PALETTE[cur[0] % len(NPC_TAG_PALETTE)]
        used = {v[0] for v in self._npc_group_colors.values()}
        ci = self._npc_color_cursor % len(NPC_TAG_PALETTE)
        for _ in range(len(NPC_TAG_PALETTE)):
            if ci not in used:
                break
            ci = (ci + 1) % len(NPC_TAG_PALETTE)
        self._npc_group_colors[gk] = (ci, now)
        self._npc_color_cursor = (ci + 1) % len(NPC_TAG_PALETTE)
        return NPC_TAG_PALETTE[ci % len(NPC_TAG_PALETTE)]

    def _speaker_tag(self, item: dict, is_npc: bool | None = None) -> tuple[str, tuple[int, int, int, int]]:
        kind = str(item.get("source_kind") or "").lower()
        npc = is_npc if is_npc is not None else (kind == "npc")
        if npc:
            slot = item.get("npc_slot")
            letter = ""
            try:
                if slot is not None and int(slot) >= 0:
                    letter = " " + chr(ord("A") + (int(slot) % 26))
            except Exception:
                letter = ""
            return ("路人" + letter + "："), self._npc_group_color(item)
        # radio / podcast / other main caption: native pink speaker tag
        speaker = str(item.get("speaker") or "").strip()
        if speaker:
            # same normalization as native TagName (keep it short)
            low = speaker.lower()
            if "dispatch" in low or "central" in low:
                label = "调度中心" if ("central" in low or "heli" not in low) else "空中调度"
            elif "police" in low or "lspd" in low or "cop" in low:
                label = "警方"
            else:
                label = speaker.split("/")[0].strip()[:8] or "电台"
            return label + "：", SPEAKER_PINK
        return "电台：", SPEAKER_PINK

    # ---------- plain outlined caption (main / NPC) ----------
    def _en_align_for(self, lane_align: str) -> str:
        """Windows EnAlignOf: fixed en_side wins, otherwise follow the Chinese lane alignment."""
        return self.en_side if self.en_side in ("left", "center", "right") else lane_align

    def _render_text_caption(self, zh: str, en: str, tag: str, tag_color, font_zh, font_en,
                             max_w: float, max_zh_lines: int = 2, max_en_lines: int = 2,
                             align: str = "center", en_align: str | None = None,
                             box_w: int | None = None, box_pad: float | None = None):
        align = _norm_side(align, "center")
        en_align = _norm_side(en_align if en_align is not None else align, align)
        probe = Image.new("RGBA", (8, 8))
        pd = ImageDraw.Draw(probe)
        zh_lines = self._wrap_tagged(pd, tag, zh or en, font_zh, max_w, max_zh_lines) if (zh or en) else []
        en_lines = self.wrap(pd, en, font_en, max_w, max_en_lines) if en and en != (zh or en) else []
        if not zh_lines and not en_lines:
            return None
        sw = max(1, int(round(1.45 * self.unit)))
        sw_en = max(1, sw - 1)
        margin = sw + max(2, int(round(2 * self.unit)))
        zh_lh = self.line_h(font_zh.size / self.unit, 1.30)
        en_lh = self.line_h(font_en.size / self.unit, 1.28)
        gap = max(1, int(round(1.5 * self.unit)))

        # Windows InkShift: align by the real visible ink bounds (stroke included), not by
        # advance width; CJK trailing punctuation has ~30 px of blank bearing at 4K, so
        # centered/right-aligned lines would otherwise look shifted by a dozen pixels.
        def render_ink_line(draw_fn, line_h: int, approx_w: float):
            scr_w = max(16, int(min(max_w, approx_w) + margin * 4 + 24))
            scr_h = line_h + margin * 2 + 24
            sc = Image.new("RGBA", (scr_w, scr_h), (0, 0, 0, 0))
            draw_fn(ImageDraw.Draw(sc), margin * 2, margin)
            bb = sc.getchannel("A").getbbox()
            if not bb:
                return None
            ink = sc.crop(bb)
            return ink, bb, margin

        zh_ink_lines = []
        for tg, body in zh_lines:
            tw = pd.textlength(tg, font=font_zh)
            approx = tw + pd.textlength(body, font=font_zh) + sw * 2
            def _draw_zh(sd, xd, yd, tg=tg, body=body, tw=tw):
                if tg:
                    sd.text((xd, yd), tg, font=font_zh, fill=tag_color, anchor="lt",
                            stroke_width=sw, stroke_fill=OUTLINE)
                if body:
                    sd.text((xd + tw, yd), body, font=font_zh, fill=SUB_COLOR, anchor="lt",
                            stroke_width=sw, stroke_fill=OUTLINE)
            zh_ink_lines.append(render_ink_line(_draw_zh, zh_lh, approx))

        en_ink_lines = []
        for ln in en_lines:
            approx = pd.textlength(ln, font=font_en) + sw_en * 2
            def _draw_en(sd, xd, yd, ln=ln):
                sd.text((xd, yd), ln, font=font_en, fill=SUB_EN_COLOR, anchor="lt",
                        stroke_width=sw_en, stroke_fill=OUTLINE)
            en_ink_lines.append(render_ink_line(_draw_en, en_lh, approx))

        max_ink_w = 0
        for it in zh_ink_lines + en_ink_lines:
            if it:
                max_ink_w = max(max_ink_w, it[0].width)
        max_ink_w = max(1, max_ink_w)
        if box_w is not None:
            # Windows fixed-width lane (main caption = 82% screen wide; police extra = 82% wide
            # window centered on screen). Alignment moves text inside the window; the window
            # itself does not jump around with sentence length.
            img_w = int(max(int(box_w), max_ink_w + margin * 2 + 2))
            inner_left = float(box_pad if box_pad is not None else margin)
            inner_right = img_w - inner_left
        else:
            img_w = int(max_ink_w + margin * 2 + 2)
            inner_left = float(margin)
            inner_right = margin + max_ink_w
        img_h = margin * 2 + len(zh_lines) * zh_lh + (gap if zh_lines and en_lines else 0) + len(en_lines) * en_lh
        img = Image.new("RGBA", (max(8, img_w), max(8, img_h)), (0, 0, 0, 0))

        def paste_ink(item, y_slot: int, mode: str):
            if not item:
                return
            ink, bb, y_draw = item
            if mode == "left":
                x = inner_left
            elif mode == "right":
                x = inner_right - ink.width
            else:
                x = (img_w - ink.width) / 2.0
            if x < inner_left:
                x = inner_left
            py = y_slot + (bb[1] - y_draw)
            img.alpha_composite(ink, (int(round(x)), max(0, int(round(py)))))

        y = margin
        for item in zh_ink_lines:
            paste_ink(item, y, align)
            y += zh_lh
        if zh_lines and en_lines:
            y += gap
        for item in en_ink_lines:
            paste_ink(item, y, en_align)
            y += en_lh
        return img

    @staticmethod
    def _aligned_lane_x(img_w: int, mode: str) -> int:
        if mode == "left":
            return 0
        if mode == "right":
            return CANVAS_W - img_w
        return int(round((CANVAS_W - img_w) / 2.0))

    # ---------- caption layer (bottom center, text only) ----------
    def render_main_caption(self, main: dict | None):
        if not self.show_captions or not main:
            return None
        zh = (main.get("translation") or "").strip()
        en = (main.get("source") or "").strip()
        if not zh and not en:
            return None
        kind = str(main.get("source_kind") or "").lower()
        is_npc = kind == "npc"
        tag, tag_color = self._speaker_tag(main, is_npc=is_npc)
        if not is_npc and kind in ("", "radio", "podcast", "broadcast", "radio_voice", "music"):
            # radio/podcast always use the native pink 电台： prefix (repeat/caller id optional)
            tag, tag_color = "电台：", SPEAKER_PINK
        f_zh = self.font(27, False)
        f_en = self.font(18, False)
        # Windows main caption window: min(82% screen, 1600 logical px) wide; text sits 32 logical
        # px inside that window on left/right alignment. Main caption ignores EnSide (EnSide is
        # the NPC-lane English override); its English line follows SubSide.
        fw = int(min(CANVAS_W * 0.82, 1600 * self.unit))
        side_pad = 32 * self.unit
        max_w = min(1574 * self.unit, CANVAS_W - 80 * self.unit)
        align = self.sub_side
        img = self._render_text_caption(zh, en, tag, tag_color, f_zh, f_en, max_w, 2, 2,
                                        align=align, en_align=align, box_w=fw, box_pad=side_pad)
        if img is None:
            return None
        # Native main caption window is vertically centered around ~87.5-88% screen height.
        center_y = CANVAS_H - 140 * self.unit - ((27 * 3.2 + 40) * self.unit) / 2.0
        y = int(round(center_y - img.height / 2.0))
        x = self._aligned_lane_x(img.width, align)
        self._last_main_top = max(0, y)
        return img, x, max(0, y)

    def render_npc_lane(self, item: dict):
        if not self.show_captions or not item:
            return None
        zh = (item.get("translated_text") or item.get("translation") or "").strip()
        en = (item.get("source_text") or item.get("source") or "").strip()
        if not zh and not en:
            return None
        tag, tag_color = self._speaker_tag(item, is_npc=True)
        # Native NPC lane uses the same regular 27 px text as the main lane, just warm-yellow tag.
        f_zh = self.font(27, False)
        f_en = self.font(18, False)
        max_w = min(1574 * self.unit, CANVAS_W - 80 * self.unit)
        align = self.npc_side
        img = self._render_text_caption(zh, en, tag, tag_color, f_zh, f_en, max_w, 2, 1,
                                        align=align, en_align=self._en_align_for(align))
        if img is None:
            return None
        x = self._aligned_lane_x(img.width, align)
        return img, x, 0  # y assigned by caller (stacked above main)

    # ---------- radio lyrics layer (right side, no box) ----------
    def _cue_text(self, c: dict) -> tuple[str, str]:
        zh = (c.get("translation") or "").strip()
        en = (c.get("original") or "").strip()
        if not zh:
            zh, en = en, ""
        return zh, en

    def _music_pos_now(self, music: dict, now_us: int, cue_key) -> tuple[float, bool]:
        """Local playback position between worker snapshots (same 2.0s cap as native PosNow)."""
        try:
            pos = float(music.get("position_seconds") or 0.0)
        except Exception:
            pos = 0.0
        try:
            anchor = int(music.get("playout_us") or 0)
        except Exception:
            anchor = 0
        if anchor > 0:
            d = (now_us - anchor) / 1_000_000.0
            if 0.0 < d < 2.0:
                pos += d
        else:
            # Tests / older snapshots may not carry playout_us: anchor locally per cue.
            if self._music_pos_key != cue_key:
                self._music_pos_key = cue_key
                self._music_pos_anchor_pos = pos
                self._music_pos_anchor_us = now_us
            d = (now_us - self._music_pos_anchor_us) / 1_000_000.0
            if 0.0 < d < 2.0:
                pos = self._music_pos_anchor_pos + d
        return max(0.0, pos), anchor > 0

    def render_music(self, music: dict | None, now_us: int | None = None):
        if not self.show_music or not music:
            self._music_seen_key = None
            self._music_anim_from = None
            self.last_music_key = ""
            return None
        if now_us is None:
            now_us = time.perf_counter_ns() // 1000
        now_us = int(now_us)
        title = (music.get("title") or "").strip()
        artist = (music.get("artist") or "").strip()
        cues = [c for c in (music.get("cues") or []) if isinstance(c, dict)]
        cur_idx = music.get("current_index", -1)
        probe = Image.new("RGBA", (8, 8))
        pd = ImageDraw.Draw(probe)

        size_px = 37.0
        f_title = self.font(size_px * 0.78, True)
        f_artist = self.font(size_px * 0.56, False)
        f_cur = self.font(size_px, True)
        f_cur_en_base = self.font(size_px * 0.62, False)
        f_neighbor = self.font(size_px * 0.80, False)

        panel_w = int(round(0.23 * DESIGN_W * self.unit))  # 23% of 1920
        pad_right = max(2, int(round(3 * self.unit)))
        pad_left = pad_right
        row_w = panel_w - pad_right * 2
        margin_y = max(6, int(round(10 * self.unit)))
        # Windows MusicSide: right -> right-aligned text + panel pinned to right screen edge;
        # left -> left-aligned text + pinned left; center -> panel centered, text left-aligned.
        align_right = (self.music_side == "right")
        right_x = panel_w - pad_right
        text_x = right_x if align_right else pad_left
        text_anchor = "rt" if align_right else "lt"
        sw = max(1, int(round(1.1 * self.unit)))
        gap_block = max(2, int(round(4 * self.unit)))

        # Find current / previous / next cue (index first, fall back to list order).
        cur = None
        for c in cues:
            try:
                if int(c.get("index", -999)) == int(cur_idx):
                    cur = c
                    break
            except Exception:
                pass
        if cur is None and cues:
            cur = cues[0]
        prev = nxt = None
        if cur is not None and cues:
            try:
                ci = int(cur.get("index", -999))
                smaller = [c for c in cues if int(c.get("index", -999)) < ci]
                larger = [c for c in cues if int(c.get("index", -999)) > ci]
                if smaller:
                    prev = max(smaller, key=lambda c: int(c.get("index", -999)))
                if larger:
                    nxt = min(larger, key=lambda c: int(c.get("index", -999)))
            except Exception:
                prev = nxt = None
            if prev is None and nxt is None:
                try:
                    pos_i = cues.index(cur)
                    prev = cues[pos_i - 1] if pos_i > 0 else None
                    nxt = cues[pos_i + 1] if pos_i + 1 < len(cues) else None
                except ValueError:
                    pass

        # Cue identity drives the 300ms wheel animation (same as native animStartUs).
        cur_zh, cur_en = self._cue_text(cur) if cur is not None else ("", "")
        cur_key = None
        if cur is not None:
            cur_key = (music.get("audio_id"), cur.get("index"), cur.get("start_seconds"),
                       cur.get("end_seconds"), cur_zh, cur_en)
        if cur_key != self._music_seen_key:
            old_key = self._music_seen_key
            old_cur = self._music_seen_cue
            old_prev = self._music_seen_prev
            old_audio = self._music_seen_audio
            if (old_key is not None and cur_key is not None and self.music_arc > 0
                    and old_audio == music.get("audio_id") and old_cur is not None):
                self._music_anim_from = {"prev": old_prev, "cur": old_cur}
                self._music_anim_start_us = now_us
            else:
                self._music_anim_from = None
            self._music_seen_key = cur_key
            self._music_seen_cue = dict(cur) if cur is not None else None
            self._music_seen_prev = dict(prev) if prev is not None else None
            self._music_seen_audio = music.get("audio_id")

        pos, _has_anchor = self._music_pos_now(music, now_us, cur_key)

        # ---- current Chinese lines: fixed box + page by playback progress ----
        shown_lines: list[str] = []
        page_idx, pages = 0, 1
        if cur is not None and cur_zh:
            all_lines = self.wrap(pd, cur_zh, f_cur, row_w, 64)
            if self.music_fixed_box:
                boxl = self.music_box_lines
                if all_lines:
                    pages = (len(all_lines) + boxl - 1) // boxl
                    page_idx = 0
                    if pages > 1:
                        try:
                            c_start = float(cur.get("start_seconds") or 0.0)
                            c_end = float(cur.get("end_seconds") or 0.0)
                        except Exception:
                            c_start = c_end = 0.0
                        span = c_end - c_start
                        if span > 0.2 and (span / pages) >= 0.9:
                            prog = max(0.0, min(1.0, (pos - c_start) / span))
                            page_idx = min(pages - 1, int(prog * pages))
                        else:
                            pages = 1
                    shown_lines = all_lines[page_idx * boxl: page_idx * boxl + boxl]
            else:
                shown_lines = self.wrap(pd, cur_zh, f_cur, row_w, 3)
        elif cur is None and music.get("instrumental"):
            shown_lines = [self.ellipsis(pd, "器乐 / 无人声", f_neighbor, row_w)]

        # ---- English line: shrink to 70% first, then scroll in one clipped band ----
        en_use = ""
        en_font = f_cur_en_base
        en_w = 0.0
        en_scrolling = False
        if cur is not None and cur_en and self.music_en:
            en_use = cur_en
            en_w = pd.textlength(en_use, font=en_font)
            if en_w > row_w:
                if self.music_en_scroll:
                    # Native RowRTicker: shrink toward 70% first, scroll only if still too wide.
                    k = max(0.7, row_w / max(1.0, en_w))
                    en_font = self.font(size_px * 0.62 * k, False)
                    en_w = pd.textlength(en_use, font=en_font)
                    if en_w > row_w:
                        en_scrolling = True
                else:
                    # Native RowREllipsis: no shrink, truncate at base English size.
                    en_use = self.ellipsis(pd, en_use, en_font, row_w)
                    en_w = pd.textlength(en_use, font=en_font)
        ticker_off = 0.0
        if en_use and en_scrolling:
            tkey = (en_use, en_font.size)
            if self._music_ticker_key != tkey:
                self._music_ticker_key = tkey
                self._music_ticker_start_us = now_us
            t_sec = (now_us - self._music_ticker_start_us) / 1_000_000.0
            speed = 44.0 * self.unit
            gap_px = 26.0 * self.unit
            span_px = max(0.0, en_w - row_w)
            cycle = max(0.001, (span_px + gap_px) / max(1.0, speed))
            ticker_off = min(span_px, (t_sec % cycle) * speed)
        h_title = self.line_h(size_px * 0.78, 1.48)
        h_artist = self.line_h(size_px * 0.56, 1.55)
        h_cur = self.line_h(size_px, 1.32)
        # Native hEn = max(size*0.80, EnPx*1.24) + enGap; hLine = hZh + hEn.
        en_gap = int(round(max(4.0, size_px * 0.12) * self.unit))
        en_row_h = max(int(round(size_px * 0.80 * self.unit)),
                       int(round(f_cur_en_base.size * 1.24)))
        h_en = (en_row_h + en_gap) if self.music_en else 0

        # ---- prev / next one-line cues ----
        prev_text = ""
        if prev is not None:
            pz, pe = self._cue_text(prev)
            # Native prevRowText: first wrapped line at current size (no ellipsis / no second line).
            pwl = self.wrap(pd, pz or pe, f_cur, row_w, 64 if self.music_fixed_box else 3) if (pz or pe) else []
            prev_text = pwl[0] if pwl else ""
        next_text = ""
        if nxt is not None:
            nz, ne = self._cue_text(nxt)
            next_text = self.ellipsis(pd, nz or ne, f_neighbor, row_w) if (nz or ne) else ""

        # ---- vertical arc geometry ----
        arc_pct = self.music_arc
        if arc_pct > 0:
            dphi = min(1.45, (arc_pct / 100.0) * 2.2)
            ys_nb = abs(math.cos(dphi))
        else:
            dphi = 0.0
            ys_nb = 1.0

        # Panel height uses fixed-box reserved rows, while next hugs the actual content bottom.
        t_line = self.ellipsis(pd, title, f_title, row_w) if title else ""
        a_line = self.ellipsis(pd, artist, f_artist, row_w) if artist else ""
        div_h = max(2, int(round(2 * self.unit)))
        spacer_h = int(round(8 * self.unit))
        header_h = (h_title if t_line else 0) + (h_artist if a_line else 0) + div_h + spacer_h

        # Native geometry: hLine = hZh + hEn is the fixed pitch / reserved row, while the visible
        # prev row sits only hZh + GapPx above current top (stepUp = hZh + GapPx, default gap 0).
        h_en_res = h_en
        h_line = h_cur + h_en_res
        gap_mus = 0
        step_up = h_cur + gap_mus                 # native stepUp = hZh + GapPx
        prev_alloc = (h_line + gap_mus) if (len(cues) > 1 or prev_text) else 0
        next_alloc = (h_line + gap_mus) if (len(cues) > 1 or next_text) else 0
        cur_content_h = len(shown_lines) * h_cur + (h_en if en_use else 0)
        step_down = max(h_line, cur_content_h) + gap_mus
        cur_top = margin_y + header_h + prev_alloc
        prev_top = cur_top - step_up
        next_top = cur_top + step_down
        cur_reserved_h = (self.music_box_lines * h_cur if self.music_fixed_box
                          else max(1, len(shown_lines)) * h_cur) + h_en_res
        # Fixed box keeps a constant panel height: reserved current rows + next slot.
        body_bottom = cur_top + cur_reserved_h + next_alloc
        if next_text:
            body_bottom = max(body_bottom, next_top + h_cur)
        img_h = max(40, body_bottom + margin_y)

        # ---- 300ms smootherstep wheel animation ----
        anim_p = None
        if self._music_anim_from is not None:
            raw_p = (now_us - self._music_anim_start_us) / 300_000.0
            if raw_p >= 1.0:
                self._music_anim_from = None
            else:
                p = max(0.0, min(1.0, raw_p))
                anim_p = p * p * p * (p * (p * 6 - 15) + 10)

        anim_sig = ""
        if anim_p is not None and self._music_anim_from is not None:
            oc = self._music_anim_from.get("cur") or {}
            op = self._music_anim_from.get("prev") or {}
            anim_sig = (str(oc.get("translation") or oc.get("original") or ""),
                        str(op.get("translation") or op.get("original") or ""),
                        int(anim_p * 30))

        frame_key = repr((
            self.music_fixed_box, self.music_box_lines, self.music_en_scroll, self.music_arc,
            self.music_side,
            title, artist, tuple(shown_lines), en_use, page_idx, pages, prev_text, next_text,
            int(ticker_off), bool(en_scrolling), anim_sig,
        ))
        if self._music_cache_key == frame_key and self._music_cache_res is not None:
            self.last_music_key = frame_key
            return self._music_cache_res

        img = Image.new("RGBA", (panel_w, img_h), (0, 0, 0, 0))
        # Native contrast veil: transparent on the inner side -> subtle dark toward the screen
        # edge; left and right mirror each other, center has no edge veil.
        if self.music_side != "center":
            grad = Image.new("L", (48, 1))
            if align_right:
                grad.putdata([int(62 * (i / 47.0) ** 2.2) for i in range(48)])
            else:
                grad.putdata([int(62 * ((47 - i) / 47.0) ** 2.2) for i in range(48)])
            mask = grad.resize((panel_w, img_h), Image.BILINEAR)
            veil = Image.new("RGBA", (panel_w, img_h), (0, 0, 0, 0))
            veil.putalpha(mask)
            img.alpha_composite(veil)
        d = ImageDraw.Draw(img)

        hy = margin_y
        if t_line:
            d.text((text_x, hy), t_line, font=f_title, fill=MUSIC_WHITE, anchor=text_anchor,
                   stroke_width=sw, stroke_fill=(0, 0, 0, 120))
            hy += h_title
        if a_line:
            d.text((text_x, hy), a_line, font=f_artist, fill=(215, 219, 226, 215), anchor=text_anchor,
                   stroke_width=max(1, sw - 1), stroke_fill=(0, 0, 0, 120))
            hy += h_artist
        lw = int(min(row_w * 0.45, 360 * self.unit))
        lw = max(lw, min(row_w, int(96 * self.unit)))
        div_x = (panel_w - pad_right - lw) if align_right else pad_left
        d.rounded_rectangle((div_x, hy, div_x + lw, hy + max(2, int(round(1.5 * self.unit)))),
                            radius=max(1, int(round(self.unit))), fill=(210, 218, 232, 105))
        hy += div_h + spacer_h

        def line_strip(text: str, font, color, slot_h: int, alpha: float = 1.0,
                       ys: float = 1.0, sw_line: int | None = None):
            """Render one aligned lyric row to a strip, optionally squash/fade."""
            if not text or alpha <= 0.005:
                return None
            pad = sw + 4
            sh = slot_h + pad * 2
            st = Image.new("RGBA", (panel_w, sh), (0, 0, 0, 0))
            sd = ImageDraw.Draw(st)
            sd.text((text_x, pad), text, font=font, fill=color, anchor=text_anchor,
                    stroke_width=(sw if sw_line is None else sw_line), stroke_fill=(0, 0, 0, 120))
            if alpha < 0.999:
                aa = st.getchannel("A").point(lambda v: int(v * alpha))
                st.putalpha(aa)
            if 0.02 < ys < 0.999:
                nsh = max(1, int(round(sh * ys)))
                st = st.resize((panel_w, nsh), Image.LANCZOS)
            return st, pad, sh

        def paste_strip(st_info, y_base: int, slot_h: int = h_cur):
            if not st_info:
                return
            st, pad, orig_sh = st_info
            # Center the (possibly vertically squashed) row inside the slot.
            if st.height == orig_sh:
                oy = y_base - pad
            else:
                oy = y_base + (slot_h - st.height) // 2
            comp(st, 0, oy)

        def build_current_block(cue: dict | None, show_override: list[str] | None = None,
                                line_color=None, line_alpha: float = 1.0):
            bz, be = self._cue_text(cue) if cue is not None else ("", "")
            if show_override is not None:
                blines = show_override
            else:
                blines = self.wrap(pd, bz, f_cur, row_w, 64) if bz else []
                if self.music_fixed_box:
                    blines = blines[:self.music_box_lines]
                else:
                    blines = self.wrap(pd, bz, f_cur, row_w, 3) if bz else []
            be_use = be if (be and self.music_en and cue is not None) else ""
            bh = len(blines) * h_cur + (h_en if be_use else 0)
            blk = Image.new("RGBA", (panel_w, max(1, bh)), (0, 0, 0, 0))
            bd = ImageDraw.Draw(blk)
            yy = 0
            use_col = line_color if line_color is not None else MUSIC_GREEN
            for ln in blines:
                bd.text((text_x, yy), ln, font=f_cur, fill=use_col, anchor=text_anchor,
                        stroke_width=sw, stroke_fill=(0, 0, 0, 120))
                yy += h_cur
            if be_use:
                be_t = self.ellipsis(pd, be_use, f_cur_en_base, row_w)
                bd.text((text_x, yy + en_gap), be_t, font=f_cur_en_base, fill=(0, 235, 150, 205),
                        anchor=text_anchor, stroke_width=max(1, sw - 1), stroke_fill=(0, 0, 0, 120))
            if line_alpha < 0.999:
                aa = blk.getchannel("A").point(lambda v: int(v * line_alpha))
                blk.putalpha(aa)
            return blk, bh

        def comp(st, x0: int, y0: int):
            """alpha_composite with clipping to the panel (wheel rows can move off-panel)."""
            if st is None:
                return
            x0 = int(round(x0)); y0 = int(round(y0))
            sx = max(0, -x0); sy = max(0, -y0)
            dx = max(0, x0); dy = max(0, y0)
            w = min(st.width - sx, panel_w - dx)
            h = min(st.height - sy, img_h - dy)
            if w <= 0 or h <= 0:
                return
            if (sx, sy, w, h) != (0, 0, st.width, st.height):
                st = st.crop((sx, sy, sx + w, sy + h))
            img.alpha_composite(st, (dx, dy))

        if anim_p is not None and self._music_anim_from is not None:
            # Vertical wheel model (native 1.6.9):
            #   phiP = -dphi*p (old current rises to prev), phiC = dphi*(1-p) (new current rises
            #   from next slot), phiN = dphi*(2-p) (new next slides in from below).
            #   offset = R*sin(phi), row height = row * |cos(phi)|; 300ms smootherstep.
            old_cue = self._music_anim_from.get("cur")
            old_prev_cue = self._music_anim_from.get("prev")
            dphi_a = dphi if dphi > 0.01 else 0.0

            def mix_rgba(ca, cb, t: float):
                t = max(0.0, min(1.0, t))
                return tuple(int(round(ca[i] + (cb[i] - ca[i]) * t)) for i in range(4))

            nb_anim = (230, 234, 240, 112)  # native nbColor = neighbor alpha * 0.72
            old_cur_color = mix_rgba(MUSIC_GREEN, nb_anim, anim_p)
            new_cur_color = mix_rgba(nb_anim, MUSIC_GREEN, anim_p)
            if dphi_a > 0.01:
                Rup = step_up / math.sin(dphi_a)
                Rdn = step_down / math.sin(dphi_a)
            else:
                Rup = Rdn = 0.0
            phiP = -dphi_a * anim_p
            phiC = dphi_a * (1.0 - anim_p)
            phiN = dphi_a * (2.0 - anim_p)
            rollPrev = Rup * (math.sin(phiP) - math.sin(-dphi_a))
            rollMain = Rdn * math.sin(phiC)
            rollNext = Rdn * (math.sin(phiN) - math.sin(dphi_a))
            ys_prev_a = abs(math.cos(phiP)) if dphi_a > 0.01 else 1.0
            ys_next_a = abs(math.cos(phiN)) if dphi_a > 0.01 else 1.0

            # New next slides in below; draw first so the incoming current covers it.  Hold it
            # back during the first quarter-turn so it doesn't overlap the incoming block at 0ms.
            n_alpha = max(0.0, min(1.0, (anim_p - 0.25) / 0.35))
            if next_text and n_alpha > 0.01:
                ninfo = line_strip(next_text, f_neighbor, nb_anim, h_cur, alpha=n_alpha,
                                   ys=ys_next_a, sw_line=max(1, sw - 1))
                if ninfo:
                    st, pad, orig_sh = ninfo
                    ny = cur_top + step_down + rollNext
                    if st.height == orig_sh:
                        comp(st, 0, ny - pad)
                    else:
                        comp(st, 0, ny + (h_cur - st.height) // 2)

            # Old prev2 slides further up and fades out.
            if old_prev_cue is not None:
                opz, ope = self._cue_text(old_prev_cue)
                opt = self.ellipsis(pd, opz or ope, f_neighbor, row_w) if (opz or ope) else ""
                if opt:
                    phi2 = phiP - dphi_a
                    Rup2 = (h_line + gap_mus) / math.sin(dphi_a) if dphi_a > 0.01 else 0.0
                    roll2 = Rup2 * (math.sin(phi2) - math.sin(-dphi_a))
                    ys2 = abs(math.cos(phi2)) if dphi_a > 0.01 else 1.0
                    oalpha = max(0.0, 1.0 - anim_p)
                    oinfo = line_strip(opt, f_neighbor, (230, 234, 240, 112), h_cur, alpha=1.0,
                                       ys=ys2, sw_line=max(1, sw - 1))
                    if oinfo:
                        stt, pdd, _osh = oinfo
                        aaa = stt.getchannel("A").point(lambda v: int(v * oalpha))
                        stt.putalpha(aaa)
                        oinfo = (stt, pdd, _osh)
                    if oinfo:
                        st, pad, orig_sh = oinfo
                        oy = cur_top - step_up + roll2
                        if st.height == orig_sh:
                            comp(st, 0, oy - pad)
                        else:
                            comp(st, 0, oy + (h_cur - st.height) // 2)

            # Old current: first wrapped line only (native prevRowText), current size -> nb size,
            # main green -> neighbor, follows phiP up to the prev slot.
            if old_cue is not None:
                oz, oe = self._cue_text(old_cue)
                owrap = self.wrap(pd, oz, f_cur, row_w, 64 if self.music_fixed_box else 3) if oz else []
                old_row_text = owrap[0] if owrap else ""
                if old_row_text:
                    psz = size_px + (size_px * 0.80 - size_px) * anim_p
                    f_prev_a = self.font(psz, True)
                    py = cur_top - step_up + rollPrev
                    oinfo = line_strip(old_row_text, f_prev_a, old_cur_color, h_cur, 1.0,
                                       ys_prev_a, sw)
                    if oinfo:
                        st, pad, orig_sh = oinfo
                        if st.height == orig_sh:
                            comp(st, 0, py - pad)
                        else:
                            comp(st, 0, py + (h_cur - st.height) // 2)

            # New current block rises from the next slot along phiC, alpha ramps from neighbor.
            new_blk, _ = build_current_block(cur, shown_lines, line_color=new_cur_color)
            comp(new_blk, 0, cur_top + rollMain)
        else:
            if prev_text:
                paste_strip(line_strip(prev_text, f_neighbor, MUSIC_NEIGHBOR, h_cur, 1.0, ys_nb, max(1, sw - 1)),
                            prev_top)
            # Current lines (top-aligned inside the fixed box slot).
            y_line = cur_top
            is_inst = (cur is None and bool(music.get("instrumental")))
            for ln in shown_lines:
                if is_inst:
                    d.text((text_x, y_line), ln, font=f_neighbor, fill=(210, 216, 226, 170), anchor=text_anchor,
                           stroke_width=max(1, sw - 1), stroke_fill=(0, 0, 0, 120))
                else:
                    d.text((text_x, y_line), ln, font=f_cur, fill=MUSIC_GREEN, anchor=text_anchor,
                           stroke_width=sw, stroke_fill=(0, 0, 0, 120))
                y_line += h_cur
            # English line: aligned static, or one clipped scrolling band.
            if en_use:
                en_y = cur_top + len(shown_lines) * h_cur + en_gap
                if en_scrolling:
                    pad = sw + 4
                    strip_w = max(panel_w, int(math.ceil(en_w)) + pad * 2 + 4)
                    strip_h = en_row_h + pad * 2
                    st = Image.new("RGBA", (strip_w, strip_h), (0, 0, 0, 0))
                    sd = ImageDraw.Draw(st)
                    sd.text((pad, pad), en_use, font=en_font, fill=(0, 235, 150, 205), anchor="lt",
                            stroke_width=max(1, sw - 1), stroke_fill=(0, 0, 0, 120))
                    cx = int(round(ticker_off))
                    band = st.crop((cx, 0, min(strip_w, cx + int(row_w)), strip_h))
                    band_x = (panel_w - pad_right - int(row_w)) if align_right else pad_left
                    img.alpha_composite(band, (band_x, int(en_y - pad)))
                else:
                    d.text((text_x, en_y), en_use, font=en_font, fill=(0, 235, 150, 205), anchor=text_anchor,
                           stroke_width=max(1, sw - 1), stroke_fill=(0, 0, 0, 120))
            if next_text and next_top is not None:
                paste_strip(line_strip(next_text, f_neighbor, MUSIC_NEIGHBOR, h_cur, 1.0, ys_nb, max(1, sw - 1)),
                            next_top)

        if self.music_side == "left":
            x = 0
        elif self.music_side == "center":
            x = (CANVAS_W - panel_w) // 2
        else:
            x = CANVAS_W - panel_w
        y_pos = int(round(CANVAS_H * 0.48 - img_h / 2.0))
        y_pos = max(0, min(CANVAS_H - img_h, y_pos))
        res = (img, x, y_pos)
        self._music_cache_key = frame_key
        self._music_cache_res = res
        self.last_music_key = frame_key
        return res

    # ---------- police helpers ----------
    # ---------- Shift+F5 layout mode decorations ----------
    def decorate_layout_lane(self, name: str, img: Image.Image) -> Image.Image:
        """Draw dashed outline + lane label on a sample lane for drag/zoom mode."""
        img = img.convert("RGBA").copy()
        w, h = img.size
        d = ImageDraw.Draw(img)
        color = (0, 220, 255, 245)
        bw = max(2, int(round(1.5 * self.unit)))
        dash = max(8, int(round(7 * self.unit)))
        gap = max(5, int(round(5 * self.unit)))
        inset = max(1, bw // 2)
        x0, y0, x1, y1 = inset, inset, w - 1 - inset, h - 1 - inset
        x = x0
        while x < x1:
            d.line([(x, y0), (min(x + dash, x1), y0)], fill=color, width=bw)
            d.line([(x, y1), (min(x + dash, x1), y1)], fill=color, width=bw)
            x += dash + gap
        y = y0
        while y < y1:
            d.line([(x0, y), (x0, min(y + dash, y1))], fill=color, width=bw)
            d.line([(x1, y), (x1, min(y + dash, y1))], fill=color, width=bw)
            y += dash + gap
        return img

    def render_layout_guides(self, state=None):
        """Screen-crosshair guides (Windows GuideForm): 1px blue near center, 3px green after 1s snap."""
        st = state or {}
        out = {}
        mid_x = CANVAS_W // 2
        mid_y = CANVAS_H // 2
        if st.get("near_v") or st.get("snap_v"):
            snap = bool(st.get("snap_v"))
            w = 3 if snap else 1
            color = (90, 240, 160, 255) if snap else (120, 180, 255, 255)
            img = Image.new("RGBA", (w, CANVAS_H), color)
            out["layoutguidev"] = (img, mid_x - w // 2, 0)
        if st.get("near_h") or st.get("snap_h"):
            snap = bool(st.get("snap_h"))
            h = 3 if snap else 1
            color = (90, 240, 160, 255) if snap else (120, 180, 255, 255)
            img = Image.new("RGBA", (CANVAS_W, h), color)
            out["layoutguideh"] = (img, 0, mid_y - h // 2)
        return out

    def render_layout_hint(self):
        """Bottom pill with the layout-mode key/mouse help text."""
        text = "布局模式   Shift+F5 退出 · 左键拖动 · 滚轮/右键拖动缩放 · 双击复位 · Ctrl+Z 撤销"
        f = self.font(19, True)
        probe = ImageDraw.Draw(Image.new("RGBA", (4, 4)))
        tb = probe.textbbox((0, 0), text, font=f)
        tw, th = tb[2] - tb[0], tb[3] - tb[1]
        pad_x = int(round(22 * self.unit / 2))
        pad_y = int(round(12 * self.unit / 2))
        w, h = tw + pad_x * 2, th + pad_y * 2
        img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        d.rounded_rectangle([0, 0, w - 1, h - 1], radius=int(round(8 * self.unit / 2)),
                            fill=(10, 12, 16, 210), outline=(0, 220, 255, 230),
                            width=max(1, int(round(1.5 * self.unit))))
        d.text((pad_x - tb[0], pad_y - tb[1]), text, font=f, fill=(240, 248, 255, 255))
        return img, (CANVAS_W - w) // 2, CANVAS_H - h - int(round(18 * self.unit))

    @staticmethod
    def _stage_phase(dep: dict) -> str:
        st = str(dep.get("stage") or "").lower()
        if st in ("on_scene", "arrived", "active", "set", "done", "scene"):
            return "on_scene"
        if st in ("enroute", "en_route", "dispatched", "requested", "reported", "expected", "incoming"):
            return "incoming"
        if st in ("deploying", "setup"):
            return "deploying"
        if st in ("withdrawing", "withdrawn", "cleared"):
            return "leaving"
        if st in ("unavailable",):
            return "unavailable"
        if st in ("pending", "ordered"):
            return "pending"
        return "reported"

    @staticmethod
    def _stage_unit(dep: dict) -> str:
        raw = str(dep.get("unit") or "").strip()
        low = raw.lower()
        label = str(dep.get("label") or "").strip()
        if any(k in low for k in ("swat", "tactical", "战术")):
            return "战术"
        if any(k in low for k in ("air", "heli", "drone", "空中", "直升机")):
            return "空中支援"
        if any(k in low for k in ("k9", "dog", "警犬")):
            return "警犬"
        if any(k in low for k in ("barricade", "路障", "spike")):
            return "路障"
        if any(k in low for k in ("military", "army", "军方")):
            return "军方"
        if any(k in low for k in ("ground", "patrol", "police", "警力", "增援")):
            return "警力"
        if "急救" in raw or "ems" in low or "medic" in low:
            return ""
        return label or raw or "支援"

    def _stage_label(self, dep: dict) -> tuple[str, str]:
        unit = self._stage_unit(dep)
        phase = self._stage_phase(dep)
        glyph = {"on_scene": "●", "incoming": "○", "pending": "·", "deploying": "▲",
                 "leaving": "–", "unavailable": "×"}.get(phase, "·")
        if not unit:
            label = str(dep.get("label") or "")
            return glyph, label
        if unit == "路障":
            if phase == "pending":
                return glyph, "路障待部署"
            if phase == "on_scene":
                return glyph, str(dep.get("label") or "路障已设置")
        table = {
            "pending": "等待" + unit,
            "incoming": unit + "在途",
            "on_scene": unit + "已到场",
            "leaving": unit + "撤离中",
            "unavailable": unit + "不可用",
            "deploying": unit + "部署中",
            "reported": unit + "通报",
        }
        if phase in table:
            return glyph, table[phase]
        return glyph, str(dep.get("label") or unit)

    def _wanted_tone(self, status: dict) -> tuple[tuple[int, int, int, int], str]:
        vis = status.get("visual") if isinstance(status.get("visual"), dict) else {}
        vs = str(vis.get("state") or "").lower()
        ws = str((status.get("wantedStyle") or {}).get("state") or "").lower() if isinstance(status.get("wantedStyle"), dict) else ""
        wp = str((status.get("wantedPhase") or {}).get("state") or "").lower() if isinstance(status.get("wantedPhase"), dict) else ""
        dstate = ws or (
            "pursuit" if vs in ("visual", "regained") else
            "visual_lost" if vs == "lost" else
            "reported" if vs in ("reported", "suspected") else
            "responding"
        )
        if dstate == "inactive" or wp == "inactive":
            return WANTED_INACTIVE, "inactive"
        if dstate.startswith("heat") or wp == "heat":
            return WANTED_RED, dstate or "heat"
        if dstate == "visual_lost":
            return WANTED_GREY, dstate
        if dstate in ("pursuit", "reported"):
            return TEXT_WHITE, dstate
        return WANTED_GREY, dstate

    def _police_head(self, status: dict) -> str:
        vis = status.get("visual") if isinstance(status.get("visual"), dict) else {}
        search = status.get("search") if isinstance(status.get("search"), dict) else {}
        vs = str(vis.get("state") or "").lower()
        ss = str(search.get("state") or "").lower()
        vmap = {"visual": "报告目视", "spot": "报告目视", "regained": "恢复目视",
                "lost": "失去目视", "reported": "接到报案", "suspected": "疑似发现"}
        smap = {"active": "继续搜索", "ordered": "已下达搜索指令", "standdown": "已下达撤回指令"}
        v_label = vmap.get(vs, "")
        s_label = smap.get(ss) or str(search.get("label") or "")
        head = ""
        if v_label or s_label:
            if v_label and s_label and vs == "lost" and ss == "active":
                head = v_label + " · " + s_label
            elif v_label:
                head = v_label
            elif s_label:
                head = s_label
        if not head:
            ws = str((status.get("wantedStyle") or {}).get("state") or "").lower() if isinstance(status.get("wantedStyle"), dict) else ""
            wp = str((status.get("wantedPhase") or {}).get("state") or "").lower() if isinstance(status.get("wantedPhase"), dict) else ""
            if ws == "reported":
                head = "接到报案"
            elif ws == "inactive":
                head = "未激活"
            elif ws == "responding" or wp == "responding":
                head = "正在响应"
            elif ws.startswith("heat") or wp == "heat":
                head = "区域警戒"
            elif ws == "pursuit":
                head = "追捕中"
            elif ws:
                head = {"visual_lost": "失去目视"}.get(ws, "正在响应")
        return head

    @staticmethod
    def _age_text(age_seconds) -> str:
        try:
            s = float(age_seconds or 0)
        except Exception:
            s = 0.0
        if s < 5:
            return "刚刚"
        if s < 60:
            return f"{int(s)}秒前"
        if s < 3600:
            return f"{int(s / 60)}分钟前"
        return f"{int(s / 3600)}小时前"

    def _police_rows(self, status: dict):
        """Native BuildStatusCard rows: (label, value, red_prefix, icon)."""
        rows = []
        loc = status.get("location")
        if isinstance(loc, dict):
            place = str(loc.get("place") or "").strip()
            direction = str(loc.get("direction") or "").strip()
            if not place:
                place = str(loc.get("label") or "").strip()
            if place:
                val = place + (" · " + direction if direction else "")
                rows.append(("最后位置", val, "", "pin"))
        mob = status.get("mobility")
        if isinstance(mob, dict):
            mv = str(mob.get("description") or "").strip()
            if not mv:
                mv = str(mob.get("model") or "").strip()
            if not mv:
                mv = str(mob.get("vehicleClass") or "").strip()
            if not mv and str(mob.get("mode") or "").lower() == "foot":
                mv = "徒步"
            if mv:
                col = str(mob.get("colorLabel") or "").strip()
                if col and col not in mv:
                    mv = col + mv
                elif col and mv.startswith(col):
                    pass
                rows.append(("载具", mv, col if col and mv.startswith(col) else "", "car"))
        susp = status.get("suspects")
        if isinstance(susp, dict):
            sl = str(susp.get("label") or "").strip()
            if not sl and str(susp.get("state") or "").lower() == "split":
                sl = "多名嫌犯 · 已分开"
            if sl:
                rows.append(("嫌犯", sl, "", ""))
        apps = []
        raw_apps = status.get("appearances")
        if isinstance(raw_apps, list):
            apps = [a for a in raw_apps if isinstance(a, dict)]
        if not apps and isinstance(status.get("appearance"), dict):
            apps = [status["appearance"]]
        if apps:
            has_attr = any(str(a.get("subjectId") or "") in ("suspect_a", "suspect_b", "suspect_c") for a in apps)
            limit = 3 if has_attr else 2
            seen = set()
            shown = 0
            for app in apps:
                sid = str(app.get("subjectId") or "")
                if sid in seen:
                    continue
                if has_attr and sid not in ("suspect_a", "suspect_b", "suspect_c"):
                    continue
                desc = str(app.get("description") or "").strip()
                if not desc:
                    sex = str(app.get("sex") or "").strip()
                    build = str(app.get("build") or "").strip()
                    age = str(app.get("age") or "").strip()
                    desc = (sex + (" · " + build if build else "") + (" · " + age if age else "")).strip()
                if not desc:
                    continue
                seen.add(sid)
                if sid == "suspect_a":
                    label = "外观 A"
                elif sid == "suspect_b":
                    label = "外观 B"
                elif sid == "suspect_c":
                    label = "外观 C"
                elif sid == "suspect_single":
                    label = "外观补充" if has_attr else "外观"
                else:
                    label = "外观补充" if (has_attr or shown > 0) else "外观"
                rows.append((label, desc, "", ""))
                shown += 1
                if shown >= limit:
                    break
        cl = status.get("clothing")
        if isinstance(cl, list) and cl:
            person = cl[0]
            if isinstance(person, dict) and isinstance(person.get("parts"), dict):
                parts = person["parts"]
                vals = []
                for key, lab in (("headgear", "头部"), ("fullBody", "全身"), ("top", "上装"), ("bottom", "下装")):
                    part = parts.get(key)
                    if not isinstance(part, dict):
                        continue
                    val = (str(part.get("colorLabel") or "") + str(part.get("type") or "")).strip()
                    if not val:
                        val = str(part.get("description") or "").strip()
                    if val:
                        vals.append(lab + " " + val)
                if vals:
                    rows.append(("衣着", " · ".join(vals), "", ""))
        threat = status.get("threat")
        if isinstance(threat, dict):
            tl = str(threat.get("label") or "").strip()
            if tl:
                rows.append(("威胁", tl, "", ""))
        return rows[:6]

    def _support_chips(self, status: dict):
        """List of (glyph, label, alarm) from deployments, native-like ordering."""
        ws = str((status.get("wantedStyle") or {}).get("state") or "").lower() if isinstance(status.get("wantedStyle"), dict) else ""
        wp = str((status.get("wantedPhase") or {}).get("state") or "").lower() if isinstance(status.get("wantedPhase"), dict) else ""
        if ws.startswith("heat") or wp == "heat":
            return []
        deps = status.get("deployments")
        if not isinstance(deps, list):
            return []
        keep = []
        for d in deps:
            if not isinstance(d, dict):
                continue
            if not str(d.get("stage") or "").strip():
                continue
            low_unit = str(d.get("unit") or "").lower()
            if low_unit in ("ems", "急救", "急救单位") or "急救" in str(d.get("unit") or ""):
                continue
            if self._stage_phase(d) in ("withdrawn", "leaving"):
                continue
            if not self._stage_unit(d):
                continue
            keep.append(d)
            if len(keep) >= 6:
                break
        rank = {"on_scene": 0, "deploying": 1, "incoming": 2, "pending": 3, "reported": 4, "unavailable": 5}
        keep.sort(key=lambda d: rank.get(self._stage_phase(d), 9))
        out = []
        for d in keep:
            glyph, label = self._stage_label(d)
            if not label:
                continue
            phase = self._stage_phase(d)
            mil = self._stage_unit(d) == "军方"
            alarm = (phase == "on_scene") or (mil and phase in ("incoming", "deploying"))
            out.append((glyph, label, alarm))
        return out

    def _draw_row_icon(self, d: ImageDraw.ImageDraw, kind: str, x: float, cy: float, s: float, color):
        w = max(1, int(round(s * 0.09)))
        if kind == "car":
            d.rounded_rectangle((x, cy - s * 0.10, x + s, cy + s * 0.30), radius=max(1, int(s * 0.12)),
                                outline=color, width=w)
            d.line((x + s * 0.20, cy - s * 0.10, x + s * 0.33, cy - s * 0.34), fill=color, width=w)
            d.line((x + s * 0.33, cy - s * 0.34, x + s * 0.67, cy - s * 0.34), fill=color, width=w)
            d.line((x + s * 0.67, cy - s * 0.34, x + s * 0.80, cy - s * 0.10), fill=color, width=w)
            d.ellipse((x + s * 0.16, cy + s * 0.22, x + s * 0.34, cy + s * 0.40), fill=color)
            d.ellipse((x + s * 0.66, cy + s * 0.22, x + s * 0.84, cy + s * 0.40), fill=color)
        elif kind == "pin":
            d.ellipse((x + s * 0.22, cy - s * 0.42, x + s * 0.78, cy + s * 0.14), outline=color, width=w)
            d.line((x + s * 0.29, cy + s * 0.08, x + s * 0.50, cy + s * 0.42), fill=color, width=w)
            d.line((x + s * 0.71, cy + s * 0.08, x + s * 0.50, cy + s * 0.42), fill=color, width=w)
            d.ellipse((x + s * 0.45, cy - s * 0.19, x + s * 0.55, cy - s * 0.09), fill=color)

    def _build_police_body(self, status: dict | None):
        """Also returns the card bitmap and optional major event bitmap."""
        if not status:
            return None, None
        u = self.unit
        probe = Image.new("RGBA", (8, 8))
        pd = ImageDraw.Draw(probe)
        px_head, px_body, px_meta = 17, 14, 12
        f_head = self.font(px_head, True)
        f_body = self.font(px_body, False)
        f_meta = self.font(px_meta, False)

        card_w = int(round(400 * u))
        pad = 16 * u
        pad_v = 13 * u
        col_gap = 10 * u
        row_gap = 9 * u
        line_gap = 4 * u
        gutter = 17 * u
        head_h = self.line_h(px_head, 1.35)
        body_h = self.line_h(px_body, 1.32)
        meta_h = self.line_h(px_meta, 1.32)

        head = self._police_head(status)
        rows = self._police_rows(status)
        chips = self._support_chips(status)
        tone, _dstate = self._wanted_tone(status)

        # Bare auxiliary chips shouldn't make an empty card (native rule).
        if not head and not rows and not chips:
            return None, None

        label_max = 0.0
        for r in rows:
            label_max = max(label_max, pd.textlength(r[0], font=f_meta))
        label_w = label_max + gutter + 4 * u
        val_w = max(40 * u, card_w - pad * 2 - label_w - col_gap)

        wrapped = []
        rows_h = 0.0
        for r in rows:
            lines = self.wrap(pd, r[1], f_body, val_w, 3)
            if not lines:
                lines = [""]
            wrapped.append(lines)
            rows_h += len(lines) * body_h + (len(lines) - 1) * line_gap + row_gap

        bare_card = not head and not rows
        top_block_h = (head_h + 10 * u + max(1.0, u) + 10 * u) if head else 0.0

        chip_h = max(18 * u, meta_h + 6 * u)
        chip_gap = 5 * u
        inner_w = card_w - pad * 2
        chip_sizes = []
        for g, lab, _al in chips:
            gw = pd.textlength(g, font=f_meta)
            lw = pd.textlength(lab, font=f_meta)
            chip_sizes.append((gw, lw, 6 * u + gw + 4 * u + lw + 5 * u))
        chip_rows = []
        cur = []
        cx = 0.0
        for i, (_gw, _lw, cw) in enumerate(chip_sizes):
            if cur and (len(cur) >= 3 or cx + cw > inner_w):
                chip_rows.append(cur)
                cur = []
                cx = 0.0
            cur.append(i)
            cx += cw + chip_gap
        if cur:
            chip_rows.append(cur)
        chips_h = (chip_gap + len(chip_rows) * chip_h + max(0, len(chip_rows) - 1) * chip_gap) if chip_rows else 0.0
        if bare_card and chip_rows:
            chips_h -= chip_gap

        total_h = int(round(pad_v * 2 + top_block_h + rows_h + chips_h)) + 2
        img = Image.new("RGBA", (card_w + 1, max(20, total_h)), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        radius = int(round(16 * u))
        border_w = max(1, int(round(u)))
        d.rounded_rectangle((0, 0, img.width - 1, img.height - 1), radius=radius,
                            fill=CARD_BG, outline=(tone[0], tone[1], tone[2], 158), width=border_w)

        y = pad_v
        if head:
            age_str = self._age_text(status.get("_age_seconds"))
            age_w = 72 * u
            head_max_w = card_w - pad * 2 - age_w
            head_lines = self.wrap(pd, head, f_head, head_max_w, 1)
            head_txt = head_lines[0] if head_lines else head
            d.text((pad, y), head_txt, font=f_head, fill=TEXT_WHITE, anchor="lt")
            if age_str:
                d.text((card_w - pad, y + 2 * u), age_str, font=f_meta, fill=META_GRAY, anchor="rt")
            y += head_h + 10 * u
            d.line((pad, y, card_w - pad, y), fill=CARD_DIVIDER, width=max(1, int(round(u))))
            y += 10 * u + max(1.0, u)

        for i, r in enumerate(rows):
            label, value, red_prefix, icon = r
            if icon:
                self._draw_row_icon(d, icon, pad, y + meta_h * 0.55, 13 * u, META_GRAY)
            lx = pad + gutter
            d.text((lx, y + 2 * u), label, font=f_meta, fill=META_GRAY, anchor="lt")
            vx = pad + label_w + col_gap
            vy = y
            for li, ln in enumerate(wrapped[i]):
                if li == 0 and red_prefix and ln.startswith(red_prefix):
                    rw = pd.textlength(red_prefix, font=f_body)
                    d.text((vx, vy), red_prefix, font=f_body, fill=WANTED_RED, anchor="lt")
                    d.text((vx + rw, vy), ln[len(red_prefix):], font=f_body, fill=TEXT_WHITE, anchor="lt")
                else:
                    d.text((vx, vy), ln, font=f_body, fill=TEXT_WHITE, anchor="lt")
                vy += body_h + line_gap
            y += len(wrapped[i]) * body_h + (len(wrapped[i]) - 1) * line_gap + row_gap

        if chip_rows:
            if not bare_card:
                y += chip_gap
            for ri, row_idx in enumerate(chip_rows):
                cx2 = pad
                for idx in row_idx:
                    glyph, label, alarm = chips[idx]
                    gw, lw, cw = chip_sizes[idx]
                    cr = (cx2, y, cx2 + cw, y + chip_h)
                    d.rounded_rectangle(cr, radius=max(1, int(round(4 * u))),
                                        fill=CHIP_ALARM_BG if alarm else CHIP_BG,
                                        outline=CHIP_ALARM_BORDER if alarm else CHIP_BORDER,
                                        width=max(1, int(round(u))))
                    gcx = cx2 + 6 * u
                    gly_color = CHIP_ALARM_TEXT if alarm else CHIP_TEXT
                    lab_color = TEXT_WHITE if alarm else TEXT_SOFT
                    # vertically center text inside the chip
                    ty = y + (chip_h - meta_h) / 2.0
                    d.text((gcx, ty), glyph, font=f_meta, fill=gly_color, anchor="lt")
                    d.text((gcx + gw + 4 * u, ty), label, font=f_meta, fill=lab_color, anchor="lt")
                    cx2 += cw + chip_gap
                y += chip_h + chip_gap

        # optional major event bar below the card
        maj = status.get("majorEvent")
        major_img = None
        try:
            status_age = float(status.get("_age_seconds") or 0)
        except Exception:
            status_age = 0.0
        if isinstance(maj, dict) and status_age <= 6.5:
            label = str(maj.get("label") or "").strip()
            if label:
                kind = str(maj.get("kind") or "")
                crit = kind == "support"
                radio = kind == "radio_report"
                glyph = "·" if radio else "▲"
                tail = "无线电通报" if radio else "警情变更"
                m_body = self.font(14, True)
                m_meta = self.font(11, False)
                m_body_h = self.line_h(14, 1.35)
                m_meta_h = self.line_h(11, 1.35)
                m_pad = 10 * u
                m_gap = 7 * u
                gw = pd.textlength(glyph, font=m_body)
                lw = pd.textlength(label, font=m_body)
                tw = pd.textlength(tail, font=m_meta)
                mw = int(max(300 * u, m_pad * 2 + gw + m_gap + lw + m_gap + tw)) + 1
                mh = int(max(30 * u, m_body_h + 12 * u)) + 1
                major_img = Image.new("RGBA", (mw, mh), (0, 0, 0, 0))
                md = ImageDraw.Draw(major_img)
                mbg = (41, 11, 11, 209) if crit else CARD_BG
                mbr = WANTED_RED if crit else (255, 255, 255, 120)
                md.rounded_rectangle((0, 0, mw - 1, mh - 1), radius=max(2, int(round(10 * u))),
                                     fill=mbg, outline=mbr, width=max(1, int(round(u))))
                cy = mh / 2.0
                bx = m_pad
                md.text((bx, cy), glyph, font=m_body, fill=WANTED_RED if crit else (196, 196, 196, 255), anchor="lm")
                bx += gw + m_gap
                md.text((bx, cy), label, font=m_body, fill=TEXT_WHITE, anchor="lm")
                md.text((mw - m_pad, cy), tail, font=m_meta, fill=(196, 196, 196, 255), anchor="rm")
                try:
                    age = float(status.get("_age_seconds") or 0)
                except Exception:
                    age = 0.0
                remain = max(0.0, min(1.0, 1.0 - age / 6.5))
                bar_h = max(1, int(round(2 * u)))
                md.rectangle((0, mh - 1 - bar_h, int((mw - 1) * remain), mh - 1),
                             fill=(217, 237, 41, 57) if crit else (217, 196, 196, 196))
        return img, major_img

    # ---------- police channel caption plates (300-500 logical px wide) ----------
    @staticmethod
    def _police_identity(item: dict) -> tuple[str, tuple[int, int, int, int]]:
        role = str(item.get("speaker_role") or "").lower()
        speaker = str(item.get("speaker") or "").lower()
        r = role + " " + speaker
        if "dispatch" in r or "central" in r or "调度" in r or "dispatch" in role:
            return "调度中心", INK_DISPATCH
        if "air" in r or "heli" in r or "空中" in r:
            return "空中支援", INK_AIR
        if "officer" in r or "police" in r or "lspd" in r or "cop" in r or "警员" in r:
            return "警员", INK_OFFICER
        if role == "dispatcher":
            return "调度中心", INK_DISPATCH
        if role == "officer":
            return "警员", INK_OFFICER
        return "警用电台", INK_OTHER

    def _draw_headset_icon(self, d: ImageDraw.ImageDraw, ix: float, iy: float, icon_w: float, ink, pw: int):
        r = icon_w * 0.40
        d.arc((ix, iy + r * 0.15, ix + r * 2, iy + r * 1.75), start=180, end=360, fill=ink, width=pw)
        d.rectangle((ix - r * 0.08, iy + r * 0.95, ix + r * 0.34, iy + r * 1.9), fill=ink)
        d.rectangle((ix + r * 1.66, iy + r * 0.95, ix + r * 2.08, iy + r * 1.9), fill=ink)
        d.line((ix + r * 1.87, iy + r * 1.9, ix + r * 1.2, iy + r * 2.25), fill=ink, width=pw)

    def _build_police_caps(self, narrow_caps: list[dict] | None):
        caps = []
        for item in (narrow_caps or [])[: self.police_max_caps]:
            if not isinstance(item, dict):
                continue
            primary = (item.get("translated_text") or item.get("translation") or "").strip()
            source = (item.get("source_text") or item.get("source") or "").strip()
            if not primary and not source:
                continue
            if not primary:
                primary, source = source, ""
            label, ink = self._police_identity(item)
            u = self.unit
            probe = Image.new("RGBA", (8, 8))
            pd = ImageDraw.Draw(probe)
            px_cap, px_src, px_meta = 16, 11, 11
            f_cap = self.font(px_cap, True)
            f_src = self.font(px_src, False)
            f_meta = self.font(px_meta, True)
            pad = 12 * u
            pad_v = 8 * u
            gap_line = 2 * u
            radius = 2 * u
            badge_gap = 9 * u
            icon_w = 12 * u
            cap_h = self.line_h(px_cap, 1.28)
            src_h = self.line_h(px_src, 1.28)
            meta_h = self.line_h(px_meta, 1.30)
            label_w = pd.textlength(label, font=f_meta)
            # leave room for the icon, the label and both inner paddings (keeps 4-char
            # labels like 调度中心/空中支援 from being clipped, as happened in the first pass)
            badge_w = max(58 * u, 6 * u + icon_w + 4 * u + label_w + 4 * u)
            badge_h = max(18 * u, meta_h + 4 * u)
            max_w = 500 * u
            min_w = 180 * u
            text_x = pad + badge_w + badge_gap
            max_text_w = max_w - pad - text_x
            prim_txt = self.ellipsis(pd, primary, f_cap, max_text_w)
            src_txt = self.ellipsis(pd, source, f_src, max_text_w) if source else ""
            cap_w = pd.textlength(prim_txt, font=f_cap)
            src_w = pd.textlength(src_txt, font=f_src) if src_txt else 0
            body_w = max(cap_w, src_w)
            w = int(round(min(max_w, max(min_w, pad * 2 + badge_w + badge_gap + body_w)))) + 1
            h = int(round(max(32 * u, pad_v * 2 + cap_h + (gap_line + src_h if src_txt else 0)))) + 1
            img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
            d = ImageDraw.Draw(img)
            r = max(1, int(round(radius)))
            d.rounded_rectangle((0, 0, w - 1, h - 1), radius=r, fill=PLATE_BG)
            rail_w = max(2, int(round(3 * u)))
            rail_y0 = int(round(radius))
            d.rounded_rectangle((0, rail_y0, rail_w, h - 1 - rail_y0), radius=max(1, rail_w // 2),
                                fill=(ink[0], ink[1], ink[2], 184))
            # speaker badge
            br_x = pad
            br_y = (h - 1 - badge_h) / 2.0
            d.rounded_rectangle((br_x, br_y, br_x + badge_w, br_y + badge_h),
                                radius=max(1, int(round(2 * u))),
                                fill=(ink[0], ink[1], ink[2], 26),
                                outline=(ink[0], ink[1], ink[2], 90),
                                width=max(1, int(round(u))))
            icon_x = br_x + 6 * u
            icon_y = br_y + (badge_h - icon_w) / 2.0
            self._draw_headset_icon(d, icon_x, icon_y, icon_w, ink, max(1, int(round(1.3 * u))))
            lab_x = br_x + 6 * u + icon_w + 4 * u
            lab_max = max(1.0, br_x + badge_w - 4 * u - lab_x)
            lab_txt = self.ellipsis(pd, label, f_meta, lab_max)
            d.text((lab_x + lab_max / 2.0, br_y + badge_h / 2.0), lab_txt, font=f_meta, fill=ink, anchor="mm")
            # primary + source lines with native black ring (keep them readable over the plate)
            sw = max(1, int(round(1.0 * u)))
            ty = pad_v
            tx = text_x
            d.text((tx, ty), prim_txt, font=f_cap, fill=TEXT_WHITE, anchor="lt",
                   stroke_width=sw, stroke_fill=OUTLINE)
            if src_txt:
                en_y = ty + cap_h + gap_line - src_h * 0.14
                d.text((tx, en_y), src_txt, font=f_src, fill=(255, 255, 255, 215), anchor="lt",
                       stroke_width=sw, stroke_fill=OUTLINE)
            caps.append(img)
        return caps

    def _stack_column(self, blocks: list[Image.Image], gap: int):
        blocks = [b for b in blocks if b is not None]
        if not blocks:
            return None
        width = max(b.width for b in blocks)
        height = sum(b.height for b in blocks) + gap * max(0, len(blocks) - 1)
        out = Image.new("RGBA", (width, height), (0, 0, 0, 0))
        y = 0
        for b in blocks:
            out.alpha_composite(b, (0, y))
            y += b.height + gap
        return out

    def _police_column_xy(self, height: int):
        """Native plate anchor: left 32px, bottom baseline at 76% screen, shifted up 30%."""
        u = self.unit
        side = int(round(32 * u))
        bottom = int(round(CANVAS_H * 0.76))
        base_top = bottom - height
        max_top = max(0, CANVAS_H - height)
        base_top = max(0, min(max_top, base_top))
        up = base_top
        top = base_top - int(round(up * 30 / 100.0))
        top = max(0, min(max_top, top))
        return side, top

    def render_police(self, status: dict | None, narrow_caps: list[dict] | None):
        """Combined card + major event + narrow captions (split disabled)."""
        if not self.show_police:
            return None
        card_img, major_img = self._build_police_body(status)
        cap_imgs = self._build_police_caps((narrow_caps or [])[: self.police_max_caps])
        gap = max(2, int(round(8 * self.unit)))
        blocks = [b for b in (card_img, major_img) if b is not None] + cap_imgs
        layer = self._stack_column(blocks, gap)
        if layer is None:
            return None
        x, y = self._police_column_xy(layer.height)
        return layer, x, y

    def render_police_card(self, status: dict | None):
        """Police card + major event alone, for split mode."""
        if not self.show_police or not status:
            return None
        card_img, major_img = self._build_police_body(status)
        blocks = [b for b in (card_img, major_img) if b is not None]
        gap = max(2, int(round(8 * self.unit)))
        layer = self._stack_column(blocks, gap)
        if layer is None:
            return None
        x, y = self._police_column_xy(layer.height)
        return layer, x, y

    def render_police_captions(self, narrow_caps: list[dict] | None):
        """Narrow police captions alone, placed at the configured split position."""
        if not self.show_police:
            return None
        cap_imgs = self._build_police_caps((narrow_caps or [])[: self.police_max_caps])
        if not cap_imgs:
            return None
        gap = max(2, int(round(8 * self.unit)))
        layer = self._stack_column(cap_imgs, gap)
        if layer is None:
            return None
        x = max(0, min(CANVAS_W - layer.width, self.police_cap_x))
        y = max(0, min(CANVAS_H - layer.height, self.police_cap_y))
        return layer, x, y

    # ---------- police extra lane (center-upper plain outlined text, Windows extra0..2) ----------
    def render_police_extra(self, item: dict | None):
        """Plain outlined police extra caption (no panel/badge), default center at 18% screen height."""
        if not self.show_police or not self.police_extra or not isinstance(item, dict):
            return None
        primary = (item.get("translated_text") or item.get("translation") or "").strip()
        source = (item.get("source_text") or item.get("source") or "").strip()
        if not primary and not source:
            return None
        if not primary:
            primary, source = source, ""
        label, ink = self._police_identity(item)
        tag = label + "："
        # Keep the per-role police identity colors (调度中心/警员/空中支援) instead of forcing
        # the radio pink prefix; the user prefers the earlier role-colored prefixes.
        f_zh = self.font(30, True)
        f_en = self.font(20, False)
        max_w = CANVAS_W * 0.82
        align = self.police_extra_side
        # Windows RenderExtraPolice: the window is at least 82% screen wide and stays centered;
        # PoliceExtraSide only moves the text inside that window.
        img = self._render_text_caption(primary, source, tag, ink, f_zh, f_en, max_w, 2, 2,
                                        align=align, en_align=align,
                                        box_w=int(round(CANVAS_W * 0.82)), box_pad=max(2, int(round(4 * self.unit))))
        if img is None:
            return None
        x = int(round((CANVAS_W - img.width) / 2.0))
        y = int(round(CANVAS_H * 0.18 - img.height / 2.0))
        return img, x, max(0, y)
