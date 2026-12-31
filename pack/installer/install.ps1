param(
    [ValidateSet('', 'native', 'vise', 'vodka')]
    [string]$Mode = '',
    [string]$Target = '',
    [switch]$Silent,
    [switch]$Cli
)

$ErrorActionPreference = 'Stop'
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch {}

$script:GuiMode = $false
$script:GuiLogBox = $null
$script:GuiForm = $null
$script:GuiPathBox = $null
$script:GuiLoaderLabel = $null
$script:GuiTargetLabel = $null
$script:GuiInstallBtn = $null
$script:GuiChooseBtn = $null
$script:GuiInitialTarget = ''
$script:SelectedFolder = ''
$script:Detected = $null

$script:SourceRoot = if ($PSScriptRoot) { $PSScriptRoot } else { Split-Path -Parent $MyInvocation.MyCommand.Path }
$script:SourceApp = Join-Path $script:SourceRoot 'GtaSub'
$script:SourceAsi = Join-Path $script:SourceApp 'GtaSub.asi'

function Append-GuiLog([string]$Line) {
    if ($script:GuiLogBox) {
        $script:GuiLogBox.AppendText($Line + "`r`n")
        $script:GuiLogBox.SelectionStart = $script:GuiLogBox.TextLength
        $script:GuiLogBox.ScrollToCaret()
        try { [System.Windows.Forms.Application]::DoEvents() } catch {}
    }
}

function Show-Info([string]$Message) {
    if ($script:GuiMode -and $script:GuiLogBox) {
        Append-GuiLog $Message
        return
    }
    Write-Host $Message
}

function Show-Warn([string]$Message) {
    if ($script:GuiMode -and $script:GuiLogBox) {
        Append-GuiLog ("[提示] " + $Message)
        return
    }
    Write-Host ("[提示] " + $Message) -ForegroundColor Yellow
}

function Show-Success([string]$Message) {
    if ($script:GuiMode -and $script:GuiLogBox) {
        Append-GuiLog ("[完成] " + $Message)
        return
    }
    Write-Host $Message -ForegroundColor Green
}

function Get-LocalAppDataDir {
    if ($env:LOCALAPPDATA) { return $env:LOCALAPPDATA }
    if ($env:USERPROFILE) { return (Join-Path $env:USERPROFILE 'AppData\Local') }
    return $null
}

