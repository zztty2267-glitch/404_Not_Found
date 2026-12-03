"""截图自动瘦身与规范重命名工具（支持单次清理、后台监控与 --dry-run）。"""

from __future__ import annotations

import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import shutil
import time
from typing import Any, Iterable

from PIL import Image, ImageFile, ImageOps

from common_config import expand_path, load_config


# 严格禁止加载截断损坏的图片，避免将未写完的截图压坏后清理原图
ImageFile.LOAD_TRUNCATED_IMAGES = False

SUPPORTED_INPUT_EXTS = {".png", ".bmp", ".tif", ".tiff", ".jpg", ".jpeg", ".webp"}
STATE_FILENAME = ".screenshot_optimizer_state.json"


def resolve_screenshots_dir(cfg: dict, override_dir: str | None = None) -> Path:
    """解析截图目录路径：优先命令行参数，其次配置，再次 Windows 默认目录。"""
    if override_dir:
        return expand_path(override_dir)

    ss_cfg = cfg.get("screenshots", {})
    configured = str(ss_cfg.get("target_dir", "")).strip()
    if configured:
        return expand_path(configured)

    if os.name == "nt":
        try:
            import winreg

            key_path = r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders"
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path) as key:
                raw_val, _ = winreg.QueryValueEx(
                    key, "{B7BEDE81-DF94-4682-A7D8-57A52620B86F}"
                )
                if raw_val:
                    return Path(os.path.expandvars(raw_val))
        except OSError:
            pass

    return expand_path("~/Pictures/Screenshots")


def send_to_recycle_bin(path: Path) -> bool:
    """在 Windows 上安全将文件移入回收站。"""
    if os.name != "nt":
        path.unlink(missing_ok=True)
        return True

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

    # 剥离可能出现的 \\?\ 前缀以确保 SHFileOperationW 兼容性
    resolved = str(path.resolve())
    if resolved.startswith("\\\\?\\"):
        resolved = resolved[4:]

    op = SHFILEOPSTRUCTW()
    op.wFunc = FO_DELETE
    op.pFrom = resolved + "\0\0"
    op.fFlags = FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT
    res = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
    return res == 0 and not bool(op.fAnyOperationsAborted)


def _file_fingerprint(path: Path) -> list[int]:
    """返回文件大小与纳秒级修改时间指纹，用于识别同名覆盖后的新截图。"""
    st = path.stat()
    return [int(st.st_size), int(st.st_mtime_ns)]


def load_state(target_dir: Path) -> dict[str, list[int]]:
    """读取已优化文件指纹映射（兼容旧版列表格式）。"""
    state_file = target_dir / STATE_FILENAME
    if not state_file.exists():
        return {}
    try:
        data: Any = json.loads(state_file.read_text(encoding="utf-8"))
        entries = data.get("entries", {})
        if isinstance(entries, dict):
            return {
                str(k): [int(v[0]), int(v[1])]
                for k, v in entries.items()
                if isinstance(v, list) and len(v) == 2
            }
        # 兼容旧版 {"processed": [...]} 结构
        legacy = data.get("processed", [])
        if isinstance(legacy, list):
            return {str(name): [-1, -1] for name in legacy}
        return {}
    except (json.JSONDecodeError, OSError, ValueError):
        return {}


def save_state(target_dir: Path, entries: dict[str, list[int]]) -> None:
    """裁剪已不存在文件的陈旧记录并原子持久化保存状态。"""
    existing_names = {p.name for p in target_dir.iterdir() if p.is_file()}
    pruned = {k: v for k, v in sorted(entries.items()) if k in existing_names}

    state_file = target_dir / STATE_FILENAME
    tmp_file = target_dir / f".{STATE_FILENAME}.{os.getpid()}.tmp"
    payload = {"entries": pruned}
    try:
        tmp_file.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        os.replace(tmp_file, state_file)
    finally:
        if tmp_file.exists():
            tmp_file.unlink(missing_ok=True)


