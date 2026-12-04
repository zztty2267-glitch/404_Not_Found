"""Python 脚本集功能与对抗性回归测试套件。"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import json
import os
from pathlib import Path
import random
import sys
import time

from PIL import Image, ImageDraw
import pytest


ROOT_DIR = Path(__file__).resolve().parent.parent
PYTHON_DIR = ROOT_DIR / "python"
if str(PYTHON_DIR) not in sys.path:
    sys.path.insert(0, str(PYTHON_DIR))

import air_mouse_bridge  # noqa: E402
import clipboard_history  # noqa: E402
import clipboard_purifier  # noqa: E402
import common_config  # noqa: E402
import dev_toolkit  # noqa: E402
import image_studio  # noqa: E402
import quick_capture  # noqa: E402
import screen_tools  # noqa: E402
import screenshot_optimizer  # noqa: E402
import steam_direct  # noqa: E402
import sync_ahk_config  # noqa: E402
import system_inspector  # noqa: E402
import toolbox_app  # noqa: E402
import toolbox_core  # noqa: E402
import ui_theme  # noqa: E402
import workflow_profiles  # noqa: E402


def test_config_deep_merge_and_invalid_json(tmp_path: Path) -> None:
    """验证配置深度合并及异常 JSON 文件显式报错。"""
    default_cfg = tmp_path / "config.json"
    local_cfg = tmp_path / "config.local.json"
    default_cfg.write_text(
        '{"proxy": {"server": "127.0.0.1:7890", "override": "localhost"}, "a": 1}',
        encoding="utf-8",
    )
    local_cfg.write_text(
        '{"proxy": {"server": "127.0.0.1:10809"}, "b": 2}',
        encoding="utf-8",
    )

    merged = common_config.load_config(default_cfg, local_cfg)
    assert merged["proxy"]["server"] == "127.0.0.1:10809"
    assert merged["proxy"]["override"] == "localhost"
    assert merged["a"] == 1
    assert merged["b"] == 2

    bad_cfg = tmp_path / "bad.json"
    bad_cfg.write_text("{broken json", encoding="utf-8")
    with pytest.raises(ValueError, match="JSON 语法错误"):
        common_config.load_config(bad_cfg, local_cfg)


def test_clean_url_lossless_and_signed_protection() -> None:
    """对抗性校验：签名/OAuth链接不可修改、无损保留编码及无值flag、括号词条不截断。"""
    # 1. 常规平台追踪清理并保留核心参数
    bili = "https://www.bilibili.com/video/BV1xx411c7mD/?p=2&spm_id_from=333.1007&vd_source=abc123"
    assert (
        clipboard_purifier.clean_url(bili)
        == "https://www.bilibili.com/video/BV1xx411c7mD/?p=2"
    )

    yt = "https://www.youtube.com/watch?v=dQw4w9WgXcQ&t=42s&si=tracking123&feature=share"
    assert (
        clipboard_purifier.clean_url(yt)
        == "https://www.youtube.com/watch?v=dQw4w9WgXcQ&t=42s"
    )

    wx = "https://mp.weixin.qq.com/s?__biz=MzA1&mid=2650&idx=1&sn=abcd&chksm=111&scene=21"
    assert (
        clipboard_purifier.clean_url(wx)
        == "https://mp.weixin.qq.com/s?__biz=MzA1&mid=2650&idx=1&sn=abcd"
    )

    # 2. 无损保留原始 %20 编码和无值 flag 参数
    encoded = "https://example.com/search?q=hello%20world&debug&utm_source=weibo"
    assert (
        clipboard_purifier.clean_url(encoded)
        == "https://example.com/search?q=hello%20world&debug"
    )

    # 3. 含签名或 OAuth 路径的链接必须完全保护不修改
    s3_signed = "https://bucket.s3.amazonaws.com/file.zip?X-Amz-Signature=deadbeef&Expires=179999&utm_source=mail"
    assert clipboard_purifier.clean_url(s3_signed) == s3_signed

    oauth_url = "https://auth.example.com/oauth/callback?code=abc123&state=xyz&utm_source=login"
    assert clipboard_purifier.clean_url(oauth_url) == oauth_url

    # 4. 含圆括号的维基百科链接 & 文末括注链接
    text = "参考 (https://zh.wikipedia.org/wiki/Python_(programming_language)?utm_source=share) 词条。"
    assert (
        clipboard_purifier.clean_urls_in_text(text)
        == "参考 (https://zh.wikipedia.org/wiki/Python_(programming_language)) 词条。"
    )


def test_clean_text_preserves_code_and_merges_pdf() -> None:
    """对抗性校验：auto 模式自动保护多行代码块缩进，同时正常清洗 PDF 硬换行。"""
    dirty_pdf = (
        "第一行中文内容没有\u200b结束\r\n"
        "第二行紧接着合并。\u3000\r\n"
        "English hyphen-\n"
        "ated words across lines\n\n"
        "- 列表项一\n"
        "- 列表项二 https://b.test/page?utm_source=weibo&id=99"
    )
    cleaned = clipboard_purifier.purify_clipboard_content(dirty_pdf, mode="auto")
    expected = (
        "第一行中文内容没有结束第二行紧接着合并。\n"
        "English hyphenated words across lines\n\n"
        "- 列表项一\n"
        "- 列表项二 https://b.test/page?id=99"
    )
    assert cleaned == expected

    # 代码片段在 auto 模式下必须保留缩进与换行
    code_snippet = (
        "def hello(name: str) -> str:\n"
        "    if not name:\n"
        "        return 'guest'\n"
        "    return f'hi {name}'\n"
    )
    assert (
        clipboard_purifier.purify_clipboard_content(code_snippet, mode="auto")
        == code_snippet.strip("\n")
    )


def test_quick_capture_section_placement_and_concurrency(tmp_path: Path) -> None:
    """对抗性校验：历史日期精确归入对应章节且高并发写入不丢条目。"""
    inbox_file = tmp_path / "Inbox.md"
    inbox_file.write_text(
        "# Quick Capture Inbox\n\n"
        "## 2026-12-01\n\n"
        "- [10:00:00] 提及子串 ## 2026-12-020 迷惑文本\n\n"
        "## 2026-12-02\n\n"
        "- [11:00:00] 当日第一条\n\n"
        "## 2026-12-03\n\n"
        "- [09:00:00] 次日内容\n",
        encoding="utf-8",
    )

    t_mid = datetime(2026, 12, 2, 20, 15, 0)
    quick_capture.append_note("/t 插入到十二月二号节尾", note_file=inbox_file, mode="inbox", now=t_mid)

    lines = inbox_file.read_text(encoding="utf-8").splitlines()
    idx_1202 = lines.index("## 2026-12-02")
    idx_1203 = lines.index("## 2026-12-03")
    idx_inserted = lines.index("- [ ] [20:15:00] 插入到十二月二号节尾")
    assert idx_1202 < idx_inserted < idx_1203

    # 并发压力测试：8 线程同时写 12 条笔记不可丢失任何一条
    concurrent_file = tmp_path / "Concurrent.md"
    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = [
            pool.submit(
                quick_capture.append_note,
                f"并发消息 #{i}",
                note_file=concurrent_file,
                mode="daily",
                now=t_mid,
            )
            for i in range(12)
        ]
        for fut in futures:
            fut.result()

    final_text = concurrent_file.read_text(encoding="utf-8")
    for i in range(12):
        assert f"并发消息 #{i}" in final_text


def _create_large_sample_png(path: Path, size: tuple[int, int] = (1400, 900), seed: int = 42) -> None:
    """生成模拟真实高分辨率截图的 PNG。"""
    rng = random.Random(seed)
    base_w, base_h = 350, 225
    raw = bytes(rng.randrange(40, 220) for _ in range(base_w * base_h * 3))
    small = Image.frombytes("RGB", (base_w, base_h), raw)
    img = small.resize(size, Image.Resampling.BICUBIC)
    draw = ImageDraw.Draw(img)
    draw.rectangle((60, 60, 700, 420), fill=(36, 48, 72))
    img.save(path, format="PNG")


def test_screenshot_optimizer_adversarial_cases(tmp_path: Path) -> None:
    """对抗性校验：截断损坏图保护、路径逃逸过滤、同名覆盖重优化与幂等性。"""
    # 1. 截断损坏的半截 PNG（必须跳过且保留原文件不动）
    corrupt_png = tmp_path / "corrupt.png"
    corrupt_png.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * (150 * 1024))

    # 2. 正常大图 + 恶意命名模板含路径穿越 ../evil
    big_png = tmp_path / "capture.png"
    _create_large_sample_png(big_png, seed=10)

    logs = screenshot_optimizer.run_once(
        tmp_path,
        output_format="webp",
        quality=80,
        min_size_kb=100,
        original_action="archive",
        archive_dir_name="_originals",
        rename_pattern="../../%Y%m%d_%H%M%S",
        dry_run=False,
    )
    assert any(line.startswith("ok:") for line in logs)
    assert any(line.startswith("skip:corrupt_or_locked") for line in logs)
    assert corrupt_png.exists()  # 损坏图未被误移走或删除
    assert not big_png.exists()
    webp_files = list(tmp_path.glob("*.webp"))
    assert len(webp_files) == 1
    assert webp_files[0].parent == tmp_path  # 未发生路径逃逸

    # 3. 模拟同一文件名 capture.png 再次生成（内容尺寸不同），指纹识别应触发二次优化
    time.sleep(0.05)
    _create_large_sample_png(big_png, seed=99)
    os.utime(big_png, None)
    logs_again = screenshot_optimizer.run_once(
        tmp_path,
        output_format="webp",
        quality=80,
        min_size_kb=100,
        original_action="archive",
        archive_dir_name="_originals",
        rename_pattern="%Y%m%d_%H%M%S",
        dry_run=False,
    )
    assert any(line.startswith("ok:") for line in logs_again)
    assert len(list(tmp_path.glob("*.webp"))) == 2


def test_sync_ahk_tsv_preserves_semicolons_and_multiline(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """验证 TSV 导出完整保留分号触发词、等号、制表符及多行换行符。"""
    sample_cfg = {
        "ahk": {"capslock_short_press": "Shift"},
        "hotstrings": {
            ";mail": "a=b@example.com",
            ";sign": "第一行\n第二行\t带制表符\\斜杠",
        },
    }
    monkeypatch.setattr(sync_ahk_config, "load_config", lambda: sample_cfg)

    cfg_tsv = tmp_path / "ahk_config.tsv"
    hs_tsv = tmp_path / "hotstrings.tsv"
    sync_ahk_config.sync_ahk_settings(cfg_tsv, hs_tsv)

    cfg_text = cfg_tsv.read_text(encoding="utf-8")
    hs_text = hs_tsv.read_text(encoding="utf-8")
    assert "capslock_short_press\tShift" in cfg_text
    assert ";mail\ta=b@example.com" in hs_text
    assert ";sign\t第一行\\n第二行\\t带制表符\\\\斜杠" in hs_text


def test_toolbox_core_validation_and_status(tmp_path: Path) -> None:
    """验证工具箱聚合后端端口校验、安全命令构建、状态探测及 UI 可实例化。"""
    assert toolbox_core.validate_port("8080") == 8080
    assert toolbox_core.validate_port(65535) == 65535
    for bad in ("0", "65536", "-1", "80; calc", "", "abc"):
        with pytest.raises(ValueError):
            toolbox_core.validate_port(bad)

    cmd = toolbox_core.build_ps_command("portkill.ps1", ["-Port", "8080", "-DryRun"])
    assert cmd[0] == "powershell.exe"
    assert "-File" in cmd
    assert cmd[-3:] == ["-Port", "8080", "-DryRun"]

    with pytest.raises(FileNotFoundError):
        toolbox_core.build_ps_command("nonexistent_script.ps1")

    # PID 文件存在且为当前存活进程时应识别为 active，且 read_focus_metadata 能解析倒计时元数据
    alive_pid = tmp_path / "focus_alive.json"
    end_ts = int(time.time()) + 900
    alive_pid.write_text(
        f'{{"pid": {os.getpid()}, "minutes": 15, "end_epoch": {end_ts}}}',
        encoding="utf-8",
    )
    active, pid = toolbox_core.read_focus_status(alive_pid)
    assert active is True and pid == os.getpid()
    meta = toolbox_core.read_focus_metadata(alive_pid)
    assert meta is not None and meta["minutes"] == 15 and meta["end_epoch"] == end_ts

    dead_pid = tmp_path / "focus_dead.json"
    dead_pid.write_text('{"pid": 9999999}', encoding="utf-8")
    active2, pid2 = toolbox_core.read_focus_status(dead_pid)
    assert active2 is False and pid2 is None

    # 验证守护进程共享 PID 文件读写与死进程清理 + 安全配置加载
    watcher_file = tmp_path / "watcher_clipboard.json"
    toolbox_core.write_watcher_pid("clipboard", pid=os.getpid(), pid_file=watcher_file)
    w_active, w_pid = toolbox_core.read_watcher_status("clipboard", pid_file=watcher_file)
    assert w_active is True and w_pid == os.getpid()
    toolbox_core.clear_watcher_pid("clipboard", pid=os.getpid(), pid_file=watcher_file)
    assert not watcher_file.exists()

    watcher_file.write_text('{"key": "clipboard", "pid": 9999999}', encoding="utf-8")
    w_active2, w_pid2 = toolbox_core.read_watcher_status("clipboard", pid_file=watcher_file)
    assert w_active2 is False and w_pid2 is None and not watcher_file.exists()

    safe_cfg, safe_err = toolbox_core.load_config_safe()
    assert safe_err is None and isinstance(safe_cfg, dict)

    # 验证 GBK (CP936) 与 UTF-8 混合解码无异常
    assert toolbox_core._decode_process_bytes("错误: 找不到".encode("gbk")) == "错误: 找不到"
    assert toolbox_core._decode_process_bytes("成功 OK".encode("utf-8")) == "成功 OK"

    st = toolbox_core.collect_environment_status()
    assert st.python_version.startswith("3.")
    assert isinstance(st.proxy_server, str)

def test_ui_theme_wcag_aa_contrast() -> None:
    """断言 Graphite 调色板全部文本组合 ≥ 4.5:1，图形边界 ≥ 3.0:1，且矢量应用图标可绘制。"""
    from PySide6.QtWidgets import QApplication

    _app = QApplication.instance() or QApplication([])
    _wcag_contrast = ui_theme.wcag_contrast
    p = ui_theme.PALETTE
    text_pairs = [
        ("text_primary", "bg_surface"),
        ("text_primary", "bg_sidebar"),
        ("text_primary", "bg_raised"),
        ("text_primary", "bg_input"),
        ("text_secondary", "bg_surface"),
        ("text_secondary", "bg_raised"),
        ("text_secondary", "bg_canvas"),
        ("text_secondary", "bg_sidebar"),
        ("text_muted", "bg_surface"),
        ("text_muted", "bg_input"),
        ("text_muted", "bg_canvas"),
        ("text_muted", "bg_sidebar"),
        ("text_muted", "bg_disabled"),
        ("primary_btn_fg", "primary_btn_bg"),
        ("accent_text", "accent"),
        ("accent_text", "accent_hover"),
        ("danger_fg", "danger_bg"),
        ("danger_fg", "danger_hover"),
        ("status_ok", "bg_surface"),
        ("status_ok", "bg_console"),
        ("status_warn", "bg_console"),
        ("status_err", "bg_console"),
        ("log_info", "bg_console"),
        ("log_info", "bg_surface"),
        ("log_text", "bg_console"),
        ("text_primary", "bg_select"),
        ("text_secondary", "bg_hover"),
    ]
    for fg_key, bg_key in text_pairs:
        ratio = _wcag_contrast(p[fg_key], p[bg_key])
        assert ratio >= 4.5, f"文本对比度不足 4.5:1 -> {fg_key}/{bg_key}={ratio:.2f}"

    ui_pairs = [
        ("border_input", "bg_surface"),
        ("border_input", "bg_input"),
        ("border_focus", "bg_surface"),
        ("accent_focus", "accent"),
        ("accent_focus", "accent_hover"),
        ("status_idle", "bg_surface"),
        ("status_idle", "bg_raised"),
        ("scrollbar_thumb", "bg_console"),
        ("border_danger", "bg_surface"),
    ]
    for fg_key, bg_key in ui_pairs:
        ratio = _wcag_contrast(p[fg_key], p[bg_key])
        assert ratio >= 3.0, f"UI 组件对比度不足 3.0:1 -> {fg_key}/{bg_key}={ratio:.2f}"

    icon = ui_theme.create_app_icon()
    assert not icon.isNull()
    assert not icon.pixmap(32, 32).isNull()


def _qt_wait_until(qt_app, predicate, timeout_sec: float = 8.0) -> bool:
    """推进 Qt 事件循环直到条件满足或超时。"""
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        qt_app.processEvents()
        if predicate():
            return True
        time.sleep(0.025)
    return False


def _eval_js(qt_app, web_view, script: str):
    """同步等待 QWebEngineView 执行 JS 并返回结果。"""
    holder: dict[str, object] = {"done": False, "value": None}

    def _cb(val) -> None:
        holder["value"] = val
        holder["done"] = True

    web_view.page().runJavaScript(script, _cb)
    ok = _qt_wait_until(qt_app, lambda: bool(holder["done"]), timeout_sec=5.0)
    assert ok, f"执行 JS 超时: {script}"
    return holder["value"]


def test_toolbox_ui_layout_focus_and_states() -> None:
    """对抗性校验：PySide6 主控台多视口零溢出零裁剪、折叠抽屉、后端联动与 QuickCapture 交互契约。"""
    import json
    from PySide6.QtCore import QEvent, Qt
    from PySide6.QtGui import QKeyEvent
    from PySide6.QtWidgets import QApplication

    qt_app = QApplication.instance() or QApplication([])

    win = toolbox_app.ConvenientToolboxWindow()
    try:
        win.show()
        loaded = {"ok": False}
        win.view.loadFinished.connect(lambda ok: loaded.__setitem__("ok", bool(ok)))
        assert _qt_wait_until(qt_app, lambda: loaded["ok"], timeout_sec=8.0), "WebEngine 页面加载超时"
        assert _qt_wait_until(
            qt_app, lambda: bool(_eval_js(qt_app, win.view, "window.__CBOX_TEST__ && window.__CBOX_TEST__.isReady()")), timeout_sec=6.0
        ), "QWebChannel 桥接未就绪"

        # 0. 等待首轮启动探测结束，避免后台线程完成后覆盖注入的高压模拟状态
        assert _qt_wait_until(
            qt_app, lambda: "refresh" not in win.backend._running_tasks, timeout_sec=8.0
        )

        # 1. 注入高压长文本状态 + 验证默认折叠底栏、expire_installer_days、热键超长配置
        win.backend.cfg["downloads"]["expire_installer_days"] = 14
        assert "14 天" in win.backend._format_downloads_desc()
        win.backend.cfg["ahk"]["toolbox_hotkey"] = "^!+#Insert"
        win.backend.cfg["ahk"]["quick_capture_hotkey"] = "^!+#Backspace"
        win.backend.cfg["hotstrings"] = {
            ";verylongtriggerone": "a",
            ";verylongtriggertwo": "b",
            ";verylongtriggerthree": "c",
            ";verylongtriggerfour": "d",
        }

        sample_status = toolbox_core.EnvironmentStatus(
            python_version="3.14.6",
            ahk_exe="C:/Program Files/AutoHotkey/v2/AutoHotkey64.exe",
            proxy_enabled=True,
            proxy_server="127.0.0.1:10809",
            focus_active=True,
            focus_pid=54321,
            context_menu_installed=True,
            downloads_task_registered=True,
            local_config_exists=True,
            screenshots_dir="C:/Users/Administrator/OneDrive/Pictures/Screenshots/2026-Archive/VeryLongDir",
            focus_minutes=30,
            focus_end_epoch=int(time.time()) + 600,
            ahk_running=True,
            clipboard_watcher_pid=24568,
            screenshot_watcher_pid=24569,
        )
        win.backend._heartbeat_timer.stop()
        win.backend.apply_status(sample_status)
        assert _qt_wait_until(
            qt_app,
            lambda: "剩余" in (_eval_js(qt_app, win.view, "document.getElementById('focus-desc').textContent") or ""),
            timeout_sec=3.0,
        )

        # 2. 遍历三视图 × 两分辨率（1080x648 与 900x640）确认零横向溢出、按钮不裁字、默认底栏紧凑与一体化顶栏正常
        titlebar_h = _eval_js(qt_app, win.view, "document.getElementById('titlebar')?.getBoundingClientRect().height || 0")
        assert 36 <= titlebar_h <= 56, f"一体化顶栏高度异常: {titlebar_h}"
        for ctrl_id in ("btn-win-min", "btn-win-max", "btn-win-close"):
            ctrl_w = _eval_js(qt_app, win.view, f"document.getElementById('{ctrl_id}')?.getBoundingClientRect().width || 0")
            assert ctrl_w >= 30, f"窗口控制按钮 {ctrl_id} 尺寸异常: {ctrl_w}"

        for w, h in ((1080, 648), (900, 640)):
            win.resize(w, h)
            for tab in ("daily", "devtools", "visual", "workspace", "system", "hotkeys"):
                _eval_js(qt_app, win.view, f"window.__CBOX_TEST__.switchTab({json.dumps(tab)})")
                time.sleep(0.08)
                qt_app.processEvents()
                raw_report = _eval_js(
                    qt_app, win.view, "JSON.stringify(window.__CBOX_TEST__.inspectLayout())"
                )
                assert isinstance(raw_report, str) and raw_report.startswith("{"), f"异常返回值: {raw_report!r}"
                report = json.loads(raw_report)
                assert report["overflowX"] is False, f"{tab} {w}x{h} 出现横向溢出: {report}"
                assert report["sidebarOverflowY"] is False, f"{tab} {w}x{h} 侧边栏出现纵向溢出: {report}"
                assert report["clipped"] == [], f"{tab} {w}x{h} 控件被裁切: {report['clipped']}"
                assert report["statusbarH"] <= 44, f"底部状态栏高度异常: {report['statusbarH']}"
                assert report["drawerOpen"] is False

        # 3. 倒计时文案、折叠输出抽屉联动与非法输入内联反馈校验
        _eval_js(qt_app, win.view, "window.__CBOX_TEST__.switchTab('daily')")
        focus_txt = _eval_js(qt_app, win.view, "document.getElementById('focus-desc').textContent")
        assert "剩余" in focus_txt

        # 触发空随手记与非法端口 99999，校验内联反馈无崩溃
        win.backend.submitNote("")
        win.backend.inspectPort("99999")
        qt_app.processEvents()
        time.sleep(0.08)
        qt_app.processEvents()
        port_hint = _eval_js(qt_app, win.view, "document.getElementById('port-hint').textContent")
        assert "端口无效" in port_hint
        note_err = _eval_js(qt_app, win.view, "document.getElementById('note-feedback').textContent")
        assert "请输入" in note_err

        # 展开与收起输出抽屉
        _eval_js(qt_app, win.view, "window.__CBOX_TEST__.setDrawerOpen(true)")
        drawer_open = _eval_js(qt_app, win.view, "window.__CBOX_TEST__.isDrawerOpen()")
        assert drawer_open is True
        _eval_js(qt_app, win.view, "window.__CBOX_TEST__.setDrawerOpen(false)")

        assert win.backend.js_console_errors == [], f"前端控制台报错: {win.backend.js_console_errors}"
    finally:
        win.backend.shutdown_cleanup()
        win.close()
        qt_app.processEvents()

    # 4. PySide6 QuickCaptureWindow 交互、Tab 无陷阱与草稿恢复校验
    draft_backup = quick_capture.DRAFT_PATH
    had_draft = draft_backup.exists()
    old_draft_content = draft_backup.read_text(encoding="utf-8") if had_draft else ""
    try:
        if had_draft:
            draft_backup.unlink(missing_ok=True)
        popup = quick_capture.QuickCaptureWindow(common_config.load_config())
        try:
            qt_app.processEvents()
            assert popup.width() > 0 and popup.height() > 0

            # 空提交不关窗并给出温和错误提示
            popup._submit()
            assert popup.isVisible()
            assert popup._has_error is True
            assert "输入内容" in popup.status_text()

            # 实时待办模式感知
            popup.text_box.setPlainText("/t 买牛奶")
            qt_app.processEvents()
            assert "待办模式" in popup.status_text()
            assert popup.todo_tag.isVisible()

            # Tab 键不插入 \t 且焦点切换至保存按钮
            tab_evt = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Tab, Qt.KeyboardModifier.NoModifier)
            QApplication.sendEvent(popup.text_box, tab_evt)
            qt_app.processEvents()
            assert "\t" not in popup.text_box.toPlainText()
            assert popup.save_btn.hasFocus()

            # Esc/关闭时自动暂存草稿并在下次打开恢复
            popup._close(save_draft=True)
            assert draft_backup.exists() and draft_backup.read_text(encoding="utf-8") == "/t 买牛奶"
        finally:
            popup._close(save_draft=False)

        popup2 = quick_capture.QuickCaptureWindow(common_config.load_config())
        try:
            qt_app.processEvents()
            assert popup2.text_box.toPlainText() == "/t 买牛奶"
        finally:
            popup2._close(save_draft=False)
    finally:
        if had_draft:
            draft_backup.write_text(old_draft_content, encoding="utf-8")
        else:
            draft_backup.unlink(missing_ok=True)


def test_clipboard_history_dedup_pin_and_sensitive_filter(tmp_path: Path) -> None:
    """校验剪贴板历史存储的去重、置顶防淘汰、敏感密钥拦截与检索排序。"""
    store = clipboard_history.ClipboardHistoryStore(tmp_path / "hist.json", max_items=10, max_chars=200)

    # 敏感凭据应被静默拒绝落盘
    assert store.add("-----BEGIN RSA PRIVATE KEY-----\nABC\n-----END RSA PRIVATE KEY-----") is None
    assert store.add("ghp_1234567890abcdefghijklmnopqrstuvwx") is None
    assert store.add("sk-proj_1234567890abcdefghijklmnopqrstuv") is None
    assert store.add("   ") is None
    assert store.add("x" * 250) is None

    e_pin = store.add("https://github.com/google")
    assert e_pin is not None and e_pin["kind"] == "url"
    assert store.toggle_pin(e_pin["id"]) is True

    for i in range(15):
        store.add(f"clip item {i}")

    items = store.list_items()
    assert len(items) == 10
    assert any(x["text"] == "https://github.com/google" and x["pinned"] for x in items)
    assert len(store.list_items("github", pinned_only=True)) == 1

    removed = store.clear_unpinned()
    assert removed == 9
    assert len(store.list_items()) == 1


def test_dev_toolkit_all_utilities_and_error_handling() -> None:
    """校验开发者微工具盒 JSON/Base64/URL/时间戳/正则/Hash 及异常行号定位。"""
    pretty = dev_toolkit.format_json('{"b":1,"a":"测试"}')
    assert pretty["ok"] and '\n  "b": 1' in pretty["output"]
    mini = dev_toolkit.format_json(pretty["output"], minify=True)
    assert mini["ok"] and mini["output"] == '{"b":1,"a":"测试"}'
    bad = dev_toolkit.format_json('{"a": }')
    assert not bad["ok"] and "第 1 行" in bad["error"]

    b64 = dev_toolkit.transform_base64("中文Base64测试")
    assert b64["ok"]
    dec = dev_toolkit.transform_base64(b64["output"], decode=True)
    assert dec["ok"] and dec["output"] == "中文Base64测试"

    u_enc = dev_toolkit.transform_url("https://example.com/?q=测试")
    assert u_enc["ok"] and "%E6%B5%8B%E8%AF%95" in u_enc["output"]
    assert dev_toolkit.transform_url(u_enc["output"], decode=True)["output"] == "https://example.com/?q=测试"

    assert dev_toolkit.convert_timestamp("")["ok"]
    ts_res = dev_toolkit.convert_timestamp("1700000000")
    assert ts_res["ok"] and "毫秒" in ts_res["output"]
    assert dev_toolkit.convert_timestamp("2026-12-03 19:00:00")["ok"]
    assert not dev_toolkit.convert_timestamp("invalid-date")["ok"]

    rx = dev_toolkit.test_regex(r"\d+", "a12 b345")
    assert rx["ok"] and "共命中 2 处" in rx["meta"]
    assert not dev_toolkit.test_regex("[unclosed", "abc")["ok"]

    hs = dev_toolkit.compute_hashes("hello")
    assert hs["ok"] and "SHA-256" in hs["output"] and "2cf24dba5fb0a30e" in hs["output"]


def test_hotstrings_local_config_persistence_and_sync(tmp_path: Path) -> None:
    """校验 update_local_config 保留其他个人配置节点，并将新短语无损写入 TSV。"""
    default_cfg = tmp_path / "config.json"
    local_cfg = tmp_path / "config.local.json"
    default_cfg.write_text('{"proxy":{"server":"127.0.0.1:7890"},"hotstrings":{";mail":"a@b.c"}}', encoding="utf-8")
    local_cfg.write_text('{"proxy":{"server":"127.0.0.1:9999"}}', encoding="utf-8")

    common_config.update_local_config("hotstrings", {";mail": "a@b.c", ";wx": "wechat_id"}, local_path=local_cfg)
    merged = common_config.load_config(default_path=default_cfg, local_path=local_cfg)
    assert merged["proxy"]["server"] == "127.0.0.1:9999"
    assert merged["hotstrings"][";wx"] == "wechat_id"


def test_image_studio_convert_resize_and_exif_strip(tmp_path: Path) -> None:
    """校验本地图片百宝箱格式转换、等比缩宽、ICO 图标生成与 EXIF 元数据剥离。"""
    src = tmp_path / "sample.jpg"
    im = Image.new("RGB", (600, 300), (40, 90, 180))
    exif = im.getexif()
    exif[0x010E] = "Sensitive Camera Location Info"
    im.save(src, format="JPEG", exif=exif)

    out_dir = tmp_path / "_out"
    res = image_studio.process_images(
        [src], target_format="webp", max_width=300, quality=85, strip_exif=True, output_dir=out_dir
    )
    assert res["processed"] == 1 and res["failed"] == 0
    out_webp = out_dir / "sample.webp"
    assert out_webp.exists()
    with Image.open(out_webp) as checked:
        assert checked.width == 300 and checked.height == 150
        assert not checked.getexif()

    res_ico = image_studio.process_images([src], target_format="ico", output_dir=out_dir)
    assert res_ico["processed"] == 1 and (out_dir / "sample.ico").exists()


def test_screen_tools_color_formats_and_offline_winrt_ocr(tmp_path: Path) -> None:
    """校验取色格式转换、色卡记录存储与 Windows 原生 WinRT OCR 离线识字。"""
    fmt = screen_tools.rgb_to_formats(59, 130, 246)
    assert fmt["hex"] == "#3B82F6"
    assert fmt["rgb"] == "rgb(59, 130, 246)"
    assert fmt["hsl"].startswith("hsl(")

    cstore = screen_tools.ColorHistoryStore(tmp_path / "colors.json")
    cstore.add(fmt)
    assert len(cstore.list_items()) == 1

    assert screen_tools.clean_winrt_ocr_text("离 线 识 别 Hello World") == "离线识别 Hello World"

    # 端到端构造高对比数字与英文图片验证离线 WinRT OCR
    ocr_img = tmp_path / "ocr_case.png"
    canvas = Image.new("RGB", (440, 120), "white")
    draw = ImageDraw.Draw(canvas)
    from PIL import ImageFont

    try:
        font = ImageFont.truetype(r"C:\Windows\Fonts\msyh.ttc", 38)
    except Exception:
        font = ImageFont.load_default()
    draw.text((24, 34), "ConvenientBox 2026", fill="black", font=font)
    canvas.save(ocr_img)

    res = screen_tools.run_winrt_ocr(ocr_img, lang="zh-Hans-CN")
    assert res["ok"] is True, f"WinRT OCR 调用失败: {res}"
    assert "Convenient" in res["text"] or "2026" in res["text"]


def test_workflow_profiles_and_system_inspector_safety_guard(tmp_path: Path) -> None:
    """校验情景预设安全目标拦截、系统实时指标采集与大文件回收站安全护栏。"""
    # 拒绝危险命令注入与不存在目标
    with pytest.raises(ValueError):
        workflow_profiles.validate_profile(
            {"name": "bad", "proxy": "on", "focus_minutes": 0, "launch_targets": ["cmd /c del *.*"]}
        )
    with pytest.raises(ValueError):
        workflow_profiles.validate_profile(
            {"name": "bad2", "proxy": "on", "focus_minutes": 0, "launch_targets": ["https://a.com;whoami"]}
        )

    prof_default = tmp_path / "config.json"
    prof_local = tmp_path / "config.local.json"
    prof_default.write_text('{"workflow_profiles":[]}', encoding="utf-8")
    saved = workflow_profiles.save_profile(
        {
            "id": "t1",
            "name": "测试工作区",
            "proxy": "on",
            "focus_minutes": 25,
            "clipboard_watcher": "keep",
            "screenshot_watcher": "off",
            "launch_targets": ["https://github.com"],
        },
        default_path=prof_default,
        local_path=prof_local,
    )
    assert len(saved) == 1 and saved[0]["name"] == "测试工作区"

    # 系统资源遥测
    metrics, _ = system_inspector.collect_system_metrics()
    assert metrics["mem_total_gb"] > 0 and len(metrics["disks"]) >= 1

    # 安全护栏必须拦住根目录、Windows 与工具仓库本身
    assert system_inspector.is_protected_delete_path("C:\\")[0] is True
    assert system_inspector.is_protected_delete_path("C:\\Windows")[0] is True
    assert system_inspector.is_protected_delete_path(ROOT_DIR)[0] is True
    assert system_inspector.move_to_recycle_bin("C:\\")[0] is False

    # 大文件与缓存目录扫描
    big_file = tmp_path / "big.bin"
    big_file.write_bytes(b"\x00" * (2 * 1024 * 1024))
    scan = system_inspector.scan_large_items(tmp_path, min_mb=1.0)
    assert scan["ok"] is True and len(scan["items"]) == 1 and scan["items"][0]["name"] == "big.bin"


def test_toolbox_external_air_mouse_bridge_decoupling(tmp_path: Path) -> None:
    """校验工具盒通过外置黑盒适配层引用空中飞鼠，源码零直接导入耦合且缺失时优雅降级。"""
    # 1. 源码解耦防线：禁止任何 toolbox Python 模块直接导入飞鼠内部模块，且 toolbox_core 保持零飞鼠引用
    forbidden_imports = (
        "import air_mouse_server",
        "import air_mouse_engine",
        "import air_mouse_bt",
        "import air_mouse_tls",
        "import air_mouse_config",
        "import win_input",
        "from air_mouse_",
    )
    for py_path in (ROOT_DIR / "python").glob("*.py"):
        src = py_path.read_text(encoding="utf-8")
        for needle in forbidden_imports:
            assert needle not in src, f"{py_path.name} 存在源码级强耦合导入: {needle}"
    assert "air_mouse" not in (ROOT_DIR / "python" / "toolbox_core.py").read_text(encoding="utf-8")

    # 2. 缺失或禁用外置目录时优雅降级，绝不抛异常
    missing_cfg = {"external_modules": {"air_mouse": {"enabled": True, "dir": str(tmp_path / "not_exist"), "mode": "bluetooth"}}}
    st_missing = air_mouse_bridge.probe_status(missing_cfg)
    assert st_missing["available"] is False and st_missing["running"] is False
    info_missing = air_mouse_bridge.fetch_pairing_info(missing_cfg)
    assert info_missing["available"] is False and info_missing["running"] is False

    # 3. 验证默认外置配置 (../air_mouse) 可通过黑盒 CLI 契约正常探测状态与配对信息
    real_cfg = common_config.load_config()
    spec = air_mouse_bridge.resolve_module_spec(real_cfg)
    assert spec.available is True
    assert spec.server_script.name == "air_mouse_server.py"
    st_real = air_mouse_bridge.probe_status(real_cfg)
    assert st_real["available"] is True and isinstance(st_real["running"], bool)
    info_real = air_mouse_bridge.fetch_pairing_info(real_cfg)
    assert info_real["available"] is True and isinstance(info_real["running"], bool)

    # 4. 仅存在 pid_file 且所属进程存活、缺少 runtime_file 时仍应准确判定 running=True（防止重复拉起撞端口）
    mock_am = tmp_path / "mock_am"
    (mock_am / "server").mkdir(parents=True)
    (mock_am / "logs").mkdir(parents=True)
    (mock_am / "server" / "air_mouse_server.py").write_text("# stub\n", encoding="utf-8")
    (mock_am / "logs" / "air_mouse_pid.json").write_text(f'{{"pid": {os.getpid()}}}', encoding="utf-8")
    mock_cfg = {"external_modules": {"air_mouse": {"enabled": True, "dir": str(mock_am), "mode": "dual"}}}
    st_pid_fallback = air_mouse_bridge.probe_status(mock_cfg)
    assert st_pid_fallback["available"] is True
    assert st_pid_fallback["running"] is True
    assert st_pid_fallback["pid"] == os.getpid()


def test_downloads_multi_dir_resolution_and_safety_guard(tmp_path: Path, monkeypatch: Any) -> None:
    """校验多下载目录解析去重、高危路径拦截以及前端面板多目录增删持久化（隔离临时配置）。"""
    # 1. 安全护栏校验
    assert toolbox_core.is_high_risk_path("C:\\")[0] is True
    assert toolbox_core.is_high_risk_path("C:\\Windows\\System32")[0] is True
    assert toolbox_core.is_high_risk_path(os.environ.get("USERPROFILE", str(Path.home())))[0] is True
    assert toolbox_core.is_high_risk_path(ROOT_DIR)[0] is True

    dir_a = tmp_path / "BrowserDownloads"
    dir_b = tmp_path / "IdmDownloads"
    dir_a.mkdir()
    dir_b.mkdir()
    assert toolbox_core.is_high_risk_path(dir_a)[0] is False

    # 2. 多目录合并去重与兼容旧 target_dir / 对象格式 / include_default_downloads
    fake_default = tmp_path / "DefaultDownloads"
    fake_default.mkdir()
    monkeypatch.setattr(toolbox_core, "get_default_downloads_dir", lambda: fake_default)

    cfg = {
        "downloads": {
            "include_default_downloads": True,
            "target_dir": str(dir_a),
            "target_dirs": [
                str(dir_a),
                {"path": str(dir_b), "enabled": True},
                {"path": str(tmp_path / "DisabledDir"), "enabled": False},
                str(fake_default),
            ],
        }
    }
    resolved = toolbox_core.resolve_download_dirs(cfg)
    assert resolved["includeDefault"] is True
    assert len(resolved["customDirs"]) == 2
    assert [d["path"] for d in resolved["customDirs"]] == [str(dir_a.resolve()), str(dir_b.resolve())]
    assert len(resolved["effectiveDirs"]) == 3

    cfg_no_def = {
        "downloads": {
            "include_default_downloads": False,
            "target_dirs": [str(dir_b)],
        }
    }
    resolved_no_def = toolbox_core.resolve_download_dirs(cfg_no_def)
    assert resolved_no_def["includeDefault"] is False
    assert resolved_no_def["effectiveDirs"] == [str(dir_b.resolve())]

    # 3. 隔离本地配置文件验证后端增删目录 Slot 逻辑
    isolated_local = tmp_path / "config.local.json"
    monkeypatch.setattr(
        toolbox_app,
        "update_local_config",
        lambda sec, val: common_config.update_local_config(sec, val, local_path=isolated_local),
    )

    from PySide6.QtWidgets import QApplication

    _qt_app = QApplication.instance() or QApplication([])
    win = toolbox_app.ConvenientToolboxWindow()
    try:
        win.backend.cfg["downloads"] = {
            "include_default_downloads": True,
            "target_dir": "",
            "target_dirs": [],
            "expire_installer_days": 30,
        }
        # 拒绝高危路径
        bad_res = json.loads(win.backend.addDownloadDir("C:\\"))
        assert bad_res["ok"] is False and "安全护栏拦截" in bad_res["error"]

        # 添加自定义目录并验证写入隔离 config.local.json 且保留原有字段
        ok_res = json.loads(win.backend.addDownloadDir(str(dir_a)))
        assert ok_res["ok"] is True
        assert any(d["path"] == str(dir_a.resolve()) for d in ok_res["downloadsConfig"]["customDirs"])
        persisted = json.loads(isolated_local.read_text(encoding="utf-8"))
        assert persisted["downloads"]["expire_installer_days"] == 30
        assert str(dir_a.resolve()) in persisted["downloads"]["target_dirs"]

        # 重复添加拦截
        dup_res = json.loads(win.backend.addDownloadDir(str(dir_a)))
        assert dup_res["ok"] is False

        # 开关系统默认目录
        toggle_res = json.loads(win.backend.setIncludeDefaultDownloads(False))
        assert toggle_res["ok"] is True and toggle_res["downloadsConfig"]["includeDefault"] is False

        # 移除自定义目录
        rm_res = json.loads(win.backend.removeDownloadDir(str(dir_a)))
        assert rm_res["ok"] is True and rm_res["downloadsConfig"]["customDirs"] == []
    finally:
        win.backend.shutdown_cleanup()
        win.close()
        _qt_app.processEvents()


def test_toolbox_audit_hardening_regression(tmp_path: Path, monkeypatch: Any) -> None:
    """回归校验全仓审计 P0/P1 修复：专注分钟数校验、probe_environment、Token剪贴板拒落盘、损坏配置自愈、UNC拦截与中止标志。"""
    # 1. validate_focus_minutes 与 probe_environment 存在且合法校验
    assert toolbox_core.validate_focus_minutes("45") == 45
    assert toolbox_core.validate_focus_minutes(0) == 0
    with pytest.raises(ValueError):
        toolbox_core.validate_focus_minutes("9999")
    with pytest.raises(ValueError):
        toolbox_core.validate_focus_minutes("-5")
    env_st = toolbox_core.probe_environment({})
    assert env_st.python_version.startswith("3.")

    # 2. 剪贴板历史拦截 URL Token / WxPusher / Bearer 及数值跨年排序不丢新条
    store = clipboard_history.ClipboardHistoryStore(tmp_path / "clip_audit.json", max_items=10)
    assert store.add("https://192.168.137.1:8765/?token=secret_abc_123&hp=8764") is None
    assert store.add("AT_1234567890abcdefghijklmnop") is None
    assert store.add("Bearer abcdefghijklmnop") is None

    # 跨年旧条目（"12-31"）与新条目（"01-01"），按 updated_ts 排序必须保留新条目
    old_dec = store.add("dec_old")
    assert old_dec is not None
    with store._lock:
        store._items[0]["timestamp"] = "12-31 23:59:59"
        store._items[0]["updated_ts"] = 100.0
    for idx in range(10):
        item = store.add(f"jan_new_{idx}")
        assert item is not None
    listed = store.list_items()
    assert all(x["text"] != "dec_old" for x in listed)

    # 3. update_local_config 遇损坏 JSON 自动备份并恢复可写
    broken_cfg = tmp_path / "config.local.json"
    broken_cfg.write_text("{broken json!!!", encoding="utf-8")
    common_config.update_local_config("proxy", {"server": "127.0.0.1:7890"}, local_path=broken_cfg)
    assert json.loads(broken_cfg.read_text(encoding="utf-8"))["proxy"]["server"] == "127.0.0.1:7890"
    assert list(tmp_path.glob("config.local.json.broken.*.bak"))

    # 4. air_mouse_bridge 拒绝 UNC 网络路径
    unc_spec = air_mouse_bridge.resolve_module_spec(
        {"external_modules": {"air_mouse": {"enabled": True, "dir": r"\\attacker\share\air_mouse"}}}
    )
    assert unc_spec.available is False

    # 5. run_command_interruptible 识别 _aborted_by_user 与 deleteHotstring 墓碑机制
    import subprocess

    holder: dict[str, subprocess.Popen[Any]] = {}

    def _on_started(proc: subprocess.Popen[Any]) -> None:
        holder["p"] = proc
        setattr(proc, "_aborted_by_user", True)
        proc.terminate()

    _rc, _out, aborted = toolbox_core.run_command_interruptible(
        [sys.executable, "-c", "import time; time.sleep(5)"],
        on_started=_on_started,
        timeout=5,
    )
    assert aborted is True

    isolated_local = tmp_path / "hs_local.json"
    monkeypatch.setattr(common_config, "LOCAL_CONFIG_PATH", isolated_local)
    monkeypatch.setattr(toolbox_core, "LOCAL_CONFIG_PATH", isolated_local)
    monkeypatch.setattr(
        toolbox_app,
        "update_local_config",
        lambda sec, val: common_config.update_local_config(sec, val, local_path=isolated_local),
    )
    monkeypatch.setattr(sync_ahk_config, "sync_ahk_settings", lambda: None)
    from PySide6.QtWidgets import QApplication

    _qt_app = QApplication.instance() or QApplication([])
    win = toolbox_app.ConvenientToolboxWindow()
    win.backend._heartbeat_timer.stop()
    try:
        # 从默认配置加载一个已知默认短语（如存在）并执行 deleteHotstring，校验写回墓碑
        default_hs = common_config._load_json_dict(toolbox_core.DEFAULT_CONFIG_PATH).get("hotstrings", {})
        if default_hs:
            first_key = next(iter(default_hs))
            win.backend.deleteHotstring(first_key)
            saved_hs = json.loads(isolated_local.read_text(encoding="utf-8"))["hotstrings"]
            assert saved_hs[first_key] == ""
            assert all(item["trigger"] != first_key for item in win.backend._build_hotkey_guide_data()["hotstrings"])
    finally:
        win.backend.shutdown_cleanup()
        win.close()
        _qt_app.processEvents()


def test_steam_direct_parsing_hosts_and_readonly_status() -> None:
    """校验 Steam 下载 CDN 日志提取、公网/Fake-IP 判定、Hosts 标记块幂等更新、Mihomo YAML 生成与只读状态探测。"""
    # 1. Fake-IP 与公网 IP 校验
    assert steam_direct.is_fake_ip("198.18.0.52") is True
    assert steam_direct.is_fake_ip("198.19.255.1") is True
    assert steam_direct.is_fake_ip("223.5.5.5") is False

    assert steam_direct.is_public_ipv4("198.18.2.2") is False
    assert steam_direct.is_public_ipv4("192.168.1.1") is False
    assert steam_direct.is_public_ipv4("100.64.1.2") is False
    assert steam_direct.is_public_ipv4("127.0.0.1") is False
    assert steam_direct.is_public_ipv4("117.169.120.5") is True

    # 2. 日志 CDN 提取（只收下载域名，严格排除商店/社区/登录）
    sample_log = """
