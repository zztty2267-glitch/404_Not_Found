"""外置空中飞鼠（AirMouse）独立模块的插件化黑盒桥接层。

设计边界：
- 完全不 import 任何 air_mouse_* 内部 Python 模块（零源码耦合）；
- 通过 toolbox/config*.json 中的 external_modules.air_mouse 解析独立项目路径；
- 所有启停、状态探测与配对信息读取均通过独立子进程 CLI 契约完成，若外置目录不存在则优雅降级。
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import subprocess
import sys
from typing import Any

from common_config import ROOT_DIR, expand_path
import toolbox_core

VALID_MODES = ("dual", "bluetooth", "wifi")


@dataclass(frozen=True)
class ExternalAirMouseSpec:
    """外置空中飞鼠模块解析后的定位信息。"""

    enabled: bool
    module_dir: Path
    mode: str
    server_script: Path
    cli_script: Path
    runtime_file: Path
    available: bool


def normalize_mode(raw: str | None) -> str:
    """规范化飞鼠传输模式（dual / bluetooth / wifi），异常值回退 dual。"""
    val = str(raw or "dual").strip().lower()
    return val if val in VALID_MODES else "dual"


def _utf8_env() -> dict[str, str]:
    env = dict(os.environ)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def resolve_module_spec(
    cfg: dict[str, Any],
    *,
    root_dir: Path = ROOT_DIR,
) -> ExternalAirMouseSpec:
    """从工具盒配置解析外置飞鼠目录与标准入口脚本路径。"""
    ext = cfg.get("external_modules", {}) if isinstance(cfg, dict) else {}
    am_cfg = ext.get("air_mouse", {}) if isinstance(ext, dict) else {}
    if not isinstance(am_cfg, dict):
        am_cfg = {}

    enabled = bool(am_cfg.get("enabled", True))
    raw_dir = str(am_cfg.get("dir", "../air_mouse") or "../air_mouse").strip()
    mode = normalize_mode(am_cfg.get("mode", "dual"))

    expanded = expand_path(raw_dir)
    module_dir = expanded if expanded.is_absolute() else (Path(root_dir) / expanded).resolve()
    server_script = module_dir / "server" / "air_mouse_server.py"
    cli_script = module_dir / "airmouse.ps1"
    runtime_file = module_dir / "logs" / "air_mouse_runtime.json"
    available = enabled and module_dir.is_dir() and server_script.is_file()

    return ExternalAirMouseSpec(
        enabled=enabled,
        module_dir=module_dir,
        mode=mode,
        server_script=server_script,
        cli_script=cli_script,
        runtime_file=runtime_file,
        available=available,
    )


def probe_status(
    cfg: dict[str, Any],
    *,
    root_dir: Path = ROOT_DIR,
) -> dict[str, Any]:
    """零子进程低开销读取外置飞鼠运行时状态与进程存活核验。"""
    spec = resolve_module_spec(cfg, root_dir=root_dir)
    base: dict[str, Any] = {
        "enabled": spec.enabled,
        "available": spec.available,
        "dir": str(spec.module_dir),
        "mode": spec.mode,
        "running": False,
        "pid": None,
        "transportMode": spec.mode,
        "btAvailable": False,
        "btMessage": "",
        "securityNote": "",
    }
    if not spec.available or not spec.runtime_file.is_file():
        return base

    try:
        meta = json.loads(spec.runtime_file.read_text(encoding="utf-8-sig"))
        if not isinstance(meta, dict):
            return base
        pid = int(meta.get("pid", 0) or 0)
        if not toolbox_core._is_pid_running(pid):
            return base
        base.update(
            {
                "running": True,
                "pid": pid,
                "transportMode": str(meta.get("transport_mode", spec.mode)),
                "btAvailable": bool(meta.get("bt_available", False)),
                "btMessage": str(meta.get("bt_message", "")),
                "securityNote": str(meta.get("security_note", "")),
            }
        )
    except (json.JSONDecodeError, OSError, ValueError, TypeError):
        return base
    return base


def start_external_service(
    cfg: dict[str, Any],
    *,
    mode: str | None = None,
    root_dir: Path = ROOT_DIR,
) -> subprocess.Popen[Any]:
    """以后台无黑框子进程形式启动外置空中飞鼠服务。"""
    spec = resolve_module_spec(cfg, root_dir=root_dir)
    if not spec.enabled:
        raise RuntimeError("外置空中飞鼠插件已在配置中被禁用")
    if not spec.available:
        raise FileNotFoundError(f"找不到外置空中飞鼠项目目录: {spec.module_dir}")

    target_mode = normalize_mode(mode or spec.mode)
    cmd = [
        toolbox_core.get_python_windowless_exe(),
        "-u",
        str(spec.server_script),
        "--watch",
        "--mode",
        target_mode,
    ]
    return subprocess.Popen(
        cmd,
        cwd=str(spec.module_dir),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=_utf8_env(),
        creationflags=toolbox_core.CREATE_NO_WINDOW,
    )


def stop_external_service(
    cfg: dict[str, Any],
    *,
    root_dir: Path = ROOT_DIR,
    timeout: float = 5.0,
) -> bool:
    """通过标准 --stop CLI 契约停止外置空中飞鼠后台服务。"""
    spec = resolve_module_spec(cfg, root_dir=root_dir)
    if not spec.available:
        return False
    try:
        proc = subprocess.run(
            [sys.executable, str(spec.server_script), "--stop"],
            cwd=str(spec.module_dir),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=_utf8_env(),
            timeout=timeout,
            creationflags=toolbox_core.CREATE_NO_WINDOW,
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            return False
        data = json.loads(proc.stdout.strip().splitlines()[-1])
        return bool(isinstance(data, dict) and data.get("stopped", False))
    except (subprocess.SubprocessError, json.JSONDecodeError, OSError, ValueError):
        return False


def fetch_pairing_info(
    cfg: dict[str, Any],
    *,
    root_dir: Path = ROOT_DIR,
    timeout: float = 5.0,
) -> dict[str, Any]:
    """通过标准 --pairing-json CLI 契约拉取配对详情与离线 QR Data URI。"""
    spec = resolve_module_spec(cfg, root_dir=root_dir)
    fallback = {
        "running": False,
        "available": spec.available,
        "enabled": spec.enabled,
        "mode": spec.mode,
        "moduleDir": str(spec.module_dir),
    }
    if not spec.enabled:
        fallback["error"] = "外置空中飞鼠模块已禁用"
        return fallback
    if not spec.available:
        fallback["error"] = f"未检测到外置模块: {spec.module_dir}"
        return fallback

    try:
        proc = subprocess.run(
            [sys.executable, str(spec.server_script), "--pairing-json"],
            cwd=str(spec.module_dir),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=_utf8_env(),
            timeout=timeout,
            creationflags=toolbox_core.CREATE_NO_WINDOW,
        )
        raw_out = (proc.stdout or "").strip()
        if proc.returncode != 0 or not raw_out:
            fallback["error"] = (proc.stderr or "").strip() or "获取外置配对信息失败"
            return fallback

        raw = json.loads(raw_out.splitlines()[-1])
        if not isinstance(raw, dict) or not raw.get("running", False):
            return fallback

        return {
            "running": True,
            "available": True,
            "enabled": True,
            "mode": spec.mode,
            "moduleDir": str(spec.module_dir),
            "pid": int(raw.get("pid", 0) or 0),
            "transportMode": str(raw.get("transport_mode", spec.mode)),
            "bindHost": str(raw.get("bind_host", "")),
            "securityNote": str(raw.get("security_note", "")),
            "certSha256": str(raw.get("cert_sha256", "")),
            "lanIp": str(raw.get("lan_ip", "")),
            "httpPort": int(raw.get("http_port", 0) or 0),
            "httpsPort": int(raw.get("https_port", 0) or 0),
            "udpPort": int(raw.get("udp_port", 0) or 0),
            "tlsEnabled": bool(raw.get("tls_enabled", False)),
            "btEnabled": bool(raw.get("bt_enabled", False)),
            "btAvailable": bool(raw.get("bt_available", False)),
            "btStatus": str(raw.get("bt_status", "")),
            "btMessage": str(raw.get("bt_message", "")),
            "btMac": str(raw.get("bt_mac", "")),
            "btName": str(raw.get("bt_name", "")),
            "btChannel": int(raw.get("bt_channel", 0) or 0),
            "pairUrl": str(raw.get("pair_url", "")),
            "httpPairUrl": str(raw.get("http_pair_url", "")),
            "setupUrl": str(raw.get("setup_url", "")),
            "pairQrDataUri": str(raw.get("pair_qr_data_uri", "")),
            "setupQrDataUri": str(raw.get("setup_qr_data_uri", "")),
            "error": str(raw.get("qr_error", "")),
        }
    except (subprocess.SubprocessError, json.JSONDecodeError, OSError, ValueError) as exc:
        fallback["error"] = str(exc)
        return fallback
