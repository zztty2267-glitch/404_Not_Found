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
if ($null -eq $RestArgs) { $RestArgs = @() }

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
        [string[]]$runArgs = @($RestArgs)
        & python $ServerScript --watch @runArgs
        exit $LASTEXITCODE
    }

    "start" {
        [string[]]$extraArgs = @($RestArgs)
        $hasReplace = $extraArgs -contains "--replace"
        $stJson = ((& python $ServerScript --status) | Out-String).Trim()
        $alreadyRunning = $false
        $oldPid = ""
        try {
            $stObj = $stJson | ConvertFrom-Json
            if ($null -ne $stObj -and $stObj.running) {
                $alreadyRunning = $true
                if ($null -ne $stObj.runtime -and $stObj.runtime.pid) {
                    $oldPid = [string]$stObj.runtime.pid
                }
            }
        } catch {
            $alreadyRunning = ($stJson -match '"running":\s*true')
        }

        if ($alreadyRunning -and -not $hasReplace) {
            $pidLabel = if ($oldPid) { " (PID $oldPid)" } else { "" }
            Write-Host "[提示] AirMouse 服务已在运行中$pidLabel。" -ForegroundColor Yellow
        } else {
            $rawArgs = @($ServerScript, "--watch")
            if ($extraArgs.Count -gt 0) {
                $rawArgs += $extraArgs
            }
            $escapedArgStr = ($rawArgs | ForEach-Object {
                $s = [string]$_
                '"' + ($s -replace '(\\*)"', '$1$1\"' -replace '(\\+)$', '$1$1') + '"'
            }) -join " "

            $pyExe = ((& python -c "import sys; print(sys.executable)") | Out-String).Trim()
            $pywPath = if ($pyExe) { Join-Path (Split-Path -Parent $pyExe) "pythonw.exe" } else { "" }
            if ($pywPath -and (Test-Path -LiteralPath $pywPath)) {
                $proc = Start-Process -FilePath $pywPath -ArgumentList $escapedArgStr -WorkingDirectory $RootDir -WindowStyle Normal -PassThru
            } elseif ($pyExe -and (Test-Path -LiteralPath $pyExe)) {
                $proc = Start-Process -FilePath $pyExe -ArgumentList $escapedArgStr -WorkingDirectory $RootDir -WindowStyle Hidden -PassThru
            } else {
                $proc = Start-Process -FilePath "python.exe" -ArgumentList $escapedArgStr -WorkingDirectory $RootDir -WindowStyle Hidden -PassThru
            }
            Write-Host "[完成] 已在后台启动 AirMouse 服务 (PID $($proc.Id))，等待就绪..." -ForegroundColor Green
            for ($i = 0; $i -lt 15; $i++) {
                Start-Sleep -Milliseconds 300
                if ($proc.HasExited) {
                    Write-Host "[错误] AirMouse 后台服务启动失败并提前退出（退出码 $($proc.ExitCode)），请检查日志 logs\\air_mouse_error.log。" -ForegroundColor Red
                    exit 1
                }
                $probeRaw = (& python $ServerScript --status) | Out-String
                if ($probeRaw -match '"running":\s*true') { break }
            }
        }
        & python $ServerScript --qr
        exit $LASTEXITCODE
    }

    "stop" {
        $stopJson = ((& python $ServerScript --stop) | Out-String).Trim()
        $stopped = $false
        try {
            $stopObj = $stopJson | ConvertFrom-Json
            $stopped = [bool]($null -ne $stopObj -and $stopObj.stopped)
        } catch {
            $stopped = ($stopJson -match '"stopped":\s*true')
        }
        if ($stopped) {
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
