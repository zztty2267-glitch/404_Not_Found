"""ConvenientBox 工具箱核心聚合后端：状态检测、安全子进程调度与依赖校验。"""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
from typing import Any

from common_config import (
    DEFAULT_CONFIG_PATH,
    LOCAL_CONFIG_PATH,
    ROOT_DIR,
    _load_json_dict,
    atomic_write_text,
    expand_path,
    load_config,
)


PYTHON_DIR = ROOT_DIR / "python"
POWERSHELL_DIR = ROOT_DIR / "powershell"
AHK_DIR = ROOT_DIR / "ahk"
LOGS_DIR = ROOT_DIR / "logs"

CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

WATCHER_PID_FILES: dict[str, Path] = {
    "clipboard": LOGS_DIR / "watcher_clipboard.json",
    "screenshot": LOGS_DIR / "watcher_screenshot.json",
}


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


def utf8_subprocess_env() -> dict[str, str]:
    """构建强制子进程使用 UTF-8 编码的标准环境变量副本。"""
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    return env


def _win32_kernel32():
    import ctypes
    from ctypes import wintypes

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    k32.GetExitCodeProcess.restype = wintypes.BOOL
    k32.GetProcessTimes.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(wintypes.FILETIME),
        ctypes.POINTER(wintypes.FILETIME),
        ctypes.POINTER(wintypes.FILETIME),
        ctypes.POINTER(wintypes.FILETIME),
    ]
    k32.GetProcessTimes.restype = wintypes.BOOL
    k32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    k32.TerminateProcess.restype = wintypes.BOOL
    k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    k32.WaitForSingleObject.restype = wintypes.DWORD
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    k32.CloseHandle.restype = wintypes.BOOL
    k32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
    k32.CreateMutexW.restype = wintypes.HANDLE
    return k32


def get_process_create_time(pid: int | None) -> int | None:
    """获取 Windows 进程创建时间戳 (FILETIME u64)，防 PID 复用误杀。"""
    if os.name != "nt" or pid is None or int(pid) <= 0:
        return None
    import ctypes
    from ctypes import wintypes

    k32 = _win32_kernel32()
    handle = k32.OpenProcess(0x1000, False, int(pid))
    if not handle:
        return None
    try:
        ct, et, kt, ut = wintypes.FILETIME(), wintypes.FILETIME(), wintypes.FILETIME(), wintypes.FILETIME()
        if not k32.GetProcessTimes(handle, ctypes.byref(ct), ctypes.byref(et), ctypes.byref(kt), ctypes.byref(ut)):
            return None
        return (int(ct.dwHighDateTime) << 32) | int(ct.dwLowDateTime)
    finally:
        k32.CloseHandle(handle)


def _is_pid_running(pid: int, expected_create_time: int | None = None) -> bool:
    """检查指定 PID 在当前系统中是否仍存在，并可选核验进程创建时间防 PID 复用误判。"""
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        k32 = _win32_kernel32()
        handle = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not handle:
            return ctypes.get_last_error() == 5 and expected_create_time is None
        try:
            exit_code = wintypes.DWORD()
            if not k32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return False
            if exit_code.value != STILL_ACTIVE:
                return False
            if expected_create_time is not None and int(expected_create_time) > 0:
                ct, et, kt, ut = wintypes.FILETIME(), wintypes.FILETIME(), wintypes.FILETIME(), wintypes.FILETIME()
                if k32.GetProcessTimes(handle, ctypes.byref(ct), ctypes.byref(et), ctypes.byref(kt), ctypes.byref(ut)):
                    actual_ct = (int(ct.dwHighDateTime) << 32) | int(ct.dwLowDateTime)
                    if actual_ct != int(expected_create_time):
                        return False
            return True
        finally:
            k32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def send_to_recycle_bin(path: str | Path) -> bool:
    """使用 Windows Shell API 将文件或目录安全移入回收站（静默无弹窗、兼容长路径前缀）。"""
    target = Path(path)
    if not target.exists():
        return False
    if os.name != "nt":
        return False

    import ctypes
    from ctypes import wintypes

    class SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [
            ("hwnd", wintypes.HWND),
            ("wFunc", wintypes.UINT),
            ("pFrom", wintypes.LPCWSTR),
            ("pTo", wintypes.LPCWSTR),
            ("fFlags", wintypes.WORD),
            ("fAnyOperationsAborted", wintypes.BOOL),
            ("hNameMappings", wintypes.LPVOID),
            ("lpszProgressTitle", wintypes.LPCWSTR),
        ]

    FO_DELETE = 3
    FOF_SILENT = 0x0004
    FOF_NOCONFIRMATION = 0x0010
    FOF_ALLOWUNDO = 0x0040
    FOF_NOERRORUI = 0x0400

    resolved = str(target.resolve())
    if resolved.startswith("\\\\?\\"):
        resolved = resolved[4:]

    op = SHFILEOPSTRUCTW()
    op.hwnd = None
    op.wFunc = FO_DELETE
    op.pFrom = resolved + "\0\0"
    op.pTo = None
    op.fFlags = FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT | FOF_NOERRORUI
    res = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
    return res == 0 and not bool(op.fAnyOperationsAborted)


