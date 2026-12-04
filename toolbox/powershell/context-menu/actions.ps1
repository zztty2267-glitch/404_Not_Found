<#
.SYNOPSIS
资源管理器右键效率菜单实际执行动作入口。
支持动作：
  - CopySlashPath   : 复制路径并将反斜杠转为正斜杠 (/)
  - Sha256          : 计算文件 SHA-256 哈希，复制并提示结果
  - CleanEmptyDirs  : 安全扫描并清理空子文件夹（严格阻断重解析点/软链接及高危系统目录）
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [ValidateSet("CopySlashPath", "Sha256", "CleanEmptyDirs")]
    [string]$Action,

    [Parameter(Mandatory = $true)]
    [string]$Path,

    [switch]$Force,
    [switch]$DryRun
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

. (Join-Path (Split-Path -Parent $PSScriptRoot) "common\Utils.ps1")

Add-Type -AssemblyName System.Windows.Forms

# 清理资源管理器传入路径尾部可能残留的引号（含驱动器根目录 %V 转义导致的尾引号）
$cleanPath = $Path.Trim().Trim('"')
if ($cleanPath -match '^[A-Za-z]:$') {
    $cleanPath = "$cleanPath\"
}
if (-not (Test-Path -LiteralPath $cleanPath)) {
    if ($Force -or $DryRun -or -not [Environment]::UserInteractive) {
        throw "目标路径不存在：$cleanPath"
    }
    [System.Windows.Forms.MessageBox]::Show("目标路径不存在：`n$cleanPath", "ConvenientBox", "OK", "Error") | Out-Null
    exit 1
}

function Set-ClipboardUtf8 {
    param([string]$Text)
    for ($attempt = 0; $attempt -lt 5; $attempt++) {
        try {
            [System.Windows.Forms.Clipboard]::SetText($Text)
            return
        } catch {
            if ($attempt -ge 4) { throw }
            Start-Sleep -Milliseconds 60
        }
    }
}

function Get-EmptyDirectoriesBottomUp {
    <#
    .SYNOPSIS
    安全自底向上探测空目录：绝不穿透符号链接/Junction (ReparsePoint)，也不触碰系统/隐藏目录。
    #>
    param([Parameter(Mandatory = $true)][string]$RootPath)

    $visitedDirs = New-Object System.Collections.Generic.List[System.IO.DirectoryInfo]
    $queue = New-Object System.Collections.Generic.Queue[System.IO.DirectoryInfo]
    $rootInfo = New-Object System.IO.DirectoryInfo($RootPath)
    $queue.Enqueue($rootInfo)

    while ($queue.Count -gt 0) {
        $current = $queue.Dequeue()
        try {
            $subDirs = $current.GetDirectories()
        } catch {
            continue
        }
        foreach ($sub in $subDirs) {
            $attrs = $sub.Attributes
            # 严格跳过重解析点（Symlink/Junction）、隐藏目录（如 .git）与系统目录
            if (($attrs -band [System.IO.FileAttributes]::ReparsePoint) -or
                ($attrs -band [System.IO.FileAttributes]::Hidden) -or
                ($attrs -band [System.IO.FileAttributes]::System)) {
                continue
            }
            $visitedDirs.Add($sub)
            $queue.Enqueue($sub)
        }
    }

    # 按路径深度从深到浅排序，计算精确空树
    $ordered = @($visitedDirs | Sort-Object { $_.FullName.Length } -Descending)
    $emptyDirs = New-Object System.Collections.Generic.List[string]
    $removedSet = New-Object System.Collections.Generic.HashSet[string] ([System.StringComparer]::OrdinalIgnoreCase)

    foreach ($dir in $ordered) {
        try {
            $children = @($dir.GetFileSystemInfos())
        } catch {
            continue
        }
        $remaining = @($children | Where-Object { -not $removedSet.Contains($_.FullName) })
        if ($remaining.Count -eq 0) {
            $emptyDirs.Add($dir.FullName)
            [void]$removedSet.Add($dir.FullName)
        }
    }
    return $emptyDirs.ToArray()
}