def _unique_path(folder: Path, stem: str, ext: str) -> Path:
    """生成目录内唯一文件路径，防止同名覆盖。"""
    candidate = folder / f"{stem}{ext}"
    if not candidate.exists():
        return candidate
    idx = 1
    while True:
        candidate = folder / f"{stem}_{idx:02d}{ext}"
        if not candidate.exists():
            return candidate
        idx += 1


def _wait_file_stable(src_path: Path, wait_sec: float = 0.25) -> bool:
    """检测文件体积非零且连续两次观察稳定，防止在截图软件写盘中途处理。"""
    try:
        s1 = src_path.stat().st_size
        if s1 <= 0:
            return False
        time.sleep(wait_sec)
        s2 = src_path.stat().st_size
        return s1 == s2 and s2 > 0
    except OSError:
        return False


def _open_image_with_retry(src_path: Path, retries: int = 3) -> Image.Image:
    """等待写入完成后严格校验并打开图片。"""
    last_err: Exception | None = None
    for attempt in range(retries):
        try:
            with Image.open(src_path) as img:
                img.load()
                return ImageOps.exif_transpose(img).copy()
        except Exception as exc:
            last_err = exc
            if attempt < retries - 1:
                time.sleep(0.35)
    assert last_err is not None
    raise last_err


def _sanitize_stem(stem: str) -> str:
    """清理命名模式可能产生的路径分隔符或非法文件名字符，防止路径逃逸。"""
    sanitized = stem.replace("/", "_").replace("\\", "_")
    for ch in '<>:"|?*':
        sanitized = sanitized.replace(ch, "_")
    return sanitized.strip(". ") or datetime.now().strftime("%Y%m%d_%H%M%S")


def optimize_single_image(
    src_path: Path,
    *,
    output_format: str = "webp",
    quality: int = 88,
    min_size_kb: int = 120,
    original_action: str = "archive",
    archive_dir_name: str = "_originals",
    rename_pattern: str = "%Y%m%d_%H%M%S",
    dry_run: bool = False,
    verify_stable: bool = False,
) -> tuple[Path | None, str]:
    """优化并重命名单张截图，返回 (新路径或None, 状态说明)。"""
    if not src_path.exists() or not src_path.is_file():
        return None, "skip:not_file"

    ext = src_path.suffix.lower()
    fmt = output_format.lower().strip(".")
    if fmt == "jpg":
        fmt = "jpeg"

    if fmt not in {"webp", "jpeg", "png"}:
        raise ValueError(f"不支持的输出格式: {output_format}")
    if not (1 <= quality <= 100):
        raise ValueError(f"压缩质量必须在 1-100 之间: {quality}")
    if min_size_kb < 0:
        raise ValueError(f"min_size_kb 不能为负数: {min_size_kb}")

    if ext not in SUPPORTED_INPUT_EXTS:
        return None, "skip:unsupported_ext"

    target_ext = ".jpg" if fmt == "jpeg" else f".{fmt}"
    if ext == target_ext and fmt != "png":
        return None, "skip:already_target_format"

    old_size = src_path.stat().st_size
    if old_size < min_size_kb * 1024:
        return None, f"skip:too_small({old_size // 1024}KB)"

    if verify_stable and not dry_run and not _wait_file_stable(src_path):
        return None, "skip:still_writing"

    mtime = datetime.fromtimestamp(src_path.stat().st_mtime)
    stem = _sanitize_stem(mtime.strftime(rename_pattern))
    dest_dir = src_path.parent.resolve()
    dest_path = _unique_path(dest_dir, stem, target_ext)

    # 校验目标路径严格位于截图目录下
    if dest_path.resolve().parent != dest_dir:
        raise ValueError(f"非法的目标写入路径: {dest_path}")

    if dry_run:
        return dest_path, f"dry_run:{src_path.name}->{dest_path.name}"

    try:
        img = _open_image_with_retry(src_path)
    except Exception as exc:
        return None, f"skip:corrupt_or_locked({exc})"

    tmp_path = dest_dir / f".tmp_{os.getpid()}_{int(time.time() * 1000)}{target_ext}"

    try:
        if fmt == "jpeg":
            if img.mode in ("RGBA", "LA", "P"):
                bg = Image.new("RGB", img.size, (255, 255, 255))
                converted = img.convert("RGBA")
                bg.paste(converted, mask=converted.split()[-1])
                save_img = bg
            else:
                save_img = img.convert("RGB")
            save_img.save(tmp_path, format="JPEG", quality=quality, optimize=True)
        elif fmt == "webp":
            save_img = img if img.mode in ("RGB", "RGBA") else img.convert("RGBA")
            save_img.save(tmp_path, format="WEBP", quality=quality, method=6)
        else:
            img.save(tmp_path, format="PNG", optimize=True, compress_level=9)

        new_size = tmp_path.stat().st_size
        # 体积保护：若压缩收益不足 5%，放弃压缩以免负优化
        if new_size >= old_size * 0.95:
            tmp_path.unlink(missing_ok=True)
            return None, f"skip:no_gain({old_size // 1024}KB->{new_size // 1024}KB)"

        if original_action == "archive":
            archive_dir = dest_dir / archive_dir_name
            archive_dir.mkdir(parents=True, exist_ok=True)
            archive_target = _unique_path(archive_dir, src_path.stem, src_path.suffix)
            shutil.move(str(src_path), str(archive_target))
        elif original_action == "recycle":
            if not send_to_recycle_bin(src_path):
                raise OSError(f"无法将原图移入回收站: {src_path}")
        elif original_action == "keep":
            pass
        else:
            raise ValueError(f"不支持的 original_action: {original_action}")

        if dest_path.exists():
            dest_path = _unique_path(dest_dir, stem, target_ext)
        shutil.move(str(tmp_path), str(dest_path))

        saved_pct = (1.0 - new_size / old_size) * 100
        return (
            dest_path,
            f"ok:{src_path.name}->{dest_path.name} ({old_size // 1024}KB->{new_size // 1024}KB, -{saved_pct:.1f}%)",
        )
    finally:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)


