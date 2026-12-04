"""剪贴板自动净化器：安全无损地清理 PDF 断行、冗余空白及 URL 追踪参数。"""

from __future__ import annotations

import argparse
import os
import re
import sys
import time
from typing import Iterable
from urllib.parse import unquote_plus, urlparse, urlunparse

import pyperclip

from common_config import load_config


# 零宽字符正则
ZERO_WIDTH_RE = re.compile(r"[\u200b\u200c\u200d\u2060\ufeff]")
# 允许 URL 内部包含圆括号（例如 Wikipedia 词条），外围孤立括号由后处理平衡剥离
URL_RE = re.compile(r"https?://[^\s<>\"'\]）】》」』，。！？；：、]+")

# 通用追踪参数黑名单（精确匹配或前缀匹配）
GLOBAL_TRACKING_PARAMS = {
    "fbclid",
    "gclid",
    "dclid",
    "yclid",
    "msclkid",
    "mc_cid",
    "mc_eid",
    "igshid",
    "ref_src",
    "ref_url",
    "_hsenc",
    "_hsmi",
    "oly_anon_id",
    "oly_enc_id",
    "__s",
    "spm",
    "spm_id_from",
    "vd_source",
    "from_spmid",
    "from_source",
    "share_source",
    "share_medium",
    "share_from",
    "share_code",
    "share_tag",
    "share_times",
    "share_session_id",
    "is_story_h5",
    "buvid",
    "seid",
    "unique_k",
    "plat_id",
    "bbid",
    "up_id",
    "hybrid_search_source",
    "hybrid_search_extra",
    "ab_tag",
    "sourceType",
    "tkFlag",
    "utparam",
    "abbucket",
    "pvid",
    "scm",
}
GLOBAL_TRACKING_PREFIXES = ("utm_", "hmb_", "stm_", "share_", "ali_")

# 按域名定制的清理策略
HOST_SPECIFIC_REMOVE: dict[str, set[str]] = {
    "youtube.com": {"si", "feature", "pp"},
    "youtu.be": {"si", "feature"},
    "bilibili.com": {"from", "ts", "mid", "refer_from", "trackid"},
    "zhihu.com": {"source", "utm_psn", "writer"},
    "mp.weixin.qq.com": {
        "chksm",
        "scene",
        "xtrack",
        "subscene",
        "ascene",
        "devicetype",
        "version",
        "lang",
        "exportkey",
        "pass_ticket",
        "wx_header",
        "clicktime",
        "enterid",
        "mpshare",
        "srcid",
        "sharer_sharetime",
        "sharer_shareid",
    },
    "taobao.com": {"ns", "xx", "price", "suid", "ut_sk"},
    "tmall.com": {"ns", "xx", "price", "suid", "ut_sk"},
    "jd.com": {"cu", "utm_user", "ad_od", "gx", "gxd", "d"},
}

# 鉴权/签名链接保护：命中此类路径或参数时不清理任何 query 参数，防止破坏签名校验
SENSITIVE_PATH_TOKENS = ("/oauth", "/auth", "/login", "/sso", "/callback", "/authorize")
SENSITIVE_QUERY_KEYS = {
    "signature",
    "sig",
    "sign",
    "x-amz-signature",
    "x-amz-credential",
    "x-cos-signature",
    "ossaccesskeyid",
    "expires",
    "policy",
    "authorization",
    "access_token",
    "id_token",
    "code",
    "state",
    "nonce",
}

SENTENCE_END_CHARS = set("。.!?！？:：;；")
LIST_ITEM_RE = re.compile(r"^\s*(?:[-*•+>]|\d+[.)、]|\[\s?[xX ]?\s?\]|#{1,6}\s)")
CJK_CHAR_RE = re.compile(r"[\u4e00-\u9fff\u3000-\u303f\uff00-\uffef]")
CODE_LINE_HINT_RE = re.compile(
    r"^(?:\s*(?:def |class |import |from .+ import |const |let |var |function |public |private |func |package |#include\b|SELECT\b|CREATE\b)|.*(?:\{|\}|=>|;\s*$|`{3}))",
    re.IGNORECASE,
)

