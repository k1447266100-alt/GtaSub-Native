#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Horizontal alignment parity (Windows sub_side / npc_side / en_side / music_side / police_extra_side)."""
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
LINUX = HERE.parent
sys.path.insert(0, str(LINUX))
from PIL import Image, ImageDraw
from hud_render import HudRenderer, CANVAS_W, DESIGN_W
from gtasub_linux import read_config

SHORT_ZH_LONG_EN = {
    "source": "All units, suspect vehicle heading east on Mirror Park Boulevard.",
    "translation": "各单位注意",
    "source_kind": "radio", "speaker": "", "speaker_role": "",
}
LONG_ZH_SHORT_EN = {
    "source": "All units, copy.",
    "translation": "各单位注意，嫌犯车辆正沿镜园大道向东行驶。",
    "source_kind": "radio", "speaker": "", "speaker_role": "",
}
DEMO_NPC = {
    "translated_text": "你看见那辆车了吗？",
    "source_text": "Did you see that car?",
    "source_kind": "npc", "npc_slot": 0, "npc_group": "align_g",
}
DEMO_MUSIC = {
    "title": "Midnight City", "artist": "M83", "instrumental": False, "current_index": 12,
    "cues": [
        {"index": 11, "original": "Waiting for a ride in the dark", "translation": "在黑暗中等待搭车"},
        {"index": 12, "original": "The night city grows, look and see her eyes", "translation": "夜色渐深，看着她的眼睛"},
        {"index": 13, "original": "Live forever inside my mind", "translation": "永远活在我的脑海里"},
    ],
}


def bands(img):
    """Return non-empty horizontal ink bands [(x0,y0,x1,y1), ...] of an RGBA caption."""
    a = img.getchannel("A")
    rows = []
    w, h = img.size
    for y in range(h):
        bb = a.crop((0, y, w, y + 1)).getbbox()
        if bb and bb[2] > bb[0]:
            rows.append(y)
    out = []
    if not rows:
        return out
    y0 = prev = rows[0]
    for y in rows[1:]:
        if y > prev + 1:
            out.append((y0, prev + 1))
            y0 = y
        prev = y
    out.append((y0, prev + 1))
    res = []
    for ya, yb in out:
        bb = a.crop((0, ya, w, yb)).getbbox()
        if bb:
            res.append(bb)
    return res


def bright_bbox(img, alpha_min=200):
    r, g, b, a = img.split()
    mask = a.point(lambda v: 255 if v >= alpha_min else 0)
    return mask.getbbox()


