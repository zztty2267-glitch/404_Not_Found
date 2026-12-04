"""开发者本地编解码、格式化、时间戳、正则测试与多哈希微工具盒模块。"""

from __future__ import annotations

import base64
from datetime import datetime, timezone
import hashlib
import json
import re
from typing import Any
from urllib.parse import quote, unquote


def _ok(output: str, meta: str = "") -> dict[str, Any]:
    return {"ok": True, "output": output, "meta": meta, "error": ""}


def _err(message: str) -> dict[str, Any]:
    return {"ok": False, "output": "", "meta": "", "error": message}


def format_json(raw: str, *, minify: bool = False) -> dict[str, Any]:
    """格式化或压缩 JSON 文本；语法错误时返回精确行列号提示。"""
    src = (raw or "").strip()
    if not src:
        return _err("请输入 JSON 字符串")
    try:
        parsed = json.loads(src)
    except json.JSONDecodeError as exc:
        return _err(f"JSON 语法错误（第 {exc.lineno} 行 第 {exc.colno} 列）：{exc.msg}")
    if minify:
        out = json.dumps(parsed, ensure_ascii=False, separators=(",", ":"))
        return _ok(out, f"已压缩 · {len(out)} 字符")
    out = json.dumps(parsed, ensure_ascii=False, indent=2)
    return _ok(out, f"已格式化 · {out.count(chr(10)) + 1} 行")


def transform_base64(raw: str, *, decode: bool = False) -> dict[str, Any]:
    """执行 UTF-8 Base64 编码或解码（兼容标准及 URL-Safe 缺补位格式）。"""
    src = raw if not decode else raw.strip()
    if not src:
        return _err("请输入待处理的文本")
    try:
        if decode:
            padded = src.replace("-", "+").replace("_", "/")
            rem = len(padded) % 4
            if rem:
                padded += "=" * (4 - rem)
            raw_bytes = base64.b64decode(padded.encode("ascii"), validate=True)
            out = raw_bytes.decode("utf-8", errors="replace")
            return _ok(out, f"解码得到 {len(raw_bytes)} 字节")
        encoded = base64.b64encode(src.encode("utf-8")).decode("ascii")
        return _ok(encoded, f"编码长度 {len(encoded)} 字符")
    except Exception as exc:
        return _err(f"Base64 解码失败：{exc}")


def transform_url(raw: str, *, decode: bool = False) -> dict[str, Any]:
    """执行 URL 百分号编码或解码。"""
    src = (raw or "").strip()
    if not src:
        return _err("请输入 URL 或文本")
    if decode:
        out = unquote(src)
        return _ok(out, "已完成 URL 解码")
    out = quote(src, safe=":/?&=#")
    return _ok(out, "已完成 URL 编码")


def convert_timestamp(raw: str) -> dict[str, Any]:
    """智能双向转换时间戳与本地时间（留空则输出当前时刻基准）。"""
    src = (raw or "").strip()
    if not src:
        now = datetime.now().astimezone()
        sec = int(now.timestamp())
        ms = int(now.timestamp() * 1000)
        lines = [
            f"当前秒级时间戳 (s) : {sec}",
            f"当前毫秒时间戳 (ms): {ms}",
            f"本地时间 (Local)   : {now.strftime('%Y-%m-%d %H:%M:%S')}",
            f"标准时间 (UTC)     : {now.astimezone(timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')}",
        ]
        return _ok("\n".join(lines), "已采集当前系统时钟")

    if re.fullmatch(r"-?\d+(?:\.\d+)?", src):
        try:
            num = float(src)
            is_ms = abs(num) >= 1e11
            sec = num / 1000.0 if is_ms else num
            local_dt = datetime.fromtimestamp(sec).astimezone()
            utc_dt = local_dt.astimezone(timezone.utc)
            lines = [
                f"识别单位           : {'毫秒 (ms)' if is_ms else '秒 (s)'}",
                f"本地时间 (Local)   : {local_dt.strftime('%Y-%m-%d %H:%M:%S')}",
                f"标准时间 (UTC)     : {utc_dt.strftime('%Y-%m-%d %H:%M:%S UTC')}",
                f"秒级时间戳 (s)     : {int(sec)}",
                f"毫秒时间戳 (ms)    : {int(sec * 1000)}",
            ]
            return _ok("\n".join(lines), "时间戳转日期成功")
        except (ValueError, OSError, OverflowError) as exc:
            return _err(f"时间戳数值超出有效范围：{exc}")

    # 日期字符串 -> 时间戳
    normalized = src.replace("/", "-")
    dt: datetime | None = None
    for fmt in (
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d %H:%M",
        "%Y-%m-%d",
        "%Y-%m-%dT%H:%M:%S",
    ):
        try:
            dt = datetime.strptime(normalized, fmt)
            break
        except ValueError:
            continue
    if dt is None:
        try:
            dt = datetime.fromisoformat(normalized)
        except ValueError:
            return _err("无法识别的时间格式（示例：1733222400 或 2026-12-03 19:00:00）")

    if dt.tzinfo is None:
        dt = dt.astimezone()
    sec = int(dt.timestamp())
    ms = int(dt.timestamp() * 1000)
    lines = [
        f"秒级时间戳 (s)     : {sec}",
        f"毫秒时间戳 (ms)    : {ms}",
        f"本地时间 (Local)   : {dt.strftime('%Y-%m-%d %H:%M:%S')}",
        f"标准时间 (UTC)     : {dt.astimezone(timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')}",
    ]
    return _ok("\n".join(lines), "日期转时间戳成功")


def test_regex(
    pattern: str,
    text: str,
    *,
    ignore_case: bool = False,
    multiline: bool = False,
) -> dict[str, Any]:
    """测试正则表达式对多行文本的匹配情况，列出前 200 条命中片段与分组。"""
    if not pattern:
        return _err("请输入正则表达式")
    flags = 0
    if ignore_case:
        flags |= re.IGNORECASE
    if multiline:
        flags |= re.MULTILINE
    try:
        compiled = re.compile(pattern, flags)
    except re.error as exc:
        return _err(f"正则表达式语法错误：{exc}")

    matches = []
    total = 0
    for m in compiled.finditer(text or ""):
        total += 1
        if len(matches) < 200:
            item = f"[{total}] ({m.start()}:{m.end()}) {m.group(0)!r}"
            if m.groups():
                item += f"  groups={m.groups()!r}"
            matches.append(item)

    if total == 0:
        return _ok("（无匹配结果）", "0 处命中")
    header = f"共命中 {total} 处" + ("（仅展示前 200 条）" if total > 200 else "")
    return _ok("\n".join(matches), header)


def compute_hashes(raw: str) -> dict[str, Any]:
    """一次计算文本的 MD5、SHA-1、SHA-256 与 SHA-512 哈希摘要。"""
    if raw is None or raw == "":
        return _err("请输入待计算哈希的文本")
    data = raw.encode("utf-8")
    lines = [
        f"MD5     : {hashlib.md5(data).hexdigest()}",
        f"SHA-1   : {hashlib.sha1(data).hexdigest()}",
        f"SHA-256 : {hashlib.sha256(data).hexdigest()}",
        f"SHA-512 : {hashlib.sha512(data).hexdigest()}",
    ]
    return _ok("\n".join(lines), f"UTF-8 输入共 {len(data)} 字节")
