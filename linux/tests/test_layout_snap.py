#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Offline Shift+F5 test: Windows-style 1s center guide, immediate neighbour magnet, vertical attach."""
import sys
import tempfile
import time
from pathlib import Path
from PIL import Image

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import gtasub_linux as scmod


def main():
    tmp = Path(tempfile.mkdtemp(prefix="gtasub_snap_test_"))
    (tmp / "overlay").mkdir(parents=True, exist_ok=True)
    (tmp / "GameSub" / "app" / "gamesub").mkdir(parents=True, exist_ok=True)
    (tmp / "gtasub.ini").write_text("police_cap_split=0\n", encoding="utf-8")
    s = scmod.Sidecar(tmp, parent_pid=None)
    s.log = lambda m: None

    def layers():
        d = {}
        for ln in (tmp / "overlay" / "state.txt").read_text(encoding="utf-8").splitlines()[1:]:
            n, k, x, y, w, h, f = ln.split()
            d[n] = (int(x), int(y), int(w), int(h))
        return d

    def layer_color(name, px=0, py=0):
        with Image.open(tmp / "overlay" / s.layers[name]["file"]) as im:
            im = im.convert("RGBA")
            return im.size, im.getpixel((px, py))

    def wm(b, wheel=0, cx=0.0, cy=0.0):
        (tmp / "layout.mouse").write_text(f"{b} {wheel} 0 0 {cx:.2f} {cy:.2f}\n", encoding="utf-8")

    def press(x, y):
        wm(1, 0, x, y); s._check_layout_mouse()

    def move(x, y):
        wm(1, 0, x, y); s._check_layout_mouse(); s.publish()

    def release(x, y):
        wm(0, 0, x, y); s._check_layout_mouse(); s.publish()

    with open(tmp / "hotkey.queue", "a", encoding="utf-8") as f:
        f.write("layout_on\n")
    s._check_hotkey_queue(); s.publish()

    # ---- 1) screen center guide: near -> blue 1px, hold 1s -> green 3px and lock ----
    mx, my, mw, mh = s.layout_rects["music"]
    gx, gy = mx + mw / 2, my + mh / 2
    press(gx, gy)
    pl, pt, pr, pb = s._layout_insets_for("music", mw, mh)
    cw, ch = mw - pl - pr, mh - pt - pb
    # Move so the music lane's visible content center lands on (1920, 1080).
    tx = int(round(1920 - cw / 2 - pl))
    ty = int(round(1080 - ch / 2 - pt))
    ncx, ncy = tx + mw / 2, ty + mh / 2
    move(ncx, ncy)
    st = layers()
    print("near state", s._layout_guide_state(), "guides", st.get("layoutguidev"), st.get("layoutguideh"))
    assert s._lm_near_v and s._lm_near_h and not s._lm_snap_v and not s._lm_snap_h
    assert st["layoutguidev"] == (1920, 0, 1, 2160), st["layoutguidev"]
    assert st["layoutguideh"] == (0, 1080, 3840, 1), st["layoutguideh"]
    assert layer_color("layoutguidev")[1] == (120, 180, 255, 255)
    assert layer_color("layoutguideh")[1] == (120, 180, 255, 255)
    # hold still; timer loop polls every 50ms like sidecar, no new raw file
    t0 = time.monotonic()
    while time.monotonic() - t0 < 1.25:
        time.sleep(0.05)
        s._check_layout_mouse()
    # Next mouse move after the 1s dwell applies the locked center-guide position.
    move(ncx, ncy)
    s.publish()
    st = layers()
    print("snap state", s._layout_guide_state(), "music", s.layout_rects["music"])
    assert s._lm_snap_v and s._lm_snap_h
    assert st["layoutguidev"] == (1919, 0, 3, 2160), st["layoutguidev"]
    assert st["layoutguideh"] == (0, 1079, 3840, 3), st["layoutguideh"]
    assert layer_color("layoutguidev")[1] == (90, 240, 160, 255)
    assert layer_color("layoutguideh")[1] == (90, 240, 160, 255)
    snap_xy = s.layout_rects["music"][:2]
    release(ncx, ncy)
    st = layers()
    assert "layoutguidev" not in st and "layoutguideh" not in st
    assert s.layout_rects["music"][:2] == snap_xy

    # park music away at the right so it does not interfere with the npc stack below
    mx, my, mw, mh = s.layout_rects["music"]
    mgx, mgy = mx + mw / 2, my + mh / 2
    press(mgx, mgy)
    ntx, nty = 2957, 1600
    move(ntx + mw / 2, nty + mh / 2)
    release(ntx + mw / 2, nty + mh / 2)
    assert s.layout_rects["music"][:2] == (ntx, nty), s.layout_rects["music"]

    # ---- 2) neighbour vertical magnet is immediate; release records below attach ----
    ins = s._layout_insets
    n0x, n0y, n0w, n0h = s.layout_rects["npc0"]
    n1x, n1y, n1w, n1h = s.layout_rects["npc1"]
    print("insets", ins)
    n1_bottom = n1y + n1h - ins["npc1"][3]
    gap = int(round(3 * s.renderer.unit))
    gx0, gy0 = n0x + n0w / 2, n0y + n0h / 2
    press(gx0, gy0)
    move(gx0, gy0 - 20)  # npc0 window y=1528, content top 1532 vs npc1 content bottom 1529 -> snap below
    st = layers()
    exp_y = n1_bottom + gap - ins["npc0"][1]
    print("magnet npc0", st["npc0"][:4], "expect y", exp_y, "target", s._lm_snap_target, s._lm_snap_dir)
    assert s._lm_snap_target == "npc1" and s._lm_snap_dir == "below"
    assert st["npc0"][1] == exp_y, (st["npc0"], exp_y)
    release(gx0, gy0 - 20)
    assert s.cfg.get("attach_npc0") == "npc1:below", s.cfg.get("attach_npc0")
    assert s.layout_rects["npc0"][1] == exp_y

    # ---- 3) attached lane follows target content edge when target moves ----
    n1x, n1y, n1w, n1h = s.layout_rects["npc1"]
    gx1, gy1 = n1x + n1w / 2, n1y + n1h / 2
    press(gx1, gy1)
    move(gx1, gy1 - 60)
    release(gx1, gy1 - 60)
    n1x2, n1y2, n1w2, n1h2 = s.layout_rects["npc1"]
    assert n1y2 == n1y - 60, (n1y2, n1y)
    n1_bottom2 = n1y2 + n1h2 - ins["npc1"][3]
    exp_y2 = n1_bottom2 + gap - ins["npc0"][1]
    print("follow npc0 y", s.layout_rects["npc0"][1], "expect", exp_y2)
    assert s.layout_rects["npc0"][1] == exp_y2, (s.layout_rects["npc0"], exp_y2)

    # ---- 4) drag attached lane away -> detaches ----
    n0x, n0y, n0w, n0h = s.layout_rects["npc0"]
    gx0, gy0 = n0x + n0w / 2, n0y + n0h / 2
    press(gx0, gy0)
    move(gx0 - 350, gy0 + 250)
    release(gx0 - 350, gy0 + 250)
    assert not s.cfg.get("attach_npc0"), s.cfg.get("attach_npc0")
    s._flush_layout_save(force=True)
    ini = (tmp / "gtasub.ini").read_text(encoding="utf-8")
    assert "free_npc0_x=" in ini and "attach_npc0=" not in ini
    print("OK")


if __name__ == "__main__":
    main()
