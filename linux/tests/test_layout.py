#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Offline Shift+F5 layout-mode state machine test (drag, wheel/right zoom, reset, undo, persist)."""
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import gtasub_linux as scmod


def main():
    tmp = Path(tempfile.mkdtemp(prefix="gtasub_layout_test_"))
    (tmp / "overlay").mkdir(parents=True, exist_ok=True)
    (tmp / "GameSub" / "app" / "gamesub").mkdir(parents=True, exist_ok=True)
    (tmp / "gtasub.ini").write_text("police_cap_split=0\n", encoding="utf-8")
    s = scmod.Sidecar(tmp, parent_pid=None)
    s.log = lambda m: print("LOG:", m)

    def layers():
        d = {}
        for ln in (tmp / "overlay" / "state.txt").read_text(encoding="utf-8").splitlines()[1:]:
            n, k, x, y, w, h, f = ln.split()
            d[n] = (int(x), int(y), int(w), int(h))
        return d

    def wm(buttons, wheel=0, cx=0.0, cy=0.0):
        (tmp / "layout.mouse").write_text(f"{buttons} {wheel} 0 0 {cx:.2f} {cy:.2f}\n", encoding="utf-8")

    with open(tmp / "hotkey.queue", "a", encoding="utf-8") as f:
        f.write("layout_on\n")
    s._check_hotkey_queue()
    s.publish()
    st = layers()
    assert "layouthint" in st and {"main", "npc0", "npc1", "police", "music"} <= set(st), st
    mx, my, mw, mh = s.layout_rects["main"]
    cx, cy = mx + mw / 2, my + mh / 2
    wm(1, 0, cx, cy); s._check_layout_mouse()
    wm(1, 0, cx + 120, cy + 60); s._check_layout_mouse(); s.publish()
    st = layers()
    assert abs(st["main"][0] - (mx + 120)) <= 2 and abs(st["main"][1] - (my + 60)) <= 2, st["main"]
    wm(0, 0, cx + 120, cy + 60); s._check_layout_mouse(); s._flush_layout_save(force=True)
    ini = (tmp / "gtasub.ini").read_text(encoding="utf-8")
    assert "free_main_x=" in ini and "free_main_y=" in ini

    rect = s.layout_rects["main"]
    ncx, ncy = rect[0] + rect[2] / 2, rect[1] + rect[3] / 2
    wm(0, 1, ncx, ncy); s._check_layout_mouse(); s.publish()
    assert s._lane_layout_vals("main")[2] == 105
    assert layers()["main"][2] > mw
    with open(tmp / "hotkey.queue", "a", encoding="utf-8") as f:
        f.write("layout_undo\n")
    s._check_hotkey_queue(); s.publish()
    assert s._lane_layout_vals("main") == (None, None, 100)

    rect = s.layout_rects["music"]
    rcx, rcy = rect[0] + rect[2] / 2, rect[1] + rect[3] / 2
    wm(2, 0, rcx, rcy); s._check_layout_mouse()
    wm(2, 0, rcx, rcy - 80); s._check_layout_mouse(); s.publish()
    assert s._lane_layout_vals("music")[2] > 100
    wm(0, 0, rcx, rcy - 80); s._check_layout_mouse()

    rect = s.layout_rects["main"]
    mcx, mcy = rect[0] + rect[2] / 2, rect[1] + rect[3] / 2
    time.sleep(0.4)
    wm(1, 0, mcx, mcy); s._check_layout_mouse()
    wm(0, 0, mcx, mcy); s._check_layout_mouse()
    wm(1, 0, mcx, mcy); s._check_layout_mouse(); s.publish()
    assert s._lane_layout_vals("main") == (None, None, 100)
    wm(0, 0, mcx, mcy); s._check_layout_mouse()

    with open(tmp / "hotkey.queue", "a", encoding="utf-8") as f:
        f.write("layout_off\n")
    s._check_hotkey_queue(); s.publish()
    st = layers()
    assert "layouthint" not in st and "music" not in st
    # persisted zoom applies to normal HUD sample (demo mode uses same transform)
    with open(tmp / "hotkey.queue", "a", encoding="utf-8") as f:
        f.write("demo\n")
    s._check_hotkey_queue(); s.publish()
    assert layers()["music"][2] > 883
    print("OK")


if __name__ == "__main__":
    main()
