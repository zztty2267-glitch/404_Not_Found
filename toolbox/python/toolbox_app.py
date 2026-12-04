"""ConvenientBox 统一图形化工具箱控制中心（PySide6 + 离线 Graphite WebEngine）。"""

from __future__ import annotations

from dataclasses import asdict
from datetime import datetime
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import uuid
from typing import Any, Callable

from PySide6.QtCore import QEvent, QObject, QTimer, QUrl, Qt, Signal, Slot
from PySide6.QtGui import QCloseEvent, QColor
from PySide6.QtWebChannel import QWebChannel
from PySide6.QtWebEngineCore import QWebEnginePage, QWebEngineSettings
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import QApplication, QFileDialog, QMainWindow, QMessageBox

import air_mouse_bridge
import clipboard_history
from common_config import LOCAL_CONFIG_PATH, ROOT_DIR, update_local_config
import dev_toolkit
import image_studio
import quick_capture
import screen_tools
import steam_direct
import sync_ahk_config
import system_inspector
import toolbox_core
from ui_theme import (
    PALETTE,
    create_app_icon,
    focus_existing_window,
    truncate_path_middle,
)
import workflow_profiles


ASSETS_DIR = Path(__file__).resolve().parent / "ui_assets"

WATCHER_DISPLAY_NAMES = {
    "clipboard": "剪贴板链接净化",
    "screenshot": "截图自动瘦身",
}


