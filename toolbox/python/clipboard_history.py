"""本地剪贴板历史存储模块：支持去重、置顶收藏、敏感凭据过滤与关键词检索。"""

from __future__ import annotations

from datetime import datetime
import hashlib
import json
from pathlib import Path
import re
import threading
import time
from typing import Any

from common_config import ROOT_DIR, atomic_write_text


DEFAULT_HISTORY_PATH = ROOT_DIR / "logs" / "clipboard_history.json"

# 常见密钥、私钥、令牌特征（匹配则拒绝落盘以保护隐私安全）
_SENSITIVE_PATTERNS = (
    re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9_]{24,}\b"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{24,}\b"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{12,}\.[A-Za-z0-9_-]{12,}\.[A-Za-z0-9_-]{12,}\b"),
    re.compile(r"\bAT_[A-Za-z0-9_]{16,}\b"),
    re.compile(r"[?&](?:token|access_token|secret|api_key)=[^&\s]{4,}", re.IGNORECASE),
    re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/-]{12,}=*"),
    re.compile(r"://[^/\s:@]+:[^/\s@]+@"),
    re.compile(r"(?i)(?:password|passwd|pwd)\s*[:=]\s*\S{4,}"),
    re.compile(r"\bfp=[0-9a-fA-F]{64}\b"),
)
_URL_HINT_RE = re.compile(r"^https?://\S+$", re.IGNORECASE)


def is_sensitive_text(text: str) -> bool:
    """判断文本是否包含私钥或常见 API 令牌等敏感信息。"""
    if not text:
        return False
    for pat in _SENSITIVE_PATTERNS:
        if pat.search(text):
            return True
    return False


def classify_clip_kind(text: str) -> str:
    """推断剪贴板条目类型标签（url / json / code / text）。"""
    stripped = text.strip()
    if _URL_HINT_RE.match(stripped):
        return "url"
    if (stripped.startswith("{") and stripped.endswith("}")) or (
        stripped.startswith("[") and stripped.endswith("]")
    ):
        try:
            json.loads(stripped)
            return "json"
        except Exception:
            pass
    if "\n" in stripped and any(
        tok in stripped for tok in ("def ", "class ", "function ", "const ", "import ", "=>", "{")
    ):
        return "code"
    return "text"


def _make_preview(text: str, limit: int = 120) -> str:
    """生成单行精简摘要预览文本。"""
    compact = re.sub(r"\s+", " ", text.strip())
    if len(compact) <= limit:
        return compact
    return compact[: limit - 1] + "…"


class ClipboardHistoryStore:
    """线程安全的本地剪贴板历史管理器（纯 JSON 原子持久化）。"""

    def __init__(
        self,
        path: Path | None = None,
        *,
        max_items: int = 80,
        max_chars: int = 8000,
    ) -> None:
        self.path = Path(path) if path is not None else DEFAULT_HISTORY_PATH
        self.max_items = max(10, int(max_items))
        self.max_chars = max(200, int(max_chars))
        self._lock = threading.Lock()
        self._items: list[dict[str, Any]] = []
        self._load()

    def _load(self) -> None:
        if not self.path.exists():
            self._items = []
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8-sig"))
            if isinstance(data, list):
                self._items = [x for x in data if isinstance(x, dict) and isinstance(x.get("text"), str)]
            else:
                self._items = []
        except Exception:
            self._items = []

    def _save(self) -> None:
        atomic_write_text(
            self.path,
            json.dumps(self._items, ensure_ascii=False, indent=2),
            restrict_acl=True,
        )

    @staticmethod
    def _sort_key(item: dict[str, Any]) -> tuple[int, float, str]:
        pinned = 1 if item.get("pinned") else 0
        try:
            uts = float(item.get("updated_ts", 0.0) or 0.0)
        except (ValueError, TypeError):
            uts = 0.0
        return (pinned, uts, str(item.get("timestamp", "")))

    def _trim(self) -> None:
        """超出上限时优先保留置顶条目，仅淘汰最旧的未置顶记录（数值 updated_ts 排序不跨年错乱）。"""
        self._items.sort(key=self._sort_key, reverse=True)
        if len(self._items) <= self.max_items:
            return
        pinned = [x for x in self._items if x.get("pinned")]
        unpinned = [x for x in self._items if not x.get("pinned")]
        keep_unpinned = max(0, self.max_items - len(pinned))
        kept = pinned + unpinned[:keep_unpinned]
        kept.sort(key=self._sort_key, reverse=True)
        self._items = kept

    def add(self, text: str) -> dict[str, Any] | None:
        """记录一条剪贴板文本；若为空、过长或命中敏感特征则安全跳过。"""
        if not isinstance(text, str):
            return None
        if not text.strip() or len(text) > self.max_chars:
            return None
        if is_sensitive_text(text):
            return None

        item_id = hashlib.sha1(text.encode("utf-8", errors="ignore")).hexdigest()[:16]
        now_dt = datetime.now()
        now_str = now_dt.strftime("%m-%d %H:%M:%S")
        now_ts = time.time()
        with self._lock:
            existing_pinned = False
            filtered: list[dict[str, Any]] = []
            for item in self._items:
                if item.get("id") == item_id or item.get("text") == text:
                    existing_pinned = existing_pinned or bool(item.get("pinned"))
                else:
                    filtered.append(item)

            entry = {
                "id": item_id,
                "text": text,
                "preview": _make_preview(text),
                "pinned": existing_pinned,
                "timestamp": now_str,
                "updated_ts": now_ts,
                "length": len(text),
                "kind": classify_clip_kind(text),
            }
            self._items = [entry] + filtered
            self._trim()
            self._save()
            return dict(entry)

    def list_items(self, query: str = "", *, pinned_only: bool = False) -> list[dict[str, Any]]:
        """按关键词过滤并列出剪贴板历史（收藏优先、时间倒序）。"""
        kw = query.strip().lower()
        with self._lock:
            out: list[dict[str, Any]] = []
            for item in self._items:
                if pinned_only and not item.get("pinned"):
                    continue
                if kw and kw not in str(item.get("text", "")).lower():
                    continue
                out.append(dict(item))
            return out

    def get_item(self, item_id: str) -> dict[str, Any] | None:
        """按条目 ID 获取完整记录。"""
        with self._lock:
            for item in self._items:
                if item.get("id") == item_id:
                    return dict(item)
        return None

    def toggle_pin(self, item_id: str) -> bool | None:
        """切换条目置顶状态，返回新状态；找不到则返回 None。"""
        with self._lock:
            for item in self._items:
                if item.get("id") == item_id:
                    new_state = not bool(item.get("pinned"))
                    item["pinned"] = new_state
                    self._items.sort(key=self._sort_key, reverse=True)
                    self._save()
                    return new_state
        return None

    def delete_item(self, item_id: str) -> bool:
        """删除指定历史条目。"""
        with self._lock:
            before = len(self._items)
            self._items = [x for x in self._items if x.get("id") != item_id]
            if len(self._items) != before:
                self._save()
                return True
        return False

    def clear_unpinned(self) -> int:
        """清空所有未收藏的非置顶记录，返回清理数量。"""
        with self._lock:
            before = len(self._items)
            self._items = [x for x in self._items if x.get("pinned")]
            removed = before - len(self._items)
            if removed > 0:
                self._save()
            return removed
