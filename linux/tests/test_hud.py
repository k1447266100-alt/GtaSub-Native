#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Offline HUD smoke test: feeds sample NDJSON events into the sidecar model,
renders layers, checks the overlay manifest and writes preview PNGs."""
import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
LINUX = HERE.parent
sys.path.insert(0, str(LINUX))
from PIL import Image
import gtasub_linux as scmod
from hud_render import NPC_TAG_PALETTE


def make_sidecar(tmp: Path):
    (tmp / "overlay").mkdir(parents=True, exist_ok=True)
    (tmp / "GameSub" / "app" / "gamesub").mkdir(parents=True, exist_ok=True)
    s = scmod.Sidecar(tmp, parent_pid=None)
    s.log = lambda msg: print("LOG:", msg)
    return s


def main():
    tmp = Path(tempfile.mkdtemp(prefix="gtasub_hud_test_"))
    s = make_sidecar(tmp)
    now_us = time.perf_counter_ns() // 1000
    # --- events ---
    # Top-level caption is the main radio/dispatch lane; NPC lanes arrive through channels
    # (the same shape the worker sends in game). This keeps the normal preview showing the
    # 电台主字幕 lane together with the NPC lanes instead of making the main lane an NPC line.
    s.on_event({"event": "caption", "reason": "update", "source_kind": "radio",
                "source": "All units, suspect vehicle heading east on Mirror Park Boulevard.",
                "translation": "各单位注意，嫌犯车辆正沿镜园大道向东行驶。",
                "speaker_role": "", "speaker": "", "audio_id": "radio_main", "cue_start_seconds": 0.0,
                "valid_until_us": now_us + 10_000_000, "presentation_id": "radio_main:0.0",
                "channels": [
                    {"channel": "npc", "source_kind": "npc", "npc_slot": 0, "source_text": "Hey! Watch where you're going, pal!",
                     "translated_text": "嘿！看着点路，伙计！", "presentation_id": "npc_a:1.0", "valid_until_us": now_us + 10_000_000},
                    {"channel": "npc", "source_kind": "npc", "npc_slot": 1, "source_text": "Did you see that car?",
                     "translated_text": "你看见那辆车了吗？", "presentation_id": "npc_b:2.0", "valid_until_us": now_us + 10_000_000},
                    {"channel": "police", "source_kind": "police", "speaker_role": "dispatcher", "audio_id": "pol_1", "cue_start_seconds": 0.0,
                     "source_text": "All units, suspect vehicle heading east on Mirror Park Boulevard.",
                     "translated_text": "各单位注意，嫌犯车辆正沿镜园大道向东行驶。", "presentation_id": "pol_1:0.0", "valid_until_us": now_us + 10_000_000},
                    {"channel": "police", "source_kind": "police", "speaker_role": "officer", "audio_id": "pol_2", "cue_start_seconds": 1.0,
                     "source_text": "Unit 12, copy, we have visual on the vehicle.",
                     "translated_text": "12号单位收到，我们已目视到该车辆。", "presentation_id": "pol_2:1.0", "valid_until_us": now_us + 10_000_000},
                    {"channel": "police", "source_kind": "police", "speaker_role": "air", "audio_id": "pol_3", "cue_start_seconds": 2.0,
                     "source_text": "Air One over the scene, suspect is on foot near the lake.",
                     "translated_text": "空中一号已到现场上空，嫌犯正徒步靠近湖边。", "presentation_id": "pol_3:2.0", "valid_until_us": now_us + 10_000_000},
                ]})
    status = {
        "wantedPhase": {"state": "heat", "updatedAt": 100.0},
        "wantedStyle": {"state": "heat_known", "traitsKnown": True, "updatedAt": 100.0},
        "suspects": {"state": "identified", "label": "白人女性", "identified": True, "updatedAt": 101.0},
        "appearances": [
            {"subjectId": "s1", "name": "白人女性", "identityConfirmed": False,
             "description": "白人女性，约30岁，金色长发，偏瘦，穿蓝色牛仔夹克", "marking": "左臂纹身", "updatedAt": 102.0},
            {"subjectId": "s2", "name": "白人男性", "identityConfirmed": False,
             "description": "白人男性，戴黑色棒球帽和墨镜，中等身材", "marking": "", "updatedAt": 103.0},
        ],
        "clothing": [
            {"subjectId": "s1", "parts": {"top": {"description": "蓝色牛仔夹克"}, "bottom": {"description": "黑色长裤"}, "headgear": {"description": "灰色针织帽"}}},
            {"subjectId": "s2", "parts": {"top": {"description": "黑色连帽衫"}, "fullBody": {"description": "深色运动套装"}}},
        ],
        "mobility": {"mode": "foot", "description": "嫌犯已下车徒步逃离", "updatedAt": 104.0},
        "location": {"place": "镜园大道与湖滨路交叉口", "direction": "向东", "updatedAt": 105.0},
        "visual": {"state": "lost", "detail": "最后出现在湖边步道", "updatedAt": 106.0},
        "search": {"state": "active", "updatedAt": 106.0},
        "threat": {"label": "持械 · 危险", "certainty": "confirmed", "updatedAt": 107.0},
        "deployments": [
            {"unit": "swat", "stage": "enroute", "label": "SWAT 特警队", "assetId": "x", "updatedAt": 108.0},
            {"unit": "air", "stage": "on_scene", "label": "空中支援", "assetId": "y", "updatedAt": 109.0},
            {"unit": "k9", "stage": "dispatched", "label": "警犬单位", "assetId": "z", "updatedAt": 110.0},
        ],
        "majorEvent": {"kind": "support", "label": "SWAT 特警队正在赶来", "updatedAt": 111.0},
        "lastReport": {"asset_id": "pol_pack", "confirmed": True, "updatedAt": 111.0},
    }
    s.on_event({"event": "police", "status": status, "reason": "update"})
    music = {
        "title": "Midnight City", "artist": "M83", "instrumental": False, "audio_id": "abcd",
        "current_index": 12, "position_seconds": 120.0,
        "native_own": True, "native_audible": True,
        "cues": [
            {"index": 11, "start_seconds": 110.0, "end_seconds": 118.0, "original": "Waiting for a ride in the dark", "translation": "在黑暗中等待搭车"},
            {"index": 12, "start_seconds": 118.0, "end_seconds": 126.0, "original": "The night city grows, look and see her eyes", "translation": "夜色渐深，看着她的眼睛"},
            {"index": 13, "start_seconds": 126.0, "end_seconds": 134.0, "original": "Live forever inside my mind", "translation": "永远活在我的脑海里"},
        ],
        "valid_until_us": now_us + 30_000_000,
    }
    s.on_event({"event": "music", "music": music})
    s.publish()
    state_txt = (tmp / "overlay" / "state.txt").read_text(encoding="utf-8")
    print("STATE.TXT:\n" + state_txt)
    layers = []
    for line in state_txt.splitlines()[1:]:
        name, key, x, y, w, h, fname = line.split()
        img = Image.open(tmp / "overlay" / fname).convert("RGBA")
        assert img.size == (int(w), int(h)), (img.size, (w, h))
        layers.append((name, img, int(x), int(y)))
    assert any(l[0] == "main" for l in layers), "main caption missing"
    assert any(l[0] == "police" for l in layers), "police layer missing"
    assert any(l[0] == "music" for l in layers), "music layer missing"
    assert any(l[0] == "npc0" for l in layers), "npc lane missing"
    by_name = {l[0]: l for l in layers}
    # police extra lanes (Windows extra0..2): plain text, center x, first line centered at 18% height,
    # older above newer
    for i in range(3):
        assert f"extra{i}" in by_name, f"police extra lane extra{i} missing"
        ex = by_name[f"extra{i}"]
        assert ex[1].getpixel((0, 0))[3] == 0, "extra lane should be text-only (no dark box)"
        if i == 0:
            assert abs((ex[3] + ex[1].height / 2.0) - 2160 * 0.18) <= 1, (ex[3], ex[1].height)
        else:
            prev = by_name[f"extra{i-1}"]
            assert ex[3] == prev[3] + prev[1].height + 6, (i, ex[3], prev[3], prev[1].height)
        assert abs((ex[2] + ex[1].width / 2.0) - 1920) <= 3, f"extra{i} not centered: x={ex[2]} w={ex[1].width}"
    # native look checks: caption has no background plate (transparent corner), police plate is
    # the compact 400-logical-px card (<=800px at 4K) on the left, lyrics sit on the right.
    main_img, main_x, main_y = by_name["main"][1], by_name["main"][2], by_name["main"][3]
    assert main_img.getpixel((0, 0))[3] == 0, "main caption should be text-only (no dark box)"
    assert 1600 <= main_y <= 1850, f"main caption y={main_y} not in bottom safe band"
    assert 40 <= by_name["police"][2] <= 200, f"police layer x={by_name['police'][2]} should be left side"
    assert by_name["police"][1].width <= 1010, f"police layer too wide: {by_name['police'][1].width}"
    music_x = by_name["music"][2]
    assert music_x >= 2800, f"music should anchor right, x={music_x}"
    assert by_name["police"][1].getpixel((40, 40))[3] > 0, "police card body missing"
    # deployments become native support chips once the case is no longer in 区域警戒
    pursuit_status = dict(status)
    pursuit_status["wantedPhase"] = {"state": "pursuit", "updatedAt": 100.0}
    pursuit_status["wantedStyle"] = {"state": "pursuit", "updatedAt": 100.0}
    chips = s.renderer._support_chips(pursuit_status)
    assert len(chips) == 3, chips
    assert any("已到场" in c[1] and c[2] for c in chips), chips
    assert any("在途" in c[1] for c in chips), chips
    # composite preview on a game-like dark gradient background
    bg = Image.new("RGBA", (3840, 2160), (40, 52, 68, 255))
    for name, img, x, y in layers:
        bg.alpha_composite(img, (max(0, x), max(0, y)))
    out = HERE / "preview_hud.png"
    bg.resize((1920, 1080), Image.LANCZOS).save(out)
    print("WROTE", out)
    # split mode preview: police narrow captions become an independent layer
    (tmp / "gtasub.ini").write_text("police_cap_split=1\npolice_cap_x=64\npolice_cap_y=1642\n", encoding="utf-8")
    s.publish()
    st_split = (tmp / "overlay" / "state.txt").read_text(encoding="utf-8")
    print("SPLIT STATE:\n" + st_split)
    split_layers = []
    for line in st_split.splitlines()[1:]:
        name, key, x, y, w, h, fname = line.split()
        img = Image.open(tmp / "overlay" / fname).convert("RGBA")
        split_layers.append((name, img, int(x), int(y)))
    assert any(l[0] == "policecap" for l in split_layers), "policecap layer missing in split mode"
    bg2 = Image.new("RGBA", (3840, 2160), (40, 52, 68, 255))
    for name, img, x, y in split_layers:
        bg2.alpha_composite(img, (max(0, x), max(0, y)))
    out2 = HERE / "preview_hud_split.png"
    bg2.resize((1920, 1080), Image.LANCZOS).save(out2)
    print("WROTE", out2)
    # back to combined mode for the clear test
    (tmp / "gtasub.ini").write_text("police_cap_split=0\n", encoding="utf-8")
    s.publish()
    # Shift+F6 demo: all lanes appear at once, including both NPC lanes
    with open(tmp / "hotkey.queue", "a", encoding="utf-8") as f:
        f.write("demo\n")
    s._check_hotkey_queue()
    s.publish()
    st_demo = (tmp / "overlay" / "state.txt").read_text(encoding="utf-8")
    demo_names = [line.split()[0] for line in st_demo.splitlines()[1:]]
    assert "main" in demo_names and "npc1" in demo_names and "police" in demo_names and "music" in demo_names, demo_names
    assert all(f"extra{i}" in demo_names for i in range(3)), demo_names
    # Shift+F6 demo preview (with all 3 police extra lanes) + close-up of the upper-center extras
    demo_layers = []
    for line in st_demo.splitlines()[1:]:
        name, key, x, y, w, h, fname = line.split()
        img = Image.open(tmp / "overlay" / fname).convert("RGBA")
        demo_layers.append((name, img, int(x), int(y)))
    bg_demo = Image.new("RGBA", (3840, 2160), (40, 52, 68, 255))
    for name, img, x, y in demo_layers:
        bg_demo.alpha_composite(img, (max(0, x), max(0, y)))
    out_demo = HERE / "preview_demo_f6.png"
    bg_demo.resize((1920, 1080), Image.LANCZOS).save(out_demo)
    crop = bg_demo.crop((1000, 250, 2840, 830)).resize((1380, 435), Image.LANCZOS)
    crop.save(HERE / "preview_demo_extra.png")
    print("WROTE", out_demo, "and preview_demo_extra.png")
    # toggle demo off again -> normal state restored
    with open(tmp / "hotkey.queue", "a", encoding="utf-8") as f:
        f.write("demo\n")
    s._check_hotkey_queue()
    s.publish()
    assert not s.demo_mode
    # NPC group tag colors: same dialog group keeps one color, a new group picks a different palette color
    r_npc = scmod.HudRenderer(tmp, dict(s.cfg), logger=lambda *_: None)
    _, c1 = r_npc._speaker_tag({"source_kind": "npc", "npc_slot": 0, "npc_group": "g1"})
    _, c1b = r_npc._speaker_tag({"source_kind": "npc", "npc_slot": 1, "npc_group": "g1"})
    _, c2 = r_npc._speaker_tag({"source_kind": "npc", "npc_slot": 1, "npc_group": "g2"})
    _, c1c = r_npc._speaker_tag({"source_kind": "npc", "npc_slot": 0, "npc_group": "g1"})
    assert c1 == c1b == c1c, (c1, c1b, c1c)
    assert c2 != c1, (c1, c2)
    assert c1 in NPC_TAG_PALETTE and c2 in NPC_TAG_PALETTE
    _, v1 = r_npc._speaker_tag({"source_kind": "npc", "npc_slot": 0, "voice": "voice_x"})
    _, v2 = r_npc._speaker_tag({"source_kind": "npc", "npc_slot": 0, "voice": "voice_x"})
    assert v1 == v2 and v1 in NPC_TAG_PALETTE
    # Shift+F11 style option: hiding the English lyric line shrinks the music layer
    r_en = s.renderer.render_music(music)
    s.cfg["music_en"] = 0
    r_no_en = scmod.HudRenderer(tmp, s.cfg, logger=lambda *_: None).render_music(music)
    assert r_en is not None and r_no_en is not None
    assert r_no_en[0].height < r_en[0].height, (r_no_en[0].size, r_en[0].size)
    s.cfg["music_en"] = 1
    # test clearing
    s.on_event({"event": "caption", "reason": "lost"})
    s.on_event({"event": "police", "status": {}})
    s.on_event({"event": "music", "music": None})
    s.publish()
    st2 = (tmp / "overlay" / "state.txt").read_text()
    print("AFTER CLEAR:\n" + st2)
    assert len(st2.strip().splitlines()) == 1, "layers not cleared"
    shutil.rmtree(tmp, ignore_errors=True)
    print("OK")


if __name__ == "__main__":
    main()
