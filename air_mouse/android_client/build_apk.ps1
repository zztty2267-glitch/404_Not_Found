<#
.SYNOPSIS
ConvenientBox Android 原生客户端本地构建与环境检查脚本。

.EXAMPLE
.\build_apk.ps1 -CheckOnly
.\build_apk.ps1
#>
[CmdletBinding()]
param(
    [switch]$CheckOnly,
    [switch]$Release
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$ProjectDir = $PSScriptRoot
$JavaCmd = Get-Command java -ErrorAction SilentlyContinue
$GradleCmd = Get-Command gradle -ErrorAction SilentlyContinue
$SdkDir = if ($env:ANDROID_HOME) {
    $env:ANDROID_HOME
} elseif ($env:ANDROID_SDK_ROOT) {
    $env:ANDROID_SDK_ROOT
} elseif (Test-Path "$env:LOCALAPPDATA\Android\Sdk") {
    "$env:LOCALAPPDATA\Android\Sdk"
} else {
    ""
}

Write-Output "=== ConvenientBox Android 客户端构建环境体检 ==="
Write-Output ("  JDK (java)   : {0}" -f $(if ($JavaCmd) { $JavaCmd.Source } else { "未安装" }))
Write-Output ("  Gradle       : {0}" -f $(if ($GradleCmd) { $GradleCmd.Source } else { "未安装" }))
Write-Output ("  Android SDK  : {0}" -f $(if ($SdkDir) { $SdkDir } else { "未安装" }))

$Missing = @()
if (-not $JavaCmd) { $Missing += "JDK 17" }
if (-not $GradleCmd) { $Missing += "Gradle 8.7" }
if (-not $SdkDir) { $Missing += "Android SDK (API 35)" }

if ($Missing.Count -gt 0) {
    Write-Output ""
    Write-Output ("[提示] 本机缺少以下 Android 构建环境: {0}" -f ($Missing -join ", "))
    Write-Output "你有两种简便方式获取 APK:"
    Write-Output "  方式 1 (零本地安装推荐): 将本仓库推送到 GitHub 后，在 Actions 页面手动运行 'Build Android AirMouse APK'，1~2 分钟直接下载 ConvenientBox-AirMouse-debug.apk。"
    Write-Output "  方式 2 (本机安装编译):   安装 Android Studio (或 winget install Microsoft.OpenJDK.17 + Gradle 8.7 + Android SDK Platform 35) 后重新运行 .\build_apk.ps1。"
    if ($CheckOnly) {
        exit 0
    }
    exit 1
}

if ($CheckOnly) {
    Write-Output "[就绪] 本地环境完整，可运行 .\build_apk.ps1 直接编译 APK。"
    exit 0
}

Push-Location $ProjectDir
try {
    $task = if ($Release) { "assembleRelease" } else { "assembleDebug" }
    & gradle testDebugUnitTest $task --no-daemon
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    $apkRel = if ($Release) { "app\build\outputs\apk\release\app-release-unsigned.apk" } else { "app\build\outputs\apk\debug\app-debug.apk" }
    Write-Output ("[完成] APK 已生成: {0}" -f (Join-Path $ProjectDir $apkRel))
} finally {
    Pop-Location
}
