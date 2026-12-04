<#
.SYNOPSIS
安装 Windows 资源管理器右键效率菜单（写入当前用户 HKCU，无需管理员权限）。
#>
[CmdletBinding()]
param()

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$actionsScript = Join-Path $PSScriptRoot "actions.ps1"
if (-not (Test-Path -LiteralPath $actionsScript)) {
    throw "找不到 actions.ps1: $actionsScript"
}

function Set-RegistryString {
    param([string]$RegPath, [string]$Name, [string]$Value)
    if (-not (Test-Path -LiteralPath $RegPath)) {
        New-Item -Path $RegPath -Force | Out-Null
    }
    Set-ItemProperty -LiteralPath $RegPath -Name $Name -Value $Value
}

function Register-CascadeMenu {
    param(
        [string]$BaseShellPath,
        [hashtable[]]$Items
    )
    $groupKey = Join-Path $BaseShellPath "ConvientTools"
    Set-RegistryString -RegPath $groupKey -Name "MUIVerb" -Value "ConvenientBox 效率工具"
    Set-RegistryString -RegPath $groupKey -Name "SubCommands" -Value ""
    Set-RegistryString -RegPath $groupKey -Name "Icon" -Value "imageres.dll,-5302"

    foreach ($item in $Items) {
        $itemKey = Join-Path (Join-Path $groupKey "shell") $item.Key
        $cmdKey = Join-Path $itemKey "command"
        Set-RegistryString -RegPath $itemKey -Name "MUIVerb" -Value $item.Label
        if ($item.Icon) {
            Set-RegistryString -RegPath $itemKey -Name "Icon" -Value $item.Icon
        }
        $cmdLine = "powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$actionsScript`" -Action $($item.Action) -Path `"$($item.TargetVar)`""
        Set-RegistryString -RegPath $cmdKey -Name "(Default)" -Value $cmdLine
    }
}

# 1. 文件右键菜单 (*)
Register-CascadeMenu -BaseShellPath "HKCU:\Software\Classes\*\shell" -Items @(
    @{ Key = "01_CopySlashPath"; Label = "复制正斜杠路径 (/)"; Action = "CopySlashPath"; TargetVar = "%1"; Icon = "shell32.dll,-134" },
    @{ Key = "02_Sha256";        Label = "计算文件 SHA-256";   Action = "Sha256";        TargetVar = "%1"; Icon = "shell32.dll,-48" }
)

# 2. 文件夹右键菜单 (Directory)
Register-CascadeMenu -BaseShellPath "HKCU:\Software\Classes\Directory\shell" -Items @(
    @{ Key = "01_CopySlashPath";  Label = "复制正斜杠路径 (/)"; Action = "CopySlashPath";  TargetVar = "%1"; Icon = "shell32.dll,-134" },
    @{ Key = "02_CleanEmptyDirs"; Label = "清理空子文件夹";     Action = "CleanEmptyDirs"; TargetVar = "%1"; Icon = "shell32.dll,-32" }
)

# 3. 文件夹空白处右键菜单 (Directory\Background)
Register-CascadeMenu -BaseShellPath "HKCU:\Software\Classes\Directory\Background\shell" -Items @(
    @{ Key = "01_CopySlashPath";  Label = "复制当前正斜杠路径 (/)"; Action = "CopySlashPath";  TargetVar = "%V"; Icon = "shell32.dll,-134" },
    @{ Key = "02_CleanEmptyDirs"; Label = "清理当前目录下空文件夹"; Action = "CleanEmptyDirs"; TargetVar = "%V"; Icon = "shell32.dll,-32" }
)

Write-Host "[完成] 资源管理器右键效率菜单已安装（当前用户立即生效；Win11 请通过 Shift+右键 或“显示更多选项”查看）。" -ForegroundColor Green
