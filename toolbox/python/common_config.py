"""公共配置加载与路径解析工具模块。"""

from __future__ import annotations

import copy
from datetime import datetime
import json
import os
from pathlib import Path
import subprocess
import threading
import time
from typing import Any


ROOT_DIR = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_PATH = ROOT_DIR / "config.json"
LOCAL_CONFIG_PATH = ROOT_DIR / "config.local.json"


def _restrict_private_acl(path: Path) -> None:
    """尽量将敏感本地存储文件收敛为仅当前用户可读写。"""
    try:
        if os.name != "nt":
            os.chmod(path, 0o600)
            return
        user_name = os.environ.get("USERNAME", "").strip()
        if not user_name:
            return
        domain = os.environ.get("USERDOMAIN", "").strip()
        principal = f"{domain}\\{user_name}" if domain else user_name
        subprocess.run(
            ["icacls", str(path), "/inheritance:r", "/grant:r", f"{principal}:F"],
            capture_output=True,
            timeout=3,
            creationflags=0x08000000,
        )
    except Exception:
        pass


def atomic_write_text(
    target_path: Path,
    text: str,
    *,
    encoding: str = "utf-8",
    restrict_acl: bool = False,
) -> Path:
    """使用 PID+线程唯一临时名、Windows 瞬态重试与异常清理的公共原子写函数。"""
    target_path = Path(target_path)
    target_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target_path.with_name(
        f".{target_path.name}.{os.getpid()}.{threading.get_ident()}.tmp"
    )
    try:
        tmp_path.write_text(text, encoding=encoding)
        if restrict_acl:
            _restrict_private_acl(tmp_path)
        for attempt in range(5):
            try:
                os.replace(tmp_path, target_path)
                break
            except PermissionError:
                if attempt >= 4:
                    raise
                time.sleep(0.025)
        if restrict_acl:
            _restrict_private_acl(target_path)
        return target_path
    finally:
        try:
            if tmp_path.exists():
                tmp_path.unlink(missing_ok=True)
        except OSError:
            pass


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """递归深度合并两个字典，override 中的值优先覆盖 base。"""
    result = copy.deepcopy(base)
    for key, value in override.items():
        if (
            key in result
            and isinstance(result[key], dict)
            and isinstance(value, dict)
        ):
            result[key] = _deep_merge(result[key], value)
        else:
            result[key] = copy.deepcopy(value)
    return result


def _load_json_dict(path: Path) -> dict[str, Any]:
    """读取 JSON 文件并校验顶层对象必须为字典。"""
    try:
        raw = path.read_text(encoding="utf-8-sig")
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"配置文件 JSON 语法错误 ({path}): {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"配置文件顶层必须是 JSON 对象 ({path})")
    return data


def load_config(
    default_path: Path | None = None,
    local_path: Path | None = None,
) -> dict[str, Any]:
    """加载默认配置与本地覆盖配置，返回合并后的配置字典。"""
    resolved_default = DEFAULT_CONFIG_PATH if default_path is None else default_path
    resolved_local = LOCAL_CONFIG_PATH if local_path is None else local_path
    config: dict[str, Any] = {}
    if resolved_default.exists():
        config = _load_json_dict(resolved_default)
    if resolved_local.exists():
        local_cfg = _load_json_dict(resolved_local)
        config = _deep_merge(config, local_cfg)
    return config


def update_local_config(
    section: str,
    value: Any,
    local_path: Path | None = None,
) -> Path:
    """安全更新或写入本地覆盖配置；若旧本地配置已损坏则先自动备份后再重建。"""
    resolved_local = LOCAL_CONFIG_PATH if local_path is None else local_path
    current: dict[str, Any] = {}
    if resolved_local.exists():
        try:
            current = _load_json_dict(resolved_local)
        except ValueError:
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            backup_path = resolved_local.with_name(f"{resolved_local.name}.broken.{stamp}.bak")
            try:
                os.replace(resolved_local, backup_path)
            except OSError:
                pass
            current = {}
    current[section] = copy.deepcopy(value)
    return atomic_write_text(
        resolved_local,
        json.dumps(current, ensure_ascii=False, indent=2) + "\n",
    )


def expand_path(raw_path: str | Path) -> Path:
    """展开环境变量与用户目录（~）并解析为 Path 对象。"""
    expanded = os.path.expandvars(str(raw_path))
    return Path(expanded).expanduser()
