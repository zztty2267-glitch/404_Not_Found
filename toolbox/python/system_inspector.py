"""系统资源体检仪 & 磁盘大文件与缓存目录安全透视模块。"""

from __future__ import annotations

import os
from pathlib import Path
import time
from typing import Any

import psutil

from common_config import ROOT_DIR


# 常见高占用研发缓存目录（支持整目录汇总扫描并提示可安全重建）
CACHE_DIR_NAMES = {
    "node_modules",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    "dist",
    "build",
    "target",
    ".gradle",
    ".venv",
}

_PROTECTED_NAMES = {"windows", "program files", "program files (x86)", "programdata", "users", "system volume information"}


def is_protected_delete_path(path: str | Path) -> tuple[bool, str]:
    """安全护栏：拦截盘符根目录、Windows 系统目录、Users 根目录及工具仓库自身。"""
    try:
        resolved = Path(path).resolve()
    except Exception as exc:
        return True, f"路径解析失败，拒绝操作: {exc}"

    raw_str = str(resolved)
    # 1. 盘符根目录 (C:\, D:\) 或 Unix 根目录
    if resolved == resolved.parent or len(raw_str) <= 3:
        return True, f"安全护栏拦截：禁止清理磁盘根目录 ({resolved})"

    # 2. 工具箱仓库自身及其子目录不允许在此误清
    repo_root = ROOT_DIR.resolve()
    if resolved == repo_root or repo_root in resolved.parents:
        return True, f"安全护栏拦截：禁止清理 ConvenientBox 工具目录 ({resolved})"

    # 3. 系统与用户顶级关键目录防护
    parts = [p.rstrip("\\/").lower() for p in resolved.parts if p.rstrip("\\/")]
    # 检查 Windows 驱动器下第 1 级系统目录或第 2 级用户目录
    if len(parts) >= 2:
        top = parts[1]
        if top in _PROTECTED_NAMES and len(parts) <= 2:
            return True, f"安全护栏拦截：禁止清理系统关键根目录 ({resolved})"
        if top == "windows" or (top in {"program files", "program files (x86)"} and len(parts) <= 3):
            return True, f"安全护栏拦截：受保护的系统软件目录 ({resolved})"
        if top == "users" and len(parts) <= 3:
            return True, f"安全护栏拦截：禁止直接删除整个用户主目录 ({resolved})"

    return False, ""


def move_to_recycle_bin(path: str | Path) -> tuple[bool, str]:
    """经安全护栏校验后，调用 Windows Shell API 将文件或目录安全移入回收站（绝不永久删除）。"""
    target = Path(path)
    blocked, reason = is_protected_delete_path(target)
    if blocked:
        return False, reason
    if not target.exists():
        return False, f"目标已不存在: {target}"
    if os.name != "nt":
        return False, "当前仅支持 Windows 回收站清理接口"

    try:
        import ctypes
        from ctypes import wintypes

        class SHFILEOPSTRUCTW(ctypes.Structure):
            _fields_ = [
                ("hwnd", wintypes.HWND),
                ("wFunc", ctypes.c_uint),
                ("pFrom", wintypes.LPCWSTR),
                ("pTo", wintypes.LPCWSTR),
                ("fFlags", ctypes.c_uint16),
                ("fAnyOperationsAborted", wintypes.BOOL),
                ("hNameMappings", ctypes.c_void_p),
                ("lpszProgressTitle", wintypes.LPCWSTR),
            ]

        FO_DELETE = 3
        FOF_SILENT = 0x0004
        FOF_NOCONFIRMATION = 0x0010
        FOF_ALLOWUNDO = 0x0040
        FOF_NOERRORUI = 0x0400

        op = SHFILEOPSTRUCTW()
        op.hwnd = None
        op.wFunc = FO_DELETE
        # Windows Shell 要求以双 '\0' 结尾
        op.pFrom = str(target.resolve()) + "\0\0"
        op.pTo = None
        op.fFlags = FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT | FOF_NOERRORUI

        rc = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
        if rc != 0 or op.fAnyOperationsAborted:
            return False, f"移入回收站失败（系统返回码 {rc}）"
        return True, f"已安全移入回收站: {target.name}"
    except Exception as exc:
        return False, f"移入回收站异常: {exc}"