class _ToolboxWebPage(QWebEnginePage):
    """隔离本地控制台的自定义 WebEnginePage，捕获脚本日志并阻止意外外部跳转。"""

    def __init__(self, backend: "ToolboxBackend", parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._backend = backend

    def javaScriptConsoleMessage(
        self,
        level: QWebEnginePage.JavaScriptConsoleMessageLevel,
        message: str,
        line_number: int,
        source_id: str,
    ) -> None:
        if level == QWebEnginePage.JavaScriptConsoleMessageLevel.ErrorMessageLevel:
            self._backend.js_console_errors.append(f"{source_id}:{line_number} {message}")

    def acceptNavigationRequest(
        self,
        url: QUrl,
        nav_type: QWebEnginePage.NavigationType,
        is_main_frame: bool,
    ) -> bool:
        if url.isLocalFile() or url.scheme() == "qrc":
            return True
        return False


class ToolboxBackend(QObject):
    """向 Web 前端暴露安全受控槽位与实时事件信号的后端桥接器。"""

    stateChanged = Signal(str)
    logAppended = Signal(str)
    logsCleared = Signal()
    busyChanged = Signal(str)
    confirmRequested = Signal(str)
    inlineFeedback = Signal(str)
    clipHistoryChanged = Signal(str)
    colorHistoryChanged = Signal(str)
    ocrResultReady = Signal(str)
    studioResultReady = Signal(str)
    sysMetricsUpdated = Signal(str)
    diskScanReady = Signal(str)
    airMousePairingReady = Signal(str)
    steamDirectChanged = Signal(str)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._host_window: QMainWindow | None = parent if isinstance(parent, QMainWindow) else None
        self.cfg, self._startup_config_error = toolbox_core.load_config_safe()
        self.status: toolbox_core.EnvironmentStatus | None = None
        self.watchers: dict[str, subprocess.Popen[Any] | None] = {
            "clipboard": None,
            "screenshot": None,
        }
        self._external_watchers: dict[str, int | None] = {
            "clipboard": None,
            "screenshot": None,
        }
        self._running_tasks: dict[str, str] = {}
        self._active_procs: dict[str, subprocess.Popen[Any]] = {}
        self._external_am_proc: subprocess.Popen[Any] | None = None
        self._am_lock = threading.Lock()
        self._task_lock = threading.Lock()
        self._watcher_lock = threading.Lock()
        self._logs_lock = threading.Lock()
        self._metrics_collecting = False
        self._last_disk_scan: tuple[str, int] = (str(Path.home() / "Downloads"), 10)
        self._pending_confirms: dict[str, tuple[threading.Event, dict[str, bool]]] = {}
        self._logs: list[dict[str, str]] = []
        self.js_console_errors: list[str] = []
        self._destroyed = False

        hist_cfg = self.cfg.get("clipboard_history", {})
        self.clip_history = clipboard_history.ClipboardHistoryStore(
            max_items=int(hist_cfg.get("max_items", 80)),
            max_chars=int(hist_cfg.get("max_item_chars", 8000)),
        )
        self.color_history = screen_tools.ColorHistoryStore()
        self._active_tab = "daily"
        self._overlay_window: Any = None
        self._last_clip_snapshot = ""
        self._prev_net_counters: tuple[float, int, int] | None = None

        self.append_log("ConvenientBox 就绪，推荐使用演练预览核对变动后再执行整理", "NORMAL")

        # 防休眠存活心跳定时器（每 5 秒核查真实进程 PID）
        self._heartbeat_timer = QTimer(self)
        self._heartbeat_timer.setInterval(5000)
        self._heartbeat_timer.timeout.connect(self._check_focus_heartbeat)
        self._heartbeat_timer.start()

        # 剪贴板历史轻量轮询（每 1.5 秒无阻塞检查系统剪贴板文本变化）
        self._clip_timer = QTimer(self)
        self._clip_timer.setInterval(1500)
        self._clip_timer.timeout.connect(self._poll_clipboard_history)
        self._clip_timer.start()

        # 系统资源遥测按需定时器（仅位于 workspace 视图时采样）
        self._metrics_timer = QTimer(self)
        self._metrics_timer.setInterval(2000)
        self._metrics_timer.timeout.connect(self._poll_system_metrics)

    # ------------------------------------------------------------------
    # 状态格式化与序列化
    # ------------------------------------------------------------------
    def _format_screenshot_subtitle(self) -> str:
        """从配置动态生成后台守护卡片副标题（零配置漂移）。"""
        ss_cfg = self.cfg.get("screenshots", {})
        fmt = str(ss_cfg.get("output_format", "webp")).upper()
        action = str(ss_cfg.get("original_action", "archive")).lower()
        archive_dir = str(ss_cfg.get("archive_dir_name", "_originals"))
        if action == "archive":
            policy = f"原图存 {archive_dir}"
        elif action == "recycle":
            policy = "原图入回收站"
        else:
            policy = "保留原图"
        return f"转 {fmt} · {policy}"

    def _format_downloads_desc(self) -> str:
        """动态读取配置中的过期安装包保留天数。"""
        days = int(self.cfg.get("downloads", {}).get("expire_installer_days", 30))
        if days > 0:
            return f"按类型归档，超过 {days} 天安装包安全移入回收站"
        return "按类型自动归档整理，不清理历史安装包"

    @staticmethod
    def _split_ahk_hotkey(raw_spec: str) -> list[str]:
        """将 AHK 热键符号 (^!b) 拆分为独立按键帽列表 ["Ctrl", "Alt", "B"]。"""
        if not raw_spec:
            return ["未配置"]
        parts: list[str] = []
        idx = 0
        while idx < len(raw_spec):
            ch = raw_spec[idx]
            if ch == "^":
                parts.append("Ctrl")
            elif ch == "!":
                parts.append("Alt")
            elif ch == "+":
                parts.append("Shift")
            elif ch == "#":
                parts.append("Win")
            else:
                parts.append(raw_spec[idx:].upper())
                break
            idx += 1
        return parts

    def _build_hotkey_guide_data(self) -> dict[str, Any]:
        """生成供前端 Keycap 列表消费的动态快捷键与短语数据结构。"""
        ahk_cfg = self.cfg.get("ahk", {})
        hotstrings_cfg = self.cfg.get("hotstrings", {})
        caps_mode = str(ahk_cfg.get("capslock_short_press", "Esc"))

        panel = [
            {"keys": ["Ctrl", "K"], "desc": "聚焦随手记输入栏"},
            {"keys": ["Ctrl", "1–6"], "desc": "切换 6 大工作台视图"},
            {"keys": ["Ctrl", "J"], "desc": "展开或收起输出抽屉"},
            {"keys": ["Ctrl", "L"], "desc": "清空当前输出日志"},
            {"keys": ["Ctrl", "Shift", "P"], "desc": "立即净化剪贴板"},
            {"keys": ["F5"], "desc": "刷新配置与运行状态"},
        ]

        global_keys = [
            {"keys": self._split_ahk_hotkey(str(ahk_cfg.get("toolbox_hotkey", "^!b"))), "desc": "呼出或置顶工具箱"},
            {"keys": self._split_ahk_hotkey(str(ahk_cfg.get("quick_capture_hotkey", "^!n"))), "desc": "打开独立秒记浮窗"},
            {"keys": self._split_ahk_hotkey(str(ahk_cfg.get("clipboard_paste_hotkey", "^+v"))), "desc": "净化链接并立即粘贴"},
            {"keys": self._split_ahk_hotkey(str(ahk_cfg.get("always_on_top_hotkey", "^!t"))), "desc": "切换当前窗口置顶"},
            {"keys": ["CapsLock"], "desc": f"短按 {caps_mode} · Shift 切大写"},
            {"keys": ["Caps", "IJKL"], "desc": "光标方向 · UO 行首尾 · HN 删"},
            {"keys": ["Alt", "滚轮/中键"], "desc": "调节窗口透明度 / 还原 100%"},
        ]

        hotstrings = [
            {"trigger": k, "preview": str(v).replace("\n", " "), "value": str(v)}
            for k, v in hotstrings_cfg.items()
            if str(k).strip() and v is not None and str(v) != ""
        ]
        return {"panel": panel, "global": global_keys, "hotstrings": hotstrings}

    def _resolve_watcher_summary(self) -> dict[str, Any]:
        """合并本地守护子进程与外部同款守护进程 PID。"""
        with self._watcher_lock:
            clip_proc = self.watchers.get("clipboard")
            ss_proc = self.watchers.get("screenshot")
        clip_local = clip_proc.pid if clip_proc is not None and clip_proc.poll() is None else None
        ss_local = ss_proc.pid if ss_proc is not None and ss_proc.poll() is None else None
        clip_pid = clip_local or self._external_watchers.get("clipboard")
        ss_pid = ss_local or self._external_watchers.get("screenshot")
        return {
            "clipboardRunning": clip_pid is not None,
            "clipboardPid": clip_pid,
            "screenshotRunning": ss_pid is not None,
            "screenshotPid": ss_pid,
        }

    def build_state_payload(self, *, include_logs: bool = False) -> dict[str, Any]:
        """构建完整前后端同步状态快照。"""
        note_path = quick_capture.resolve_note_file(self.cfg)
        st_dict: dict[str, Any] = asdict(self.status) if self.status is not None else {}
        ss_dir = str(st_dict.get("screenshots_dir") or self.cfg.get("screenshots", {}).get("target_dir", ""))
        am_state = air_mouse_bridge.probe_status(self.cfg)
        with self._am_lock:
            am_proc = self._external_am_proc
        if not am_state.get("running") and am_proc is not None and am_proc.poll() is None:
            am_state["running"] = True
            am_state["pid"] = am_proc.pid

        payload: dict[str, Any] = {
            "status": st_dict,
            "watchers": self._resolve_watcher_summary(),
            "airMouse": am_state,
            "noteTargetName": note_path.name,
            "noteTargetFull": str(note_path),
            "noteMode": str(self.cfg.get("quick_capture", {}).get("mode", "inbox")),
            "watchSubtitle": self._format_screenshot_subtitle(),
            "downloadsDesc": self._format_downloads_desc(),
            "downloadsConfig": toolbox_core.resolve_download_dirs(self.cfg),
            "steamDirect": steam_direct.read_cached_state(),
            "ssDirShort": truncate_path_middle(ss_dir, 34) if ss_dir else "未设置",
            "logsDirShort": truncate_path_middle(str(toolbox_core.LOGS_DIR), 24),
            "logsDirFull": str(toolbox_core.LOGS_DIR),
            "defaultFocusMinutes": int(self.cfg.get("focus_mode", {}).get("default_minutes", 45)),
            "hotkeyGuide": self._build_hotkey_guide_data(),
            "clipHistory": self.clip_history.list_items()[:40],
            "colorHistory": self.color_history.list_items(),
            "workflowProfiles": workflow_profiles.load_profiles(self.cfg),
            "defaultScanDir": str(Path.home() / "Downloads"),
        }
        if include_logs:
            with self._logs_lock:
                payload["logs"] = list(self._logs)
        return payload

    def _emit_state(self) -> None:
        if not self._destroyed:
            self.stateChanged.emit(json.dumps(self.build_state_payload(), ensure_ascii=False))

    def _emit_busy(self) -> None:
        if self._destroyed:
            return
        with self._task_lock:
            payload = {
                "busyModules": list(self._running_tasks.keys()),
                "activeLabels": [v for k, v in self._running_tasks.items() if k != "refresh"],
            }
        self.busyChanged.emit(json.dumps(payload, ensure_ascii=False))

    def _emit_feedback(
        self, kind: str, text: str, *, is_error: bool = False, duration_ms: int = 0
    ) -> None:
        if not self._destroyed:
            self.inlineFeedback.emit(
                json.dumps(
                    {
                        "kind": kind,
                        "text": text,
                        "isError": is_error,
                        "durationMs": duration_ms,
                    },
                    ensure_ascii=False,
                )
            )

    def append_log(self, text: str, level: str = "NORMAL") -> None:
        """线程安全地记录并推送一条日志到前端输出抽屉。"""
        ts = datetime.now().strftime("%H:%M:%S")
        entry = {"level": level.upper(), "text": f"[{ts}] {text}"}
        with self._logs_lock:
            self._logs.append(entry)
            if len(self._logs) > 300:
                self._logs = self._logs[-300:]
        if not self._destroyed:
            self.logAppended.emit(json.dumps(entry, ensure_ascii=False))

    def apply_status(self, st: toolbox_core.EnvironmentStatus) -> None:
        """应用采集到的环境快照（同时保留外部守护 PID 融合并刷新前端）。"""
        self.status = st
        with self._watcher_lock:
            clip_proc = self.watchers.get("clipboard")
            ss_proc = self.watchers.get("screenshot")
        self._external_watchers["clipboard"] = (
            st.clipboard_watcher_pid
            if (clip_proc is None or clip_proc.poll() is not None)
            else None
        )
        self._external_watchers["screenshot"] = (
            st.screenshot_watcher_pid
            if (ss_proc is None or ss_proc.poll() is not None)
            else None
        )
        self._emit_state()

    def _request_confirm_sync(
        self,
        *,
        title: str,
        message: str,
        detail_text: str = "",
        confirm_text: str = "确认",
        cancel_text: str = "取消",
        variant: str = "primary",
        show_cancel: bool = True,
    ) -> bool:
        """从工作线程阻塞请求前端暗色模态确认框返回决策。"""
        if self._destroyed:
            return False
        req_id = uuid.uuid4().hex
        evt = threading.Event()
        holder = {"ok": False}
        self._pending_confirms[req_id] = (evt, holder)
        self.confirmRequested.emit(
            json.dumps(
                {
                    "requestId": req_id,
                    "title": title,
                    "message": message,
                    "detailText": detail_text,
                    "confirmText": confirm_text,
                    "cancelText": cancel_text,
                    "variant": variant,
                    "showCancel": show_cancel,
                },
                ensure_ascii=False,
            )
        )
        evt.wait()
        self._pending_confirms.pop(req_id, None)
        return holder["ok"]

    def _run_module_async(
        self, module_key: str, task_label: str, fn: Callable[[], None]
    ) -> None:
        """按模块防重入执行异步任务并在完成后刷新环境状态。"""
        with self._task_lock:
            if module_key in self._running_tasks:
                return
            self._running_tasks[module_key] = task_label
        self._emit_busy()

        def _worker() -> None:
            try:
                fn()
            except Exception as exc:
                self.append_log(f"[{task_label}] 执行出错: {exc}", "ERR")
            finally:
                with self._task_lock:
                    self._active_procs.pop(module_key, None)
                    self._running_tasks.pop(module_key, None)
                self._emit_busy()
                self.refreshStatus()

        threading.Thread(target=_worker, daemon=True).start()

    def _exec_interruptible(
        self, module_key: str, cmd: list[str], timeout: int = 90
    ) -> tuple[int, str, bool]:
        """运行可由用户中止的子进程并注册句柄。"""

        def _on_started(proc: subprocess.Popen[Any]) -> None:
            with self._task_lock:
                self._active_procs[module_key] = proc

        return toolbox_core.run_command_interruptible(
            cmd, on_started=_on_started, timeout=timeout
        )

    def _check_focus_heartbeat(self) -> None:
        """每 5 秒核查防休眠进程真实存活，防止外部结束后显示假状态。"""
        if self._destroyed:
            return
        if self.status and self.status.focus_active and self.status.focus_pid:
            if not toolbox_core._is_pid_running(self.status.focus_pid):
                self.refreshStatus()

    def _emit_clip_history(self) -> None:
        if not self._destroyed:
            self.clipHistoryChanged.emit(
                json.dumps({"items": self.clip_history.list_items()[:50]}, ensure_ascii=False)
            )

    def _poll_clipboard_history(self) -> None:
        """轻量捕获剪贴板最新文本变动并写入历史抽屉（过滤敏感信息）。"""
        if self._destroyed:
            return
        cb = QApplication.clipboard()
        if cb is None:
            return
        text = cb.text()
        if not text or text == self._last_clip_snapshot:
            return
        self._last_clip_snapshot = text
        added = self.clip_history.add(text)
        if added is not None:
            self._emit_clip_history()

    def _poll_system_metrics(self) -> None:
        """按需异步采集系统资源指标并推送到情景与体检视图（带并发防重入）。"""
        if self._destroyed or self._active_tab != "workspace" or self._metrics_collecting:
            return
        self._metrics_collecting = True

        def _collect() -> None:
            try:
                metrics, next_net = system_inspector.collect_system_metrics(self._prev_net_counters)
                self._prev_net_counters = next_net
                if not self._destroyed:
                    self.sysMetricsUpdated.emit(json.dumps(metrics, ensure_ascii=False))
            finally:
                self._metrics_collecting = False

        threading.Thread(target=_collect, daemon=True).start()

    def check_startup_config_error(self) -> None:
        """若个人配置文件损坏，启动后主动引导修复而非静默忽略。"""
        if not self._startup_config_error:
            return
        err_msg = self._startup_config_error
        self._startup_config_error = None
        self.append_log(f"配置文件解析失败（已回退默认配置）: {err_msg}", "WARN")

        def _prompt() -> None:
            ok = self._request_confirm_sync(
                title="个人配置格式错误",
                message="检测到配置文件存在语法问题，当前已回退默认配置以保证工具箱正常启动：",
                detail_text=err_msg,
                confirm_text="打开配置文件修复",
                cancel_text="暂用默认配置",
                variant="primary",
            )
            if ok:
                self.openLocalConfig()

        threading.Thread(target=_prompt, daemon=True).start()

    # ------------------------------------------------------------------
    # 对外 Qt Slots（供 QWebChannel 前端调用）
    # ------------------------------------------------------------------
    @Slot(result=str)
    def getInitialState(self) -> str:
        """前端首次就绪时拉取完整快照，并触发首次异步状态探测。"""
        self.refreshStatus()
        QTimer.singleShot(250, self.check_startup_config_error)
        return json.dumps(self.build_state_payload(include_logs=True), ensure_ascii=False)

    @Slot(str, bool)
    def resolveConfirm(self, request_id: str, accepted: bool) -> None:
        """接收前端模态弹窗结果并唤醒阻塞的工作线程。"""
        pair = self._pending_confirms.get(request_id)
        if pair is not None:
            evt, holder = pair
            holder["ok"] = bool(accepted)
            evt.set()

    @Slot()
    def refreshStatus(self) -> None:
        """异步重载配置、同步 AHK 配置并探测系统运行状态。"""
        with self._task_lock:
            if "refresh" in self._running_tasks:
                return
            self._running_tasks["refresh"] = "刷新状态"
        self._emit_busy()

        def _probe() -> None:
            try:
                new_cfg, cfg_err = toolbox_core.load_config_safe()
                if cfg_err:
                    self.append_log(f"配置文件解析警告（已回退默认配置）: {cfg_err}", "WARN")
                self.cfg = new_cfg
                try:
                    sync_ahk_config.sync_ahk_settings()
                except Exception as exc:
                    self.append_log(f"同步 AHK 配置失败（不影响主面板）: {exc}", "WARN")
                st = toolbox_core.collect_environment_status()
                self.apply_status(st)
            except Exception as exc:
                self.append_log(f"刷新状态失败: {exc}", "ERR")
            finally:
                with self._task_lock:
                    self._running_tasks.pop("refresh", None)
                self._emit_busy()

        threading.Thread(target=_probe, daemon=True).start()

    @Slot(str)
    def submitNote(self, raw_text: str) -> None:
        """直接将随手记写入对应 Markdown 文件，空输入仅做内联错误反馈。"""
        text = raw_text.strip()
        if not text:
            self._emit_feedback("note", "请输入内容后再保存", is_error=True, duration_ms=2600)
            return
        try:
            saved = quick_capture.append_note(text, cfg=self.cfg)
            self._emit_feedback("clearNote", "")
            self._emit_feedback("note", f"已写入 {saved.name}", is_error=False, duration_ms=2400)
            self.append_log(f"已追加随手记至 {saved}", "OK")
        except Exception as exc:
            self._emit_feedback("note", str(exc), is_error=True, duration_ms=3200)

    @Slot()
    def openQuickCapture(self) -> None:
        """呼出独立置顶秒记浮窗；若已存在则自动唤醒置顶。"""
        if focus_existing_window("Quick Capture"):
            self._emit_feedback("note", "已置顶现有浮窗", is_error=False, duration_ms=1800)
            return
        pyw = toolbox_core.get_python_windowless_exe()
        subprocess.Popen(
            [pyw, str(toolbox_core.PYTHON_DIR / "quick_capture.py")],
            cwd=str(ROOT_DIR),
            creationflags=toolbox_core.CREATE_NO_WINDOW,
        )

    @Slot()
    def openNoteFile(self) -> None:
        """打开当前随手记 Markdown 目标文件。"""
        target = quick_capture.resolve_note_file(self.cfg)
        if not target.exists():
            def _info() -> None:
                self._request_confirm_sync(
                    title="笔记文件尚未创建",
                    message=f"文件还不存在：{target}\n记录第一条随手记后将自动创建。",
                    confirm_text="知道了",
                    show_cancel=False,
                )

            threading.Thread(target=_info, daemon=True).start()
            return
        self._open_file_with_fallback(target)

    @Slot()
    def openScreenshotsFolder(self) -> None:
        """在文件管理器中打开当前监控的截图目录。"""
        ss_dir = (
            self.status.screenshots_dir
            if self.status is not None
            else str(self.cfg.get("screenshots", {}).get("target_dir", ""))
        )
        if not ss_dir:
            return
        path = os.path.normpath(ss_dir)
        if not os.path.isdir(path):
            def _info() -> None:
                self._request_confirm_sync(
                    title="目录不存在",
                    message=f"未找到截图目录：\n{path}",
                    confirm_text="知道了",
                    show_cancel=False,
                )

            threading.Thread(target=_info, daemon=True).start()
            return
        if os.name == "nt":
            os.startfile(path)  # type: ignore[attr-defined]

    def _stream_watcher_output(self, key: str, proc: subprocess.Popen[Any]) -> None:
        try:
            if proc.stdout is not None:
                for line in proc.stdout:
                    cleaned = line.rstrip()
                    if cleaned:
                        self.append_log(cleaned, "OK" if "已净化" in cleaned or "ok:" in cleaned else "INFO")
            proc.wait()
        finally:
            if proc.stdout is not None:
                try:
                    proc.stdout.close()
                except OSError:
                    pass
            toolbox_core.clear_watcher_pid(key, pid=proc.pid)
            with self._watcher_lock:
                if self.watchers.get(key) is proc:
                    self.watchers[key] = None
            self._external_watchers[key] = None
            self._emit_state()

    @Slot(str)
    def toggleWatcher(self, key: str) -> None:
        """启停剪贴板或截图后台守护子进程（兼容跨进程 PID 管理）。"""
        label = WATCHER_DISPLAY_NAMES.get(key, key)
        with self._watcher_lock:
            existing = self.watchers.get(key)
        if existing is not None and existing.poll() is None:
            self.append_log(f"正在停止「{label}」守护进程...", "WARN")

            def _stop_local(p: subprocess.Popen[Any] = existing) -> None:
                try:
                    p.terminate()
                    p.wait(timeout=2.0)
                except Exception:
                    try:
                        p.kill()
                        p.wait(timeout=1.0)
                    except Exception:
                        pass

            threading.Thread(target=_stop_local, daemon=True).start()
            self._emit_state()
            return

        ext_active, ext_pid = toolbox_core.read_watcher_status(key)
        if ext_active and ext_pid is not None:
            stopped = toolbox_core.stop_watcher_by_pid(key)
            self._external_watchers[key] = None
            if stopped:
                self.append_log(f"已停止外部「{label}」守护进程 (PID {ext_pid})", "WARN")
            self._emit_state()
            return

        script_map = {
            "clipboard": "clipboard_purifier.py",
            "screenshot": "screenshot_optimizer.py",
        }
        script_name = script_map.get(key)
        if not script_name:
            self.append_log(f"未知守护类型: {key}", "ERR")
            return
        proc = toolbox_core.start_background_python(script_name, ["--watch"])
        with self._watcher_lock:
            self.watchers[key] = proc
        self.append_log(f"已启动「{label}」守护进程 (PID {proc.pid})", "OK")
        self._emit_state()
        threading.Thread(
            target=self._stream_watcher_output, args=(key, proc), daemon=True
        ).start()

    @Slot()
    def runPurifyOnce(self) -> None:
        """手动执行一次剪贴板内容净化。"""

        def _task() -> None:
            cmd = [sys.executable, str(toolbox_core.PYTHON_DIR / "clipboard_purifier.py"), "--once"]
            code, out, aborted = self._exec_interruptible("clipboard", cmd, timeout=30)
            if aborted:
                self.append_log("剪贴板净化已中止", "WARN")
            elif code == 0:
                self.append_log("已执行剪贴板单次净化（已保留结构并清洗追踪参数/断行）", "OK")
            else:
                self.append_log(f"剪贴板净化失败: {out}", "ERR")

        self._run_module_async("clipboard", "剪贴板净化", _task)

    @Slot(bool)
    def runScreenshots(self, dry_run: bool) -> None:
        """预览或二段式确认后批量瘦身截图。"""

        def _task() -> None:
            preview_args = [
                sys.executable,
                str(toolbox_core.PYTHON_DIR / "screenshot_optimizer.py"),
                "--once",
                "--dry-run",
            ]
            code, preview_out, aborted = self._exec_interruptible("screenshots", preview_args, timeout=90)
            if aborted:
                self.append_log("截图扫描已中止", "WARN")
                return
            if code != 0:
                self.append_log(f"截图扫描失败: {preview_out}", "ERR")
                return

            if dry_run:
                self.append_log(preview_out or "截图预览扫描完成", "INFO")
                return

            pending_lines = [ln for ln in preview_out.splitlines() if ln.startswith("dry_run:")]
            if not pending_lines:
                self.append_log(preview_out or "未发现需要优化的新截图", "OK")
                return

            ss_cfg = self.cfg.get("screenshots", {})
            action = str(ss_cfg.get("original_action", "archive")).lower()
            archive_dir = str(ss_cfg.get("archive_dir_name", "_originals"))
            if action == "archive":
                policy_desc = f"压缩后原图将归档至 {archive_dir} 目录"
            elif action == "recycle":
                policy_desc = "压缩后原图将安全移入系统回收站"
            else:
                policy_desc = "压缩后将保留原图文件"

            readable_lines = [
                ln.removeprefix("dry_run:").replace("->", " -> ") for ln in pending_lines[:20]
            ]
            detail_msg = "\n".join(readable_lines) + (
                f"\n... 另有 {len(pending_lines) - 20} 张" if len(pending_lines) > 20 else ""
            )

            if not self._request_confirm_sync(
                title="确认批量压缩截图",
                message=f"共检测到 {len(pending_lines)} 张符合条件的截图，{policy_desc}：",
                detail_text=detail_msg,
                confirm_text="确认压缩",
                variant="primary",
            ):
                self.append_log("已取消批量截图压缩", "WARN")
                return

            real_args = [sys.executable, str(toolbox_core.PYTHON_DIR / "screenshot_optimizer.py"), "--once"]
            r_code, r_out, r_aborted = self._exec_interruptible("screenshots", real_args, timeout=180)
            if r_aborted:
                self.append_log("截图批处理已中止", "WARN")
            else:
                self.append_log(r_out or "截图批处理完成", "OK" if r_code == 0 else "ERR")

        self._run_module_async("screenshots", "截图预览" if dry_run else "截图批处理", _task)

    @Slot()
    def toggleProxy(self) -> None:
        """一键开关系统代理并刷新 DNS。"""

        def _task() -> None:
            cmd = toolbox_core.build_ps_command("scene-mode.ps1", ["proxy", "toggle"])
            code, out, aborted = self._exec_interruptible("proxy", cmd, timeout=30)
            if aborted:
                self.append_log("代理切换已中止", "WARN")
            else:
                self.append_log(out or "系统代理状态已切换", "OK" if code == 0 else "ERR")

        self._run_module_async("proxy", "切换系统代理", _task)

    @Slot(str)
    def toggleFocus(self, minutes_str: str) -> None:
        """一键切换专注防休眠（开启前校验非负整数分钟数）。"""
        currently_active = bool(self.status and self.status.focus_active)
        if not currently_active:
            try:
                minutes_val = toolbox_core.validate_focus_minutes(minutes_str)
            except ValueError as exc:
                self._emit_feedback("focus", f"分钟数无效：{exc}", is_error=True, duration_ms=2800)
                self.append_log(f"专注分钟数无效：{exc}", "WARN")
                return
        else:
            minutes_val = 0

        def _task() -> None:
            cmd = toolbox_core.build_ps_command(
                "scene-mode.ps1", ["focus-toggle", "-Minutes", str(minutes_val)]
            )
            code, out, aborted = self._exec_interruptible("focus", cmd, timeout=30)
            if aborted:
                self.append_log("防休眠切换已中止", "WARN")
            else:
                self.append_log(out or "专注防休眠状态已切换", "OK" if code == 0 else "ERR")

        self._run_module_async("focus", "切换防休眠", _task)

    @Slot()
    def launchOrInstallAhk(self) -> None:
        """若已安装 AutoHotkey v2 则启动/重载热键套件，否则弹窗引导安装。"""
        ahk_exe = toolbox_core.find_ahk_executable()
        if ahk_exe:
            ahk_entry = toolbox_core.AHK_DIR / "ConvenientSuite.ahk"
            subprocess.Popen(
                [ahk_exe, str(ahk_entry)],
                cwd=str(ROOT_DIR),
                creationflags=toolbox_core.CREATE_NO_WINDOW,
            )
            self.append_log("已启动/重载 ConvenientSuite.ahk 桌面热键套件", "OK")
            QTimer.singleShot(350, self.refreshStatus)
            return

        def _ask_install() -> None:
            if self._request_confirm_sync(
                title="安装 AutoHotkey v2",
                message="本机尚未检测到 AutoHotkey v2。安装后可使用全局热键呼出、CapsLock 编辑层与窗口置顶。是否通过 winget 安装？",
                confirm_text="立即安装",
                variant="primary",
            ):
                setup_ps = ROOT_DIR / "setup.ps1"
                subprocess.Popen(
                    ["powershell.exe", "-NoExit", "-ExecutionPolicy", "Bypass", "-File", str(setup_ps), "-InstallAhk"],
                    cwd=str(ROOT_DIR),
                )
                self.append_log("已启动 AutoHotkey v2 安装向导，完成后按 F5 刷新状态", "INFO")

        threading.Thread(target=_ask_install, daemon=True).start()

    def _update_downloads_section(self, mutator: Any) -> dict[str, Any]:
        """更新本地配置中的 downloads 节点，并同步刷新内存中状态。"""
        dl_cfg = dict(self.cfg.get("downloads", {}))
        mutator(dl_cfg)
        update_local_config("downloads", dl_cfg)
        self.cfg["downloads"] = dl_cfg
        self._emit_state()
        return toolbox_core.resolve_download_dirs(self.cfg)

    @Slot(result=str)
    def pickDownloadDir(self) -> str:
        """弹出原生系统目录选择框以添加自定义下载整理目录。"""
        folder = QFileDialog.getExistingDirectory(
            self._host_window,
            "添加要整理的下载目录",
            str(toolbox_core.get_default_downloads_dir()),
        )
        return folder or ""

    @Slot(str, result=str)
    def addDownloadDir(self, raw_path: str) -> str:
        """校验并将新的自定义下载目录加入整理列表，同时持久化到本地配置。"""
        text = str(raw_path or "").strip()
        if not text:
            return json.dumps({"ok": False, "error": "请输入或选择要添加的文件夹路径"}, ensure_ascii=False)

        blocked, reason = toolbox_core.is_high_risk_path(text)
        if blocked:
            self.append_log(reason, "ERR")
            return json.dumps({"ok": False, "error": reason}, ensure_ascii=False)

        expanded = toolbox_core.expand_path(text)
        resolved = expanded.resolve(strict=False)
        if not resolved.is_dir():
            msg = f"目标目录不存在或不是有效文件夹: {resolved}"
            self.append_log(msg, "WARN")
            return json.dumps({"ok": False, "error": msg}, ensure_ascii=False)

        new_key = toolbox_core._normalize_path_key(resolved)
        default_key = toolbox_core._normalize_path_key(toolbox_core.get_default_downloads_dir())
        if new_key == default_key:
            def _enable_default(dl_cfg: dict[str, Any]) -> None:
                dl_cfg["include_default_downloads"] = True

            dl_state = self._update_downloads_section(_enable_default)
            msg = "该路径为系统默认下载目录，已为您开启系统默认下载目录整理"
            self.append_log(msg, "INFO")
            return json.dumps({"ok": True, "message": msg, "downloadsConfig": dl_state}, ensure_ascii=False)

        cur_info = toolbox_core.resolve_download_dirs(self.cfg)
        existing_keys = {toolbox_core._normalize_path_key(item["path"]) for item in cur_info["customDirs"]}
        if new_key in existing_keys:
            return json.dumps({"ok": False, "error": "该目录已在整理列表中"}, ensure_ascii=False)

        def _append_dir(dl_cfg: dict[str, Any]) -> None:
            merged = [item["path"] for item in cur_info["customDirs"]]
            merged.append(str(resolved))
            dl_cfg["target_dirs"] = merged

        dl_state = self._update_downloads_section(_append_dir)
        self.append_log(f"已添加自定义下载整理目录: {resolved}", "OK")
        return json.dumps(
            {"ok": True, "message": f"已添加目录：{resolved.name or resolved}", "downloadsConfig": dl_state},
            ensure_ascii=False,
        )

    @Slot(str, result=str)
    def removeDownloadDir(self, raw_path: str) -> str:
        """从自定义整理列表中移除指定目录（兼容清理旧版 target_dir 字段）。"""
        remove_key = toolbox_core._normalize_path_key(raw_path)
        cur_info = toolbox_core.resolve_download_dirs(self.cfg)
        remaining = [
            item["path"]
            for item in cur_info["customDirs"]
            if toolbox_core._normalize_path_key(item["path"]) != remove_key
        ]

        def _remove_dir(dl_cfg: dict[str, Any]) -> None:
            dl_cfg["target_dirs"] = remaining
            legacy = str(dl_cfg.get("target_dir") or "").strip()
            if legacy and toolbox_core._normalize_path_key(legacy) == remove_key:
                dl_cfg["target_dir"] = ""

        dl_state = self._update_downloads_section(_remove_dir)
        self.append_log(f"已移除自定义下载目录: {raw_path}", "INFO")
        return json.dumps({"ok": True, "downloadsConfig": dl_state}, ensure_ascii=False)

    @Slot(bool, result=str)
    def setIncludeDefaultDownloads(self, enabled: bool) -> str:
        """开关是否将系统默认下载目录纳入整理范围。"""
        def _set_flag(dl_cfg: dict[str, Any]) -> None:
            dl_cfg["include_default_downloads"] = bool(enabled)

        dl_state = self._update_downloads_section(_set_flag)
        label = "已启用系统默认下载目录整理" if enabled else "已暂停系统默认下载目录整理（仅整理自定义目录）"
        self.append_log(label, "INFO")
        return json.dumps({"ok": True, "message": label, "downloadsConfig": dl_state}, ensure_ascii=False)

    @Slot(str)
    def openDownloadDir(self, raw_path: str) -> None:
        """在资源管理器中打开指定下载目录。"""
        target = toolbox_core.expand_path(raw_path) if str(raw_path or "").strip() else toolbox_core.get_default_downloads_dir()
        if target.is_dir() and os.name == "nt":
            os.startfile(str(target))  # type: ignore[attr-defined]
        else:
            self.append_log(f"目录尚不存在: {target}", "WARN")

    @Slot(bool)
    def runDownloads(self, dry_run: bool) -> None:
        """演练预览或二次确认后整理全部已启用的下载目录。"""
        dl_state = toolbox_core.resolve_download_dirs(self.cfg)
        if not dl_state["effectiveDirs"]:
            msg = "尚未启用任何下载整理目录，请点击「整理范围」添加或启用至少一个目录"
            self.append_log(msg, "WARN")
            self._emit_feedback("downloads", msg, is_error=True, duration_ms=3200)
            return

        def _task() -> None:
            preview_cmd = toolbox_core.build_ps_command("organize-downloads.ps1", ["-DryRun"])
            p_code, p_out, p_aborted = self._exec_interruptible("downloads", preview_cmd, timeout=90)
            if p_aborted:
                self.append_log("下载目录检查已中止", "WARN")
                return
            if p_code != 0:
                self.append_log(f"下载目录预检失败: {p_out}", "ERR")
                return

            if dry_run:
                self.append_log(p_out or "下载目录演练预览完成", "INFO")
                return

            action_lines = [ln for ln in p_out.splitlines() if "[演练]" in ln]
            if not action_lines:
                self.append_log(p_out or "已启用的下载目录当前均已整洁，无需整理", "OK")
                return

            dir_count = len(dl_state["effectiveDirs"])
            scope_note = f"共 {dir_count} 个目录，" if dir_count > 1 else ""
            if not self._request_confirm_sync(
                title="确认整理下载目录",
                message=f"演练预检（{scope_note}过期安装包仅移入回收站）发现以下 {len(action_lines)} 项待处理文件：",
                detail_text="\n".join(action_lines),
                confirm_text="确认执行整理",
                variant="primary",
            ):
                self.append_log("已取消下载目录整理", "WARN")
                return

            real_cmd = toolbox_core.build_ps_command("organize-downloads.ps1", [])
            r_code, r_out, r_aborted = self._exec_interruptible("downloads", real_cmd, timeout=90)
            if r_aborted:
                self.append_log("下载目录整理已中止", "WARN")
            else:
                self.append_log(r_out or "下载目录整理完成", "OK" if r_code == 0 else "ERR")

        self._run_module_async("downloads", "下载预检" if dry_run else "整理下载目录", _task)

    @Slot(str)
    def inspectPort(self, raw_port: str) -> None:
        """只读查询指定端口占用详情。"""
        try:
            port = toolbox_core.validate_port(raw_port)
            self._emit_feedback("port", "", is_error=False)
        except ValueError as exc:
            self._emit_feedback("port", f"端口无效：{exc}", is_error=True)
            self.append_log(f"端口号校验未通过：{exc}", "WARN")
            return

        def _task() -> None:
            cmd = toolbox_core.build_ps_command("portkill.ps1", ["-Port", str(port), "-DryRun"])
            code, out, aborted = self._exec_interruptible("port", cmd, timeout=30)
            if aborted:
                self.append_log("端口查询已中止", "WARN")
            else:
                self.append_log(out or f"端口 {port} 查询完成", "INFO" if code == 0 else "ERR")

        self._run_module_async("port", f"查询端口 {port}", _task)

    @Slot(str)
    def killPort(self, raw_port: str) -> None:
        """先查后杀：展示真实占用详情并二次确认后再终止进程。"""
        try:
            port = toolbox_core.validate_port(raw_port)
            self._emit_feedback("port", "", is_error=False)
        except ValueError as exc:
            self._emit_feedback("port", f"端口无效：{exc}", is_error=True)
            self.append_log(f"端口号校验未通过：{exc}", "WARN")
            return

        def _task() -> None:
            dry_cmd = toolbox_core.build_ps_command("portkill.ps1", ["-Port", str(port), "-DryRun"])
            d_code, d_out, d_aborted = self._exec_interruptible("port", dry_cmd, timeout=30)
            if d_aborted:
                self.append_log("端口清理已中止", "WARN")
                return
            if d_code != 0:
                self.append_log(f"查询端口 {port} 失败: {d_out}", "ERR")
                return

            if "[演练模式] 将结束 PID:" not in d_out:
                self.append_log(d_out or f"端口 {port} 当前无需要结束的占用进程", "INFO")
                self._request_confirm_sync(
                    title=f"端口 {port} 无需清理",
                    message="未检测到可结束的用户进程（空闲或属于受保护的系统核心进程）。",
                    detail_text=d_out,
                    confirm_text="知道了",
                    show_cancel=False,
                )
                return

            if not self._request_confirm_sync(
                title=f"确认结束端口 {port} 占用进程",
                message="检测到以下进程正在占用该端口，强制结束可能导致未保存数据丢失：",
                detail_text=d_out,
                confirm_text="确认结束进程",
                variant="danger",
            ):
                self.append_log(f"已取消结束端口 {port} 进程", "WARN")
                return

            kill_cmd = toolbox_core.build_ps_command("portkill.ps1", ["-Port", str(port), "-Force"])
            k_code, k_out, k_aborted = self._exec_interruptible("port", kill_cmd, timeout=30)
            if k_aborted:
                self.append_log("端口清理已中止", "WARN")
            else:
                self.append_log(k_out or f"端口 {port} 处理完成", "OK" if k_code == 0 else "ERR")

        self._run_module_async("port", f"清理端口 {port}", _task)

    @Slot()
    def refreshSteamDirect(self) -> None:
        """后台无阻塞探测物理/虚拟网卡及 Steam 下载直连实时状态。"""
        def _probe() -> None:
            res = steam_direct.run_action("status", timeout=25)
            if not self._destroyed:
                self.steamDirectChanged.emit(json.dumps(res, ensure_ascii=False))

        threading.Thread(target=_probe, daemon=True).start()

    @Slot()
    def verifySteamDirect(self) -> None:
        """后台实时探测核心 Steam CDN 域名当前 DNS 与路由出口网卡。"""
        def _task() -> None:
            res = steam_direct.run_action("verify", timeout=35)
            if not self._destroyed:
                self.steamDirectChanged.emit(json.dumps(res, ensure_ascii=False))
            if res.get("ok"):
                checks = res.get("checks") or []
                phys_cnt = sum(1 for item in checks if item.get("viaPhysical"))
                self.append_log(
                    f"Steam 下载出口核验：{phys_cnt}/{len(checks)} 个核心节点走物理网卡直连"
                    + (f"（物理网卡 {res.get('physicalAlias')}）" if res.get("physicalAlias") else ""),
                    "OK" if phys_cnt == len(checks) and checks else "WARN",
                )
            else:
                self.append_log(res.get("error") or "Steam 下载出口核验失败", "ERR")

        self._run_module_async("steam", "核验 Steam 出口", _task)

    @Slot(bool)
    def toggleSteamDirect(self, enable: bool) -> None:
        """开启或关闭 Steam 下载物理直连分流（写操作自动请求管理员 UAC 授权）。"""
        action = "enable" if enable else "disable"
        label = "开启 Steam 下载物理直连" if enable else "关闭 Steam 下载物理直连"

        def _task() -> None:
            res = steam_direct.run_action(action, timeout=65)
            if not res.get("ok"):
                err = res.get("error") or f"{label}失败"
                self.append_log(err, "WARN" if res.get("canceled") else "ERR")
                self._emit_feedback("steam", err, is_error=not bool(res.get("canceled")), duration_ms=3200)
                status_res = steam_direct.run_action("status", timeout=20)
                if not self._destroyed:
                    self.steamDirectChanged.emit(json.dumps(status_res, ensure_ascii=False))
                return

            if enable:
                msg = (
                    f"已开启 Steam 物理直连：共映射 {res.get('domainCount', 0)} 个 CDN 节点、"
                    f"{res.get('routeCount', 0)} 条直连路由（出口：{res.get('physicalAlias', '物理网卡')}）"
                )
                self.append_log(msg, "OK")
                self._emit_feedback("steam", "已开启物理直连（不走 VPN 流量）", is_error=False, duration_ms=2800)
                verified = steam_direct.run_action("verify", timeout=35)
                if not self._destroyed:
                    self.steamDirectChanged.emit(json.dumps(verified if verified.get("ok") else res, ensure_ascii=False))
            else:
                msg = f"已关闭 Steam 物理直连（已清除 {res.get('removedRoutes', 0)} 条路由并还原 Hosts）"
                self.append_log(msg, "INFO")
                self._emit_feedback("steam", "已恢复默认网络配置", is_error=False, duration_ms=2200)
                if not self._destroyed:
                    self.steamDirectChanged.emit(json.dumps(res, ensure_ascii=False))

        self._run_module_async("steam", label, _task)

    @Slot()
    def syncSteamDirectNodes(self) -> None:
        """增量扫描最新 Steam 下载日志并同步新增 CDN 节点至物理直连路由。"""
        def _task() -> None:
            res = steam_direct.run_action("sync", timeout=65)
            if not res.get("ok"):
                err = res.get("error") or "同步下载节点失败"
                self.append_log(err, "WARN" if res.get("canceled") else "ERR")
                self._emit_feedback("steam", err, is_error=not bool(res.get("canceled")), duration_ms=3000)
                return
            self.append_log(
                f"已同步 Steam 下载节点：当前共 {res.get('domainCount', 0)} 个 CDN 域名走物理直连",
                "OK",
            )
            self._emit_feedback("steam", f"已同步 {res.get('domainCount', 0)} 个节点", is_error=False, duration_ms=2400)
            verified = steam_direct.run_action("verify", timeout=35)
            if not self._destroyed:
                self.steamDirectChanged.emit(json.dumps(verified if verified.get("ok") else res, ensure_ascii=False))

        self._run_module_async("steam", "同步 Steam 节点", _task)

    @Slot(result=str)
    def getSteamDirectMihomoYaml(self) -> str:
        """生成结合当前探测到下载节点的 Clash / Mihomo 永久直连覆写 YAML 规则。"""
        cached = steam_direct.read_cached_state()
        return steam_direct.generate_mihomo_bypass_yaml(cached.get("discoveredDomains"))

    @Slot()
    def toggleContextMenu(self) -> None:
        """安装或卸载资源管理器右键效率菜单。"""
        installed = toolbox_core.read_context_menu_installed()
        rel = "context-menu/uninstall-context-menu.ps1" if installed else "context-menu/install-context-menu.ps1"
        label = "卸载右键菜单" if installed else "安装右键菜单"

        def _task() -> None:
            cmd = toolbox_core.build_ps_command(rel)
            code, out, aborted = self._exec_interruptible("ctx", cmd, timeout=30)
            if aborted:
                self.append_log(f"{label}已中止", "WARN")
            else:
                self.append_log(out or f"{label}完成", "OK" if code == 0 else "ERR")

        self._run_module_async("ctx", label, _task)

    @Slot()
    def toggleDownloadTask(self) -> None:
        """注册或取消每日 12:30 下载整理计划任务。"""
        registered = toolbox_core.read_downloads_task_registered()
        flag = "-UnregisterTask" if registered else "-RegisterTask"
        label = "取消定时任务" if registered else "注册定时任务"

        def _task() -> None:
            cmd = toolbox_core.build_ps_command("organize-downloads.ps1", [flag])
            code, out, aborted = self._exec_interruptible("task", cmd, timeout=30)
            if aborted:
                self.append_log(f"{label}已中止", "WARN")
            else:
                self.append_log(out or f"{label}完成", "OK" if code == 0 else "ERR")

        self._run_module_async("task", label, _task)

    @Slot()
    def installPsProfile(self) -> None:
        """安装 PowerShell Profile 全局别名 cbox。"""

        def _task() -> None:
            cmd = toolbox_core.build_ps_command("setup.ps1", ["-InstallProfile"])
            code, out, aborted = self._exec_interruptible("setup", cmd, timeout=45)
            if aborted:
                self.append_log("安装终端命令已中止", "WARN")
            else:
                self.append_log(out or "终端别名安装完成", "OK" if code == 0 else "ERR")

        self._run_module_async("setup", "安装终端命令", _task)

    @Slot()
    def installDesktopShortcuts(self) -> None:
        """在桌面生成工具箱、秒记与代理快捷方式。"""

        def _task() -> None:
            cmd = toolbox_core.build_ps_command("setup.ps1", ["-DesktopShortcuts"])
            code, out, aborted = self._exec_interruptible("setup", cmd, timeout=45)
            if aborted:
                self.append_log("生成桌面快捷方式已中止", "WARN")
            else:
                self.append_log(out or "桌面快捷方式已生成", "OK" if code == 0 else "ERR")

        self._run_module_async("setup", "桌面快捷方式", _task)

    @Slot()
    def runSelfTests(self) -> None:
        """可中断运行全套 Python + PowerShell 自动化测试。"""

        def _task() -> None:
            self.append_log("开始执行全套回归测试，可随时中止任务", "INFO")
            py_code, py_out, py_aborted = self._exec_interruptible(
                "selftest",
                [sys.executable, "-m", "pytest", "tests/test_python_scripts.py", "-q"],
                timeout=120,
            )
            if py_aborted:
                self.append_log("Python 自检已中止", "WARN")
                return
            self.append_log(f"[Python 测试]\n{py_out}", "OK" if py_code == 0 else "ERR")

            test_ps = ROOT_DIR / "tests" / "test_powershell_scripts.ps1"
            ps_cmd = [
                "powershell.exe",
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-WindowStyle",
                "Hidden",
                "-File",
                str(test_ps),
            ]
            ps_code, ps_out, ps_aborted = self._exec_interruptible("selftest", ps_cmd, timeout=120)
            if ps_aborted:
                self.append_log("PowerShell 自检已中止", "WARN")
                return
            summary_line = [ln for ln in ps_out.splitlines() if "测试完成" in ln]
            msg = summary_line[-1] if summary_line else ps_out
            self.append_log(f"[PowerShell 测试] {msg}", "OK" if ps_code == 0 else "ERR")

        self._run_module_async("selftest", "回归自检", _task)

    @staticmethod
    def _open_file_with_fallback(target: os.PathLike[str] | str) -> None:
        target_str = str(target)
        if os.name == "nt":
            try:
                os.startfile(target_str)  # type: ignore[attr-defined]
            except OSError:
                subprocess.Popen(["notepad.exe", target_str])

    @Slot()
    def openLocalConfig(self) -> None:
        """若未创建 config.local.json 则从模板复制并打开。"""
        example = ROOT_DIR / "config.local.example.json"
        if not LOCAL_CONFIG_PATH.exists() and example.exists():
            shutil.copyfile(example, LOCAL_CONFIG_PATH)
            self.append_log("已从模板创建个人配置文件 config.local.json", "INFO")
        target = LOCAL_CONFIG_PATH if LOCAL_CONFIG_PATH.exists() else (ROOT_DIR / "config.json")
        self._open_file_with_fallback(target)
        self.append_log(f"已打开配置文件 {target.name}（修改保存后按 F5 刷新同步）", "INFO")

    @Slot()
    def openRootFolder(self) -> None:
        """在文件管理器中打开工具箱根目录。"""
        if os.name == "nt":
            os.startfile(str(ROOT_DIR))  # type: ignore[attr-defined]

    @Slot()
    def abortTasks(self) -> None:
        """强行中止所有正在执行的可中断子进程任务，并设置中止标记防止后续步骤继续运行。"""
        with self._task_lock:
            items = list(self._active_procs.items())
        if not items:
            return
        for _key, proc in items:
            try:
                setattr(proc, "_aborted_by_user", True)
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=0.8)
                    except subprocess.TimeoutExpired:
                        proc.kill()
            except OSError:
                pass
        self.append_log("已发送任务中止信号", "WARN")

    @Slot()
    def clearLogs(self) -> None:
        """清空日志缓存并通知前端同步重置。"""
        with self._logs_lock:
            self._logs.clear()
        if not self._destroyed:
            self.logsCleared.emit()

    @Slot(str)
    def copyText(self, text: str) -> None:
        """复制文本至系统剪贴板。"""
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(text)

    @Slot(str)
    def copySensitiveText(self, text: str) -> None:
        """复制含凭证/连接信息的文本（先更新快照标记以跳过剪贴板历史落盘）。"""
        self._last_clip_snapshot = text
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(text)

    @Slot()
    def windowMinimize(self) -> None:
        """最小化主窗口。"""
        if self._host_window is not None:
            self._host_window.showMinimized()

    @Slot()
    def windowToggleMaximize(self) -> None:
        """切换主窗口最大化与常规尺寸。"""
        if self._host_window is not None:
            if self._host_window.isMaximized():
                self._host_window.showNormal()
            else:
                self._host_window.showMaximized()

    @Slot()
    def windowClose(self) -> None:
        """触发主窗口安全关闭流程（保留运行中守护/任务保护弹窗）。"""
        if self._host_window is not None:
            self._host_window.close()

    @Slot()
    def windowStartDrag(self) -> None:
        """调用 Qt 原生系统级窗体拖拽（支持 Windows 11 分屏吸附）。"""
        if self._host_window is not None:
            handle = self._host_window.windowHandle()
            if handle is not None:
                handle.startSystemMove()

    @Slot(str)
    def windowStartResize(self, edge_spec: str) -> None:
        """调用 Qt 原生 8 向系统级窗体缩放。"""
        if self._host_window is None or self._host_window.isMaximized():
            return
        handle = self._host_window.windowHandle()
        if handle is None:
            return
        edges = Qt.Edge(0)
        tokens = {part.strip().lower() for part in edge_spec.split("-")}
        if "left" in tokens:
            edges |= Qt.Edge.LeftEdge
        if "right" in tokens:
            edges |= Qt.Edge.RightEdge
        if "top" in tokens:
            edges |= Qt.Edge.TopEdge
        if "bottom" in tokens:
            edges |= Qt.Edge.BottomEdge
        if edges != Qt.Edge(0):
            handle.startSystemResize(edges)

    # ------------------------------------------------------------------
    # 新增工具箱扩展槽位（剪贴板历史、开发工具盒、快捷短语、取色/OCR、图片、情景、体检）
    # ------------------------------------------------------------------
    @Slot(str)
    def setActiveTab(self, tab_name: str) -> None:
        """记录当前激活视图并按需启停系统遥测轮询。"""
        self._active_tab = tab_name
        if tab_name == "workspace":
            if not self._metrics_timer.isActive():
                self._metrics_timer.start()
            self._poll_system_metrics()
        else:
            self._metrics_timer.stop()

    @Slot(str, bool, result=str)
    def getClipboardHistory(self, query: str = "", pinned_only: bool = False) -> str:
        """查询本地剪贴板历史条目列表，返回 JSON 字符串。"""
        items = self.clip_history.list_items(query, pinned_only=bool(pinned_only))
        return json.dumps({"items": items}, ensure_ascii=False)

    @Slot(str)
    def copyHistoryItem(self, item_id: str) -> None:
        """将指定剪贴板历史条目完整写回系统剪贴板。"""
        item = self.clip_history.get_item(item_id)
        if not item:
            return
        self._last_clip_snapshot = item["text"]
        self.copyText(item["text"])
        self._emit_feedback("clipHistory", "已复制到剪贴板", is_error=False, duration_ms=1600)

    @Slot(str)
    def togglePinHistory(self, item_id: str) -> None:
        """置顶或取消置顶某条剪贴板历史。"""
        state = self.clip_history.toggle_pin(item_id)
        if state is not None:
            self._emit_clip_history()

    @Slot(str)
    def deleteHistoryItem(self, item_id: str) -> None:
        """删除一条剪贴板历史记录。"""
        if self.clip_history.delete_item(item_id):
            self._emit_clip_history()

    @Slot()
    def clearUnpinnedHistory(self) -> None:
        """清空所有未收藏的非置顶剪贴板历史。"""
        removed = self.clip_history.clear_unpinned()
        self._emit_clip_history()
        self._emit_feedback("clipHistory", f"已清理 {removed} 条历史", is_error=False, duration_ms=1800)

    @Slot(str, str, result=str)
    def devTransform(self, tool: str, payload_json: str) -> str:
        """开发者微工具盒统一执行入口（JSON/Base64/URL/时间戳/正则/Hash）。"""
        try:
            data = json.loads(payload_json or "{}")
        except json.JSONDecodeError:
            data = {}
        raw = str(data.get("input", ""))
        if tool == "json_pretty":
            res = dev_toolkit.format_json(raw, minify=False)
        elif tool == "json_minify":
            res = dev_toolkit.format_json(raw, minify=True)
        elif tool == "b64_encode":
            res = dev_toolkit.transform_base64(raw, decode=False)
        elif tool == "b64_decode":
            res = dev_toolkit.transform_base64(raw, decode=True)
        elif tool == "url_encode":
            res = dev_toolkit.transform_url(raw, decode=False)
        elif tool == "url_decode":
            res = dev_toolkit.transform_url(raw, decode=True)
        elif tool == "timestamp":
            res = dev_toolkit.convert_timestamp(raw)
        elif tool == "regex":
            res = dev_toolkit.test_regex(
                str(data.get("pattern", "")),
                raw,
                ignore_case=bool(data.get("ignoreCase", False)),
                multiline=bool(data.get("multiline", False)),
            )
        elif tool == "hash":
            res = dev_toolkit.compute_hashes(raw)
        else:
            res = {"ok": False, "output": "", "meta": "", "error": f"未知工具类型: {tool}"}
        return json.dumps(res, ensure_ascii=False)

    @Slot(result=str)
    def readClipboardText(self) -> str:
        """读取系统剪贴板当前纯文本供工具盒直接消费。"""
        cb = QApplication.clipboard()
        return cb.text() if cb is not None else ""

    @staticmethod
    def _get_default_hotstring_keys() -> set[str]:
        """安全读取默认配置中的快捷短语触发词集合，用于判定是否需写入删除墓碑。"""
        try:
            if toolbox_core.DEFAULT_CONFIG_PATH.exists():
                default_hs = toolbox_core._load_json_dict(toolbox_core.DEFAULT_CONFIG_PATH).get("hotstrings", {})
                if isinstance(default_hs, dict):
                    return {str(k).strip() for k in default_hs.keys() if str(k).strip()}
        except Exception:
            pass
        return set()

    @Slot(str, str, str)
    def saveHotstring(self, old_trigger: str, trigger: str, content: str) -> None:
        """新增或修改快捷短语并写入 config.local.json + 同步 TSV/AHK。"""
        trig = trigger.strip()
        if not trig:
            self._emit_feedback("hotstring", "触发词不能为空（例如 ;email）", is_error=True, duration_ms=2600)
            return
        if not content:
            self._emit_feedback("hotstring", "替换内容不能为空", is_error=True, duration_ms=2600)
            return
        hotstrings = dict(self.cfg.get("hotstrings", {}))
        old = old_trigger.strip()
        if old and old != trig:
            if old in self._get_default_hotstring_keys():
                hotstrings[old] = ""
            else:
                hotstrings.pop(old, None)
        hotstrings[trig] = content
        update_local_config("hotstrings", hotstrings)
        self.cfg = toolbox_core.load_config_safe()[0]
        sync_ahk_config.sync_ahk_settings()
        if self.status and self.status.ahk_running:
            self.launchOrInstallAhk()
        self.append_log(f"已保存快捷短语 {trig} 并同步 AHK 配置", "OK")
        self._emit_feedback("hotstring", f"已保存 {trig}", is_error=False, duration_ms=2000)
        self._emit_state()

    @Slot(str)
    def deleteHotstring(self, trigger: str) -> None:
        """删除一条快捷短语（若源自默认配置则写入空串墓碑防止下次合并复活）。"""
        trig = trigger.strip()
        hotstrings = dict(self.cfg.get("hotstrings", {}))
        if trig not in hotstrings:
            return

        if trig in self._get_default_hotstring_keys():
            hotstrings[trig] = ""
        else:
            hotstrings.pop(trig, None)

        update_local_config("hotstrings", hotstrings)
        self.cfg = toolbox_core.load_config_safe()[0]
        sync_ahk_config.sync_ahk_settings()
        if self.status and self.status.ahk_running:
            self.launchOrInstallAhk()
        self.append_log(f"已删除快捷短语 {trig}", "WARN")
        self._emit_state()

    def _restore_host_window(self) -> None:
        if self._host_window is not None and not self._destroyed:
            self._host_window.show()
            self._host_window.raise_()
            self._host_window.activateWindow()

    @Slot()
    def launchColorPicker(self) -> None:
        """启动全屏像素放大镜取色，选中后自动复制 HEX 并记入色卡历史。"""
        was_visible = bool(self._host_window and self._host_window.isVisible())
        if was_visible and self._host_window is not None:
            self._host_window.hide()

        def _spawn() -> None:
            def _picked(color_dict: dict[str, str]) -> None:
                self._overlay_window = None
                if was_visible:
                    self._restore_host_window()
                hex_code = color_dict.get("hex", "")
                if hex_code:
                    self._last_clip_snapshot = hex_code
                    self.copyText(hex_code)
                items = self.color_history.add(color_dict)
                self.colorHistoryChanged.emit(
                    json.dumps({"current": color_dict, "items": items}, ensure_ascii=False)
                )
                self.append_log(f"已吸取屏幕颜色 {hex_code} ({color_dict.get('rgb', '')}) 并复制", "OK")

            def _cancel() -> None:
                self._overlay_window = None
                if was_visible:
                    self._restore_host_window()

            self._overlay_window = screen_tools.ScreenColorPickerOverlay(_picked, _cancel)

        QTimer.singleShot(140 if was_visible else 10, _spawn)

    @Slot(str)
    def copyColorValue(self, value: str) -> None:
        """复制任意颜色格式字符串到剪贴板。"""
        if value:
            self._last_clip_snapshot = value
            self.copyText(value)
            self._emit_feedback("color", f"已复制 {value}", is_error=False, duration_ms=1600)

    @Slot(str)
    def deleteColorItem(self, hex_code: str) -> None:
        """移除一条色卡历史记录。"""
        items = self.color_history.delete(hex_code)
        self.colorHistoryChanged.emit(json.dumps({"items": items}, ensure_ascii=False))

    @Slot(str)
    def launchScreenOcr(self, lang: str = "zh-Hans-CN") -> None:
        """全屏框选任意区域并调用 WinRT 离线 OCR 提取文字。"""
        was_visible = bool(self._host_window and self._host_window.isVisible())
        if was_visible and self._host_window is not None:
            self._host_window.hide()

        def _spawn() -> None:
            def _captured(crop_path: Path) -> None:
                self._overlay_window = None
                if was_visible:
                    self._restore_host_window()

                def _task() -> None:
                    try:
                        res = screen_tools.run_winrt_ocr(crop_path, lang=lang or "zh-Hans-CN")
                        if not self._destroyed:
                            self.ocrResultReady.emit(json.dumps(res, ensure_ascii=False))
                        if res.get("ok") and res.get("text"):
                            self.append_log(f"屏幕 OCR 识别完成（共 {res.get('lines', 0)} 行）", "OK")
                        elif res.get("ok"):
                            self.append_log("选中区域未识别到清晰文字", "WARN")
                        else:
                            self.append_log(f"OCR 识别失败: {res.get('error', '')}", "ERR")
                    finally:
                        try:
                            crop_path.unlink(missing_ok=True)
                        except OSError:
                            pass

                self._run_module_async("ocr", "离线文字识别", _task)

            def _cancel() -> None:
                self._overlay_window = None
                if was_visible:
                    self._restore_host_window()

            self._overlay_window = screen_tools.ScreenOcrOverlay(_captured, _cancel)

        QTimer.singleShot(140 if was_visible else 10, _spawn)

    @Slot(str)
    def runClipboardOcr(self, lang: str = "zh-Hans-CN") -> None:
        """直接对当前剪贴板中的图片执行离线 OCR 识别。"""

        def _task() -> None:
            res = screen_tools.ocr_from_clipboard(lang=lang or "zh-Hans-CN")
            if not self._destroyed:
                self.ocrResultReady.emit(json.dumps(res, ensure_ascii=False))
            if res.get("ok"):
                self.append_log(f"剪贴板图片 OCR 完成（共 {res.get('lines', 0)} 行）", "OK")
            else:
                self.append_log(res.get("error") or "剪贴板 OCR 失败", "WARN")

        self._run_module_async("ocr", "剪贴板 OCR", _task)

    @Slot(str)
    def pickAndRunImageOcr(self, lang: str = "zh-Hans-CN") -> None:
        """弹出文件选择器选定本地图片并执行离线 OCR。"""
        file_path, _ = QFileDialog.getOpenFileName(
            self._host_window,
            "选择要识别文字的图片",
            str(Path.home() / "Pictures"),
            "图片文件 (*.png *.jpg *.jpeg *.webp *.bmp)",
        )
        if not file_path:
            return

        def _task() -> None:
            res = screen_tools.run_winrt_ocr(file_path, lang=lang or "zh-Hans-CN")
            if not self._destroyed:
                self.ocrResultReady.emit(json.dumps(res, ensure_ascii=False))
            self.append_log(
                f"图片 OCR 完成 ({Path(file_path).name})" if res.get("ok") else res.get("error", "OCR 失败"),
                "OK" if res.get("ok") else "ERR",
            )

        self._run_module_async("ocr", "本地图片 OCR", _task)

    @Slot(result=str)
    def pickStudioFiles(self) -> str:
        """多选待处理图片文件列表，返回 JSON 数组。"""
        files, _ = QFileDialog.getOpenFileNames(
            self._host_window,
            "选择待批量处理的图片",
            str(Path.home() / "Pictures"),
            "图片文件 (*.png *.jpg *.jpeg *.webp *.bmp *.gif *.ico)",
        )
        return json.dumps(files, ensure_ascii=False)

    @Slot(result=str)
    def pickStudioFolder(self) -> str:
        """选择待批量处理的图片文件夹。"""
        folder = QFileDialog.getExistingDirectory(
            self._host_window,
            "选择图片所在目录",
            str(Path.home() / "Pictures"),
        )
        return folder or ""

    @Slot(str)
    def runImageStudio(self, payload_json: str) -> None:
        """异步批量执行图片格式转换、等比缩放与 EXIF 隐私剥离。"""
        try:
            data = json.loads(payload_json or "{}")
        except json.JSONDecodeError:
            return
        paths = [str(x) for x in data.get("paths", []) if str(x).strip()]
        if not paths:
            self._emit_feedback("studio", "请先添加图片或选择目录", is_error=True, duration_ms=2400)
            return

        fmt = str(data.get("format", "webp"))
        max_w = int(data.get("maxWidth", 0) or 0)
        quality = int(data.get("quality", 88) or 88)
        strip_exif = bool(data.get("stripExif", True))

        def _task() -> None:
            res = image_studio.process_images(
                paths,
                target_format=fmt,
                max_width=max_w,
                quality=quality,
                strip_exif=strip_exif,
            )
            if not self._destroyed:
                self.studioResultReady.emit(json.dumps(res, ensure_ascii=False))
            self.append_log(
                f"图片百宝箱完成：成功 {res['processed']} 张，节省体积 {res['saved_pct']}% -> {res['output_dir']}",
                "OK" if res["processed"] > 0 else "WARN",
            )

        self._run_module_async("studio", "批量处理图片", _task)

    @Slot(str)
    def openFolderPath(self, path_str: str) -> None:
        """在文件管理器中打开指定本地目录。"""
        p = Path(path_str)
        if p.exists() and os.name == "nt":
            os.startfile(str(p if p.is_dir() else p.parent))  # type: ignore[attr-defined]

    @Slot(str)
    def applyWorkflowProfile(self, profile_id: str) -> None:
        """一键执行工作区情景预设（代理 + 防休眠 + 后台守护 + 安全目标启动）。"""
        profiles = workflow_profiles.load_profiles(self.cfg)
        target = next((p for p in profiles if p["id"] == profile_id), None)
        if target is None:
            return

        def _task() -> None:
            notes: list[str] = []
            # 1. 代理设置
            if target["proxy"] in ("on", "off"):
                cmd = toolbox_core.build_ps_command("scene-mode.ps1", ["proxy", target["proxy"]])
                c_code, _out, _ = self._exec_interruptible("workflow", cmd, timeout=25)
                notes.append(f"代理={'开启' if target['proxy'] == 'on' else '直连'}" if c_code == 0 else "代理切换异常")

            # 2. 防休眠设置
            focus_min = int(target.get("focus_minutes", 0))
            st = toolbox_core.probe_environment(self.cfg)
            if focus_min == -1 and st.focus_active:
                cmd = toolbox_core.build_ps_command("scene-mode.ps1", ["focus-toggle", "-Minutes", "0"])
                self._exec_interruptible("workflow", cmd, timeout=25)
                notes.append("防休眠=关闭")
            elif focus_min > 0:
                if st.focus_active:
                    cmd_off = toolbox_core.build_ps_command("scene-mode.ps1", ["focus-toggle", "-Minutes", "0"])
                    self._exec_interruptible("workflow", cmd_off, timeout=25)
                cmd_on = toolbox_core.build_ps_command("scene-mode.ps1", ["focus-toggle", "-Minutes", str(focus_min)])
                self._exec_interruptible("workflow", cmd_on, timeout=25)
                notes.append(f"防休眠={focus_min}分钟")

            # 3. 后台守护联动（统一切换至主线程管理 Popen 字典）
            for w_key, cfg_field in (("clipboard", "clipboard_watcher"), ("screenshot", "screenshot_watcher")):
                desired = target.get(cfg_field, "keep")
                if desired in ("on", "off"):
                    want_on = desired == "on"
                    summary = self._resolve_watcher_summary()
                    is_on = summary["clipboardRunning"] if w_key == "clipboard" else summary["screenshotRunning"]
                    if want_on != is_on:
                        QTimer.singleShot(0, self, lambda k=w_key: self.toggleWatcher(k))
                    notes.append(f"{WATCHER_DISPLAY_NAMES.get(w_key, w_key)}={'运行' if want_on else '停止'}")

            # 4. 启动安全网页或本地目录/应用
            for tgt in target.get("launch_targets", []):
                ok_l, msg_l = workflow_profiles.launch_safe_target(tgt)
                notes.append(msg_l if ok_l else f"跳过({msg_l})")

            self.append_log(f"已切换情景「{target['name']}」: " + (" · ".join(notes) or "完成"), "OK")

        self._run_module_async("workflow", f"切换情景 {target['name']}", _task)

    @Slot(str)
    def saveWorkflowProfile(self, payload_json: str) -> None:
        """保存自定义工作区情景预设并刷新前端列表。"""
        try:
            data = json.loads(payload_json or "{}")
            workflow_profiles.save_profile(data)
            self.cfg = toolbox_core.load_config_safe()[0]
            self.append_log(f"已保存情景预设「{data.get('name', '')}」", "OK")
            self._emit_feedback("workflow", "情景已保存", is_error=False, duration_ms=1800)
            self._emit_state()
        except Exception as exc:
            self._emit_feedback("workflow", str(exc), is_error=True, duration_ms=2800)

    @Slot(str)
    def deleteWorkflowProfile(self, profile_id: str) -> None:
        """删除工作区情景预设。"""
        workflow_profiles.delete_profile(profile_id)
        self.cfg = toolbox_core.load_config_safe()[0]
        self.append_log("已移除指定情景预设", "WARN")
        self._emit_state()

    @Slot()
    def refreshSystemMetrics(self) -> None:
        """立即触发一次系统资源体检采样。"""
        old_tab = self._active_tab
        self._active_tab = "workspace"
        self._poll_system_metrics()
        self._active_tab = old_tab

    @Slot(result=str)
    def pickScanFolder(self) -> str:
        """选择要扫描大文件与缓存的目录。"""
        folder = QFileDialog.getExistingDirectory(
            self._host_window,
            "选择要透视磁盘占用的目录",
            str(Path.home() / "Downloads"),
        )
        return folder or ""

    @Slot(str, int)
    def scanDiskSpace(self, target_dir: str, min_mb: int = 10) -> None:
        """异步扫描大文件与常见开发缓存目录。"""
        scan_path = (target_dir or "").strip() or str(Path.home() / "Downloads")
        safe_min = max(1, int(min_mb))
        self._last_disk_scan = (scan_path, safe_min)

        def _task() -> None:
            res = system_inspector.scan_large_items(scan_path, top_n=25, min_mb=safe_min)
            if not self._destroyed:
                self.diskScanReady.emit(json.dumps(res, ensure_ascii=False))
            if res.get("ok"):
                self.append_log(
                    f"磁盘透视完成 ({scan_path})：扫描 {res['scanned_files']} 文件，发现 {len(res['items'])} 个高占项",
                    "OK",
                )
            else:
                self.append_log(res.get("error") or "磁盘扫描失败", "ERR")

        self._run_module_async("diskscan", "磁盘大文件透视", _task)

    @Slot(str)
    def recycleDiskItem(self, item_path: str) -> None:
        """经安全护栏校验与用户二次确认后，将文件或缓存目录移入系统回收站。"""
        blocked, reason = system_inspector.is_protected_delete_path(item_path)
        if blocked:
            self.append_log(reason, "ERR")
            self._emit_feedback("disk", reason, is_error=True, duration_ms=3200)
            return

        def _task() -> None:
            target = Path(item_path)
            if not self._request_confirm_sync(
                title="确认安全移入回收站",
                message=f"确认将以下高占文件/缓存目录移入 Windows 回收站？\n（可随时从回收站恢复）",
                detail_text=str(target),
                confirm_text="移入回收站",
                variant="danger",
            ):
                self.append_log("已取消回收清理", "WARN")
                return
            ok, msg = system_inspector.move_to_recycle_bin(target)
            self.append_log(msg, "OK" if ok else "ERR")
            if ok and not self._destroyed:
                last_dir, last_min = self._last_disk_scan
                rescan_dir = last_dir if Path(last_dir).is_dir() else str(target.parent)
                res = system_inspector.scan_large_items(rescan_dir, top_n=25, min_mb=last_min)
                self.diskScanReady.emit(json.dumps(res, ensure_ascii=False))

        self._run_module_async("recycle", "移入回收站", _task)

    def _stream_external_am_output(self, proc: subprocess.Popen[Any]) -> None:
        try:
            if proc.stdout is not None:
                for line in proc.stdout:
                    cleaned = line.rstrip()
                    if cleaned:
                        self.append_log(cleaned, "OK" if "已启动" in cleaned else "INFO")
            proc.wait()
        finally:
            if proc.stdout is not None:
                try:
                    proc.stdout.close()
                except OSError:
                    pass
            with self._am_lock:
                if self._external_am_proc is proc:
                    self._external_am_proc = None
            self._emit_state()

    def _launch_external_air_mouse(self, mode: str | None = None) -> bool:
        try:
            proc = air_mouse_bridge.start_external_service(self.cfg, mode=mode)
        except Exception as exc:
            self.append_log(f"无法启动外置空中飞鼠模块: {exc}", "ERR")
            self._emit_feedback("global", str(exc), is_error=True, duration_ms=3000)
            self._emit_state()
            return False
        with self._am_lock:
            self._external_am_proc = proc
        self.append_log(f"已启动外置「手机空中飞鼠」服务 (PID {proc.pid})", "OK")
        self._emit_state()
        threading.Thread(
            target=self._stream_external_am_output, args=(proc,), daemon=True
        ).start()
        return True

    def _stop_managed_air_mouse_sync(self) -> bool:
        stopped = air_mouse_bridge.stop_external_service(self.cfg)
        with self._am_lock:
            proc = self._external_am_proc
            self._external_am_proc = None
        if proc is not None:
            if proc.poll() is None:
                try:
                    proc.terminate()
                    proc.wait(timeout=2.0)
                    stopped = True
                except Exception:
                    try:
                        proc.kill()
                        proc.wait(timeout=1.0)
                        stopped = True
                    except Exception:
                        pass
            if proc.stdout is not None:
                try:
                    proc.stdout.close()
                except OSError:
                    pass
        return stopped

    @Slot()
    def toggleAirMouse(self) -> None:
        """异步通过外置黑盒适配层启停独立空中飞鼠模块（不阻塞 Qt 主线程）。"""
        def _task() -> None:
            with self._am_lock:
                st = air_mouse_bridge.probe_status(self.cfg)
                local_alive = self._external_am_proc is not None and self._external_am_proc.poll() is None
                if st.get("running") or local_alive:
                    stopped = self._stop_managed_air_mouse_sync()
                    if stopped:
                        self.append_log("已停止外置「手机空中飞鼠」服务", "WARN")
                    else:
                        self.append_log("停止外置「手机空中飞鼠」服务未确认，请检查状态", "WARN")
                    self._emit_state()
                    return
                self._launch_external_air_mouse()

        self._run_module_async("air_mouse", "切换空中飞鼠", _task)

    @Slot(str)
    def setAirMouseMode(self, mode: str) -> None:
        """异步保存外置飞鼠默认传输模式并在运行中平滑重启切换。"""
        normalized = air_mouse_bridge.normalize_mode(mode)

        def _task() -> None:
            with self._am_lock:
                raw_ext = self.cfg.get("external_modules")
                ext_cfg = dict(raw_ext) if isinstance(raw_ext, dict) else {}
                raw_am = ext_cfg.get("air_mouse")
                am_cfg = dict(raw_am) if isinstance(raw_am, dict) else {}
                am_cfg["mode"] = normalized
                ext_cfg["air_mouse"] = am_cfg
                self.cfg["external_modules"] = ext_cfg
                update_local_config("external_modules", ext_cfg)
                self.append_log(f"外置空中飞鼠传输模式已设为: {normalized}", "OK")

                st = air_mouse_bridge.probe_status(self.cfg)
                local_alive = self._external_am_proc is not None and self._external_am_proc.poll() is None
                if st.get("running") or local_alive:
                    self._stop_managed_air_mouse_sync()
                    self._launch_external_air_mouse(mode=normalized)
                else:
                    self._emit_state()

        self._run_module_async("air_mouse", "切换飞鼠传输模式", _task)

    @Slot()
    def requestAirMousePairingInfo(self) -> None:
        """在后台线程拉取飞鼠配对二维码信息并通过信号回传，避免阻塞 UI 线程。"""
        def _probe() -> None:
            info = air_mouse_bridge.fetch_pairing_info(self.cfg)
            if not self._destroyed:
                self.airMousePairingReady.emit(json.dumps(info, ensure_ascii=False))

        threading.Thread(target=_probe, daemon=True).start()

    @Slot(result=str)
    def getAirMousePairingInfo(self) -> str:
        """同步兼容接口：查询空中飞鼠配对连接信息与二维码 Data URI。"""
        return json.dumps(air_mouse_bridge.fetch_pairing_info(self.cfg), ensure_ascii=False)

    def shutdown_cleanup(self) -> None:
        """销毁期清理定时器、阻塞弹窗事件、运行任务、守护进程与外置飞鼠服务。"""
        self._destroyed = True
        self._heartbeat_timer.stop()
        self._clip_timer.stop()
        self._metrics_timer.stop()
        if self._overlay_window is not None:
            try:
                self._overlay_window.close()
            except Exception:
                pass
            self._overlay_window = None
        for evt, holder in list(self._pending_confirms.values()):
            holder["ok"] = False
            evt.set()
        self._pending_confirms.clear()
        self.abortTasks()
        with self._watcher_lock:
            watcher_items = list(self.watchers.items())
        for key, proc in watcher_items:
            if proc is not None and proc.poll() is None:
                try:
                    proc.terminate()
                    proc.wait(timeout=1.5)
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass
            if proc is not None and proc.stdout is not None:
                try:
                    proc.stdout.close()
                except OSError:
                    pass
            toolbox_core.clear_watcher_pid(key, pid=proc.pid if proc is not None else None)
        with self._am_lock:
            am_proc = self._external_am_proc
            am_alive = am_proc is not None and am_proc.poll() is None
        if am_alive:
            self._stop_managed_air_mouse_sync()
        elif am_proc is not None:
            with self._am_lock:
                self._external_am_proc = None
            if am_proc.stdout is not None:
                try:
                    am_proc.stdout.close()
                except OSError:
                    pass


