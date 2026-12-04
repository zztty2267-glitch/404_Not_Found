"""ConvenientBox 跨窗口共享 Graphite 暗色设计令牌与 Qt/Win32 原生视觉辅助工具。"""

from __future__ import annotations

import ctypes
import os

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap


# ---------------------------------------------------------------------------
# Unslop Obsidian Liquid Glass 曜石液态玻璃设计令牌（WCAG 2.1 AA 校验通过）
# ---------------------------------------------------------------------------
PALETTE = {
    "bg_sidebar": "#0D1017",       # 悬浮液态侧栏基底映射
    "bg_canvas": "#090B10",        # 深海曜石环境画布底色
    "bg_surface": "#12161F",       # 磨砂玻璃卡片参考表面
    "bg_raised": "#1B212E",        # 次级玻璃微件底色
    "bg_hover": "#242C3D",         # 玻璃悬停阶梯
    "bg_disabled": "#161B26",      # 禁用态底色
    "bg_input": "#0B0E14",         # 内凹暗玻璃输入槽
    "bg_console": "#080A0F",       # 输出抽屉底色
    "bg_select": "#243B63",        # 文本选区底色
    "border_subtle": "#232A38",    # 发丝级容器描边
    "border_control": "#384152",   # 控件静息描边
    "border_input": "#626C80",     # 输入框清晰边框（>= 3.0:1）
    "border_focus": "#93C5FD",     # 键盘聚焦冷冰蓝高亮环
    "scrollbar_thumb": "#5A657A",  # 极细暗色滚动条滑块（>= 3.0:1）
    "text_primary": "#F1F5F9",     # 冰川银白主文案
    "text_secondary": "#B0B8C8",   # 次要文案
    "text_muted": "#8F99AB",       # 辅助说明与元数据
    "primary_btn_bg": "#F1F5F9",   # 亮银白玻璃主按钮填充
    "primary_btn_fg": "#0B0E14",   # 主按钮深海文字
    "accent": "#2563EB",           # 克制深海冰蓝强调色（白字 5.17:1）
    "accent_hover": "#1D4ED8",     # 强调色悬停态
    "accent_text": "#FFFFFF",      # 强调色承载纯白文字
    "accent_focus": "#DBEAFE",     # 强调色聚焦环
    "danger_bg": "#2B161B",        # 克制暗红玻璃底色
    "danger_hover": "#3B1E24",     # 危险操作悬停
    "danger_fg": "#FCA5A5",        # 危险操作文字
    "border_danger": "#A64B56",    # 危险按钮描边（>= 3.0:1）
    "status_ok": "#34D399",        # 运行/就绪青翠信号灯
    "status_warn": "#FBBF24",      # 警告提示
    "status_err": "#F87171",       # 异常错误
    "status_idle": "#768196",      # 未开启状态点
    "log_info": "#7CC4FF",         # 冰蓝输出/待办高亮信息
    "log_text": "#D6DCE8",         # 终端正文文案
}

UI_FONT_FAMILY = "Noto Sans SC"
MONO_FONT_FAMILY = "Cascadia Mono"


def _relative_luminance(hex_color: str) -> float:
    """计算 sRGB 十六进制颜色的 WCAG 相对亮度。"""
    clean = hex_color.lstrip("#")
    rgb = [int(clean[i : i + 2], 16) / 255.0 for i in (0, 2, 4)]
    linear = [
        c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in rgb
    ]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def wcag_contrast(fg_hex: str, bg_hex: str) -> float:
    """计算两个十六进制色值之间的 WCAG 2.1 对比度比值。"""
    l1 = _relative_luminance(fg_hex)
    l2 = _relative_luminance(bg_hex)
    lighter, darker = max(l1, l2), min(l1, l2)
    return (lighter + 0.05) / (darker + 0.05)


def apply_windows_dark_titlebar(hwnd: int, bg_hex: str = "#141415") -> None:
    """在 Windows 10/11 上为原生窗口句柄开启暗色标题栏并同步背景色。"""
    if os.name != "nt" or not hwnd:
        return
    try:
        dark_flag = ctypes.c_int(1)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(
            hwnd, 20, ctypes.byref(dark_flag), ctypes.sizeof(dark_flag)
        )
        hex_clean = bg_hex.lstrip("#")
        r = int(hex_clean[0:2], 16)
        g = int(hex_clean[2:4], 16)
        b = int(hex_clean[4:6], 16)
        colorref = ctypes.c_uint32((b << 16) | (g << 8) | r)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(
            hwnd, 35, ctypes.byref(colorref), ctypes.sizeof(colorref)
        )
    except Exception:
        pass


