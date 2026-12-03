"""ConvenientBox 工具箱核心聚合后端：状态检测、安全子进程调度与依赖校验。"""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from typing import Any

from common_config import DEFAULT_CONFIG_PATH, LOCAL_CONFIG_PATH, ROOT_DIR, _load_json_dict, load_config


PYTHON_DIR = ROOT_DIR / "python"
POWERSHELL_DIR = ROOT_DIR / "powershell"
AHK_DIR = ROOT_DIR / "ahk"
LOGS_DIR = ROOT_DIR / "logs"

CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

WATCHER_PID_FILES: dict[str, Path] = {
    "clipboard": LOGS_DIR / "watcher_clipboard.json",
    "screenshot": LOGS_DIR / "watcher_screenshot.json",
    "air_mouse": LOGS_DIR / "watcher_air_mouse.json",
}

AIR_MOUSE_RUNTIME_FILE: Path = LOGS_DIR / "air_mouse_runtime.json"


@dataclass
class EnvironmentStatus:
    """工具箱当前系统与各模块运行状态快照。"""

    python_version: str
    ahk_exe: str | None
    proxy_enabled: bool
    proxy_server: str
    focus_active: bool
    focus_pid: int | None
    context_menu_installed: bool
    downloads_task_registered: bool
    local_config_exists: bool
    screenshots_dir: str
    focus_minutes: int = 0
    focus_end_epoch: int = 0
    ahk_running: bool = False
    clipboard_watcher_pid: int | None = None
    screenshot_watcher_pid: int | None = None
    air_mouse_watcher_pid: int | None = None


def find_ahk_executable() -> str | None:
    """查找本机 AutoHotkey v2 可执行文件路径。"""
    candidates = [
        Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "AutoHotkey" / "v2" / "AutoHotkey64.exe",
        Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "AutoHotkey" / "v2" / "AutoHotkey32.exe",
        Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "AutoHotkey" / "v2" / "AutoHotkey64.exe",
    ]
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    which_v2 = shutil.which("AutoHotkey64.exe") or shutil.which("AutoHotkeyV2.exe")
    return which_v2


def read_proxy_status() -> tuple[bool, str]:
    """读取当前 Windows Internet Settings 系统代理开关与地址。"""
    if os.name != "nt":
        return False, ""
    try:
        import winreg

        reg_path = r"Software\Microsoft\Windows\CurrentVersion\Internet Settings"
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, reg_path) as key:
            try:
                enabled_val, _ = winreg.QueryValueEx(key, "ProxyEnable")
                enabled = int(enabled_val) == 1
            except OSError:
                enabled = False
            try:
                server_val, _ = winreg.QueryValueEx(key, "ProxyServer")
                server = str(server_val or "")
            except OSError:
                server = ""
            return enabled, server
    except OSError:
        return False, ""


def read_context_menu_installed() -> bool:
    """检查当前用户 HKCU 右键效率菜单是否已安装。"""
    if os.name != "nt":
        return False
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, r"Software\Classes\*\shell\ConvientTools"
        ):
            return True
    except OSError:
        return False


def _is_pid_running(pid: int) -> bool:
    """检查指定 PID 在当前系统中是否仍存在。"""
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes

        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        handle = ctypes.windll.kernel32.OpenProcess(
            PROCESS_QUERY_LIMITED_INFORMATION, False, pid
        )
        if not handle:
            return False
        try:
            exit_code = ctypes.c_ulong()
            if ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return exit_code.value == STILL_ACTIVE
            return True
        finally:
            ctypes.windll.kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def read_focus_status(pid_file: Path | None = None) -> tuple[bool, int | None]:
    """读取后台防休眠守护进程是否正在运行。"""
    target_file = pid_file or (LOGS_DIR / "focus_keepawake.json")
    if not target_file.exists():
        return False, None
    try:
        meta = json.loads(target_file.read_text(encoding="utf-8-sig"))
        pid = int(meta.get("pid", 0))
        if _is_pid_running(pid):
            return True, pid
        return False, None
    except (json.JSONDecodeError, OSError, ValueError, TypeError):
        return False, None


def read_focus_metadata(pid_file: Path | None = None) -> dict[str, Any] | None:
    """读取后台防休眠守护进程元数据（包含 PID 与启动时间戳）。"""
    target_file = pid_file or (LOGS_DIR / "focus_keepawake.json")
    if not target_file.exists():
        return None
    try:
        meta = json.loads(target_file.read_text(encoding="utf-8-sig"))
        pid = int(meta.get("pid", 0))
        if _is_pid_running(pid):
            return meta
        return None
    except (json.JSONDecodeError, OSError, ValueError, TypeError):
        return None


