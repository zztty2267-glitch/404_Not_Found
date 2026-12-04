; ============================================================================
; 剪贴板净化热键与守护联动模块 (AutoHotkey v2)
; 默认快捷键：Ctrl + Shift + V (读取剪贴板 -> 净化换行/链接 -> 释放物理按键后安全粘贴)
; ============================================================================

global g_ClipboardWatchPid := 0

PurifyAndPaste(*) {
    global g_RootDir
    scriptPath := g_RootDir "\python\clipboard_purifier.py"
    if !FileExist(scriptPath) {
        ShowQuickTip("[ConvenientBox] 找不到 clipboard_purifier.py")
        return
    }

    exitCode := RunPythonScript(scriptPath, "--once --mode auto", true)
    if (exitCode != 0) {
        ShowQuickTip("[ConvenientBox] 剪贴板净化执行失败 (Exit=" exitCode ")")
        return
    }

    ; 等待用户松开 Shift 防止残留修饰键把 ^v 变成 ^+v 导致目标软件误触发或重入
    KeyWait "Shift", "T0.4"
    KeyWait "Ctrl", "T0.4"
    Sleep 30
    Send "^v"
}

ToggleClipboardWatcher(*) {
    global g_ClipboardWatchPid
    ToggleBackgroundWatcher(
        "后台监听：剪贴板链接净化",
        "python\clipboard_purifier.py",
        "--watch",
        "[ConvenientBox] 已开启剪贴板链接净化守护",
        "[ConvenientBox] 已停止剪贴板链接净化守护",
        &g_ClipboardWatchPid
    )
}
