# GtaSub 原生版 · Linux（PengVIn 原生 mod）

这是 **GtaSub-Native** 的 Linux 移植版，做成 **PengVIn 原生 mod**（不是 Wine/Proton 外挂版）。

## 支持的功能

- 对白 / 电台口播主字幕（中文译文 + 英文原文）
- 最多 3 条 NPC 路人字幕车道（沿用原生版 `npc_dist` / `npc_groups` 逻辑）
- 左侧警情卡（原生样式：400 逻辑像素宽、60% 深灰底、状态色描边、嫌犯/外貌/衣着/载具/位置/威胁/支援芯片/重大事件条）
- 警情卡下方最多 3 条警用频道窄字幕（原生样式：180–500 逻辑像素宽、频道色轨 + 身份徽标，旧的在上、新的在下）
- 警用副条（Windows 原生版 `extra0..2` 样式：屏幕中间上方约 18% 高度的纯文字描边字幕、无底板/徽章，最多叠 3 条，旧的在上、新的在下；说话人前缀着色）
- 右侧电台歌曲歌词（原生样式：23% 屏宽、无底板、绿色当前句 + 白色前后句 + 歌名/歌手）；已同步 Windows 1.6.9 歌词三套机制：
  - 固定歌词框：当前句按 `music_box_lines` 行高固定排版，长句按演唱进度自动翻页（每页不足 0.9 秒不翻），面板不随换句跳动；下句贴着实际内容底边排
  - 英文长句：先等比缩字号（最低 70%），仍放不下时单行横向滚动（滚动条带裁剪，速度 44 逻辑px/s，26 逻辑px 回卷间距），关掉滚动则省略号截断
  - 弧形滚轮：上下句按 `music_arc` 纵向压扁（cos 弧角），换句时 300ms smootherstep 竖向滚轮动画（旧当前句升为上句、新当前句从下句位置转上来、上上句上滑淡出）
- 左右对齐（对齐 Windows 原生版 `sub_side` / `npc_side` / `en_side` / `music_side` / `police_extra_side`）：
  - 电台主字幕贴左 / 居中 / 贴右：82% 屏宽固定窗口按屏幕左/中/右摆，文字在窗口内按 32 逻辑 px 边距对齐（按可见墨迹边沿算，中文标点尾部留白不会把对齐拉偏）
  - NPC 路人字幕独立选择左 / 居中 / 右；英文行可用 `en_side` 单独指定跟随 / 左 / 居中 / 右
  - 歌词面板左 / 居中 / 右：贴左边左对齐、居中时面板摆正中且字贴块内左边、贴右边右对齐；左/右模式带对应侧的边缘渐暗遮罩，居中不铺遮罩
  - 警用副条只改框内文字对齐，窗口本身固定居中不跟着字数或对齐方式跳
- 复用现有 `gamesub/veyra_worker.py` 原生探针（读 `AudioProbe.state` / `AudioProbe.speech`，跑 `probe_music`、`probe_radio`、`probe_speech`、`police_metadata`、`police_slim`），没有重写识别/元数据库逻辑

## 运行要求

- Linux x86-64（Steam Deck / 桌面发行版均可）
- **PengVIn**（原生 Linux 运行器）及其 mod API：需要 `pengvin-mod` ABI 1.9（2026-12 的 unstable 版本）
- `python3`（≥ 3.10）和 **Pillow**（`python3-pil`）
- 中文字体：`fonts-noto-cjk`（推荐），或任何系统 CJK 字体（文泉驿、AR PL、`fc-match` 能找到的字体）
- 运行器本身和游戏文件按 PengVIn 官方说明准备

**为什么需要 Pillow 渲染？** PengVIn 自带的 overlay 字体（Inter）只有拉丁字形，直接画中文会变成 `?` / 空格。所以这里由 Python sidecar 用 Pillow + CJK 字体把字幕、警情卡、歌词画成透明 PNG，C++ 插件再通过 PengVIn 的 `image_load_memory` / `image_draw_memory` 上传并绘制。

```bash
# Debian / Ubuntu
sudo apt install python3-pil fonts-noto-cjk
# Arch
sudo pacman -S python-pillow noto-fonts-cjk
# Fedora
sudo dnf install python3-pillow google-noto-sans-cjk-fonts
```

## 安装

### 普通用户（使用发布压缩包）

