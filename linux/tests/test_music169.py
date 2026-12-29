# -*- coding: utf-8 -*-
"""1.6.9 lyric mechanics: fixed box pagination, English ticker, arc wheel + 300ms cue animation."""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

from PIL import Image

HERE = Path(__file__).resolve().parent
LINUX = HERE.parent
sys.path.insert(0, str(LINUX))

from hud_render import HudRenderer, MUSIC_GREEN  # noqa: E402
from gtasub_linux import read_config  # noqa: E402

BASE = {
    "hud": 1, "show_captions": 1, "show_police": 1, "show_music": 1, "music_en": 1,
    "music_fixed_box": 1, "music_box_lines": 3, "music_en_scroll": 1, "music_arc": 30,
    "police_extra": 1, "hud_scale": 1.0,
}


def make_renderer(overrides=None):
    tmp = Path(tempfile.mkdtemp(prefix="gtasub_music_"))
    cfg = dict(BASE)
    if overrides:
        cfg.update(overrides)
    ini = []
    for k, v in cfg.items():
        ini.append(f"{k}={v}")
    (tmp / "gtasub.ini").write_text("\n".join(ini) + "\n", encoding="utf-8")
    return HudRenderer(tmp, cfg), tmp


def make_music(current_index, position=1.0, now_us=1_000_000, long_zh=False, long_en=False):
    if long_zh:
        zh = "这是一段特别长的中文歌词用来测试固定框自动分页机制是否能在三行框内按照演唱进度翻到下一页并且不会让面板高度发生变化继续写更多字"
    else:
        zh = "夜色渐深看着她的眼睛"
    en = ("This is a deliberately very long English lyric line that cannot fit into the narrow "
          "right hand lyric band even after shrinking down to seventy percent and should scroll "
          "horizontally in one clipped row instead of wrapping to another line at all") if long_en else "The night city grows"
    cues = [
        {"index": 0, "start_seconds": 0.0, "end_seconds": 12.0,
         "original": en if current_index == 0 else "First line", "translation": zh},
        {"index": 1, "start_seconds": 12.0, "end_seconds": 24.0,
         "original": en if current_index == 1 else "Second line", "translation": "第二句歌词"},
        {"index": 2, "start_seconds": 24.0, "end_seconds": 36.0,
         "original": "Third line", "translation": "第三句歌词"},
    ]
    return {
        "title": "Midnight City", "artist": "M83", "instrumental": False, "audio_id": "abcd",
        "current_index": current_index, "position_seconds": position, "playout_us": now_us,
        "cues": cues, "valid_until_us": now_us + 60_000_000,
    }


