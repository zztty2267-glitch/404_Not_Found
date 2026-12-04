<#
.SYNOPSIS
下载目录自动分拣与过期安装包安全清理脚本（支持多目录整理，默认移入回收站，支持 -DryRun 演练）。

.EXAMPLE
.\organize-downloads.ps1 -DryRun
.\organize-downloads.ps1 -TargetDirs "D:\Downloads","E:\IDM" -DryRun
.\organize-downloads.ps1
.\organize-downloads.ps1 -RegisterTask
#>
[CmdletBinding()]
param(
    [string]$TargetDir = "",
    [string[]]$TargetDirs = @(),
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
$dlCfg = if ($cfg -and $cfg.ContainsKey("downloads")) { $cfg.downloads } else { $null }

if ($ExpireDays -lt 0) {
    $ExpireDays = if ($dlCfg -and $dlCfg.ContainsKey("expire_installer_days") -and $null -ne $dlCfg.expire_installer_days) { [int]$dlCfg.expire_installer_days } else { 30 }
}
if ($MinAgeMinutes -lt 0) {
    $MinAgeMinutes = if ($dlCfg -and $dlCfg.ContainsKey("min_file_age_minutes") -and $null -ne $dlCfg.min_file_age_minutes) { [int]$dlCfg.min_file_age_minutes } else { 5 }
}

function Get-NormalizedDirKey {
    param([string]$Path)
    $trimmed = $Path.Trim()
    try {
        return [System.IO.Path]::GetFullPath($trimmed).TrimEnd('\', '/').ToLowerInvariant()
    } catch {
        return $trimmed.TrimEnd('\', '/').ToLowerInvariant()
    }
}

$explicitCli = (-not [string]::IsNullOrWhiteSpace($TargetDir)) -or (@($TargetDirs).Count -gt 0)
$rawCandidates = New-Object System.Collections.Generic.List[string]

if ($explicitCli) {
    if (-not [string]::IsNullOrWhiteSpace($TargetDir)) {
        $rawCandidates.Add($TargetDir)
    }
    foreach ($item in @($TargetDirs)) {
        if (-not [string]::IsNullOrWhiteSpace([string]$item)) {
            $rawCandidates.Add([string]$item)
        }
    }
} else {
    $includeDefault = $true
    if ($dlCfg -and $dlCfg.ContainsKey("include_default_downloads") -and $null -ne $dlCfg.include_default_downloads) {
        $includeDefault = [bool]$dlCfg.include_default_downloads
    }
    if ($includeDefault) {
        $rawCandidates.Add((Get-UserDownloadsPath))
    }
    if ($dlCfg -and $dlCfg.ContainsKey("target_dir") -and -not [string]::IsNullOrWhiteSpace([string]$dlCfg.target_dir)) {
        $rawCandidates.Add([string]$dlCfg.target_dir)
    }
    if ($dlCfg -and $dlCfg.ContainsKey("target_dirs") -and $null -ne $dlCfg.target_dirs) {
        foreach ($entry in @($dlCfg.target_dirs)) {
            if ($entry -is [hashtable]) {
                if ($entry.ContainsKey("enabled") -and $entry.enabled -eq $false) { continue }
                $p = if ($entry.ContainsKey("path")) { [string]$entry.path } else { "" }
                if (-not [string]::IsNullOrWhiteSpace($p)) { $rawCandidates.Add($p) }
            } else {
                $p = [string]$entry
                if (-not [string]::IsNullOrWhiteSpace($p)) { $rawCandidates.Add($p) }
            }
        }
    }
}

$seenKeys = New-Object 'System.Collections.Generic.HashSet[string]'
$validDirs = New-Object System.Collections.Generic.List[string]
$blockedCount = 0

foreach ($raw in $rawCandidates) {
    $expanded = [Environment]::ExpandEnvironmentVariables($raw.Trim())
    if ([string]::IsNullOrWhiteSpace($expanded)) { continue }
    $key = Get-NormalizedDirKey -Path $expanded
    if (-not $seenKeys.Add($key)) { continue }

    # 安全护栏：严禁对驱动器根目录、系统核心目录、用户总目录或本仓库目录执行分拣清理
    if (Test-IsHighRiskPath -Path $expanded) {
        if ($explicitCli) {
            throw "安全护栏拦截：禁止对高危系统或根目录执行自动整理 ($expanded)"
        }
        $blockedCount++
        Write-ScriptLog "安全护栏拦截：跳过高危目录 ($expanded)" -LogName "organize-downloads.log" -Level "WARN"
        continue
    }

    if (-not (Test-Path -LiteralPath $expanded -PathType Container)) {
        if ($explicitCli) {
            throw "目标目录不存在: $expanded"
        }
        Write-ScriptLog "跳过不存在的下载目录: $expanded" -LogName "organize-downloads.log" -Level "WARN"
        continue
    }

    $validDirs.Add($expanded)
}

if ($validDirs.Count -eq 0) {
    if ($blockedCount -gt 0) {
        throw "安全护栏拦截：配置中的目标目录均属于高危受保护路径，已中止整理"
    }
    Write-ScriptLog "当前未配置或未启用有效的下载整理目录，已跳过。" -LogName "organize-downloads.log" -Level "WARN"
    exit 0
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
    $totalMoved = 0
    $totalRecycled = 0
    $isMulti = $validDirs.Count -gt 1

    foreach ($curDir in $validDirs) {
        $dirTag = Split-Path -Leaf $curDir
        $prefixTag = if ($isMulti) { "[$dirTag] " } else { "" }

        Write-ScriptLog ("开始扫描目录: {0} (DryRun={1}, ExpireDays={2})" -f $curDir, $DryRun.IsPresent, $ExpireDays) -LogName "organize-downloads.log"

        # 1. 分拣根目录下的常规可见文件（显式跳过隐藏、系统、重解析点/软链接）
        $rootFiles = @(Get-ChildItem -LiteralPath $curDir -File | Where-Object {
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
            $destFolder = Join-Path $curDir $category
            $destPath = Get-UniqueDestinationPath -FolderPath $destFolder -FileName $file.Name

            if ($DryRun) {
                Write-ScriptLog ("[演练] {0}移动: {1} -> {2}" -f $prefixTag, $file.Name, $category) -LogName "organize-downloads.log"
                $totalMoved++
            } else {
                if (-not (Test-Path -LiteralPath $destFolder)) {
                    New-Item -ItemType Directory -Path $destFolder -Force | Out-Null
                }
                try {
                    Move-Item -LiteralPath $file.FullName -Destination $destPath -ErrorAction Stop
                    Write-ScriptLog ("{0}已归类: {1} -> {2}" -f $prefixTag, $file.Name, (Split-Path -Leaf $destPath)) -LogName "organize-downloads.log" -Level "OK"
                    $totalMoved++
                } catch {
                    Write-ScriptLog ("{0}跳过被占用文件 ({1}): {2}" -f $prefixTag, $file.Name, $_.Exception.Message) -LogName "organize-downloads.log" -Level "WARN"
                }
            }
        }

        # 2. 清理过期的安装包（仅移入回收站，同样跳过隐藏/系统/软链接）
        if ($ExpireDays -gt 0) {
            $expireCutoff = $now.AddDays(-$ExpireDays)
            $installerDir = Join-Path $curDir "安装包"
            $scanDirs = @($curDir)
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
                        Write-ScriptLog ("[演练] {0}移入回收站 (已存放 {1} 天): {2}" -f $prefixTag, $ageDays, $oldInstaller.FullName) -LogName "organize-downloads.log" -Level "WARN"
                        $totalRecycled++
                    } else {
                        if (Move-ToRecycleBin -Path $oldInstaller.FullName) {
                            Write-ScriptLog ("{0}已移入回收站 (已存放 {1} 天): {2}" -f $prefixTag, $ageDays, $oldInstaller.Name) -LogName "organize-downloads.log" -Level "WARN"
                            $totalRecycled++
                        } else {
                            Write-ScriptLog ("{0}无法移入回收站（可能正被占用）: {1}" -f $prefixTag, $oldInstaller.Name) -LogName "organize-downloads.log" -Level "WARN"
                        }
                    }
                }
            }
        }
    }

    $scopeText = if ($isMulti) { "（共处理 $($validDirs.Count) 个目录）" } else { "" }
    $summary = "下载目录整理完成${scopeText}：归类 $totalMoved 个文件，过期安装包移入回收站 $totalRecycled 个。"
    Write-ScriptLog $summary -LogName "organize-downloads.log" -Level "OK"
    if (-not $DryRun -and ($totalMoved -gt 0 -or $totalRecycled -gt 0)) {
        Show-DesktopToast -Title "ConvenientBox · 下载目录已整理" -Message $summary | Out-Null
    }
} finally {
    try { $mutex.ReleaseMutex() } catch {}
    $mutex.Dispose()
}
