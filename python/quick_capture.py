"""全局灵感与待办秒记小窗：按热键呼出，回车即写入 Markdown 笔记（PySide6 Spotlight 质感浮窗）。"""

from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import datetime
import os
from pathlib import Path
import re
import sys
import tempfile
import threading
import time
from typing import Iterable, Iterator

from PySide6.QtCore import QPoint, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QKeyEvent,
    QLinearGradient,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPen,
    QRadialGradient,
)
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from common_config import expand_path, load_config
import toolbox_core
from ui_theme import (
    MONO_FONT_FAMILY,
    PALETTE,
    UI_FONT_FAMILY,
    create_app_icon,
    focus_existing_window,
)


TODO_PREFIX_RE = re.compile(r"^(?:/t|/todo|todo[:：\s]+)\s*", re.IGNORECASE)
H2_HEADER_RE = re.compile(r"^##\s+.+$")
_IN_PROCESS_LOCK = threading.Lock()
DRAFT_PATH = Path(tempfile.gettempdir()) / "convenientbox_quickcapture_draft.txt"


def format_note_entry(raw_content: str, now: datetime | None = None) -> str:
    """将用户输入格式化为带时间戳的 Markdown 条目。"""
    current_time = now or datetime.now()
    timestamp = current_time.strftime("%H:%M:%S")
    cleaned = raw_content.strip()
    if not cleaned:
        raise ValueError("笔记内容不能为空")

    is_todo = False
    match = TODO_PREFIX_RE.match(cleaned)
    if match:
        is_todo = True
        cleaned = cleaned[match.end() :].strip()
        if not cleaned:
            raise ValueError("待办内容不能为空")

    lines = [line.rstrip() for line in cleaned.splitlines()]
    prefix = f"- [ ] [{timestamp}] " if is_todo else f"- [{timestamp}] "

    if len(lines) == 1:
        return f"{prefix}{lines[0]}"

    # 多行内容保持在同一个 Markdown 列表项缩进下
    indented = [f"  {line}" if line else "" for line in lines[1:]]
    return "\n".join([f"{prefix}{lines[0]}", *indented])


def resolve_note_file(cfg: dict, now: datetime | None = None) -> Path:
    """根据配置解析目标 Markdown 文件路径（inbox 或 daily 模式）。"""
    current_time = now or datetime.now()
    qc_cfg = cfg.get("quick_capture", {})
    notes_dir = expand_path(qc_cfg.get("notes_dir", "~/Documents/QuickNotes"))
    mode = str(qc_cfg.get("mode", "inbox")).lower()

    if mode == "daily":
        return notes_dir / f"{current_time.strftime('%Y-%m-%d')}.md"
    inbox_name = str(qc_cfg.get("inbox_filename", "Inbox.md"))
    return notes_dir / inbox_name


@contextmanager
def _file_lock(target_path: Path, timeout_sec: float = 4.0) -> Iterator[None]:
    """进程内互斥 + 跨进程 O_EXCL 锁文件（兼容 Windows NTFS DELETE_PENDING 瞬态 PermissionError）。"""
    lock_path = target_path.with_name(f".{target_path.name}.lock")
    with _IN_PROCESS_LOCK:
        deadline = time.monotonic() + timeout_sec
        acquired = False

        while time.monotonic() < deadline:
            try:
                fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                os.write(fd, str(os.getpid()).encode("ascii"))
                os.close(fd)
                acquired = True
                break
            except FileExistsError:
                try:
                    if time.time() - lock_path.stat().st_mtime > 30:
                        lock_path.unlink(missing_ok=True)
                except OSError:
                    pass
                time.sleep(0.03)
            except PermissionError:
                # Windows NTFS 在前一个锁刚被 unlink 进入 DELETE_PENDING 瞬间会抛出 PermissionError
                time.sleep(0.03)

        if not acquired:
            raise TimeoutError(f"获取笔记写入锁超时: {lock_path}")

        try:
            yield
        finally:
            try:
                lock_path.unlink(missing_ok=True)
            except PermissionError:
                pass


