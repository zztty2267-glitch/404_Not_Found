"""屏幕效率工具模块：全屏像素放大镜取色、历史色卡存储与 Windows 原生 WinRT 离线 OCR。"""

from __future__ import annotations

import colorsys
from datetime import datetime
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import threading
from typing import Any, Callable

from PIL import Image, ImageGrab, ImageOps
from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtGui import QColor, QFont, QImage, QKeyEvent, QMouseEvent, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QApplication, QWidget

from common_config import ROOT_DIR
from ui_theme import UI_FONT_FAMILY, MONO_FONT_FAMILY


DEFAULT_COLOR_HISTORY_PATH = ROOT_DIR / "logs" / "color_history.json"
CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

# Windows 原生 WinRT OCR PowerShell 调用脚本（纯离线执行，无外部依赖）
_WINRT_OCR_PS = r"""
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
})[0]
function AwaitOp($WinRtTask, $ResultType) {
    $asTask = $asTaskGeneric.MakeGenericMethod($ResultType)
    $netTask = $asTask.Invoke($null, @($WinRtTask))
    $netTask.Wait(-1) | Out-Null
    return $netTask.Result
}
[void][Windows.Storage.StorageFile, Windows.Storage, ContentType=WindowsRuntime]
[void][Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics.Imaging, ContentType=WindowsRuntime]
[void][Windows.Graphics.Imaging.SoftwareBitmap, Windows.Graphics.Imaging, ContentType=WindowsRuntime]
[void][Windows.Media.Ocr.OcrEngine, Windows.Media.Ocr, ContentType=WindowsRuntime]
[void][Windows.Media.Ocr.OcrResult, Windows.Media.Ocr, ContentType=WindowsRuntime]
[void][Windows.Globalization.Language, Windows.Globalization, ContentType=WindowsRuntime]

$imgPath = $env:CBOX_OCR_IMG
$reqLang = $env:CBOX_OCR_LANG
$file = AwaitOp ([Windows.Storage.StorageFile]::GetFileFromPathAsync($imgPath)) ([Windows.Storage.StorageFile])
$stream = AwaitOp ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
$decoder = AwaitOp ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
$bitmap = AwaitOp ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
$engine = $null
if ($reqLang) {
    try {
        $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage([Windows.Globalization.Language]::new($reqLang))
    } catch {}
}
if ($null -eq $engine) {
    $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
}
if ($null -eq $engine) {
    Write-Error "No available Windows OCR recognizer language installed."
    exit 2
}
$result = AwaitOp ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
$lines = $result.Lines | ForEach-Object { $_.Text }
Write-Output ($lines -join "`n")
$stream.Dispose()
"""

# 清除 WinRT OCR 在中文字符间插入的孤立单空格
_CJK_BETWEEN_SPACE_RE = re.compile(r"(?<=[\u4e00-\u9fff\u3000-\u303f\uff00-\uffef])\s+(?=[\u4e00-\u9fff\u3000-\u303f\uff00-\uffef])")


def rgb_to_formats(r: int, g: int, b: int) -> dict[str, str]:
    """将 0-255 的 RGB 值转换为 HEX / RGB / HSL / CSS RGBA 四种常用格式字符串。"""
    rc = max(0, min(255, int(r)))
    gc = max(0, min(255, int(g)))
    bc = max(0, min(255, int(b)))
    h, l, s = colorsys.rgb_to_hls(rc / 255.0, gc / 255.0, bc / 255.0)
    return {
        "hex": f"#{rc:02X}{gc:02X}{bc:02X}",
        "rgb": f"rgb({rc}, {gc}, {bc})",
        "hsl": f"hsl({round(h * 360)}, {round(s * 100)}%, {round(l * 100)}%)",
        "rgba": f"rgba({rc}, {gc}, {bc}, 1)",
    }


def clean_winrt_ocr_text(raw_text: str) -> str:
    """清理 Windows WinRT OCR 中文识别中汉字之间多余空格，保留英文词距与段落换行。"""
    if not raw_text:
        return ""
    lines = [_CJK_BETWEEN_SPACE_RE.sub("", ln).strip() for ln in raw_text.splitlines()]
    return "\n".join(ln for ln in lines if ln != "")