def main():
    # 1) config parsing
    tmp = Path(tempfile.mkdtemp(prefix="gtasub_cfg_"))
    (tmp / "gtasub.ini").write_text(
        "music_fixed_box=0\nmusic_box_lines=2\nmusic_en_scroll=0\nmusic_arc=55\n", encoding="utf-8")
    cfg = read_config(tmp)
    assert cfg["music_fixed_box"] == 0 and cfg["music_box_lines"] == 2
    assert cfg["music_en_scroll"] == 0 and cfg["music_arc"] == 55
    cfg0 = read_config(Path(tempfile.mkdtemp(prefix="gtasub_cfg_empty_")))
    assert cfg0["music_fixed_box"] == 1 and cfg0["music_box_lines"] == 3
    assert cfg0["music_en_scroll"] == 1 and cfg0["music_arc"] == 30
    print("cfg ok")

    # 2) fixed box: same panel height for 1-line and multi-line current cue (multi-cue song reserves
    #    prev/next slots), and page 1 -> page 2 as playback progress crosses page boundary.
    r, _ = make_renderer({"music_en": 0, "music_arc": 0})
    now = 5_000_000
    m1 = make_music(1, position=13.0, now_us=now)
    short = r.render_music(m1, now_us=now)
    r2, _ = make_renderer({"music_en": 0, "music_arc": 0})
    m0 = make_music(0, position=1.0, now_us=now, long_zh=True)
    p1 = r2.render_music(m0, now_us=now)
    p2 = r2.render_music(make_music(0, position=7.0, now_us=now, long_zh=True), now_us=now)
    r3, _ = make_renderer({"music_en": 0, "music_arc": 0})
    p3 = r3.render_music(make_music(0, position=9.5, now_us=now, long_zh=True), now_us=now)
    assert short[0].height == p1[0].height == p2[0].height == p3[0].height, (
        short[0].height, p1[0].height, p2[0].height, p3[0].height)
    assert p1[0].tobytes() != p2[0].tobytes(), "long cue should switch to page 2"
    assert p2[0].tobytes() != p3[0].tobytes() or p1[0].tobytes() != p3[0].tobytes()
    # Non-fixed box changes height with line count, fixed box does not.
    rf, _ = make_renderer({"music_en": 0, "music_arc": 0, "music_fixed_box": 0})
    nf_short = rf.render_music(make_music(1, position=13.0, now_us=now), now_us=now)
    nf_long = rf.render_music(make_music(0, position=1.0, now_us=now, long_zh=True), now_us=now)
    assert nf_long[0].height > nf_short[0].height == p1[0].height or nf_long[0].height > nf_short[0].height
    assert nf_long[0].height != nf_short[0].height
    # Fast cue (<0.9s per page) must not paginate: only page 1 shows.
    fast = make_music(0, position=0.2, now_us=now, long_zh=True)
    fast["cues"][0]["end_seconds"] = 1.0  # 12 lines / 3 = 4 pages -> 0.25s/page
    rf2, _ = make_renderer({"music_en": 0, "music_arc": 0})
    f_a = rf2.render_music(fast, now_us=now)
    fast2 = make_music(0, position=0.8, now_us=now, long_zh=True)
    fast2["cues"][0]["end_seconds"] = 1.0
    f_b = rf2.render_music(fast2, now_us=now)
    assert f_a[0].tobytes() == f_b[0].tobytes(), "fast cue must not page"
    print("fixed box pagination ok")

    # 3) English ticker: scroll on -> frames differ; scroll off -> ellipsis, frames identical.
    rs, _ = make_renderer({"music_en": 1, "music_en_scroll": 1, "music_arc": 0})
    t = 8_000_000
    lm = make_music(1, position=13.0, now_us=t, long_en=True)
    a = rs.render_music(lm, now_us=t)
    b = rs.render_music(make_music(1, position=13.0, now_us=t, long_en=True), now_us=t + 900_000)
    assert a[0].tobytes() != b[0].tobytes(), "English long line should ticker"
    rn, _ = make_renderer({"music_en": 1, "music_en_scroll": 0, "music_arc": 0})
    c = rn.render_music(lm, now_us=t)
    d = rn.render_music(lm, now_us=t + 900_000)
    assert c[0].tobytes() == d[0].tobytes(), "scroll off should render static ellipsis"
    # Short English still fits after shrink and never scrolls.
    rshort, _ = make_renderer({"music_en": 1, "music_en_scroll": 1, "music_arc": 0})
    s1 = rshort.render_music(make_music(1, position=13.0, now_us=t), now_us=t)
    s2 = rshort.render_music(make_music(1, position=13.0, now_us=t + 900_000), now_us=t + 900_000)
    assert s1[0].tobytes() == s2[0].tobytes()
    print("English ticker ok")

    # 4) Arc: neighbor rows are vertically squashed when arc>0.
    r0, _ = make_renderer({"music_en": 0, "music_arc": 0})
    ra, _ = make_renderer({"music_en": 0, "music_arc": 60})
    mm = make_music(1, position=13.0, now_us=t)
    im0 = r0.render_music(mm, now_us=t)
    ima = ra.render_music(mm, now_us=t)
    assert im0[0].size == ima[0].size
    assert im0[0].tobytes() != ima[0].tobytes(), "arc should squash prev/next rows"
    print("arc static ok")

    # 5) Cue change animation (300ms) and arc=0 bypass.
    r_anim, _ = make_renderer({"music_en": 0, "music_arc": 30})
    t0 = 20_000_000
    r_anim.render_music(make_music(0, position=2.0, now_us=t0), now_us=t0)
    t1 = t0 + 1_000_000
    start = r_anim.render_music(make_music(1, position=13.0, now_us=t1), now_us=t1)
    mid = r_anim.render_music(make_music(1, position=13.0, now_us=t1), now_us=t1 + 150_000)
    done = r_anim.render_music(make_music(1, position=13.0, now_us=t1), now_us=t1 + 400_000)
    assert start[0].tobytes() != mid[0].tobytes(), "animation should advance"
    assert mid[0].tobytes() != done[0].tobytes(), "cue change should animate over 300ms"
    fresh, _ = make_renderer({"music_en": 0, "music_arc": 30})
    static = fresh.render_music(make_music(1, position=13.0, now_us=t1), now_us=t1 + 400_000)
    assert fresh.last_music_key == r_anim.last_music_key, (fresh.last_music_key, r_anim.last_music_key)
    assert static[0].tobytes() == done[0].tobytes()
    # arc=0: switch cue renders final frame immediately (no 300ms animation).
    r_noarc, _ = make_renderer({"music_en": 0, "music_arc": 0})
    r_noarc.render_music(make_music(0, position=2.0, now_us=t0), now_us=t0)
    n1 = r_noarc.render_music(make_music(1, position=13.0, now_us=t1), now_us=t1 + 10_000)
    fresh0, _ = make_renderer({"music_en": 0, "music_arc": 0})
    stat0 = fresh0.render_music(make_music(1, position=13.0, now_us=t1), now_us=t1 + 10_000)
    assert n1[0].tobytes() == stat0[0].tobytes(), "arc=0 must not animate cue change"
    print("wheel animation ok")

    # ---- visual previews for the three 1.6.9 mechanisms ----
    def composite(panels, labels, out_name):
        gap = 24
        label_h = 56
        w = sum(im.width for im, _, _ in panels) + gap * (len(panels) + 1)
        h = max(im.height for im, _, _ in panels) + label_h + gap * 2
        out = Image.new("RGBA", (w, h), (30, 36, 46, 255))
        lab_r, _ = make_renderer()
        lab_font = lab_r.font(17, True)
        from PIL import ImageDraw
        od = ImageDraw.Draw(out)
        xx = gap
        for (im, _x, _y), label in zip(panels, labels):
            od.text((xx, 18), label, font=lab_font, fill=(235, 240, 248, 255), anchor="lt")
            out.alpha_composite(im, (xx, label_h + gap))
            xx += im.width + gap
        out.resize((min(1920, out.width), int(round(out.height * min(1920, out.width) / out.width))),
                   Image.LANCZOS).save(HERE / out_name)
        print("WROTE", HERE / out_name)

    pv_r, _ = make_renderer({"music_en": 1, "music_en_scroll": 1, "music_arc": 30, "music_fixed_box": 1, "music_box_lines": 3})
    pt = 30_000_000
    pv_long = make_music(0, position=1.0, now_us=pt, long_zh=True, long_en=True)
    pv_page1 = pv_r.render_music(pv_long, now_us=pt)
    pv_page2 = pv_r.render_music(make_music(0, position=7.0, now_us=pt, long_zh=True, long_en=True), now_us=pt)
    # Use a fresh renderer for cue 1 (short Chinese, long English) so the first frame isn't a
    # cue-change animation frame; prime it at pt, then sample ticker offsets later.
    pv_tk_r, _ = make_renderer({"music_en": 1, "music_en_scroll": 1, "music_arc": 30, "music_fixed_box": 1, "music_box_lines": 3})
    pv_tk_r.render_music(make_music(1, position=13.0, now_us=pt, long_en=True), now_us=pt)
    pv_ta = pv_tk_r.render_music(make_music(1, position=13.0, now_us=pt + 1_300_000, long_en=True), now_us=pt + 1_300_000)
    pv_tb = pv_tk_r.render_music(make_music(1, position=13.0, now_us=pt + 2_100_000, long_en=True), now_us=pt + 2_100_000)
    composite([pv_page1, pv_page2, pv_ta, pv_tb],
              ["固定框：第 1 页（3 行）", "固定框：第 2 页（演唱 7s）", "英文长句：缩到 70% 仍超宽", "英文长句：1.3s 后已横向滚动"],
              "preview_music169.png")

    anim_r, _ = make_renderer({"music_en": 1, "music_arc": 30})
    at0 = 40_000_000
    anim_r.render_music(make_music(0, position=2.0, now_us=at0), now_us=at0)
    at1 = at0 + 1_000_000
    frames = []
    for dt in (0, 100_000, 200_000, 300_000):
        frames.append(anim_r.render_music(make_music(1, position=13.0, now_us=at1), now_us=at1 + dt))
    composite(frames, ["换句 0ms", "换句 100ms", "换句 200ms", "换句 300ms（终态）"],
              "preview_music169_anim.png")

    print("MUSIC169_OK")


if __name__ == "__main__":
    main()