1. 装依赖（Debian / Ubuntu 示例）：

   ```bash
   sudo apt install python3-pil fonts-noto-cjk
   ```

   Arch：`sudo pacman -S python-pillow noto-fonts-cjk`；Fedora：`sudo dnf install python3-pillow google-noto-sans-cjk-fonts`。

2. 解压压缩包得到 `GtaSub/`，然后运行包里的安装脚本（会自动读取 PengVIn 配置里的 mods 目录，并检查依赖）：

   ```bash
   tar -xzf GtaSub-PengVIn-1.6.9-linux-x64.tar.gz
   ./GtaSub/install.sh                     # 自动找 mods 目录
   # 或手动指定：
   ./GtaSub/install.sh /path/to/PengVIn/mods
   ```

   也可以手动把整个 `GtaSub/` 文件夹复制到 PengVIn 的 mods 目录。mods 目录位置在
   `~/.config/PengVIn/config.toml` 的 `[title] mods = "..."`，也可以在 Launcher → **Mods** 里设置。

3. 打开 PengVIn Launcher → **Mods**，找到 **GtaSub** 并启用（新发现的 mod 默认是关的），然后启动游戏。
4. 进游戏后，插件会自动拉起 sidecar 与 worker；首次启动会等探测到游戏镜像、安装 speech/lookup hook，然后开始输出字幕。
5. 进游戏后可随时在 **暂停 → 设置 → PengVIn → Mods → GtaSub** 里改设置，不用重启、也不用编辑文件。

目录结构应为：

```text
<mods>/GtaSub/
├── mod.toml
├── libgtasub.so
├── gtasub.ini
├── install.sh            # 安装脚本
├── linux/
│   ├── gtasub_linux.py
│   ├── hud_render.py
│   └── gtasub_update.py  # 自动更新
├── overlay/            # 运行时自动生成：state.txt + PNG 图层
└── GameSub/
    ├── app/gamesub/    # Python worker（原仓库 gamesub/）
    ├── native.mode
    ├── catalog.vsc
    ├── gtasub_subs.pack.sqlite
    ├── probe_map.sqlite
    ├── police/police-slim.pack
    └── npc/speaker_keys.json
```

### 开发者（从源码构建）

```bash
cd GtaSub-Native
./linux/build_linux.sh            # 输出 dist/GtaSub-PengVIn/
```

> 想先不显示 HUD 只看探针日志：把 `gtasub.ini` 的 `show_captions=0` / `show_police=0` / `show_music=0`（或设环境变量 `GTASUB_LINUX_NO_HUD=1`）。sidecar 改配置后自动重载。

## 游戏内快捷键

和 Windows 原生 HUD 保持相同的默认组合键（由 PengVIn `on_key` / `on_mouse` 回调接收）：
- `Shift+F5`：布局模式。所有车道铺样例并画虚线框；左键拖动位置，滚轮缩放（每次 5%），右键按住上下拖动缩放，双击复位该车道，`Ctrl+Z` 撤销。按 Windows 原生版逻辑：靠近屏幕左右/上下中线时出现 1px 蓝线，在线上停满 1 秒变 3px 绿线并吸附到中心，离开阈值自动取消；拖动时靠近其它车道的上下边会立即磁吸（不留线），左右边沿按左对左、右对右对齐。松手时若贴住邻居上下边，只记录上下依附（`below` / `above`，横向保留你拖到的位置），目标车道移动或缩放时跟着走，拖离或复位则取消依附。位置/缩放/依附实时写入 `gtasub.ini` 的 `free_<车道>_x/y`、`zoom_<车道>`、`attach_<车道>`，退出后正常 HUD 也沿用；底部有操作提示条。
- `Shift+F6`：演示模式，同时铺出主字幕、两条路人车道、警情卡 + 3 条警用窄字幕、屏幕中间上方 3 条警用副条、右侧歌词。
- `Shift+F7`：字幕总开关（主字幕 + 路人 + 警情卡/窄字幕）。
- `Shift+F9`：歌词开关。
- `Shift+F11`：歌词英文原句开关。

## 配置

推荐直接使用游戏内 **暂停 → 设置 → PengVIn → Mods → GtaSub** 面板（PengVIn 会持久化到 `.pengvin/config/<mod>.toml`，插件自动同步写回 `gtasub.ini`，sidecar 自动重载，无需重启）。也可以继续手改 `gtasub.ini`，启动时会作为默认值被面板读取。