def _insert_entry_into_inbox(existing: str, date_header: str, entry: str) -> str:
    """按精确行匹配定位日期小节，并将新条目插入到该小节末尾（下一标题前）。"""
    if not existing.strip():
        return f"# Quick Capture Inbox\n\n{date_header}\n\n{entry}\n"

    lines = existing.splitlines()
    target_idx: int | None = None
    for idx, line in enumerate(lines):
        if line.strip() == date_header:
            target_idx = idx
            break

    if target_idx is None:
        sep = "\n" if existing.endswith("\n") else "\n\n"
        return f"{existing}{sep}{date_header}\n\n{entry}\n"

    next_section_idx = len(lines)
    for idx in range(target_idx + 1, len(lines)):
        if H2_HEADER_RE.match(lines[idx].strip()):
            next_section_idx = idx
            break

    insert_pos = next_section_idx
    while insert_pos > target_idx + 1 and lines[insert_pos - 1].strip() == "":
        insert_pos -= 1

    entry_lines = entry.splitlines()
    if insert_pos == target_idx + 1:
        new_lines = lines[:insert_pos] + ["", *entry_lines] + lines[insert_pos:]
    else:
        new_lines = lines[:insert_pos] + entry_lines + lines[insert_pos:]

    return "\n".join(new_lines) + "\n"


def _atomic_write_text(target_path: Path, text: str) -> None:
    """先写入临时文件再原子替换目标文件（含 Windows 瞬态占用重试）。"""
    tmp_path = target_path.with_name(f".{target_path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        tmp_path.write_text(text, encoding="utf-8")
        for attempt in range(5):
            try:
                os.replace(tmp_path, target_path)
                break
            except PermissionError:
                if attempt == 4:
                    raise
                time.sleep(0.03)
    finally:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)


def append_note(
    content: str,
    *,
    note_file: Path | None = None,
    mode: str | None = None,
    now: datetime | None = None,
    cfg: dict | None = None,
) -> Path:
    """并发安全地将笔记条目追加写入 Markdown 文件。"""
    current_time = now or datetime.now()
    active_cfg = cfg if cfg is not None else load_config()
    qc_cfg = active_cfg.get("quick_capture", {})
    effective_mode = (mode or str(qc_cfg.get("mode", "inbox"))).lower()
    target_path = note_file or resolve_note_file(active_cfg, current_time)

    target_path.parent.mkdir(parents=True, exist_ok=True)
    entry = format_note_entry(content, current_time)
    date_header = f"## {current_time.strftime('%Y-%m-%d')}"

    with _file_lock(target_path):
        existing = target_path.read_text(encoding="utf-8") if target_path.exists() else ""

        if effective_mode == "daily":
            if not existing.strip():
                new_text = f"# {current_time.strftime('%Y-%m-%d')} 随手记\n\n{entry}\n"
            else:
                sep = "" if existing.endswith("\n") else "\n"
                new_text = f"{existing}{sep}{entry}\n"
        else:
            new_text = _insert_entry_into_inbox(existing, date_header, entry)

        _atomic_write_text(target_path, new_text)

    return target_path


class _CaptureTextEdit(QPlainTextEdit):
    """自定义多行输入框：Enter 提交、Shift+Enter 换行、Tab 切出焦点不插制表符、Esc 关闭。"""

    submitRequested = Signal()
    escapePressed = Signal()
    tabForwardRequested = Signal()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        key = event.key()
        mods = event.modifiers()

        if key == Qt.Key.Key_Escape:
            event.accept()
            self.escapePressed.emit()
            return

        if key == Qt.Key.Key_Tab and not (mods & Qt.KeyboardModifier.ControlModifier):
            event.accept()
            self.tabForwardRequested.emit()
            return

        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if mods & Qt.KeyboardModifier.ShiftModifier:
                super().keyPressEvent(event)
                return
            event.accept()
            self.submitRequested.emit()
            return

        super().keyPressEvent(event)


