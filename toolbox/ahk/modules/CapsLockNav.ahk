; ============================================================================
; CapsLock 超级键改造模块 (AutoHotkey v2 - 非阻塞状态机版)
; 默认键位：
;   Shift + CapsLock : 切换系统原始大写锁定
;   单按 CapsLock    : 触发配置动作（默认 Esc，可在 config.local.json 改为 Shift / CtrlSpace）
;   CapsLock + I/J/K/L : 上 / 左 / 下 / 右（支持叠加 Ctrl/Shift 跳词与选区）
;   CapsLock + U / O   : Home / End
;   CapsLock + Y / P   : PgUp / PgDn
;   CapsLock + H       : BackSpace
;   CapsLock + N       : Delete
;   CapsLock + Space   : Enter
; ============================================================================

global g_CapsShortPressMode := "Esc"
global g_CapsDownTick := 0
global g_CapsComboUsed := false

SetCapsShortPressMode(mode) {
    global g_CapsShortPressMode
    if (mode != "")
        g_CapsShortPressMode := mode
}

CapsSendNav(keySpec) {
    global g_CapsComboUsed
    g_CapsComboUsed := true
    Send "{Blind}" keySpec
}

; 确保平时大写锁定不会意外开启
SetCapsLockState "AlwaysOff"

; 兜底：Shift + CapsLock 切换真实大写锁定状态
+CapsLock::{
    global g_CapsComboUsed
    g_CapsComboUsed := true
    SetCapsLockState !GetKeyState("CapsLock", "T") ? "AlwaysOn" : "AlwaysOff"
}

; 非阻塞按下与抬起判定，彻底规避 KeyWait 卡线程与快速连击误触
*CapsLock::{
    global g_CapsDownTick, g_CapsComboUsed
    if (g_CapsDownTick = 0) {
        g_CapsDownTick := A_TickCount
        g_CapsComboUsed := false
    }
}

*CapsLock up::{
    global g_CapsDownTick, g_CapsComboUsed, g_CapsShortPressMode
    heldMs := A_TickCount - g_CapsDownTick
    wasCombo := g_CapsComboUsed
    g_CapsDownTick := 0
    g_CapsComboUsed := false

    if (!wasCombo && heldMs < 350) {
        switch StrLower(g_CapsShortPressMode) {
            case "shift":
                Send "{LShift}"
            case "ctrlspace":
                Send "^{Space}"
            default:
                Send "{Esc}"
        }
    }
}

#HotIf GetKeyState("CapsLock", "P")
    *i::CapsSendNav("{Up}")
    *k::CapsSendNav("{Down}")
    *j::CapsSendNav("{Left}")
    *l::CapsSendNav("{Right}")

    *u::CapsSendNav("{Home}")
    *o::CapsSendNav("{End}")
    *y::CapsSendNav("{PgUp}")
    *p::CapsSendNav("{PgDn}")

    *h::CapsSendNav("{BackSpace}")
    *n::CapsSendNav("{Delete}")
    *Space::CapsSendNav("{Enter}")
#HotIf