def run_once(
    target_dir: Path,
    *,
    output_format: str,
    quality: int,
    min_size_kb: int,
    original_action: str,
    archive_dir_name: str,
    rename_pattern: str,
    dry_run: bool = False,
    verify_stable: bool = False,
) -> list[str]:
    """扫描目录并执行一次批量截图优化，返回处理日志列表。"""
    if not target_dir.exists():
        return [f"目录不存在，跳过: {target_dir}"]

    entries = load_state(target_dir)
    logs: list[str] = []

    candidates = sorted(
        p
        for p in target_dir.iterdir()
        if p.is_file()
        and not p.is_symlink()
        and p.name != STATE_FILENAME
        and not p.name.startswith(".tmp_")
        and p.suffix.lower() in SUPPORTED_INPUT_EXTS
    )

    state_changed = False
    for img_path in candidates:
        fp = _file_fingerprint(img_path)
        recorded = entries.get(img_path.name)
        if recorded == fp or recorded == [-1, -1]:
            continue

        new_path, status = optimize_single_image(
            img_path,
            output_format=output_format,
            quality=quality,
            min_size_kb=min_size_kb,
            original_action=original_action,
            archive_dir_name=archive_dir_name,
            rename_pattern=rename_pattern,
            dry_run=dry_run,
            verify_stable=verify_stable,
        )
        if status.startswith("ok:") and new_path is not None:
            logs.append(status)
            entries[new_path.name] = _file_fingerprint(new_path)
            if img_path.exists():
                entries[img_path.name] = _file_fingerprint(img_path)
            state_changed = True
        elif status.startswith("dry_run:"):
            logs.append(status)
        elif status.startswith("skip:no_gain"):
            logs.append(status)
            if not dry_run:
                entries[img_path.name] = fp
                state_changed = True
        elif status.startswith("skip:corrupt_or_locked"):
            logs.append(status)

    if state_changed and not dry_run:
        save_state(target_dir, entries)
    return logs


