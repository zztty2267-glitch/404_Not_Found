# ============================================================================
# AirMouse 空中飞鼠独立 CLI 总控入口
# 用法示例:
#   .\airmouse.ps1 start
#   .\airmouse.ps1 start --mode bluetooth
#   .\airmouse.ps1 qr
#   .\airmouse.ps1 status
#   .\airmouse.ps1 stop
#   .\airmouse.ps1 test
# ============================================================================
[CmdletBinding()]
param(
    [Parameter(Position = 0)]
    [string]$Command = "help",
    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]]$RestArgs
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$RootDir = $PSScriptRoot
$ServerDir = Join-Path $RootDir "server"
$ServerScript = Join-Path $ServerDir "air_mouse_server.py"
$TestsDir = Join-Path $RootDir "tests"

function Show-AirMouseHelp {
    Write-Host @"

AirMouse 手机空中飞鼠独立控制端

用法:
  .\airmouse.ps1 <command> [options]

命令:
  start [--mode dual|bluetooth|wifi]  后台启动飞鼠服务端并打印蓝牙/加密配对信息
  stop                                停止后台飞鼠服务端并清理运行时状态
  qr                                  查看当前服务连接详情与二维码
  status                              以 JSON 格式输出运行状态
  run [args...]                       前台阻塞运行飞鼠服务端（便于查看实时日志）
  test                                运行空中飞鼠独立自动化测试套件
  help                                显示本帮助说明
"@ -ForegroundColor Cyan
}

switch ($Command.ToLowerInvariant()) {
    "help" { Show-AirMouseHelp }
    "-h"   { Show-AirMouseHelp }
    "--help" { Show-AirMouseHelp }

    "run" {
        & python $ServerScript --watch @RestArgs
        exit $LASTEXITCODE
    }

    "start" {
        $pyCheck = @"
import sys
sys.path.insert(0, r'$ServerDir')
import air_mouse_config
active, pid = air_mouse_config.read_service_status()
print(('ALREADY:' + str(pid)) if active else 'IDLE')
"@
        $res = ((& python -c $pyCheck) | Out-String).Trim()
        if ($res.StartsWith("ALREADY:")) {
            Write-Host "[提示] AirMouse 服务已在运行中 (PID $($res.Substring(8)))。" -ForegroundColor Yellow
        } else {
            $argList = @("`"$ServerScript`"", "--watch")
            if ($RestArgs.Count -gt 0) {
                $argList += $RestArgs
            }
            $pyw = Get-Command pythonw.exe -ErrorAction SilentlyContinue
            if ($pyw) {
                $proc = Start-Process -FilePath $pyw.Source -ArgumentList $argList -WorkingDirectory $RootDir -PassThru
            } else {
                $proc = Start-Process -FilePath "python.exe" -ArgumentList $argList -WorkingDirectory $RootDir -WindowStyle Hidden -PassThru
            }
            Write-Host "[完成] 已在后台启动 AirMouse 服务 (PID $($proc.Id))，等待就绪..." -ForegroundColor Green
            for ($i = 0; $i -lt 15; $i++) {
                Start-Sleep -Milliseconds 300
                $stRaw = (& python $ServerScript --status) | Out-String
                if ($stRaw -match '"running":\s*true') { break }
            }
        }
        & python $ServerScript --qr
        exit $LASTEXITCODE
    }

    "stop" {
        $pyStop = @"
import sys
sys.path.insert(0, r'$ServerDir')
import air_mouse_config
ok = air_mouse_config.stop_service_by_pid()
print('STOPPED' if ok else 'NOT_RUNNING')
"@
        $res = ((& python -c $pyStop) | Out-String).Trim()
        if ($res -eq "STOPPED") {
            Write-Host "[完成] 已停止 AirMouse 后台服务。" -ForegroundColor Green
        } else {
            Write-Host "[提示] AirMouse 服务当前未运行。" -ForegroundColor Yellow
        }
    }

    "qr" {
        & python $ServerScript --qr
        exit $LASTEXITCODE
    }

    "status" {
        & python $ServerScript --status
        exit $LASTEXITCODE
    }

    "test" {
        & python -m pytest (Join-Path $TestsDir "test_air_mouse.py") (Join-Path $TestsDir "test_android_client_integrity.py") -v
        exit $LASTEXITCODE
    }

    default {
        Write-Host "[错误] 未知命令: $Command" -ForegroundColor Red
        Show-AirMouseHelp
        exit 1
    }
}
