"""本地图片百宝箱模块：批量格式互转（WEBP/PNG/JPG/ICO）、等比缩放与 EXIF 隐私剥离。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from PIL import Image, ImageOps


SUPPORTED_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif", ".ico"}
SKIP_DIR_NAMES = {"_studio_out", "_originals"}


def collect_images(paths: list[str | Path]) -> list[Path]:
    """从多个文件或目录列表中收集待处理图片路径（跳过输出归档子目录）。"""
    collected: list[Path] = []
    seen: set[Path] = set()
    for raw in paths:
        p = Path(raw)
        if not p.exists():
            continue
        if p.is_file():
            if p.suffix.lower() in SUPPORTED_EXTS and p not in seen:
                seen.add(p)
                collected.append(p)
        elif p.is_dir():
            for child in sorted(p.iterdir()):
                if child.is_dir() and child.name in SKIP_DIR_NAMES:
                    continue
                if child.is_file() and child.suffix.lower() in SUPPORTED_EXTS and child not in seen:
                    seen.add(child)
                    collected.append(child)
    return collected


def _unique_target_path(out_dir: Path, stem: str, ext: str) -> Path:
    """生成不覆写已有文件的唯一输出路径。"""
    candidate = out_dir / f"{stem}.{ext}"
    if not candidate.exists():
        return candidate
    idx = 1
    while True:
        candidate = out_dir / f"{stem}_{idx}.{ext}"
        if not candidate.exists():
            return candidate
        idx += 1


def _strip_metadata_image(im: Image.Image) -> Image.Image:
    """通过重建像素缓冲区彻底剥离 EXIF、GPS 与 XMP 等隐私元数据。"""
    clean = Image.new(im.mode, im.size)
    clean.paste(im)
    return clean


def process_images(
    paths: list[str | Path],
    *,
    target_format: str = "webp",
    max_width: int = 0,
    quality: int = 88,
    strip_exif: bool = True,
    output_dir: Path | None = None,
) -> dict[str, Any]:
    """批量转换/缩放/去 EXIF 处理图片，输出至独立目录（绝不覆写原图）。"""
    fmt = target_format.strip().lower()
    if fmt == "jpeg":
        fmt = "jpg"
    if fmt not in {"webp", "png", "jpg", "ico"}:
        raise ValueError(f"不支持的目标图片格式: {target_format}")

    quality_val = max(10, min(100, int(quality)))
    max_w = max(0, int(max_width))
    images = collect_images(paths)
    if not images:
        return {
            "processed": 0,
            "failed": 0,
            "before_bytes": 0,
            "after_bytes": 0,
            "saved_pct": 0.0,
            "output_dir": "",
            "items": [],
        }

    if output_dir is None:
        first_base = Path(paths[0])
        base_parent = first_base if first_base.is_dir() else first_base.parent
        out_dir = base_parent / "_studio_out"
    else:
        out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    before_total = 0
    after_total = 0
    processed = 0
    failed = 0
    items: list[dict[str, Any]] = []

    for src in images:
        try:
            src_size = src.stat().st_size
            with Image.open(src) as opened:
                im = ImageOps.exif_transpose(opened)
                if max_w > 0 and im.width > max_w:
                    ratio = max_w / float(im.width)
                    new_h = max(1, int(round(im.height * ratio)))
                    im = im.resize((max_w, new_h), Image.Resampling.LANCZOS)

                if strip_exif:
                    if im.mode not in ("RGB", "RGBA", "L", "LA"):
                        im = im.convert("RGBA" if "A" in im.getbands() else "RGB")
                    im = _strip_metadata_image(im)

                out_path = _unique_target_path(out_dir, src.stem, fmt)
                if fmt == "jpg":
                    if im.mode in ("RGBA", "LA", "P"):
                        rgba = im.convert("RGBA")
                        bg = Image.new("RGB", rgba.size, (255, 255, 255))
                        bg.paste(rgba, mask=rgba.split()[3])
                        save_im = bg
                    else:
                        save_im = im.convert("RGB")
                    save_im.save(out_path, format="JPEG", quality=quality_val, optimize=True)
                elif fmt == "webp":
                    save_im = im if im.mode in ("RGB", "RGBA") else im.convert("RGBA" if "A" in im.getbands() else "RGB")
                    save_im.save(out_path, format="WEBP", quality=quality_val, method=4)
                elif fmt == "png":
                    save_im = im if im.mode in ("RGB", "RGBA", "L", "LA") else im.convert("RGBA")
                    save_im.save(out_path, format="PNG", optimize=True)
                else:  # ico
                    rgba = im.convert("RGBA")
                    side = min(256, max(rgba.width, rgba.height))
                    canvas = Image.new("RGBA", (side, side), (0, 0, 0, 0))
                    resized = rgba.copy()
                    resized.thumbnail((side, side), Image.Resampling.LANCZOS)
                    canvas.paste(resized, ((side - resized.width) // 2, (side - resized.height) // 2))
                    sizes = [(s, s) for s in (256, 128, 64, 48, 32, 16) if s <= side] or [(side, side)]
                    canvas.save(out_path, format="ICO", sizes=sizes)

            out_size = out_path.stat().st_size
            before_total += src_size
            after_total += out_size
            processed += 1
            items.append(
                {
                    "src": src.name,
                    "dst": out_path.name,
                    "before": src_size,
                    "after": out_size,
                    "ok": True,
                }
            )
        except Exception as exc:
            failed += 1
            items.append({"src": src.name, "error": str(exc), "ok": False})

    saved_pct = (
        round((before_total - after_total) / before_total * 100.0, 1)
        if before_total > 0
        else 0.0
    )
    return {
        "processed": processed,
        "failed": failed,
        "before_bytes": before_total,
        "after_bytes": after_total,
        "saved_pct": saved_pct,
        "output_dir": str(out_dir),
        "items": items,
    }
