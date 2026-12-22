"""Safe check/backup/merge helper for Wayscriber clean-overlay config.toml."""

from __future__ import annotations

import os
import re
import shutil
import time
import tomllib
from pathlib import Path
from typing import Any

CLEAN_OVERLAY_SPEC: dict[str, dict[str, Any]] = {
    "ui": {
        "show_status_bar": False,
        "show_onboarding_hints": False,
        "show_light_mode_toasts": False,
    },
    "ui.toolbar": {
        "show_tool_preview": False,
        "top_display_mode": "micro",
    },
    "drawing": {
        "pen_smoothing": 0,
    },
    "presenter_mode": {
        "hide_status_bar": True,
        "hide_toolbars": True,
        "hide_tool_preview": True,
        "toolbar_mode": "hidden",
        "close_help_overlay": True,
        "enable_click_highlight": False,
        "enable_input_hud": False,
        "tool_behavior": "keep",
        "show_toast": False,
    },
}

_SECTION_RE = re.compile(r"^\s*\[([^\[\]]+)\]\s*(?:#.*)?$")
_KEY_RE = re.compile(r"^(\s*)([A-Za-z0-9_-]+)(\s*=\s*)([^#\n]*)(.*)$")


def default_wayscriber_config_path() -> Path:
    cfg = os.environ.get("XDG_CONFIG_HOME")
    base = Path(cfg) if cfg else (Path.home() / ".config")
    return base / "wayscriber" / "config.toml"


def default_wayscriber_runtime_ui_path() -> Path:
    data = os.environ.get("XDG_DATA_HOME")
    base = Path(data) if data else (Path.home() / ".local" / "share")
    return base / "wayscriber" / "runtime-ui.toml"


def _fmt_toml_value(val: Any) -> str:
    if isinstance(val, bool):
        return "true" if val else "false"
    if isinstance(val, int):
        return str(val)
    if isinstance(val, str):
        escaped = val.replace("\\", "\\\\").replace('"', '\\"')
        return f'"{escaped}"'
    raise ValueError(f"unsupported TOML value type: {type(val).__name__}")


def _get_nested(data: dict[str, Any], section: str) -> dict[str, Any]:
    cur: Any = data
    for part in section.split("."):
        if not isinstance(cur, dict):
            return {}
        cur = cur.get(part)
    return cur if isinstance(cur, dict) else {}


def check_wayscriber_config(
    *,
    config_path: Path | None = None,
    runtime_ui_path: Path | None = None,
) -> dict[str, Any]:
    """Compare existing config.toml against CLEAN_OVERLAY_SPEC without modifying any file."""
    cfg = config_path or default_wayscriber_config_path()
    rt = runtime_ui_path or default_wayscriber_runtime_ui_path()
    runtime_exists = rt.is_file()
    if not cfg.is_file():
        missing = [f"{sec}.{k}" for sec, kv in CLEAN_OVERLAY_SPEC.items() for k in kv]
        return {
            "status": "missing",
            "config_path": str(cfg),
            "in_sync": False,
            "missing": missing,
            "mismatched": [],
            "runtime_ui_exists": runtime_exists,
            "runtime_ui_path": str(rt),
        }
    parsed = tomllib.loads(cfg.read_text(encoding="utf-8"))
    missing: list[str] = []
    mismatched: list[str] = []
    for sec, kv in CLEAN_OVERLAY_SPEC.items():
        table = _get_nested(parsed, sec)
        for k, expected in kv.items():
            if k not in table:
                missing.append(f"{sec}.{k}")
            elif table[k] != expected:
                mismatched.append(f"{sec}.{k}={table[k]!r} (want {expected!r})")
    in_sync = not missing and not mismatched
    return {
        "status": "ok" if in_sync else "drift",
        "config_path": str(cfg),
        "in_sync": in_sync,
        "missing": missing,
        "mismatched": mismatched,
        "runtime_ui_exists": runtime_exists,
        "runtime_ui_path": str(rt),
    }


def _merge_toml_text(text: str, spec: dict[str, dict[str, Any]]) -> str:
    """Update or insert required keys section-by-section while preserving unrelated lines/comments."""
    lines = text.splitlines()
    out: list[str] = []
    current_sec: str | None = None
    seen_secs: set[str] = set()
    written_keys: dict[str, set[str]] = {}

    def _flush_missing(sec: str | None) -> None:
        if not sec or sec not in spec:
            return
        done = written_keys.setdefault(sec, set())
        additions = [f"{k} = {_fmt_toml_value(v)}" for k, v in spec[sec].items() if k not in done]
        if additions:
            while out and not out[-1].strip():
                trailing = out.pop()
                # Keep one blank line separating sections after appended keys.
                out.extend(additions)
                out.append(trailing)
                break
            else:
                out.extend(additions)
            done.update(spec[sec].keys())

    for line in lines:
        sm = _SECTION_RE.match(line)
        if sm:
            _flush_missing(current_sec)
            current_sec = sm.group(1).strip()
            seen_secs.add(current_sec)
            out.append(line)
            continue
        if current_sec in spec:
            km = _KEY_RE.match(line)
            if km and km.group(2) in spec[current_sec]:
                key = km.group(2)
                done = written_keys.setdefault(current_sec, set())
                done.add(key)
                comment = km.group(5)
                suffix = f" {comment}" if comment and not comment.startswith(" ") else comment
                out.append(f"{km.group(1)}{key}{km.group(3)}{_fmt_toml_value(spec[current_sec][key])}{suffix}")
                continue
        out.append(line)

    _flush_missing(current_sec)

    for sec, kv in spec.items():
        if sec in seen_secs:
            continue
        if out and out[-1].strip():
            out.append("")
        out.append(f"[{sec}]")
        for k, v in kv.items():
            out.append(f"{k} = {_fmt_toml_value(v)}")
    return "\n".join(out) + "\n"


def apply_wayscriber_config(
    *,
    config_path: Path | None = None,
    runtime_ui_path: Path | None = None,
) -> dict[str, Any]:
    """Create a timestamped .bak copy (if file exists) and merge CLEAN_OVERLAY_SPEC into config.toml."""
    cfg = config_path or default_wayscriber_config_path()
    rt = runtime_ui_path or default_wayscriber_runtime_ui_path()
    cfg.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    backup_path: str | None = None
    if cfg.is_file():
        status = check_wayscriber_config(config_path=cfg, runtime_ui_path=rt)
        if status["in_sync"]:
            return {**status, "changed": False, "backup_path": None}
        ts = time.strftime("%Y%m%d-%H%M%S")
        bak = cfg.with_name(f"{cfg.name}.{ts}.bak")
        shutil.copy2(cfg, bak)
        backup_path = str(bak)
        merged = _merge_toml_text(cfg.read_text(encoding="utf-8"), CLEAN_OVERLAY_SPEC)
    else:
        merged = _merge_toml_text("", CLEAN_OVERLAY_SPEC)
    # Validate generated TOML before replacing target on disk.
    tomllib.loads(merged)
    tmp = cfg.with_suffix(".toml.tmp")
    tmp.write_text(merged, encoding="utf-8")
    os.replace(tmp, cfg)
    after = check_wayscriber_config(config_path=cfg, runtime_ui_path=rt)
    return {**after, "changed": True, "backup_path": backup_path}
