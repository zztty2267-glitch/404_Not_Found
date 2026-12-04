"""空中飞鼠独立配置加载、PID 进程校验与运行时状态管理模块（零外部依赖）。"""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path
from typing import Any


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


def is_pid_running(pid: int | None) -> bool:
    """精确检测指定 PID 的进程是否仍在运行。"""
    if pid is None or pid <= 0:
        return False
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        k32 = ctypes.windll.kernel32
        handle = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not handle:
            return ctypes.get_last_error() == 5
        try:
            exit_code = wintypes.DWORD()
            if not k32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return False
            return exit_code.value == STILL_ACTIVE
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
    """原子写入服务端进程 PID 记录文件。"""
    target = pid_file or PID_FILE
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".json.tmp")
    tmp.write_text(json.dumps({"pid": int(pid)}, ensure_ascii=False), encoding="utf-8")
    tmp.replace(target)
    return target


def clear_pid_file(pid: int | None = None, *, pid_file: Path | None = None) -> None:
    """清理 PID 记录文件（若指定 pid 则仅当文件记录匹配或进程已失效时删除）。"""
    target = pid_file or PID_FILE
    if not target.exists():
        return
    if pid is not None:
        try:
            meta = json.loads(target.read_text(encoding="utf-8-sig"))
            file_pid = int(meta.get("pid", 0))
            if file_pid != int(pid) and is_pid_running(file_pid):
                return
        except (json.JSONDecodeError, OSError, ValueError, TypeError):
            pass
    try:
        target.unlink(missing_ok=True)
    except OSError:
        pass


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
        if is_pid_running(pid):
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
            if is_pid_running(pid):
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
    """安全终止正在运行的空中飞鼠服务并清理 PID 与元数据文件。"""
    active, pid = read_service_status(pid_file=pid_file, runtime_file=runtime_file)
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

    clear_pid_file(pid=pid, pid_file=pid_file)
    rt_target = runtime_file or RUNTIME_META_FILE
    if rt_target.is_file():
        try:
            rt_data = json.loads(rt_target.read_text(encoding="utf-8-sig"))
            if int(rt_data.get("pid", 0)) == int(pid) or not is_pid_running(int(rt_data.get("pid", 0))):
                rt_target.unlink(missing_ok=True)
        except (json.JSONDecodeError, OSError, ValueError, TypeError):
            rt_target.unlink(missing_ok=True)
    return True
