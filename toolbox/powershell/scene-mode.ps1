<#
.SYNOPSIS
一键“情景模式”切换器：
  - proxy on|off|toggle|status : 一键开关系统代理并立即刷新 WinINet + DNS 缓存
  - focus [-Minutes 45] [-LaunchApps] : 前台专注防休眠（允许息屏）并联动完工提醒
  - focus-toggle [-Minutes 45] : 后台一键开关防休眠守护模式（双因子PID防误杀 + 优雅信号退出）
  - notify <Title> <Message>   : 发送桌面 Toast（若已配置 WxPusher 则同步推送微信）
#>
[CmdletBinding()]
param(
    [Parameter(Position = 0)]
    [ValidateSet("menu", "proxy", "focus", "focus-toggle", "focus-stop", "notify")]
    [string]$Mode = "menu",

    [Parameter(Position = 1)]
    [string]$SubAction = "toggle",

    [Parameter(Position = 2)]
    [string]$ExtraText = "",

    [string]$Server = "",
    [int]$Minutes = -1,
    [switch]$LaunchApps,
    [switch]$NoToast
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

. (Join-Path $PSScriptRoot "common\Utils.ps1")

$cfg = Get-ConvientConfig
$RootDir = Split-Path -Parent $PSScriptRoot
$FocusPidFile = Join-Path $RootDir "logs\focus_keepawake.json"

function Refresh-WinINetProxy {
    <#
    .SYNOPSIS
    通知 Windows WinINet 立即重载代理配置，无需重启浏览器。
    #>
    $code = @'
using System;
using System.Runtime.InteropServices;

public static class WinInetHelper {
    [DllImport("wininet.dll", SetLastError = true)]
    public static extern bool InternetSetOption(IntPtr hInternet, int dwOption, IntPtr lpBuffer, int dwBufferLength);

    public static void Refresh() {
        InternetSetOption(IntPtr.Zero, 39, IntPtr.Zero, 0);
        InternetSetOption(IntPtr.Zero, 37, IntPtr.Zero, 0);
    }
}
'@
    if (-not ("WinInetHelper" -as [type])) {
        Add-Type -TypeDefinition $code
    }
    [WinInetHelper]::Refresh()
}

function Resolve-ValidatedProxyServer {
    <#
    .SYNOPSIS
    清洗并校验代理地址格式（支持 host:port 及 http=...;https=... 格式），阻止非法或带协议头的错误格式。
    #>
    param([Parameter(Mandatory = $true)][string]$RawServer)

    $cleaned = $RawServer.Trim()
    if ($cleaned -match '[\r\n\t\x00-\x1f]') {
        throw "代理地址包含非法控制字符。"
    }
    # 剥离用户可能误输入的 http:// 或 https:// 前缀与尾斜杠
    $cleaned = $cleaned -replace '^(?i)https?://', ''
    $cleaned = $cleaned.TrimEnd('/')

    if ($cleaned -match '^([A-Za-z0-9\.\-]+|\[[0-9a-fA-F:]+\]):(\d{1,5})$') {
        $portNum = [int]$Matches[2]
        if ($portNum -lt 1 -or $portNum -gt 65535) {
            throw "代理端口超出有效范围 (1-65535): $portNum"
        }
        return $cleaned
    }
    # 兼容 Windows 分协议高级写法如 http=127.0.0.1:7890;https=127.0.0.1:7890（逐段严格校验协议与端口范围）
    $segments = $cleaned -split ';'
    if ($segments.Count -gt 0) {
        $allValid = $true
        foreach ($seg in $segments) {
            if ($seg -match '^(?<proto>[A-Za-z]+)=(?<host>[A-Za-z0-9\.\-]+|\[[0-9a-fA-F:]+\]):(?<port>\d{1,5})$') {
                $segProto = $Matches['proto'].ToLowerInvariant()
                $segPort = [int]$Matches['port']
                if ($segProto -notin @("http", "https", "ftp", "socks") -or $segPort -lt 1 -or $segPort -gt 65535) {
                    if ($segPort -lt 1 -or $segPort -gt 65535) {
                        throw "代理端口超出有效范围 (1-65535): $segPort"
                    }
                    $allValid = $false
                    break
                }
            } else {
                $allValid = $false
                break
            }
        }
        if ($allValid) { return $cleaned }
    }
    throw "代理地址格式无效，请使用 host:port（如 127.0.0.1:7890）：$RawServer"
}

function Invoke-ProxyMode {
    param(
        [string]$Action,
        [string]$ProxyServer
    )
    $regPath = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Internet Settings"
    $props = Get-ItemProperty -Path $regPath -ErrorAction SilentlyContinue
    $proxyEnableProp = if ($props) { $props.PSObject.Properties['ProxyEnable'] } else { $null }
    $proxyServerProp = if ($props) { $props.PSObject.Properties['ProxyServer'] } else { $null }
    $currentEnabled = if ($proxyEnableProp -and $null -ne $proxyEnableProp.Value) { [int]$proxyEnableProp.Value -eq 1 } else { $false }
    $currentServer = if ($proxyServerProp -and $proxyServerProp.Value) { [string]$proxyServerProp.Value } else { "" }

    $rawTarget = if (-not [string]::IsNullOrWhiteSpace($ProxyServer)) {
        $ProxyServer
    } elseif (-not [string]::IsNullOrWhiteSpace($currentServer)) {
        $currentServer
    } elseif ($cfg.proxy -and $cfg.proxy.server) {
        [string]$cfg.proxy.server
    } else {
        "127.0.0.1:7890"
    }

    $overrideList = if ($cfg.proxy -and $cfg.proxy.override) {
        [string]$cfg.proxy.override
    } else {
        "localhost;127.*;10.*;172.16.*;192.168.*;<local>"
    }

    switch ($Action.ToLowerInvariant()) {
        "status" {
            $stateText = if ($currentEnabled) { "已开启 ($currentServer)" } else { "已关闭" }
            Write-Output "当前系统代理状态: $stateText"
            return
        }
        "on"     { $nextState = $true }
        "off"    { $nextState = $false }
        default  { $nextState = -not $currentEnabled }
    }

    if ($nextState) {
        $targetServer = Resolve-ValidatedProxyServer -RawServer $rawTarget
        Set-ItemProperty -Path $regPath -Name "ProxyEnable" -Value 1 -Type DWord
        Set-ItemProperty -Path $regPath -Name "ProxyServer" -Value $targetServer -Type String
        Set-ItemProperty -Path $regPath -Name "ProxyOverride" -Value $overrideList -Type String
        $msg = "代理已开启 ($targetServer) & DNS 已刷新"
    } else {
        Set-ItemProperty -Path $regPath -Name "ProxyEnable" -Value 0 -Type DWord
        $msg = "代理已关闭 (直连模式) & DNS 已刷新"
    }

    Refresh-WinINetProxy
    & ipconfig /flushdns | Out-Null

    Write-ScriptLog $msg -LogName "scene-mode.log" -Level "OK"
    if (-not $NoToast) {
        Show-DesktopToast -Title "ConvenientBox · 网络状态已切换" -Message $msg | Out-Null
    }
}

function Enable-ExecutionStateKeepAwake {
    $code = @'
using System;
using System.Runtime.InteropServices;

public static class PowerStateHelper {
    [DllImport("kernel32.dll", CharSet = CharSet.Auto, SetLastError = true)]
    public static extern uint SetThreadExecutionState(uint esFlags);

    public const uint ES_CONTINUOUS = 0x80000000;
    public const uint ES_SYSTEM_REQUIRED = 0x00000001;

    public static void KeepSystemAwake() {
        SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED);
    }

    public static void RestoreDefault() {
        SetThreadExecutionState(ES_CONTINUOUS);
    }
}
'@
    if (-not ("PowerStateHelper" -as [type])) {
        Add-Type -TypeDefinition $code
    }
    [PowerStateHelper]::KeepSystemAwake()
}