class ConvenientToolboxWindow(QMainWindow):
    """ConvenientBox 主桌面容器窗口（PySide6 QWebEngineView + QWebChannel）。"""

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("ConvenientBox")
        self.setWindowIcon(create_app_icon())
        self.setWindowFlags(
            Qt.WindowType.Window
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowSystemMenuHint
            | Qt.WindowType.WindowMinMaxButtonsHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.resize(1080, 648)
        self.setMinimumSize(880, 596)
        self.setStyleSheet("QMainWindow { background: transparent; }")

        self.backend = ToolboxBackend(self)
        self.channel = QWebChannel(self)
        self.channel.registerObject("backend", self.backend)

        self.view = QWebEngineView(self)
        self.view.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.view.setStyleSheet("background: transparent;")
        self.view.setContextMenuPolicy(Qt.ContextMenuPolicy.NoContextMenu)
        self.page = _ToolboxWebPage(self.backend, self.view)
        self.page.setBackgroundColor(QColor(0, 0, 0, 0))
        self.page.setWebChannel(self.channel)
        settings = self.page.settings()
        settings.setAttribute(QWebEngineSettings.WebAttribute.LocalContentCanAccessFileUrls, True)
        settings.setAttribute(QWebEngineSettings.WebAttribute.ScrollAnimatorEnabled, True)
        self.view.setPage(self.page)

        self.setCentralWidget(self.view)
        self._page_ready = False
        self.view.loadFinished.connect(lambda ok: setattr(self, "_page_ready", bool(ok)))

        # 通过主线程安全的 runJavaScript 桥接后端信号，彻底规避 PySide6 QWebChannel 信号丢失问题
        self.backend.stateChanged.connect(lambda p: self._push_to_js("stateChanged", p))
        self.backend.logAppended.connect(lambda p: self._push_to_js("logAppended", p))
        self.backend.logsCleared.connect(lambda: self._push_to_js("logsCleared", "{}"))
        self.backend.busyChanged.connect(lambda p: self._push_to_js("busyChanged", p))
        self.backend.confirmRequested.connect(lambda p: self._push_to_js("confirmRequested", p))
        self.backend.inlineFeedback.connect(lambda p: self._push_to_js("inlineFeedback", p))
        self.backend.clipHistoryChanged.connect(lambda p: self._push_to_js("clipHistoryChanged", p))
        self.backend.colorHistoryChanged.connect(lambda p: self._push_to_js("colorHistoryChanged", p))
        self.backend.ocrResultReady.connect(lambda p: self._push_to_js("ocrResultReady", p))
        self.backend.studioResultReady.connect(lambda p: self._push_to_js("studioResultReady", p))
        self.backend.sysMetricsUpdated.connect(lambda p: self._push_to_js("sysMetricsUpdated", p))
        self.backend.diskScanReady.connect(lambda p: self._push_to_js("diskScanReady", p))
        self.backend.airMousePairingReady.connect(lambda p: self._push_to_js("airMousePairingReady", p))
        self.backend.steamDirectChanged.connect(lambda p: self._push_to_js("steamDirectChanged", p))

        self.view.load(QUrl.fromLocalFile(str(ASSETS_DIR / "index.html")))

    def _push_to_js(self, event_name: str, payload_json: str) -> None:
        if not self._page_ready or self.backend._destroyed:
            return
        script = f"window.__CBOX_PUSH__ && window.__CBOX_PUSH__({json.dumps(event_name)}, {payload_json});"
        self.page.runJavaScript(script)

    def changeEvent(self, event: QEvent) -> None:
        """窗口最大化或还原时同步通知前端更新控制图标与边界圆角。"""
        super().changeEvent(event)
        if event.type() == QEvent.Type.WindowStateChange:
            self._push_to_js(
                "windowStateChanged",
                json.dumps({"maximized": self.isMaximized()}),
            )

    def closeEvent(self, event: QCloseEvent) -> None:
        """退出前检查后台守护进程、外置飞鼠服务与活跃任务，确认后安全停机。"""
        with self.backend._watcher_lock:
            alive_watchers = [
                WATCHER_DISPLAY_NAMES.get(k, k)
                for k, p in self.backend.watchers.items()
                if p is not None and p.poll() is None
            ]
        with self.backend._am_lock:
            am_alive = self.backend._external_am_proc is not None and self.backend._external_am_proc.poll() is None
        with self.backend._task_lock:
            active_tasks = [v for k, v in self.backend._running_tasks.items() if k != "refresh"]

        warnings: list[str] = []
        if alive_watchers:
            warnings.append(f"后台守护仍在运行：{', '.join(alive_watchers)}")
        if am_alive:
            warnings.append("手机空中飞鼠后台服务仍在运行")
        if active_tasks:
            warnings.append(f"任务正在执行中：{', '.join(active_tasks)}")

        if warnings:
            box = QMessageBox(self)
            box.setWindowTitle("确认退出 ConvenientBox")
            box.setIcon(QMessageBox.Icon.Warning)
            box.setText("检测到以下操作尚未结束，退出将终止相关进程：")
            box.setInformativeText("\n".join(f"• {w}" for w in warnings))
            btn_exit = box.addButton("终止并退出", QMessageBox.ButtonRole.DestructiveRole)
            btn_keep = box.addButton("继续运行", QMessageBox.ButtonRole.RejectRole)
            box.setDefaultButton(btn_keep)
            box.setStyleSheet(
                f"QMessageBox {{ background: {PALETTE['bg_surface']}; color: {PALETTE['text_primary']}; }}"
                f"QLabel {{ color: {PALETTE['text_primary']}; }}"
                f"QPushButton {{ background: {PALETTE['bg_raised']}; color: {PALETTE['text_primary']}; "
                f"border: 1px solid {PALETTE['border_control']}; border-radius: 6px; padding: 6px 14px; }}"
                f"QPushButton:hover {{ background: {PALETTE['bg_hover']}; }}"
            )
            box.exec()
            if box.clickedButton() != btn_exit:
                event.ignore()
                return

        self.backend.shutdown_cleanup()
        event.accept()


def main() -> int:
    """工具箱桌面主入口函数。"""
    mutex_handle = toolbox_core.acquire_named_mutex("Local\\ConvenientScript_ToolboxApp")
    if mutex_handle is None:
        focus_existing_window("ConvenientBox")
        return 0
    try:
        app = QApplication.instance() or QApplication(sys.argv)
        app.setApplicationName("ConvenientBox")
        window = ConvenientToolboxWindow()
        window.show()
        return app.exec()
    finally:
        toolbox_core.release_named_mutex(mutex_handle)


if __name__ == "__main__":
    raise SystemExit(main())