def _prepare_ocr_image(src: Path) -> Path:
    """将小尺寸或非标准图统一扩边留白转为临时 PNG，显著提高边缘文字 OCR 准确度。"""
    with Image.open(src) as opened:
        im = ImageOps.exif_transpose(opened)
        if im.mode != "RGB":
            if "A" in im.getbands():
                rgba = im.convert("RGBA")
                bg = Image.new("RGB", rgba.size, (255, 255, 255))
                bg.paste(rgba, mask=rgba.split()[3])
                im = bg
            else:
                im = im.convert("RGB")
        # 若图像较小则适度等比放大到长边至少 280px，增强 WinRT OCR 识别率
        if max(im.width, im.height) < 280:
            scale = min(3.0, 280.0 / max(1, max(im.width, im.height)))
            im = im.resize(
                (max(1, int(im.width * scale)), max(1, int(im.height * scale))),
                Image.Resampling.LANCZOS,
            )
        padded = ImageOps.expand(im, border=16, fill=(255, 255, 255))
        fd, tmp_name = tempfile.mkstemp(prefix="cbox_ocr_", suffix=".png")
        os.close(fd)
        tmp_path = Path(tmp_name)
        padded.save(tmp_path, format="PNG")
        return tmp_path


def run_winrt_ocr(image_path: str | Path, lang: str = "zh-Hans-CN") -> dict[str, Any]:
    """调用 Windows 原生 WinRT OCR 离线引擎识别图片中的中英文文本。"""
    src = Path(image_path)
    if not src.is_file():
        return {"ok": False, "text": "", "lines": 0, "lang": lang, "error": f"找不到图片文件: {src}"}
    if os.name != "nt":
        return {"ok": False, "text": "", "lines": 0, "lang": lang, "error": "WinRT OCR 仅支持 Windows 系统"}

    tmp_png: Path | None = None
    try:
        tmp_png = _prepare_ocr_image(src)
        env = os.environ.copy()
        env["CBOX_OCR_IMG"] = str(tmp_png)
        env["CBOX_OCR_LANG"] = lang or "zh-Hans-CN"
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", _WINRT_OCR_PS],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=20,
            env=env,
            creationflags=CREATE_NO_WINDOW,
        )
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout or "OCR 执行失败").strip()
            return {"ok": False, "text": "", "lines": 0, "lang": lang, "error": err}
        cleaned = clean_winrt_ocr_text(proc.stdout or "")
        line_cnt = len(cleaned.splitlines()) if cleaned else 0
        return {"ok": True, "text": cleaned, "lines": line_cnt, "lang": lang, "error": ""}
    except Exception as exc:
        return {"ok": False, "text": "", "lines": 0, "lang": lang, "error": str(exc)}
    finally:
        if tmp_png is not None:
            try:
                tmp_png.unlink(missing_ok=True)
            except OSError:
                pass


def ocr_from_clipboard(lang: str = "zh-Hans-CN") -> dict[str, Any]:
    """读取剪贴板中的截图位图或复制的图片文件路径并执行离线 OCR。"""
    try:
        clip_data = ImageGrab.grabclipboard()
    except Exception as exc:
        return {"ok": False, "text": "", "lines": 0, "lang": lang, "error": f"读取剪贴板图片失败: {exc}"}

    if isinstance(clip_data, list):
        for entry in clip_data:
            p = Path(entry)
            if p.is_file():
                return run_winrt_ocr(p, lang=lang)
        return {"ok": False, "text": "", "lines": 0, "lang": lang, "error": "剪贴板中没有有效图片文件"}

    if isinstance(clip_data, Image.Image):
        fd, tmp_name = tempfile.mkstemp(prefix="cbox_clipocr_", suffix=".png")
        os.close(fd)
        tmp_path = Path(tmp_name)
        try:
            clip_data.save(tmp_path, format="PNG")
            return run_winrt_ocr(tmp_path, lang=lang)
        finally:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass

    return {"ok": False, "text": "", "lines": 0, "lang": lang, "error": "当前剪贴板内没有图片，请先截图或复制图片"}