function Send-AllNotifications {
    param(
        [string]$Title,
        [string]$Message
    )
    if (-not $NoToast) {
        Show-DesktopToast -Title $Title -Message $Message | Out-Null
    }
    $wxOk = Send-WxPusherNotification -Summary $Title -Content $Message -Config $cfg
    if ($wxOk) {
        Write-ScriptLog "已同步通过 WxPusher 推送微信提醒。" -LogName "scene-mode.log" -Level "OK"
    }
}

function Test-SafeAppLaunchPath {
    <#
    .SYNOPSIS
    校验专注模式待启动应用路径，拦截控制字符、UNC 网络路径与危险命令行脚本宿主。
    #>
    param([string]$AppPath)
    if ([string]::IsNullOrWhiteSpace($AppPath)) { return $false }
    $trimmed = $AppPath.Trim()
    if ($trimmed -match '[\r\n\t\x00-\x1f]') { return $false }
    if ($trimmed -match '^\\\\') { return $false }
    $base = [System.IO.Path]::GetFileNameWithoutExtension($trimmed).ToLowerInvariant()
    $blockedHosts = @("cmd", "powershell", "pwsh", "wscript", "cscript", "mshta", "rundll32", "regsvr32")
    if ($blockedHosts -contains $base) { return $false }
    return $true
}

