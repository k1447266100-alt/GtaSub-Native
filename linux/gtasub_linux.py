#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""GtaSub Linux sidecar (PengVIn mod companion).

Reads NDJSON from the existing GtaSub Python worker (`gamesub veyra-worker`,
native probe mode) and renders HUD layers with Pillow. The C++ PengVIn plugin
watches `<mod_dir>/overlay/state.txt` and draws the PNG layers.

Usage: gtasub_linux.py --mod-dir /path/to/GtaSub [--parent-pid PID]
"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import signal
import subprocess
import sys
import threading
import time
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from PIL import Image
from hud_render import HudRenderer, CANVAS_W, CANVAS_H
import gtasub_update as updater


def read_config(mod_dir: Path) -> dict:
    cfg = {
        "hud": 1,
        "show_captions": 1,
        "show_police": 1,
        "show_music": 1,
        "music_en": 1,
        "music_fixed_box": 1,
        "music_box_lines": 3,
        "music_en_scroll": 1,
        "music_arc": 30,
        "music_side": "right",
        "sub_side": "center",
        "npc_side": "center",
        "en_side": "follow",
        "police_extra_side": "center",
        "police_extra": 1,
        "hud_scale": 1.0,
        "npc_dist": 8,
        "npc_groups": 3,
        "police_max_captions": 3,
        "police_cap_split": 0,
        "police_cap_x": 64,
        "police_cap_y": 1642,
        "auto_update": 0,
        "update_url": "",
    }
    p = mod_dir / "gtasub.ini"
    try:
        for raw in p.read_text(encoding="utf-8", errors="replace").splitlines():
            line = raw.strip()
            if not line or line.startswith(("#", ";", "[")) or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k = k.strip().lower()
            v = v.strip()
            if k in ("show_captions", "show_police", "show_music", "music_en", "music_fixed_box", "music_en_scroll", "police_extra", "hud", "police_cap_split", "auto_update"):
                cfg[k] = 1 if v.lower() in ("1", "true", "yes", "on") else 0
            elif k in ("hud_scale",):
                cfg[k] = max(0.5, min(2.0, float(v)))
            elif k in ("npc_dist", "npc_groups", "police_max_captions", "police_cap_x", "police_cap_y", "music_box_lines", "music_arc"):
                cfg[k] = int(float(v))
            elif k == "music_side":
                t = v.strip().lower()
                cfg[k] = t if t in ("left", "center", "right") else ("left" if t == "0" else ("right" if t == "2" else "center"))
            elif k == "sub_side":
                t = v.strip().lower()
                cfg[k] = t if t in ("left", "center", "right") else ("left" if t == "0" else ("right" if t == "2" else "center"))
            elif k == "npc_side":
                t = v.strip().lower()
                cfg[k] = t if t in ("left", "center", "right") else ("left" if t == "0" else ("right" if t == "2" else "center"))
            elif k == "police_extra_side":
                t = v.strip().lower()
                cfg[k] = t if t in ("left", "center", "right") else ("left" if t == "0" else ("right" if t == "2" else "center"))
            elif k == "en_side":
                t = v.strip().lower()
                if t in ("follow", "left", "center", "right"):
                    cfg[k] = t
                else:
                    cfg[k] = {"1": "left", "2": "center", "3": "right"}.get(t, "follow")
            elif k in ("update_url",):
                cfg[k] = v
            elif k.startswith("free_") and (k.endswith("_x") or k.endswith("_y")):
                cfg[k] = int(float(v))
            elif k.startswith("zoom_"):
                cfg[k] = max(25, min(300, int(float(v))))
            elif k.startswith("attach_"):
                cfg[k] = v
    except Exception:
        pass
    if os.environ.get("GTASUB_LINUX_NO_HUD", "") in ("1", "true", "yes"):
        cfg["hud"] = 0
    return cfg


def write_ini_updates(path: Path, updates: dict, remove_keys=()):
    """Update gtasub.ini in place, preserving comments/order and unknown keys."""
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines() if path.exists() else []
    except Exception:
        lines = []
    rem = {str(k).lower(): str(v) for k, v in updates.items()}
    drop = {str(k).lower() for k in remove_keys}
    out = []
    for raw in lines:
        tr = raw.strip()
        if not tr or tr[0] in "#;[" or "=" not in tr:
            out.append(raw)
            continue
        k, _ = tr.split("=", 1)
        kl = k.strip().lower()
        if kl in drop:
            continue
        if kl in rem:
            out.append(f"{kl}={rem.pop(kl)}")
        else:
            out.append(raw)
    for k in sorted(rem):
        out.append(f"{k}={rem[k]}")
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text("\n".join(out) + "\n", encoding="utf-8")
    os.replace(tmp, path)


