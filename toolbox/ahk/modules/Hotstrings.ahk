; ============================================================================
; 全局快捷短语展开模块 (AutoHotkey v2)
; 说明：
;   1. 从 UTF-8 TSV (ahk\hotstrings.tsv) 读取个人短语，彻底规避 INI 分号注释与 BOM 坑
;   2. 使用带序号 Token 的异步定时器恢复剪贴板，防连续触发竞态覆盖
; ============================================================================

global g_PasteSavedClip := ""
global g_PasteToken := 0

UnescapeTsvValue(val) {
    out := val
    ; 先把双反斜杠临时占位，避免将字面量 \\n 误还原为换行
    placeholder := Chr(1) "BSLASH" Chr(1)
    out := StrReplace(out, "\\", placeholder)
    out := StrReplace(out, "\n", "`n")
    out := StrReplace(out, "\t", "`t")
    out := StrReplace(out, placeholder, "\")
    return out
}

LoadTsvMapping(filePath) {
    mapping := Map()
    if !FileExist(filePath)
        return mapping

    raw := FileRead(filePath, "UTF-8")
    for line in StrSplit(raw, "`n", "`r") {
        if (line = "")
            continue
        tabPos := InStr(line, "`t")
        if (tabPos <= 1)
            continue
        k := SubStr(line, 1, tabPos - 1)
        v := UnescapeTsvValue(SubStr(line, tabPos + 1))
        if (k != "")
            mapping[k] := v
    }
    return mapping
}

; 通过临时剪贴板中转安全输入中英文长句/多行文本，并在 240ms 后安全还原原剪贴板
PasteTextSafely(text) {
    global g_PasteSavedClip, g_PasteToken
    if (g_PasteToken = 0)
        g_PasteSavedClip := ClipboardAll()

    g_PasteToken += 1
    myToken := g_PasteToken

    A_Clipboard := ""
    A_Clipboard := text
    if ClipWait(0.5) {
        Send "^v"
        SetTimer(() => RestoreClipboardIfCurrent(myToken), -240)
    } else {
        SendText text
        RestoreClipboardIfCurrent(myToken)
    }
}

RestoreClipboardIfCurrent(token) {
    global g_PasteSavedClip, g_PasteToken
    if (token != g_PasteToken)
        return
    if (g_PasteSavedClip != "")
        A_Clipboard := g_PasteSavedClip
    g_PasteSavedClip := ""
    g_PasteToken := 0
}

; 从 hotstrings.tsv 注册个人静态短语
RegisterConfiguredHotstrings(tsvPath) {
    entries := LoadTsvMapping(tsvPath)
    for trigger, replacement in entries {
        if (trigger = "" || replacement = "")
            continue
        try {
            Hotstring("::" trigger, ((val, *) => PasteTextSafely(val)).Bind(replacement))
        }
    }
}

; 生成标准 UUID v4
GenerateUuid() {
    shell := ComObject("Scriptlet.TypeLib")
    guid := shell.GUID
    return StrLower(SubStr(guid, 2, 36))
}

; 获取本机首选局域网 IPv4 地址
GetLocalIPv4() {
    for ip in ComObjGet("winmgmts:").ExecQuery("SELECT IPAddress FROM Win32_NetworkAdapterConfiguration WHERE IPEnabled = True") {
        try {
            addr := ip.IPAddress[0]
            if (addr != "" && InStr(addr, ".") && SubStr(addr, 1, 4) != "127.")
                return addr
        }
    }
    return "127.0.0.1"
}

; ---------------- 内置动态快捷短语 ----------------

::;date::{
    SendText FormatTime(, "yyyy-MM-dd")
}

::;time::{
    SendText FormatTime(, "HH:mm:ss")
}

::;dt::{
    SendText FormatTime(, "yyyy-MM-dd HH:mm")
}

::;stamp::{
    SendText FormatTime(, "yyyyMMdd_HHmmss")
}

::;uuid::{
    SendText GenerateUuid()
}

::;ip::{
    SendText GetLocalIPv4()
}

:*:;gitc::{
    SendText 'git commit -m ""'
    Send "{Left}"
}

:*:;->{
    PasteTextSafely("→")
}
:*:;check::{
    PasteTextSafely("✅ ")
}
:*:;warn::{
    PasteTextSafely("⚠️ ")
}
