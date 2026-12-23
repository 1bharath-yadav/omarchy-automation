"""Unified config.toml loader for omarchy-automation (env > config.toml > legacy rules.toml > defaults)."""

from __future__ import annotations

import os
import tomllib
from pathlib import Path
from typing import Any

CONFIG_FILENAME = "config.toml"
LEGACY_RULES_FILENAME = "rules.toml"
_TRUE_STRS = frozenset({"1", "true", "yes", "on"})
_FALSE_STRS = frozenset({"0", "false", "no", "off"})


def config_dir() -> Path:
    base = Path(os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config"))
    return base / "omarchy-automation"


def default_config_path() -> Path:
    return config_dir() / CONFIG_FILENAME


def legacy_rules_path() -> Path:
    return config_dir() / LEGACY_RULES_FILENAME


def resolve_config_path(path: Path | None = None) -> Path:
    """Return explicit path, config.toml if present, legacy rules.toml if present, else config.toml."""
    if path is not None:
        return path
    primary = default_config_path()
    if primary.is_file():
        return primary
    legacy = legacy_rules_path()
    if legacy.is_file():
        return legacy
    return primary


def load_raw_config(path: Path | None = None) -> tuple[dict[str, Any], Path]:
    """Load TOML config dict and resolved path; returns ({}, path) when absent."""
    target = resolve_config_path(path)
    if not target.is_file():
        return {}, target
    return tomllib.loads(target.read_text(encoding="utf-8")), target


def load_config(path: Path | None = None) -> dict[str, Any]:
    """Load TOML config dict only; returns {} when absent."""
    data, _ = load_raw_config(path)
    return data


def _lookup(cfg: dict[str, Any], section: str, key: str) -> tuple[bool, Any]:
    sec = cfg.get(section)
    if isinstance(sec, dict) and key in sec:
        return True, sec[key]
    return False, None


def _env_value(env: str | None) -> str | None:
    if not env:
        return None
    raw = os.environ.get(env)
    if raw is None or raw.strip() == "":
        return None
    return raw.strip()


def cfg_str(
    cfg: dict[str, Any],
    section: str,
    key: str,
    default: str,
    *,
    env: str | None = None,
) -> str:
    ev = _env_value(env)
    if ev is not None:
        return ev
    found, val = _lookup(cfg, section, key)
    if found and val is not None:
        return str(val).strip()
    return default


def cfg_bool(
    cfg: dict[str, Any],
    section: str,
    key: str,
    default: bool,
    *,
    env: str | None = None,
) -> bool:
    ev = _env_value(env)
    if ev is not None:
        low = ev.lower()
        if low in _TRUE_STRS:
            return True
        if low in _FALSE_STRS:
            return False
        raise ValueError(f"invalid boolean for {env}: {ev!r}")
    found, val = _lookup(cfg, section, key)
    if not found or val is None:
        return default
    if isinstance(val, bool):
        return val
    low = str(val).strip().lower()
    if low in _TRUE_STRS:
        return True
    if low in _FALSE_STRS:
        return False
    raise ValueError(f"invalid boolean for [{section}].{key}: {val!r}")


def cfg_int(
    cfg: dict[str, Any],
    section: str,
    key: str,
    default: int,
    *,
    env: str | None = None,
) -> int:
    ev = _env_value(env)
    if ev is not None:
        return int(ev)
    found, val = _lookup(cfg, section, key)
    if found and val is not None:
        return int(val)
    return default


def cfg_float(
    cfg: dict[str, Any],
    section: str,
    key: str,
    default: float,
    *,
    env: str | None = None,
) -> float:
    ev = _env_value(env)
    if ev is not None:
        return float(ev)
    found, val = _lookup(cfg, section, key)
    if found and val is not None:
        return float(val)
    return default


def cfg_list(
    cfg: dict[str, Any],
    section: str,
    key: str,
    default: tuple[str, ...] = (),
) -> tuple[str, ...]:
    found, val = _lookup(cfg, section, key)
    if not found or val is None:
        return default
    if isinstance(val, (list, tuple)):
        return tuple(str(x).strip() for x in val if str(x).strip())
    if isinstance(val, str) and val.strip():
        return (val.strip(),)
    return default


def agent_section(cfg: dict[str, Any], name: str) -> dict[str, Any]:
    """Return [agents.<name>] dict (or empty dict when absent)."""
    agents = cfg.get("agents")
    if isinstance(agents, dict):
        sec = agents.get(name.strip().lower())
        if isinstance(sec, dict):
            return sec
    return {}
