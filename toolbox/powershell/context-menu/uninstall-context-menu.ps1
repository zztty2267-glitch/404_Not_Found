<#
.SYNOPSIS
卸载资源管理器右键效率菜单，彻底还原 HKCU 注册表项。
#>
[CmdletBinding()]
param()

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$targets = @(
    "HKCU:\Software\Classes\*\shell\ConvientTools",
    "HKCU:\Software\Classes\Directory\shell\ConvientTools",
    "HKCU:\Software\Classes\Directory\Background\shell\ConvientTools"
)

foreach ($path in $targets) {
    if (Test-Path -LiteralPath $path) {
        Remove-Item -LiteralPath $path -Recurse -Force
        Write-Host "已移除: $path" -ForegroundColor Yellow
    }
}

Write-Host "[完成] 右键效率菜单已清理完毕。" -ForegroundColor Green