def collect_system_metrics(
    prev_net: tuple[float, int, int] | None = None,
) -> tuple[dict[str, Any], tuple[float, int, int]]:
    """轻量采集 CPU、内存、实时网络吞吐、本机磁盘空间与 Top 6 内存进程。"""
    cpu_pct = round(psutil.cpu_percent(interval=None), 1)
    vm = psutil.virtual_memory()
    mem_used_gb = round(vm.used / (1024**3), 1)
    mem_total_gb = round(vm.total / (1024**3), 1)
    mem_pct = round(vm.percent, 1)

    now = time.monotonic()
    io = psutil.net_io_counters()
    rx_bps = 0.0
    tx_bps = 0.0
    if prev_net is not None:
        dt = max(0.2, now - prev_net[0])
        rx_bps = max(0.0, (io.bytes_recv - prev_net[1]) / dt)
        tx_bps = max(0.0, (io.bytes_sent - prev_net[2]) / dt)
    next_net = (now, io.bytes_recv, io.bytes_sent)

    disks: list[dict[str, Any]] = []
    for part in psutil.disk_partitions(all=False):
        if os.name == "nt" and "cdrom" in part.opts.lower():
            continue
        try:
            usage = psutil.disk_usage(part.mountpoint)
            disks.append(
                {
                    "mount": part.mountpoint.rstrip("\\"),
                    "used_gb": round(usage.used / (1024**3), 1),
                    "total_gb": round(usage.total / (1024**3), 1),
                    "free_gb": round(usage.free / (1024**3), 1),
                    "percent": round(usage.percent, 1),
                }
            )
        except OSError:
            continue

    top_procs: list[dict[str, Any]] = []
    for p in psutil.process_iter(["pid", "name", "memory_info"]):
        try:
            info = p.info
            mi = info.get("memory_info")
            if not mi:
                continue
            rss_mb = mi.rss / (1024**2)
            if rss_mb < 20:
                continue
            top_procs.append(
                {
                    "pid": int(info["pid"]),
                    "name": str(info.get("name") or "unknown"),
                    "mem_mb": round(rss_mb, 1),
                }
            )
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    top_procs.sort(key=lambda x: x["mem_mb"], reverse=True)

    metrics = {
        "cpu_pct": cpu_pct,
        "mem_pct": mem_pct,
        "mem_used_gb": mem_used_gb,
        "mem_total_gb": mem_total_gb,
        "net_rx_kbps": round(rx_bps / 1024.0, 1),
        "net_tx_kbps": round(tx_bps / 1024.0, 1),
        "disks": disks[:4],
        "top_procs": top_procs[:6],
    }
    return metrics, next_net


def _calc_dir_size(root: Path, *, max_entries: int = 8000) -> int:
    """安全估算缓存目录字节数（限制遍历上限防超大工程拖慢，跳过软链接）。"""
    total = 0
    seen = 0
    stack = [root]
    while stack:
        cur = stack.pop()
        try:
            with os.scandir(cur) as it:
                for entry in it:
                    seen += 1
                    if seen > max_entries:
                        return total
                    try:
                        if entry.is_symlink():
                            continue
                        if entry.is_file(follow_symlinks=False):
                            total += entry.stat(follow_symlinks=False).st_size
                        elif entry.is_dir(follow_symlinks=False):
                            stack.append(Path(entry.path))
                    except OSError:
                        continue
        except OSError:
            continue
    return total


def scan_large_items(
    target_dir: str | Path,
    *,
    top_n: int = 20,
    min_mb: float = 10.0,
) -> dict[str, Any]:
    """扫描指定目录下的大文件与典型高占缓存目录，防符号链接死循环。"""
    root = Path(os.path.expandvars(str(target_dir))).expanduser()
    if not root.exists() or not root.is_dir():
        return {"ok": False, "error": f"目录不存在: {target_dir}", "items": [], "scanned_files": 0, "total_mb": 0.0}

    min_bytes = max(1, int(float(min_mb) * 1024 * 1024))
    findings: list[dict[str, Any]] = []
    scanned_files = 0
    total_scanned_bytes = 0
    stack = [root]

    while stack:
        cur = stack.pop()
        try:
            with os.scandir(cur) as it:
                for entry in it:
                    try:
                        if entry.is_symlink():
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            if entry.name in CACHE_DIR_NAMES:
                                dir_bytes = _calc_dir_size(Path(entry.path))
                                if dir_bytes >= min_bytes:
                                    findings.append(
                                        {
                                            "name": entry.name,
                                            "path": entry.path,
                                            "kind": "cache_dir",
                                            "size_bytes": dir_bytes,
                                            "size_mb": round(dir_bytes / (1024**2), 1),
                                        }
                                    )
                                continue
                            stack.append(Path(entry.path))
                        elif entry.is_file(follow_symlinks=False):
                            scanned_files += 1
                            st = entry.stat(follow_symlinks=False)
                            total_scanned_bytes += st.st_size
                            if st.st_size >= min_bytes:
                                findings.append(
                                    {
                                        "name": entry.name,
                                        "path": entry.path,
                                        "kind": "file",
                                        "size_bytes": st.st_size,
                                        "size_mb": round(st.st_size / (1024**2), 1),
                                    }
                                )
                    except OSError:
                        continue
        except OSError:
            continue

    findings.sort(key=lambda x: x["size_bytes"], reverse=True)
    return {
        "ok": True,
        "error": "",
        "root": str(root),
        "scanned_files": scanned_files,
        "total_mb": round(total_scanned_bytes / (1024**2), 1),
        "items": findings[: max(5, int(top_n))],
    }