switch ($Action) {
    "CopySlashPath" {
        $resolved = (Resolve-Path -LiteralPath $cleanPath).ProviderPath
        $slashPath = $resolved -replace "\\", "/"
        if (-not $DryRun) {
            Set-ClipboardUtf8 -Text $slashPath
        }
        if (-not $Force -and -not $DryRun) {
            Show-DesktopToast -Title "ConvenientBox · 已复制正斜杠路径" -Message $slashPath | Out-Null
        }
        Write-Output $slashPath
    }

    "Sha256" {
        if (-not (Test-Path -LiteralPath $cleanPath -PathType Leaf)) {
            if ($Force -or $DryRun -or -not [Environment]::UserInteractive) {
                throw "仅支持对单个文件计算 SHA-256：$cleanPath"
            }
            [System.Windows.Forms.MessageBox]::Show("仅支持对单个文件计算 SHA-256。", "ConvenientBox", "OK", "Warning") | Out-Null
            exit 1
        }
        $hashObj = Get-FileHash -LiteralPath $cleanPath -Algorithm SHA256
        $hashLower = $hashObj.Hash.ToLowerInvariant()
        if (-not $DryRun) {
            Set-ClipboardUtf8 -Text $hashLower
        }

        $fileName = Split-Path -Leaf $cleanPath
        if ($Force -or $DryRun) {
            Write-Output $hashLower
        } else {
            Show-DesktopToast -Title "ConvenientBox · 已复制 SHA-256" -Message "${fileName}: $hashLower" | Out-Null
            Write-Output $hashLower
        }
    }

    "CleanEmptyDirs" {
        if (-not (Test-Path -LiteralPath $cleanPath -PathType Container)) {
            if ($Force -or $DryRun -or -not [Environment]::UserInteractive) {
                throw "请选择一个文件夹进行清理：$cleanPath"
            }
            [System.Windows.Forms.MessageBox]::Show("请选择一个文件夹进行清理。", "ConvenientBox", "OK", "Warning") | Out-Null
            exit 1
        }
        if (Test-IsHighRiskPath -Path $cleanPath) {
            if ($Force -or $DryRun -or -not [Environment]::UserInteractive) {
                throw "安全护栏拦截：禁止清理高危系统或根目录 ($cleanPath)"
            }
            [System.Windows.Forms.MessageBox]::Show("出于安全考虑，禁止对系统核心目录、根目录或工具自身目录执行清理。", "ConvenientBox · 安全拦截", "OK", "Warning") | Out-Null
            exit 1
        }

        [string[]]$emptyList = @(Get-EmptyDirectoriesBottomUp -RootPath $cleanPath)
        if ($emptyList.Count -eq 0) {
            if ($Force -or $DryRun) {
                Write-Output ""
            } else {
                Show-DesktopToast -Title "ConvenientBox · 清理空文件夹" -Message "当前目录下没有可清理的空文件夹。" | Out-Null
            }
            exit 0
        }

        if ($DryRun) {
            Write-Output ($emptyList -join "|")
            exit 0
        }

        $shouldProceed = $Force.IsPresent
        if (-not $shouldProceed) {
            $preview = ($emptyList | Select-Object -First 8) -join "`n"
            $more = if ($emptyList.Count -gt 8) { "`n... 另有 $($emptyList.Count - 8) 个" } else { "" }
            $confirm = [System.Windows.Forms.MessageBox]::Show(
                "发现 $($emptyList.Count) 个空文件夹（已自动跳过软链接与隐藏目录），是否全部移入回收站？`n`n$preview$more",
                "ConvenientBox · 清理空文件夹",
                "YesNo",
                "Question"
            )
            $shouldProceed = ($confirm -eq [System.Windows.Forms.DialogResult]::Yes)
        }

        if ($shouldProceed) {
            $deleted = 0
            foreach ($dirPath in $emptyList) {
                if (Test-Path -LiteralPath $dirPath -PathType Container) {
                    if (Move-ToRecycleBin -Path $dirPath -IsDirectory) {
                        $deleted++
                    }
                }
            }
            if ($Force) {
                Write-Output $deleted
            } else {
                Show-DesktopToast -Title "ConvenientBox · 空文件夹清理完成" -Message "已将 $deleted 个空文件夹移入回收站。" | Out-Null
            }
        }
    }
}
