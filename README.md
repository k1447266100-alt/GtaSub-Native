# GtaSub-Native

GtaSub 原生版独立仓库：原生 HUD（C#）、游戏内音频探针（C++）以及 VODKA 侧字幕/电台处理引擎（Python）。

外挂版不放在本仓库。

## 目录

- `native/`：Windows 原生 HUD 源码与构建脚本（`GtaSubNative.cs`、`UiTabsNative.cs`、`GtaSubUpdate.cs`、`uiexp/`）。
- `audio-probe/`：AudioProbe 源码、头文件与编译脚本；实际部署的 `GtaSub.asi` 由 `AudioProbe.vise.cpp` 编译。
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

## 直接部署

仓库里已经带了运行所需的全部数据、运行时和二进制文件。把 `bin\GtaSub.asi` 放到 `VODKA\mods\`（VISE 则放到游戏根目录的 `plugins\`），再把本仓库里的 `gamesub`、`data`、`police`、`npc`、`ui`、`runtime` 和 `bin\GtaSubNative.exe` 按原目录结构放进 `VODKA\mods\GtaSub\GameSub\`（VISE 可放游戏根目录 `GtaSub\GameSub\` 或 `mods\GtaSub\GameSub\`，ASI 会自动拉起 exe 并定位 `AudioProbe.state`，不需要设环境变量）即可（`data` 内容对应 `GameSub` 根目录文件）。`GameSub\native.mode` 必须保留，worker 靠它进入原生探针模式。

## 说明

原生版与 Steam/外部版实现不同：原生版依赖 AudioProbe 直接读取游戏内电台流与语音事件，外挂版走 WASAPI 回环与音频指纹。两边的 bug 和修复不要互相套用。