def apply_windows_frameless_rounded(hwnd: int) -> None:
    """在 Windows 11 上为无边框窗口启用原生平滑圆角与柔和投影（DWMWA_WINDOW_CORNER_PREFERENCE）。"""
    if os.name != "nt" or not hwnd:
        return
    try:
        dark_flag = ctypes.c_int(1)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(
            hwnd, 20, ctypes.byref(dark_flag), ctypes.sizeof(dark_flag)
        )
        round_pref = ctypes.c_int(2)  # DWMWCP_ROUND
        ctypes.windll.dwmapi.DwmSetWindowAttribute(
            hwnd, 33, ctypes.byref(round_pref), ctypes.sizeof(round_pref)
        )
    except Exception:
        pass


def focus_existing_window(title_substring: str) -> bool:
    """在 Windows 上查找并置顶唤醒已运行的匹配标题窗口。"""
    if os.name != "nt":
        return False
    try:
        user32 = ctypes.windll.user32
        hwnd = user32.FindWindowW(None, title_substring)
        if not hwnd:
            matched: list[int] = []
            WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

            def _enum_cb(h: int, _lp: int) -> bool:
                if not user32.IsWindowVisible(h):
                    return True
                length = user32.GetWindowTextLengthW(h)
                if length <= 0:
                    return True
                buf = ctypes.create_unicode_buffer(length + 1)
                user32.GetWindowTextW(h, buf, length + 1)
                if title_substring.lower() in buf.value.lower():
                    matched.append(h)
                    return False
                return True

            user32.EnumWindows(WNDENUMPROC(_enum_cb), 0)
            if not matched:
                return False
            hwnd = matched[0]
        SW_RESTORE = 9
        user32.ShowWindow(hwnd, SW_RESTORE)
        user32.SetForegroundWindow(hwnd)
        return True
    except Exception:
        return False


def truncate_path_middle(raw_path: str, max_chars: int = 38) -> str:
    """保留首尾关键路径片段，对超长目录实施中间省略。"""
    if len(raw_path) <= max_chars or max_chars < 14:
        return raw_path
    head_len = max(10, (max_chars - 3) // 2)
    tail_len = max_chars - 3 - head_len
    return f"{raw_path[:head_len]}...{raw_path[-tail_len:]}"


def create_app_icon() -> QIcon:
    """绘制多尺寸高清晰矢量应用图标，替代默认 Tk/Qt 占位图标。"""
    icon = QIcon()
    for size in (16, 24, 32, 48, 64):
        pm = QPixmap(size, size)
        pm.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pm)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        # 深海曜石玻璃底托 + 镜面发丝描边 + 顶部折光高光
        inset = max(1.0, size * 0.06)
        radius = max(3.0, size * 0.22)
        bg_rect = QRectF(inset, inset, size - inset * 2, size - inset * 2)
        painter.setBrush(QColor("#141A24"))
        painter.setPen(QPen(QColor(241, 245, 249, 48), max(1.0, size * 0.04)))
        painter.drawRoundedRect(bg_rect, radius, radius)

        painter.setPen(QPen(QColor(255, 255, 255, 80), max(0.8, size * 0.03)))
        painter.drawLine(
            int(bg_rect.left() + radius * 0.6),
            int(bg_rect.top() + 1),
            int(bg_rect.right() - radius * 0.6),
            int(bg_rect.top() + 1),
        )

        # 居中精密箱体几何线标（冰川银白 + 冷冰蓝指示块）
        pad = size * 0.26
        box_rect = QRectF(pad, pad, size - pad * 2, size - pad * 2)
        stroke = max(1.3, size * 0.075)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(
            QPen(
                QColor(PALETTE["text_primary"]),
                stroke,
                Qt.PenStyle.SolidLine,
                Qt.PenCapStyle.RoundCap,
                Qt.PenJoinStyle.RoundJoin,
            )
        )
        inner_r = max(1.5, size * 0.08)
        painter.drawRoundedRect(box_rect, inner_r, inner_r)

        mid_y = size * 0.44
        path = QPainterPath()
        path.moveTo(pad, mid_y)
        path.lineTo(size - pad, mid_y)
        painter.drawPath(path)

        dot_size = max(2.2, size * 0.14)
        dot_x = (size - dot_size) * 0.5
        dot_y = size * 0.56
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(PALETTE["log_info"]))
        painter.drawRoundedRect(
            QRectF(dot_x, dot_y, dot_size, max(1.6, dot_size * 0.65)),
            max(0.8, dot_size * 0.25),
            max(0.8, dot_size * 0.25),
        )

        painter.end()
        icon.addPixmap(pm)
    return icon
