<#
.SYNOPSIS
下载目录自动分拣与过期安装包安全清理脚本（默认移入回收站，支持 -DryRun 演练）。

.EXAMPLE
.\organize-downloads.ps1 -DryRun
.\organize-downloads.ps1
.\organize-downloads.ps1 -RegisterTask
#>
[CmdletBinding()]
param(
    [string]$TargetDir = "",
    [int]$ExpireDays = -1,
    [int]$MinAgeMinutes = -1,
    [switch]$DryRun,
    [switch]$RegisterTask,
    [switch]$UnregisterTask
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

. (Join-Path $PSScriptRoot "common\Utils.ps1")

$TaskName = "ConvenientScript-OrganizeDownloads"

if ($UnregisterTask) {
    $existing = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    if ($existing) {
        Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
        Write-ScriptLog "已移除计划任务: $TaskName" -LogName "organize-downloads.log" -Level "OK"
    } else {
        Write-ScriptLog "计划任务不存在: $TaskName" -LogName "organize-downloads.log" -Level "WARN"
    }
    exit 0
}

if ($RegisterTask) {
    $scriptFile = $MyInvocation.MyCommand.Path
    $action = New-ScheduledTaskAction -Execute "powershell.exe" `
        -Argument "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$scriptFile`""
    $trigger = New-ScheduledTaskTrigger -Daily -At "12:30"
    $settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
    Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings -Force | Out-Null
    Write-ScriptLog "已注册每日 12:30 自动清理计划任务: $TaskName" -LogName "organize-downloads.log" -Level "OK"
    exit 0
}

$cfg = Get-ConvientConfig
$dlCfg = $cfg.downloads

if ([string]::IsNullOrWhiteSpace($TargetDir)) {
    if ($dlCfg -and -not [string]::IsNullOrWhiteSpace($dlCfg.target_dir)) {
        $TargetDir = [Environment]::ExpandEnvironmentVariables($dlCfg.target_dir)
    } else {
        $TargetDir = Get-UserDownloadsPath
    }
}
if ($ExpireDays -lt 0) {
    $ExpireDays = if ($dlCfg -and $null -ne $dlCfg.expire_installer_days) { [int]$dlCfg.expire_installer_days } else { 30 }
}
if ($MinAgeMinutes -lt 0) {
    $MinAgeMinutes = if ($dlCfg -and $null -ne $dlCfg.min_file_age_minutes) { [int]$dlCfg.min_file_age_minutes } else { 5 }
}

if (-not (Test-Path -LiteralPath $TargetDir -PathType Container)) {
    throw "目标目录不存在: $TargetDir"
}

# 安全护栏：严禁对驱动器根目录、系统核心目录、用户总目录或本仓库目录执行分拣清理
if (Test-IsHighRiskPath -Path $TargetDir) {
    throw "安全护栏拦截：禁止对高危系统或根目录执行自动整理 ($TargetDir)"
}

# 进程单实例互斥锁，防止手动执行与计划任务并发撞车
$createdNew = $false
$mutex = New-Object System.Threading.Mutex($true, "Local\ConvenientScript_OrganizeDownloads", [ref]$createdNew)
if (-not $createdNew) {
    Write-ScriptLog "已有下载整理任务正在运行，本次跳过。" -LogName "organize-downloads.log" -Level "WARN"
    $mutex.Dispose()
    exit 0
}

try {
    # 文件分类映射表
    $CategoryRules = [ordered]@{
        "安装包"     = @(".exe", ".msi", ".msix", ".appx", ".appxbundle", ".dmg", ".pkg", ".deb", ".rpm")
        "压缩包"     = @(".zip", ".7z", ".rar", ".tar", ".gz", ".bz2", ".xz", ".iso", ".cab")
        "文档表格"   = @(".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".txt", ".md", ".csv", ".epub", ".rtf")
        "图片素材"   = @(".jpg", ".jpeg", ".png", ".gif", ".webp", ".svg", ".bmp", ".ico", ".heic", ".avif", ".psd")
        "音视频"     = @(".mp4", ".mkv", ".avi", ".mov", ".wmv", ".flv", ".webm", ".mp3", ".wav", ".flac", ".aac", ".m4a")
        "代码与脚本" = @(".py", ".ps1", ".sh", ".bat", ".cmd", ".js", ".ts", ".json", ".yaml", ".yml", ".xml", ".sql", ".html", ".css")
    }

    $IgnoreExtensions = @(".crdownload", ".part", ".tmp", ".download", ".!ut", ".aria2")
    $IgnoreFileNames = @("desktop.ini", "thumbs.db", ".ds_store")
    $InstallerExtensions = @(".exe", ".msi", ".msix", ".appx", ".appxbundle", ".dmg", ".pkg", ".deb")

    function Resolve-CategoryFolder {
        param([string]$Extension)
        $extLower = $Extension.ToLowerInvariant()
        foreach ($cat in $CategoryRules.Keys) {
            if ($CategoryRules[$cat] -contains $extLower) {
                return $cat
            }
        }
        return "其他文件"
    }

    function Get-UniqueDestinationPath {
        param(
            [string]$FolderPath,
            [string]$FileName
        )
        $candidate = Join-Path $FolderPath $FileName
        if (-not (Test-Path -LiteralPath $candidate)) {
            return $candidate
        }
        $base = [System.IO.Path]::GetFileNameWithoutExtension($FileName)
        $ext = [System.IO.Path]::GetExtension($FileName)
        $idx = 1
        while ($true) {
            $nextName = "{0}_{1}{2}" -f $base, $idx, $ext
            $candidate = Join-Path $FolderPath $nextName
            if (-not (Test-Path -LiteralPath $candidate)) {
                return $candidate
            }
            $idx++
        }
    }

    $now = Get-Date
    $minCutoff = $now.AddMinutes(-$MinAgeMinutes)
    $movedCount = 0
    $recycledCount = 0

    Write-ScriptLog ("开始扫描目录: {0} (DryRun={1}, ExpireDays={2})" -f $TargetDir, $DryRun.IsPresent, $ExpireDays) -LogName "organize-downloads.log"

    # 1. 分拣根目录下的常规可见文件（显式跳过隐藏、系统、重解析点/软链接）
    $rootFiles = @(Get-ChildItem -LiteralPath $TargetDir -File | Where-Object {
        $attrs = $_.Attributes
        $isSpecial = ($attrs -band [System.IO.FileAttributes]::Hidden) -or
                     ($attrs -band [System.IO.FileAttributes]::System) -or
                     ($attrs -band [System.IO.FileAttributes]::ReparsePoint)
        $nameLower = $_.Name.ToLowerInvariant()
        $extLower = $_.Extension.ToLowerInvariant()
        (-not $isSpecial) -and
        ($IgnoreFileNames -notcontains $nameLower) -and
        ($IgnoreExtensions -notcontains $extLower) -and
        ($_.LastWriteTime -le $minCutoff)
    })

    foreach ($file in $rootFiles) {
        $category = Resolve-CategoryFolder -Extension $file.Extension
        $destFolder = Join-Path $TargetDir $category
        $destPath = Get-UniqueDestinationPath -FolderPath $destFolder -FileName $file.Name

        if ($DryRun) {
            Write-ScriptLog ("[演练] 移动: {0} -> {1}" -f $file.Name, $category) -LogName "organize-downloads.log"
            $movedCount++
        } else {
            if (-not (Test-Path -LiteralPath $destFolder)) {
                New-Item -ItemType Directory -Path $destFolder -Force | Out-Null
            }
            try {
                Move-Item -LiteralPath $file.FullName -Destination $destPath -ErrorAction Stop
                Write-ScriptLog ("已归类: {0} -> {1}" -f $file.Name, (Split-Path -Leaf $destPath)) -LogName "organize-downloads.log" -Level "OK"
                $movedCount++
            } catch {
                Write-ScriptLog ("跳过被占用文件 ({0}): {1}" -f $file.Name, $_.Exception.Message) -LogName "organize-downloads.log" -Level "WARN"
            }
        }
    }

    # 2. 清理过期的安装包（仅移入回收站，同样跳过隐藏/系统/软链接）
    if ($ExpireDays -gt 0) {
        $expireCutoff = $now.AddDays(-$ExpireDays)
        $installerDir = Join-Path $TargetDir "安装包"
        $scanDirs = @($TargetDir)
        if (Test-Path -LiteralPath $installerDir -PathType Container) {
            $scanDirs += $installerDir
        }

        foreach ($scanDir in $scanDirs) {
            $expiredFiles = @(Get-ChildItem -LiteralPath $scanDir -File -ErrorAction SilentlyContinue | Where-Object {
                $attrs = $_.Attributes
                $isSpecial = ($attrs -band [System.IO.FileAttributes]::Hidden) -or
                             ($attrs -band [System.IO.FileAttributes]::System) -or
                             ($attrs -band [System.IO.FileAttributes]::ReparsePoint)
                (-not $isSpecial) -and
                ($InstallerExtensions -contains $_.Extension.ToLowerInvariant()) -and
                ($_.LastWriteTime -lt $expireCutoff)
            })

            foreach ($oldInstaller in $expiredFiles) {
                $ageDays = [math]::Floor(($now - $oldInstaller.LastWriteTime).TotalDays)
                if ($DryRun) {
                    Write-ScriptLog ("[演练] 移入回收站 (已存放 {0} 天): {1}" -f $ageDays, $oldInstaller.FullName) -LogName "organize-downloads.log" -Level "WARN"
                    $recycledCount++
                } else {
                    if (Move-ToRecycleBin -Path $oldInstaller.FullName) {
                        Write-ScriptLog ("已移入回收站 (已存放 {0} 天): {1}" -f $ageDays, $oldInstaller.Name) -LogName "organize-downloads.log" -Level "WARN"
                        $recycledCount++
                    } else {
                        Write-ScriptLog ("无法移入回收站（可能正被占用）: {0}" -f $oldInstaller.Name) -LogName "organize-downloads.log" -Level "WARN"
                    }
                }
            }
        }
    }

    $summary = "下载目录整理完成：归类 $movedCount 个文件，过期安装包移入回收站 $recycledCount 个。"
    Write-ScriptLog $summary -LogName "organize-downloads.log" -Level "OK"
    if (-not $DryRun -and ($movedCount -gt 0 -or $recycledCount -gt 0)) {
        Show-DesktopToast -Title "ConvenientBox · 下载目录已整理" -Message $summary | Out-Null
    }
} finally {
    try { $mutex.ReleaseMutex() } catch {}
    $mutex.Dispose()
}
