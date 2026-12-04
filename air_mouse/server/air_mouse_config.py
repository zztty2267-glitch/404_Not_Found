"""空中飞鼠独立配置加载、PID 进程校验与运行时状态管理模块（零外部依赖）。"""

from __future__ import annotations

import copy
import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import threading
import time
from typing import Any

from air_mouse_tls import restrict_file_permissions


AIR_MOUSE_ROOT = Path(__file__).resolve().parent.parent
LOGS_DIR = AIR_MOUSE_ROOT / "logs"
DEFAULT_CERT_DIR = LOGS_DIR / "certs"
RUNTIME_META_FILE = LOGS_DIR / "air_mouse_runtime.json"
PID_FILE = LOGS_DIR / "air_mouse_pid.json"
DEFAULT_CONFIG_PATH = AIR_MOUSE_ROOT / "config.json"
LOCAL_CONFIG_PATH = AIR_MOUSE_ROOT / "config.local.json"


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """递归深度合并两个配置字典。"""
    result = copy.deepcopy(base)
    for key, value in override.items():
        if key in result and isinstance(result[key], dict) and isinstance(value, dict):
            result[key] = _deep_merge(result[key], value)
        else:
            result[key] = copy.deepcopy(value)
    return result


def _load_json_dict(path: Path) -> dict[str, Any]:
    raw = path.read_text(encoding="utf-8-sig")
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError(f"配置文件顶层必须是 JSON 对象 ({path})")
    return data


def _unwrap_air_mouse_section(raw: dict[str, Any]) -> dict[str, Any]:
    nested = raw.get("air_mouse")
    if isinstance(nested, dict):
        return nested
    return raw


def load_air_mouse_config(
    default_path: Path = DEFAULT_CONFIG_PATH,
    local_path: Path = LOCAL_CONFIG_PATH,
) -> dict[str, Any]:
    """加载空中飞鼠默认配置与本地覆盖配置，兼顾扁平字典或带 air_mouse 节结构。"""
    base: dict[str, Any] = {}
    if default_path.exists():
        base = _unwrap_air_mouse_section(_load_json_dict(default_path))
    if local_path.exists():
        local_cfg = _unwrap_air_mouse_section(_load_json_dict(local_path))
        base = _deep_merge(base, local_cfg)
    return base


def stop_event_name_for_pid(pid: int) -> str:
    """生成用于通知指定飞鼠服务进程优雅停机的 Windows Named Event 名称。"""
    return f"Local\\ConvenientBox_AirMouse_Stop_{int(pid)}"


def _win32_kernel32():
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
    k32.CreateEventW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
    k32.CreateEventW.restype = wintypes.HANDLE
    k32.OpenEventW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
    k32.OpenEventW.restype = wintypes.HANDLE
    k32.SetEvent.argtypes = [wintypes.HANDLE]
    k32.SetEvent.restype = wintypes.BOOL
    return k32


def get_process_create_time(pid: int | None) -> int | None:
    """获取指定进程的 Win32 创建时间戳 (FILETIME u64)，失败或非 Windows 返回 None。"""
    if os.name != "nt" or pid is None or int(pid) <= 0:
        return None
    k32 = _win32_kernel32()
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    handle = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not handle:
        return None
    try:
        ct = wintypes.FILETIME()
        et = wintypes.FILETIME()
        kt = wintypes.FILETIME()
        ut = wintypes.FILETIME()
        if not k32.GetProcessTimes(handle, ctypes.byref(ct), ctypes.byref(et), ctypes.byref(kt), ctypes.byref(ut)):
            return None
        return (int(ct.dwHighDateTime) << 32) | int(ct.dwLowDateTime)
    finally:
        k32.CloseHandle(handle)


def atomic_write_json(
    target: Path,
    payload: Any,
    *,
    indent: int | None = None,
    restrict_acl: bool = False,
) -> Path:
    """使用 PID+线程唯一临时文件名原子写入 JSON（含失败清理与可选用户 ACL 收敛）。"""
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f"{target.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    text = json.dumps(payload, ensure_ascii=False, indent=indent)
    try:
        tmp.write_text(text, encoding="utf-8")
        if restrict_acl:
            restrict_file_permissions(tmp)
        for attempt in range(5):
            try:
                tmp.replace(target)
                break
            except PermissionError:
                if attempt >= 4:
                    raise
                time.sleep(0.02)
        if restrict_acl:
            restrict_file_permissions(target)
        return target
    finally:
        try:
            if tmp.exists():
                tmp.unlink(missing_ok=True)
        except OSError:
            pass