| 键 | 默认 | 说明 |
| --- | --- | --- |
| `show_captions` | `1` | 底部对白/电台主字幕 + NPC 车道 |
| `show_police` | `1` | 警情卡 + 警用频道窄字幕 + 警用副条 |
| `police_extra` | `1` | 屏幕中间上方最多 3 条纯文字警用副条（Windows 原生版 `extra0..2`，默认开） |
| `show_music` | `1` | 电台歌词 |
| `music_en` | `1` | 歌词当前句下方显示英文原句（`Shift+F11`） |
| `music_fixed_box` | `1` | 固定歌词框：当前句按固定行数框排版，长句自动分页，不随换句上下跳 |
| `music_box_lines` | `3` | 固定框显示当前句的行数（1~3） |
| `music_en_scroll` | `1` | 英文长句滚动；`0` = 缩到 70% 仍放不下时截断加省略号 |
| `music_arc` | `30` | 弧形歌词强度 0~100；`0` = 上下句不压扁、也不播换句滚轮动画 |
| `music_side` | `right` | 歌词面板对齐：`left` / `center`（面板居中、字贴块内左边）/ `right` |
| `sub_side` | `center` | 电台/主字幕对齐：`left` / `center` / `right`（82% 屏宽窗口贴屏幕对应一侧，文字距边 32 逻辑 px） |
| `npc_side` | `center` | 路人字幕对齐：`left` / `center` / `right`（和电台独立） |
| `en_side` | `follow` | 路人车道英文行对齐：`follow`（跟随中文）/ `left` / `center` / `right`；主字幕英文行跟随 `sub_side` |
| `police_extra_side` | `center` | 警用副条框内文字对齐：`left` / `center` / `right`（窗口始终居中） |
| `free_<车道>_x` / `free_<车道>_y` | 默认 | 布局模式保存的车道左上角（3840×2160 画布坐标；车道：`main` `npc0` `npc1` `extra0` `extra1` `extra2` `police` `policecap` `music`） |
| `zoom_<车道>` | `100` | 布局模式保存的车道缩放百分比（25–300） |
| `attach_<车道>` | 无 | 布局模式松手依附保存的上下关系：`<目标车道>:<below/above>` |
| `hud_scale` | `1.0` | HUD 整体缩放（0.5 ~ 2.0） |
| `npc_dist` | `8` | 路人字幕最大接收距离（米），送进 `GAMESUB_NPC_DIST` |
| `npc_groups` | `3` | 同时最多几组路人字幕，送进 `GAMESUB_NPC_GROUPS` |
| `police_max_captions` | `3` | 警情卡下方最多几条警用频道窄字幕（0~3） |
| `police_cap_split` | `0` | 字幕与卡片分离：1 = 警用窄字幕拆成独立图层，不再贴在卡片下方 |
| `police_cap_x` / `police_cap_y` | `64` / `1642` | 分离后窄字幕在 3840×2160 画布上的位置（默认对应原生左边距 32px、76% 屏高） |
| `auto_update` | `0` | 自动检查更新（启动时 + 每 6 小时）；下载后下次启动自动替换 |
| `update_url` | `https://gallery.439999.asia/gtasub/native/linux/latest.json` | 更新清单地址 |

设置面板里还有一个 **检查更新** 按钮，不需要改文件；点击后结果会以游戏内 toast 提示，同时写进 `linux-sidecar.log`。

## 自动更新

更新清单 `latest.json` 与 Windows 原生版同格式：

```json
{
  "version": "1.6.10",
  "notes": "更新说明",
  "url": "https://.../GtaSub-PengVIn-1.6.10-linux-x64.tar.gz",
  "sha256": "可选的 sha256 十六进制",
  "size": 123456789
}
```

流程：侧载体（sidecar）下载压缩包 → 校验 size / sha256 → 解压到 `<mod_dir>/.update/staged/` → 写 `.update/pending.json`；下次游戏启动、sidecar 启动时自动把新文件覆盖进 mod 目录（保留用户 `gtasub.ini`、日志和 overlay），然后提示「重启游戏后生效」。更新 `.so` 要下次启动才加载。

字体默认找 Noto Sans CJK SC（`/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc`，粗体用 Bold）；找不到会用 fontconfig 的 `sans:lang=zh-cn`。

## 运行时文件（都在 mod 目录下）

- `AudioProbe.log`：探针日志（模式匹配、hook 安装、native 轮询状态、警情变化）
- `AudioProbe.state` / `AudioProbe.speech` / `AudioProbe.aim`：与 Windows 版同格式，Python worker 直接读
- `linux-sidecar.log`：sidecar 与 worker stderr（排查不了先看这个）
- `overlay/state.txt`：当前图层清单（`rev` + 每层 `name key x y w h file`）
- `overlay/*.png`：sidecar 渲染出来的字幕/卡片/歌词图层