function Test-CoroqTarget([string]$Dir) {
    if (-not $Dir) { return $false }
    try { $full = [IO.Path]::GetFullPath($Dir).TrimEnd('\') } catch { return $false }
    $leaf = Split-Path -Leaf $full
    $parent = Split-Path -Parent $full
    $parentLeaf = Split-Path -Leaf $parent
    if ($leaf -ieq 'Coroq') { return $true }
    if ($parentLeaf -ieq 'Coroq' -and $leaf -match '^(?i:mods|plugins)$') { return $true }
    if ($full -match '(?i)\\Coroq(\\|$)') { return $true }
    $hit = Get-ChildItem -LiteralPath $full -Filter 'coroq*' -File -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($hit) { return $true }
    return $false
}

function Get-CoroqHintMessage {
    return @'
Coroq 启动器不能直接加载 GtaSub.asi，这个安装器不会往 Coroq 目录里硬装。

Coroq 玩家请按下面步骤手动安装：
1. 在网盘共享目录下载 ViceHook.dll（0.33.2 或更新版本）。
2. 新建一个文件夹（例如 D:\GtaSub-Coroq），把 ViceHook.dll、GtaSub.asi 和 GtaSub 文件夹放到同一层。
   安装包 GtaSub 文件夹里的 GtaSub.asi 要复制一份放到这一层，GtaSub 文件夹也整个放这一层。
3. 打开 Coroq，在 Mods 页点 Add a mod…，选择 ViceHook.dll（不要选 GtaSub.asi）。
4. 启动游戏，GtaSub 会由 ViceHook 加载。

注意：不要把 GtaSub.asi 直接拖进 Coroq 的 Mods 页，Coroq 不会加载它。
'@
}

function Assert-NotCoroqTarget([string]$Dir) {
    if (Test-CoroqTarget $Dir) {
        throw (Get-CoroqHintMessage)
    }
}

function Test-VodkaExe([string]$Dir) {
    if (-not $Dir) { return $false }
    foreach ($n in @('vodka.exe', 'vodka-launcher.exe', 'vodka-continued.exe', 'vodka-continued-launcher.exe')) {
        if (Test-Path -LiteralPath (Join-Path $Dir $n) -PathType Leaf) { return $true }
    }
    return $false
}

function Get-LauncherConfig([string]$Root) {
    $result = @{ CustomModsDir = ''; DisableNativeMods = $false }
    $candidates = @((Join-Path $Root 'launcher-config.json'))
    if ((Test-Path -LiteralPath (Join-Path $Root 'vodka-continued.exe') -PathType Leaf) -or
        (Test-Path -LiteralPath (Join-Path $Root 'vodka-continued-launcher.exe') -PathType Leaf)) {
        $appData = [Environment]::GetFolderPath('ApplicationData')
        if ($appData) {
            $candidates += (Join-Path $appData 'app.skuza.vodka\launcher-config.json')
        }
    }
    $cfg = $null
    foreach ($c in $candidates) {
        if ($c -and (Test-Path -LiteralPath $c -PathType Leaf)) { $cfg = $c; break }
    }
    if (-not $cfg) { return $result }
    try {
        $j = Get-Content -LiteralPath $cfg -Raw -Encoding UTF8 | ConvertFrom-Json
        if ($j.paths -and $j.paths.modsDir) {
            $result.CustomModsDir = ([string]$j.paths.modsDir).Trim()
        }
        if ($j.launch) {
            $result.DisableNativeMods = [bool]$j.launch.disableNativeMods
        }
    } catch {}
    return $result
}

function Resolve-CustomModsDir([string]$Root, [string]$Custom) {
    if (-not $Custom) { return $null }
    $expanded = [Environment]::ExpandEnvironmentVariables($Custom)
    if ([IO.Path]::IsPathRooted($expanded)) { return $expanded }
    return (Join-Path $Root $expanded)
}

function Test-SourcePackage {
    if (-not (Test-Path -LiteralPath $script:SourceAsi -PathType Leaf)) {
        throw "安装包不完整，缺少 GtaSub\GtaSub.asi"
    }
    $required = @(
        (Join-Path $script:SourceApp 'GtaSubNative.exe'),
        (Join-Path $script:SourceApp 'GameSub\native.mode'),
        (Join-Path $script:SourceApp 'GameSub\catalog.vsc')
    )
    foreach ($p in $required) {
        if (-not (Test-Path -LiteralPath $p)) {
            throw ("安装包不完整，缺少: {0}" -f $p)
        }
    }
    if (-not (Find-BundledViceHook $script:SourceRoot)) {
        throw "安装包不完整，缺少 ViceHook.dll（压缩包根目录，Tequila / VODKA 原生 mods 安装需要）"
    }
}

function Install-AppFolder([string]$DestDir) {
    $srcFull = [IO.Path]::GetFullPath($script:SourceApp).TrimEnd('\')
    $destFull = [IO.Path]::GetFullPath($DestDir).TrimEnd('\')
    if ($srcFull -ieq $destFull) {
        Show-Info "GtaSub 文件夹已经在目标位置，跳过复制。"
        return
    }
    $parent = Split-Path -Parent $DestDir
    if (-not (Test-Path -LiteralPath $parent)) {
        New-Item -ItemType Directory -Force -Path $parent | Out-Null
    }
    if (-not (Test-Path -LiteralPath $DestDir)) {
        New-Item -ItemType Directory -Force -Path $DestDir | Out-Null
    }
    & robocopy.exe $script:SourceApp $DestDir /E /R:2 /W:1 /NFL /NDL /NJH /NJS /NP | Out-Null
    if ($LASTEXITCODE -ge 8) {
        throw ("复制 GtaSub 文件夹失败（robocopy 返回 {0}）。请先退出游戏和 GtaSub 再试。" -f $LASTEXITCODE)
    }
}

function Copy-AsiFile([string]$DestAsi) {
    $parent = Split-Path -Parent $DestAsi
    if (-not (Test-Path -LiteralPath $parent)) {
        New-Item -ItemType Directory -Force -Path $parent | Out-Null
    }
    Copy-Item -LiteralPath $script:SourceAsi -Destination $DestAsi -Force
}

function Disable-OtherLoaderAsi([string[]]$Paths, [string]$OtherModeName) {
    foreach ($p in $Paths) {
        if (-not $p) { continue }
        if (-not (Test-Path -LiteralPath $p -PathType Leaf)) { continue }
        Show-Warn ("检测到另一套加载器入口: {0}" -f $p)
        if ($Silent) {
            Show-Warn "当前是静默安装，没有改名；请手动移走或改名，避免两套加载器重复加载。"
            continue
        }
        $doRename = $false
        if ($script:GuiMode) {
            $msg = "检测到另一套加载器入口：`r`n$p`r`n`r`n是否重命名为 .disabled-by-installer，避免两套加载器重复加载？"
            $res = [System.Windows.Forms.MessageBox]::Show($msg, 'GtaSub 安装器', [System.Windows.Forms.MessageBoxButtons]::YesNo, [System.Windows.Forms.MessageBoxIcon]::Question)
            $doRename = ($res -eq [System.Windows.Forms.DialogResult]::Yes)
        } else {
            $ans = Read-Host "  是否重命名为 .disabled-by-installer，避免两套加载器重复加载？[Y/n]"
            $doRename = ($ans -eq '' -or $ans -match '^[Yy]')
        }
        if ($doRename) {
            $parent = Split-Path -Parent $p
            $leaf = Split-Path -Leaf $p
            $newName = $leaf + '.disabled-by-installer'
            if (Test-Path -LiteralPath (Join-Path $parent $newName)) {
                $newName = $leaf + '.disabled-by-installer-' + (Get-Date -Format 'yyyyMMdd-HHmmss')
            }
            Rename-Item -LiteralPath $p -NewName $newName -Force
            Show-Info ("  已重命名: {0}" -f (Join-Path $parent $newName))
        } else {
            Show-Warn "保持原样；请自行确认另一套加载器（$OtherModeName）已关闭，避免重复加载。"
        }
    }
}

function Warn-OldEnvVars {
    $found = @()
    foreach ($name in @('GAMESUB_EXE', 'GAMESUB_PROBE_STATE')) {
        $userVal = [Environment]::GetEnvironmentVariable($name, 'User')
        $machineVal = [Environment]::GetEnvironmentVariable($name, 'Machine')
        if ($userVal) { $found += ("{0}={1}" -f $name, $userVal) }
        elseif ($machineVal) { $found += ("{0}={1}" -f $name, $machineVal) }
    }
    if ($found.Count -gt 0) {
        Show-Warn ("检测到旧的 GAMESUB_* 环境变量: {0}" -f ($found -join '; '))
        Show-Warn "新版会自动定位路径；旧环境变量可能干扰，如非必要请在系统环境变量里删除。"
    }
}

function Verify-Install([string]$AppDir, [string]$AsiPath) {
    $mustExist = @(
        (Join-Path $AppDir 'GtaSubNative.exe'),
        (Join-Path $AppDir 'GameSub\native.mode'),
        (Join-Path $AppDir 'GameSub\catalog.vsc'),
        $AsiPath
    )
    foreach ($p in $mustExist) {
        if (-not (Test-Path -LiteralPath $p -PathType Leaf)) {
            throw ("安装后校验失败，缺少: {0}" -f $p)
        }
    }
}

function Test-VisePresent([string]$RunnerRoot, [string]$PluginDir) {
    if (-not $RunnerRoot) { return $false }
    if (-not (Test-Path -LiteralPath $RunnerRoot -PathType Container)) { return $false }
    if (-not $PluginDir) { $PluginDir = Join-Path $RunnerRoot 'plugins' }

    foreach ($f in @('vise_core.dll', 'vise.ini', 'vise.log')) {
        if (Test-Path -LiteralPath (Join-Path $RunnerRoot $f) -PathType Leaf) { return $true }
    }
    $hit = Get-ChildItem -LiteralPath $RunnerRoot -Filter 'vise*.dll' -File -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($hit) { return $true }

    if (Test-Path -LiteralPath $PluginDir -PathType Container) {
        $hit = Get-ChildItem -LiteralPath $PluginDir -Filter 'vise*.asi' -File -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($hit) { return $true }
        $hit = Get-ChildItem -LiteralPath $PluginDir -Filter 'vise*.dll' -File -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($hit) { return $true }
    }

    # VISE 通过运行器 exe 旁的 xinput1_4.dll 加载，并带 plugins 目录
    $hasShim = Test-Path -LiteralPath (Join-Path $RunnerRoot 'xinput1_4.dll') -PathType Leaf
    $hasPlugins = Test-Path -LiteralPath $PluginDir -PathType Container
    if ($hasShim -and $hasPlugins) { return $true }
    return $false
}

function Get-ViseIniSetting([string]$IniPath, [string]$Key) {
    if (-not $IniPath -or -not (Test-Path -LiteralPath $IniPath -PathType Leaf)) { return $null }
    try {
        $inSection = $false
        foreach ($raw in Get-Content -LiteralPath $IniPath -Encoding UTF8) {
            $line = ([string]$raw).Trim()
            if ($line -match '^\[(.+)\]$') {
                $inSection = ($Matches[1].Trim() -ieq 'vise')
                continue
            }
            if (-not $inSection) { continue }
            if ($line -match ('^' + [regex]::Escape($Key) + '\s*=\s*(.*)$')) {
                $v = $Matches[1].Trim()
                if ($v -match '^"(.*)"$') { $v = $Matches[1] }
                if ($v -match '^''(.*)''$') { $v = $Matches[1] }
                return $v.Trim()
            }
        }
    } catch {}
    return $null
}

function Resolve-ViseRelativeDir([string]$Root, [string]$Relative) {
    if (-not $Root -or -not $Relative) { return $null }
    $rel = $Relative.Trim().Replace('/', '\')
    if ([IO.Path]::IsPathRooted($rel)) { return $null }
    if ($rel -match '(^|\\)\.\.(\\|$)') { return $null }
    try {
        $full = [IO.Path]::GetFullPath((Join-Path $Root $rel))
        $rootFull = [IO.Path]::GetFullPath($Root).TrimEnd('\')
        if ($full.TrimEnd('\') -ieq $rootFull) { return $null }
        if (-not $full.StartsWith($rootFull + '\', [StringComparison]::OrdinalIgnoreCase)) { return $null }
        return $full
    } catch { return $null }
}

function Test-LmbRoot([string]$Dir) {
    if (-not $Dir) { return $false }
    if (-not (Test-Path -LiteralPath $Dir -PathType Container)) { return $false }
    try { $full = (Resolve-Path -LiteralPath $Dir).Path } catch { return $false }
    if (-not (Test-Path -LiteralPath (Join-Path $full 'larp.exe') -PathType Leaf)) { return $false }
    if (Test-Path -LiteralPath (Join-Path $full 'lmb.toml') -PathType Leaf) { return $true }
    $launcher = Get-ChildItem -LiteralPath $full -Filter 'larp-launcher*.exe' -File -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($launcher) { return $true }
    return $false
}

function Get-LmbRootForRunner([string]$RunnerRoot) {
    if (-not $RunnerRoot) { return $null }
    try { $full = (Resolve-Path -LiteralPath $RunnerRoot).Path } catch { return $null }
    if (Test-LmbRoot $full) { return $full }
    if ((Split-Path -Leaf $full) -ieq 'bin') {
        $parent = Split-Path -Parent $full
        if (Test-LmbRoot $parent) { return $parent }
    }
    return $null
}

function Repair-LmbViseLayout([string]$LmbRoot) {
    if (-not $LmbRoot) { return }
    $bin = Join-Path $LmbRoot 'bin'
    $src = $null
    if (Test-Path -LiteralPath (Join-Path $bin 'vise_core.dll') -PathType Leaf) { $src = $bin }
    elseif (Test-Path -LiteralPath (Join-Path $LmbRoot 'vise_core.dll') -PathType Leaf) { $src = $LmbRoot }
    if (-not $src) {
        Show-Warn "识别到 LMB，但没有找到 VISE 核心文件（bin 或根目录都没有 vise_core.dll），请先在 LMB 模组页确认 VISE 已安装。"
        return
    }

    $copied = @()
    foreach ($f in @('xinput1_4.dll', 'vise_core.dll', 'ViceHook.dll')) {
        $dstFile = Join-Path $LmbRoot $f
        $srcFile = Join-Path $src $f
        if (-not (Test-Path -LiteralPath $dstFile -PathType Leaf)) {
            if (Test-Path -LiteralPath $srcFile -PathType Leaf) {
                Copy-Item -LiteralPath $srcFile -Destination $dstFile -Force
                $copied += $f
            }
        }
    }
    if (-not (Test-Path -LiteralPath (Join-Path $LmbRoot 'xinput1_4.dll') -PathType Leaf)) {
        if (Test-Path -LiteralPath (Join-Path $bin 'xinput1_4.dll.off') -PathType Leaf) {
            Show-Warn "LMB 的 VISE Loader 目前处于暂停状态（bin\xinput1_4.dll.off）；安装后请在 LMB 模组页把 VISE Loader 打开再启动游戏。"
        }
    }

    $rootIni = Join-Path $LmbRoot 'vise.ini'
    $binIni = Join-Path $bin 'vise.ini'
    if (-not (Test-Path -LiteralPath $rootIni -PathType Leaf) -and (Test-Path -LiteralPath $binIni -PathType Leaf)) {
        Copy-Item -LiteralPath $binIni -Destination $rootIni -Force
    }

    $defaults = @{}
    if (Test-Path -LiteralPath (Join-Path $bin 'plugins') -PathType Container) { $defaults['plugins_dir'] = 'bin/plugins' }
    if (Test-Path -LiteralPath (Join-Path $bin 'scripts') -PathType Container) { $defaults['scripts_dir'] = 'bin/scripts' }
    if (Test-Path -LiteralPath (Join-Path $bin 'profiles') -PathType Container) { $defaults['profiles_dir'] = 'bin/profiles' }

    $lines = @()
    if (Test-Path -LiteralPath $rootIni -PathType Leaf) {
        $lines = @(Get-Content -LiteralPath $rootIni -Encoding UTF8 | ForEach-Object { [string]$_ })
    } else {
        $lines = @('[vise]')
    }

    $existing = @{}
    $inSection = $false
    foreach ($raw in $lines) {
        $line = ([string]$raw).Trim()
        if ($line -match '^\[(.+)\]$') {
            $inSection = ($Matches[1].Trim() -ieq 'vise')
            continue
        }
        if (-not $inSection) { continue }
        if ($line -match '^([A-Za-z0-9_]+)\s*=') {
            $existing[$Matches[1].ToLowerInvariant()] = $true
        }
    }
    $missing = @()
    foreach ($k in @($defaults.Keys | Sort-Object)) {
        if (-not $existing.ContainsKey($k.ToLowerInvariant())) {
            $missing += ("{0} = {1}" -f $k, $defaults[$k])
        }
    }
    if ($missing.Count -gt 0) {
        $out = New-Object System.Collections.Generic.List[string]
        $inserted = $false
        foreach ($raw in $lines) {
            $line = ([string]$raw).Trim()
            $out.Add([string]$raw)
            if (-not $inserted -and $line -match '^\[(.+)\]$' -and $Matches[1].Trim() -ieq 'vise') {
                foreach ($m in $missing) { $out.Add($m) }
                $inserted = $true
            }
        }
        if (-not $inserted) {
            if ($out.Count -gt 0 -and $out[$out.Count - 1].Trim() -ne '') { $out.Add('') }
            $out.Add('[vise]')
            foreach ($m in $missing) { $out.Add($m) }
        }
        $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
        [IO.File]::WriteAllLines($rootIni, $out.ToArray(), $utf8NoBom)
    }

    if ($copied.Count -gt 0) {
        Show-Info ("已自动补齐 LMB 的 VISE 加载入口到根目录: {0}" -f ($copied -join ', '))
    }
    Show-Info ("LMB 的 VISE 目录配置: {0}" -f (Join-Path $LmbRoot 'vise.ini'))
}

function Get-ViseRunnerDir([string]$Selected) {
    if (-not (Test-Path -LiteralPath $Selected -PathType Container)) { return $null }
    $dir = (Resolve-Path -LiteralPath $Selected).Path
    $leaf = Split-Path -Leaf $dir
    if ($leaf -ieq 'plugins') {
        $runner = Split-Path -Parent $dir
        if (Test-VisePresent $runner $dir) { return $runner }
        return $null
    }
    if (Test-VisePresent $dir (Join-Path $dir 'plugins')) { return $dir }
    $bin = Join-Path $dir 'bin'
    if ((Test-Path -LiteralPath $bin -PathType Container) -and (Test-VisePresent $bin (Join-Path $bin 'plugins'))) {
        return $bin
    }
    return $null
}

function Get-OtherVisePaths([string]$Root, [string]$ModsDir) {
    $paths = @()
    if ($Root) {
        $paths += (Join-Path $Root 'plugins\GtaSub.asi')
        $bin = Join-Path $Root 'bin'
        if (Test-Path -LiteralPath $bin -PathType Container) {
            $paths += (Join-Path $bin 'plugins\GtaSub.asi')
        }
    }
    if ($ModsDir) {
        $paths += (Join-Path $ModsDir 'plugins\GtaSub.asi')
    }
    $seen = @{}
    $out = @()
    foreach ($p in $paths) {
        if (-not $p) { continue }
        $k = $p.ToLowerInvariant()
        if (-not $seen.ContainsKey($k)) {
            $seen[$k] = $true
            $out += $p
        }
    }
    return $out
}

function Get-NativeModsDirsForRunner([string]$RunnerRoot) {
    $dirs = @()
    if (-not $RunnerRoot) { return $dirs }
    $dir = (Resolve-Path -LiteralPath $RunnerRoot).Path
    $leaf = Split-Path -Leaf $dir
    $parent = Split-Path -Parent $dir

    $dirs += (Join-Path $dir 'mods')
    if ($leaf -ieq 'bin') {
        $dirs += (Join-Path $parent 'mods')
    }

    if (Test-Path -LiteralPath (Join-Path $dir 'launcher-config.json') -PathType Leaf) {
        $cfg = Get-LauncherConfig $dir
        $custom = Resolve-CustomModsDir $dir $cfg.CustomModsDir
        if ($custom) { $dirs += $custom }
    }

    if (Test-Path -LiteralPath (Join-Path $dir 'larp.exe') -PathType Leaf) {
        if ($leaf -ieq 'bin') { $larpRoot = $parent } else { $larpRoot = $dir }
        $dirs += (Join-Path $larpRoot 'mods')
        $dirs += (Join-Path $larpRoot 'bin\mods')
        $local = Get-LocalAppDataDir
        if ($local) { $dirs += (Join-Path $local 'larp\mods') }
    }
    if (Test-Path -LiteralPath (Join-Path $dir 'victory.exe') -PathType Leaf) {
        $local = Get-LocalAppDataDir
        if ($local) { $dirs += (Join-Path $local 'victory\mods') }
    }
    if (Test-Path -LiteralPath (Join-Path $dir 'darner.exe') -PathType Leaf) {
        $local = Get-LocalAppDataDir
        if ($local) {
            if ($env:DARNER_HOME) { $dirs += (Join-Path $env:DARNER_HOME 'mods') }
            else { $dirs += (Join-Path $local 'darner\mods') }
        }
    }

    $seen = @{}
    $out = @()
    foreach ($d in $dirs) {
        if (-not $d) { continue }
        $k = $d.ToLowerInvariant()
        if (-not $seen.ContainsKey($k)) {
            $seen[$k] = $true
            $out += $d
        }
    }
    return $out
}

function Resolve-ViseTargets([string]$Selected) {
    if (-not (Test-Path -LiteralPath $Selected -PathType Container)) {
        throw ("目录不存在: {0}" -f $Selected)
    }
    $dir = (Resolve-Path -LiteralPath $Selected).Path
    Assert-NotCoroqTarget $dir
    $runnerRoot = Get-ViseRunnerDir $dir
    if (-not $runnerRoot) {
        throw "没检测到 VISE 加载器（运行器 exe 旁应有 plugins、xinput1_4.dll 或 vise_core.dll / vise.ini）。请选择启动器文件夹，安装器会自动判断它用的是 VISE 还是原生 mods。"
    }
    $leaf = Split-Path -Leaf $dir
    if ($leaf -ieq 'plugins') {
        $pluginDir = $dir
    } else {
        $pluginDir = Join-Path $runnerRoot 'plugins'
        $iniPluginDir = Get-ViseIniSetting (Join-Path $runnerRoot 'vise.ini') 'plugins_dir'
        if ($iniPluginDir) {
            $resolvedPluginDir = Resolve-ViseRelativeDir $runnerRoot $iniPluginDir
            if ($resolvedPluginDir) { $pluginDir = $resolvedPluginDir }
        }
    }
    $appBase = Split-Path -Parent $pluginDir
    if (-not $appBase) { $appBase = $runnerRoot }
    return @{ Root = $runnerRoot; PluginDir = $pluginDir; AppDir = (Join-Path $appBase 'GtaSub') }
}

function Test-TequilaRoot([string]$Dir) {
    if (-not $Dir) { return $false }
    if (-not (Test-Path -LiteralPath $Dir -PathType Container)) { return $false }
    # 龙舌兰（Tequila）根目录：全新安装（还没在启动器里开过原生模式）也带 tequila-launcher.exe / tequila.exe；
    # 老版本可能只有 native\tequila.exe 或 native\tequila-native.exe。
    foreach ($f in @('tequila-launcher.exe', 'tequila.exe', 'tequila-native.exe', 'tequila_native.dll')) {
        if (Test-Path -LiteralPath (Join-Path $Dir $f) -PathType Leaf) { return $true }
    }
    foreach ($f in @('native\tequila.exe', 'native\tequila-native.exe')) {
        if (Test-Path -LiteralPath (Join-Path $Dir $f) -PathType Leaf) { return $true }
    }
    if (Test-Path -LiteralPath (Join-Path $Dir 'ModLibrary') -PathType Container) { return $true }
    return $false
}

function Get-TequilaNativeInfo([string]$Root) {
    if (-not $Root) { return $null }
    $r = $Root
    try { $r = (Resolve-Path -LiteralPath $Root -ErrorAction Stop).Path } catch { return $null }
    $leaf = Split-Path -Leaf $r
    if (($leaf -ieq 'native') -or ($leaf -ieq 'mods')) {
        # 选到的是 <龙舌兰>\native 或 <龙舌兰>\mods，回到龙舌兰根目录
        $parent = Split-Path -Parent $r
        if (-not (Test-TequilaRoot $parent)) { return $null }
        $r = $parent
    } elseif (-not (Test-TequilaRoot $r)) {
        return $null
    }
    $nativeDir = Join-Path $r 'native'
    return @{
        Root = $r
        NativeDir = $nativeDir
        NativeModsDir = (Join-Path $nativeDir 'mods')
        NativePrepared = (Test-Path -LiteralPath (Join-Path $nativeDir 'tequila.exe') -PathType Leaf)
    }
}

function Find-BundledViceHook([string]$Root) {
    if (-not $Root) { return $null }
    $candidates = @(
        (Join-Path $Root 'ViceHook.dll'),
        (Join-Path (Split-Path -Parent $Root) 'third_party\vicehook\ViceHook.dll')
    )
    foreach ($c in $candidates) {
        if ($c -and (Test-Path -LiteralPath $c -PathType Leaf)) { return $c }
    }
    return $null
}

function ConvertTo-VersionOrNull([string]$Text) {
    if (-not $Text) { return $null }
    try { return [version]$Text.Trim() } catch { return $null }
}

function Get-OfficialViceHookInfo([string]$Path) {
    $info = @{ Official = $false; Version = $null; FileVersion = '' }
    if (-not $Path) { return $info }
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { return $info }
    try {
        $vi = (Get-Item -LiteralPath $Path).VersionInfo
        $fv = [string]$vi.FileVersion
        $info.FileVersion = $fv
        $info.Version = ConvertTo-VersionOrNull $fv
        if (([string]$vi.ProductName).Trim() -ieq 'ViceHook') { $info.Official = $true }
    } catch {}
    if ($info.Official -and $info.Version) { return $info }
    # 没有版本信息的一律按非官方处理（例如 VISE 的 ViceHook.dll 桥接器）
    return $info
}

function Install-BundledViceHook([string]$ModsDir) {
    if (-not (Test-Path -LiteralPath $ModsDir -PathType Container)) { New-Item -ItemType Directory -Force -Path $ModsDir | Out-Null }
    $src = Find-BundledViceHook $script:SourceRoot
    if (-not $src) {
        throw "安装包缺少 ViceHook.dll（原生 mods 需要官方 ViceHook 加载 GtaSub.asi）。请使用新版完整安装包。"
    }
    $dst = Join-Path $ModsDir 'ViceHook.dll'
    $srcInfo = Get-OfficialViceHookInfo $src
    $srcVer = if ($srcInfo.Version) { $srcInfo.Version } else { [version]'0.0.0.0' }
    $srcHash = (Get-FileHash -LiteralPath $src -Algorithm SHA256).Hash

    if (Test-Path -LiteralPath $dst -PathType Leaf) {
        $dstHash = (Get-FileHash -LiteralPath $dst -Algorithm SHA256).Hash
        if ($dstHash -ieq $srcHash) {
            Show-Info ("ViceHook 已是安装包内置的官方版本 {0}，无需替换。" -f $srcVer)
            return
        }
        $dstInfo = Get-OfficialViceHookInfo $dst
        if ($dstInfo.Official -and $dstInfo.Version -and ($dstInfo.Version -ge $srcVer)) {
            Show-Info ("检测到已安装的官方 ViceHook {0}（不低于安装包内置 {1}），保留现有版本。" -f $dstInfo.Version, $srcVer)
            return
        }
        $bak = $dst + '.bak-' + (Get-Date -Format 'yyyyMMdd-HHmmss')
        Copy-Item -LiteralPath $dst -Destination $bak -Force
        if ($dstInfo.Official) {
            Show-Warn ("旧版官方 ViceHook {0} 已备份为 {1}，将替换为安装包内置的 {2}。" -f $dstInfo.FileVersion, (Split-Path -Leaf $bak), $srcVer)
        } else {
            Show-Warn ("现有 ViceHook.dll 不是官方原件（无版本信息，多为 VISE 的桥接器，VODKA / 原生 mods 下不能加载脚本）；已备份为 {0}，改放官方 ViceHook {1}。" -f (Split-Path -Leaf $bak), $srcVer)
        }
    }
    Copy-Item -LiteralPath $src -Destination $dst -Force
    Show-Info ("已放置官方 ViceHook {0}: {1}" -f $srcVer, $dst)
}

function Disable-StaleLoaderFile([string]$Path) {
    if (-not $Path) { return }
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { return }
    $parent = Split-Path -Parent $Path
    $leaf = Split-Path -Leaf $Path
    $newName = $leaf + '.disabled-by-installer'
    if (Test-Path -LiteralPath (Join-Path $parent $newName)) {
        $newName = $leaf + '.disabled-by-installer-' + (Get-Date -Format 'yyyyMMdd-HHmmss')
    }
    Rename-Item -LiteralPath $Path -NewName $newName -Force
    Show-Info ("已停用旧版中转文件: {0}" -f (Join-Path $parent $newName))
}

function Set-TequilaIni([string]$AppDir, [string]$ModsDir) {
    $iniPath = Join-Path $AppDir 'GtaSub.ini'
    $python = Join-Path $AppDir 'GameSub\runtime\python.exe'
    $appPy = Join-Path $AppDir 'GameSub\app'
    $res = Join-Path $AppDir 'GameSub\resources.json'
    $lines = New-Object System.Collections.Generic.List[string]
    if (Test-Path -LiteralPath $iniPath -PathType Leaf) {
        foreach ($raw in [IO.File]::ReadAllLines($iniPath, [System.Text.Encoding]::UTF8)) { $lines.Add([string]$raw) }
    } else {
        $lines.Add('# GtaSub 配置（改设置会自动写回）')
    }

    # 记录已有键所在行（键名大小写不敏感）
    $keyLine = @{}
    for ($i = 0; $i -lt $lines.Count; $i++) {
        $line = $lines[$i].Trim()
        if ($line.Length -eq 0) { continue }
        if (($line[0] -eq '#') -or ($line[0] -eq ';') -or ($line[0] -eq '[')) { continue }
        $eq = $line.IndexOf('=')
        if ($eq -le 0) { continue }
        $k = $line.Substring(0, $eq).Trim().ToLowerInvariant()
        if (-not $keyLine.ContainsKey($k)) { $keyLine[$k] = $i }
    }

    $wanted = [ordered]@{
        'python' = $python
        'app' = $appPy
        'resources' = $res
    }
    foreach ($k in $wanted.Keys) {
        $v = [string]$wanted[$k]
        if ($keyLine.ContainsKey($k)) {
            $lines[$keyLine[$k]] = ("{0}={1}" -f $k, $v)
        } else {
            $lines.Add(("{0}={1}" -f $k, $v))
        }
    }

    # game_process：保留用户已有名单，只补 tequila / tequila-native
    $gpDefault = 'gta6,gtavi,gtav,larp,jaxe,cnf,foxhound,darner,vodka,tequila,tequila-native'
    if ($keyLine.ContainsKey('game_process')) {
        $gpRaw = $lines[$keyLine['game_process']]
        $eq = $gpRaw.IndexOf('=')
        $gpVal = if ($eq -ge 0) { $gpRaw.Substring($eq + 1).Trim() } else { '' }
        $tokens = New-Object System.Collections.Generic.List[string]
        foreach ($tk in $gpVal.Split(',')) {
            $t = $tk.Trim()
            if ($t.Length -gt 0) { $tokens.Add($t) }
        }
        foreach ($need in @('tequila', 'tequila-native')) {
            $has = $false
            foreach ($tk in $tokens) { if ($tk -ieq $need) { $has = $true } }
            if (-not $has) { $tokens.Add($need) }
        }
        $lines[$keyLine['game_process']] = ('game_process=' + ($tokens -join ','))
    } else {
        $lines.Add('game_process=' + $gpDefault)
    }

    $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
    [IO.File]::WriteAllLines($iniPath, $lines.ToArray(), $utf8NoBom)
    Show-Info ("已写入配置: {0}" -f $iniPath)
}

function Install-TequilaNativeTarget([hashtable]$t) {
    $modsDir = $t.ModsDir
    if (-not (Test-Path -LiteralPath $modsDir)) {
        New-Item -ItemType Directory -Force -Path $modsDir | Out-Null
    }

    $appDir = Join-Path $modsDir 'GtaSub'
    $asiPath = Join-Path $modsDir 'GtaSub.asi'
    Install-AppFolder $appDir
    Copy-AsiFile $asiPath
    Verify-Install $appDir $asiPath

    # 官方 ViceHook 会自己加载同目录的 GtaSub.asi；不需要也不应该再放 GtaSubLoader.dll 中转
    Disable-StaleLoaderFile (Join-Path $modsDir 'GtaSubLoader.dll')

    $nativeModsDir = $t.TequilaNativeModsDir
    if ($nativeModsDir -and (Test-Path -LiteralPath $nativeModsDir -PathType Container)) {
        Disable-StaleLoaderFile (Join-Path $nativeModsDir 'GtaSubLoader.dll')
        $sameDir = ([IO.Path]::GetFullPath($modsDir).TrimEnd('\') -ieq [IO.Path]::GetFullPath($nativeModsDir).TrimEnd('\'))
        $staleNativeEntry = Join-Path $nativeModsDir 'GtaSubNative.asi'
        if (Test-Path -LiteralPath $staleNativeEntry -PathType Leaf) {
            Remove-Item -LiteralPath $staleNativeEntry -Force
        }
        $staleSameName = Join-Path $nativeModsDir 'GtaSub.asi'
        if (-not $sameDir -and (Test-Path -LiteralPath $staleSameName -PathType Leaf)) {
            Remove-Item -LiteralPath $staleSameName -Force
        }
    }

    Install-BundledViceHook $modsDir
    Set-TequilaIni $appDir $modsDir
    Warn-OldEnvVars

    $viceHookPath = Join-Path $modsDir 'ViceHook.dll'
    $iniPath = Join-Path $appDir 'GtaSub.ini'
    if (-not (Test-Path -LiteralPath $viceHookPath -PathType Leaf)) {
        throw ("安装后校验失败，缺少: {0}" -f $viceHookPath)
    }
    if (-not (Test-Path -LiteralPath $iniPath -PathType Leaf)) {
        throw ("安装后校验失败，缺少: {0}" -f $iniPath)
    }

    Show-Info ""
    Show-Success "Tequila（龙舌兰）原生 mods 安装成功"
    Show-Info ("程序目录 : {0}" -f $appDir)
    Show-Info ("插件文件 : {0}" -f $asiPath)
    Show-Info ("ViceHook : {0}" -f $viceHookPath)
    Show-Info ("配置文件 : {0}" -f $iniPath)
    Show-Info ("状态文件 : {0}" -f (Join-Path $modsDir 'AudioProbe.state'))
    if (-not $t.TequilaNativePrepared) {
        Show-Info "提示：还没在龙舌兰里开启过「原生模式」时没有 native\tequila.exe；以后要开原生模式直接在启动器里开即可，mods 目录不用再动。"
    }
    Show-Info "请先退出游戏，再启动龙舌兰（经典 / 原生模式都可以）；直接点 Play，不用进游戏手改 GtaSub.ini。"
}

function Resolve-NativeTargets([string]$Selected) {
    if (-not (Test-Path -LiteralPath $Selected -PathType Container)) {
        throw ("目录不存在: {0}" -f $Selected)
    }
    $dir = (Resolve-Path -LiteralPath $Selected).Path
    Assert-NotCoroqTarget $dir
    $leaf = Split-Path -Leaf $dir

    if ($leaf -ieq 'plugins') {
        throw "选到的是 plugins 文件夹，但没检测到 VISE 加载器。请选择启动器文件夹（有 vodka.exe / vodka-continued.exe / larp.exe / darner.exe 等 exe 的目录，或 LarpCity 的 Larp 目录）。"
    }

    # 直接选到了 mods 目录
    if ($leaf -ieq 'mods') {
        $root = Split-Path -Parent $dir
        # Tequila（龙舌兰）：根目录带 tequila.exe / tequila-launcher.exe / ModLibrary 等
        $teqMods = Get-TequilaNativeInfo $root
        if ($teqMods) {
            return @{
                Root = $teqMods.Root
                ModsDir = $dir
                Kind = 'Tequila（龙舌兰）原生 mods'
                DisableNativeMods = $false
                WarnNoMods = $false
                OtherViseAsi = @(Get-OtherVisePaths $teqMods.Root $dir)
                IsTequila = $true
                TequilaNativeDir = $teqMods.NativeDir
                TequilaNativeModsDir = $teqMods.NativeModsDir
                TequilaNativePrepared = $teqMods.NativePrepared
            }
        }
        $kind = '启动器原生 mods（ViceHook / LARP 原生）'
        $disableNative = $false
        $warnNoMods = $false
        if ((Test-Path -LiteralPath (Join-Path $root 'bin\larp.exe') -PathType Leaf) -or (Test-Path -LiteralPath (Join-Path $root 'larp.exe') -PathType Leaf)) {
            $kind = 'LarpCity / LARP 原生 mods'
            $warnNoMods = $true
        } elseif ((Test-VodkaExe $root) -or (Test-Path -LiteralPath (Join-Path $root 'launcher-config.json') -PathType Leaf)) {
            $kind = 'VODKA 原生 mods（ViceHook / LARP 原生）'
            $cfg = Get-LauncherConfig $root
            $disableNative = [bool]$cfg.DisableNativeMods
        } elseif (Test-Path -LiteralPath (Join-Path $root 'victory.exe') -PathType Leaf) {
            $kind = 'VIctory 原生 mods'
        } elseif (Test-Path -LiteralPath (Join-Path $root 'darner.exe') -PathType Leaf) {
            $kind = 'Darner 原生 mods'
        }
        return @{
            Root = $root
            ModsDir = $dir
            Kind = $kind
            DisableNativeMods = $disableNative
            WarnNoMods = $warnNoMods
            OtherViseAsi = @(Get-OtherVisePaths $root $dir)
        }
    }

    # LarpCity / LARP：选到 Larp 根目录（里面有 bin\larp.exe）或 Larp\bin
    if (Test-Path -LiteralPath (Join-Path $dir 'bin\larp.exe') -PathType Leaf) {
        $larpRoot = $dir
        $cfg = Get-LauncherConfig $larpRoot
        $modsDir = Resolve-CustomModsDir $larpRoot $cfg.CustomModsDir
        if (-not $modsDir) { $modsDir = Join-Path $larpRoot 'mods' }
        return @{
            Root = $larpRoot
            ModsDir = $modsDir
            Kind = 'LarpCity / LARP 原生 mods'
            DisableNativeMods = $false
            WarnNoMods = $true
            OtherViseAsi = @(Get-OtherVisePaths $larpRoot $modsDir)
        }
    }
    if (Test-Path -LiteralPath (Join-Path $dir 'larp.exe') -PathType Leaf) {
        if ($leaf -ieq 'bin') {
            $larpRoot = Split-Path -Parent $dir
        } else {
            $larpRoot = $dir
        }
        $cfg = Get-LauncherConfig $larpRoot
        $modsDir = Resolve-CustomModsDir $larpRoot $cfg.CustomModsDir
        if (-not $modsDir) { $modsDir = Join-Path $larpRoot 'mods' }
        return @{
            Root = $larpRoot
            ModsDir = $modsDir
            Kind = 'LarpCity / LARP 原生 mods'
            DisableNativeMods = $false
            WarnNoMods = $true
            OtherViseAsi = @(Get-OtherVisePaths $larpRoot $modsDir)
        }
    }

    # 某些 larp 分支：选到了 bin，目录里有启动器 exe 或上级有 mods
    if ($leaf -ieq 'bin') {
        $parentRoot = Split-Path -Parent $dir
        $hasBinExe = @(Get-ChildItem -LiteralPath $dir -Filter '*.exe' -File -ErrorAction SilentlyContinue).Count -gt 0
        if ($hasBinExe -or (Test-Path -LiteralPath (Join-Path $parentRoot 'mods') -PathType Container)) {
            $cfg = Get-LauncherConfig $parentRoot
            $modsDir = Resolve-CustomModsDir $parentRoot $cfg.CustomModsDir
            if (-not $modsDir) { $modsDir = Join-Path $parentRoot 'mods' }
            return @{
                Root = $parentRoot
                ModsDir = $modsDir
                Kind = '启动器原生 mods（ViceHook / LARP 原生）'
                DisableNativeMods = $false
                WarnNoMods = $true
                OtherViseAsi = @(Get-OtherVisePaths $parentRoot $modsDir)
            }
        }
    }

    # Tequila（龙舌兰）：根目录有 tequila.exe / tequila-launcher.exe（全新安装也有）或 native\tequila.exe；
    # 经典模式和原生模式都读根目录下的 mods，安装器把 GtaSub.asi + 官方 ViceHook.dll + GtaSub\ 都放这里。
    $teq = Get-TequilaNativeInfo $dir
    if ($teq) {
        $modsDir = Join-Path $teq.Root 'mods'
        return @{
            Root = $teq.Root
            ModsDir = $modsDir
            Kind = 'Tequila（龙舌兰）原生 mods'
            DisableNativeMods = $false
            WarnNoMods = $false
            OtherViseAsi = @(Get-OtherVisePaths $teq.Root $modsDir)
            IsTequila = $true
            TequilaNativeDir = $teq.NativeDir
            TequilaNativeModsDir = $teq.NativeModsDir
            TequilaNativePrepared = $teq.NativePrepared
        }
    }

    # VODKA（只是一类启动器，不写死为唯一选择）
    $looksVodka = ((Test-VodkaExe $dir) -or (Test-Path -LiteralPath (Join-Path $dir 'launcher-config.json') -PathType Leaf))
    if ($looksVodka) {
        $cfg = Get-LauncherConfig $dir
        $modsDir = Resolve-CustomModsDir $dir $cfg.CustomModsDir
        if (-not $modsDir) { $modsDir = Join-Path $dir 'mods' }
        return @{
            Root = $dir
            ModsDir = $modsDir
            Kind = 'VODKA 原生 mods（ViceHook / LARP 原生）'
            DisableNativeMods = [bool]$cfg.DisableNativeMods
            WarnNoMods = $false
            OtherViseAsi = @(Get-OtherVisePaths $dir $modsDir)
        }
    }

    # VIctory
    if (Test-Path -LiteralPath (Join-Path $dir 'victory.exe') -PathType Leaf) {
        $local = Get-LocalAppDataDir
        if (-not $local) { throw "找不到 LOCALAPPDATA，无法定位 VIctory 的 mods 目录。" }
        $modsDir = Join-Path $local 'victory\mods'
        return @{
            Root = $dir
            ModsDir = $modsDir
            Kind = 'VIctory 原生 mods'
            DisableNativeMods = $false
            WarnNoMods = $false
            OtherViseAsi = @(Get-OtherVisePaths $dir $modsDir)
        }
    }

    # Darner
    if (Test-Path -LiteralPath (Join-Path $dir 'darner.exe') -PathType Leaf) {
        $base = $null
        if ($env:DARNER_HOME) { $base = $env:DARNER_HOME } else {
            $local = Get-LocalAppDataDir
            if ($local) { $base = Join-Path $local 'darner' }
        }
        if (-not $base) { throw "找不到 LOCALAPPDATA，无法定位 Darner 的 mods 目录。" }
        $modsDir = Join-Path $base 'mods'
        return @{
            Root = $dir
            ModsDir = $modsDir
            Kind = 'Darner 原生 mods'
            DisableNativeMods = $false
            WarnNoMods = $false
            OtherViseAsi = @(Get-OtherVisePaths $dir $modsDir)
        }
    }

    # 通用启动器：目录下已有 mods 文件夹
    if (Test-Path -LiteralPath (Join-Path $dir 'mods') -PathType Container) {
        $modsDir = Join-Path $dir 'mods'
        return @{
            Root = $dir
            ModsDir = $modsDir
            Kind = '启动器原生 mods（ViceHook / LARP 原生）'
            DisableNativeMods = $false
            WarnNoMods = $false
            OtherViseAsi = @(Get-OtherVisePaths $dir $modsDir)
        }
    }

    throw ("没检测到启动器使用的是 VISE 还是原生 mods 加载器。请选择启动器文件夹：VODKA / Vodka Continued 根目录（有 vodka.exe 或 vodka-continued.exe）、LarpCity 的 Larp 或 Larp\bin、Tequila（龙舌兰）根目录、VIctory、Darner 等。")
}

function Resolve-AutoTarget([string]$Selected) {
    if (-not (Test-Path -LiteralPath $Selected -PathType Container)) {
        throw ("目录不存在: {0}" -f $Selected)
    }
    $dir = (Resolve-Path -LiteralPath $Selected).Path
    Assert-NotCoroqTarget $dir
    $leaf = Split-Path -Leaf $dir

    if ($leaf -ieq 'plugins') {
        $runner = Get-ViseRunnerDir $dir
        if ($runner) {
            return @{ Mode = 'vise'; Target = $runner; Note = ("检测到启动器使用 VISE 加载器（运行器: {0}）" -f $runner) }
        }
        throw "选到的是 plugins 文件夹，但没检测到 VISE 加载器。请重新选择启动器文件夹（有启动器 exe 的目录，或 LarpCity 的 Larp 目录）。"
    }

    if ($leaf -ieq 'mods') {
        $root = Split-Path -Parent $dir
        $vrunner = Get-ViseRunnerDir $root
        if ($vrunner) {
            return @{ Mode = 'vise'; Target = $vrunner; Note = '检测到该启动器使用 VISE 加载器，按 VISE 安装' }
        }
        $nt = Resolve-NativeTargets $dir
        return @{ Mode = 'native'; Target = $dir; Native = $nt; Note = ("检测到启动器使用原生 mods 加载（{0}）" -f $nt.Kind) }
    }

    $vrunner = Get-ViseRunnerDir $dir
    if ($vrunner) {
        $brand = ''
        if (Get-LmbRootForRunner $vrunner) { $brand = '（LMB）' }
        elseif (Test-VodkaExe $vrunner) { $brand = '（VODKA / Vodka Continued）' }
        elseif (Test-Path -LiteralPath (Join-Path $vrunner 'larp.exe') -PathType Leaf) { $brand = '（LarpCity）' }
        elseif (Test-Path -LiteralPath (Join-Path $vrunner 'victory.exe') -PathType Leaf) { $brand = '（VIctory）' }
        elseif (Test-Path -LiteralPath (Join-Path $vrunner 'darner.exe') -PathType Leaf) { $brand = '（Darner）' }
        return @{ Mode = 'vise'; Target = $vrunner; Note = ("检测到启动器使用 VISE 加载器{0}" -f $brand) }
    }

    $nt = Resolve-NativeTargets $dir
    return @{ Mode = 'native'; Target = $dir; Native = $nt; Note = ("检测到启动器使用原生 mods 加载（{0}）" -f $nt.Kind) }
}

function Install-NativeTarget([hashtable]$t) {
    Show-Info ("启动器目录: {0}" -f $t.Root)
    Show-Info ("mods 目录  : {0}" -f $t.ModsDir)
    Show-Info "安装方式  : 原生 mods（ViceHook / LARP 原生加载）"
    Show-Info ("识别类型  : {0}" -f $t.Kind)
    if ($t.DisableNativeMods) {
        Show-Warn "启动器配置里禁用了原生 mods（disableNativeMods=true）；请到启动器设置里开启原生 mods，否则 GtaSub 不会加载。"
    }
    if ($t.WarnNoMods) {
        $noMods = [Environment]::GetEnvironmentVariable('LARP_NO_MODS')
        if (-not $noMods) { $noMods = [Environment]::GetEnvironmentVariable('LARP_NO_MODS', 'User') }
        if ($noMods -eq '1') {
            Show-Warn "检测到环境变量 LARP_NO_MODS=1，LARP 的原生 mods 加载被关闭；请删除这个环境变量再启动游戏。"
        }
    }
    Show-Info ""

    Disable-OtherLoaderAsi @($t.OtherViseAsi) 'VISE'

    if ($t.IsTequila) {
        Install-TequilaNativeTarget $t
        return
    }

    if ($t.Kind -like 'VODKA 原生 mods*') {
        Install-BundledViceHook $t.ModsDir
    }

    $appDir = Join-Path $t.ModsDir 'GtaSub'
    $asiPath = Join-Path $t.ModsDir 'GtaSub.asi'
    $loaderPath = Join-Path $t.ModsDir 'GtaSubLoader.dll'
    Install-AppFolder $appDir
    Copy-AsiFile $asiPath
    # 通用原生加载入口：部分启动器（如 Tequila / LARP 系）看到 ViceHook.dll 后会把同目录 .asi
    # 交给 ViceHook 加载；但同目录 .dll 仍由启动器自己加载。放一份改名为 .dll 的自启动入口，
    # 即使 ViceHook 不扫 GtaSub.asi，启动器也会直接加载它拉起引擎。双份同时加载时 ASI 内部单例只留一份。
    Copy-AsiFile $loaderPath
    Verify-Install $appDir $asiPath
    if (-not (Test-Path -LiteralPath $loaderPath -PathType Leaf)) {
        throw ("原生加载入口复制失败: {0}" -f $loaderPath)
    }

    Warn-OldEnvVars

    Show-Info ""
    Show-Success "原生 mods 安装成功"
    Show-Info ("程序目录 : {0}" -f $appDir)
    Show-Info ("插件文件 : {0}" -f $asiPath)
    Show-Info ("原生加载入口 : {0}" -f $loaderPath)
    Show-Info ("状态文件 : {0}" -f (Join-Path $t.ModsDir 'AudioProbe.state'))
    if ($t.Kind -like 'VODKA 原生 mods*') {
        Show-Info "请先退出游戏，再启动启动器；到 Mods 页确认当前档案里的 ViceHook.dll、GtaSub.asi、GtaSubLoader.dll 已开启。"
    } else {
        Show-Info "请先退出游戏，再启动启动器；如果启动器有模组页，确认 GtaSub.asi、GtaSubLoader.dll 已开启。"
    }
}

function Install-Native([string]$Selected) {
    $t = Resolve-NativeTargets $Selected
    Install-NativeTarget $t
}

function Install-Vise([string]$Selected) {
    $t = Resolve-ViseTargets $Selected
    $lmbRoot = Get-LmbRootForRunner $t.Root
    if ($lmbRoot) {
        Show-Info ("识别到 LMB 启动器: {0}" -f $lmbRoot)
        Repair-LmbViseLayout $lmbRoot
        $t = Resolve-ViseTargets $Selected
    }
    Show-Info ("运行器目录: {0}" -f $t.Root)
    Show-Info ("插件目录  : {0}" -f $t.PluginDir)
    Show-Info "安装方式  : VISE 加载器（plugins）"
    Show-Info ""

    $otherPaths = @()
    foreach ($modsDir in @(Get-NativeModsDirsForRunner $t.Root)) {
        if ($modsDir) { $otherPaths += (Join-Path $modsDir 'GtaSub.asi') }
    }
    if ((Split-Path -Leaf $t.Root) -ieq 'bin') {
        $otherPaths += (Join-Path (Split-Path -Parent $t.Root) 'mods\GtaSub.asi')
    }
    Disable-OtherLoaderAsi @($otherPaths | Select-Object -Unique) '原生 mods（ViceHook / LARP 原生）'

    $asiPath = Join-Path $t.PluginDir 'GtaSub.asi'
    Install-AppFolder $t.AppDir
    Copy-AsiFile $asiPath
    Verify-Install $t.AppDir $asiPath
    Warn-OldEnvVars

    Show-Info ""
    Show-Success "VISE 安装成功"
    Show-Info ("程序目录 : {0}" -f $t.AppDir)
    Show-Info ("插件文件 : {0}" -f $asiPath)
    Show-Info ("状态文件 : {0}" -f (Join-Path $t.PluginDir 'AudioProbe.state'))
    Show-Info "请先退出游戏再启动；VISE 会从 plugins 加载 GtaSub.asi，GtaSub 程序会自动拉起。"
}

function Select-FolderDialog([string]$Description) {
    Add-Type -AssemblyName System.Windows.Forms | Out-Null
    $dlg = New-Object System.Windows.Forms.FolderBrowserDialog
    $dlg.Description = $Description
    $dlg.ShowNewFolderButton = $false
    $res = $dlg.ShowDialog()
    if ($res -eq [System.Windows.Forms.DialogResult]::OK) {
        return $dlg.SelectedPath
    }
    return $null
}

function Set-GuiFolder([string]$Folder) {
    $script:SelectedFolder = $Folder
    $script:Detected = $null
    $script:GuiPathBox.Text = $Folder
    $script:GuiLogBox.Clear()
    $script:GuiLoaderLabel.ForeColor = [System.Drawing.Color]::FromArgb(90, 90, 90)
    $script:GuiLoaderLabel.Text = '加载方式：正在检测...'
    $script:GuiTargetLabel.Text = '安装目标：—'
    $script:GuiInstallBtn.Text = '开始安装'
    $script:GuiInstallBtn.Enabled = $false
    $script:GuiInstallBtn.BackColor = [System.Drawing.Color]::FromArgb(176, 182, 190)
    $script:GuiInstallBtn.ForeColor = [System.Drawing.Color]::White
    try { [System.Windows.Forms.Application]::DoEvents() } catch {}
    try {
        $det = Resolve-AutoTarget $Folder
        $script:Detected = $det
        $note = $det.Note -replace '^检测到启动器使用', '加载方式：'
        $script:GuiLoaderLabel.Text = $note
        $script:GuiLoaderLabel.ForeColor = [System.Drawing.Color]::FromArgb(0, 112, 64)
        if ($det.Mode -eq 'vise') {
            $script:GuiTargetLabel.Text = ('安装目标：' + $det.Target)
            Show-Info ('启动器文件夹: ' + $Folder)
            Show-Info ('运行器目录  : ' + $det.Target)
            Show-Info '安装方式    : VISE（plugins）'
        } else {
            $script:GuiTargetLabel.Text = ('安装目标：' + $det.Native.ModsDir)
            Show-Info ('启动器文件夹: ' + $Folder)
            Show-Info ('mods 目录   : ' + $det.Native.ModsDir)
            Show-Info ('识别类型    : ' + $det.Native.Kind)
        }
        Show-Info '确认无误后点「开始安装」。'
        $script:GuiInstallBtn.BackColor = [System.Drawing.Color]::FromArgb(0, 120, 78)
        $script:GuiInstallBtn.ForeColor = [System.Drawing.Color]::White
        $script:GuiInstallBtn.Enabled = $true
    } catch {
        $errMsg = $_.Exception.Message
        if ($errMsg.StartsWith('Coroq 启动器')) {
            $script:GuiLoaderLabel.Text = '检测到 Coroq 启动器：不能直接安装 GtaSub.asi，请看下方提示'
            $script:GuiLoaderLabel.ForeColor = [System.Drawing.Color]::FromArgb(190, 110, 0)
            $script:GuiTargetLabel.Text = '安装目标：—（Coroq 需按提示手动安装 ViceHook）'
            Append-GuiLog ('[提示] ' + $errMsg)
            try {
                [System.Windows.Forms.MessageBox]::Show(
                    $errMsg,
                    'Coroq 启动器安装提示',
                    [System.Windows.Forms.MessageBoxButtons]::OK,
                    [System.Windows.Forms.MessageBoxIcon]::Information
                ) | Out-Null
            } catch {}
        } else {
            $script:GuiLoaderLabel.Text = ('未识别：' + $errMsg)
            $script:GuiLoaderLabel.ForeColor = [System.Drawing.Color]::FromArgb(190, 40, 40)
            $script:GuiTargetLabel.Text = '安装目标：—'
            Append-GuiLog ('[提示] ' + $errMsg)
        }
        $script:GuiInstallBtn.Enabled = $false
        $script:GuiInstallBtn.BackColor = [System.Drawing.Color]::FromArgb(176, 182, 190)
    }
}

function Show-InstallerGui([string]$InitialTarget) {
    Add-Type -AssemblyName System.Windows.Forms
    Add-Type -AssemblyName System.Drawing
    [System.Windows.Forms.Application]::EnableVisualStyles()
    try { [System.Windows.Forms.Application]::SetCompatibleTextRenderingDefault($false) } catch {}

    $script:GuiMode = $true
    $script:GuiInitialTarget = $InitialTarget
    $script:SelectedFolder = ''
    $script:Detected = $null

    $form = New-Object System.Windows.Forms.Form
    $script:GuiForm = $form
    $form.Text = 'GtaSub 原生版安装器'
    $form.StartPosition = 'CenterScreen'
    $form.FormBorderStyle = 'FixedSingle'
    $form.MaximizeBox = $false
    $form.ShowIcon = $false
    $form.ClientSize = New-Object System.Drawing.Size(720, 560)
    $form.BackColor = [System.Drawing.Color]::FromArgb(245, 247, 250)
    $form.Font = New-Object System.Drawing.Font('Microsoft YaHei UI', 9.5)

    $fontSub = New-Object System.Drawing.Font('Microsoft YaHei UI', 9)
    $fontBold = New-Object System.Drawing.Font('Microsoft YaHei UI', 10, [System.Drawing.FontStyle]::Bold)
    $fontLog = New-Object System.Drawing.Font('Microsoft YaHei UI', 9)

    $header = New-Object System.Windows.Forms.Panel
    $header.Location = New-Object System.Drawing.Point(0, 0)
    $header.Size = New-Object System.Drawing.Size(720, 84)
    $header.BackColor = [System.Drawing.Color]::FromArgb(21, 31, 50)

    $lblTitle = New-Object System.Windows.Forms.Label
    $lblTitle.Text = 'GtaSub 原生版安装器'
    $lblTitle.ForeColor = [System.Drawing.Color]::White
    $lblTitle.Font = New-Object System.Drawing.Font('Microsoft YaHei UI', 16, [System.Drawing.FontStyle]::Bold)
    $lblTitle.AutoSize = $true
    $lblTitle.BackColor = [System.Drawing.Color]::Transparent
    $lblTitle.Location = New-Object System.Drawing.Point(26, 14)

    $lblSub = New-Object System.Windows.Forms.Label
    $lblSub.Text = '选一次启动器文件夹，自动识别 VISE / ViceHook 并安装'
    $lblSub.ForeColor = [System.Drawing.Color]::FromArgb(190, 200, 215)
    $lblSub.Font = $fontSub
    $lblSub.AutoSize = $true
    $lblSub.BackColor = [System.Drawing.Color]::Transparent
    $lblSub.Location = New-Object System.Drawing.Point(28, 49)

    $header.Controls.Add($lblTitle)
    $header.Controls.Add($lblSub)

    $lblStep = New-Object System.Windows.Forms.Label
    $lblStep.Text = '1. 选择启动器文件夹'
    $lblStep.Font = $fontBold
    $lblStep.AutoSize = $true
    $lblStep.Location = New-Object System.Drawing.Point(26, 102)

    $pathBox = New-Object System.Windows.Forms.TextBox
    $script:GuiPathBox = $pathBox
    $pathBox.Location = New-Object System.Drawing.Point(26, 128)
    $pathBox.Size = New-Object System.Drawing.Size(542, 28)
    $pathBox.ReadOnly = $true
    $pathBox.BackColor = [System.Drawing.Color]::White
    $pathBox.BorderStyle = 'FixedSingle'

    $btnChoose = New-Object System.Windows.Forms.Button
    $script:GuiChooseBtn = $btnChoose
    $btnChoose.Text = '选择文件夹...'
    $btnChoose.Location = New-Object System.Drawing.Point(578, 126)
    $btnChoose.Size = New-Object System.Drawing.Size(116, 32)
    $btnChoose.UseVisualStyleBackColor = $true
    $btnChoose.Cursor = [System.Windows.Forms.Cursors]::Hand

    $lblHint = New-Object System.Windows.Forms.Label
    $lblHint.Text = "支持 VODKA、LarpCity / LARP、LMB、Tequila（龙舌兰）、VIctory、Darner 等启动器。`r`nCoroq 用户选中 Coroq 文件夹时会弹出 ViceHook 手动安装提示；安装器会按实际加载方式自动安装。"
    $lblHint.Font = $fontSub
    $lblHint.ForeColor = [System.Drawing.Color]::FromArgb(105, 112, 124)
    $lblHint.AutoSize = $false
    $lblHint.Location = New-Object System.Drawing.Point(26, 162)
    $lblHint.Size = New-Object System.Drawing.Size(668, 34)

    $lblResult = New-Object System.Windows.Forms.Label
    $lblResult.Text = '检测结果'
    $lblResult.Font = $fontBold
    $lblResult.AutoSize = $true
    $lblResult.Location = New-Object System.Drawing.Point(26, 204)

    $loaderLabel = New-Object System.Windows.Forms.Label
    $script:GuiLoaderLabel = $loaderLabel
    $loaderLabel.Text = '加载方式：尚未选择启动器文件夹'
    $loaderLabel.ForeColor = [System.Drawing.Color]::FromArgb(105, 112, 124)
    $loaderLabel.Font = New-Object System.Drawing.Font('Microsoft YaHei UI', 9.5, [System.Drawing.FontStyle]::Bold)
    $loaderLabel.AutoSize = $false
    $loaderLabel.Location = New-Object System.Drawing.Point(26, 228)
    $loaderLabel.Size = New-Object System.Drawing.Size(668, 42)

    $targetLabel = New-Object System.Windows.Forms.Label
    $script:GuiTargetLabel = $targetLabel
    $targetLabel.Text = '安装目标：—'
    $targetLabel.ForeColor = [System.Drawing.Color]::FromArgb(70, 78, 92)
    $targetLabel.AutoSize = $false
    $targetLabel.Location = New-Object System.Drawing.Point(26, 274)
    $targetLabel.Size = New-Object System.Drawing.Size(668, 24)

    $lblLogTitle = New-Object System.Windows.Forms.Label
    $lblLogTitle.Text = '安装日志'
    $lblLogTitle.Font = $fontBold
    $lblLogTitle.AutoSize = $true
    $lblLogTitle.Location = New-Object System.Drawing.Point(26, 306)

    $txtLog = New-Object System.Windows.Forms.TextBox
    $script:GuiLogBox = $txtLog
    $txtLog.Location = New-Object System.Drawing.Point(26, 330)
    $txtLog.Size = New-Object System.Drawing.Size(668, 158)
    $txtLog.Multiline = $true
    $txtLog.ReadOnly = $true
    $txtLog.ScrollBars = 'Vertical'
    $txtLog.BackColor = [System.Drawing.Color]::White
    $txtLog.BorderStyle = 'FixedSingle'
    $txtLog.Font = $fontLog

    $btnInstall = New-Object System.Windows.Forms.Button
    $script:GuiInstallBtn = $btnInstall
    $btnInstall.Text = '开始安装'
    $btnInstall.Location = New-Object System.Drawing.Point(490, 506)
    $btnInstall.Size = New-Object System.Drawing.Size(110, 38)
    $btnInstall.Enabled = $false
    $btnInstall.FlatStyle = 'Flat'
    $btnInstall.FlatAppearance.BorderSize = 0
    $btnInstall.BackColor = [System.Drawing.Color]::FromArgb(176, 182, 190)
    $btnInstall.ForeColor = [System.Drawing.Color]::White
    $btnInstall.Font = New-Object System.Drawing.Font('Microsoft YaHei UI', 10, [System.Drawing.FontStyle]::Bold)
    $btnInstall.Cursor = [System.Windows.Forms.Cursors]::Hand

    $btnClose = New-Object System.Windows.Forms.Button
    $btnClose.Text = '退出'
    $btnClose.Location = New-Object System.Drawing.Point(610, 506)
    $btnClose.Size = New-Object System.Drawing.Size(84, 38)
    $btnClose.UseVisualStyleBackColor = $true
    $btnClose.Cursor = [System.Windows.Forms.Cursors]::Hand

    $form.Controls.AddRange(@(
        $header, $lblStep, $pathBox, $btnChoose, $lblHint, $lblResult,
        $loaderLabel, $targetLabel, $lblLogTitle, $txtLog, $btnInstall, $btnClose
    ))

    $btnChoose.Add_Click({
        try {
            $dlg = New-Object System.Windows.Forms.FolderBrowserDialog
            $dlg.Description = '请选择启动器文件夹：VODKA / Vodka Continued 选有 vodka.exe 或 vodka-continued.exe 的目录；LarpCity 选 Larp 或 Larp\bin；LMB 选有 larp.exe 的根目录；Tequila（龙舌兰）选有 tequila-launcher.exe 或 tequila.exe 的根目录；VIctory / Darner 选有启动器 exe 的目录。'
            $dlg.ShowNewFolderButton = $false
            if ($script:SelectedFolder -and (Test-Path -LiteralPath $script:SelectedFolder)) {
                $dlg.SelectedPath = $script:SelectedFolder
            }
            if ($dlg.ShowDialog($script:GuiForm) -eq [System.Windows.Forms.DialogResult]::OK) {
                Set-GuiFolder $dlg.SelectedPath
            }
        } catch {
            [System.Windows.Forms.MessageBox]::Show(
                ("选择文件夹失败：`r`n" + $_.Exception.Message),
                'GtaSub 安装器',
                [System.Windows.Forms.MessageBoxButtons]::OK,
                [System.Windows.Forms.MessageBoxIcon]::Error
            ) | Out-Null
        }
    })

    $btnInstall.Add_Click({
        if (-not $script:Detected) { return }
        $script:GuiInstallBtn.Enabled = $false
        $script:GuiInstallBtn.BackColor = [System.Drawing.Color]::FromArgb(176, 182, 190)
        $script:GuiChooseBtn.Enabled = $false
        $script:GuiLogBox.Clear()
        Show-Info '开始安装...'
        Show-Info ''
        try { $script:GuiForm.Refresh(); [System.Windows.Forms.Application]::DoEvents() } catch {}
        try {
            $det = $script:Detected
            if ($det.Mode -eq 'vise') {
                Install-Vise $det.Target
                $installWhere = $det.Target
            } else {
                Install-NativeTarget $det.Native
                $installWhere = $det.Native.ModsDir
            }
            $msg = "GtaSub 已安装成功。`r`n`r`n安装位置：`r`n" + $installWhere + "`r`n`r`n请先退出游戏，再启动启动器。"
            [System.Windows.Forms.MessageBox]::Show(
                $msg,
                '安装完成',
                [System.Windows.Forms.MessageBoxButtons]::OK,
                [System.Windows.Forms.MessageBoxIcon]::Information
            ) | Out-Null
            $script:GuiInstallBtn.Text = '重新安装'
        } catch {
            Append-GuiLog ('[提示] 安装失败: ' + $_.Exception.Message)
            [System.Windows.Forms.MessageBox]::Show(
                ("安装失败：`r`n`r`n" + $_.Exception.Message),
                '安装失败',
                [System.Windows.Forms.MessageBoxButtons]::OK,
                [System.Windows.Forms.MessageBoxIcon]::Error
            ) | Out-Null
        } finally {
            $script:GuiInstallBtn.Enabled = $true
            $script:GuiInstallBtn.BackColor = [System.Drawing.Color]::FromArgb(0, 120, 78)
            $script:GuiChooseBtn.Enabled = $true
        }
    })

    $btnClose.Add_Click({
        $script:GuiForm.Close()
    })

    $form.Add_Shown({
        if ($script:GuiInitialTarget) {
            Set-GuiFolder $script:GuiInitialTarget
        }
    })

    [System.Windows.Forms.Application]::Run($form)
    $script:GuiMode = $false
}

# ================= 命令行/静默模式（测试或脚本调用） =================
if ($Cli -or $Silent -or $Mode) {
    try {
        Test-SourcePackage
        if ($Mode -eq 'vodka') { $Mode = 'native' }

        $running = Get-Process -Name GtaSubNative -ErrorAction SilentlyContinue
        if ($running) {
            Show-Warn "检测到 GtaSubNative 正在运行；建议先退出游戏再安装，否则文件可能被占用。"
        }

        $autoMode = -not $Mode
        if (-not $Target) {
            if ($autoMode) {
                $desc = "请选择启动器文件夹：VODKA / Vodka Continued 选有 vodka.exe 或 vodka-continued.exe 的文件夹；LarpCity 选 Larp 或 Larp\bin；Tequila（龙舌兰）选有 tequila-launcher.exe / tequila.exe 的根目录；VIctory / Darner 选有对应启动器 exe 的文件夹。"
            } elseif ($Mode -eq 'vise') {
                $desc = "选择 VISE 所在运行器目录（可以看到 plugins、xinput1_4.dll 或 vise 相关文件）。LarpCity 是 Larp\bin，VODKA / Vodka Continued 是 vodka.exe 或 vodka-continued.exe 所在目录。"
            } else {
                $desc = "选择启动器文件夹：VODKA / Vodka Continued 根目录、LarpCity 的 Larp 或 Larp\bin、Tequila（龙舌兰）根目录、VIctory、Darner，或有 mods 文件夹的启动器目录。"
            }
            $Target = Select-FolderDialog $desc
            if (-not $Target) {
                Show-Info "已取消安装。"
                exit 0
            }
        }

        $det = $null
        if ($autoMode) {
            $det = Resolve-AutoTarget $Target
            $Mode = $det.Mode
            $Target = $det.Target
            Write-Host ("检测结果: {0}" -f $det.Note) -ForegroundColor Cyan
            if ($det.Mode -eq 'native') {
                Show-Info ("目标 mods 目录: {0}" -f $det.Native.ModsDir)
            } else {
                Show-Info ("目标运行器目录: {0}" -f $Target)
            }
            if (-not $Silent) {
                $confirm = Read-Host "按回车开始安装；输入 N 取消"
                if ($confirm -match '^[Nn]') {
                    Show-Info "已取消安装。"
                    exit 0
                }
            }
        }

        if ($Mode -eq 'vise') {
            Install-Vise $Target
        } elseif ($det -and $det.Mode -eq 'native') {
            Install-NativeTarget $det.Native
        } else {
            Install-Native $Target
        }
    } catch {
        Write-Host ("[安装失败] " + $_.Exception.Message) -ForegroundColor Red
        exit 1
    }
    exit 0
}

# ================= 图形界面模式（默认） =================
try {
    Show-InstallerGui -InitialTarget $Target
} catch {
    try {
        Add-Type -AssemblyName System.Windows.Forms | Out-Null
        [System.Windows.Forms.MessageBox]::Show(
            ("安装器界面启动失败：`r`n`r`n" + $_.Exception.Message),
            'GtaSub 安装器',
            [System.Windows.Forms.MessageBoxButtons]::OK,
            [System.Windows.Forms.MessageBoxIcon]::Error
        ) | Out-Null
    } catch {}
    exit 1
}