def is_pid_running(pid: int | None, expected_create_time: int | None = None) -> bool:
    """精确检测指定 PID 的进程是否仍在运行，并可选核验创建时间防止 PID 复用误判。"""
    if pid is None or pid <= 0:
        return False
    if os.name == "nt":
        k32 = _win32_kernel32()
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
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
                ct = wintypes.FILETIME()
                et = wintypes.FILETIME()
                kt = wintypes.FILETIME()
                ut = wintypes.FILETIME()
                if k32.GetProcessTimes(handle, ctypes.byref(ct), ctypes.byref(et), ctypes.byref(kt), ctypes.byref(ut)):
                    actual_ct = (int(ct.dwHighDateTime) << 32) | int(ct.dwLowDateTime)
                    if actual_ct != int(expected_create_time):
                        return False
            return True
        finally:
            k32.CloseHandle(handle)
    try:
        os.kill(int(pid), 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def write_pid_file(pid: int, *, pid_file: Path | None = None) -> Path:
    """原子写入服务端进程 PID 与创建时间指纹文件。"""
    target = pid_file or PID_FILE
    payload: dict[str, Any] = {"pid": int(pid)}
    ct = get_process_create_time(pid)
    if ct is not None:
        payload["create_time"] = ct
    return atomic_write_json(target, payload)


def _extract_expected_create_time(meta: dict[str, Any]) -> int | None:
    raw = meta.get("create_time")
    if raw is None:
        return None
    try:
        val = int(raw)
        return val if val > 0 else None
    except (ValueError, TypeError):
        return None


def _clear_json_if_owned(target: Path, owner_pid: int | None) -> None:
    """按 PID 归属保护安全清理状态文件，绝不误删其他仍存活实例的元数据。"""
    if not target.exists():
        return
    if owner_pid is not None:
        try:
            meta = json.loads(target.read_text(encoding="utf-8-sig"))
            file_pid = int(meta.get("pid", 0))
            ct = _extract_expected_create_time(meta)
            if file_pid != int(owner_pid) and is_pid_running(file_pid, expected_create_time=ct):
                return
        except (json.JSONDecodeError, OSError, ValueError, TypeError):
            pass
    try:
        target.unlink(missing_ok=True)
    except OSError:
        pass


def clear_pid_file(pid: int | None = None, *, pid_file: Path | None = None) -> None:
    """清理 PID 记录文件（若指定 pid 则仅当文件记录匹配或所属进程已失效时删除）。"""
    _clear_json_if_owned(pid_file or PID_FILE, pid)


def clear_runtime_file(pid: int | None = None, *, runtime_file: Path | None = None) -> None:
    """清理运行时元数据文件（若指定 pid 则仅当文件记录匹配或所属进程已失效时删除）。"""
    _clear_json_if_owned(runtime_file or RUNTIME_META_FILE, pid)


def read_runtime_metadata(*, runtime_file: Path | None = None) -> dict[str, Any] | None:
    """读取空中飞鼠运行时元数据，并核验所属进程仍然存活。"""
    target = runtime_file or RUNTIME_META_FILE
    if not target.is_file():
        return None
    try:
        meta = json.loads(target.read_text(encoding="utf-8-sig"))
        if not isinstance(meta, dict):
            return None
        pid = int(meta.get("pid", 0))
        ct = _extract_expected_create_time(meta)
        if is_pid_running(pid, expected_create_time=ct):
            return meta
    except (json.JSONDecodeError, OSError, ValueError, TypeError):
        return None
    return None


def read_service_status(
    *,
    pid_file: Path | None = None,
    runtime_file: Path | None = None,
) -> tuple[bool, int | None]:
    """核验空中飞鼠服务是否存活；若 PID 文件失效则回退读取 runtime 文件。"""
    target = pid_file or PID_FILE
    if target.exists():
        try:
            meta = json.loads(target.read_text(encoding="utf-8-sig"))
            pid = int(meta.get("pid", 0))
            ct = _extract_expected_create_time(meta)
            if is_pid_running(pid, expected_create_time=ct):
                return True, pid
        except (json.JSONDecodeError, OSError, ValueError, TypeError):
            pass
        try:
            target.unlink(missing_ok=True)
        except OSError:
            pass

    rt_meta = read_runtime_metadata(runtime_file=runtime_file)
    if rt_meta is not None:
        return True, int(rt_meta["pid"])
    return False, None


def stop_service_by_pid(
    *,
    pid_file: Path | None = None,
    runtime_file: Path | None = None,
) -> bool:
    """优先触发 Named Event 优雅停机，超时后再兜底终止进程并清理元数据。"""
    active, pid = read_service_status(pid_file=pid_file, runtime_file=runtime_file)
    if not active or pid is None:
        return False

    expected_ct: int | None = None
    for candidate in (pid_file or PID_FILE, runtime_file or RUNTIME_META_FILE):
        if candidate.is_file():
            try:
                raw_meta = json.loads(candidate.read_text(encoding="utf-8-sig"))
                if isinstance(raw_meta, dict) and int(raw_meta.get("pid", 0)) == pid:
                    expected_ct = _extract_expected_create_time(raw_meta)
                    if expected_ct is not None:
                        break
            except (json.JSONDecodeError, OSError, ValueError, TypeError):
                pass

    if os.name == "nt":
        k32 = _win32_kernel32()
        EVENT_MODIFY_STATE = 0x0002
        SYNCHRONIZE = 0x00100000
        PROCESS_TERMINATE = 0x0001
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

        # 1. 优先通过 Named Event 请求服务端自行走完 service.stop() 释键清理
        ev_handle = k32.OpenEventW(EVENT_MODIFY_STATE, False, stop_event_name_for_pid(pid))
        if ev_handle:
            try:
                k32.SetEvent(ev_handle)
            finally:
                k32.CloseHandle(ev_handle)
            grace_deadline = time.monotonic() + 1.5
            while time.monotonic() < grace_deadline and is_pid_running(pid, expected_create_time=expected_ct):
                time.sleep(0.05)

        # 2. 若仍未退出，再校验创建时间后降级强杀
        if is_pid_running(pid, expected_create_time=expected_ct):
            handle = k32.OpenProcess(
                PROCESS_TERMINATE | SYNCHRONIZE | PROCESS_QUERY_LIMITED_INFORMATION,
                False,
                pid,
            )
            if handle:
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
        deadline = time.monotonic() + 1.5
        while time.monotonic() < deadline and is_pid_running(pid, expected_create_time=expected_ct):
            time.sleep(0.05)

    clear_pid_file(pid=pid, pid_file=pid_file)
    clear_runtime_file(pid=pid, runtime_file=runtime_file)
    return True
