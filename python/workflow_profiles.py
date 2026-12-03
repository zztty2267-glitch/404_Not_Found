"""一键情景工作区模块：情景预设读取、校验、持久化与安全目标启动。"""

from __future__ import annotations

import os
from pathlib import Path
import re
from typing import Any
import uuid
import webbrowser

from common_config import DEFAULT_CONFIG_PATH, LOCAL_CONFIG_PATH, load_config, update_local_config


VALID_TRIPLET_MODES = {"on", "off", "keep"}
_SHELL_INJECTION_RE = re.compile(r"[;&|`$<>]")
_DANGEROUS_EXE_RE = re.compile(r"(?:^|[\\/])(?:cmd|powershell|pwsh|wscript|cscript|mshta|reg|rundll32)(?:\.exe)?\b", re.IGNORECASE)


def load_profiles(cfg: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """从融合配置读取工作区情景预设列表。"""
    source = cfg if cfg is not None else load_config()
    raw = source.get("workflow_profiles", [])
    if not isinstance(raw, list):
        return []
    profiles: list[dict[str, Any]] = []
    for item in raw:
        if isinstance(item, dict) and item.get("name"):
            profiles.append(validate_profile(item))
    return profiles


def is_safe_launch_target(target: str) -> tuple[bool, str]:
    """校验启动目标仅允许安全网页 URL 或真实存在的本地文件/目录，拒绝命令注入。"""
    val = (target or "").strip()
    if not val:
        return False, "启动目标不能为空"
    if _SHELL_INJECTION_RE.search(val):
        return False, f"启动目标包含不安全符号: {val}"
    lower = val.lower()
    if lower.startswith("https://") or lower.startswith("http://"):
        if " " in val:
            return False, f"URL 不应包含空格: {val}"
        return True, ""
    if _DANGEROUS_EXE_RE.search(val):
        return False, f"安全策略禁止直接配置系统脚本宿主作为情景启动项: {val}"
    p = Path(os.path.expandvars(val)).expanduser()
    if not p.exists():
        return False, f"本地路径或程序不存在: {val}"
    return True, ""


def validate_profile(profile: dict[str, Any]) -> dict[str, Any]:
    """规范化并严格校验单个情景配置字典。"""
    name = str(profile.get("name", "")).strip()
    if not name:
        raise ValueError("情景名称不能为空")

    pid = str(profile.get("id", "")).strip() or f"custom_{uuid.uuid4().hex[:8]}"
    proxy = str(profile.get("proxy", "keep")).strip().lower()
    clip = str(profile.get("clipboard_watcher", "keep")).strip().lower()
    ss = str(profile.get("screenshot_watcher", "keep")).strip().lower()
    for field_name, val in (("proxy", proxy), ("clipboard_watcher", clip), ("screenshot_watcher", ss)):
        if val not in VALID_TRIPLET_MODES:
            raise ValueError(f"{field_name} 参数无效: {val}")

    try:
        focus_min = int(profile.get("focus_minutes", 0))
    except (TypeError, ValueError) as exc:
        raise ValueError("专注防休眠分钟数必须是整数") from exc
    if focus_min < -1 or focus_min > 480:
        raise ValueError("专注分钟数范围应为 -1（关闭）至 480")

    raw_targets = profile.get("launch_targets", [])
    if isinstance(raw_targets, str):
        targets = [ln.strip() for ln in raw_targets.splitlines() if ln.strip()]
    elif isinstance(raw_targets, list):
        targets = [str(x).strip() for x in raw_targets if str(x).strip()]
    else:
        raise ValueError("launch_targets 必须是列表或多行字符串")

    for t in targets:
        ok, err = is_safe_launch_target(t)
        if not ok:
            raise ValueError(err)

    return {
        "id": pid,
        "name": name,
        "desc": str(profile.get("desc", "")).strip() or "自定义一键工作流情景",
        "proxy": proxy,
        "focus_minutes": focus_min,
        "clipboard_watcher": clip,
        "screenshot_watcher": ss,
        "launch_targets": targets,
    }


def save_profile(
    profile: dict[str, Any],
    *,
    default_path: Path = DEFAULT_CONFIG_PATH,
    local_path: Path = LOCAL_CONFIG_PATH,
) -> list[dict[str, Any]]:
    """新增或更新一条情景配置并持久化写入本地 config.local.json。"""
    clean = validate_profile(profile)
    cfg = load_config(default_path=default_path, local_path=local_path)
    existing = load_profiles(cfg)
    updated: list[dict[str, Any]] = []
    replaced = False
    for item in existing:
        if item["id"] == clean["id"]:
            updated.append(clean)
            replaced = True
        else:
            updated.append(item)
    if not replaced:
        updated.append(clean)
    update_local_config("workflow_profiles", updated, local_path=local_path)
    return updated


def delete_profile(
    profile_id: str,
    *,
    default_path: Path = DEFAULT_CONFIG_PATH,
    local_path: Path = LOCAL_CONFIG_PATH,
) -> list[dict[str, Any]]:
    """按 ID 删除情景预设，返回最新情景列表。"""
    cfg = load_config(default_path=default_path, local_path=local_path)
    existing = load_profiles(cfg)
    filtered = [x for x in existing if x["id"] != profile_id]
    update_local_config("workflow_profiles", filtered, local_path=local_path)
    return filtered


def launch_safe_target(target: str) -> tuple[bool, str]:
    """安全打开网址或本地应用/文件夹（绝不经由 shell 命令拼接）。"""
    ok, err = is_safe_launch_target(target)
    if not ok:
        return False, err
    val = target.strip()
    try:
        if val.lower().startswith(("http://", "https://")):
            webbrowser.open(val)
            return True, f"已打开网页: {val}"
        resolved = Path(os.path.expandvars(val)).expanduser()
        if hasattr(os, "startfile"):
            os.startfile(str(resolved))  # type: ignore[attr-defined]
            return True, f"已启动: {resolved.name}"
        return False, "当前平台不支持 startfile"
    except Exception as exc:
        return False, f"启动失败 ({val}): {exc}"
