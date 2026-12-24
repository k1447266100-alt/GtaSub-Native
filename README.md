# GtaSub-Native

GtaSub 原生版独立仓库：原生 HUD（C#）、游戏内音频探针 AudioProbe（C++）以及 VODKA 侧字幕/电台处理引擎（Python）。

外挂版、公共字幕库和发布数据不放在本仓库。

## 目录

- `native/`：Windows 原生 HUD 源码与构建脚本（`GtaSubNative.cs`、`UiTabsNative.cs`、`GtaSubUpdate.cs`、`uiexp/`）。
- `audio-probe/`：AudioProbe 源码、头文件与编译脚本。
- `gamesub/`：原生版 worker 与探针解析逻辑（`veyra_worker.py`、`probe_radio.py`、`probe_speech.py` 等）。
- `pack/`：构建原生字幕包/警用包的脚本和 manifest。
- `docs/`：原生版说明文档。

## 构建

HUD：

```powershell
powershell -ExecutionPolicy Bypass -File native\build-native.ps1
```

AudioProbe：

```bat
audio-probe\build-audio-probe.bat
```

Python 侧代码不需要编译，部署到 `VODKA\mods\GtaSub\GameSub\app\gamesub` 后由 worker 加载。

## 数据与发布产物

以下大文件不在仓库内，作为发布资产或从公共数据仓维护：

- `gtasub_subs.pack.sqlite`
- `police-slim.pack`
- `radio_stations.json`
- `catalog.vsc`
- `probe_map.sqlite`
- 运行时 Python 与 `.dll` 依赖

## 说明

原生版与 Steam/外部版实现不同：原生版依赖 AudioProbe 直接读取游戏内电台流与语音事件，外挂版走 WASAPI 回环与音频指纹。两边的 bug 和修复不要互相套用。