def read_focus_metadata(pid_file: Path | None = None) -> dict[str, Any] | None:
    """读取后台防休眠守护进程元数据（包含 PID 与启动时间戳）。"""
    target_file = pid_file or (LOGS_DIR / "focus_keepawake.json")
    if not target_file.exists():
        return None
    try:
        meta = json.loads(target_file.read_text(encoding="utf-8-sig"))
        pid = int(meta.get("pid", 0))
        ct = meta.get("create_time")
        expected_ct = int(ct) if ct is not None else None
        if _is_pid_running(pid, expected_create_time=expected_ct):
            return meta
        return None
    except (json.JSONDecodeError, OSError, ValueError, TypeError):
        return None


def read_focus_status(pid_file: Path | None = None) -> tuple[bool, int | None]:
    """读取后台防休眠守护进程是否正在运行（复用 read_focus_metadata）。"""
    meta = read_focus_metadata(pid_file=pid_file)
    if meta is None:
        return False, None
    return True, int(meta["pid"])


def get_default_downloads_dir() -> Path:
    """获取当前用户 Windows「下载」目录真实路径，失败时回退至 ~/Downloads。"""
    if os.name == "nt":
        try:
            import ctypes
            import uuid

            guid = uuid.UUID("{374DE290-123F-4565-9164-39C4925E467B}").bytes_le
            ptr = ctypes.c_void_p()
            hr = ctypes.windll.shell32.SHGetKnownFolderPath(guid, 0, None, ctypes.byref(ptr))
            if hr == 0 and ptr.value:
                try:
                    raw = ctypes.wstring_at(ptr.value)
                    if raw:
                        return Path(raw)
                finally:
                    ctypes.windll.ole32.CoTaskMemFree(ptr)
        except Exception:
            pass
    return Path.home() / "Downloads"


def _normalize_path_key(raw_path: str | Path) -> str:
    """生成跨格式统一的小写归一化路径键，用于多目录去重比对。"""
    expanded = expand_path(raw_path)
    try:
        resolved = expanded.resolve(strict=False)
    except OSError:
        resolved = expanded
    return os.path.normcase(os.path.normpath(str(resolved)))


def is_high_risk_path(raw_path: str | Path) -> tuple[bool, str]:
    """安全护栏：拦截空路径、盘符根目录、系统核心目录、用户总目录及工具箱仓库。"""
    text = str(raw_path or "").strip()
    if not text:
        return True, "请输入有效的文件夹路径"
    try:
        expanded = expand_path(text)
        resolved = expanded.resolve(strict=False)
    except Exception as exc:
        return True, f"路径解析失败: {exc}"

    raw_str = str(resolved)
    if resolved == resolved.parent or len(raw_str) <= 3:
        return True, f"安全护栏拦截：禁止对磁盘根目录执行整理 ({resolved})"

    repo_root = ROOT_DIR.resolve(strict=False)
    if resolved == repo_root or repo_root in resolved.parents:
        return True, f"安全护栏拦截：禁止对 ConvenientBox 工具目录执行整理 ({resolved})"

    key = os.path.normcase(os.path.normpath(raw_str))
    protected_envs = (
        os.environ.get("SystemRoot", ""),
        os.environ.get("ProgramFiles", ""),
        os.environ.get("ProgramFiles(x86)", ""),
        os.environ.get("ProgramData", ""),
        os.environ.get("USERPROFILE", str(Path.home())),
        str(Path(os.environ.get("USERPROFILE", str(Path.home()))).parent),
    )
    protected_keys = {
        os.path.normcase(os.path.normpath(str(Path(p).resolve(strict=False))))
        for p in protected_envs
        if str(p).strip()
    }
    if key in protected_keys:
        return True, f"安全护栏拦截：禁止对系统核心或用户总目录执行整理 ({resolved})"

    sys_root = os.environ.get("SystemRoot", "").strip()
    if sys_root:
        sys_root_path = Path(sys_root).resolve(strict=False)
        if sys_root_path in resolved.parents:
            return True, f"安全护栏拦截：禁止整理 Windows 系统子目录 ({resolved})"

    return False, ""