function Invoke-FocusMode {
    param(
        [int]$DurationMinutes,
        [bool]$ShouldLaunchApps
    )
    if ($DurationMinutes -lt 0) {
        $DurationMinutes = if ($cfg.focus_mode -and $null -ne $cfg.focus_mode.default_minutes) {
            [int]$cfg.focus_mode.default_minutes
        } else {
            45
        }
    }
    if ($DurationMinutes -gt 1440) {
        throw "专注防休眠单次时长超出安全上限（0-1440 分钟）：$DurationMinutes"
    }

    if ($ShouldLaunchApps -and $cfg.focus_mode -and $cfg.focus_mode.apps_to_launch) {
        foreach ($appEntry in $cfg.focus_mode.apps_to_launch) {
            $appPath = ""
            $appArgs = ""
            if ($appEntry -is [hashtable]) {
                $appPath = if ($appEntry.ContainsKey("path")) { [string]$appEntry.path } else { "" }
                $appArgs = if ($appEntry.ContainsKey("args")) { [string]$appEntry.args } else { "" }
            } elseif ($appEntry -is [string]) {
                $appPath = $appEntry
            }
            if ([string]::IsNullOrWhiteSpace($appPath)) { continue }
            if (-not (Test-SafeAppLaunchPath -AppPath $appPath)) {
                Write-ScriptLog "安全策略拦截高危启动项 ($appPath)" -LogName "scene-mode.log" -Level "WARN"
                continue
            }
            try {
                if ([string]::IsNullOrWhiteSpace($appArgs)) {
                    Start-Process -FilePath $appPath.Trim() | Out-Null
                } else {
                    Start-Process -FilePath $appPath.Trim() -ArgumentList $appArgs | Out-Null
                }
                Write-ScriptLog "已启动应用: $appPath" -LogName "scene-mode.log"
            } catch {
                Write-ScriptLog "启动失败 (${appPath}): $($_.Exception.Message)" -LogName "scene-mode.log" -Level "WARN"
            }
        }
    }

    $logDir = Split-Path -Parent $FocusPidFile
    if (-not (Test-Path -LiteralPath $logDir)) { New-Item -ItemType Directory -Path $logDir -Force | Out-Null }

    $selfProc = Get-Process -Id $PID
    $endEpoch = if ($DurationMinutes -gt 0) {
        [int64][DateTimeOffset]::UtcNow.AddMinutes($DurationMinutes).ToUnixTimeSeconds()
    } else {
        0
    }
    $pidMeta = @{
        pid         = $PID
        start_ticks = $selfProc.StartTime.Ticks
        marker      = "scene-mode.ps1"
        minutes     = $DurationMinutes
        end_epoch   = $endEpoch
    } | ConvertTo-Json -Compress
    Set-Content -LiteralPath $FocusPidFile -Value $pidMeta -Encoding UTF8

    # 创建跨进程优雅退出信号事件
    $eventName = "Local\ConvenientScript_FocusStop_$PID"
    $stopEvent = New-Object System.Threading.EventWaitHandle($false, [System.Threading.EventResetMode]::ManualReset, $eventName)

    Enable-ExecutionStateKeepAwake
    $startMsg = if ($DurationMinutes -gt 0) {
        "已进入专注/防休眠模式（允许息屏），时长 $DurationMinutes 分钟。按 Ctrl+C 可提前结束。"
    } else {
        "已进入持续防休眠模式（允许息屏）。按 Ctrl+C 可结束。"
    }
    Write-ScriptLog $startMsg -LogName "scene-mode.log" -Level "OK"
    if (-not $NoToast) {
        Show-DesktopToast -Title "ConvenientBox · 专注防休眠已开启" -Message $startMsg | Out-Null
    }

    try {
        if ($DurationMinutes -gt 0) {
            $endTime = (Get-Date).AddMinutes($DurationMinutes)
            while ((Get-Date) -lt $endTime) {
                $left = [math]::Ceiling(($endTime - (Get-Date)).TotalSeconds)
                Write-Progress -Activity "ConvenientBox 专注防休眠运行中" -Status ("剩余 {0:D2}:{1:D2}" -f [math]::Floor($left / 60), ($left % 60))
                $waitMs = [math]::Min(5000, [math]::Max(200, $left * 1000))
                if ($stopEvent.WaitOne($waitMs)) { break }
                Enable-ExecutionStateKeepAwake
            }
            Write-Progress -Activity "ConvenientBox 专注防休眠运行中" -Completed
            if (-not $stopEvent.WaitOne(0)) {
                $doneMsg = "专注时段（$DurationMinutes 分钟）已结束，系统已恢复正常休眠策略，记得起身休息！"
                Write-ScriptLog $doneMsg -LogName "scene-mode.log" -Level "OK"
                Send-AllNotifications -Title "ConvenientBox · 专注时段完成" -Message $doneMsg
            }
        } else {
            while (-not $stopEvent.WaitOne(15000)) {
                Enable-ExecutionStateKeepAwake
            }
        }
    } finally {
        $stopEvent.Dispose()
        [PowerStateHelper]::RestoreDefault()
        if (Test-Path -LiteralPath $FocusPidFile) {
            try {
                $recorded = (Get-Content -LiteralPath $FocusPidFile -Raw -Encoding UTF8 | ConvertFrom-Json)
                if ([int]$recorded.pid -eq $PID) {
                    Remove-Item -LiteralPath $FocusPidFile -Force -ErrorAction SilentlyContinue
                }
            } catch {}
        }
        Write-ScriptLog "已退出防休眠模式并恢复系统电源策略。" -LogName "scene-mode.log"
    }
}