## 与 Windows 原生版的对应关系

| Windows 原生版 | Linux 版 |
| --- | --- |
| `GtaSub.asi`（ViceHook / VISE 双加载器） | `libgtasub.so`（PengVIn `pengvin_mod_entry` + `install_detour`） |
| `AudioProbe.vise.cpp` 直接挂 speech/lookup hook | 同一份源码，`#ifdef __linux__` 走 PengVIn `install_detour`；失败时回退内核 inline patch |
| ViceHook/VISE `invoke_native` | PengVIn `host->natives.invoke`（只在脚本线程） |
| `GtaSubNative.exe` 读 worker NDJSON 并 Direct2D/GDI 绘制 HUD | `linux/gtasub_linux.py` 读 worker NDJSON，`hud_render.py`（Pillow）渲染 PNG 图层 |
| WinForms 设置面板 / 托盘 | PengVIn 内置 `暂停 → 设置 → PengVIn → Mods → GtaSub` 面板（不做托盘，Steam Deck 游戏模式也能用） |
| 自动更新（`latest.json`） | `linux/gtasub_update.py`（同清单格式，sidecar 下载 + 下次启动替换）+ 面板「检查更新」 |
| 字幕与卡片分离 | `police_cap_split` 开关把警用窄字幕拆成独立 `policecap` 图层，位置用 `police_cap_x/y` 调（Linux 无鼠标拖动） |
| `native/GtaSubNative.cs` / `ui/README.md` 的视觉 | `hud_render.py` 按 Windows 原生 HUD 还原（无底板白字黑边字幕、左侧半透明小警情卡、180–500px 频道字幕牌、右侧无底板歌词） |
| `AudioProbe.state` 同目录解析 | `GAMESUB_PROBE_STATE=<mod_dir>/AudioProbe.state` 显式传给 worker |

## 已知限制 / 还没在实机验证的部分

- 云主机环境没有 GTA VI 和 GPU，**这套 Linux 端口只做了离线构建 + mock host 验证**（伪造 `title_base`、hook 目标、speech 对象、native 返回值和 PengVIn 设置面板回调），还没在真实 PengVIn + 游戏里跑过。
- 目标镜像的绝对 RVA（speech `0x051dc3c0`、lookup `0x04fffb00`）按理与 Windows 版使用同一 `1.0.2.1` 标题镜像，但 PengVIn 的内存映射/重定位是否完全一致需要实机确认。进入游戏后先看 `AudioProbe.log` 里的 `pattern speech/lookup ... OK` 与 `hook installed=1`。
- Linux 版没有系统托盘（GNOME 需扩展、Steam Deck 游戏模式无托盘），设置统一放在 PengVIn 内置 Mods 面板；分离模式用 X/Y 坐标设置代替鼠标拖动。
- 自动更新默认关闭，等 Linux 版 `latest.json` 上线后可在面板打开「自动检查更新」；`update_url` 可在 `gtasub.ini` 改成自建地址。
- 当前只支持原生 Linux（PengVIn）；VISE Linux 没有 Vulkan overlay、也没有 `register_hook`，无法直接承载这套插件。
- 声音仍由游戏/运行器输出；本 mod 不修改音频，只读探针 state 与 hook 事件。

## 开发 / 离线测试

```bash
# 编译 .so
g++ -std=c++17 -shared -fPIC -O2 -Wno-format \
  -I linux/pengvin-sdk -I audio-probe/linux \
  audio-probe/AudioProbe.vise.cpp -o libgtasub.so -pthread -ldl

# 用 mock PengVIn host 跑一遍：入口、脚本线程、native 轮询、speech/lookup hook、overlay 上传
g++ -std=c++17 -O2 -I linux/pengvin-sdk linux/tests/mock_host.cpp -o mock_host -ldl
./mock_host ./libgtasub.so /tmp/modtest
```

`linux/tests/` 还包含 HUD 渲染自测脚本（`test_hud.py`、`test_layout.py`、`test_layout_snap.py`、`test_music169.py`），不用游戏就能把样例字幕/警情/歌词画成 PNG 检查版式；`test_music169.py` 覆盖 1.6.9 歌词固定框分页、英文滚动、弧形压扁和 300ms 换句动画。
