; ============================================================================
; 全局秒记小窗热键模块 (AutoHotkey v2)
; 默认快捷键：Ctrl + Alt + N
; ============================================================================

LaunchQuickCapture(*) {
    global g_RootDir
    scriptPath := g_RootDir "\python\quick_capture.py"
    if !FileExist(scriptPath) {
        ShowQuickTip("[ConvenientBox] 找不到 quick_capture.py")
        return
    }
    RunPythonScript(scriptPath, "", false)
}