def read_downloads_task_registered() -> bool:
    """查询是否已注册每日自动整理下载目录计划任务。"""
    if os.name != "nt":
        return False
    try:
        res = subprocess.run(
            ["schtasks", "/Query", "/TN", "ConvenientScript-OrganizeDownloads"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=CREATE_NO_WINDOW,
            timeout=5,
        )
        return res.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def load_config_safe() -> tuple[dict[str, Any], str | None]:
    """安全加载配置，若 config.local.json 存在语法错误则回退默认配置并返回可读错误信息。"""
    try:
        return load_config(), None
    except Exception as exc:
        fallback: dict[str, Any] = {}
        try:
            if DEFAULT_CONFIG_PATH.exists():
                fallback = _load_json_dict(DEFAULT_CONFIG_PATH)
        except Exception:
            fallback = {}
        return fallback, str(exc)


def acquire_named_mutex(mutex_name: str) -> int | None:
    """获取 Windows 命名互斥量（已存在则返回 None，非 Windows 返回 1）。"""
    if os.name != "nt":
        return 1
    import ctypes

    ERROR_ALREADY_EXISTS = 183
    handle = ctypes.windll.kernel32.CreateMutexW(None, False, mutex_name)
    if not handle:
        return 1
    if ctypes.windll.kernel32.GetLastError() == ERROR_ALREADY_EXISTS:
        ctypes.windll.kernel32.CloseHandle(handle)
        return None
    return int(handle)


def release_named_mutex(handle: int | None) -> None:
    """释放 Windows 命名互斥量句柄。"""
    if os.name == "nt" and handle is not None and handle > 1:
        import ctypes

        ctypes.windll.kernel32.CloseHandle(handle)


def write_watcher_pid(
    key: str,
    pid: int | None = None,
    *,
    pid_file: Path | None = None,
) -> None:
    """将后台守护进程 PID 原子写入共享元数据文件，供主面板与 AHK 互通状态。"""
    target = pid_file or WATCHER_PID_FILES.get(key)
    if target is None:
        raise ValueError(f"未知守护类型: {key}")
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps({"key": key, "pid": int(pid or os.getpid())}, ensure_ascii=False)
    target.write_text(payload, encoding="utf-8")


def clear_watcher_pid(
    key: str,
    pid: int | None = None,
    *,
    pid_file: Path | None = None,
) -> None:
    """清理指定守护进程的 PID 文件（传入 pid 时仅当文件 PID 匹配才清理）。"""
    target = pid_file or WATCHER_PID_FILES.get(key)
    if target is None or not target.exists():
        return
    try:
        if pid is not None:
            meta = json.loads(target.read_text(encoding="utf-8-sig"))
            if int(meta.get("pid", 0)) != int(pid):
                return
        target.unlink(missing_ok=True)
    except (json.JSONDecodeError, OSError, ValueError, TypeError):
        target.unlink(missing_ok=True)


def read_watcher_status(
    key: str,
    *,
    pid_file: Path | None = None,
) -> tuple[bool, int | None]:
    """读取并核验后台守护进程是否存活，已退出则自动清理过期元数据文件。"""
    target = pid_file or WATCHER_PID_FILES.get(key)
    if target is None or not target.exists():
        return False, None
    try:
        meta = json.loads(target.read_text(encoding="utf-8-sig"))
        pid = int(meta.get("pid", 0))
        if _is_pid_running(pid):
            return True, pid
    except (json.JSONDecodeError, OSError, ValueError, TypeError):
        pass
    try:
        target.unlink(missing_ok=True)
    except OSError:
        pass
    return False, None


def stop_watcher_by_pid(
    key: str,
    *,
    pid_file: Path | None = None,
    runtime_file: Path | None = None,
) -> bool:
    """通过共享 PID 文件（必要时兜底运行时元数据）安全终止后台守护进程。"""
    active, pid = read_watcher_status(key, pid_file=pid_file)
    if (not active or pid is None) and key == "air_mouse":
        rt_meta = read_air_mouse_runtime(runtime_file=runtime_file)
        if rt_meta is not None:
            pid = int(rt_meta["pid"])
            active = True
    if not active or pid is None:
        return False
    if os.name == "nt":
        import ctypes

        PROCESS_TERMINATE = 0x0001
        SYNCHRONIZE = 0x00100000
        handle = ctypes.windll.kernel32.OpenProcess(
            PROCESS_TERMINATE | SYNCHRONIZE, False, pid
        )
        if not handle:
            return False
        try:
            ctypes.windll.kernel32.TerminateProcess(handle, 1)
            ctypes.windll.kernel32.WaitForSingleObject(handle, 1500)
        finally:
            ctypes.windll.kernel32.CloseHandle(handle)
    else:
        import signal

        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            return False
    clear_watcher_pid(key, pid=pid, pid_file=pid_file)
    if key == "air_mouse":
        rt_target = runtime_file or AIR_MOUSE_RUNTIME_FILE
        if rt_target.is_file():
            try:
                rt_data = json.loads(rt_target.read_text(encoding="utf-8-sig"))
                if int(rt_data.get("pid", 0)) == int(pid) or not _is_pid_running(int(rt_data.get("pid", 0))):
                    rt_target.unlink(missing_ok=True)
            except (json.JSONDecodeError, OSError, ValueError, TypeError):
                rt_target.unlink(missing_ok=True)
    return True


def read_ahk_running() -> bool:
    """在 Windows 上快速枚举窗口判断 ConvenientSuite.ahk 是否正在后台运行。"""
    if os.name != "nt":
        return False
    try:
        import ctypes

        user32 = ctypes.windll.user32
        found = {"ok": False}
        WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

        def _cb(hwnd: int, _lparam: int) -> bool:
            cls_buf = ctypes.create_unicode_buffer(64)
            user32.GetClassNameW(hwnd, cls_buf, 64)
            if "AutoHotkey" in cls_buf.value:
                title_buf = ctypes.create_unicode_buffer(256)
                user32.GetWindowTextW(hwnd, title_buf, 256)
                if "ConvenientSuite.ahk" in title_buf.value:
                    found["ok"] = True
                    return False
            return True

        user32.EnumWindows(WNDENUMPROC(_cb), 0)
        return found["ok"]
    except Exception:
        return False


def collect_environment_status() -> EnvironmentStatus:
    """采集工具箱各组件实时运行状态。"""
    import screenshot_optimizer

    cfg, _cfg_err = load_config_safe()
    proxy_enabled, proxy_server = read_proxy_status()
    focus_meta = read_focus_metadata()
    focus_active = focus_meta is not None
    focus_pid = int(focus_meta["pid"]) if focus_meta is not None else None
    try:
        focus_minutes = int(focus_meta.get("minutes", 0)) if focus_meta is not None else 0
    except (ValueError, TypeError):
        focus_minutes = 0
    try:
        focus_end_epoch = int(focus_meta.get("end_epoch", 0)) if focus_meta is not None else 0
    except (ValueError, TypeError):
        focus_end_epoch = 0
    ss_dir = screenshot_optimizer.resolve_screenshots_dir(cfg)
    _, clip_watcher_pid = read_watcher_status("clipboard")
    _, ss_watcher_pid = read_watcher_status("screenshot")
    _, am_watcher_pid = read_watcher_status("air_mouse")

    return EnvironmentStatus(
        python_version=f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}",
        ahk_exe=find_ahk_executable(),
        proxy_enabled=proxy_enabled,
        proxy_server=proxy_server or str(cfg.get("proxy", {}).get("server", "127.0.0.1:7890")),
        focus_active=focus_active,
        focus_pid=focus_pid,
        context_menu_installed=read_context_menu_installed(),
        downloads_task_registered=read_downloads_task_registered(),
        local_config_exists=LOCAL_CONFIG_PATH.exists(),
        screenshots_dir=str(ss_dir),
        focus_minutes=focus_minutes,
        focus_end_epoch=focus_end_epoch,
        ahk_running=read_ahk_running(),
        clipboard_watcher_pid=clip_watcher_pid,
        screenshot_watcher_pid=ss_watcher_pid,
        air_mouse_watcher_pid=am_watcher_pid,
    )