class ColorHistoryStore:
    """线程安全的近期取色记录存储。"""

    def __init__(self, path: Path | None = None, *, max_items: int = 24) -> None:
        self.path = Path(path) if path is not None else DEFAULT_COLOR_HISTORY_PATH
        self.max_items = max(6, int(max_items))
        self._lock = threading.Lock()
        self._items: list[dict[str, str]] = []
        self._load()

    def _load(self) -> None:
        if not self.path.exists():
            self._items = []
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8-sig"))
            self._items = [x for x in data if isinstance(x, dict) and isinstance(x.get("hex"), str)] if isinstance(data, list) else []
        except Exception:
            self._items = []

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(self._items, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.path)

    def add(self, color_dict: dict[str, str]) -> list[dict[str, str]]:
        """新增一条取色记录并去重置顶，返回更新后的完整列表。"""
        hex_code = str(color_dict.get("hex", "")).upper()
        if not hex_code:
            return self.list_items()
        entry = {
            "hex": hex_code,
            "rgb": str(color_dict.get("rgb", "")),
            "hsl": str(color_dict.get("hsl", "")),
            "rgba": str(color_dict.get("rgba", "")),
            "ts": datetime.now().strftime("%H:%M:%S"),
        }
        with self._lock:
            self._items = [entry] + [x for x in self._items if x.get("hex", "").upper() != hex_code]
            self._items = self._items[: self.max_items]
            self._save()
            return [dict(x) for x in self._items]

    def delete(self, hex_code: str) -> list[dict[str, str]]:
        """移除指定 HEX 色值历史记录。"""
        target = hex_code.strip().upper()
        with self._lock:
            self._items = [x for x in self._items if x.get("hex", "").upper() != target]
            self._save()
            return [dict(x) for x in self._items]

    def list_items(self) -> list[dict[str, str]]:
        with self._lock:
            return [dict(x) for x in self._items]


def _grab_virtual_desktop_qimage() -> tuple[QImage, QRect]:
    """按物理全屏抓取虚拟桌面图像并对齐 Qt 逻辑虚拟桌面矩形（免疫系统 DPI 偏移）。"""
    qt_app = QApplication.instance()
    v_rect = QRect(0, 0, 1920, 1080)
    if qt_app is not None:
        screens = qt_app.screens()
        if screens:
            union = QRect()
            for scr in screens:
                union = union.united(scr.geometry())
            v_rect = union

    pil_img = ImageGrab.grab(all_screens=True).convert("RGBA")
    data = pil_img.tobytes("raw", "RGBA")
    qimg = QImage(data, pil_img.width, pil_img.height, pil_img.width * 4, QImage.Format.Format_RGBA8888).copy()
    return qimg, v_rect


