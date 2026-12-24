param(
    [string]$Out = "dist\GtaSubNative.exe"
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$csc = Join-Path $env:WINDIR "Microsoft.NET\Framework64\v4.0.30319\csc.exe"
if (-not (Test-Path -LiteralPath $csc)) {
    throw "找不到 .NET Framework csc.exe: $csc"
}

$outPath = Join-Path $root $Out
$outDir = Split-Path -Parent $outPath
if (-not (Test-Path -LiteralPath $outDir)) {
    New-Item -ItemType Directory -Force -Path $outDir | Out-Null
}

$refs = @(
    "System.dll",
    "System.Core.dll",
    "System.Drawing.dll",
    "System.Windows.Forms.dll",
    "System.Web.Extensions.dll",
    "System.Management.dll",
    "System.ServiceProcess.dll"
) | ForEach-Object { "/r:C:\Windows\Microsoft.NET\Framework64\v4.0.30319\$_" }

$sources = @(
    "native\GtaSubNative.cs",
    "native\UiTabsNative.cs",
    "native\GtaSubUpdate.cs",
    "native\uiexp\UiScale.cs",
    "native\uiexp\Theme2.cs"
) | ForEach-Object { Join-Path $root $_ }

$cscArgs = @("/nologo", "/unsafe", "/optimize+", "/target:winexe", "/platform:x64", "/define:NATIVE_BUILD", "/out:$outPath") + $refs + $sources
& $csc @cscArgs
if ($LASTEXITCODE -ne 0) {
    throw "csc 编译失败: $LASTEXITCODE"
}
Write-Host "已生成 $outPath"