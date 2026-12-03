#Requires AutoHotkey v2.0
#SingleInstance Force
FileEncoding "UTF-8"

; ============================================================================
; ConvenientBox 桌面效率总控入口 (AutoHotkey v2)
; 集成：窗口置顶/透明、CapsLock 超级键、快捷短语、剪贴板净化、秒记小窗、截图压缩守护
; ============================================================================

global g_RootDir := ResolveRootDir()
global g_ConfigTsv := A_ScriptDir "\ahk_config.tsv"
global g_HotstringsTsv := A_ScriptDir "\hotstrings.tsv"
global g_PythonExe := FindPythonExecutable()
global g_ScreenshotWatchPid := 0

#Include "modules\WindowTools.ahk"
#Include "modules\CapsLockNav.ahk"
#Include "modules\Hotstrings.ahk"
#Include "modules\ClipboardHotkeys.ahk"
#Include "modules\QuickCaptureHotkey.ahk"

InitializeSuite()

ResolveRootDir() {
    SplitPath A_ScriptDir, , &parentDir
    return parentDir
}

FindPythonExecutable() {
    candidates := ["pythonw.exe", "python.exe"]
    for exe in candidates {
        try {
            exitCode := RunWait(A_ComSpec ' /c where ' exe ' >nul 2>&1', , "Hide")
            if (exitCode = 0)
                return exe
        }
    }
    return "python.exe"
}

ToggleBackgroundWatcher(menuLabel, scriptRelPath, args, onTip, offTip, &pidRef) {
    global g_RootDir
    if (pidRef && ProcessExist(pidRef)) {
        ProcessClose(pidRef)
        pidRef := 0
        A_TrayMenu.Uncheck(menuLabel)
        ShowQuickTip(offTip)
        return
    }

    scriptPath := g_RootDir "\" scriptRelPath
    if !FileExist(scriptPath) {
        ShowQuickTip("[ConvenientBox] 找不到脚本: " scriptRelPath)
        return
    }
    pidRef := RunPythonScript(scriptPath, args, false)
    if (pidRef) {
        A_TrayMenu.Check(menuLabel)
        ShowQuickTip(onTip)
    }
}

RunPythonScript(scriptPath, args := "", wait := false) {
    global g_PythonExe
    cmd := '"' g_PythonExe '" "' scriptPath '"'
    if (args != "")
        cmd .= " " args

    if (wait) {
        try {
            return RunWait(cmd, , "Hide")
        } catch {
            return -1
        }
    } else {
        pid := 0
        try {
            Run(cmd, , "Hide", &pid)
        } catch {
            return 0
        }
        return pid
    }
}

RegisterHotkeySafe(keySpec, callback) {
    if (keySpec = "")
        return
    try {
        Hotkey keySpec, callback
    } catch {
        ShowQuickTip("[ConvenientBox] 无效热键配置被跳过: " keySpec, 2000)
    }
}

FormatHotkeyLabel(rawSpec) {
    if (rawSpec = "")
        return "未配置"
    out := ""
    idx := 1
    len := StrLen(rawSpec)
    while (idx <= len) {
        ch := SubStr(rawSpec, idx, 1)
        if (ch = "^") {
            out .= "Ctrl+"
        } else if (ch = "!") {
            out .= "Alt+"
        } else if (ch = "+") {
            out .= "Shift+"
        } else if (ch = "#") {
            out .= "Win+"
        } else {
            out .= StrUpper(SubStr(rawSpec, idx))
            break
        }
        idx++
    }
    return out
}