class ScreenColorPickerOverlay(QWidget):
    """全屏高清像素放大镜取色浮层：左键采色，右键或 Esc 取消。"""

    def __init__(
        self,
        on_picked: Callable[[dict[str, str]], None],
        on_cancel: Callable[[], None] | None = None,
    ) -> None:
        super().__init__()
        self._on_picked = on_picked
        self._on_cancel = on_cancel
        self._desktop_qimg, v_rect = _grab_virtual_desktop_qimage()
        self._desktop_pixmap = QPixmap.fromImage(self._desktop_qimg)
        self._cursor_local = QPoint(v_rect.width() // 2, v_rect.height() // 2)
        self._finished = False

        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.setGeometry(v_rect)
        self.show()
        self.raise_()
        self.activateWindow()

    def _sample_pixel(self, local_pt: QPoint) -> tuple[int, int, int, QPoint]:
        w = max(1, self.width())
        h = max(1, self.height())
        px = max(0, min(self._desktop_qimg.width() - 1, int(round(local_pt.x() * self._desktop_qimg.width() / w))))
        py = max(0, min(self._desktop_qimg.height() - 1, int(round(local_pt.y() * self._desktop_qimg.height() / h))))
        col = self._desktop_qimg.pixelColor(px, py)
        return col.red(), col.green(), col.blue(), QPoint(px, py)

    def paintEvent(self, _event) -> None:  # type: ignore[override]
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.drawPixmap(self.rect(), self._desktop_pixmap)

        r, g, b, img_pt = self._sample_pixel(self._cursor_local)
        formats = rgb_to_formats(r, g, b)

        # 绘制 11x11 像素放大镜框与中心像素十字准星
        grid = 11
        half = grid // 2
        cell = 13
        box_size = grid * cell
        offset_x = 22 if self._cursor_local.x() + box_size + 36 < self.width() else -(box_size + 22)
        offset_y = 22 if self._cursor_local.y() + box_size + 84 < self.height() else -(box_size + 80)
        mag_x = self._cursor_local.x() + offset_x
        mag_y = self._cursor_local.y() + offset_y

        panel_rect = QRect(mag_x - 6, mag_y - 6, box_size + 12, box_size + 62)
        painter.setPen(QPen(QColor(255, 255, 255, 70), 1.2))
        painter.setBrush(QColor(11, 15, 24, 232))
        painter.drawRoundedRect(panel_rect, 12, 12)

        for dy in range(-half, half + 1):
            for dx in range(-half, half + 1):
                sx = max(0, min(self._desktop_qimg.width() - 1, img_pt.x() + dx))
                sy = max(0, min(self._desktop_qimg.height() - 1, img_pt.y() + dy))
                c = self._desktop_qimg.pixelColor(sx, sy)
                rx = mag_x + (dx + half) * cell
                ry = mag_y + (dy + half) * cell
                painter.fillRect(rx, ry, cell, cell, c)

        # 中心目标像素亮边框
        cx = mag_x + half * cell
        cy = mag_y + half * cell
        painter.setPen(QPen(QColor("#FFFFFF"), 1.6))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRect(cx, cy, cell, cell)
        painter.setPen(QPen(QColor(255, 255, 255, 65), 1.0))
        painter.drawRect(mag_x, mag_y, box_size, box_size)

        # 色值预览圆角方块与文字
        swatch_rect = QRect(mag_x, mag_y + box_size + 8, 22, 36)
        painter.setBrush(QColor(r, g, b))
        painter.setPen(QPen(QColor(255, 255, 255, 110), 1.0))
        painter.drawRoundedRect(swatch_rect, 6, 6)

        painter.setPen(QColor("#F1F5F9"))
        painter.setFont(QFont(MONO_FONT_FAMILY, 10, QFont.Weight.Bold))
        painter.drawText(mag_x + 30, mag_y + box_size + 22, formats["hex"])

        painter.setPen(QColor("#94A3B8"))
        painter.setFont(QFont(UI_FONT_FAMILY, 8))
        painter.drawText(mag_x + 30, mag_y + box_size + 40, f"{r}, {g}, {b} · 点击采色")
        painter.end()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        self._cursor_local = event.position().toPoint()
        self.update()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if self._finished:
            return
        if event.button() == Qt.MouseButton.RightButton:
            self._finished = True
            self.close()
            if self._on_cancel:
                self._on_cancel()
            return
        if event.button() == Qt.MouseButton.LeftButton:
            self._finished = True
            r, g, b, _ = self._sample_pixel(event.position().toPoint())
            self.close()
            self._on_picked(rgb_to_formats(r, g, b))

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_Escape and not self._finished:
            self._finished = True
            self.close()
            if self._on_cancel:
                self._on_cancel()


class ScreenOcrOverlay(QWidget):
    """全屏微暗截图框选蒙层：左键框选区域并写入临时 PNG，右键或 Esc 取消。"""

    def __init__(
        self,
        on_captured: Callable[[Path], None],
        on_cancel: Callable[[], None] | None = None,
    ) -> None:
        super().__init__()
        self._on_captured = on_captured
        self._on_cancel = on_cancel
        self._desktop_qimg, v_rect = _grab_virtual_desktop_qimage()
        self._desktop_pixmap = QPixmap.fromImage(self._desktop_qimg)
        self._start_pt: QPoint | None = None
        self._end_pt: QPoint | None = None
        self._finished = False

        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.setGeometry(v_rect)
        self.show()
        self.raise_()
        self.activateWindow()

    def _current_selection(self) -> QRect | None:
        if self._start_pt is None or self._end_pt is None:
            return None
        return QRect(self._start_pt, self._end_pt).normalized()

    def paintEvent(self, _event) -> None:  # type: ignore[override]
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.drawPixmap(self.rect(), self._desktop_pixmap)
        painter.fillRect(self.rect(), QColor(6, 10, 18, 128))

        sel = self._current_selection()
        if sel and sel.width() > 3 and sel.height() > 3:
            sx = self._desktop_qimg.width() / float(max(1, self.width()))
            sy = self._desktop_qimg.height() / float(max(1, self.height()))
            src_rect = QRect(
                int(round(sel.left() * sx)),
                int(round(sel.top() * sy)),
                max(1, int(round(sel.width() * sx))),
                max(1, int(round(sel.height() * sy))),
            )
            painter.drawPixmap(sel, self._desktop_pixmap, src_rect)
            painter.setPen(QPen(QColor("#60A5FA"), 1.8))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(sel)

            tag = f"{src_rect.width()} × {src_rect.height()} px · 松开识别文字"
            tag_rect = QRect(sel.left(), max(8, sel.top() - 28), 210, 22)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(11, 15, 24, 220))
            painter.drawRoundedRect(tag_rect, 6, 6)
            painter.setPen(QColor("#F1F5F9"))
            painter.setFont(QFont(UI_FONT_FAMILY, 9))
            painter.drawText(tag_rect.adjusted(8, 0, -4, 0), Qt.AlignmentFlag.AlignVCenter, tag)
        else:
            tip_rect = QRect((self.width() - 320) // 2, 24, 320, 34)
            painter.setPen(QPen(QColor(255, 255, 255, 55), 1.0))
            painter.setBrush(QColor(11, 15, 24, 220))
            painter.drawRoundedRect(tip_rect, 10, 10)
            painter.setPen(QColor("#F1F5F9"))
            painter.setFont(QFont(UI_FONT_FAMILY, 10))
            painter.drawText(tip_rect, Qt.AlignmentFlag.AlignCenter, "拖动框选要识别的文字区域 · Esc 取消")
        painter.end()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if self._finished:
            return
        if event.button() == Qt.MouseButton.RightButton:
            self._finished = True
            self.close()
            if self._on_cancel:
                self._on_cancel()
            return
        if event.button() == Qt.MouseButton.LeftButton:
            pt = event.position().toPoint()
            self._start_pt = pt
            self._end_pt = pt
            self.update()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._start_pt is not None and (event.buttons() & Qt.MouseButton.LeftButton):
            self._end_pt = event.position().toPoint()
            self.update()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if self._finished or event.button() != Qt.MouseButton.LeftButton:
            return
        self._end_pt = event.position().toPoint()
        sel = self._current_selection()
        if not sel or sel.width() < 8 or sel.height() < 8:
            self._start_pt = None
            self._end_pt = None
            self.update()
            return

        self._finished = True
        sx = self._desktop_qimg.width() / float(max(1, self.width()))
        sy = self._desktop_qimg.height() / float(max(1, self.height()))
        crop_rect = QRect(
            max(0, int(round(sel.left() * sx))),
            max(0, int(round(sel.top() * sy))),
            max(1, int(round(sel.width() * sx))),
            max(1, int(round(sel.height() * sy))),
        ).intersected(self._desktop_qimg.rect())
        cropped = self._desktop_qimg.copy(crop_rect)
        fd, tmp_name = tempfile.mkstemp(prefix="cbox_ocr_crop_", suffix=".png")
        os.close(fd)
        out_path = Path(tmp_name)
        cropped.save(str(out_path), "PNG")
        self.close()
        self._on_captured(out_path)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_Escape and not self._finished:
            self._finished = True
            self.close()
            if self._on_cancel:
                self._on_cancel()