# 守护进程安全处理上限
WATCH_MAX_CHARS = 2000


def _is_cjk(ch: str) -> bool:
    """判断单个字符是否为中日韩字符或全角标点。"""
    return bool(ch and CJK_CHAR_RE.match(ch))


def _match_host_rules(hostname: str) -> set[str]:
    """根据主机名匹配平台专属需要移除的参数集合。"""
    host = hostname.lower()
    extra: set[str] = set()
    for domain, params in HOST_SPECIFIC_REMOVE.items():
        if host == domain or host.endswith(f".{domain}"):
            extra.update(params)
    return extra


def _trim_unbalanced_url_tail(candidate: str) -> tuple[str, str]:
    """剥离 URL 末尾不属于链接本身的多余右括号或尾标点，返回 (url, tail)。"""
    tail = ""
    while candidate:
        last = candidate[-1]
        if last == ")" and candidate.count(")") > candidate.count("("):
            candidate = candidate[:-1]
            tail = last + tail
        elif last in {".", ",", ";", ":", "!", "?"}:
            candidate = candidate[:-1]
            tail = last + tail
        else:
            break
    return candidate, tail


def _is_sensitive_signed_url(path: str, raw_keys_lower: list[str]) -> bool:
    """判断 URL 是否包含签名凭据或 OAuth 认证参数，命中则放弃修改以保证可用性。"""
    path_lower = path.lower()
    if any(tok in path_lower for tok in SENSITIVE_PATH_TOKENS):
        return True
    return any(k in SENSITIVE_QUERY_KEYS for k in raw_keys_lower)


def clean_url(url: str) -> str:
    """无损剥离 URL 中的营销与分享追踪参数，保留关键内容定位参数及原始编码。"""
    try:
        parsed = urlparse(url)
    except ValueError:
        return url

    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return url

    if not parsed.query:
        return url

    host_extra = _match_host_rules(parsed.hostname or "")
    raw_pairs = [seg for seg in parsed.query.split("&") if seg != ""]
    decoded_keys = [unquote_plus(seg.split("=", 1)[0]).lower() for seg in raw_pairs]

    if _is_sensitive_signed_url(parsed.path, decoded_keys):
        return url

    kept_segments: list[str] = []
    removed_any = False

    for raw_seg, key_lower in zip(raw_pairs, decoded_keys):
        raw_key = unquote_plus(raw_seg.split("=", 1)[0])
        if raw_key in GLOBAL_TRACKING_PARAMS or key_lower in GLOBAL_TRACKING_PARAMS:
            removed_any = True
            continue
        if any(key_lower.startswith(prefix) for prefix in GLOBAL_TRACKING_PREFIXES):
            removed_any = True
            continue
        if raw_key in host_extra or key_lower in host_extra:
            removed_any = True
            continue
        kept_segments.append(raw_seg)

    # 若没有任何追踪参数被剔除，直接原样返回原始 URL，避免任何编码改动
    if not removed_any:
        return url

    new_query = "&".join(kept_segments)
    return urlunparse(
        (
            parsed.scheme,
            parsed.netloc,
            parsed.path,
            parsed.params,
            new_query,
            parsed.fragment,
        )
    )


def clean_urls_in_text(text: str) -> str:
    """将文本内嵌的所有 URL 替换为净化后的纯净链接，保留外围标点。"""

    def _replace(match: re.Match[str]) -> str:
        clean_part, tail = _trim_unbalanced_url_tail(match.group(0))
        return clean_url(clean_part) + tail

    return URL_RE.sub(_replace, text)


def is_pure_url(text: str) -> bool:
    """判断剪贴板文本去除首尾空白后是否为单个 URL。"""
    stripped = text.strip()
    if not stripped or any(ch.isspace() for ch in stripped):
        return False
    match = URL_RE.fullmatch(stripped)
    if match is None:
        return False
    trimmed, tail = _trim_unbalanced_url_tail(stripped)
    return bool(trimmed) and tail == ""