InitializeSuite() {
    global g_RootDir, g_ConfigTsv, g_HotstringsTsv

    ; 每次启动同步 JSON 配置到纯 UTF-8 TSV 文件（失败不阻断主体热键启动）
    syncScript := g_RootDir "\python\sync_ahk_config.py"
    if FileExist(syncScript)
        RunPythonScript(syncScript, "", true)

    cfgMap := LoadTsvMapping(g_ConfigTsv)
    capsMode := cfgMap.Get("capslock_short_press", "Esc")
    toolboxHotkey := cfgMap.Get("toolbox_hotkey", "^!b")
    topHotkey := cfgMap.Get("always_on_top_hotkey", "^!t")
    pasteHotkey := cfgMap.Get("clipboard_paste_hotkey", "^+v")
    captureHotkey := cfgMap.Get("quick_capture_hotkey", "^!n")

    SetCapsShortPressMode(capsMode)
    RegisterConfiguredHotstrings(g_HotstringsTsv)

    RegisterHotkeySafe(toolboxHotkey, LaunchToolbox)
    RegisterHotkeySafe(topHotkey, ToggleAlwaysOnTop)
    RegisterHotkeySafe(pasteHotkey, PurifyAndPaste)
    RegisterHotkeySafe(captureHotkey, LaunchQuickCapture)

    SetupTrayMenu(cfgMap)
    OnExit(CleanupChildWatchers)
    ShowQuickTip("[ConvenientBox] 桌面效率套件已就绪", 1500)
}

LaunchToolbox(*) {
    global g_RootDir
    scriptPath := g_RootDir "\python\toolbox_app.py"
    if !FileExist(scriptPath) {
        ShowQuickTip("[ConvenientBox] 找不到 toolbox_app.py")
        return
    }
    RunPythonScript(scriptPath, "", false)
}

ToggleScreenshotWatcher(*) {
    global g_ScreenshotWatchPid
    ToggleBackgroundWatcher(
        "后台监听：截图自动压缩",
        "python\screenshot_optimizer.py",
        "--watch",
        "[ConvenientBox] 已开启截图自动压缩守护",
        "[ConvenientBox] 已停止截图自动压缩守护",
        &g_ScreenshotWatchPid
    )
}

OpenConfigFile(*) {
    global g_RootDir
    localCfg := g_RootDir "\config.local.json"
    defaultCfg := g_RootDir "\config.json"
    if !FileExist(localCfg) && FileExist(g_RootDir "\config.local.example.json")
        FileCopy(g_RootDir "\config.local.example.json", localCfg, false)
    target := FileExist(localCfg) ? localCfg : defaultCfg
    Run('notepad.exe "' target '"')
}

ReloadSuite(*) {
    CleanupChildWatchers()
    Reload()
}

SetupTrayMenu(cfgMap) {
    tbLabel := "打开 ConvenientBox 工具箱 (" FormatHotkeyLabel(cfgMap.Get("toolbox_hotkey", "^!b")) ")"
    qcLabel := "呼出秒记灵感浮窗 (" FormatHotkeyLabel(cfgMap.Get("quick_capture_hotkey", "^!n")) ")"
    cpLabel := "净化剪贴板并粘贴 (" FormatHotkeyLabel(cfgMap.Get("clipboard_paste_hotkey", "^+v")) ")"

    tray := A_TrayMenu
    tray.Delete()
    tray.Add(tbLabel, LaunchToolbox)
    tray.Add(qcLabel, LaunchQuickCapture)
    tray.Add(cpLabel, PurifyAndPaste)
    tray.Add()
    tray.Add("后台监听：剪贴板链接净化", ToggleClipboardWatcher)
    tray.Add("后台监听：截图自动压缩", ToggleScreenshotWatcher)
    tray.Add()
    tray.Add("编辑个人配置 (config.local.json)", OpenConfigFile)
    tray.Add("同步配置并重载脚本", ReloadSuite)
    tray.Add()
    tray.Add("退出 ConvenientBox 热键套件", (*) => ExitApp())
    tray.Default := tbLabel
    A_IconTip := "ConvenientBox 桌面效率套件"
}

CleanupChildWatchers(*) {
    global g_ClipboardWatchPid, g_ScreenshotWatchPid
    if (g_ClipboardWatchPid && ProcessExist(g_ClipboardWatchPid))
        ProcessClose(g_ClipboardWatchPid)
    if (g_ScreenshotWatchPid && ProcessExist(g_ScreenshotWatchPid))
        ProcessClose(g_ScreenshotWatchPid)
}