class Sidecar:
    def __init__(self, mod_dir: Path, parent_pid: int | None):
        self.mod_dir = mod_dir.resolve()
        self.game_dir = self.mod_dir / "GameSub"
        self.app_dir = self.game_dir / "app"
        self.overlay_dir = self.mod_dir / "overlay"
        self.overlay_dir.mkdir(parents=True, exist_ok=True)
        self.parent_pid = parent_pid
        self.cfg = read_config(self.mod_dir)
        self.cfg_mtime = self._cfg_mtime()
        self.renderer = HudRenderer(self.mod_dir, self.cfg, logger=self.log)
        self.lock = threading.RLock()
        self.stop = threading.Event()
        self.dirty = threading.Event()
        self.worker_proc: subprocess.Popen | None = None

        # model
        self.main: dict | None = None
        self.main_until = 0
        self.npc_channels: list[dict] = []
        self.police_order: list[str] = []
        self.police_map: dict[str, dict] = {}
        self.police: dict | None = None
        self.police_at = 0.0
        self.music: dict | None = None
        self.demo_mode = False

        # Shift+F5 layout mode
        self.layout_active = False
        self.layout_base: dict | None = None
        self.layout_rects: dict[str, tuple[int, int, int, int]] = {}
        self._layout_mouse_last = ""
        self._lm_buttons = 0
        self._lm_active: str | None = None
        self._lm_mode: str | None = None
        self._lm_grab_dx = 0.0
        self._lm_grab_dy = 0.0
        self._lm_right_start_y = 0.0
        self._lm_right_start_zoom = 100
        self._lm_last_click_t = 0.0
        self._lm_last_click_lane: str | None = None
        self._layout_undo: list[dict] = []
        self._layout_save_due = 0.0
        self._layout_dirty = False
        self._layout_base_ver = 0
        self._lm_zoom_center = (0.0, 0.0)
        self._lm_moved = False
        self._lm_start_cx = 0.0
        self._lm_start_cy = 0.0
        self._lm_detached = False
        self._lm_had_attach = False
        self._lm_snap_target = None
        self._lm_snap_dir = None
        self._lm_snap_log = ""
        self._lm_near_v = False
        self._lm_near_h = False
        self._lm_snap_v = False
        self._lm_snap_h = False
        self._lm_near_v_t = 0.0
        self._lm_near_h_t = 0.0
        self._layout_insets = {}
        self.layout_mouse_path = self.mod_dir / "layout.mouse"

        # output layers
        self.layers: dict[str, dict] = {}
        self.rev = 0
        self._last_state_write = 0.0
        self._last_warn = {}

        self.log_path = self.mod_dir / "linux-sidecar.log"
        self.log_lock = threading.Lock()
        # self-update state
        self.toast_path = self.mod_dir / "toast.queue"
        self.hotkey_queue_path = self.mod_dir / "hotkey.queue"
        try:
            self.hotkey_pos = self.hotkey_queue_path.stat().st_size
        except OSError:
            self.hotkey_pos = 0
        self.hotkey_partial = b""
        self.update_check_path = self.mod_dir / "update.check"
        self._update_check_mtime = self._file_mtime_ns(self.update_check_path)
        self._update_last_trigger_poll = 0.0
        self.update_event = threading.Event()
        self.update_lock = threading.Lock()
        self.update_last_check = 0.0
        self.current_version = updater.read_version(self.mod_dir)

    # ---------- logging ----------
    def log(self, msg: str):
        line = time.strftime("[%H:%M:%S] ") + str(msg)
        try:
            with self.log_lock:
                with open(self.log_path, "a", encoding="utf-8") as f:
                    f.write(line + "\n")
        except Exception:
            pass
        # When spawned by libgtasub.so, stdout/stderr already go to linux-sidecar.log.
        if os.environ.get("GTASUB_SIDECAR_ECHO") == "1" or sys.stderr.isatty():
            try:
                print(line, file=sys.stderr, flush=True)
            except Exception:
                pass

    def warn_throttled(self, key: str, msg: str, every: float = 5.0):
        now = time.monotonic()
        if now - self._last_warn.get(key, 0.0) >= every:
            self._last_warn[key] = now
            self.log(msg)

    @staticmethod
    def _file_mtime_ns(path: Path):
        try:
            return path.stat().st_mtime_ns
        except OSError:
            return 0

    def push_toast(self, msg: str):
        """Queue a toast line for the C++ plugin (drained via host->toast)."""
        if not msg:
            return
        try:
            data = (msg.replace("\n", " ").replace("\r", " ") + "\n").encode("utf-8")
            fd = os.open(self.toast_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
            try:
                os.write(fd, data)
            finally:
                os.close(fd)
        except Exception:
            pass

    def _check_hotkey_queue(self):
        """Read commands appended by the C++ on_key callback (hotkey.queue)."""
        try:
            size = self.hotkey_queue_path.stat().st_size
            if size <= self.hotkey_pos:
                if size < self.hotkey_pos:
                    self.hotkey_pos = 0
                return
            with open(self.hotkey_queue_path, "rb") as f:
                f.seek(self.hotkey_pos)
                data = f.read()
                self.hotkey_pos = f.tell()
        except OSError:
            return
        data = self.hotkey_partial + data
        lines = data.split(b"\n")
        self.hotkey_partial = lines.pop() if lines else b""
        for raw in lines:
            cmd = raw.decode("utf-8", "replace").strip().lower()
            if not cmd:
                continue
            if cmd == "demo":
                self.demo_mode = not self.demo_mode
                self.log(f"hotkey: demo={'on' if self.demo_mode else 'off'}")
                self.push_toast("演示模式：" + ("开" if self.demo_mode else "关"))
                self.dirty.set()
            elif cmd == "layout_on":
                self._enter_layout()
            elif cmd == "layout_off":
                self._exit_layout()
            elif cmd == "layout_undo":
                self._layout_undo_step()
            else:
                self.log(f"hotkey: unknown command {cmd!r}")
                self.push_toast("未知快捷键命令：" + cmd)

    # ---------- Shift+F5 layout mode + demo samples ----------
    def _demo_base_results(self):
        """Build all sample lanes at their default positions without touching cfg toggles."""
        r = self.renderer
        saved = (r.show_captions, r.show_police, r.show_music, r.police_max_caps, r.police_extra)
        r.show_captions = r.show_police = r.show_music = True
        r.police_extra = True
        # Demo/sample always shows all 3 police narrow captions, even if the user set a smaller limit.
        r.police_max_caps = 3
        results = {}
        try:
            demo_main = {
                "source": "This is a radio caption preview.",
                "translation": "这是电台主字幕的演示样例。",
                "source_kind": "radio", "speaker": "", "speaker_role": "",
            }
            res_main = r.render_main_caption(demo_main)
            if res_main is not None:
                results["main"] = res_main
            main_top = res_main[2] if res_main is not None else None
            gap_npc = getattr(r, "stack_gap", 6)
            y_cursor = (main_top - gap_npc) if main_top is not None else (CANVAS_H - int(round(170 * getattr(r, "unit", 2.0))))
            demo_npcs = [
                {"translated_text": "你看见那辆车了吗？", "source_text": "Did you see that car?",
                 "source_kind": "npc", "npc_slot": 0, "npc_group": "demo_group_a",
                 "presentation_id": "demo_npc_0"},
                {"translated_text": "这附近刚才有警车开过去。", "source_text": "A police car just drove past here.",
                 "source_kind": "npc", "npc_slot": 1, "npc_group": "demo_group_b",
                 "presentation_id": "demo_npc_1"},
            ]
            for i, c in enumerate(demo_npcs):
                res = r.render_npc_lane(c)
                if res is None:
                    continue
                img, x, _ = res
                y = max(0, y_cursor - img.height)
                results[f"npc{i}"] = (img, x, y)
                y_cursor = y - gap_npc

            demo_status = {
                "wantedPhase": {"state": "pursuit"},
                "wantedStyle": {"state": "pursuit"},
                "visual": {"state": "lost"},
                "search": {"state": "active"},
                "location": {"place": "镜园大道与湖滨路交叉口", "direction": "向东"},
                "mobility": {"description": "红色跑车", "colorLabel": "红色"},
                "suspects": {"label": "白人女性"},
                "appearances": [
                    {"subjectId": "suspect_a", "description": "白人女性，约30岁，金色长发"},
                    {"subjectId": "suspect_b", "description": "白人男性，戴黑色棒球帽"},
                ],
                "clothing": [{"parts": {"top": {"colorLabel": "蓝色", "type": "牛仔夹克"},
                                        "bottom": {"colorLabel": "黑色", "type": "长裤"}}}],
                "threat": {"label": "持械 · 危险"},
                "deployments": [
                    {"unit": "swat", "stage": "enroute", "label": "SWAT 特警队"},
                    {"unit": "air", "stage": "on_scene", "label": "空中支援"},
                    {"unit": "k9", "stage": "dispatched", "label": "警犬单位"},
                ],
                "majorEvent": {"kind": "support", "label": "SWAT 特警队正在赶来"},
                "_age_seconds": 0.0,
            }
            demo_caps = [
                {"speaker_role": "dispatcher", "translated_text": "各单位注意，嫌犯车辆正沿镜园大道向东行驶。",
                 "source_text": "All units, suspect vehicle heading east on Mirror Park Boulevard."},
                {"speaker_role": "officer", "translated_text": "12号单位收到，我们已目视到该车辆。",
                 "source_text": "Unit 12, copy, we have visual on the vehicle."},
                {"speaker_role": "air", "translated_text": "空中一号已到现场上空，嫌犯正徒步靠近湖边。",
                 "source_text": "Air One over the scene, suspect is on foot near the lake."},
            ]
            if r.police_cap_split:
                results["police"] = r.render_police_card(demo_status)
                results["policecap"] = r.render_police_captions(demo_caps)
            else:
                results["police"] = r.render_police(demo_status, demo_caps)
            # Police extra lanes (Windows extra0..2): plain outlined text, default upper-center,
            # oldest on top, newest at the bottom, max 3.
            gap_extra = max(2, int(round(3 * getattr(r, "unit", 2.0))))
            y_center = CANVAS_H * 0.18
            stack_off = 0
            for i, cap in enumerate(demo_caps[:3]):
                ex = r.render_police_extra(cap)
                if ex is None:
                    continue
                ex_img, ex_x, _ = ex
                ex_y = int(round(y_center - ex_img.height / 2.0)) + stack_off
                results[f"extra{i}"] = (ex_img, ex_x, max(0, ex_y))
                stack_off += ex_img.height + gap_extra
            demo_music = {
                "title": "Midnight City", "artist": "M83", "instrumental": False, "current_index": 12,
                "cues": [
                    {"index": 11, "original": "Waiting for a ride in the dark", "translation": "在黑暗中等待搭车"},
                    {"index": 12, "original": "The night city grows, look and see her eyes", "translation": "夜色渐深，看着她的眼睛"},
                    {"index": 13, "original": "Live forever inside my mind", "translation": "永远活在我的脑海里"},
                ],
            }
            results["music"] = r.render_music(demo_music)
        finally:
            r.show_captions, r.show_police, r.show_music, r.police_max_caps, r.police_extra = saved
        return {k: v for k, v in results.items() if v is not None}

    def _lane_layout_vals(self, name: str):
        ovx = self.cfg.get(f"free_{name}_x")
        ovy = self.cfg.get(f"free_{name}_y")
        try:
            zoom = int(self.cfg.get(f"zoom_{name}", 100) or 100)
        except Exception:
            zoom = 100
        zoom = max(25, min(300, zoom))
        return (int(ovx) if ovx is not None else None,
                int(ovy) if ovy is not None else None,
                zoom)

    def _apply_lane_layout(self, name: str, res):
        if res is None:
            return None
        img, x, y = res
        ovx, ovy, zoom = self._lane_layout_vals(name)
        if zoom != 100:
            nw = max(1, int(round(img.width * zoom / 100.0)))
            nh = max(1, int(round(img.height * zoom / 100.0)))
            if ovx is None:
                x = x + (img.width - nw) / 2.0
            if ovy is None:
                y = y + (img.height - nh) / 2.0
            img = img.resize((nw, nh), Image.LANCZOS)
        if ovx is not None:
            x = ovx
        if ovy is not None:
            y = ovy
        return img, int(round(x)), int(round(y))

    @staticmethod
    def _bbox_insets(img):
        """Transparent-window padding around visible content (matches Windows destPad* idea)."""
        try:
            bb = img.getbbox()
        except Exception:
            bb = None
        if not bb or bb[2] <= bb[0] or bb[3] <= bb[1]:
            return (0, 0, 0, 0)
        return (int(bb[0]), int(bb[1]), int(img.width - bb[2]), int(img.height - bb[3]))

    def _layout_insets_for(self, name: str, w: int, h: int):
        ins = getattr(self, "_layout_insets", {}).get(name)
        base = (self.layout_base or {}).get(name)
        if not ins or not base:
            return (0, 0, 0, 0)
        bw, bh = base[0].width, base[0].height
        sx = (w / float(bw)) if bw else 1.0
        sy = (h / float(bh)) if bh else 1.0
        pl, pt, pr, pb = ins
        return (int(round(pl * sx)), int(round(pt * sy)), int(round(pr * sx)), int(round(pb * sy)))

    def _content_rect(self, name, x, y, w, h, res=None, layout=False):
        if layout:
            ins = self._layout_insets_for(name, w, h)
        elif res is not None:
            ins = self._bbox_insets(res[0])
        else:
            ins = (0, 0, 0, 0)
        pl, pt, pr, pb = ins
        l, t, r, b = x + pl, y + pt, x + w - pr, y + h - pb
        if r <= l or b <= t:
            return (x, y, w, h)
        return (l, t, r - l, b - t)

    def _parse_attach(self, name: str):
        raw = str(self.cfg.get(f"attach_{name}") or "").strip()
        if "|" in raw:
            target, side = raw.split("|", 1)
            side = {"down": "below", "up": "above"}.get(side.strip().lower(), side.strip().lower())
        elif ":" in raw:
            target, side = raw.split(":", 1)
            side = side.strip().lower()
        else:
            return None
        target = target.strip()
        if not target or target == name or side not in ("below", "above", "right", "left"):
            return None
        return target, side

    @staticmethod
    def _place_attached(x, y, w, h, target_rect, own_ins, side, gap):
        tx, ty, tw, th = target_rect
        pl, pt, pr, pb = own_ins
        if side == "below":
            y = ty + th + gap - pt
        elif side == "above":
            y = ty - gap - (h - pb)
        elif side == "right":
            x = tx + tw + gap - pl
        elif side == "left":
            x = tx - gap - (w - pr)
        return int(round(x)), int(round(y))

    def _apply_attachments_dict(self, results: dict, layout: bool = False, skip=()):
        """Snapshot all lanes in a frame and resolve attach_<lane> relations."""
        gap = max(2, int(round(3 * getattr(self.renderer, "unit", 2.0))))
        memo = {}
        skip = set(skip or ())

        def resolve(name, stack):
            if name in memo:
                return memo[name]
            res = results.get(name)
            if res is None:
                return None
            img, x, y = res
            w, h = img.size
            att = None if name in skip else self._parse_attach(name)
            if att and att[0] in results and att[0] not in stack:
                tres = resolve(att[0], stack | {name})
                if tres is not None:
                    timg, tx, ty = tres
                    tcrect = self._content_rect(att[0], tx, ty, timg.width, timg.height, res=tres, layout=layout)
                    own_ins = self._layout_insets_for(name, w, h) if layout else self._bbox_insets(img)
                    x, y = self._place_attached(x, y, w, h, tcrect, own_ins, att[1], gap)
            out = (img, int(round(x)), int(round(y)))
            memo[name] = out
            return out

        return {name: resolve(name, set()) for name in results}

    def _apply_attachment_live(self, name: str, res):
        """Normal-mode attachment using the rendered target layer's content rect."""
        if res is None:
            return None
        att = self._parse_attach(name)
        if not att:
            return res
        target, side = att
        L = self.layers.get(target)
        if not L:
            return res
        img, x, y = res
        gap = max(2, int(round(3 * getattr(self.renderer, "unit", 2.0))))
        tcrect = L.get("content") or (L["x"], L["y"], L["w"], L["h"])
        own_ins = self._bbox_insets(img)
        x, y = self._place_attached(x, y, img.width, img.height, tcrect, own_ins, side, gap)
        return img, int(round(x)), int(round(y))

    def _snap_limits(self):
        s = max(0.1, float(getattr(self.renderer, "unit", 2.0)))
        return (max(2, int(round(3 * s))),
                max(8, int(round(12 * s))),
                int(round(6 * s)))

    def _snap_drag(self, lane: str, nx: float, ny: float):
        """Windows SnapToNeighbour: immediate magnet to vertical neighbour, up/down attach only, left/right edge align."""
        rect = self.layout_rects.get(lane)
        if not rect:
            self._lm_snap_target = None
            self._lm_snap_dir = None
            return nx, ny
        w, h = rect[2], rect[3]
        snap_gap, snap_lim, snap_over = self._snap_limits()
        pl, pt, pr, pb = self._layout_insets_for(lane, w, h)
        cL = nx + pl
        cT = ny + pt
        cR = nx + w - pr
        cB = ny + h - pb
        cy = cT + (cB - cT) / 2.0
        best = snap_lim
        best_ny = None
        target = None
        direction = None
        best_x = snap_lim
        best_dx = None
        best_who = ""
        for other, orect in self.layout_rects.items():
            if other == lane or other.startswith("layout"):
                continue
            ox, oy, ow, oh = orect
            if ow < 60 or oh < 8:
                continue
            opl, opt, opr, opb = self._layout_insets_for(other, ow, oh)
            oL, oT, oR, oB = ox + opl, oy + opt, ox + ow - opr, oy + oh - opb
            if oR <= oL or oB <= oT:
                oL, oT, oR, oB = ox, oy, ox + ow, oy + oh
            if not (cL < oR and cR > oL):
                continue
            if cy > oT and cy < oB:
                continue
            d_down = cT - oB
            d_up = oT - cB
            s_down = abs(d_down) if (-snap_over <= d_down <= snap_lim) else 999
            s_up = abs(d_up) if (-snap_over <= d_up <= snap_lim) else 999
            if s_down < s_up and s_down <= best:
                best = s_down
                best_ny = oB + snap_gap - pt
                target, direction = other, "below"
            elif s_up <= s_down and s_up <= best:
                best = s_up
                best_ny = oT - snap_gap - (h - pb)
                target, direction = other, "above"
            dx_l = oL - cL
            dx_r = oR - cR
            a_l, a_r = abs(dx_l), abs(dx_r)
            if a_l <= snap_lim and a_l < best_x:
                best_x, best_dx, best_who = a_l, dx_l, other + "/左"
            if a_r <= snap_lim and a_r < best_x:
                best_x, best_dx, best_who = a_r, dx_r, other + "/右"
        if best_dx is not None:
            nx += best_dx
        if best_ny is not None:
            ny = best_ny
        self._lm_snap_target = target
        self._lm_snap_dir = direction
        snap_now = (f"{target}/{direction}" if target else "") + (f"|{best_who}" if best_dx is not None else "")
        if snap_now != getattr(self, "_lm_snap_log", ""):
            self._lm_snap_log = snap_now
            self.log(f"[snap] {lane} " + ("放开" if not snap_now else "-> " + snap_now))
        return nx, ny

    def _update_attachment_after_drag(self, lane: str, target=None, side=None):
        """On drag release: record only vertical attach (below/above) or detach."""
        key = f"attach_{lane}"
        if target and side in ("below", "above"):
            val = f"{target}:{side}"
            if self.cfg.get(key) != val:
                self.cfg[key] = val
                self._mark_layout_changed()
                self.log(f"layout attach {lane} -> {val}")
                self.push_toast(f"已依附：{lane} → {target}")
        else:
            had = getattr(self, "_lm_had_attach", False)
            if key in self.cfg:
                self.cfg.pop(key, None)
                self._mark_layout_changed()
            if had:
                self.log(f"layout detach {lane}")
                self.push_toast(f"已取消依附：{lane}")

    def _publish_demo(self):
        """Shift+F6: show sample content on every HUD layer at once (native PreviewAll)."""
        base = self._demo_base_results()
        desired = {name: self._apply_lane_layout(name, res) for name, res in base.items()}
        desired = self._apply_attachments_dict(desired)
        sig = "demo:" + json.dumps({k: self.cfg.get(k) for k in sorted(self.cfg)}, sort_keys=True, ensure_ascii=False)
        changed = False
        for name, res in desired.items():
            if res is not None:
                changed |= self._render_layer(name, sig + ":" + name, res)
        for name in list(self.layers.keys()):
            if desired.get(name) is None:
                self.layers.pop(name, None)
                changed = True
        if changed:
            self._write_state()

    def _ensure_layout_base(self):
        if self.layout_base is not None:
            return
        base = self._demo_base_results()
        decorated = {}
        insets = {}
        for name, res in base.items():
            if res is None:
                continue
            img, x, y = res
            insets[name] = self._bbox_insets(img)
            decorated[name] = (self.renderer.decorate_layout_lane(name, img), x, y)
        self._layout_insets = insets
        self.layout_base = decorated
        self._layout_base_ver += 1
        self.layout_rects = {}
        self.log("layout base lanes=" + ",".join(decorated.keys()))

    def _reset_layout_guides(self):
        self._lm_near_v = False
        self._lm_near_h = False
        self._lm_snap_v = False
        self._lm_snap_h = False
        self._lm_near_v_t = 0.0
        self._lm_near_h_t = 0.0

    def _layout_guide_state(self):
        return {
            "near_v": self._lm_near_v, "near_h": self._lm_near_h,
            "snap_v": self._lm_snap_v, "snap_h": self._lm_snap_h,
        }

    def _enter_layout(self):
        with self.lock:
            if self.layout_active:
                return
            self.layout_active = True
            self.layout_base = None
            self.layout_rects = {}
            self._lm_buttons = 0
            self._lm_active = None
            self._lm_mode = None
            self._layout_undo = []
            self._layout_dirty = False
            self._layout_save_due = 0.0
            self._layout_mouse_last = ""
            self._lm_last_click_t = 0.0
            self._lm_last_click_lane = None
            self._lm_moved = False
            self._lm_detached = False
            self._lm_snap_target = None
            self._lm_snap_dir = None
            self._reset_layout_guides()
            try:
                if self.layout_mouse_path.exists():
                    self.layout_mouse_path.unlink()
            except OSError:
                pass
            self._ensure_layout_base()
            self.log("layout: on lanes=" + ",".join(self.layout_base.keys()))
            self.push_toast("布局模式：左键拖动 / 滚轮或右键拖动缩放 / 双击复位 / Ctrl+Z 撤销 / Shift+F5 退出")
            self.dirty.set()

    def _exit_layout(self):
        with self.lock:
            if not self.layout_active:
                return
            self._flush_layout_save(force=True)
            self.layout_active = False
            self._lm_active = None
            self._lm_mode = None
            self._lm_buttons = 0
            self.layout_base = None
            self.layout_rects = {}
            self._layout_insets = {}
            self._reset_layout_guides()
            removed = False
            for gname in ("layouthint", "layoutguidev", "layoutguideh"):
                if gname in self.layers:
                    self.layers.pop(gname, None)
                    removed = True
            if removed:
                self._write_state()
            self.log("layout: off")
            self.push_toast("布局模式：关")
            self.dirty.set()

    def _layout_ini_changes(self):
        updates, remove = {}, []
        lanes = ("main", "npc0", "npc1", "extra0", "extra1", "extra2", "police", "policecap", "music")
        for lane in lanes:
            for key in (f"free_{lane}_x", f"free_{lane}_y", f"zoom_{lane}"):
                if key in self.cfg and self.cfg[key] is not None:
                    updates[key] = str(int(self.cfg[key]))
                else:
                    remove.append(key)
            akey = f"attach_{lane}"
            if self.cfg.get(akey):
                updates[akey] = str(self.cfg[akey])
            else:
                remove.append(akey)
        return updates, remove

    def _flush_layout_save(self, force: bool = False):
        with self.lock:
            now = time.monotonic()
            if not force:
                if not self._layout_dirty:
                    return
                if self._layout_save_due and now < self._layout_save_due:
                    return
            if not self._layout_dirty and not force:
                return
            updates, remove = self._layout_ini_changes()
            try:
                write_ini_updates(self.mod_dir / "gtasub.ini", updates, remove)
                self.cfg_mtime = self._cfg_mtime()
                self._layout_dirty = False
                self._layout_save_due = 0.0
                self.log(f"layout saved: {updates}")
            except Exception as exc:
                self.log(f"layout save failed: {exc}")

    def _mark_layout_changed(self):
        self._layout_dirty = True
        self._layout_save_due = time.monotonic() + 0.4
        self.dirty.set()

    def _publish_layout(self):
        self._ensure_layout_base()
        results = {}
        for name, (img, dx, dy) in self.layout_base.items():
            res = self._apply_lane_layout(name, (img, dx, dy))
            if res is not None:
                results[name] = res
        # Windows NudgeAttach suppression: while a lane is being dragged, lanes attached to it
        # stay put instead of chasing it around (they snap to the new edge on release).
        skip_attach = set()
        drag_lane = self._lm_active if (self._lm_active and self._lm_mode == "move") else None
        if drag_lane:
            for name in results:
                att = self._parse_attach(name)
                if att and att[0] == drag_lane:
                    skip_attach.add(name)
                    prev = self.layout_rects.get(name)
                    if prev:
                        img, x, y = results[name]
                        results[name] = (img, prev[0], prev[1])
        results = self._apply_attachments_dict(results, layout=True, skip=skip_attach)
        guides = self.renderer.render_layout_guides(self._layout_guide_state())
        changed = False
        used = {"layouthint"}
        for name, res in results.items():
            zoom = self._lane_layout_vals(name)[2]
            sig = f"layout:{self._layout_base_ver}:{name}:{zoom}"
            changed |= self._render_layer(name, sig, res)
            used.add(name)
        hint = self.renderer.render_layout_hint()
        changed |= self._render_layer("layouthint", f"layouthint:{self._layout_base_ver}", hint)
        for gname, gres in guides.items():
            used.add(gname)
            changed |= self._render_layer(gname, f"guide:{gname}:{gres[1]}:{gres[2]}", gres)
        for name in list(self.layers.keys()):
            if name not in used:
                self.layers.pop(name, None)
                changed = True
        self.layout_rects = {}
        for name in self.layout_base:
            L = self.layers.get(name)
            if L:
                self.layout_rects[name] = (L["x"], L["y"], L["w"], L["h"])
        if changed:
            self._write_state()

    def _hit_lane(self, cx: float, cy: float):
        order = ["music", "main", "npc0", "npc1", "extra0", "extra1", "extra2", "police", "policecap"]
        for name in reversed(order):
            rect = self.layout_rects.get(name)
            if not rect:
                continue
            x, y, w, h = rect
            if x <= cx <= x + w and y <= cy <= y + h:
                return name
        return None

    def _push_layout_undo(self, lane: str):
        keys = (f"free_{lane}_x", f"free_{lane}_y", f"zoom_{lane}", f"attach_{lane}")
        self._layout_undo.append((lane, {k: self.cfg.get(k) for k in keys}))
        if len(self._layout_undo) > 40:
            self._layout_undo.pop(0)

    def _layout_undo_step(self):
        with self.lock:
            if not self._layout_undo:
                self.push_toast("没有可撤销的布局改动")
                return
            lane, snap = self._layout_undo.pop()
            for k, v in snap.items():
                if v is None:
                    self.cfg.pop(k, None)
                else:
                    self.cfg[k] = v
            self._mark_layout_changed()
            self.log(f"layout undo lane={lane} snap={snap}")
            self.push_toast("已撤销")
            self.dirty.set()

    def _layout_set_zoom(self, name: str, new_zoom: int, anchor=None):
        new_zoom = max(25, min(300, int(new_zoom)))
        cur_zoom = self._lane_layout_vals(name)[2]
        if new_zoom == cur_zoom:
            return False
        rect = self.layout_rects.get(name)
        base = (self.layout_base or {}).get(name)
        if not rect or not base:
            self.cfg[f"zoom_{name}"] = new_zoom
            self._mark_layout_changed()
            return True
        if anchor is None:
            anchor = (rect[0] + rect[2] / 2.0, rect[1] + rect[3] / 2.0)
        base_w, base_h = base[0].width, base[0].height
        nw = max(1, int(round(base_w * new_zoom / 100.0)))
        nh = max(1, int(round(base_h * new_zoom / 100.0)))
        self.cfg[f"free_{name}_x"] = int(round(anchor[0] - nw / 2.0))
        self.cfg[f"free_{name}_y"] = int(round(anchor[1] - nh / 2.0))
        self.cfg[f"zoom_{name}"] = new_zoom
        self._mark_layout_changed()
        return True

    def _layout_reset_lane(self, name: str):
        for key in (f"free_{name}_x", f"free_{name}_y", f"zoom_{name}", f"attach_{name}"):
            self.cfg.pop(key, None)
        self._reset_layout_guides()
        self._lm_snap_target = None
        self._lm_snap_dir = None
        self._mark_layout_changed()
        self.log(f"layout reset lane={name}")
        self.push_toast("已复位：" + name)

    def _apply_center_guide(self, lane: str, nx: float, ny: float):
        """Windows screen-crosshair snap: show 1px blue line near center; after 1s dwell turn 3px green and lock."""
        rect = self.layout_rects.get(lane)
        if not rect:
            return nx, ny
        w, h = rect[2], rect[3]
        pl, pt, pr, pb = self._layout_insets_for(lane, w, h)
        cw = max(1, w - pl - pr)
        ch = max(1, h - pt - pb)
        cen_x = nx + pl + cw / 2.0
        cen_y = ny + pt + ch / 2.0
        mid_x = CANVAS_W // 2
        mid_y = CANVAS_H // 2
        snap_px = 18
        now = time.monotonic()
        nv = abs(cen_x - mid_x) <= snap_px
        if nv:
            if not self._lm_near_v:
                self._lm_near_v = True
                self._lm_near_v_t = now
            elif not self._lm_snap_v and now - self._lm_near_v_t >= 1.0:
                self._lm_snap_v = True
        else:
            self._lm_near_v = False
            self._lm_snap_v = False
        nh = abs(cen_y - mid_y) <= snap_px
        if nh:
            if not self._lm_near_h:
                self._lm_near_h = True
                self._lm_near_h_t = now
            elif not self._lm_snap_h and now - self._lm_near_h_t >= 1.0:
                self._lm_snap_h = True
        else:
            self._lm_near_h = False
            self._lm_snap_h = False
        if self._lm_snap_v:
            nx = mid_x - pl - cw / 2.0
        if self._lm_snap_h:
            ny = mid_y - pt - ch / 2.0
        return nx, ny

    def _drag_distance_exceeded(self, cx: float, cy: float) -> bool:
        return (self._lm_moved or abs(cx - self._lm_start_cx) > 2.0
                or abs(cy - self._lm_start_cy) > 2.0)

    def _drag_move_to(self, lane: str, cx: float, cy: float) -> bool:
        rect = self.layout_rects.get(lane)
        if not rect:
            return False
        rw, rh = rect[2], rect[3]
        nx = int(round(cx - self._lm_grab_dx))
        ny = int(round(cy - self._lm_grab_dy))
        nx = max(-rw + 120, min(CANVAS_W - 120, nx))
        ny = max(-rh + 120, min(CANVAS_H - 120, ny))
        changed = False
        if not self._lm_moved and (abs(cx - self._lm_start_cx) > 2.0
                                   or abs(cy - self._lm_start_cy) > 2.0):
            self._lm_moved = True
        if self._lm_moved and not self._lm_detached:
            self._lm_detached = True
            key = f"attach_{lane}"
            if key in self.cfg:
                self.cfg.pop(key, None)
                self._mark_layout_changed()
                self.log(f"layout detach on drag lane={lane}")
                changed = True
        old_guide = self._layout_guide_state()
        nx, ny = self._apply_center_guide(lane, nx, ny)
        if self._layout_guide_state() != old_guide:
            changed = True
        nx, ny = self._snap_drag(lane, nx, ny)
        nx, ny = int(round(nx)), int(round(ny))
        kx, ky = f"free_{lane}_x", f"free_{lane}_y"
        if self.cfg.get(kx) != nx or self.cfg.get(ky) != ny:
            self.cfg[kx] = nx
            self.cfg[ky] = ny
            self._mark_layout_changed()
            changed = True
        return changed

    def _check_layout_mouse(self):
        if not self.layout_active:
            return
        try:
            raw = self.layout_mouse_path.read_text(encoding="utf-8").strip()
        except OSError:
            return
        if not raw:
            return
        raw_changed = raw != self._layout_mouse_last
        if raw_changed:
            self._layout_mouse_last = raw
        parts = raw.split()
        if len(parts) < 6:
            return
        try:
            buttons = int(parts[0])
            wheel = int(float(parts[1]))
            cx = float(parts[4])
            cy = float(parts[5])
        except Exception:
            return
        with self.lock:
            if not self.layout_active:
                return
            changed = False
            prev = self._lm_buttons
            left_now = bool(buttons & 1)
            left_prev = bool(prev & 1)
            right_now = bool(buttons & 2)
            right_prev = bool(prev & 2)

            if raw_changed:
                lane = self._hit_lane(cx, cy)
                if wheel:
                    target = lane or self._lm_active
                    if target:
                        cur = self._lane_layout_vals(target)[2]
                        step = 5 * (1 if wheel > 0 else -1)
                        changed |= self._layout_set_zoom(target, cur + step)

                if left_now and not left_prev:
                    if lane:
                        now = time.monotonic()
                        if self._lm_last_click_lane == lane and now - self._lm_last_click_t < 0.35:
                            self._layout_reset_lane(lane)
                            self._lm_active = None
                            self._lm_mode = None
                            changed = True
                        else:
                            self._lm_last_click_lane = lane
                            self._lm_last_click_t = now
                            self._push_layout_undo(lane)
                            rx, ry, rw, rh = self.layout_rects[lane]
                            self._lm_active = lane
                            self._lm_mode = "move"
                            self._lm_grab_dx = cx - rx
                            self._lm_grab_dy = cy - ry
                            self._lm_start_cx = cx
                            self._lm_start_cy = cy
                            self._lm_moved = False
                            self._lm_detached = False
                            self._lm_had_attach = f"attach_{lane}" in self.cfg
                            self._lm_snap_target = None
                            self._lm_snap_dir = None
                            self._lm_snap_log = ""
                            self._reset_layout_guides()
                            self.log(f"layout drag start lane={lane} at=({rx},{ry})")

                if (not left_now) and left_prev and self._lm_active and self._lm_mode == "move":
                    done_lane = self._lm_active
                    moved = self._drag_distance_exceeded(cx, cy)
                    if moved:
                        changed |= self._drag_move_to(done_lane, cx, cy)
                    snap_target = self._lm_snap_target
                    snap_dir = self._lm_snap_dir
                    self.log(f"layout drag end lane={done_lane}")
                    self._lm_active = None
                    self._lm_mode = None
                    self._lm_moved = False
                    self._reset_layout_guides()
                    if moved:
                        self._update_attachment_after_drag(done_lane, snap_target, snap_dir)
                        self._lm_last_click_lane = None
                        self._lm_last_click_t = 0.0
                    self._lm_snap_target = None
                    self._lm_snap_dir = None
                    self._layout_save_due = time.monotonic() + 0.1
                    changed = True

                if right_now and not right_prev:
                    if lane:
                        self._push_layout_undo(lane)
                        rect = self.layout_rects[lane]
                        self._lm_zoom_center = (rect[0] + rect[2] / 2.0, rect[1] + rect[3] / 2.0)
                        self._lm_active = lane
                        self._lm_mode = "zoom"
                        self._lm_right_start_y = cy
                        self._lm_right_start_zoom = self._lane_layout_vals(lane)[2]
                        self._reset_layout_guides()
                elif right_now and right_prev and self._lm_active and self._lm_mode == "zoom":
                    delta = self._lm_right_start_y - cy
                    new_zoom = int(round(self._lm_right_start_zoom + delta * 0.15))
                    changed |= self._layout_set_zoom(self._lm_active, new_zoom, anchor=self._lm_zoom_center)

                if (not right_now) and right_prev and self._lm_active and self._lm_mode == "zoom":
                    self.log(f"layout zoom end lane={self._lm_active} zoom={self._lane_layout_vals(self._lm_active)[2]}")
                    self._lm_active = None
                    self._lm_mode = None
                    self._layout_save_due = time.monotonic() + 0.1

            # 60ms-style timer behaviour: keep evaluating the held drag even when the mouse is still,
            # so the 1s center-guide dwell can elapse without another mouse-move event.
            if left_now and self._lm_active and self._lm_mode == "move":
                if self._drag_distance_exceeded(cx, cy):
                    changed |= self._drag_move_to(self._lm_active, cx, cy)

            self._lm_buttons = buttons
            if changed:
                self.dirty.set()

    def _check_update_trigger(self):
        now = time.monotonic()
        if now - self._update_last_trigger_poll < 0.5:
            return
        self._update_last_trigger_poll = now
        mt = self._file_mtime_ns(self.update_check_path)
        if mt and mt != self._update_check_mtime:
            self._update_check_mtime = mt
            self.log("update: manual check requested")
            self.push_toast("正在检查更新…")
            self.update_event.set()

    def _run_update_check(self, auto: bool = False):
        if not self.update_lock.acquire(blocking=False):
            return
        try:
            url = (self.cfg.get("update_url") or "").strip() or updater.DEFAULT_FEED
            res = updater.check_for_update(self.mod_dir, url, self.log, auto_download=True)
            self.update_last_check = time.monotonic()
            self.log("update: " + res.get("message", ""))
            self.push_toast(res.get("message", "检查更新完成"))
        except Exception as exc:
            self.log(f"update check error: {exc}")
            self.push_toast(f"检查更新失败：{exc}")
        finally:
            self.update_lock.release()

    def _update_loop(self):
        # Give the game a few seconds to start before touching the network.
        for _ in range(40):
            if self.stop.is_set():
                return
            time.sleep(0.1)
        if self.cfg.get("auto_update"):
            self._run_update_check(auto=True)
        while not self.stop.is_set():
            triggered = self.update_event.wait(6 * 3600)
            if self.stop.is_set():
                break
            if triggered:
                self.update_event.clear()
                self._run_update_check(auto=False)
            elif self.cfg.get("auto_update"):
                self._run_update_check(auto=True)

    def _cfg_mtime(self):
        try:
            return (self.mod_dir / "gtasub.ini").stat().st_mtime_ns
        except OSError:
            return 0

    def reload_cfg_if_needed(self):
        mt = self._cfg_mtime()
        if mt != self.cfg_mtime:
            self.cfg_mtime = mt
            self.cfg = read_config(self.mod_dir)
            self.renderer = HudRenderer(self.mod_dir, self.cfg, logger=self.log)
            if self.layout_active:
                self.layout_base = None
            self.log(f"config reloaded: {self.cfg}")
            self.dirty.set()

    # ---------- worker events ----------
    def on_event(self, ev: dict):
        typ = ev.get("event")
        now_us = time.perf_counter_ns() // 1000
        with self.lock:
            if typ == "ready":
                self.log(f"worker ready: protocol={ev.get('protocol')} channels={ev.get('channels')}")
            elif typ == "caption":
                self.apply_caption(ev, now_us)
            elif typ == "police":
                status = ev.get("status")
                if status is None:
                    # null = audio stream stalled; keep previous snapshot (matches native HUD)
                    pass
                elif status == {}:
                    self.police = None
                else:
                    self.police = status
                    self.police_at = time.monotonic()
                self.dirty.set()
            elif typ == "music":
                music = ev.get("music")
                self.music = music if isinstance(music, dict) else None
                self.dirty.set()
            elif typ == "error":
                self.log(f"worker error: {ev.get('message')}")
            else:
                # music/credit/caption details etc. are ignored here.
                pass

    def apply_caption(self, ev: dict, now_us: int):
        reason = ev.get("reason")
        if reason == "lost":
            self.main = None
            self.main_until = 0
            self.npc_channels = []
            self.police_order = []
            self.police_map = {}
            self.dirty.set()
            return
        kind = ev.get("source_kind") or ""
        if kind != "police":
            src = ev.get("source") or ""
            zh = ev.get("translation") or ""
            if src or zh:
                self.main = {
                    "source": src, "translation": zh, "source_kind": kind,
                    "speaker_role": ev.get("speaker_role") or "",
                    "presentation_id": ev.get("presentation_id") or f"{ev.get('audio_id')}:{ev.get('cue_start_seconds')}",
                    "speaker": ev.get("speaker") or "",
                }
                self.main_until = int(ev.get("valid_until_us") or (now_us + 4_000_000))
            else:
                self.main = None
                self.main_until = 0
        else:
            self.main = None
            self.main_until = 0

        chans = ev.get("channels") or []
        # NPC lanes: currently active npc channels, ordered by npc_slot.
        npc = []
        seen_slots = set()
        for c in chans:
            if not isinstance(c, dict):
                continue
            if (c.get("source_kind") or "") != "npc":
                continue
            text = (c.get("translated_text") or c.get("translation") or c.get("source_text") or "").strip()
            if not text:
                continue
            slot = c.get("npc_slot")
            if slot in seen_slots:
                continue
            seen_slots.add(slot)
            d = dict(c)
            d["_until"] = int(c.get("valid_until_us") or (now_us + 5_000_000))
            npc.append(d)
        npc.sort(key=lambda c: (c.get("npc_slot") is None, c.get("npc_slot") if c.get("npc_slot") is not None else 9))
        self.npc_channels = npc[:3]

        # Police narrow captions: preserve first-seen order (old top, new bottom), max 3.
        active = {}
        for c in chans:
            if not isinstance(c, dict) or (c.get("source_kind") or "") != "police":
                continue
            text = (c.get("translated_text") or c.get("source_text") or "").strip()
            if not text:
                continue
            pid = str(c.get("presentation_id") or f"{c.get('audio_id')}:{c.get('cue_start_seconds')}")
            d = dict(c)
            d["_until"] = int(c.get("valid_until_us") or (now_us + 5_000_000))
            active[pid] = d
        new_order = [pid for pid in self.police_order if pid in active]
        for pid in active:
            if pid not in new_order:
                new_order.append(pid)
        if len(new_order) > 3:
            new_order = new_order[-3:]
        self.police_order = new_order
        self.police_map = {pid: active[pid] for pid in new_order}
        self.dirty.set()

    # ---------- overlay writer ----------
    def _render_layer(self, name: str, sig: str, result):
        """result: (PIL.Image, x, y) or None."""
        cur = self.layers.get(name)
        if result is None:
            if cur is not None:
                self.layers.pop(name, None)
                return True
            return False
        img, x, y = result
        x, y = int(x), int(y)
        if cur is not None and cur["sig"] == sig:
            if cur["x"] != x or cur["y"] != y:
                cur["x"], cur["y"] = x, y
                coff = cur.get("coff") or (0, 0, 0, 0)
                cw = cur["w"] - coff[0] - coff[2]
                ch = cur["h"] - coff[1] - coff[3]
                cur["content"] = (x + coff[0], y + coff[1], cw, ch)
                return True
            return False
        key = time.time_ns() // 1000
        while key == 0 or any(l["key"] == key for l in self.layers.values()):
            key += 1
        fname = f"{name}_{key}.png"
        path = self.overlay_dir / fname
        img.save(path, "PNG", optimize=False)
        coff = self._bbox_insets(img)
        self.layers[name] = {
            "key": key, "file": fname, "x": x, "y": y,
            "w": img.width, "h": img.height, "sig": sig,
            "coff": coff,
            "content": (x + coff[0], y + coff[1],
                        img.width - coff[0] - coff[2], img.height - coff[1] - coff[3]),
        }
        return True

    def publish(self):
        now_us = time.perf_counter_ns() // 1000
        with self.lock:
            self.reload_cfg_if_needed()
            if not self.cfg.get("hud", 1):
                if self.layers:
                    self.layers.clear()
                    self._write_state()
                return
            if self.layout_active:
                self._publish_layout()
                return
            if self.demo_mode:
                self._publish_demo()
                return
            # local expiry safety (worker normally sends updates immediately)
            if self.main and self.main_until and now_us > self.main_until:
                self.main = None
            if self.npc_channels:
                self.npc_channels = [c for c in self.npc_channels if not c.get("_until") or now_us <= c["_until"]]
            if self.police_order:
                alive = []
                for pid in self.police_order:
                    c = self.police_map.get(pid)
                    if c is not None and (not c.get("_until") or now_us <= c["_until"]):
                        alive.append(c)
                self.police_order = [str(c.get("presentation_id") or f"{c.get('audio_id')}:{c.get('cue_start_seconds')}") for c in alive]
                self.police_map = {str(c.get("presentation_id") or f"{c.get('audio_id')}:{c.get('cue_start_seconds')}"): c for c in alive}
            if self.music:
                until = self.music.get("valid_until_us")
                try:
                    if until and now_us > int(until):
                        self.music = None
                except Exception:
                    pass
            if self.police and self.police_at and time.monotonic() - self.police_at > 125.0:
                self.police = None

            changed = False
            # music
            m = self.music
            res_m = None
            sig_m = ""
            if m:
                res_m = self.renderer.render_music(m)
                sig_m = self.renderer.last_music_key or json.dumps(m, sort_keys=True, ensure_ascii=False)
                res_m = self._apply_attachment_live("music", self._apply_lane_layout("music", res_m))
            changed |= self._render_layer("music", sig_m, res_m)

            # main bottom caption
            main = self.main
            sig_main = json.dumps(main, sort_keys=True, ensure_ascii=False) if main else ""
            res_main = self._apply_attachment_live("main", self._apply_lane_layout("main", self.renderer.render_main_caption(main))) if main else None
            changed |= self._render_layer("main", sig_main, res_main)
            main_top = None
            if "main" in self.layers:
                main_top = self.layers["main"]["y"]

            # extra NPC lanes stacked above the main caption (native gap is only a few logical px)
            main_pid = (main or {}).get("presentation_id")
            extras = [c for c in self.npc_channels if str(c.get("presentation_id") or "") != str(main_pid or "")]
            extras = extras[:2]
            gap_npc = getattr(self.renderer, "stack_gap", 6)
            y_cursor = (main_top - gap_npc) if main_top is not None else (CANVAS_H - int(round(170 * getattr(self.renderer, "unit", 2.0))))
            used_names = set()
            for i, c in enumerate(extras):
                name = f"npc{i}"
                used_names.add(name)
                sig = json.dumps({k: v for k, v in c.items() if not k.startswith("_")}, sort_keys=True, ensure_ascii=False)
                res = self.renderer.render_npc_lane(c)
                if res is not None:
                    img, x, _ = res
                    y = y_cursor - img.height
                    res = (img, x, max(0, y))
                    y_cursor = max(0, y) - gap_npc
                    res = self._apply_attachment_live(name, self._apply_lane_layout(name, res))
                changed |= self._render_layer(name, sig, res)
            for old in list(self.layers.keys()):
                if old.startswith("npc") and old not in used_names:
                    self.layers.pop(old, None)
                    changed = True

            # police card + narrow captions (or split into two layers)
            caps = [self.police_map[pid] for pid in self.police_order if pid in self.police_map]
            # "N秒前" age label and major-event countdown refresh once per second.
            status_view = None
            if self.police:
                age = max(0.0, time.monotonic() - self.police_at) if self.police_at else 0.0
                age_bucket = 0 if age < 5 else int(age)
                status_view = dict(self.police)
                status_view["_age_seconds"] = float(age_bucket)
            if self.renderer.police_cap_split:
                sig_card = json.dumps(status_view, sort_keys=True, ensure_ascii=False) if status_view else ""
                res_card = self.renderer.render_police_card(status_view) if status_view else None
                changed |= self._render_layer("police", sig_card, self._apply_attachment_live("police", self._apply_lane_layout("police", res_card)))
                sig_caps = json.dumps(caps, sort_keys=True, ensure_ascii=False) if caps else ""
                res_caps = self.renderer.render_police_captions(caps) if caps else None
                changed |= self._render_layer("policecap", sig_caps, self._apply_attachment_live("policecap", self._apply_lane_layout("policecap", res_caps)))
            else:
                sig_pol = json.dumps({"status": status_view, "caps": caps}, sort_keys=True, ensure_ascii=False)
                res_pol = self.renderer.render_police(status_view, caps) if (status_view or caps) else None
                changed |= self._render_layer("police", sig_pol, self._apply_attachment_live("police", self._apply_lane_layout("police", res_pol)))
                if "policecap" in self.layers:
                    self.layers.pop("policecap", None)
                    changed = True

            # Police extra lanes: up to 3 plain text lines at upper-center, oldest top -> newest bottom.
            extra_used = set()
            if self.renderer.police_extra and self.renderer.show_police and caps:
                gap_extra = max(2, int(round(3 * getattr(self.renderer, "unit", 2.0))))
                y_center = CANVAS_H * 0.18
                stack_off = 0
                for i, c in enumerate(caps[:3]):
                    res_ex = self.renderer.render_police_extra(c)
                    if res_ex is None:
                        continue
                    ex_img, ex_x, _ = res_ex
                    ex_y = int(round(y_center - ex_img.height / 2.0)) + stack_off
                    stack_off += ex_img.height + gap_extra
                    name = f"extra{i}"
                    res_ex = (ex_img, ex_x, max(0, ex_y))
                    res_ex = self._apply_attachment_live(name, self._apply_lane_layout(name, res_ex))
                    sig_ex = json.dumps({k: v for k, v in c.items() if not k.startswith("_")}, sort_keys=True, ensure_ascii=False)
                    changed |= self._render_layer(name, sig_ex, res_ex)
                    extra_used.add(name)
            for old in list(self.layers.keys()):
                if old.startswith("extra") and old not in extra_used:
                    self.layers.pop(old, None)
                    changed = True

            if changed:
                self._write_state()

    def _write_state(self):
        self.rev += 1
        lines = [f"rev {self.rev}"]
        # draw order: music, captions, npc lanes, police on top
        order = ["music", "main"] + sorted(k for k in self.layers if k.startswith("npc")) + sorted(k for k in self.layers if k.startswith("extra")) + ["police", "policecap", "layouthint", "layoutguidev", "layoutguideh"]
        active_files = set()
        for name in order:
            L = self.layers.get(name)
            if not L:
                continue
            active_files.add(L["file"])
            lines.append(f"{name} {L['key']} {L['x']} {L['y']} {L['w']} {L['h']} {L['file']}")
        tmp = self.overlay_dir / "state.txt.tmp"
        dst = self.overlay_dir / "state.txt"
        tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
        os.replace(tmp, dst)
        self._last_state_write = time.monotonic()
        # prune stale PNGs (keep the newest few in case the plugin still holds one key)
        try:
            keep = active_files | {L["file"] for L in self.layers.values()}
            now = time.time()
            for f in self.overlay_dir.glob("*.png"):
                if f.name not in keep and now - f.stat().st_mtime > 4.0:
                    f.unlink(missing_ok=True)
        except Exception:
            pass

    # ---------- worker supervisor ----------
    def _worker_env(self) -> dict:
        env = os.environ.copy()
        env["PYTHONPATH"] = str(self.app_dir) + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
        env["PYTHONUTF8"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        env["GAMESUB_PROBE_STATE"] = str(self.mod_dir / "AudioProbe.state")
        env["GAMESUB_NPC_DIST"] = str(self.cfg.get("npc_dist", 8))
        env["GAMESUB_NPC_GROUPS"] = str(self.cfg.get("npc_groups", 3))
        env["GAMESUB_POLICE_SLIM"] = str(self.game_dir / "police" / "police-slim.pack")
        env["GAMESUB_PROBE_CATALOG"] = str(self.game_dir / "catalog.vsc")
        env["GAMESUB_PROBE_MAP"] = str(self.game_dir / "probe_map.sqlite")
        # Native probe mode also reads the focus file beside the queue/state.
        if "GAMESUB_FOCUS_STATE" not in env:
            env["GAMESUB_FOCUS_STATE"] = str(self.mod_dir / "native-focus.state")
        return env

    def _pump_stderr(self, proc: subprocess.Popen, tag: str):
        try:
            assert proc.stderr is not None
            for line in proc.stderr:
                line = line.rstrip("\n")
                if line:
                    self.log(f"worker[{tag}]: {line}")
        except Exception:
            pass

    def _run_worker_forever(self):
        if not (self.app_dir / "gamesub" / "__main__.py").is_file():
            self.log(f"FATAL: GameSub worker not found at {self.app_dir}")
            return
        py = sys.executable or "python3"
        cmd = [py, "-X", "utf8", "-u", "-m", "gamesub", "veyra-worker"]
        attempt = 0
        while not self.stop.is_set():
            attempt += 1
            try:
                self.log(f"starting worker: {' '.join(cmd)}")
                proc = subprocess.Popen(
                    cmd, cwd=str(self.app_dir), env=self._worker_env(),
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    text=True, encoding="utf-8", errors="replace", bufsize=1,
                )
                self.worker_proc = proc
                threading.Thread(target=self._pump_stderr, args=(proc, str(attempt)),
                                 daemon=True).start()
                assert proc.stdout is not None
                for line in proc.stdout:
                    if self.stop.is_set():
                        break
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        ev = json.loads(line)
                    except Exception:
                        self.warn_throttled("badjson", f"worker non-json line: {line[:200]!r}")
                        continue
                    try:
                        self.on_event(ev)
                    except Exception as exc:
                        self.log(f"event handling error ({ev.get('event')}): {exc}\n{traceback.format_exc()}")
                        self.dirty.set()
                try:
                    proc.wait(timeout=2)
                except Exception:
                    proc.kill()
                rc = proc.returncode
                self.worker_proc = None
                if self.stop.is_set():
                    break
                self.log(f"worker exited rc={rc}; restarting in 3s")
            except Exception as exc:
                self.log(f"worker launch failed: {exc}")
            # short backoff
            t0 = time.monotonic()
            while time.monotonic() - t0 < 3.0 and not self.stop.is_set():
                time.sleep(0.1)

    def _parent_alive(self) -> bool:
        if not self.parent_pid:
            return True
        try:
            os.kill(self.parent_pid, 0)
            # Also detect reparenting (plugin crashed) by checking /proc/<pid>/stat ppid? os.kill(0) still succeeds for zombie.
            st = Path(f"/proc/{self.parent_pid}/stat").read_text()
            state = st.rsplit(")", 1)[1].strip().split()[0]
            return state not in ("Z", "X")
        except Exception:
            return False

    def run(self):
        self.log(f"GtaSub Linux sidecar starting: mod_dir={self.mod_dir} cfg={self.cfg}")
        self.overlay_dir.mkdir(parents=True, exist_ok=True)
        applied = updater.apply_pending(self.mod_dir, self.log)
        if applied:
            self.push_toast(f"GtaSub 已更新到 {applied}，重启游戏后生效")
            self.current_version = applied
        # Start worker thread
        threading.Thread(target=self._run_worker_forever, daemon=True, name="worker-supervisor").start()
        threading.Thread(target=self._update_loop, daemon=True, name="updater").start()
        # Force an initial empty state (clears stale layers from a previous session).
        self._write_state()
        last_parent_check = time.monotonic()
        while not self.stop.is_set():
            # Wait up to 50ms or until dirty
            self.dirty.wait(0.05)
            self.dirty.clear()
            try:
                self._check_hotkey_queue()
                self._check_layout_mouse()
                self._flush_layout_save()
                self._check_update_trigger()
                self.publish()
            except Exception as exc:
                self.warn_throttled("publish", f"publish error: {exc}\n{traceback.format_exc()}")
            now = time.monotonic()
            if now - last_parent_check > 1.0:
                last_parent_check = now
                if not self._parent_alive():
                    self.log("parent process is gone; exiting")
                    break
        self.shutdown()

    def shutdown(self):
        self.stop.set()
        p = self.worker_proc
        if p is not None:
            try:
                if p.stdin:
                    p.stdin.close()
            except Exception:
                pass
            try:
                p.wait(timeout=1.5)
            except Exception:
                try:
                    p.terminate()
                    p.wait(timeout=1.5)
                except Exception:
                    try:
                        p.kill()
                    except Exception:
                        pass
        self.log("GtaSub Linux sidecar stopped")


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--mod-dir", required=True)
    ap.add_argument("--parent-pid", type=int, default=0)
    args = ap.parse_args(argv)
    mod_dir = Path(args.mod_dir)
    mod_dir.mkdir(parents=True, exist_ok=True)

    # Single instance per mod directory.
    lock_path = mod_dir / "sidecar.lock"
    lock_file = open(lock_path, "w")
    try:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print(f"another GtaSub sidecar is already running for {mod_dir}", file=sys.stderr)
        return 0

    sc = Sidecar(mod_dir, args.parent_pid or None)

    def _sig(_signo, _frame):
        sc.stop.set()
        sc.dirty.set()

    signal.signal(signal.SIGTERM, _sig)
    signal.signal(signal.SIGINT, _sig)
    try:
        sc.run()
    finally:
        try:
            lock_file.close()
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