def resolve_download_dirs(cfg: dict[str, Any]) -> dict[str, Any]:
    """合并解析系统默认下载目录、旧版 target_dir 与多目录 target_dirs 列表。"""
    dl_cfg = cfg.get("downloads", {}) if isinstance(cfg, dict) else {}
    if not isinstance(dl_cfg, dict):
        dl_cfg = {}

    include_default = bool(dl_cfg.get("include_default_downloads", True))
    default_dir = get_default_downloads_dir()
    default_str = str(default_dir)
    default_key = _normalize_path_key(default_dir)

    raw_items: list[str] = []
    legacy_single = str(dl_cfg.get("target_dir") or "").strip()
    if legacy_single:
        raw_items.append(legacy_single)

    extra_list = dl_cfg.get("target_dirs")
    if isinstance(extra_list, list):
        for entry in extra_list:
            if isinstance(entry, dict):
                if entry.get("enabled", True) is False:
                    continue
                path_val = str(entry.get("path") or "").strip()
                if path_val:
                    raw_items.append(path_val)
            else:
                path_val = str(entry or "").strip()
                if path_val:
                    raw_items.append(path_val)

    seen_custom: set[str] = {default_key}
    custom_dirs: list[dict[str, Any]] = []
    for raw in raw_items:
        expanded = expand_path(raw)
        key = _normalize_path_key(expanded)
        if key in seen_custom:
            continue
        seen_custom.add(key)
        resolved = expanded.resolve(strict=False)
        custom_dirs.append(
            {
                "path": str(resolved),
                "name": resolved.name or str(resolved),
                "exists": resolved.is_dir(),
            }
        )

    effective_dirs: list[str] = []
    if include_default:
        effective_dirs.append(default_str)
    for item in custom_dirs:
        effective_dirs.append(item["path"])

    return {
        "includeDefault": include_default,
        "defaultDir": default_str,
        "defaultExists": default_dir.is_dir(),
        "customDirs": custom_dirs,
        "effectiveDirs": effective_dirs,
    }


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
    """将后台守护进程 PID 与创建时间原子写入共享元数据文件，供主面板与 AHK 互通状态。"""
    target = pid_file or WATCHER_PID_FILES.get(key)
    if target is None:
        raise ValueError(f"未知守护类型: {key}")
    target_pid = int(pid or os.getpid())
    info: dict[str, Any] = {"key": key, "pid": target_pid}
    ct = get_process_create_time(target_pid)
    if ct is not None:
        info["create_time"] = ct
    atomic_write_text(target, json.dumps(info, ensure_ascii=False))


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
        ct = meta.get("create_time")
        expected_ct = int(ct) if ct is not None else None
        if _is_pid_running(pid, expected_create_time=expected_ct):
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
) -> bool:
    """通过共享 PID 文件安全终止后台守护进程（带创建时间核验防 PID 复用误杀）。"""
    target = pid_file or WATCHER_PID_FILES.get(key)
    active, pid = read_watcher_status(key, pid_file=target)
    if not active or pid is None:
        return False
    expected_ct: int | None = None
    if target is not None and target.is_file():
        try:
            meta = json.loads(target.read_text(encoding="utf-8-sig"))
            if meta.get("create_time") is not None:
                expected_ct = int(meta["create_time"])
        except Exception:
            pass
    if os.name == "nt":
        if not _is_pid_running(pid, expected_create_time=expected_ct):
            clear_watcher_pid(key, pid=pid, pid_file=target)
            return False
        k32 = _win32_kernel32()
        PROCESS_TERMINATE = 0x0001
        SYNCHRONIZE = 0x00100000
        handle = k32.OpenProcess(PROCESS_TERMINATE | SYNCHRONIZE, False, pid)
        if not handle:
            return False
        try:
            k32.TerminateProcess(handle, 1)
            k32.WaitForSingleObject(handle, 1500)
        finally:
            k32.CloseHandle(handle)
    else:
        import signal

        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            return False
    clear_watcher_pid(key, pid=pid, pid_file=target)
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
    )


def probe_environment(_cfg: dict[str, Any] | None = None) -> EnvironmentStatus:
    """兼容别名：采集当前系统与模块运行状态快照。"""
    return collect_environment_status()


def validate_focus_minutes(raw_minutes: str | int) -> int:
    """校验专注防休眠分钟数（0 表示无限期持续，最大限制 1440 分钟/24小时）。"""
    text = str(raw_minutes).strip()
    if not text.isdigit():
        raise ValueError(f"分钟数必须为非负整数: {raw_minutes}")
    minutes = int(text)
    if not (0 <= minutes <= 1440):
        raise ValueError(f"分钟数超出安全范围 (0-1440): {minutes}")
    return minutes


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
    proc = subprocess.run(
        cmd,
        cwd=str(ROOT_DIR),
        capture_output=True,
        env=utf8_subprocess_env(),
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
    proc = subprocess.Popen(
        cmd,
        cwd=str(ROOT_DIR),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=utf8_subprocess_env(),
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
    aborted = bool(getattr(proc, "_aborted_by_user", False))
    return proc.returncode, combined, aborted


def start_background_python(script_name: str, args: list[str]) -> subprocess.Popen[Any]:
    """无控制台窗口后台启动 Python 守护或独立工具脚本。"""
    script_path = PYTHON_DIR / script_name
    if not script_path.is_file():
        raise FileNotFoundError(f"找不到 Python 脚本: {script_path}")
    return subprocess.Popen(
        [sys.executable, "-u", str(script_path), *args],
        cwd=str(ROOT_DIR),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=utf8_subprocess_env(),
        creationflags=CREATE_NO_WINDOW,
    )