[2026-12-04 14:54:20] HTTP/2 - cache1-sgp1.steamcontent.com (198.18.0.52:443)
[2026-12-04 14:54:21] connect store.steampowered.com and community.steamstatic.com and api.steampowered.com
[2026-12-04 14:54:22] HTTPS - st.dl.eccdnx.com and cache10-sgp1.steamcontent.com
[2026-12-04 14:54:23] login.steampowered.com steamcommunity.com
"""
    extracted = steam_direct.extract_steam_cdn_domains_from_log(sample_log)
    assert "cache10-sgp1.steamcontent.com" in extracted
    assert "cache1-sgp1.steamcontent.com" in extracted
    assert "st.dl.eccdnx.com" in extracted
    assert "store.steampowered.com" not in extracted
    assert "api.steampowered.com" not in extracted
    assert "steamcommunity.com" not in extracted
    assert "login.steampowered.com" not in extracted

    # 3. Hosts 标记块幂等更新与清理（完全保留原有注释与条目）
    orig_hosts = "# Local test\r\n127.0.0.1 localhost\r\n"
    updated_hosts = steam_direct.build_hosts_content(
        orig_hosts,
        [("st.dl.eccdnx.com", "117.169.120.5"), ("cache1-sgp1.steamcontent.com", "117.169.120.6")],
    )
    assert "127.0.0.1 localhost" in updated_hosts
    assert "117.169.120.5 st.dl.eccdnx.com" in updated_hosts
    assert steam_direct.START_MARKER in updated_hosts and steam_direct.END_MARKER in updated_hosts

    updated_twice = steam_direct.build_hosts_content(updated_hosts, [("st.dl.eccdnx.com", "117.169.120.9")])
    assert updated_twice.count(steam_direct.START_MARKER) == 1
    assert "117.169.120.5" not in updated_twice and "117.169.120.9 st.dl.eccdnx.com" in updated_twice

    stripped = steam_direct.strip_hosts_block(updated_twice)
    assert steam_direct.START_MARKER not in stripped
    assert "127.0.0.1 localhost" in stripped

    # 4. ProxyOverride 合并去重 & Mihomo YAML
    merged_override = steam_direct.merge_proxy_override("localhost;127.*;*.steamcontent.com")
    assert merged_override.lower().count("*.steamcontent.com") == 1
    assert "st.dl.eccdnx.com" in merged_override

    yaml_text = steam_direct.generate_mihomo_bypass_yaml(["cache10-sgp1.steamcontent.com"])
    assert "fake-ip-filter:" in yaml_text
    assert "DOMAIN-SUFFIX,steamcontent.com,DIRECT" in yaml_text
    assert "cache10-sgp1.steamcontent.com" in yaml_text

    # 5. 只读状态探测契约检查（无系统写操作）
    status_res = steam_direct.run_action("status", timeout=25)
    assert status_res.get("ok") is True
    assert status_res.get("action") == "status"
    assert isinstance(status_res.get("discoveredDomains"), list)
    assert "st.dl.eccdnx.com" in status_res["discoveredDomains"]





