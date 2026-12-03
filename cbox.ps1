<#
.SYNOPSIS
ConvenientBox 统一命令行总控入口 (cbox)。
无参数运行打开图形化工具箱主面板；传入子命令可直接调度任意内置工具。

.EXAMPLE
.\cbox.ps1
.\cbox.ps1 status
.\cbox.ps1 clean-downloads -DryRun
.\cbox.ps1 proxy toggle
.\cbox.ps1 port 8080
.\cbox.ps1 note "/t 整理桌面"
.\cbox.ps1 test
#>
[CmdletBinding()]
param(
    [Parameter(Position = 0)]
    [string]$Command = "ui",

    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]]$RestArgs
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$RootDir = $PSScriptRoot
$PyDir = Join-Path $RootDir "python"
$PsDir = Join-Path $RootDir "powershell"
if ($null -eq $RestArgs) { $RestArgs = @() }

function Show-CboxHelp {
    Write-Output @"

ConvenientBox (cbox) 统一命令行工具箱
==================================================
用法: cbox <命令> [参数...]

常用命令:
  ui                     打开 ConvenientBox 图形化工具箱面板（默认）
  status                 查看各模块与系统环境健康状态
  note ["内容"]          呼出秒记浮窗，或直接追加一条笔记（支持 "/t 待办"）
  purify [once|watch]    净化剪贴板（--once 单次净化 / --watch 后台监听链接）
  clean-downloads [...]  下载目录自动分拣（推荐先传 -DryRun 演练预览）
  optimize-shots [...]   截图转 WebP 瘦身（支持 --once / --watch / --dry-run）
  proxy [toggle|on|off|status]  一键切换系统代理并刷新 WinINet + DNS
  focus [分钟数|stop]    开启/关闭专注防休眠模式（允许息屏）
  port <端口号> [-Force] 端口占用排查与一键结束进程
  context-menu install|uninstall  安装/卸载资源管理器右键效率菜单
  ahk                    启动 AutoHotkey v2 桌面热键套件
  air-mouse [action]     手机空中飞鼠服务 (start|stop|qr|status|run)
  setup [...]            运行环境诊断与开机自启配置向导
  test                   一键运行全部 Python + PowerShell 自动化测试
  help                   显示本帮助信息

"@
}

function Start-ToolboxUi {
    $appScript = Join-Path $PyDir "toolbox_app.py"
    $pyw = Get-Command pythonw.exe -ErrorAction SilentlyContinue
    if ($pyw) {
        Start-Process -FilePath $pyw.Source -ArgumentList "`"$appScript`"" -WorkingDirectory $RootDir | Out-Null
    } else {
        Start-Process -FilePath "python.exe" -ArgumentList "`"$appScript`"" -WorkingDirectory $RootDir -WindowStyle Hidden | Out-Null
    }
}

