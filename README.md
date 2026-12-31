# GtaSub-Native

GtaSub 原生版独立仓库：原生 HUD（C#）、游戏内音频探针（C++）以及 VODKA 侧字幕/电台处理引擎（Python）。

外挂版不放在本仓库。

## 目录

- `native/`：Windows 原生 HUD 源码与构建脚本（`GtaSubNative.cs`、`UiTabsNative.cs`、`GtaSubUpdate.cs`、`uiexp/`）。
- `audio-probe/`：AudioProbe 源码、头文件与编译脚本；实际部署的 `GtaSub.asi` 由 `AudioProbe.vise.cpp` 编译。
- `linux/`：Linux / PengVIn 原生 mod 版（`libgtasub.so`、Pillow sidecar、HUD 渲染、安装脚本与测试）。
- `audio-probe/linux/`：PengVIn 版设置面板与宿主兼容层。
- `gamesub/`：原生版 worker 与探针解析逻辑（`veyra_worker.py`、`probe_radio.py`、`probe_speech.py` 等）及运行时 DLL。
- `pack/`：构建原生字幕包/警用包的脚本和 manifest。
- `data/`：原生版所需数据（字幕包、电台目录、歌曲库、探针映射、电台信息等）。
- `police/`、`npc/`、`ui/`：警用包、说话人键表和界面文件。
- `runtime/`：便携 Python 运行时。
- `bin/`：现成可用的 `GtaSub.asi` 和 `GtaSubNative.exe`。
- `docs/`：原生版说明文档。

## 构建

HUD：

```powershell
powershell -ExecutionPolicy Bypass -File native\build-native.ps1
```

实际部署的 `GtaSub.asi`：

```bat
audio-probe\build-gtasub-asi.bat
```

Python 侧代码不需要编译，部署到 `VODKA\mods\GtaSub\GameSub\app\gamesub` 后由 worker 加载。

## 版本与自动更新

原生版版本号独立于外挂版，只维护两处源码：

- `native\GtaSubNative.cs` 的 `Program.Ver` / `Program.Rev`
- `audio-probe\AudioProbe.vise.cpp` 的 `kVisePluginVersion`

发版流程：

1. 改上面两处版本号，重建 HUD（`native\build-native.ps1 -Out bin\GtaSubNative.exe`）和 ASI（运行 `audio-probe\build-gtasub-asi.bat` 后把 `dist\GtaSub.asi` 复制到 `bin\GtaSub.asi`）。
2. 打完整包：`E:\xl\GtaSub\tools\pack_editions.ps1 -Edition native`。原生清单 `pack\pack_manifest_native.json` 的 `version_src` 会自动读取原生源码版本，不再跟随外挂版版本号。
3. 生成原生版更新 feed：`E:\xl\GtaSub\tools\make-update-native.ps1 -Notes "..."`，产物在 `dist\update_native_<版本>\`；确认改为正式发布后加 `-Deploy` 部署到 `E:\QQBot\gallery\gtasub\native\`，客户端默认地址为 `https://gallery.439999.asia/gtasub/native/latest.json`。

自动更新只会替换 `GtaSubNative.exe`；安装器、`GtaSub.asi`、GameSub 脚本和字幕库有变化时，完整包仍需从网盘 / 夸克下载覆盖安装。

## 直接部署

仓库里已经带了运行所需的全部数据、运行时和二进制文件。把 `bin\GtaSub.asi` 放到 `VODKA\mods\`（VISE 则放到运行器 exe 旁的 `plugins\`，例如 `VODKA\plugins\` 或 `Larp\bin\plugins\`），再把本仓库里的 `gamesub`、`data`、`police`、`npc`、`ui`、`runtime` 和 `bin\GtaSubNative.exe` 按原目录结构放进 `VODKA\mods\GtaSub\GameSub\`（VISE 放到运行器目录的 `GtaSub\GameSub\`，例如 `VODKA\GtaSub\GameSub\` 或 `Larp\bin\GtaSub\GameSub\`，ASI 会自动拉起 exe 并定位 `AudioProbe.state`，不需要设环境变量）即可（`data` 内容对应 `GameSub` 根目录文件）。`GameSub\native.mode` 必须保留，worker 靠它进入原生探针模式。发布包根目录带 `安装.exe` / `install.ps1`：双击 `安装.exe` 会打开图形界面（无命令行窗口），普通用户只需选一次启动器文件夹，安装器会按运行器实际加载方式（VISE `plugins` 或原生 mods / ViceHook）自动选择安装目录，支持 VODKA、LarpCity / LARP、VIctory、Darner、Tequila（龙舌兰）及带 `mods` 目录的其他启动器。Tequila 下安装器会把随包内置的官方 `ViceHook.dll`（0.38.1）、`GtaSub.asi` 和 `GtaSub\` 放进 `mods`，不再放 `GtaSubLoader.dll`，并自动写好 `mods\GtaSub\GtaSub.ini` 的路径及含 `tequila,tequila-native` 的 `game_process`。

## Linux / PengVIn 版

Linux 版是 **PengVIn 原生 mod**（不是 Wine / Proton 外挂版），支持对白/电台主字幕、NPC 路人字幕、警情卡与警用窄字幕、中间上方警用副条、右侧歌词（固定框分页 / 英文横向滚动 / 弧形滚轮）以及 Windows 版同款左右对齐设置。

- 源码与安装说明：`linux/README.md`
- 构建：`./linux/build_linux.sh`，产物在 `dist/GtaSub-PengVIn/`
- 打包：`tar -C dist --transform 's,^GtaSub-PengVIn,GtaSub,' -czf dist/GtaSub-PengVIn-1.6.9-linux-x64.tar.gz GtaSub-PengVIn`
- 发布包：GitHub Release `v1.6.9` 附件 `GtaSub-PengVIn-1.6.9-linux-x64.tar.gz`，夸克网盘「Linux版」文件夹同步

普通用户安装（Debian / Ubuntu 示例）：

```bash
sudo apt install python3-pil fonts-noto-cjk
tar -xzf GtaSub-PengVIn-1.6.9-linux-x64.tar.gz
./GtaSub/install.sh
```

然后在 PengVIn Launcher → **Mods** 中启用 GtaSub 后启动游戏；设置入口在游戏内 暂停 → 设置 → PengVIn → Mods → GtaSub。

## 说明

原生版与 Steam/外部版实现不同：原生版依赖 AudioProbe 直接读取游戏内电台流与语音事件，外挂版走 WASAPI 回环与音频指纹。两边的 bug 和修复不要互相套用。