def read_air_mouse_runtime(
    *,
    runtime_file: Path | None = None,
) -> dict[str, Any] | None:
    """读取手机空中飞鼠运行时连接元数据，并核验所属进程仍然存活。"""
    target = runtime_file or AIR_MOUSE_RUNTIME_FILE
    if not target.is_file():
        return None
    try:
        meta = json.loads(target.read_text(encoding="utf-8-sig"))
        if not isinstance(meta, dict):
            return None
        pid = int(meta.get("pid", 0))
        if _is_pid_running(pid):
            return meta
    except (json.JSONDecodeError, OSError, ValueError, TypeError):
        return None
    return None


def validate_port(raw_port: str | int) -> int:
    """严格校验输入端口号为 1-65535 整数。"""
    text = str(raw_port).strip()
    if not text.isdigit():
        raise ValueError(f"端口号必须为纯数字: {raw_port}")
    port = int(text)
    if not (1 <= port <= 65535):
        raise ValueError(f"端口号超出有效范围 (1-65535): {port}")
    return port


def get_python_windowless_exe() -> str:
    """优先获取 pythonw.exe，无则回退为当前 Python 解释器。"""
    cur = Path(sys.executable)
    if cur.name.lower() == "python.exe":
        pyw = cur.with_name("pythonw.exe")
        if pyw.is_file():
            return str(pyw)
    return str(cur)