function Stop-BackgroundFocus {
    if (-not (Test-Path -LiteralPath $FocusPidFile)) {
        Write-Host "当前没有正在运行的后台专注防休眠进程。" -ForegroundColor Gray
        return $false
    }

    try {
        $meta = Get-Content -LiteralPath $FocusPidFile -Raw -Encoding UTF8 | ConvertFrom-Json
        $bgPid = [int]$meta.pid
        $expectedTicks = [long]$meta.start_ticks
    } catch {
        Remove-Item -LiteralPath $FocusPidFile -Force -ErrorAction SilentlyContinue
        return $false
    }

    $proc = Get-Process -Id $bgPid -ErrorAction SilentlyContinue
    if (-not $proc) {
        Remove-Item -LiteralPath $FocusPidFile -Force -ErrorAction SilentlyContinue
        return $false
    }

    # 双因子防 PID 复用误杀校验：校验进程名、启动时间与命令行标识
    $isSameProcess = ($proc.ProcessName -match '^powershell') -and ($proc.StartTime.Ticks -eq $expectedTicks)
    if ($isSameProcess) {
        $cim = Get-CimInstance Win32_Process -Filter "ProcessId = $bgPid" -ErrorAction SilentlyContinue
        if ($cim -and $cim.CommandLine -and ($cim.CommandLine -notmatch 'scene-mode\.ps1')) {
            $isSameProcess = $false
        }
    }

    if (-not $isSameProcess) {
        Write-ScriptLog "检测到 PID $bgPid 已被系统复用，已清理过期记录而不强杀无关进程。" -LogName "scene-mode.log" -Level "WARN"
        Remove-Item -LiteralPath $FocusPidFile -Force -ErrorAction SilentlyContinue
        return $false
    }

    # 优先通过命名 EventWaitHandle 发送优雅退出信号，确保 finally 块完整恢复电源策略
    $eventName = "Local\ConvenientScript_FocusStop_$bgPid"
    $signaled = $false
    try {
        $ev = [System.Threading.EventWaitHandle]::OpenExisting($eventName)
        [void]$ev.Set()
        $ev.Dispose()
        $signaled = $true
    } catch {}

    if ($signaled) {
        $exited = $proc.WaitForExit(3500)
        if (-not $exited) {
            Stop-Process -Id $bgPid -Force -ErrorAction SilentlyContinue
        }
    } else {
        Stop-Process -Id $bgPid -Force -ErrorAction SilentlyContinue
    }

    Remove-Item -LiteralPath $FocusPidFile -Force -ErrorAction SilentlyContinue
    $msg = "已关闭后台防休眠模式 (PID: $bgPid)"
    Write-ScriptLog $msg -LogName "scene-mode.log" -Level "OK"
    if (-not $NoToast) { Show-DesktopToast -Title "ConvenientBox · 防休眠已关闭" -Message $msg | Out-Null }
    return $true
}