def looks_like_code(text: str) -> bool:
    """启发式判断文本是否为多行源代码/配置片段，避免合并换行破坏缩进。"""
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if len(lines) < 2:
        return False
    indented_count = sum(1 for ln in lines if ln.startswith(("    ", "\t")))
    hint_count = sum(1 for ln in lines if CODE_LINE_HINT_RE.match(ln))
    return hint_count >= 2 or (indented_count >= 2 and indented_count >= len(lines) * 0.4)


def _join_lines(prev_line: str, next_line: str) -> str:
    """按中英文排版规则合并相邻两行断行文本。"""
    if not prev_line:
        return next_line
    if not next_line:
        return prev_line

    # 若上一行以 URL 结尾，避免后续非 URL 文本直接粘连进 URL 路径
    if URL_RE.search(prev_line) and prev_line.endswith(URL_RE.findall(prev_line)[-1]):
        return f"{prev_line} {next_line}"

    # 处理英文单词行尾连字符断词，如 "hyphen-\nated" -> "hyphenated"
    if (
        len(prev_line) >= 2
        and prev_line.endswith("-")
        and prev_line[-2].isascii()
        and prev_line[-2].isalpha()
        and next_line[0].isascii()
        and next_line[0].isalpha()
    ):
        return prev_line[:-1] + next_line

    last_ch = prev_line[-1]
    first_ch = next_line[0]
    if _is_cjk(last_ch) and _is_cjk(first_ch):
        return prev_line + next_line
    return f"{prev_line} {next_line}"


def clean_text(
    text: str,
    *,
    merge_pdf_lines: bool = True,
    strip_zero_width: bool = True,
    replace_fullwidth_space: bool = True,
    clean_embedded_urls: bool = True,
    preserve_code_layout: bool = True,
) -> str:
    """清洗从 PDF 或网页复制出来的脏文本。"""
    result = text.replace("\r\n", "\n").replace("\r", "\n")

    if strip_zero_width:
        result = ZERO_WIDTH_RE.sub("", result)
    if clean_embedded_urls:
        result = clean_urls_in_text(result)

    # 若检测到多行源代码片段且允许保护布局，则保留行首缩进和换行
    if preserve_code_layout and looks_like_code(result):
        lines = [ln.rstrip() for ln in result.split("\n")]
        return "\n".join(lines).strip("\n")

    if replace_fullwidth_space:
        result = result.replace("\u3000", " ").replace("\xa0", " ")

    if not merge_pdf_lines:
        lines = [re.sub(r"[ \t]{2,}", " ", ln).strip() for ln in result.split("\n")]
        return "\n".join(lines).strip()

    paragraphs = re.split(r"\n\s*\n+", result.strip())
    cleaned_paragraphs: list[str] = []

    for para in paragraphs:
        raw_lines = [
            re.sub(r"[ \t]{2,}", " ", ln).strip()
            for ln in para.split("\n")
            if ln.strip()
        ]
        if not raw_lines:
            continue

        merged_lines: list[str] = [raw_lines[0]]
        for current in raw_lines[1:]:
            prev = merged_lines[-1]
            if (prev and prev[-1] in SENTENCE_END_CHARS) or LIST_ITEM_RE.match(current):
                merged_lines.append(current)
            else:
                merged_lines[-1] = _join_lines(prev, current)

        cleaned_paragraphs.append("\n".join(merged_lines))

    return "\n\n".join(cleaned_paragraphs)


def purify_clipboard_content(
    raw_text: str,
    *,
    mode: str = "auto",
    cfg: dict | None = None,
) -> str:
    """根据指定模式净化文本，返回处理后结果。"""
    if not raw_text:
        return raw_text

    clipboard_cfg = (cfg or {}).get("clipboard", {})
    if mode == "url":
        return clean_urls_in_text(raw_text).strip() if is_pure_url(raw_text) else clean_urls_in_text(raw_text)

    force_merge = mode == "text"
    if is_pure_url(raw_text) and not force_merge:
        return clean_url(raw_text.strip())

    return clean_text(
        raw_text,
        merge_pdf_lines=bool(clipboard_cfg.get("merge_pdf_lines", True)),
        strip_zero_width=bool(clipboard_cfg.get("strip_zero_width", True)),
        replace_fullwidth_space=bool(clipboard_cfg.get("replace_fullwidth_space", True)),
        clean_embedded_urls=True,
        preserve_code_layout=not force_merge,
    )


