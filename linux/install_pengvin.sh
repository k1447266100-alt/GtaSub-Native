#!/usr/bin/env bash
# Install / copy GtaSub (PengVIn native Linux mod).
#
# Usage:
#   ./install.sh [mods_dir] [--skip-deps]
#   (repo) linux/install_pengvin.sh [mods_dir] [--skip-deps]
#
# If mods_dir is omitted, tries to read [title] mods from
# ~/.config/PengVIn/config.toml (or $XDG_CONFIG_HOME/PengVIn/config.toml).
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
SKIP_DEPS=0
MODS_ARG=""
for arg in "$@"; do
  case "$arg" in
    --skip-deps) SKIP_DEPS=1 ;;
    -h|--help) sed -n '2,10p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) MODS_ARG="$arg" ;;
  esac
done

# Standalone package (mod.toml beside this script) or repo checkout?
if [ -f "$HERE/mod.toml" ] && [ -f "$HERE/libgtasub.so" ]; then
  SRC="$HERE"
else
  SRC="${HERE}/../dist/GtaSub-PengVIn"
fi
if [ ! -f "$SRC/mod.toml" ] || [ ! -f "$SRC/libgtasub.so" ]; then
  echo "error: 找不到 GtaSub 包（$SRC 缺 mod.toml 或 libgtasub.so）。" >&2
  echo "请在解压后的 GtaSub 目录里运行 install.sh，或先执行 linux/build_linux.sh。" >&2
  exit 1
fi

deps_ok=1
missing_notes=""
if ! command -v python3 >/dev/null 2>&1; then
  deps_ok=0
  missing_notes+=$'  - 没有 python3（需要 Python 3.10+）\n'
fi
if command -v python3 >/dev/null 2>&1 && ! python3 -c 'import PIL' >/dev/null 2>&1; then
  deps_ok=0
  missing_notes+=$'  - 没有 Pillow（python3-pil / python-pillow / python3-pillow）\n'
fi
font_ok=0
for f in /usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc \
         /usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc \
         /usr/share/fonts/google-noto-cjk/NotoSansCJK-Regular.ttc \
         /usr/share/fonts/truetype/wqy/wqy-microhei.ttc; do
  [ -f "$f" ] && font_ok=1 && break
done
if [ "$font_ok" = 0 ] && command -v fc-match >/dev/null 2>&1; then
  ff="$(fc-match -f '%{file}' sans:lang=zh-cn 2>/dev/null || true)"
  [ -n "$ff" ] && [ -f "$ff" ] && font_ok=1
fi
if [ "$font_ok" = 0 ]; then
  deps_ok=0
  missing_notes+=$'  - 没有中文字体（fonts-noto-cjk / noto-fonts-cjk / google-noto-sans-cjk-fonts）\n'
fi

if [ "$deps_ok" = 0 ]; then
  echo "缺少运行依赖：" >&2
  printf '%s' "$missing_notes" >&2
  cat >&2 <<'TIP'
请按发行版安装：
  Debian / Ubuntu : sudo apt install python3-pil fonts-noto-cjk
  Arch            : sudo pacman -S python-pillow noto-fonts-cjk
  Fedora          : sudo dnf install python3-pillow google-noto-sans-cjk-fonts
装完再运行一次本脚本；确定不装也可以加 --skip-deps 跳过检查。
TIP
  if [ "$SKIP_DEPS" = 0 ]; then exit 1; fi
fi

find_mods_dir() {
  python3 - <<'PY' 2>/dev/null || true
import os, re
from pathlib import Path
cfg = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "PengVIn" / "config.toml"
if cfg.is_file():
    text = cfg.read_text(encoding="utf-8", errors="replace")
    section = ""
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("[") and s.endswith("]"):
            section = s[1:-1].strip()
            continue
        if section == "title":
            m = re.match(r'mods\s*=\s*"(.*)"', s)
            if m:
                print(os.path.expanduser(m.group(1)))
                raise SystemExit
            m = re.match(r"mods\s*=\s*'(.*)'", s)
            if m:
                print(os.path.expanduser(m.group(1)))
                raise SystemExit
PY
}

MODS="$MODS_ARG"
if [ -z "$MODS" ]; then
  MODS="$(find_mods_dir)"
fi
if [ -z "$MODS" ]; then
  echo "error: 没找到 PengVIn 的 mods 目录。" >&2
  echo "用法：$0 /path/to/PengVIn/mods" >&2
  echo "（mods 目录可以在 PengVIn Launcher → Mods 里看到/设置，或写在 ~/.config/PengVIn/config.toml 的 [title] mods = \"...\"）" >&2
  exit 1
fi
mkdir -p "$MODS"
DST="$MODS/GtaSub"
SRC_REAL="$(readlink -f "$SRC")"
DST_REAL="$(readlink -f "$DST" 2>/dev/null || echo "$DST")"
if [ "$SRC_REAL" = "$DST_REAL" ]; then
  echo "已经在安装目录：$DST"
else
  rm -rf "$DST"
  cp -a "$SRC" "$DST"
  echo "已安装到：$DST"
fi
rm -rf "$DST/.update" "$DST/overlay" 2>/dev/null || true
echo
echo "接下来："
echo "  1. 打开 PengVIn Launcher → Mods，找到 GtaSub 并启用（新 mod 默认关闭）"
echo "  2. 启动游戏；游戏内可在 暂停 → 设置 → PengVIn → Mods → GtaSub 调设置"
echo "  3. 日志：$DST/AudioProbe.log 和 $DST/linux-sidecar.log"