def main():
    tmp = Path(tempfile.mkdtemp(prefix="gtasub_align_test_"))
    # ---- config keys ----
    (tmp / "gtasub.ini").write_text(
        "sub_side=left\nnpc_side=right\nen_side=center\nmusic_side=center\npolice_extra_side=left\n",
        encoding="utf-8")
    c = read_config(tmp)
    assert (c["sub_side"], c["npc_side"], c["en_side"], c["music_side"], c["police_extra_side"]) == (
        "left", "right", "center", "center", "left"), c
    (tmp / "gtasub.ini").write_text("sub_side=2\nnpc_side=0\nen_side=3\nmusic_side=1\n", encoding="utf-8")
    c = read_config(tmp)
    assert (c["sub_side"], c["npc_side"], c["en_side"], c["music_side"]) == ("right", "left", "right", "center"), c

    # ---- main caption: lane anchor + text alignment ----
    for side in ("left", "center", "right"):
        r = HudRenderer(tmp, {"sub_side": side})
        img, x, y = r.render_main_caption(SHORT_ZH_LONG_EN)
        assert img is not None
        if side == "left":
            assert x == 0, (side, x)
        elif side == "right":
            assert x == CANVAS_W - img.width, (side, x, img.width)
        else:
            assert abs(x - (CANVAS_W - img.width) / 2) <= 1, (side, x, img.width)
        bs = bands(img)
        assert len(bs) >= 2, bs
        zh, en = bs[0], bs[-1]
        if side == "left":
            assert abs(zh[0] - en[0]) <= 8, ("left align not flush", zh, en)
        elif side == "right":
            assert abs(zh[2] - en[2]) <= 8, ("right align not flush", zh, en)
        elif side == "center":
            zc, ec = (zh[0] + zh[2]) / 2.0, (en[0] + en[2]) / 2.0
            assert abs(zc - ec) <= 6, ("center not aligned", zc, ec)

    # Main caption follows SubSide only; EnSide is the NPC-lane English override in Windows.
    main_en = {}
    for en_side in ("follow", "left", "center", "right"):
        r = HudRenderer(tmp, {"sub_side": "center", "en_side": en_side})
        img, x, y = r.render_main_caption(LONG_ZH_SHORT_EN)
        bs = bands(img)
        assert len(bs) >= 2, (en_side, bs)
        main_en[en_side] = bs[-1]
    assert len({v for v in main_en.values()}) == 1, main_en

    # ---- NPC lane: npc_side independently + en_side override for its English line ----
    for side in ("left", "center", "right"):
        r = HudRenderer(tmp, {"sub_side": "left", "npc_side": side})
        img, x, _ = r.render_npc_lane(DEMO_NPC)
        if side == "left":
            assert x == 0, (side, x)
        elif side == "right":
            assert x == CANVAS_W - img.width, (side, x)
        else:
            assert abs(x - (CANVAS_W - img.width) / 2) <= 1, (side, x)
    en_bounds = {}
    for en_side in ("follow", "left", "center", "right"):
        r = HudRenderer(tmp, {"npc_side": "center", "en_side": en_side})
        img, x, y = r.render_npc_lane({"translated_text": LONG_ZH_SHORT_EN["translation"],
                                       "source_text": "All units, copy.",
                                       "source_kind": "npc", "npc_slot": 0, "npc_group": "align_en"})
        bs = bands(img)
        assert len(bs) >= 2, (en_side, bs)
        en_bounds[en_side] = bs[-1]
    assert en_bounds["follow"][0] > en_bounds["left"][0] + 10, (en_bounds, "follow vs left")
    assert en_bounds["follow"][2] < en_bounds["right"][2] - 10, (en_bounds, "follow vs right")
    assert abs(en_bounds["center"][0] + en_bounds["center"][2] - en_bounds["follow"][0] - en_bounds["follow"][2]) <= 8, en_bounds
    assert abs(en_bounds["left"][0] - en_bounds["right"][0]) > 10, en_bounds

    # ---- lyrics panel: side placement + text align (right=flush right, left/center=flush left) ----
    panel_w = int(round(0.23 * DESIGN_W * 2.0))
    music_results = {}
    for side in ("left", "center", "right"):
        r = HudRenderer(tmp, {"music_side": side})
        img, x, y = r.render_music(DEMO_MUSIC)
        assert img.width == panel_w
        if side == "left":
            assert x == 0, (side, x)
        elif side == "right":
            assert x == CANVAS_W - panel_w, (side, x)
        else:
            assert abs(x - (CANVAS_W - panel_w) // 2) <= 1, (side, x)
        bb = bright_bbox(img)
        assert bb, (side, "no bright text")
        if side == "right":
            assert panel_w - bb[2] <= 16, ("right text not flush", side, bb, panel_w)
        else:
            assert bb[0] <= 22, ("left/center text should align left", side, bb)
        # veil: only on screen-edge side, never for center
        edge_alpha = img.getpixel((0, img.height - 4))[3] if side == "left" else img.getpixel((panel_w - 1, img.height - 4))[3]
        if side == "center":
            assert edge_alpha == 0, ("center panel must not draw an edge veil", edge_alpha)
        else:
            assert edge_alpha > 0, (side, "missing edge veil", edge_alpha)
        music_results[side] = (img, x, y)

    # ---- police extra lane: window stays centered (82% wide), side only moves text inside ----
    ex_samples = {}
    for side in ("left", "center", "right"):
        r = HudRenderer(tmp, {"police_extra_side": side})
        ex = r.render_police_extra({"speaker_role": "dispatcher", "translated_text": "各单位注意，嫌犯车辆正沿镜园大道向东行驶。",
                                    "source_text": "All units, suspect vehicle heading east."})
        assert ex is not None
        img, x, y = ex
        assert abs((x + img.width / 2.0) - CANVAS_W / 2.0) <= 1, (side, x, img.width)
        assert img.width >= int(CANVAS_W * 0.82) - 1, (side, img.width)
        bb = bright_bbox(img)
        assert bb, side
        ex_samples[side] = bb
    assert ex_samples["left"][0] < ex_samples["center"][0] < ex_samples["right"][0], ex_samples
    assert ex_samples["left"][2] < ex_samples["right"][2], ex_samples

    # ---- preview contact sheet ----
    W = 1600
    sheet = Image.new("RGBA", (W, 1100), (38, 48, 62, 255))
    d = ImageDraw.Draw(sheet)
    lab = HudRenderer(tmp, {}).font(20, True)
    y = 16
    d.text((18, y), "字幕对齐：左 / 居中 / 右（电台主字幕中文与英文共用对齐边）", font=lab, fill=(255, 255, 255, 255))
    y += 56
    for side in ("left", "center", "right"):
        r = HudRenderer(tmp, {"sub_side": side, "en_side": "follow"})
        img, x, _ = r.render_main_caption(SHORT_ZH_LONG_EN)
        bb = img.getbbox() or (0, 0, img.width, img.height)
        crop = img.crop(bb)
        d.text((18, y + 42), side, font=lab, fill=(160, 200, 255, 255))
        px = 120 if side == "left" else (W - 30 - crop.width if side == "right" else 120 + int((W - 150 - crop.width) / 2))
        sheet.alpha_composite(crop, (max(0, px), y))
        y += 150
    d.line((0, y + 8, W, y + 8), fill=(90, 100, 120, 255), width=2)
    y += 24
    d.text((18, y), "歌词面板对齐：左 / 居中（面板摆正中，字贴块内左边）/ 右（字贴右边）", font=lab, fill=(255, 255, 255, 255))
    y += 52
    for i, side in enumerate(("left", "center", "right")):
        img, _, _ = music_results[side]
        crop = img.crop((0, 0, panel_w, 600))
        crop = crop.resize((int(panel_w * 0.52), int(600 * 0.52)), Image.LANCZOS)
        px = 40 + i * 520
        d.text((px, y), side, font=lab, fill=(160, 200, 255, 255))
        sheet.alpha_composite(crop, (px, y + 52))
    y += 52 + int(600 * 0.52) + 24
    d.text((18, y), "NPC 路人字幕另走 npc_side；英文行可用 en_side 单独指定 跟随/左/居中/右。", font=lab, fill=(190, 200, 215, 255))
    out = HERE / "preview_align.png"
    sheet.save(out)
    print("ALL_ALIGN_OK wrote", out)


if __name__ == "__main__":
    main()
