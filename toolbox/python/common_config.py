"""公共配置加载与路径解析工具模块。"""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path
from typing import Any


ROOT_DIR = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_PATH = ROOT_DIR / "config.json"
LOCAL_CONFIG_PATH = ROOT_DIR / "config.local.json"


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
    default_path: Path = DEFAULT_CONFIG_PATH,
    local_path: Path = LOCAL_CONFIG_PATH,
) -> dict[str, Any]:
    """加载默认配置与本地覆盖配置，返回合并后的配置字典。"""
    config: dict[str, Any] = {}
    if default_path.exists():
        config = _load_json_dict(default_path)
    if local_path.exists():
        local_cfg = _load_json_dict(local_path)
        config = _deep_merge(config, local_cfg)
    return config


def update_local_config(
    section: str,
    value: Any,
    local_path: Path = LOCAL_CONFIG_PATH,
) -> Path:
    """安全更新或写入本地覆盖配置（保留其余已有配置节点），采用临时文件原子替换。"""
    current: dict[str, Any] = {}
    if local_path.exists():
        current = _load_json_dict(local_path)
    current[section] = copy.deepcopy(value)
    local_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = local_path.with_suffix(".json.tmp")
    tmp_path.write_text(
        json.dumps(current, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    tmp_path.replace(local_path)
    return local_path


def expand_path(raw_path: str | Path) -> Path:
    """展开环境变量与用户目录（~）并解析为 Path 对象。"""
    expanded = os.path.expandvars(str(raw_path))
    return Path(expanded).expanduser()
