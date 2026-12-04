# ============================================================================
# PowerShell 5.1 公共工具模块
# 提供：统一配置合并、高危路径护栏、回收站安全移动、Toast/气泡通知、WxPusher 推送、日志轮转
# ============================================================================

$script:ProjectRoot = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)

function ConvertTo-Hashtable {
    <#
    .SYNOPSIS
    将 ConvertFrom-Json 返回的 PSCustomObject 递归转换为 Hashtable，便于 PowerShell 5.1 深度合并。
    #>
    param([Parameter(ValueFromPipeline)]$InputObject)
    process {
        if ($null -eq $InputObject) { return $null }
        if ($InputObject -is [System.Collections.IDictionary]) {
            $ht = @{}
            foreach ($key in $InputObject.Keys) {
                $ht[$key] = ConvertTo-Hashtable $InputObject[$key]
            }
            return $ht
        }
        if ($InputObject -is [System.Management.Automation.PSCustomObject]) {
            $ht = @{}
            foreach ($prop in $InputObject.PSObject.Properties) {
                $ht[$prop.Name] = ConvertTo-Hashtable $prop.Value
            }
            return $ht
        }
        if ($InputObject -is [System.Collections.IEnumerable] -and -not ($InputObject -is [string])) {
            $list = @()
            foreach ($item in $InputObject) {
                $list += ,(ConvertTo-Hashtable $item)
            }
            return $list
        }
        return $InputObject
    }
}

function Merge-Hashtable {
    <#
    .SYNOPSIS
    递归深度合并两个 Hashtable，Override 中的键优先覆盖 Base。
    #>
    param(
        [hashtable]$Base = @{},
        [hashtable]$Override = @{}
    )
    $result = @{}
    foreach ($k in $Base.Keys) {
        $result[$k] = $Base[$k]
    }
    foreach ($k in $Override.Keys) {
        if ($result.ContainsKey($k) -and ($result[$k] -is [hashtable]) -and ($Override[$k] -is [hashtable])) {
            $result[$k] = Merge-Hashtable -Base $result[$k] -Override $Override[$k]
        } else {
            $result[$k] = $Override[$k]
        }
    }
    return $result
}

function Get-ConvientConfig {
    <#
    .SYNOPSIS
    加载 config.json 与 config.local.json 合并后的完整配置。
    #>
    param([string]$RootDir = $script:ProjectRoot)

    $defaultPath = Join-Path $RootDir "config.json"
    $localPath = Join-Path $RootDir "config.local.json"
    $cfg = @{}

    if (Test-Path -LiteralPath $defaultPath) {
        $raw = Get-Content -LiteralPath $defaultPath -Raw -Encoding UTF8
        $parsed = $raw | ConvertFrom-Json | ConvertTo-Hashtable
        if ($parsed -is [hashtable]) { $cfg = $parsed }
    }
    if (Test-Path -LiteralPath $localPath) {
        try {
            $rawLocal = Get-Content -LiteralPath $localPath -Raw -Encoding UTF8
            $parsedLocal = $rawLocal | ConvertFrom-Json | ConvertTo-Hashtable
            if ($parsedLocal -is [hashtable]) {
                $cfg = Merge-Hashtable -Base $cfg -Override $parsedLocal
            }
        } catch {
            Write-Warning "个人配置读取失败，已回退默认配置 ($localPath): $($_.Exception.Message)"
        }
    }
    return $cfg
}