def watch_directory(
    target_dir: Path,
    *,
    interval_sec: float,
    output_format: str,
    quality: int,
    min_size_kb: int,
    original_action: str,
    archive_dir_name: str,
    rename_pattern: str,
) -> None:
    """持续监控截图目录：接入单实例互斥锁与共享 PID 文件，防止跨入口双开。"""
    import toolbox_core

    mutex = toolbox_core.acquire_named_mutex("Local\\ConvenientBox_Watcher_Screenshot")
    if mutex is None:
        print("[截图优化守护] 已有实例在运行，跳过重复启动。")
        return

    safe_interval = max(0.5, interval_sec)
    toolbox_core.write_watcher_pid("screenshot")
    print(f"[截图优化守护] 正在监控 (PID {os.getpid()}): {target_dir} (格式={output_format}, 阈值>={min_size_kb}KB)")
    try:
        while True:
            logs = run_once(
                target_dir,
                output_format=output_format,
                quality=quality,
                min_size_kb=min_size_kb,
                original_action=original_action,
                archive_dir_name=archive_dir_name,
                rename_pattern=rename_pattern,
                dry_run=False,
                verify_stable=True,
            )
            for item in logs:
                print(f"[截图优化] {item}")
            time.sleep(safe_interval)
    except KeyboardInterrupt:
        print("\n[截图优化守护] 已停止。")
    finally:
        toolbox_core.clear_watcher_pid("screenshot", pid=os.getpid())
        toolbox_core.release_named_mutex(mutex)


def build_parser() -> argparse.ArgumentParser:
    """构建命令行参数解析器。"""
    parser = argparse.ArgumentParser(description="截图自动瘦身与规范重命名工具")
    parser.add_argument("--dir", type=str, default=None, help="指定截图目录路径")
    parser.add_argument("--format", choices=("webp", "jpeg", "png"), default=None, help="目标输出格式")
    parser.add_argument("--quality", type=int, default=None, help="压缩质量 (1-100)")
    parser.add_argument("--min-size-kb", type=int, default=None, help="跳过小于此体积的图片 (KB)")
    parser.add_argument("--dry-run", action="store_true", help="仅预览处理结果，不修改磁盘文件")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--once", action="store_true", help="扫描并处理一次后退出")
    group.add_argument("--watch", action="store_true", help="持续监控截图目录")
    return parser


def main(argv: Iterable[str] | None = None) -> int:
    """脚本入口函数。"""
    args = build_parser().parse_args(list(argv) if argv is not None else None)
    cfg = load_config()
    ss_cfg = cfg.get("screenshots", {})

    target_dir = resolve_screenshots_dir(cfg, args.dir)
    output_format = args.format or str(ss_cfg.get("output_format", "webp"))
    quality = args.quality if args.quality is not None else int(ss_cfg.get("quality", 88))
    min_size_kb = args.min_size_kb if args.min_size_kb is not None else int(ss_cfg.get("min_size_kb", 120))
    original_action = str(ss_cfg.get("original_action", "archive"))
    archive_dir_name = str(ss_cfg.get("archive_dir_name", "_originals"))
    rename_pattern = str(ss_cfg.get("rename_pattern", "%Y%m%d_%H%M%S"))
    interval_sec = float(ss_cfg.get("watch_interval_sec", 2.0))

    if args.watch and not args.dry_run:
        watch_directory(
            target_dir,
            interval_sec=interval_sec,
            output_format=output_format,
            quality=quality,
            min_size_kb=min_size_kb,
            original_action=original_action,
            archive_dir_name=archive_dir_name,
            rename_pattern=rename_pattern,
        )
        return 0

    logs = run_once(
        target_dir,
        output_format=output_format,
        quality=quality,
        min_size_kb=min_size_kb,
        original_action=original_action,
        archive_dir_name=archive_dir_name,
        rename_pattern=rename_pattern,
        dry_run=args.dry_run,
    )
    if not logs:
        print(f"未发现需要优化的新截图: {target_dir}")
    else:
        for line in logs:
            print(line)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