switch ($Mode) {
    "proxy" {
        Invoke-ProxyMode -Action $SubAction -ProxyServer $Server
    }
    "focus" {
        Invoke-FocusMode -DurationMinutes $Minutes -ShouldLaunchApps $LaunchApps.IsPresent
    }
    "focus-stop" {
        Stop-BackgroundFocus | Out-Null
    }
    "focus-toggle" {
        if (-not (Stop-BackgroundFocus)) {
            $dur = if ($Minutes -ge 0) { $Minutes } else { 0 }
            if ($dur -gt 1440) {
                throw "专注防休眠单次时长超出安全上限（0-1440 分钟）：$dur"
            }
            $scriptPath = $MyInvocation.MyCommand.Path
            $argList = "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$scriptPath`" focus -Minutes $dur"
            if ($LaunchApps) { $argList += " -LaunchApps" }
            if ($NoToast) { $argList += " -NoToast" }
            $bgProc = Start-Process -FilePath "powershell.exe" -ArgumentList $argList -PassThru
            for ($waitIdx = 0; $waitIdx -lt 20; $waitIdx++) {
                if (Test-Path -LiteralPath $FocusPidFile) { break }
                if ($bgProc -and $bgProc.HasExited) { break }
                Start-Sleep -Milliseconds 100
            }
            Write-ScriptLog "已在后台启动防休眠模式（再次运行 focus-toggle 可关闭）。" -LogName "scene-mode.log" -Level "OK"
        }
    }
    "notify" {
        $title = if ($SubAction -ne "toggle") { $SubAction } else { "ConvenientBox · 任务完成通知" }
        $msg = if (-not [string]::IsNullOrWhiteSpace($ExtraText)) { $ExtraText } else { "您的本地脚本任务已执行完毕。" }
        Send-AllNotifications -Title $title -Message $msg
    }
    "menu" {
        Write-Host "`n=== ConvenientBox 情景模式切换器 ===" -ForegroundColor Cyan
        Write-Host "1. 切换系统代理 + 刷新 DNS (proxy toggle)"
        Write-Host "2. 查看当前代理状态 (proxy status)"
        Write-Host "3. 开启/关闭后台防休眠模式 (focus-toggle)"
        Write-Host "4. 开启 45 分钟专注倒计时 (focus 45)"
        Write-Host "5. 发送测试通知 (Toast + 可选 WxPusher)"
        Write-Host "0. 退出"
        $choice = Read-Host "`n请选择操作编号"
        switch ($choice) {
            "1" { Invoke-ProxyMode -Action "toggle" -ProxyServer $Server }
            "2" { Invoke-ProxyMode -Action "status" -ProxyServer $Server }
            "3" { & $MyInvocation.MyCommand.Path -Mode "focus-toggle" }
            "4" { Invoke-FocusMode -DurationMinutes 45 -ShouldLaunchApps $LaunchApps.IsPresent }
            "5" { Send-AllNotifications -Title "ConvenientBox · 测试通知" -Message "来自 ConvenientBox 情景模式切换器的测试消息。" }
            default { Write-Host "已退出。" }
        }
    }
}