function Test-IsHighRiskPath {
    <#
    .SYNOPSIS
    检查路径是否为驱动器根目录、系统关键目录子树、工具仓库自身或重解析点，防止误配置引发批量破坏。
    #>
    param([Parameter(Mandatory = $true)][string]$Path)

    $resolved = try { (Resolve-Path -LiteralPath $Path -ErrorAction Stop).ProviderPath } catch { [System.IO.Path]::GetFullPath($Path) }
    $normalized = $resolved.TrimEnd('\').ToLowerInvariant()

    # 驱动器根目录（如 c: 或 d:）与 UNC 共享根（\\server\share）
    if ($normalized -match '^[a-z]:$' -or $normalized -match '^\\\\[^\\]+\\[^\\]+$') { return $true }

    # 若目标本身是重解析点（Symlink/Junction），一律视作高危并阻止穿越
    if (Test-Path -LiteralPath $resolved) {
        try {
            $item = Get-Item -LiteralPath $resolved -Force -ErrorAction Stop
            if ($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) { return $true }
        } catch {}
    }

    # 用户根目录仅做精确拦截（避免误伤 $env:TEMP）
    $exactProtected = @(
        (Split-Path -Parent $env:USERPROFILE),
        $env:USERPROFILE
    ) | Where-Object { -not [string]::IsNullOrWhiteSpace($_) } | ForEach-Object {
        $_.TrimEnd('\').ToLowerInvariant()
    }
    if ($exactProtected -contains $normalized) { return $true }

    # 系统核心目录及工具自身目录采用边界感知子树拦截（含其全部子目录）
    $subtreeProtected = @(
        $env:SystemRoot,
        $env:ProgramFiles,
        ${env:ProgramFiles(x86)},
        $env:ProgramData,
        $script:ProjectRoot
    ) | Where-Object { -not [string]::IsNullOrWhiteSpace($_) } | ForEach-Object {
        $_.TrimEnd('\').ToLowerInvariant()
    }

    foreach ($p in $subtreeProtected) {
        if ($normalized -eq $p -or $normalized.StartsWith("$p\")) {
            return $true
        }
    }
    return $false
}

function Get-UserDownloadsPath {
    <#
    .SYNOPSIS
    获取当前用户的 Windows 下载目录真实路径。
    #>
    try {
        $shell = New-Object -ComObject Shell.Application
        $path = $shell.NameSpace('shell:Downloads').Self.Path
        if ($path -and (Test-Path -LiteralPath $path)) { return $path }
    } catch {}
    return (Join-Path $env:USERPROFILE "Downloads")
}

function Move-ToRecycleBin {
    <#
    .SYNOPSIS
    安全地将文件或目录移入 Windows 回收站，捕获占用异常防止无人值守任务挂死。
    #>
    param(
        [Parameter(Mandatory = $true)][string]$Path,
        [switch]$IsDirectory
    )
    if (-not (Test-Path -LiteralPath $Path)) { return $false }

    Add-Type -AssemblyName Microsoft.VisualBasic
    $fullPath = (Resolve-Path -LiteralPath $Path).ProviderPath
    $uiOption = [Microsoft.VisualBasic.FileIO.UIOption]::OnlyErrorDialogs
    $recycleOption = [Microsoft.VisualBasic.FileIO.RecycleOption]::SendToRecycleBin

    try {
        if ($IsDirectory -or (Test-Path -LiteralPath $fullPath -PathType Container)) {
            [Microsoft.VisualBasic.FileIO.FileSystem]::DeleteDirectory($fullPath, $uiOption, $recycleOption)
        } else {
            [Microsoft.VisualBasic.FileIO.FileSystem]::DeleteFile($fullPath, $uiOption, $recycleOption)
        }
        return $true
    } catch {
        return $false
    }
}

function Show-DesktopToast {
    <#
    .SYNOPSIS
    发送 Windows 桌面通知：优先使用 WinRT Toast，交互会话下失败再降级为托盘气泡。
    #>
    param(
        [Parameter(Mandatory = $true)][string]$Title,
        [Parameter(Mandatory = $true)][string]$Message
    )

    try {
        [Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null
        [Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] | Out-Null

        $escapedTitle = [System.Security.SecurityElement]::Escape($Title)
        $escapedMsg = [System.Security.SecurityElement]::Escape($Message)
        $xmlString = @"
<toast>
  <visual>
    <binding template="ToastGeneric">
      <text>$escapedTitle</text>
      <text>$escapedMsg</text>
    </binding>
  </visual>
</toast>
"@
        $xml = New-Object Windows.Data.Xml.Dom.XmlDocument
        $xml.LoadXml($xmlString)
        $toast = New-Object Windows.UI.Notifications.ToastNotification $xml
        $appId = '{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe'
        $notifier = [Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($appId)
        $notifier.Show($toast)
        return $true
    } catch {
        if (-not [Environment]::UserInteractive) { return $false }
        $notify = $null
        try {
            Add-Type -AssemblyName System.Windows.Forms
            Add-Type -AssemblyName System.Drawing
            $notify = New-Object System.Windows.Forms.NotifyIcon
            $notify.Icon = [System.Drawing.SystemIcons]::Information
            $notify.BalloonTipTitle = $Title
            $notify.BalloonTipText = $Message
            $notify.Visible = $true
            $notify.ShowBalloonTip(3000)
            Start-Sleep -Milliseconds 1200
            return $true
        } catch {
            return $false
        } finally {
            if ($null -ne $notify) {
                $notify.Visible = $false
                $notify.Dispose()
            }
        }
    }
}

function Send-WxPusherNotification {
    <#
    .SYNOPSIS
    如果配置中启用了 WxPusher，则通过官方 HTTP API 推送消息到微信。
    #>
    param(
        [Parameter(Mandatory = $true)][string]$Summary,
        [Parameter(Mandatory = $true)][string]$Content,
        [hashtable]$Config
    )
    if ($null -eq $Config) { $Config = Get-ConvientConfig }
    $wx = $Config.notifications.wxpusher
    if ($null -eq $wx -or -not $wx.enabled) { return $false }
    if ([string]::IsNullOrWhiteSpace($wx.app_token) -or $null -eq $wx.uids -or $wx.uids.Count -eq 0) {
        return $false
    }

    try {
        $payload = @{
            appToken    = [string]$wx.app_token
            content     = $Content
            summary     = $Summary
            contentType = 1
            uids        = @($wx.uids)
        } | ConvertTo-Json -Depth 4

        $bytes = [System.Text.Encoding]::UTF8.GetBytes($payload)
        $resp = Invoke-RestMethod -Uri "https://wxpusher.zjiecode.com/api/send/message" `
            -Method Post -ContentType "application/json; charset=utf-8" -Body $bytes -TimeoutSec 10
        return ($resp.code -eq 1000)
    } catch {
        Write-Warning "WxPusher 推送失败: $($_.Exception.Message)"
        return $false
    }
}

function Write-ScriptLog {
    <#
    .SYNOPSIS
    带 2MB 自动轮转与并发重试地写入 logs/ 日志文件并输出控制台。
    #>
    param(
        [Parameter(Mandatory = $true)][string]$Message,
        [string]$LogName = "convient.log",
        [string]$Level = "INFO"
    )
    $logDir = Join-Path $script:ProjectRoot "logs"
    if (-not (Test-Path -LiteralPath $logDir)) {
        New-Item -ItemType Directory -Path $logDir -Force | Out-Null
    }
    $logPath = Join-Path $logDir $LogName
    try {
        if ((Test-Path -LiteralPath $logPath) -and ((Get-Item -LiteralPath $logPath).Length -gt 2MB)) {
            $bakPath = "$logPath.bak"
            if (Test-Path -LiteralPath $bakPath) { Remove-Item -LiteralPath $bakPath -Force }
            Move-Item -LiteralPath $logPath -Destination $bakPath -Force
        }
    } catch {}

    $line = "[{0}] [{1}] {2}" -f (Get-Date -Format "yyyy-MM-dd HH:mm:ss"), $Level, $Message
    for ($i = 0; $i -lt 3; $i++) {
        try {
            Add-Content -LiteralPath $logPath -Value $line -Encoding UTF8 -ErrorAction Stop
            break
        } catch {
            Start-Sleep -Milliseconds 40
        }
    }
    switch ($Level) {
        "WARN"  { Write-Host $line -ForegroundColor Yellow }
        "ERROR" { Write-Host $line -ForegroundColor Red }
        "OK"    { Write-Host $line -ForegroundColor Green }
        default { Write-Host $line }
    }
}