class QuickCaptureWindow(QWidget):
    """Spotlight 质感无边框圆角秒记浮窗（Graphite 深灰 + 物理圆角 + 草稿自动防丢）。"""

    _IDLE_HINT = "Enter 保存  ·  Shift+Enter 换行  ·  /t 记待办  ·  Esc 暂存关闭"
    _TODO_HINT = "待办模式 (- [ ])  ·  Enter 保存  ·  Shift+Enter 换行"
    _SHADOW_MARGIN = 6
    _CARD_W = 600
    _CARD_H = 192

    def __init__(self, cfg: dict, *, config_warning: str | None = None) -> None:
        self._qt_app = QApplication.instance() or QApplication(sys.argv)
        super().__init__()
        self.cfg = cfg
        self._drag_offset: QPoint | None = None
        self._has_error = False
        self._closing = False
        self._close_timer = QTimer(self)
        self._close_timer.setSingleShot(True)
        self._close_timer.timeout.connect(lambda: self._close(save_draft=False))

        self.setWindowTitle("Quick Capture")
        self.setWindowIcon(create_app_icon())
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)

        qc_cfg = cfg.get("quick_capture", {})
        try:
            alpha = min(1.0, max(0.45, float(qc_cfg.get("window_opacity", 0.97))))
            self.setWindowOpacity(alpha)
        except (TypeError, ValueError):
            pass

        total_w = self._CARD_W + self._SHADOW_MARGIN * 2
        total_h = self._CARD_H + self._SHADOW_MARGIN * 2
        self.setFixedSize(total_w, total_h)

        screen = self._qt_app.primaryScreen()
        if screen is not None:
            geo = screen.availableGeometry()
            pos_x = geo.x() + max(0, (geo.width() - total_w) // 2)
            pos_y = geo.y() + int(geo.height() * 0.22)
            self.move(pos_x, pos_y)

        # 主卡片内容容器（留出抗锯齿阴影边距）
        root_layout = QVBoxLayout(self)
        root_layout.setContentsMargins(
            self._SHADOW_MARGIN + 18,
            self._SHADOW_MARGIN + 14,
            self._SHADOW_MARGIN + 18,
            self._SHADOW_MARGIN + 14,
        )
        root_layout.setSpacing(10)

        # 1. 顶栏
        header_row = QHBoxLayout()
        header_row.setContentsMargins(0, 0, 0, 0)
        header_row.setSpacing(8)

        mark_lbl = QLabel()
        mark_lbl.setPixmap(create_app_icon().pixmap(16, 16))
        mark_lbl.setFixedSize(16, 16)
        header_row.addWidget(mark_lbl)

        title_lbl = QLabel("秒记灵感 / 待办")
        title_font = QFont(UI_FONT_FAMILY, 10, QFont.Weight.Bold)
        title_font.setStyleStrategy(QFont.StyleStrategy.PreferAntialias)
        title_lbl.setFont(title_font)
        title_lbl.setStyleSheet(f"color: {PALETTE['text_primary']}; letter-spacing: 0.2px;")
        header_row.addWidget(title_lbl)

        self.todo_tag = QLabel("待办")
        self.todo_tag.setFont(QFont(UI_FONT_FAMILY, 9, QFont.Weight.Medium))
        self.todo_tag.setStyleSheet(
            f"color: {PALETTE['log_info']}; background: rgba(37, 99, 235, 0.20); "
            "border: 1px solid rgba(126, 178, 255, 0.35); border-radius: 6px; padding: 1px 7px;"
        )
        self.todo_tag.setVisible(False)
        header_row.addWidget(self.todo_tag)

        header_row.addStretch(1)

        target_path = resolve_note_file(cfg)
        self.target_lbl = QLabel(f"写入 {target_path.name}")
        self.target_lbl.setFont(QFont(MONO_FONT_FAMILY, 9))
        self.target_lbl.setStyleSheet(f"color: {PALETTE['text_muted']};")
        self.target_lbl.setToolTip(f"保存路径: {target_path}")
        header_row.addWidget(self.target_lbl)

        self.close_btn = QPushButton("×")
        self.close_btn.setFixedSize(26, 26)
        self.close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.close_btn.setToolTip("Esc · 暂存草稿并关闭")
        self.close_btn.setStyleSheet(
            f"QPushButton {{ background: rgba(255, 255, 255, 0.05); color: {PALETTE['text_secondary']}; "
            "border: 1px solid rgba(255, 255, 255, 0.10); border-radius: 8px; "
            "font-size: 14px; font-weight: 500; padding-bottom: 1px; }}"
            "QPushButton:hover { background: rgba(239, 68, 68, 0.78); color: #FFFFFF; "
            "border: 1px solid rgba(255, 160, 160, 0.40); }"
            "QPushButton:pressed { background: rgba(220, 38, 38, 0.88); }"
            f"QPushButton:focus {{ border: 1px solid {PALETTE['border_focus']}; }}"
        )
        self.close_btn.clicked.connect(lambda: self._close(save_draft=True))
        header_row.addWidget(self.close_btn)
        root_layout.addLayout(header_row)

        # 2. 多行编辑区（无丑灰滚动条、柔和聚焦描边）
        self.text_box = _CaptureTextEdit()
        editor_font = QFont(UI_FONT_FAMILY, 10, QFont.Weight.Normal)
        editor_font.setStyleStrategy(QFont.StyleStrategy.PreferAntialias)
        self.text_box.setFont(editor_font)
        self.text_box.setPlaceholderText("记下想法、命令或灵感，输入 /t 开头记为待办")
        self.text_box.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.text_box.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._apply_editor_border(error=False)
        self.text_box.textChanged.connect(self._on_text_changed)
        self.text_box.submitRequested.connect(self._submit)
        self.text_box.escapePressed.connect(lambda: self._close(save_draft=True))
        self.text_box.tabForwardRequested.connect(self.save_btn.setFocus if hasattr(self, "save_btn") else self.focusNextChild)
        root_layout.addWidget(self.text_box, 1)

        # 3. 底部提示与液态珍珠玻璃主按钮
        footer_row = QHBoxLayout()
        footer_row.setContentsMargins(0, 0, 0, 0)
        footer_row.setSpacing(12)

        self.status_lbl = QLabel(self._IDLE_HINT)
        hint_font = QFont(UI_FONT_FAMILY, 9, QFont.Weight.Normal)
        hint_font.setStyleStrategy(QFont.StyleStrategy.PreferAntialias)
        self.status_lbl.setFont(hint_font)
        self.status_lbl.setStyleSheet(f"color: {PALETTE['text_muted']};")
        footer_row.addWidget(self.status_lbl, 1)

        self.save_btn = QPushButton("保存")
        self.save_btn.setFixedHeight(31)
        self.save_btn.setMinimumWidth(72)
        self.save_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        save_font = QFont(UI_FONT_FAMILY, 9, QFont.Weight.Medium)
        save_font.setStyleStrategy(QFont.StyleStrategy.PreferAntialias)
        self.save_btn.setFont(save_font)
        self.save_btn.setStyleSheet(
            "QPushButton { "
            "background: qlineargradient(x1:0, y1:0, x2:0, y2:1, "
            "stop:0 rgba(255, 255, 255, 0.96), stop:1 rgba(226, 232, 248, 0.88)); "
            "color: #0B0F1A; "
            "border: 1px solid rgba(255, 255, 255, 0.86); "
            "border-radius: 9px; padding: 0 16px; font-weight: 500; }"
            "QPushButton:hover { "
            "background: qlineargradient(x1:0, y1:0, x2:0, y2:1, "
            "stop:0 #FFFFFF, stop:1 rgba(238, 243, 255, 0.95)); "
            "border: 1px solid #FFFFFF; }"
            "QPushButton:pressed { background: rgba(214, 222, 240, 0.92); }"
            f"QPushButton:focus {{ border: 2px solid {PALETTE['accent']}; }}"
        )
        self.save_btn.clicked.connect(self._submit)
        footer_row.addWidget(self.save_btn)
        root_layout.addLayout(footer_row)

        # 重连正确的 Tab 跳转信号（save_btn 已构造完成）
        self.text_box.tabForwardRequested.disconnect()
        self.text_box.tabForwardRequested.connect(lambda: self.save_btn.setFocus(Qt.FocusReason.TabFocusReason))

        # 恢复暂存草稿
        restored = False
        try:
            if DRAFT_PATH.exists():
                draft = DRAFT_PATH.read_text(encoding="utf-8").strip()
                if draft:
                    self.text_box.setPlainText(draft)
                    cursor = self.text_box.textCursor()
                    cursor.movePosition(cursor.MoveOperation.End)
                    self.text_box.setTextCursor(cursor)
                    restored = True
        except OSError:
            pass

        if config_warning:
            self._set_status("个人配置存在语法错误（已按默认路径写入）", PALETTE["status_warn"])
        elif restored:
            if self.text_box.toPlainText().lstrip().startswith("/t"):
                self.todo_tag.setVisible(True)
                self._set_status(f"已恢复上次草稿 · {self._TODO_HINT}", PALETTE["log_info"])
            else:
                self._set_status(f"已恢复上次暂存草稿 · {self._IDLE_HINT}", PALETTE["log_info"])

        self.show()
        self.activateWindow()
        self.text_box.setFocus()

    def _apply_editor_border(self, *, error: bool) -> None:
        border_color = PALETTE["status_err"] if error else "rgba(241, 245, 249, 0.14)"
        focus_color = PALETTE["status_err"] if error else PALETTE["border_focus"]
        self.text_box.setStyleSheet(
            f"QPlainTextEdit {{ background: rgba(9, 12, 18, 215); color: {PALETTE['text_primary']}; "
            f"border: 1px solid {border_color}; border-radius: 10px; padding: 8px 10px; "
            f"selection-background-color: {PALETTE['bg_select']}; }}"
            f"QPlainTextEdit:focus {{ border: 1px solid {focus_color}; }}"
            "QScrollBar:vertical { background: transparent; width: 5px; margin: 4px 2px 4px 0; }"
            "QScrollBar::handle:vertical { background: rgba(176, 184, 200, 0.28); border-radius: 2px; min-height: 20px; }"
            "QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }"
            "QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }"
        )

    def _set_status(self, text: str, color_hex: str) -> None:
        self.status_lbl.setText(text)
        self.status_lbl.setStyleSheet(f"color: {color_hex};")

    def status_text(self) -> str:
        """返回当前底部状态提示文字（供 UI 与回归测试读取）。"""
        return self.status_lbl.text()

    def _on_text_changed(self) -> None:
        if self._has_error:
            self._has_error = False
            self._apply_editor_border(error=False)

        content = self.text_box.toPlainText().lstrip()
        if TODO_PREFIX_RE.match(content):
            self.todo_tag.setVisible(True)
            self._set_status(self._TODO_HINT, PALETTE["log_info"])
        else:
            self.todo_tag.setVisible(False)
            self._set_status(self._IDLE_HINT, PALETTE["text_muted"])

    def _submit(self) -> None:
        if self._closing:
            return
        content = self.text_box.toPlainText().strip()
        if not content:
            self._has_error = True
            self._apply_editor_border(error=True)
            self._set_status("请先输入内容后再保存（Esc 可关闭）", PALETTE["status_err"])
            return

        if TODO_PREFIX_RE.fullmatch(content):
            self._has_error = True
            self._apply_editor_border(error=True)
            self._set_status("请在 /t 后补充待办内容后再保存", PALETTE["status_err"])
            return

        try:
            saved = append_note(content, cfg=self.cfg)
        except Exception as exc:
            self._has_error = True
            self._apply_editor_border(error=True)
            self._set_status(f"保存失败：{exc}", PALETTE["status_err"])
            return

        try:
            DRAFT_PATH.unlink(missing_ok=True)
        except OSError:
            pass

        self._closing = True
        self.save_btn.setEnabled(False)
        self.text_box.setReadOnly(True)
        self._set_status(f"已写入 {saved.name}", PALETTE["status_ok"])
        self._close_timer.start(550)

    def _close(self, *, save_draft: bool = False) -> None:
        if save_draft:
            try:
                pending = self.text_box.toPlainText().strip()
                if pending:
                    DRAFT_PATH.write_text(pending, encoding="utf-8")
                else:
                    DRAFT_PATH.unlink(missing_ok=True)
            except OSError:
                pass
        self._close_timer.stop()
        self.close()

    def paintEvent(self, _event) -> None:  # type: ignore[override]
        """抗锯齿自绘曜石液态玻璃浮窗：半透明冷玻璃基底、双极光内衬与镜面高光边。"""
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        m = self._SHADOW_MARGIN
        card_rect = QRectF(m, m, self.width() - m * 2, self.height() - m * 2)

        # 收敛型边缘中性影
        for step, alpha in ((3, 22), (1.5, 42)):
            shadow_rect = card_rect.adjusted(-step, -step + 1.5, step, step + 2)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(0, 0, 0, alpha))
            painter.drawRoundedRect(shadow_rect, 14 + step * 0.4, 14 + step * 0.4)

        # 曜石液态玻璃主体渐变 + 斜向丝绸流光带叠加（增强通透与冰蓝折光层次）
        path = QPainterPath()
        path.addRoundedRect(card_rect, 14.0, 14.0)

        glass_grad = QLinearGradient(card_rect.topLeft(), card_rect.bottomRight())
        glass_grad.setColorAt(0.0, QColor(28, 39, 58, 224))
        glass_grad.setColorAt(0.45, QColor(15, 22, 35, 232))
        glass_grad.setColorAt(1.0, QColor(10, 14, 24, 238))
        painter.fillPath(path, glass_grad)

        painter.save()
        painter.setClipPath(path)

        silk_ribbon = QLinearGradient(
            card_rect.left(),
            card_rect.bottom(),
            card_rect.right(),
            card_rect.top(),
        )
        silk_ribbon.setColorAt(0.0, QColor(37, 99, 235, 0))
        silk_ribbon.setColorAt(0.30, QColor(56, 130, 246, 48))
        silk_ribbon.setColorAt(0.50, QColor(124, 196, 255, 58))
        silk_ribbon.setColorAt(0.70, QColor(45, 212, 191, 34))
        silk_ribbon.setColorAt(1.0, QColor(45, 212, 191, 0))
        painter.fillPath(path, silk_ribbon)

        crest_glow = QRadialGradient(card_rect.left() + card_rect.width() * 0.25, card_rect.top() + 18, 260)
        crest_glow.setColorAt(0.0, QColor(224, 242, 254, 42))
        crest_glow.setColorAt(1.0, QColor(186, 230, 253, 0))
        painter.fillPath(path, crest_glow)
        painter.restore()

        # 斜角镜面折光渐变外框与顶部柔和反射弧
        rim_grad = QLinearGradient(card_rect.topLeft(), card_rect.bottomRight())
        rim_grad.setColorAt(0.0, QColor(255, 255, 255, 118))
        rim_grad.setColorAt(0.35, QColor(255, 255, 255, 36))
        rim_grad.setColorAt(0.75, QColor(125, 211, 252, 52))
        rim_grad.setColorAt(1.0, QColor(255, 255, 255, 84))
        painter.setPen(QPen(rim_grad, 1.15))
        painter.drawRoundedRect(card_rect.adjusted(0.6, 0.6, -0.6, -0.6), 13.5, 13.5)

        top_sheen = QLinearGradient(card_rect.left() + 14, card_rect.top(), card_rect.right() - 14, card_rect.top())
        top_sheen.setColorAt(0.0, QColor(255, 255, 255, 0))
        top_sheen.setColorAt(0.25, QColor(255, 255, 255, 115))
        top_sheen.setColorAt(0.75, QColor(224, 242, 254, 95))
        top_sheen.setColorAt(1.0, QColor(255, 255, 255, 0))
        painter.setPen(QPen(top_sheen, 1.0))
        painter.drawLine(
            int(card_rect.left() + 14),
            int(card_rect.top() + 1),
            int(card_rect.right() - 14),
            int(card_rect.top() + 1),
        )
        painter.end()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._drag_offset is not None and (event.buttons() & Qt.MouseButton.LeftButton):
            self.move(event.globalPosition().toPoint() - self._drag_offset)
            event.accept()

    def mouseReleaseEvent(self, _event: QMouseEvent) -> None:
        self._drag_offset = None

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_Escape:
            event.accept()
            self._close(save_draft=True)
            return
        super().keyPressEvent(event)

    def run(self) -> int:
        """启动 Qt 事件循环。"""
        self.show()
        return self._qt_app.exec()


def build_parser() -> argparse.ArgumentParser:
    """构建命令行参数解析器。"""
    parser = argparse.ArgumentParser(description="全局灵感与待办秒记小窗")
    parser.add_argument("--add", type=str, default=None, help="不弹窗，直接通过命令行追加一条笔记")
    return parser


def main(argv: Iterable[str] | None = None) -> int:
    """脚本入口函数（配置损坏时兜底安全启动）。"""
    args = build_parser().parse_args(list(argv) if argv is not None else None)
    cfg, cfg_err = toolbox_core.load_config_safe()

    if args.add is not None:
        saved = append_note(args.add, cfg=cfg)
        print(f"已记录至: {saved}")
        return 0

    mutex_handle = toolbox_core.acquire_named_mutex("Local\\ConvenientScript_QuickCapture")
    if mutex_handle is None:
        focus_existing_window("Quick Capture")
        return 0

    try:
        app = QuickCaptureWindow(cfg, config_warning=cfg_err)
        return app.run()
    finally:
        toolbox_core.release_named_mutex(mutex_handle)


if __name__ == "__main__":
    raise SystemExit(main())