def build_ps_command(script_rel_path: str, extra_args: list[str] | None = None) -> list[str]:
    """构建安全无注入风险的 PowerShell 5.1 参数列表命令。"""
    script_path = (POWERSHELL_DIR / script_rel_path) if not script_rel_path.endswith("setup.ps1") else (ROOT_DIR / "setup.ps1")
    if not script_path.is_file():
        raise FileNotFoundError(f"找不到脚本文件: {script_path}")
    cmd = [
        "powershell.exe",
        "-NoProfile",
        "-ExecutionPolicy",
        "Bypass",
        "-WindowStyle",
        "Hidden",
        "-File",
        str(script_path),
    ]
    if extra_args:
        cmd.extend(extra_args)
    return cmd


def _decode_process_bytes(raw: bytes | None) -> str:
    """智能解码子进程字节输出，兼容 UTF-8 与简体中文 Windows GBK (CP936)。"""
    if not raw:
        return ""
    for enc in ("utf-8", "gbk"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def run_command_capture(cmd: list[str], timeout: int = 45) -> tuple[int, str]:
    """无黑框安全执行子进程（禁止 shell=True）并合并输出文本。"""
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    proc = subprocess.run(
        cmd,
        cwd=str(ROOT_DIR),
        capture_output=True,
        env=env,
        creationflags=CREATE_NO_WINDOW,
        timeout=timeout,
    )
    stdout_text = _decode_process_bytes(proc.stdout).strip()
    stderr_text = _decode_process_bytes(proc.stderr).strip()
    combined = "\n".join(part for part in (stdout_text, stderr_text) if part)
    return proc.returncode, combined


def run_command_interruptible(
    cmd: list[str],
    on_started: Any | None = None,
    timeout: int = 120,
) -> tuple[int, str, bool]:
    """可中断地无黑框执行子进程，返回 (退出码, 输出文本, 是否被中止)。"""
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    proc = subprocess.Popen(
        cmd,
        cwd=str(ROOT_DIR),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
        creationflags=CREATE_NO_WINDOW,
    )
    if on_started is not None:
        on_started(proc)
    try:
        raw_out, raw_err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        raw_out, raw_err = proc.communicate()
        out_text = _decode_process_bytes(raw_out).strip()
        err_text = _decode_process_bytes(raw_err).strip()
        msg = "\n".join(p for p in (out_text, err_text, f"命令执行超时（>{timeout}s）") if p)
        return -1, msg, True

    out_text = _decode_process_bytes(raw_out).strip()
    err_text = _decode_process_bytes(raw_err).strip()
    combined = "\n".join(part for part in (out_text, err_text) if part)
    aborted = proc.returncode != 0 and getattr(proc, "_aborted_by_user", False)
    return proc.returncode, combined, aborted


def start_background_python(script_name: str, args: list[str]) -> subprocess.Popen[Any]:
    """无控制台窗口后台启动 Python 守护或独立工具脚本。"""
    script_path = PYTHON_DIR / script_name
    if not script_path.is_file():
        raise FileNotFoundError(f"找不到 Python 脚本: {script_path}")
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    return subprocess.Popen(
        [sys.executable, "-u", str(script_path), *args],
        cwd=str(ROOT_DIR),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        creationflags=CREATE_NO_WINDOW,
    )
