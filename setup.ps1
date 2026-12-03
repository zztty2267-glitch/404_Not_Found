<#
.SYNOPSIS
ConvenientBox 环境诊断、PowerShell 别名配置与开机自启安装向导。

.EXAMPLE
.\setup.ps1
.\setup.ps1 -InstallProfile -InstallStartup
.\setup.ps1 -InstallAhk
#>
[CmdletBinding()]
param(
    [switch]$InstallAhk,
    [switch]$InstallProfile,
    [switch]$InstallStartup,
    [switch]$DesktopShortcuts
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$RootDir = $PSScriptRoot

Write-Host "=== ConvenientBox 环境检测与配置向导 ===" -ForegroundColor Cyan

# 1. 检测 Python 及核心包
$pythonCmd = Get-Command python -ErrorAction SilentlyContinue
if ($pythonCmd) {
    $pyVer = & python --version 2>&1
    Write-Host "[OK] Python: $pyVer ($($pythonCmd.Source))" -ForegroundColor Green
    $pkgCheck = & python -c "import PIL, pyperclip, tkinter; print('OK')" 2>&1
    if ($pkgCheck -eq "OK") {
        Write-Host "[OK] Python 依赖库 (Pillow, pyperclip, tkinter) 已就绪" -ForegroundColor Green
        & python (Join-Path $RootDir "python\sync_ahk_config.py")
    } else {
        Write-Host "[WARN] 部分 Python 依赖缺失，可执行: python -m pip install pillow pyperclip" -ForegroundColor Yellow
    }
} else {
    Write-Host "[WARN] 未检测到 Python，剪贴板/秒记/截图压缩脚本将无法运行。" -ForegroundColor Yellow
}

# 2. 检测 AutoHotkey v2
$ahkPaths = @(
    "$env:ProgramFiles\AutoHotkey\v2\AutoHotkey64.exe",
    "$env:ProgramFiles\AutoHotkey\v2\AutoHotkey32.exe",
    "$env:LocalAppData\Programs\AutoHotkey\v2\AutoHotkey64.exe"
)
$ahkExe = $ahkPaths | Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1

if (-not $ahkExe -and $InstallAhk) {
    Write-Host "正在通过 winget 安装 AutoHotkey v2..." -ForegroundColor Cyan
    & winget install --id AutoHotkey.AutoHotkey -e --accept-source-agreements --accept-package-agreements
    $ahkExe = $ahkPaths | Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
}

if ($ahkExe) {
    Write-Host "[OK] AutoHotkey v2: $ahkExe" -ForegroundColor Green
} else {
    Write-Host "[INFO] 未检测到 AutoHotkey v2。如需全局热键/置顶/CapsLock改造/短语展开，请运行:" -ForegroundColor Yellow
    Write-Host "       .\setup.ps1 -InstallAhk   或   winget install AutoHotkey.AutoHotkey" -ForegroundColor White
}

# 3. 初始化个人本地配置文件（如果不存在则不强行覆盖，仅提示）
$localCfg = Join-Path $RootDir "config.local.json"
if (-not (Test-Path -LiteralPath $localCfg)) {
    Write-Host "[INFO] 如需自定义邮箱/地址/代理/笔记目录，可复制 config.local.example.json 为 config.local.json" -ForegroundColor Gray
}

# 4. 安装 PowerShell Profile 快捷命令别名
if ($InstallProfile) {
    $profileDir = Split-Path -Parent $PROFILE
    if (-not (Test-Path -LiteralPath $profileDir)) {
        New-Item -ItemType Directory -Path $profileDir -Force | Out-Null
    }
    if (-not (Test-Path -LiteralPath $PROFILE)) {
        New-Item -ItemType File -Path $PROFILE -Force | Out-Null
    }

    $beginMark = "# >>> ConvenientScript Aliases >>>"
    $endMark = "# <<< ConvenientScript Aliases <<<"
    $block = @"
$beginMark
function cbox     { & "$RootDir\cbox.ps1" @args }
function portkill { & "$RootDir\powershell\portkill.ps1" @args }
function scene    { & "$RootDir\powershell\scene-mode.ps1" @args }
function organize { & "$RootDir\powershell\organize-downloads.ps1" @args }
function purify   { & python "$RootDir\python\clipboard_purifier.py" @args }
function qnote    { & python "$RootDir\python\quick_capture.py" @args }
function ssopt    { & python "$RootDir\python\screenshot_optimizer.py" @args }
$endMark
"@

    $currentProfile = Get-Content -Path $PROFILE -Raw -ErrorAction SilentlyContinue
    if ($null -eq $currentProfile) { $currentProfile = "" }
    $pattern = "(?s)$([regex]::Escape($beginMark)).*?$([regex]::Escape($endMark))"
    if ($currentProfile -match $pattern) {
        $updated = [regex]::Replace($currentProfile, $pattern, $block)
    } else {
        $sep = if ($currentProfile -and -not $currentProfile.EndsWith("`n")) { "`r`n`r`n" } else { "`r`n" }
        $updated = "$currentProfile$sep$block`r`n"
    }
    Set-Content -Path $PROFILE -Value $updated -Encoding UTF8
    Write-Host "[OK] 已写入 PowerShell 快捷命令至 $PROFILE (cbox, portkill, scene, organize, purify, qnote, ssopt)" -ForegroundColor Green
}

# 5. 创建快捷方式辅助函数
function New-AppShortcut {
    param(
        [string]$ShortcutPath,
        [string]$TargetPath,
        [string]$Arguments = "",
        [string]$WorkingDirectory = $RootDir,
        [int]$WindowStyle = 1,
        [string]$Description = ""
    )
    $wsh = New-Object -ComObject WScript.Shell
    $sc = $wsh.CreateShortcut($ShortcutPath)
    $sc.TargetPath = $TargetPath
    $sc.Arguments = $Arguments
    $sc.WorkingDirectory = $WorkingDirectory
    $sc.WindowStyle = $WindowStyle
    if ($Description) { $sc.Description = $Description }
    $sc.Save()
}

# 6. 配置开机自启快捷方式
if ($InstallStartup) {
    $startupDir = [Environment]::GetFolderPath("Startup")
    $ahkMain = Join-Path $RootDir "ahk\ConvenientSuite.ahk"
    if ($ahkExe) {
        $lnk = Join-Path $startupDir "ConvenientBox 热键套件.lnk"
        New-AppShortcut -ShortcutPath $lnk -TargetPath $ahkExe -Arguments "`"$ahkMain`"" -Description "ConvenientBox AutoHotkey v2 效率套件"
        Write-Host "[OK] 已添加 AHK 效率套件到开机自启: $lnk" -ForegroundColor Green
    } else {
        Write-Host "[WARN] 未安装 AutoHotkey v2，跳过添加 AHK 开机自启快捷方式。" -ForegroundColor Yellow
    }
}

# 7. 生成桌面快捷方式（即使暂未装 AHK 也可一键呼出工具箱、秒记与切代理）
if ($DesktopShortcuts) {
    $desktop = [Environment]::GetFolderPath("Desktop")
    $pyw = Get-Command pythonw -ErrorAction SilentlyContinue
    $pyTarget = if ($pyw) { $pyw.Source } else { "python.exe" }

    New-AppShortcut -ShortcutPath (Join-Path $desktop "ConvenientBox 工具箱.lnk") `
        -TargetPath $pyTarget `
        -Arguments "`"$(Join-Path $RootDir 'python\toolbox_app.py')`"" `
        -WindowStyle 7 -Description "打开 ConvenientBox 统一效率工具箱控制中心"

    New-AppShortcut -ShortcutPath (Join-Path $desktop "ConvenientBox 秒记灵感.lnk") `
        -TargetPath $pyTarget `
        -Arguments "`"$(Join-Path $RootDir 'python\quick_capture.py')`"" `
        -WindowStyle 7 -Description "快速记录灵感与待办到 Markdown"

    New-AppShortcut -ShortcutPath (Join-Path $desktop "ConvenientBox 切换系统代理.lnk") `
        -TargetPath "powershell.exe" `
        -Arguments "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$(Join-Path $RootDir 'powershell\scene-mode.ps1')`" proxy toggle" `
        -WindowStyle 7 -Description "一键开关系统代理并刷新 DNS"

    Write-Host "[OK] 已在桌面生成 ConvenientBox 工具箱、秒记灵感与切换系统代理快捷方式。" -ForegroundColor Green
}

Write-Host "`n提示：可传入 -InstallProfile 安装终端快捷命令，-InstallStartup 配置开机自启，-DesktopShortcuts 生成桌面快捷方式。" -ForegroundColor Gray
