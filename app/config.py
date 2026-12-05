"""全局配置：路径、考试计时规则、计时预设、settings 表读写。

不依赖 flask，也不依赖 db（连接从外部传入），避免循环引用。
"""
from __future__ import annotations

import copy
import json
import os
import threading
from pathlib import Path
from typing import Any, Dict

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = PROJECT_ROOT / "config"
DATA_DIR = PROJECT_ROOT / "data"

_lock = threading.Lock()
_cache: Dict[str, Any] = {}


def _read_json(path: Path) -> Any:
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def app_config() -> Dict[str, Any]:
    """config/app.json，带环境变量覆盖（TOEFL_PORT / TOEFL_HOST / TOEFL_MEDIA_ROOT）。"""
    with _lock:
        if "app" not in _cache:
            cfg = _read_json(CONFIG_DIR / "app.json")
            if os.environ.get("TOEFL_PORT"):
                cfg["port"] = int(os.environ["TOEFL_PORT"])
            if os.environ.get("TOEFL_HOST"):
                cfg["host"] = os.environ["TOEFL_HOST"]
            if os.environ.get("TOEFL_MEDIA_ROOT"):
                cfg["media_root"] = os.environ["TOEFL_MEDIA_ROOT"]
            _cache["app"] = cfg
        return copy.deepcopy(_cache["app"])


def resolve_path(relative: str) -> Path:
    p = Path(relative)
    return p if p.is_absolute() else (PROJECT_ROOT / p)


def media_root() -> Path:
    cfg = app_config()
    candidates = [cfg.get("media_root")] + list(cfg.get("media_root_fallback") or [])
    for cand in candidates:
        if not cand:
            continue
        p = resolve_path(cand)
        if p.is_dir():
            return p
    return resolve_path(cfg.get("media_root") or "assets")


def xianyu_dir() -> Path:
    return Path(os.environ.get("TOEFL_XIANYU_DIR") or DATA_DIR / "xianyu")


def media_path(name: str) -> Path:
    root = media_root()
    if name.startswith("xianyu/"):
        root, name = xianyu_dir() / "media", name[len("xianyu/"):]
    root = root.resolve()
    candidate = (root / name).resolve()
    candidate.relative_to(root)
    return candidate


def bank_source() -> Path:
    cfg = app_config()
    candidates = [cfg.get("bank_source")] + list(cfg.get("bank_source_fallback") or [])
    for cand in candidates:
        if not cand:
            continue
        p = resolve_path(cand)
        if p.is_file():
            return p
    return resolve_path(cfg.get("bank_source") or "TOEFLHUB_exams_LOCALIZED.json")


def database_path() -> Path:
    return resolve_path(os.environ.get("TOEFL_DATABASE") or app_config().get("database") or "data/database.sqlite3")


def base_rules() -> Dict[str, Any]:
    with _lock:
        if "rules" not in _cache:
            _cache["rules"] = _read_json(CONFIG_DIR / "exam_rules.json")
        return copy.deepcopy(_cache["rules"])


def timing_presets() -> Dict[str, Any]:
    with _lock:
        if "presets" not in _cache:
            _cache["presets"] = _read_json(CONFIG_DIR / "timing_presets.json")
        return copy.deepcopy(_cache["presets"])


def flatten(rules: Dict[str, Any], prefix: str = "") -> Dict[str, Any]:
    """{"reading": {"module_1": 1080}} -> {"reading.module_1": 1080}"""
    out: Dict[str, Any] = {}
    for key, value in rules.items():
        path = f"{prefix}{key}"
        if isinstance(value, dict):
            out.update(flatten(value, path + "."))
        else:
            out[path] = value
    return out


def unflatten(flat: Dict[str, Any]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for path, value in flat.items():
        parts = path.split(".")
        node = out
        for part in parts[:-1]:
            node = node.setdefault(part, {})
        node[parts[-1]] = value
    return out


def _deep_merge(target: Dict[str, Any], patch: Dict[str, Any]) -> Dict[str, Any]:
    for key, value in patch.items():
        if isinstance(value, dict) and isinstance(target.get(key), dict):
            _deep_merge(target[key], value)
        else:
            target[key] = copy.deepcopy(value)
    return target


def apply_overrides(rules: Dict[str, Any], overrides: Dict[str, Any]) -> Dict[str, Any]:
    """overrides 支持点号路径（reading.module_2）或嵌套 dict。"""
    if not overrides:
        return rules
    flat = flatten(overrides) if any("." in k for k in overrides) else flatten(overrides)
    merged = flatten(rules)
    merged.update({k: v for k, v in flat.items()})
    return unflatten(merged)


def resolve_rules(conn, preset: str = "standard", custom_overrides: Dict[str, Any] | None = None) -> Dict[str, Any]:
    """按预设解析出完整计时规则（秒）。

    - standard: config/exam_rules.json 原值
    - hub: 标准 + hub 覆盖
    - custom: settings.custom_rules（用户在“考试设置”里改过的全部参数）；不存在时用标准
    另外 custom_overrides（本场考试级）最后叠加。
    """
    rules = base_rules()
    presets = timing_presets().get("presets", {})
    if preset == "custom":
        stored = get_setting(conn, "custom_rules")
        if stored:
            saved = flatten(stored)
            # Existing custom presets used one allowance for both lengths of daily reading.
            if "reading.daily_life_recommended" in saved:
                saved.setdefault("reading.daily_life_short_recommended", saved["reading.daily_life_recommended"])
            rules = apply_overrides(rules, saved)
    elif preset in presets:
        rules = apply_overrides(rules, presets[preset].get("overrides") or {})
    if custom_overrides:
        rules = apply_overrides(rules, custom_overrides)
    _validate_rules(rules)
    return rules


def _validate_rules(rules: Dict[str, Any]) -> None:
    for path, value in flatten(rules).items():
        if isinstance(value, list):
            for item in value:
                if not isinstance(item, (int, float)) or item < 0:
                    raise ValueError(f"计时参数 {path} 含非法值: {item!r}")
        elif isinstance(value, bool):
            raise ValueError(f"计时参数 {path} 不允许布尔值")
        elif isinstance(value, (int, float)):
            if value < 0:
                raise ValueError(f"计时参数 {path} 不能为负: {value!r}")


# ---------------------------------------------------------------- settings 表


def get_setting(conn, key: str, default: Any = None) -> Any:
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    if row is None:
        return default
    try:
        return json.loads(row["value"])
    except (TypeError, ValueError):
        return row["value"]


def set_setting(conn, key: str, value: Any) -> None:
    conn.execute(
        "INSERT INTO settings(key, value) VALUES(?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, json.dumps(value, ensure_ascii=False)),
    )