switch ($Command.ToLowerInvariant()) {
    { $_ -in @("help", "-h", "--help", "/?") } {
        Show-CboxHelp
    }

    { $_ -in @("ui", "gui", "open") } {
        Start-ToolboxUi
    }

    "status" {
        $pyCheck = @"
import json, sys
sys.path.insert(0, r'$PyDir')
import toolbox_core
st = toolbox_core.collect_environment_status()
print(json.dumps(st.__dict__, ensure_ascii=False))
"@
        $rawJson = & python -c $pyCheck
        $st = $rawJson | ConvertFrom-Json
        $lines = @(
            "",
            "=== ConvenientBox 系统状态体检 ===",
            ("  Python 环境      : {0}" -f $st.python_version),
            ("  AutoHotkey v2    : {0}" -f $(if ($st.ahk_exe) { $st.ahk_exe } else { "未安装（运行 cbox setup -InstallAhk 安装）" })),
            ("  系统代理         : {0}" -f $(if ($st.proxy_enabled) { "已开启 ($($st.proxy_server))" } else { "直连关闭 (预设 $($st.proxy_server))" })),
            ("  专注防休眠       : {0}" -f $(if ($st.focus_active) { "运行中 (PID $($st.focus_pid))" } else { "未开启" })),
            ("  右键效率菜单     : {0}" -f $(if ($st.context_menu_installed) { "已安装" } else { "未安装" })),
            ("  下载定时任务     : {0}" -f $(if ($st.downloads_task_registered) { "已注册 (每日 12:30)" } else { "未注册" })),
            ("  个人覆盖配置     : {0}" -f $(if ($st.local_config_exists) { "已启用 config.local.json" } else { "使用默认 config.json" })),
            ("  截图监控目录     : {0}" -f $st.screenshots_dir),
            ("  手机空中飞鼠     : {0}" -f $(if ($st.air_mouse_watcher_pid) { "运行中 (PID $($st.air_mouse_watcher_pid))" } else { "未启动" })),
            ""
        )
        Write-Output ($lines -join "`n")
    }

    { $_ -in @("clean-downloads", "dl") } {
        & (Join-Path $PsDir "organize-downloads.ps1") @RestArgs
    }

    { $_ -in @("optimize-shots", "ss") } {
        $pyArgs = if ($RestArgs.Count -gt 0) { $RestArgs } else { @("--once") }
        & python (Join-Path $PyDir "screenshot_optimizer.py") @pyArgs
    }

    "purify" {
        if ($RestArgs.Count -eq 0 -or $RestArgs[0] -eq "once") {
            & python (Join-Path $PyDir "clipboard_purifier.py") --once
        } elseif ($RestArgs[0] -eq "watch") {
            & python (Join-Path $PyDir "clipboard_purifier.py") --watch
        } else {
            & python (Join-Path $PyDir "clipboard_purifier.py") @RestArgs
        }
    }

    "note" {
        $qcScript = Join-Path $PyDir "quick_capture.py"
        if ($RestArgs.Count -gt 0 -and -not $RestArgs[0].StartsWith("-")) {
            & python $qcScript --add ($RestArgs -join " ")
        } else {
            $pyw = Get-Command pythonw.exe -ErrorAction SilentlyContinue
            if ($pyw) {
                Start-Process -FilePath $pyw.Source -ArgumentList "`"$qcScript`"" -WorkingDirectory $RootDir | Out-Null
            } else {
                & python $qcScript @RestArgs
            }
        }
    }

    "proxy" {
        $sub = if ($RestArgs.Count -gt 0) { $RestArgs[0] } else { "toggle" }
        $extra = if ($RestArgs.Count -gt 1) { $RestArgs[1..($RestArgs.Count - 1)] } else { @() }
        & (Join-Path $PsDir "scene-mode.ps1") -Mode proxy -SubAction $sub @extra
    }

    "focus" {
        $sceneScript = Join-Path $PsDir "scene-mode.ps1"
        if ($RestArgs.Count -eq 0) {
            & $sceneScript -Mode focus-toggle
        } elseif ($RestArgs[0] -eq "stop") {
            & $sceneScript -Mode focus-stop
        } elseif ($RestArgs[0] -match '^\d+$') {
            & $sceneScript -Mode focus-toggle -Minutes ([int]$RestArgs[0])
        } else {
            & $sceneScript -Mode focus @RestArgs
        }
    }

    "port" {
        & (Join-Path $PsDir "portkill.ps1") @RestArgs
    }

    "context-menu" {
        $action = if ($RestArgs.Count -gt 0) { $RestArgs[0].ToLowerInvariant() } else { "install" }
        if ($action -eq "uninstall") {
            & (Join-Path $PsDir "context-menu\uninstall-context-menu.ps1")
        } else {
            & (Join-Path $PsDir "context-menu\install-context-menu.ps1")
        }
    }

    { $_ -in @("air-mouse", "airmouse", "mouse") } {
        $amAction = if ($RestArgs.Count -gt 0) { $RestArgs[0].ToLowerInvariant() } else { "status" }
        $amScript = Join-Path $PyDir "air_mouse_server.py"
        switch ($amAction) {
            "run" {
                $extra = if ($RestArgs.Count -gt 1) { $RestArgs[1..($RestArgs.Count - 1)] } else { @() }
                & python $amScript --watch @extra
            }
            "start" {
                $pyCheck = @"
import sys
sys.path.insert(0, r'$PyDir')
import toolbox_core
active, pid = toolbox_core.read_watcher_status('air_mouse')
print(('ALREADY:' + str(pid)) if active else 'IDLE')
"@
                $res = ((& python -c $pyCheck) | Out-String).Trim()
                if ($res.StartsWith("ALREADY:")) {
                    Write-Host "[提示] 手机空中飞鼠已在运行中 (PID $($res.Substring(8)))。" -ForegroundColor Yellow
                } else {
                    $pyw = Get-Command pythonw.exe -ErrorAction SilentlyContinue
                    if ($pyw) {
                        $proc = Start-Process -FilePath $pyw.Source -ArgumentList "`"$amScript`"", "--watch" -WorkingDirectory $RootDir -PassThru
                    } else {
                        $proc = Start-Process -FilePath "python.exe" -ArgumentList "`"$amScript`"", "--watch" -WorkingDirectory $RootDir -WindowStyle Hidden -PassThru
                    }
                    Write-Host "[完成] 已在后台启动手机空中飞鼠服务 (PID $($proc.Id))，等待就绪..." -ForegroundColor Green
                    for ($i = 0; $i -lt 15; $i++) {
                        Start-Sleep -Milliseconds 300
                        $stRaw = (& python $amScript --status) | Out-String
                        if ($stRaw -match '"running":\s*true') { break }
                    }
                }
                & python $amScript --qr
            }
            "stop" {
                $pyStop = @"
import sys
sys.path.insert(0, r'$PyDir')
import toolbox_core
ok = toolbox_core.stop_watcher_by_pid('air_mouse')
print('STOPPED' if ok else 'NOT_RUNNING')
"@
                $res = ((& python -c $pyStop) | Out-String).Trim()
                if ($res -eq "STOPPED") {
                    Write-Host "[完成] 已停止手机空中飞鼠服务。" -ForegroundColor Green
                } else {
                    Write-Host "[提示] 手机空中飞鼠当前未运行。" -ForegroundColor Yellow
                }
            }
            "qr" {
                & python $amScript --qr
            }
            default {
                & python $amScript --status
            }
        }
    }

    "ahk" {
        $ahkPaths = @(
            "$env:ProgramFiles\AutoHotkey\v2\AutoHotkey64.exe",
            "$env:ProgramFiles\AutoHotkey\v2\AutoHotkey32.exe",
            "$env:LocalAppData\Programs\AutoHotkey\v2\AutoHotkey64.exe"
        )
        $ahkExe = $ahkPaths | Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
        if (-not $ahkExe) {
            Write-Host "[提示] 未检测到 AutoHotkey v2，请先运行: cbox setup -InstallAhk" -ForegroundColor Yellow
            exit 1
        }
        Start-Process -FilePath $ahkExe -ArgumentList "`"$(Join-Path $RootDir 'ahk\ConvenientSuite.ahk')`"" -WorkingDirectory $RootDir | Out-Null
        Write-Host "[完成] 已启动 AutoHotkey v2 效率套件。" -ForegroundColor Green
    }

    "setup" {
        & (Join-Path $RootDir "setup.ps1") @RestArgs
    }

    "test" {
        Write-Host "=== 1/2 运行 Python 测试套件 ===" -ForegroundColor Cyan
        & python -m pytest (Join-Path $RootDir "tests\test_python_scripts.py") -v
        if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

        Write-Host "`n=== 2/2 运行 PowerShell 对抗性测试套件 ===" -ForegroundColor Cyan
        & (Join-Path $RootDir "tests\test_powershell_scripts.ps1")
        if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    }

    default {
        Write-Host "[错误] 未知命令: $Command" -ForegroundColor Red
        Show-CboxHelp
        exit 1
    }
}
