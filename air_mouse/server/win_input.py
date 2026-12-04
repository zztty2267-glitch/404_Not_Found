"""Windows 零依赖高性能键鼠输入注入模块（ctypes Win32 SendInput + 剪贴板长文本兜底）。

特性：
1. 启用 Per-Monitor V2 DPI 感知，确保 150%/200% 多屏缩放坐标无偏移
2. 软相对 + 虚拟桌面绝对坐标注入，彻底绕过 Windows 系统鼠标加速曲线
3. 支持 UTF-16 代理对（中文 + Emoji）单次 SendInput 原子上屏，长文本自动切剪贴板粘贴兜底
4. 跟踪已按下鼠标键状态，支持断连/异常退出一键全部释放
5. 预留 AHK UIA (*uiaccess) 本地兜底接口，用于常规 SendInput 被 UIPI 拦截时穿透管理员窗口
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import math
import os
import threading
import time
from typing import Any, Callable


INPUT_MOUSE = 0
INPUT_KEYBOARD = 1

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_HWHEEL = 0x01000
MOUSEEVENTF_ABSOLUTE = 0x8000
MOUSEEVENTF_VIRTUALDESK = 0x4000

KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004

SM_CXSCREEN = 0
SM_CYSCREEN = 1
SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79

CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002

ULONG_PTR = ctypes.c_uint64 if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_uint32


class MOUSEINPUT(ctypes.Structure):
    """Win32 MOUSEINPUT 结构体。"""

    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class KEYBDINPUT(ctypes.Structure):
    """Win32 KEYBDINPUT 结构体。"""

    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class HARDWAREINPUT(ctypes.Structure):
    """Win32 HARDWAREINPUT 结构体。"""

    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [
        ("mi", MOUSEINPUT),
        ("ki", KEYBDINPUT),
        ("hi", HARDWAREINPUT),
    ]


class INPUT(ctypes.Structure):
    """Win32 INPUT 结构体（64 位下固定 40 字节）。"""

    _anonymous_ = ("_u",)
    _fields_ = [
        ("type", wintypes.DWORD),
        ("_u", _INPUT_UNION),
    ]


# 虚拟键码白名单（仅允许显式定义的安全键位与快捷键）
VK_MAP: dict[str, int] = {
    "backspace": 0x08,
    "tab": 0x09,
    "enter": 0x0D,
    "shift": 0x10,
    "ctrl": 0x11,
    "alt": 0x12,
    "esc": 0x1B,
    "space": 0x20,
    "pgup": 0x21,
    "pgdn": 0x22,
    "end": 0x23,
    "home": 0x24,
    "left": 0x25,
    "up": 0x26,
    "right": 0x27,
    "down": 0x28,
    "delete": 0x2E,
    "a": 0x41,
    "c": 0x43,
    "d": 0x44,
    "v": 0x56,
    "w": 0x57,
    "x": 0x58,
    "z": 0x5A,
    "win": 0x5B,
    "vol_mute": 0xAD,
    "vol_down": 0xAE,
    "vol_up": 0xAF,
    "media_next": 0xB0,
    "media_prev": 0xB1,
    "media_play": 0xB3,
}

EXTENDED_VKS = {0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2E, 0x5B}

ALLOWED_KEY_COMBOS: dict[str, tuple[str, ...]] = {
    "backspace": ("backspace",),
    "enter": ("enter",),
    "esc": ("esc",),
    "tab": ("tab",),
    "space": ("space",),
    "delete": ("delete",),
    "up": ("up",),
    "down": ("down",),
    "left": ("left",),
    "right": ("right",),
    "home": ("home",),
    "end": ("end",),
    "pgup": ("pgup",),
    "pgdn": ("pgdn",),
    "ctrl+c": ("ctrl", "c"),
    "ctrl+v": ("ctrl", "v"),
    "ctrl+x": ("ctrl", "x"),
    "ctrl+z": ("ctrl", "z"),
    "ctrl+a": ("ctrl", "a"),
    "ctrl+w": ("ctrl", "w"),
    "alt+tab": ("alt", "tab"),
    "win+d": ("win", "d"),
    "vol_up": ("vol_up",),
    "vol_down": ("vol_down",),
    "vol_mute": ("vol_mute",),
    "media_play": ("media_play",),
    "media_next": ("media_next",),
    "media_prev": ("media_prev",),
}


def _private_user32() -> Any:
    """获取显式声明 64 位原型的私有 user32 WinDLL 实例，避免污染全局 ctypes.windll。"""
    u32 = ctypes.WinDLL("user32", use_last_error=True)
    u32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
    u32.SendInput.restype = wintypes.UINT
    u32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
    u32.GetCursorPos.restype = wintypes.BOOL
    u32.GetSystemMetrics.argtypes = [ctypes.c_int]
    u32.GetSystemMetrics.restype = ctypes.c_int
    return u32


def enable_per_monitor_dpi_awareness() -> bool:
    """在 Windows 上启用 Per-Monitor V2 DPI 感知，避免高缩放屏坐标偏移。"""
    if os.name != "nt":
        return False
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        user32.SetProcessDpiAwarenessContext.restype = wintypes.BOOL
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
        ok = bool(user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)))
        if ok:
            return True
    except Exception:
        pass
    try:
        shcore = ctypes.WinDLL("shcore", use_last_error=True)
        shcore.SetProcessDpiAwareness.argtypes = [ctypes.c_int]
        shcore.SetProcessDpiAwareness.restype = ctypes.c_long
        shcore.SetProcessDpiAwareness(2)
        return True
    except Exception:
        return False


def compute_virtual_desktop_abs(
    target_x: int,
    target_y: int,
    vx: int,
    vy: int,
    vw: int,
    vh: int,
) -> tuple[int, int, int, int]:
    """将虚拟桌面物理坐标映射为 SendInput 所需的 0..65535 绝对坐标并返回钳位后的像素坐标。"""
    safe_w = max(1, int(vw))
    safe_h = max(1, int(vh))
    clamped_x = max(int(vx), min(int(vx) + safe_w - 1, int(target_x)))
    clamped_y = max(int(vy), min(int(vy) + safe_h - 1, int(target_y)))

    # 采用 ceil 保证边界严格对齐 (0, 65535) 且高分屏(>=3840)下 1px 微移不被向下截断吞噬
    if safe_w <= 1:
        norm_x = 0
    else:
        norm_x = int(math.ceil((clamped_x - int(vx)) * 65535.0 / (safe_w - 1)))
    if safe_h <= 1:
        norm_y = 0
    else:
        norm_y = int(math.ceil((clamped_y - int(vy)) * 65535.0 / (safe_h - 1)))

    norm_x = max(0, min(65535, norm_x))
    norm_y = max(0, min(65535, norm_y))
    return norm_x, norm_y, clamped_x, clamped_y


def encode_unicode_inputs(text: str) -> list[INPUT]:
    """将任意 UTF-8 字符串（含中文与 Emoji 非 BMP 代理对）编码为 Win32 KEYEVENTF_UNICODE INPUT 列表。"""
    if not text:
        return []
    utf16_bytes = text.encode("utf-16-le")
    code_units = [
        int.from_bytes(utf16_bytes[i : i + 2], "little")
        for i in range(0, len(utf16_bytes), 2)
    ]
    items: list[INPUT] = []
    for unit in code_units:
        down = INPUT(type=INPUT_KEYBOARD)
        down.ki = KEYBDINPUT(wVk=0, wScan=unit, dwFlags=KEYEVENTF_UNICODE, time=0, dwExtraInfo=0)
        up = INPUT(type=INPUT_KEYBOARD)
        up.ki = KEYBDINPUT(
            wVk=0,
            wScan=unit,
            dwFlags=KEYEVENTF_UNICODE | KEYEVENTF_KEYUP,
            time=0,
            dwExtraInfo=0,
        )
        items.append(down)
        items.append(up)
    return items


def build_key_combo_inputs(combo_name: str) -> list[INPUT]:
    """根据白名单名称生成按下与释放序列的 INPUT 列表。"""
    key = combo_name.strip().lower()
    seq = ALLOWED_KEY_COMBOS.get(key)
    if not seq:
        raise ValueError(f"不支持的快捷键指令: {combo_name}")

    items: list[INPUT] = []
    # 按顺序按下所有修饰键与主键
    for token in seq:
        vk = VK_MAP[token]
        flags = KEYEVENTF_EXTENDEDKEY if vk in EXTENDED_VKS else 0
        inp = INPUT(type=INPUT_KEYBOARD)
        inp.ki = KEYBDINPUT(wVk=vk, wScan=0, dwFlags=flags, time=0, dwExtraInfo=0)
        items.append(inp)
    # 逆序释放
    for token in reversed(seq):
        vk = VK_MAP[token]
        flags = KEYEVENTF_KEYUP | (KEYEVENTF_EXTENDEDKEY if vk in EXTENDED_VKS else 0)
        inp = INPUT(type=INPUT_KEYBOARD)
        inp.ki = KEYBDINPUT(wVk=vk, wScan=0, dwFlags=flags, time=0, dwExtraInfo=0)
        items.append(inp)
    return items


class WinInputInjector:
    """Windows 键鼠注入器（支持测试替身依赖注入）。"""

    def __init__(
        self,
        *,
        send_fn: Callable[[list[INPUT]], int] | None = None,
        cursor_pos_fn: Callable[[], tuple[int, int] | None] | None = None,
        virtual_bounds_fn: Callable[[], tuple[int, int, int, int]] | None = None,
        primary_size_fn: Callable[[], tuple[int, int]] | None = None,
        uia_fallback_port: int = 0,
    ) -> None:
        self._send_fn = send_fn or self._win32_send_inputs
        self._cursor_pos_fn = cursor_pos_fn or self._win32_get_cursor_pos
        self._virtual_bounds_fn = virtual_bounds_fn or self._win32_get_virtual_bounds
        self._primary_size_fn = primary_size_fn or self._win32_get_primary_size
        self._uia_fallback_port = int(uia_fallback_port)
        self._lock = threading.Lock()
        self._pressed_buttons: set[str] = set()
        self._clipboard_paste_gen = 0
        self._clipboard_has_saved = False
        self._saved_clipboard_text: str | None = None
        self._clipboard_restore_delay = 0.085
        if send_fn is None:
            enable_per_monitor_dpi_awareness()

    @staticmethod
    def _win32_send_inputs(items: list[INPUT]) -> int:
        if os.name != "nt" or not items:
            return 0
        arr = (INPUT * len(items))(*items)
        return int(_private_user32().SendInput(len(items), arr, ctypes.sizeof(INPUT)))

    @staticmethod
    def _win32_get_cursor_pos() -> tuple[int, int] | None:
        if os.name != "nt":
            return (0, 0)
        pt = wintypes.POINT()
        if _private_user32().GetCursorPos(ctypes.byref(pt)):
            return (int(pt.x), int(pt.y))
        return None

    @staticmethod
    def _win32_get_virtual_bounds() -> tuple[int, int, int, int]:
        if os.name != "nt":
            return (0, 0, 1920, 1080)
        u32 = _private_user32()
        vx = int(u32.GetSystemMetrics(SM_XVIRTUALSCREEN))
        vy = int(u32.GetSystemMetrics(SM_YVIRTUALSCREEN))
        vw = int(u32.GetSystemMetrics(SM_CXVIRTUALSCREEN)) or int(u32.GetSystemMetrics(SM_CXSCREEN))
        vh = int(u32.GetSystemMetrics(SM_CYVIRTUALSCREEN)) or int(u32.GetSystemMetrics(SM_CYSCREEN))
        return (vx, vy, max(1, vw), max(1, vh))

    @staticmethod
    def _win32_get_primary_size() -> tuple[int, int]:
        if os.name != "nt":
            return (1920, 1080)
        u32 = _private_user32()
        return (
            max(1, int(u32.GetSystemMetrics(SM_CXSCREEN))),
            max(1, int(u32.GetSystemMetrics(SM_CYSCREEN))),
        )

    @staticmethod
    def _configure_clipboard_apis() -> tuple[Any, Any]:
        """创建并配置 64 位安全的私有 kernel32/user32 剪贴板 API 原型，避免指针截断崩溃。"""
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        u32 = ctypes.WinDLL("user32", use_last_error=True)

        k32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
        k32.GlobalAlloc.restype = ctypes.c_void_p
        k32.GlobalLock.argtypes = [ctypes.c_void_p]
        k32.GlobalLock.restype = ctypes.c_void_p
        k32.GlobalUnlock.argtypes = [ctypes.c_void_p]
        k32.GlobalUnlock.restype = wintypes.BOOL
        k32.GlobalFree.argtypes = [ctypes.c_void_p]
        k32.GlobalFree.restype = ctypes.c_void_p

        u32.OpenClipboard.argtypes = [wintypes.HWND]
        u32.OpenClipboard.restype = wintypes.BOOL
        u32.CloseClipboard.argtypes = []
        u32.CloseClipboard.restype = wintypes.BOOL
        u32.EmptyClipboard.argtypes = []
        u32.EmptyClipboard.restype = wintypes.BOOL
        u32.GetClipboardData.argtypes = [wintypes.UINT]
        u32.GetClipboardData.restype = ctypes.c_void_p
        u32.SetClipboardData.argtypes = [wintypes.UINT, ctypes.c_void_p]
        u32.SetClipboardData.restype = ctypes.c_void_p
        return k32, u32

    def _emit_inputs(self, items: list[INPUT]) -> int:
        if not items:
            return 0
        return self._send_fn(items)

    def move_relative(self, dx: int, dy: int) -> None:
        """在当前光标基础上按物理像素增量移动（使用虚拟桌面绝对坐标绕过系统加速）。"""
        if dx == 0 and dy == 0:
            return
        with self._lock:
            pos = self._cursor_pos_fn()
            if pos is None:
                return
            cur_x, cur_y = pos
            vx, vy, vw, vh = self._virtual_bounds_fn()
            norm_x, norm_y, _, _ = compute_virtual_desktop_abs(
                cur_x + int(dx), cur_y + int(dy), vx, vy, vw, vh
            )
            inp = INPUT(type=INPUT_MOUSE)
            inp.mi = MOUSEINPUT(
                dx=norm_x,
                dy=norm_y,
                mouseData=0,
                dwFlags=MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK,
                time=0,
                dwExtraInfo=0,
            )
            self._emit_inputs([inp])

    def move_center(self) -> None:
        """将鼠标指针瞬间居中至主显示器中心。"""
        with self._lock:
            pw, ph = self._primary_size_fn()
            vx, vy, vw, vh = self._virtual_bounds_fn()
            norm_x, norm_y, _, _ = compute_virtual_desktop_abs(
                pw // 2, ph // 2, vx, vy, vw, vh
            )
            inp = INPUT(type=INPUT_MOUSE)
            inp.mi = MOUSEINPUT(
                dx=norm_x,
                dy=norm_y,
                mouseData=0,
                dwFlags=MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK,
                time=0,
                dwExtraInfo=0,
            )
            self._emit_inputs([inp])

    def mouse_button(self, button: str, action: str) -> None:
        """注入鼠标左右中键事件（down / up / click / double_click）。"""
        btn = button.strip().lower()
        act = action.strip().lower()
        flag_map = {
            "left": (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP),
            "right": (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP),
            "middle": (MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP),
        }
        if btn not in flag_map:
            raise ValueError(f"不支持的鼠标按键: {button}")
        down_flag, up_flag = flag_map[btn]

        with self._lock:
            items: list[INPUT] = []
            if act == "down":
                if btn in self._pressed_buttons:
                    return
                self._pressed_buttons.add(btn)
                inp = INPUT(type=INPUT_MOUSE)
                inp.mi = MOUSEINPUT(dwFlags=down_flag)
                items.append(inp)
            elif act == "up":
                self._pressed_buttons.discard(btn)
                inp = INPUT(type=INPUT_MOUSE)
                inp.mi = MOUSEINPUT(dwFlags=up_flag)
                items.append(inp)
            elif act == "click":
                self._pressed_buttons.discard(btn)
                for flg in (down_flag, up_flag):
                    inp = INPUT(type=INPUT_MOUSE)
                    inp.mi = MOUSEINPUT(dwFlags=flg)
                    items.append(inp)
            elif act == "double_click":
                self._pressed_buttons.discard(btn)
                for flg in (down_flag, up_flag, down_flag, up_flag):
                    inp = INPUT(type=INPUT_MOUSE)
                    inp.mi = MOUSEINPUT(dwFlags=flg)
                    items.append(inp)
            else:
                raise ValueError(f"不支持的按键动作: {action}")
            self._emit_inputs(items)

    def release_all_buttons(self) -> None:
        """安全释放所有记录为按下状态的鼠标键（防止客户端断连导致左键卡死）。"""
        with self._lock:
            if not self._pressed_buttons:
                return
            flag_map = {
                "left": MOUSEEVENTF_LEFTUP,
                "right": MOUSEEVENTF_RIGHTUP,
                "middle": MOUSEEVENTF_MIDDLEUP,
            }
            items: list[INPUT] = []
            for btn in list(self._pressed_buttons):
                up_flag = flag_map.get(btn)
                if up_flag:
                    inp = INPUT(type=INPUT_MOUSE)
                    inp.mi = MOUSEINPUT(dwFlags=up_flag)
                    items.append(inp)
                self._pressed_buttons.discard(btn)
            if items:
                self._emit_inputs(items)

    def mouse_wheel(self, delta_y: int, delta_x: int = 0) -> None:
        """注入垂直/水平鼠标滚轮滚动（标准一格约 120）。"""
        with self._lock:
            items: list[INPUT] = []
            if delta_y:
                inp = INPUT(type=INPUT_MOUSE)
                inp.mi = MOUSEINPUT(mouseData=int(delta_y) & 0xFFFFFFFF, dwFlags=MOUSEEVENTF_WHEEL)
                items.append(inp)
            if delta_x:
                inp = INPUT(type=INPUT_MOUSE)
                inp.mi = MOUSEINPUT(mouseData=int(delta_x) & 0xFFFFFFFF, dwFlags=MOUSEEVENTF_HWHEEL)
                items.append(inp)
            if items:
                self._emit_inputs(items)

    def send_text(self, text: str) -> None:
        """将任意中文/英文/Emoji 文本注入到当前焦点窗口。"""
        if not text:
            return
        # 常规短句/语音结果（<=80 字无换行/制表符）：直接用 KEYEVENTF_UNICODE 原子提交，不碰用户剪贴板
        if len(text) <= 80 and "\n" not in text and "\r" not in text and "\t" not in text:
            items = encode_unicode_inputs(text)
            with self._lock:
                self._emit_inputs(items)
            return

        # 长段落/多行文本：备份剪贴板 -> 写入 -> Ctrl+V -> 延时恢复
        if os.name == "nt" and self._send_fn is self._win32_send_inputs:
            self._paste_via_clipboard(text)
        else:
            items = encode_unicode_inputs(text)
            with self._lock:
                self._emit_inputs(items)

    def _paste_via_clipboard(self, text: str) -> None:
        """剪贴板原子粘贴兜底：仅首轮保存原剪贴板，带锁内代次同步防丢原数据与并发覆盖。"""
        combo_items = build_key_combo_inputs("ctrl+v")
        with self._lock:
            self._clipboard_paste_gen += 1
            my_gen = self._clipboard_paste_gen
            if not self._clipboard_has_saved:
                self._saved_clipboard_text = self._get_clipboard_text()
                self._clipboard_has_saved = True

            if not self._set_clipboard_text(text):
                items = encode_unicode_inputs(text)
                self._emit_inputs(items)
                self._clipboard_has_saved = False
                self._saved_clipboard_text = None
                return

            self._emit_inputs(combo_items)
            has_restore_target = self._saved_clipboard_text is not None

        if has_restore_target:
            def _restore() -> None:
                time.sleep(self._clipboard_restore_delay)
                with self._lock:
                    if self._clipboard_paste_gen != my_gen:
                        return
                    saved = self._saved_clipboard_text
                    self._clipboard_has_saved = False
                    self._saved_clipboard_text = None
                    if saved is not None:
                        self._set_clipboard_text(saved)

            threading.Thread(target=_restore, daemon=True).start()
        else:
            with self._lock:
                if self._clipboard_paste_gen == my_gen:
                    self._clipboard_has_saved = False

    @staticmethod
    def _open_clipboard_with_retry(u32: Any, retries: int = 5) -> bool:
        """短重试打开剪贴板，避免与后台剪贴板监听工具瞬间撞锁。"""
        for idx in range(max(1, retries)):
            if u32.OpenClipboard(None):
                return True
            if idx + 1 < retries:
                time.sleep(0.015)
        return False

    @staticmethod
    def _get_clipboard_text() -> str | None:
        if os.name != "nt":
            return None
        k32, u32 = WinInputInjector._configure_clipboard_apis()
        if not WinInputInjector._open_clipboard_with_retry(u32):
            return None
        try:
            handle = u32.GetClipboardData(CF_UNICODETEXT)
            if not handle:
                return None
            ptr = k32.GlobalLock(handle)
            if not ptr:
                return None
            try:
                return ctypes.wstring_at(ptr)
            finally:
                k32.GlobalUnlock(handle)
        except Exception:
            return None
        finally:
            u32.CloseClipboard()

    @staticmethod
    def _set_clipboard_text(text: str) -> bool:
        if os.name != "nt":
            return False
        k32, u32 = WinInputInjector._configure_clipboard_apis()
        raw = text.encode("utf-16-le") + b"\x00\x00"
        if not WinInputInjector._open_clipboard_with_retry(u32):
            return False
        try:
            u32.EmptyClipboard()
            h_mem = k32.GlobalAlloc(GMEM_MOVEABLE, len(raw))
            if not h_mem:
                return False
            ptr = k32.GlobalLock(h_mem)
            if not ptr:
                k32.GlobalFree(h_mem)
                return False
            try:
                ctypes.memmove(ptr, raw, len(raw))
            finally:
                k32.GlobalUnlock(h_mem)
            if not u32.SetClipboardData(CF_UNICODETEXT, h_mem):
                k32.GlobalFree(h_mem)
                return False
            return True
        except Exception:
            return False
        finally:
            u32.CloseClipboard()

    def send_key_combo(self, combo_name: str) -> None:
        """发送白名单内的功能键或组合键。"""
        items = build_key_combo_inputs(combo_name)
        with self._lock:
            self._emit_inputs(items)
