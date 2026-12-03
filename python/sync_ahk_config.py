"""将 config.json 与 config.local.json 中的 AHK 配置导出为纯 UTF-8 TSV 文件。

采用 TSV（key<TAB>escaped_value）替代传统 Win32 INI：
1. 彻底规避 Win32 GetPrivateProfile* 把 ';' 开头热字串（如 ;mail）当作注释忽略的缺陷；
2. 彻底规避 Win32 INI API 不兼容 UTF-8 BOM 的编码缺陷；
3. 原生支持换行符、制表符、等号、中文及特殊字符无损传递。
"""

from __future__ import annotations

from pathlib import Path

from common_config import ROOT_DIR, load_config


AHK_CONFIG_TSV = ROOT_DIR / "ahk" / "ahk_config.tsv"
AHK_HOTSTRINGS_TSV = ROOT_DIR / "ahk" / "hotstrings.tsv"


def _escape_tsv_value(value: str) -> str:
    """转义反斜杠、换行、回车与制表符以保证单行一条记录。"""
    return (
        value.replace("\\", "\\\\")
        .replace("\r\n", "\\n")
        .replace("\r", "\\n")
        .replace("\n", "\\n")
        .replace("\t", "\\t")
    )


def _write_tsv_mapping(path: Path, mapping: dict[str, str]) -> Path:
    """将键值对映射原子写入纯 UTF-8（无 BOM）TSV 文件。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    lines: list[str] = []
    for key, val in mapping.items():
        clean_key = key.strip().replace("\t", "").replace("\r", "").replace("\n", "")
        if not clean_key:
            continue
        lines.append(f"{clean_key}\t{_escape_tsv_value(val)}")

    tmp_path = path.with_suffix(".tsv.tmp")
    tmp_path.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
    tmp_path.replace(path)
    return path


def sync_ahk_settings(
    config_tsv_path: Path = AHK_CONFIG_TSV,
    hotstrings_tsv_path: Path = AHK_HOTSTRINGS_TSV,
) -> tuple[Path, Path]:
    """同步 AHK 主配置与热字串短语表到纯 UTF-8 TSV 文件。"""
    cfg = load_config()
    ahk_cfg = cfg.get("ahk", {})
    ahk_mapping = {
        "capslock_short_press": str(ahk_cfg.get("capslock_short_press", "Esc")),
        "toolbox_hotkey": str(ahk_cfg.get("toolbox_hotkey", "^!b")),
        "quick_capture_hotkey": str(ahk_cfg.get("quick_capture_hotkey", "^!n")),
        "clipboard_paste_hotkey": str(ahk_cfg.get("clipboard_paste_hotkey", "^+v")),
        "always_on_top_hotkey": str(ahk_cfg.get("always_on_top_hotkey", "^!t")),
    }

    hotstrings_cfg = cfg.get("hotstrings", {})
    hotstring_mapping = {
        str(k): str(v)
        for k, v in hotstrings_cfg.items()
        if str(k).strip() and str(v) != ""
    }

    out_cfg = _write_tsv_mapping(config_tsv_path, ahk_mapping)
    out_hs = _write_tsv_mapping(hotstrings_tsv_path, hotstring_mapping)
    return out_cfg, out_hs


if __name__ == "__main__":
    cfg_p, hs_p = sync_ahk_settings()
    print(f"已同步 AHK 配置至: {cfg_p} 与 {hs_p}")