def _copy_with_retry(text: str, retries: int = 3) -> bool:
    """带锁冲突重试地写入剪贴板，避免与剪贴板管理器争用崩溃。"""
    for attempt in range(retries):
        try:
            pyperclip.copy(text)
            return True
        except pyperclip.PyperclipException:
            if attempt < retries - 1:
                time.sleep(0.08)
    return False


def run_once(mode: str = "auto") -> bool:
    """读取当前剪贴板并原地写回净化结果，返回是否发生变更。"""
    cfg = load_config()
    try:
        raw = pyperclip.paste()
    except pyperclip.PyperclipException:
        return False
    if not isinstance(raw, str) or not raw:
        return False
    cleaned = purify_clipboard_content(raw, mode=mode, cfg=cfg)
    if cleaned != raw:
        return _copy_with_retry(cleaned)
    return False


def watch_clipboard(interval_sec: float | None = None) -> None:
    """后台监听剪贴板：接入单实例互斥锁与共享 PID 文件，防止跨入口双开。"""
    import toolbox_core

    mutex = toolbox_core.acquire_named_mutex("Local\\ConvenientBox_Watcher_Clipboard")
    if mutex is None:
        print("[剪贴板净化守护] 已有实例在运行，跳过重复启动。")
        return

    cfg, cfg_err = toolbox_core.load_config_safe()
    if cfg_err:
        print(f"[剪贴板净化守护] 配置异常已回退默认配置: {cfg_err}")
    clipboard_cfg = cfg.get("clipboard", {})
    poll_interval = max(0.2, float(interval_sec or clipboard_cfg.get("watch_interval_sec", 0.6)))
    last_seen = ""

    toolbox_core.write_watcher_pid("clipboard")
    print(f"[剪贴板净化守护] 已启动 (PID {os.getpid()})，轮询间隔 {poll_interval}s（按 Ctrl+C 退出）")
    try:
        while True:
            try:
                current = pyperclip.paste()
            except pyperclip.PyperclipException:
                time.sleep(poll_interval)
                continue

            if isinstance(current, str) and current and current != last_seen:
                if len(current) <= WATCH_MAX_CHARS and (
                    is_pure_url(current)
                    or ("\n" not in current.strip() and URL_RE.search(current))
                ):
                    cleaned = clean_urls_in_text(current.strip())
                    if cleaned != current:
                        if _copy_with_retry(cleaned):
                            last_seen = cleaned
                            print(f"[已净化链接] {cleaned}")
                        else:
                            last_seen = current
                    else:
                        last_seen = current
                else:
                    last_seen = current
            time.sleep(poll_interval)
    except KeyboardInterrupt:
        print("\n[剪贴板净化守护] 已停止。")
    finally:
        toolbox_core.clear_watcher_pid("clipboard", pid=os.getpid())
        toolbox_core.release_named_mutex(mutex)


def build_parser() -> argparse.ArgumentParser:
    """构建命令行参数解析器。"""
    parser = argparse.ArgumentParser(description="剪贴板文本与追踪链接净化工具")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--once", action="store_true", help="净化当前剪贴板一次并退出")
    group.add_argument("--watch", action="store_true", help="后台常驻监听并自动净化链接")
    group.add_argument("--stdin", action="store_true", help="从标准输入读取文本并输出净化结果")
    parser.add_argument(
        "--mode",
        choices=("auto", "text", "url"),
        default="auto",
        help="净化模式：auto（默认，自动保护代码）、text（强制合并段落）、url（仅去追踪参数）",
    )
    parser.add_argument("--interval", type=float, default=None, help="监听轮询间隔（秒）")
    return parser


def main(argv: Iterable[str] | None = None) -> int:
    """脚本入口函数。"""
    args = build_parser().parse_args(list(argv) if argv is not None else None)
    if args.stdin:
        cfg = load_config()
        raw = sys.stdin.read()
        sys.stdout.write(purify_clipboard_content(raw, mode=args.mode, cfg=cfg))
        return 0
    if args.watch:
        watch_clipboard(args.interval)
        return 0

    run_once(mode=args.mode)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
