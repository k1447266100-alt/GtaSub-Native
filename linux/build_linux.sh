#!/usr/bin/env bash
# Build the PengVIn native Linux package for GtaSub-Native.
# Usage: linux/build_linux.sh [output_dir]
#   default output: <repo>/dist/GtaSub-PengVIn
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$HERE/.." && pwd)"
OUT="${1:-$ROOT/dist/GtaSub-PengVIn}"
CXX="${CXX:-g++}"

if ! command -v "$CXX" >/dev/null 2>&1; then
  echo "error: C++ compiler not found ($CXX). Install g++ / build-essential." >&2
  exit 1
fi
if ! command -v python3 >/dev/null 2>&1; then
  echo "error: python3 not found." >&2
  exit 1
fi
if [ ! -d "$ROOT/gamesub" ]; then
  echo "error: $ROOT/gamesub not found (run from the GtaSub-Native repo)." >&2
  exit 1
fi
if [ ! -f "$ROOT/data/native.mode" ]; then
  echo "error: $ROOT/data/native.mode not found." >&2
  exit 1
fi

echo "[1/4] compiling libgtasub.so ..."
rm -rf "$OUT"
mkdir -p "$OUT/linux" "$OUT/GameSub/app/gamesub" "$OUT/GameSub/npc" "$OUT/GameSub/police" "$OUT/overlay"

"$CXX" -std=c++17 -shared -fPIC -O2 -Wno-format \
  -I"$ROOT/linux/pengvin-sdk" -I"$ROOT/audio-probe/linux" \
  "$ROOT/audio-probe/AudioProbe.vise.cpp" \
  -o "$OUT/libgtasub.so" -pthread -ldl

echo "[2/4] staging manifest, sidecar and renderer ..."
cp "$HERE/mod.toml" "$OUT/mod.toml"
cp "$HERE/gtasub.ini" "$OUT/gtasub.ini"
cp "$HERE/icon.svg" "$OUT/icon.svg"
cp "$HERE/README.md" "$OUT/README.md"
cp "$HERE/gtasub_linux.py" "$OUT/linux/gtasub_linux.py"
cp "$HERE/hud_render.py" "$OUT/linux/hud_render.py"
cp "$HERE/gtasub_update.py" "$OUT/linux/gtasub_update.py"
cp "$HERE/install_pengvin.sh" "$OUT/install.sh"
chmod +x "$OUT/install.sh"
cp "$HERE/gtasub.ini" "$OUT/linux/gtasub.ini.sample"
chmod +x "$OUT/linux/gtasub_linux.py"

echo "[3/4] staging GameSub worker + native data ..."
cp -a "$ROOT/gamesub/." "$OUT/GameSub/app/gamesub/"
find "$OUT/GameSub/app/gamesub" -type d -name '__pycache__' -prune -exec rm -rf {} +
find "$OUT/GameSub/app/gamesub" -type f -name '*.dll' -delete
find "$OUT/GameSub/app/gamesub" -type f -name '*.pyd' -delete
for f in catalog.vsc dispatch_index.bin gtasub_subs.pack.sqlite probe_map.sqlite radio_stations.json resources.json; do
  if [ -f "$ROOT/data/$f" ]; then cp "$ROOT/data/$f" "$OUT/GameSub/$f"; fi
done
cp "$ROOT/data/native.mode" "$OUT/GameSub/native.mode"
if [ -f "$ROOT/npc/speaker_keys.json" ]; then
  cp "$ROOT/npc/speaker_keys.json" "$OUT/GameSub/npc/speaker_keys.json"
fi
if [ -f "$ROOT/police/police-slim.pack" ]; then
  cp "$ROOT/police/police-slim.pack" "$OUT/GameSub/police/police-slim.pack"
fi
# Optional SQLite fallback files from the Windows pack layout, if present in the repo.
for rel in npc/subtitles.zh-Hans.sqlite police/2026.12.9-mile-zero/unified.subtitles.zh-Hans.sqlite; do
  if [ -f "$ROOT/$rel" ]; then
    mkdir -p "$(dirname "$OUT/GameSub/$rel")"
    cp "$ROOT/$rel" "$OUT/GameSub/$rel"
  fi
done

echo "[4/4] done: $OUT"
du -sh "$OUT"
find "$OUT" -maxdepth 2 -type f | sort
