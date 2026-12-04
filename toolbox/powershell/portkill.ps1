<#
.SYNOPSIS
端口占用一键排查与进程清理工具（含核心系统进程保护与 TOCTOU 二次校验）。

.EXAMPLE
.\portkill.ps1 8080
.\portkill.ps1 -Port 3000 -Force
.\portkill.ps1 8080 -DryRun
#>
[CmdletBinding()]
param(
    [Parameter(Position = 0)]
    [ValidateRange(0, 65535)]
    [int]$Port = 0,

    [ValidateSet("All", "TCP", "UDP")]
    [string]$Protocol = "All",

    [switch]$Force,
    [switch]$DryRun,
    [switch]$AllowCritical
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

if ($Port -eq 0) {
    $rawInput = Read-Host "请输入要排查的端口号 (1-65535)"
    if (-not [int]::TryParse($rawInput, [ref]$Port) -or $Port -lt 1 -or $Port -gt 65535) {
        Write-Host "[错误] 无效端口号: $rawInput" -ForegroundColor Red
        exit 1
    }
}

$ProtectedProcessNames = @(
    "System", "Registry", "smss", "csrss", "wininit",
    "services", "lsass", "svchost", "Memory Compression", "winlogon",
    "conhost", "dwm", "sihost", "fontdrvhost"
)

function Get-PortOccupants {
    param([int]$TargetPort, [string]$Proto)
    $list = New-Object System.Collections.Generic.List[object]
    if ($Proto -in @("All", "TCP")) {
        $tcpList = @(Get-NetTCPConnection -LocalPort $TargetPort -ErrorAction SilentlyContinue)
        foreach ($conn in $tcpList) {
            $ownerPid = [int]$conn.OwningProcess
            if ($ownerPid -le 0) { continue }
            $list.Add([PSCustomObject]@{
                Protocol = "TCP"
                LocalEP  = "$($conn.LocalAddress):$($conn.LocalPort)"
                State    = [string]$conn.State
                PID      = $ownerPid
            })
        }
    }
    if ($Proto -in @("All", "UDP")) {
        $udpList = @(Get-NetUDPEndpoint -LocalPort $TargetPort -ErrorAction SilentlyContinue)
        foreach ($ep in $udpList) {
            $ownerPid = [int]$ep.OwningProcess
            if ($ownerPid -le 0) { continue }
            $list.Add([PSCustomObject]@{
                Protocol = "UDP"
                LocalEP  = "$($ep.LocalAddress):$($ep.LocalPort)"
                State    = "Listen"
                PID      = $ownerPid
            })
        }
    }
    return $list.ToArray()
}

[object[]]$records = @(Get-PortOccupants -TargetPort $Port -Proto $Protocol)

if ($records.Count -eq 0) {
    Write-Host "[完成] 端口 $Port 当前未被任何进程占用。" -ForegroundColor Green
    exit 0
}

$uniquePids = @($records | Select-Object -ExpandProperty PID -Unique | Where-Object { $_ -gt 0 })
$procDetails = @{}
$procStartTicks = @{}
foreach ($pidVal in $uniquePids) {
    $cim = Get-CimInstance Win32_Process -Filter "ProcessId = $pidVal" -ErrorAction SilentlyContinue
    if ($cim) {
        $procDetails[$pidVal] = $cim
    }
    try {
        $pObj = Get-Process -Id $pidVal -ErrorAction Stop
        $procStartTicks[$pidVal] = [int64]$pObj.StartTime.Ticks
    } catch {}
}

Write-Host "`n端口 $Port 占用详情：" -ForegroundColor Cyan
$displayRows = foreach ($pidVal in $uniquePids) {
    $matchedRecs = @($records | Where-Object { $_.PID -eq $pidVal })
    $protoText = ($matchedRecs | ForEach-Object { "$($_.Protocol)($($_.State))" } | Select-Object -Unique) -join ", "
    $info = $procDetails[$pidVal]
    [PSCustomObject]@{
        PID         = $pidVal
        ProcessName = if ($info) { $info.Name } else { "(未知/已退出)" }
        Connections = $protoText
        ExePath     = if ($info -and $info.ExecutablePath) { $info.ExecutablePath } else { "-" }
        CommandLine = if ($info -and $info.CommandLine) { $info.CommandLine } else { "-" }
    }
}

$displayRows | Format-List

$killablePids = New-Object System.Collections.Generic.List[int]
foreach ($pidVal in $uniquePids) {
    if ($pidVal -eq $PID -and -not $DryRun) {
        Write-Host "[保护] PID $pidVal 为当前 portkill 脚本自身进程，已跳过。" -ForegroundColor Yellow
        continue
    }
    if ($pidVal -eq 4) {
        Write-Host "[警告] PID 4 为 Windows 系统内核进程 (System/HTTP.sys)，不可直接结束。" -ForegroundColor Yellow
        continue
    }
    $matchedForPid = @($records | Where-Object { $_.PID -eq $pidVal })
    if ($matchedForPid.Count -gt 0 -and @($matchedForPid | Where-Object { $_.State -ne "TimeWait" }).Count -eq 0) {
        Write-Host "[提示] PID $pidVal 仅保留处于 TimeWait 释放状态的连接，跳过结束。" -ForegroundColor Gray
        continue
    }
    $procInfo = if ($procDetails.ContainsKey($pidVal)) { $procDetails[$pidVal] } else { $null }
    if (-not $procInfo -and -not $procStartTicks.ContainsKey($pidVal)) {
        Write-Host "[提示] PID $pidVal 对应进程已退出，跳过。" -ForegroundColor Gray
        continue
    }
    $baseName = if ($procInfo) { [System.IO.Path]::GetFileNameWithoutExtension($procInfo.Name) } else { "" }
    if (($ProtectedProcessNames -contains $baseName) -and -not $AllowCritical) {
        Write-Host "[保护] PID $pidVal ($baseName) 属于核心系统进程，默认已保护跳过（若确需处理请显式传 -AllowCritical）。" -ForegroundColor Yellow
        continue
    }
    $killablePids.Add($pidVal)
}

if ($killablePids.Count -eq 0) {
    exit 0
}

if ($DryRun) {
    Write-Output "[演练模式] 将结束 PID: $($killablePids -join ', ')"
    exit 0
}

$confirmed = $Force.IsPresent
if (-not $confirmed) {
    $ans = Read-Host "确认结束以上 $($killablePids.Count) 个进程? [y/N]"
    $confirmed = ($ans -match "^(?i)y(?:es)?$")
}

if (-not $confirmed) {
    Write-Host "已取消操作。" -ForegroundColor Gray
    exit 0
}

# TOCTOU 二次校验：确认结束前目标 PID 仍占用该端口且进程名称未发生复用变化
[object[]]$latestRecords = @(Get-PortOccupants -TargetPort $Port -Proto $Protocol)
$latestPids = @($latestRecords | Select-Object -ExpandProperty PID -Unique)

foreach ($pidVal in $killablePids) {
    if ($pidVal -eq $PID) { continue }
    if ($latestPids -notcontains $pidVal) {
        Write-Host "[提示] PID $pidVal 已不再占用端口 $Port，跳过结束。" -ForegroundColor Gray
        continue
    }
    try {
        $liveProc = Get-Process -Id $pidVal -ErrorAction Stop
        $expectedInfo = if ($procDetails.ContainsKey($pidVal)) { $procDetails[$pidVal] } else { $null }
        if ($expectedInfo) {
            $expectedBase = [System.IO.Path]::GetFileNameWithoutExtension($expectedInfo.Name)
            if ($liveProc.ProcessName -ne $expectedBase) {
                Write-Host "[警告] PID $pidVal 进程已变更为 $($liveProc.ProcessName)，已中止操作以防误杀。" -ForegroundColor Yellow
                continue
            }
        }
        if ($procStartTicks.ContainsKey($pidVal)) {
            $liveTicks = [int64]$liveProc.StartTime.Ticks
            if ($liveTicks -ne $procStartTicks[$pidVal]) {
                Write-Host "[警告] PID $pidVal 启动时间戳已变化（发生 PID 复用），已中止操作以防误杀。" -ForegroundColor Yellow
                continue
            }
        }
        Stop-Process -Id $pidVal -Force -ErrorAction Stop
        Write-Host "[完成] 已结束进程: $($liveProc.ProcessName) (PID: $pidVal)" -ForegroundColor Green
    } catch {
        Write-Host "[错误] 无法结束 PID $pidVal ($($_.Exception.Message))，可能需要以管理员权限运行。" -ForegroundColor Red
    }
}
