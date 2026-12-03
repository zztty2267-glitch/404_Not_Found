; ============================================================================
; 窗口效率模块：任意窗口置顶 + 滚轮调节透明度 (AutoHotkey v2)
; 默认快捷键：
;   Ctrl + Alt + T      : 切换当前窗口置顶状态
;   Alt + 滚轮向上/向下 : 提高/降低鼠标悬停窗口的透明度（步长 20）
;   Alt + 鼠标中键      : 立即恢复 100% 不透明
; ============================================================================

; 系统外壳与桌面类黑名单，禁止调整其置顶/透明以免破坏系统界面
IsProtectedShellClass(winClass) {
    static blocked := Map(
        "Progman", true,
        "WorkerW", true,
        "Shell_TrayWnd", true,
        "Shell_SecondaryTrayWnd", true,
        "Windows.UI.Core.CoreWindow", true,
        "NotifyIconOverflowWindow", true,
        "TopLevelWindowForOverflowXamlIsland", true,
        "XamlExplorerHostIslandWindow", true
    )
    return blocked.Has(winClass)
}

ShowQuickTip(msg, durationMs := 1200) {
    ToolTip(msg)
    SetTimer(() => ToolTip(), -durationMs)
}

ToggleAlwaysOnTop(*) {
    try {
        hwnd := WinGetID("A")
        if !hwnd
            return
        if IsProtectedShellClass(WinGetClass(hwnd))
            return

        exStyle := WinGetExStyle(hwnd)
        WinSetAlwaysOnTop(-1, hwnd)
        isTopNow := !(exStyle & 0x8)
        title := WinGetTitle(hwnd)
        shortTitle := StrLen(title) > 22 ? SubStr(title, 1, 22) "..." : title
        ShowQuickTip(isTopNow ? "[置顶] " shortTitle : "[取消置顶] " shortTitle)
    } catch {
        ShowQuickTip("[ConvenientBox] 无法修改该窗口置顶状态")
    }
}

AdjustWindowOpacity(delta) {
    MouseGetPos(, , &mouseHwnd)
    hwnd := mouseHwnd ? mouseHwnd : WinGetID("A")
    if !hwnd
        return

    try {
        if IsProtectedShellClass(WinGetClass(hwnd))
            return

        current := WinGetTransparent(hwnd)
        if (current = "")
            current := 255

        nextAlpha := current + delta
        if (nextAlpha < 60)
            nextAlpha := 60
        if (nextAlpha >= 255) {
            WinSetTransparent("Off", hwnd)
            ShowQuickTip("窗口透明度: 100% (已还原)", 900)
            return
        }

        WinSetTransparent(nextAlpha, hwnd)
        pct := Round((nextAlpha / 255) * 100)
        ShowQuickTip("窗口透明度: " pct "%", 900)
    }
}

ResetWindowOpacity(*) {
    MouseGetPos(, , &mouseHwnd)
    hwnd := mouseHwnd ? mouseHwnd : WinGetID("A")
    if !hwnd
        return
    try {
        if IsProtectedShellClass(WinGetClass(hwnd))
            return
        WinSetTransparent("Off", hwnd)
        ShowQuickTip("窗口透明度已恢复 100%", 900)
    }
}

!WheelUp::AdjustWindowOpacity(20)
!WheelDown::AdjustWindowOpacity(-20)
!MButton::ResetWindowOpacity()
