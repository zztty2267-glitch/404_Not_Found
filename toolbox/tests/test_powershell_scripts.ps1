# ============================================================================
# PowerShell 与 AHK 脚本集功能与对抗性回归验证套件
# 全部在沙箱或只读/安全边界中运行，不破坏真实用户文件与系统设置
# ============================================================================
Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$RootDir = Split-Path -Parent $PSScriptRoot
$script:Passed = 0
$script:Failed = 0

function Assert-True {
    param([bool]$Condition, [string]$Message)
    if ($Condition) {
        Write-Host "  [PASS] $Message" -ForegroundColor Green
        $script:Passed++
    } else {
        Write-Host "  [FAIL] $Message" -ForegroundColor Red
        $script:Failed++
    }
}

function Read-CapturedStreamText {
    param([string]$FilePath)
    if (-not (Test-Path -LiteralPath $FilePath)) { return "" }
    $bytes = [System.IO.File]::ReadAllBytes($FilePath)
    if ($bytes.Length -eq 0) { return "" }
    try {
        $strictUtf8 = New-Object System.Text.UTF8Encoding($false, $true)
        return $strictUtf8.GetString($bytes)
    } catch {
        return [System.Text.Encoding]::Default.GetString($bytes)
    }
}

function Invoke-PsSubprocess {
    param([string[]]$FileArgs)
    $argStr = "-NoProfile -ExecutionPolicy Bypass " + ($FileArgs -join " ")
    $stdoutFile = Join-Path ([System.IO.Path]::GetTempPath()) ("ps_out_" + [guid]::NewGuid().ToString("N") + ".txt")
    $stderrFile = Join-Path ([System.IO.Path]::GetTempPath()) ("ps_err_" + [guid]::NewGuid().ToString("N") + ".txt")
    try {
        $p = Start-Process -FilePath "powershell.exe" -ArgumentList $argStr -Wait -PassThru -NoNewWindow `
            -RedirectStandardOutput $stdoutFile -RedirectStandardError $stderrFile
        $outText = Read-CapturedStreamText -FilePath $stdoutFile
        $errText = Read-CapturedStreamText -FilePath $stderrFile
        return [PSCustomObject]@{
            ExitCode = $p.ExitCode
            StdOut   = [string]$outText
            StdErr   = [string]$errText
        }
    } finally {
        Remove-Item -LiteralPath $stdoutFile, $stderrFile -Force -ErrorAction SilentlyContinue
    }
}

Write-Host "=== 1. 检查所有 .ps1/.ahk 文件编码与语法结构 ===" -ForegroundColor Cyan
$psFiles = Get-ChildItem -Path $RootDir -Filter "*.ps1" -Recurse
foreach ($f in $psFiles) {
    $bytes = [System.IO.File]::ReadAllBytes($f.FullName)
    $hasBom = ($bytes.Length -ge 3 -and $bytes[0] -eq 0xEF -and $bytes[1] -eq 0xBB -and $bytes[2] -eq 0xBF)
    Assert-True $hasBom "UTF-8 BOM 存在: $($f.Name)"

    $tokens = $null
    $errors = $null
    [void][System.Management.Automation.Language.Parser]::ParseFile($f.FullName, [ref]$tokens, [ref]$errors)
    Assert-True ($errors.Count -eq 0) "PS 5.1 语法解析无误: $($f.Name)"
}

$ahkFiles = Get-ChildItem -Path (Join-Path $RootDir "ahk") -Filter "*.ahk" -Recurse
foreach ($af in $ahkFiles) {
    $text = Get-Content -LiteralPath $af.FullName -Raw -Encoding UTF8
    $openBraces = ([regex]::Matches($text, "\{")).Count
    $closeBraces = ([regex]::Matches($text, "\}")).Count
    Assert-True ($openBraces -eq $closeBraces) "AHK 大括号配对平衡: $($af.Name)"
    Assert-True ($text -notmatch 'IniRead\(') "AHK 已彻底移除易踩坑的 IniRead 调用: $($af.Name)"
}

$vbsFiles = Get-ChildItem -Path $RootDir -Filter "*.vbs" -Recurse
foreach ($vf in $vbsFiles) {
    $vbytes = [System.IO.File]::ReadAllBytes($vf.FullName)
    $isUtf16Le = ($vbytes.Length -ge 2 -and $vbytes[0] -eq 0xFF -and $vbytes[1] -eq 0xFE)
    $isPureAscii = ($vbytes | Where-Object { $_ -gt 0x7F }).Count -eq 0
    Assert-True ($isUtf16Le -or $isPureAscii) "VBS 为 UTF-16 LE BOM 或纯 ASCII 防止 WSH 800A0401 编译错: $($vf.Name)"
}

Write-Host "`n=== 2. 测试公共安全护栏与配置加载 (Utils.ps1) ===" -ForegroundColor Cyan
. (Join-Path $RootDir "powershell\common\Utils.ps1")
$cfg = Get-ConvientConfig -RootDir $RootDir
Assert-True ($null -ne $cfg.proxy -and -not [string]::IsNullOrWhiteSpace($cfg.proxy.server)) "已正确加载默认代理配置"
Assert-True (Test-IsHighRiskPath -Path "C:\") "高危护栏拦截盘符根目录 C:\"
Assert-True (Test-IsHighRiskPath -Path $RootDir) "高危护栏拦截工具仓库自身目录"
Assert-True (Test-IsHighRiskPath -Path $env:SystemRoot) "高危护栏拦截 Windows 系统目录"
Assert-True (Test-IsHighRiskPath -Path (Join-Path $env:SystemRoot "System32")) "高危护栏子树拦截 System32"
Assert-True (Test-IsHighRiskPath -Path (Join-Path $RootDir "python")) "高危护栏子树拦截仓库子目录 python"

$sandbox = Join-Path ([System.IO.Path]::GetTempPath()) ("convient_adv_test_" + [guid]::NewGuid().ToString("N").Substring(0, 8))
New-Item -ItemType Directory -Path $sandbox -Force | Out-Null

try {
    Write-Host "`n=== 3. 对抗性测试：下载目录分拣 (organize-downloads.ps1) ===" -ForegroundColor Cyan
    $orgScript = Join-Path $RootDir "powershell\organize-downloads.ps1"

    # 3.1 高危目录必须由安全护栏明确拦截（传入 C:\\ 以避免 CLI 引号转义破坏实参）
    $resRootBlock = Invoke-PsSubprocess @("-File", "`"$orgScript`"", "-TargetDir", "`"C:\\`"", "-DryRun")
    Assert-True ($resRootBlock.ExitCode -ne 0 -and ($resRootBlock.StdErr -match "安全护栏拦截")) "organize-downloads 安全护栏明确拦截 C:\ 根目录"

    # 3.2 正常沙箱分拣 + 隐藏/下载中文件保护
    $dlDir = Join-Path $sandbox "Downloads"
    New-Item -ItemType Directory -Path $dlDir -Force | Out-Null
    $pdfFile = Join-Path $dlDir "report.pdf"
    $zipFile = Join-Path $dlDir "archive.zip"
    $partFile = Join-Path $dlDir "movie.mp4.crdownload"
    $hiddenFile = Join-Path $dlDir "sync_meta.txt"
    $oldExe = Join-Path $dlDir "old_installer.exe"

    Set-Content -LiteralPath $pdfFile -Value "pdf" -Encoding UTF8
    Set-Content -LiteralPath $zipFile -Value "zip" -Encoding UTF8
    Set-Content -LiteralPath $partFile -Value "downloading" -Encoding UTF8
    Set-Content -LiteralPath $hiddenFile -Value "secret" -Encoding UTF8
    (Get-Item -LiteralPath $hiddenFile).Attributes = [System.IO.FileAttributes]::Hidden
    Set-Content -LiteralPath $oldExe -Value "exe" -Encoding UTF8
    (Get-Item -LiteralPath $oldExe).LastWriteTime = (Get-Date).AddDays(-40)

    & $orgScript -TargetDir $dlDir -MinAgeMinutes 0 -ExpireDays 30 -DryRun | Out-Null
    Assert-True (Test-Path -LiteralPath $pdfFile) "DryRun 模式下原文件不移动"

    & $orgScript -TargetDir $dlDir -MinAgeMinutes 0 -ExpireDays 0 | Out-Null
    Assert-True (Test-Path -LiteralPath (Join-Path $dlDir "文档表格\report.pdf")) "PDF 已归类至 文档表格/"
    Assert-True (Test-Path -LiteralPath (Join-Path $dlDir "压缩包\archive.zip")) "ZIP 已归类至 压缩包/"
    Assert-True (Test-Path -LiteralPath $partFile) ".crdownload 文件未被误移动"
    Assert-True (Test-Path -LiteralPath $hiddenFile) "Hidden 隐藏文件未被误移动"

    # 3.3 多下载目录协同整理（各自归类互不混合 + 高危路径混入拦截）
    $dlDirA = Join-Path $sandbox "DownloadsBrowser"
    $dlDirB = Join-Path $sandbox "DownloadsIDM"
    New-Item -ItemType Directory -Path $dlDirA -Force | Out-Null
    New-Item -ItemType Directory -Path $dlDirB -Force | Out-Null
    $imgA = Join-Path $dlDirA "banner.png"
    $zipB = Join-Path $dlDirB "sdk.7z"
    Set-Content -LiteralPath $imgA -Value "png" -Encoding UTF8
    Set-Content -LiteralPath $zipB -Value "7z" -Encoding UTF8

    & $orgScript -TargetDirs @($dlDirA, $dlDirB) -MinAgeMinutes 0 -ExpireDays 0 -DryRun | Out-Null
    Assert-True ((Test-Path -LiteralPath $imgA) -and (Test-Path -LiteralPath $zipB)) "多目录 DryRun 模式下双目录原文件均保持不动"

    & $orgScript -TargetDirs @($dlDirA, $dlDirB) -MinAgeMinutes 0 -ExpireDays 0 | Out-Null
    Assert-True (Test-Path -LiteralPath (Join-Path $dlDirA "图片素材\banner.png")) "多目录分拣：目录 A 图片已独立归类至 A\图片素材"
    Assert-True (-not (Test-Path -LiteralPath (Join-Path $dlDirA "压缩包\sdk.7z"))) "多目录分拣：目录 B 文件未串入目录 A"
    Assert-True (Test-Path -LiteralPath (Join-Path $dlDirB "压缩包\sdk.7z")) "多目录分拣：目录 B 压缩包已独立归类至 B\压缩包"

    $multiBlocked = $false
    try {
        & $orgScript -TargetDirs @($dlDirA, "C:\") -DryRun | Out-Null
    } catch {
        if ($_.Exception.Message -match "安全护栏拦截") { $multiBlocked = $true }
    }
    Assert-True $multiBlocked "多目录模式下混入高危路径 C:\ 明确被安全护栏拦截"

    Write-Host "`n=== 4. 对抗性测试：右键工具动作与 Junction/方括号路径防御 (actions.ps1) ===" -ForegroundColor Cyan
    $actionsScript = Join-Path $RootDir "powershell\context-menu\actions.ps1"

    # 4.1 含方括号的特殊路径 [Anime]
    $bracketDir = Join-Path $sandbox "[Anime] Sample"
    New-Item -ItemType Directory -Path $bracketDir -Force | Out-Null
    $sampleTxt = Join-Path $bracketDir "hello [v1].txt"
    [System.IO.File]::WriteAllText($sampleTxt, "convient", [System.Text.Encoding]::ASCII)

    $slashOut = & $actionsScript -Action CopySlashPath -Path $sampleTxt -DryRun
    Assert-True ($slashOut -like "*``[Anime``]*/*" -or $slashOut -like "*[Anime]*/*") "CopySlashPath 兼容含方括号路径: $slashOut"

    $hashOut = & $actionsScript -Action Sha256 -Path $sampleTxt -DryRun
    $expectedHash = (Get-FileHash -LiteralPath $sampleTxt -Algorithm SHA256).Hash.ToLowerInvariant()
    Assert-True ($hashOut -eq $expectedHash) "Sha256 兼容含方括号路径计算准确"

    # 4.2 Junction 软链接穿越防御 + 隐藏目录忽略
    $extTarget = Join-Path $sandbox "ExternalProtected"
    $extEmpty = Join-Path $extTarget "DoNotDeleteEmpty"
    New-Item -ItemType Directory -Path $extEmpty -Force | Out-Null

    $scanRoot = Join-Path $sandbox "CleanTarget"
    $validEmpty = Join-Path $scanRoot "a\[SubEmpty]"
    $hiddenEmpty = Join-Path $scanRoot ".hidden_empty"
    $nonEmptyDir = Join-Path $scanRoot "keep"
    New-Item -ItemType Directory -Path $validEmpty, $hiddenEmpty, $nonEmptyDir -Force | Out-Null
    (Get-Item -LiteralPath $hiddenEmpty).Attributes = [System.IO.FileAttributes]::Hidden
    Set-Content -LiteralPath (Join-Path $nonEmptyDir "data.txt") -Value "keep" -Encoding ASCII

    $junctionPath = Join-Path $scanRoot "LinkToExternal"
    cmd /c mklink /J "`"$junctionPath`"" "`"$extTarget`"" | Out-Null

    $emptyScanOut = (& $actionsScript -Action CleanEmptyDirs -Path $scanRoot -DryRun) | Out-String
    $emptyList = @($emptyScanOut.Trim() -split "\|" | Where-Object { $_ -ne "" })
    Assert-True ($emptyList.Count -eq 2) "准确识别 2 层合法空目录 (a 和 a\[SubEmpty])，忽略软链接与隐藏目录"
    Assert-True (-not ($emptyScanOut -match "DoNotDeleteEmpty")) "严格阻断 Junction 穿透，外部空目录受保护"
    Assert-True (-not ($emptyScanOut -match "\.hidden_empty")) "隐藏空目录被安全跳过"
    Assert-True (Test-IsHighRiskPath -Path $junctionPath) "高危护栏识别并拦截 Junction 重解析点"

    # 4.2b 0/1 个空目录在 StrictMode 下不得因管道解包崩溃
    $zeroEmptyRoot = Join-Path $sandbox "ZeroEmptyRoot"
    $oneEmptyRoot = Join-Path $sandbox "OneEmptyRoot"
    New-Item -ItemType Directory -Path $zeroEmptyRoot, (Join-Path $oneEmptyRoot "only_one") -Force | Out-Null
    $resZero = (& $actionsScript -Action CleanEmptyDirs -Path $zeroEmptyRoot -DryRun) | Out-String
    Assert-True ($LASTEXITCODE -eq 0 -and $resZero.Trim() -eq "") "CleanEmptyDirs 兼容 0 个空目录无 StrictMode 崩溃"
    $resOne = (& $actionsScript -Action CleanEmptyDirs -Path $oneEmptyRoot -DryRun) | Out-String
    Assert-True ($LASTEXITCODE -eq 0 -and $resOne -match "only_one") "CleanEmptyDirs 兼容 1 个空目录无 StrictMode 崩溃"

    # 4.3 高危路径 C:\ 拒绝清理（验证确实命中安全护栏而不是路径解析异常）
    $resCleanRoot = Invoke-PsSubprocess @("-File", "`"$actionsScript`"", "-Action", "CleanEmptyDirs", "-Path", "`"C:\\`"", "-DryRun")
    Assert-True ($resCleanRoot.ExitCode -ne 0 -and ($resCleanRoot.StdErr -match "安全护栏拦截")) "CleanEmptyDirs 安全护栏明确拦截 C:\ 根目录"

    Write-Host "`n=== 5. 对抗性测试：端口排查与越界参数防御 (portkill.ps1) ===" -ForegroundColor Cyan
    $portScript = Join-Path $RootDir "powershell\portkill.ps1"
    $resBadPort = Invoke-PsSubprocess @("-File", "`"$portScript`"", "-Port", "70000")
    Assert-True ($resBadPort.ExitCode -ne 0 -and ($resBadPort.StdErr -match "65535")) "portkill 参数验证拦截超界端口 70000"

    $listener = New-Object System.Net.Sockets.TcpListener ([System.Net.IPAddress]::Loopback, 0)
    $listener.Start()
    $boundPort = ([System.Net.IPEndPoint]$listener.LocalEndpoint).Port
    try {
        $portOut = (& $portScript -Port $boundPort -DryRun | Out-String)
        Assert-True ($portOut -match "$PID") "portkill -DryRun 精准定位测试监听器 PID ($PID on port $boundPort)"
    } finally {
        $listener.Stop()
    }

    Write-Host "`n=== 6. 对抗性测试：情景模式代理校验与防 PID 复用误杀 (scene-mode.ps1) ===" -ForegroundColor Cyan
    $sceneScript = Join-Path $RootDir "powershell\scene-mode.ps1"
    $proxyOut = (& $sceneScript -Mode proxy -SubAction status | Out-String)
    Assert-True ($proxyOut -match "当前系统代理状态") "scene-mode proxy status 正常返回状态"

    # 6.1 拦截非法代理端口（含分协议超界端口），不修改系统代理
    $resBadProxy = Invoke-PsSubprocess @("-File", "`"$sceneScript`"", "-Mode", "proxy", "-SubAction", "on", "-Server", "`"127.0.0.1:99999`"", "-NoToast")
    Assert-True ($resBadProxy.ExitCode -ne 0 -and ($resBadProxy.StdErr -match "有效范围")) "拦截非法代理端口 127.0.0.1:99999"
    $resBadProtoProxy = Invoke-PsSubprocess @("-File", "`"$sceneScript`"", "-Mode", "proxy", "-SubAction", "on", "-Server", "`"http=127.0.0.1:99999;https=127.0.0.1:7890`"", "-NoToast")
    Assert-True ($resBadProtoProxy.ExitCode -ne 0 -and ($resBadProtoProxy.StdErr -match "有效范围")) "拦截分协议非法代理端口 http=127.0.0.1:99999"

    # 6.2 模拟 PID 复用：假 PID 文件指向一个正在睡眠的无关 powershell 进程（错误的 start_ticks）
    $decoyProc = Start-Process -FilePath "powershell.exe" -ArgumentList "-NoProfile -Command Start-Sleep -Seconds 20" -WindowStyle Hidden -PassThru
    $logDir = Join-Path $RootDir "logs"
    if (-not (Test-Path -LiteralPath $logDir)) { New-Item -ItemType Directory -Path $logDir -Force | Out-Null }
    $pidFile = Join-Path $logDir "focus_keepawake.json"
    try {
        @{
            pid         = $decoyProc.Id
            start_ticks = 1234567890
            marker      = "scene-mode.ps1"
        } | ConvertTo-Json -Compress | Set-Content -LiteralPath $pidFile -Encoding UTF8

        & $sceneScript -Mode focus-stop -NoToast | Out-Null
        Start-Sleep -Milliseconds 300
        $stillAlive = Get-Process -Id $decoyProc.Id -ErrorAction SilentlyContinue
        Assert-True ($null -ne $stillAlive) "PID 复用防御生效：未误杀非匹配的无关进程 (PID $($decoyProc.Id))"
        Assert-True (-not (Test-Path -LiteralPath $pidFile)) "过期失效的 PID 记录文件已被自动清理"
    } finally {
        if ($decoyProc -and -not $decoyProc.HasExited) {
            Stop-Process -Id $decoyProc.Id -Force -ErrorAction SilentlyContinue
        }
    }

    # 6.3 真实后台 focus-toggle 开启后通过优雅信号退出
    & $sceneScript -Mode focus-toggle -Minutes 5 -NoToast | Out-Null
    $waited = 0
    while (-not (Test-Path -LiteralPath $pidFile) -and $waited -lt 20) {
        Start-Sleep -Milliseconds 150
        $waited++
    }
    Assert-True (Test-Path -LiteralPath $pidFile) "后台专注防休眠模式成功启动并写入身份元数据"

    & $sceneScript -Mode focus-toggle -NoToast | Out-Null
    Start-Sleep -Milliseconds 400
    Assert-True (-not (Test-Path -LiteralPath $pidFile)) "二次执行 focus-toggle 成功发送优雅信号关闭守护进程并清理元数据"

    Write-Host "`n=== 7. 测试统一 CLI 工具箱入口 (cbox.ps1) ===" -ForegroundColor Cyan
    $cboxScript = Join-Path $RootDir "cbox.ps1"
    $helpOut = (& $cboxScript help | Out-String)
    Assert-True ($helpOut -match "ConvenientBox") "cbox help 正常输出命令帮助"

    $statusOut = (& $cboxScript status | Out-String)
    Assert-True ($statusOut -match "Python 环境" -and $statusOut -match "系统代理") "cbox status 正常输出系统体检快照"

    $cboxProxyOut = (& $cboxScript proxy status | Out-String)
    Assert-True ($cboxProxyOut -match "当前系统代理状态") "cbox proxy status 正常透传至情景模式"

    $resBadCmd = Invoke-PsSubprocess @("-File", "`"$cboxScript`"", "unknown_invalid_cmd")
    Assert-True ($resBadCmd.ExitCode -ne 0) "cbox 传入未知命令时返回非 0 退出码"

    # 7.1 命名开关与位置参数转发兼容性校验
    $cboxDlDir = Join-Path $sandbox "CboxDl"
    New-Item -ItemType Directory -Path $cboxDlDir -Force | Out-Null
    Set-Content -LiteralPath (Join-Path $cboxDlDir "note.pdf") -Value "pdf" -Encoding UTF8
    $cboxDlOut = (& $cboxScript clean-downloads -TargetDir $cboxDlDir -MinAgeMinutes 0 -DryRun | Out-String)
    Assert-True ($LASTEXITCODE -eq 0 -and (Test-Path -LiteralPath (Join-Path $cboxDlDir "note.pdf"))) "cbox clean-downloads -TargetDir ... -DryRun 命名开关转发正常"

    $cboxListener = New-Object System.Net.Sockets.TcpListener ([System.Net.IPAddress]::Loopback, 0)
    $cboxListener.Start()
    $cboxPort = ([System.Net.IPEndPoint]$cboxListener.LocalEndpoint).Port
    try {
        $cboxPortOut = (& $cboxScript port $cboxPort -DryRun | Out-String)
        Assert-True ($LASTEXITCODE -eq 0 -and $cboxPortOut -match "$PID") "cbox port <port> -DryRun 开关参数转发定位准确"
    } finally {
        $cboxListener.Stop()
    }
} finally {
    if (Test-Path -LiteralPath $sandbox) {
        # 先解绑 Junction 再删除沙箱，确保不删外部文件
        $jPath = Join-Path $sandbox "CleanTarget\LinkToExternal"
        if (Test-Path -LiteralPath $jPath) { cmd /c rmdir "`"$jPath`"" 2>$null | Out-Null }
        Remove-Item -LiteralPath $sandbox -Recurse -Force -ErrorAction SilentlyContinue
    }
}

Write-Host "`n==========================================" -ForegroundColor Cyan
Write-Host "测试完成：通过 $script:Passed 项，失败 $script:Failed 项" -ForegroundColor $(if ($script:Failed -eq 0) { "Green" } else { "Red" })
if ($script:Failed -gt 0) {
    exit 1
}
