"""Persistent reactive Hyprland window rules triggered on ``openwindow``."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import secrets
from typing import Any, Optional

import hyprland


def rules_path(custom_path: Path | None = None) -> Path:
    """Return ``$XDG_CONFIG_HOME/linux-automation/window_rules.json`` (or ``custom_path``)."""
    if custom_path is not None:
        return Path(custom_path)
    xdg_cfg = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(xdg_cfg) / "linux-automation" / "window_rules.json"


def _parse_int_pair(raw: Any, *, field_name: str, positive: bool = False) -> Optional[list[int]]:
    if raw is None or raw == "":
        return None
    if isinstance(raw, (list, tuple)):
        parts = list(raw)
    elif isinstance(raw, str):
        parts = [p for p in re.split(r"[\s,xX]+", raw.strip()) if p]
    else:
        raise ValueError(f"{field_name} must be a pair of integers")
    if len(parts) != 2:
        raise ValueError(f"{field_name} must contain exactly 2 integers (e.g. '800x600' or '100 200')")
    vals = [int(parts[0]), int(parts[1])]
    if positive and (vals[0] <= 0 or vals[1] <= 0):
        raise ValueError(f"{field_name} dimensions must be > 0")
    return vals


def normalize_rule(raw: dict[str, Any]) -> dict[str, Any]:
    """Validate and normalize a reactive window rule dictionary."""
    if not isinstance(raw, dict):
        raise ValueError("rule must be an object")

    rule_id = str(raw.get("id") or "").strip() or f"r_{secrets.token_hex(4)}"
    class_pat = str(raw.get("class_pattern") or raw.get("class") or "").strip() or None
    title_pat = str(raw.get("title_pattern") or raw.get("title") or "").strip() or None
    ws_pat = str(raw.get("workspace_pattern") or raw.get("on_workspace") or "").strip() or None

    if not class_pat and not title_pat:
        raise ValueError("At least one of class_pattern or title_pattern is required")

    float_val = raw.get("float")
    if float_val is not None:
        float_val = bool(float_val)
    center_val = bool(raw.get("center", False))
    pin_val = bool(raw.get("pin", False))
    workspace_val = str(raw.get("workspace") or "").strip() or None
    silent_val = bool(raw.get("silent", True))
    size_val = _parse_int_pair(raw.get("size"), field_name="size", positive=True)
    move_val = _parse_int_pair(raw.get("move_pixel"), field_name="move_pixel", positive=False)
    fs_raw = str(raw.get("fullscreen") or "").strip().lower() or None
    if fs_raw is not None and fs_raw not in ("fullscreen", "maximized"):
        raise ValueError("fullscreen must be 'fullscreen' or 'maximized'")
    focus_val = bool(raw.get("focus", False))

    has_action = any([
        float_val is not None,
        center_val,
        pin_val,
        workspace_val is not None,
        size_val is not None,
        move_val is not None,
        fs_raw is not None,
        focus_val,
    ])
    if not has_action:
        raise ValueError("At least one action (float, center, pin, workspace, size, move_pixel, fullscreen, focus) is required")

    return {
        "id": rule_id,
        "enabled": bool(raw.get("enabled", True)),
        "class_pattern": class_pat,
        "title_pattern": title_pat,
        "workspace_pattern": ws_pat,
        "float": float_val,
        "center": center_val,
        "pin": pin_val,
        "workspace": workspace_val,
        "silent": silent_val,
        "size": size_val,
        "move_pixel": move_val,
        "fullscreen": fs_raw,
        "focus": focus_val,
    }


def load_rules(custom_path: Path | None = None) -> list[dict[str, Any]]:
    """Load persisted rules from disk, skipping malformed entries safely."""
    path = rules_path(custom_path)
    if not path.exists():
        return []
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    raw_list = loaded.get("rules") if isinstance(loaded, dict) else loaded
    if not isinstance(raw_list, list):
        return []
    out: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for item in raw_list:
        try:
            norm = normalize_rule(item)
        except ValueError:
            continue
        if norm["id"] in seen_ids:
            continue
        seen_ids.add(norm["id"])
        out.append(norm)
    return out


def save_rules(rules: list[dict[str, Any]], custom_path: Path | None = None) -> Path:
    """Atomically persist normalized rules to ``window_rules.json`` with ``0600`` mode."""
    path = rules_path(custom_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path.parent, 0o700)
    except OSError:
        pass
    payload = {"version": 1, "rules": [normalize_rule(r) for r in rules]}
    tmp_path = path.with_suffix(f".tmp.{os.getpid()}")
    tmp_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.chmod(tmp_path, 0o600)
    os.replace(tmp_path, path)
    return path


def _pattern_matches(pattern: str | None, value: str) -> bool:
    if not pattern:
        return True
    try:
        return re.search(pattern, value, re.IGNORECASE) is not None
    except re.error:
        return pattern.lower() in value.lower()


def parse_openwindow_payload(ev_data: str) -> tuple[str, str, str, str]:
    """Parse Hyprland ``openwindow>>ADDR,WS,CLASS,TITLE`` payload safely."""
    parts = (ev_data or "").split(",", 3)
    raw_addr = parts[0].strip() if len(parts) > 0 else ""
    ws_name = parts[1].strip() if len(parts) > 1 else ""
    win_class = parts[2].strip() if len(parts) > 2 else ""
    win_title = parts[3].strip() if len(parts) > 3 else ""
    return hyprland.normalize_address(raw_addr), ws_name, win_class, win_title


def rule_matches(rule: dict[str, Any], *, win_class: str, win_title: str, workspace: str = "") -> bool:
    """Return ``True`` if an enabled rule matches the opened window metadata."""
    if not rule.get("enabled", True):
        return False
    if rule.get("class_pattern") and not _pattern_matches(rule["class_pattern"], win_class):
        return False
    if rule.get("title_pattern") and not _pattern_matches(rule["title_pattern"], win_title):
        return False
    if rule.get("workspace_pattern") and not _pattern_matches(rule["workspace_pattern"], workspace):
        return False
    return True


def build_batch_commands(rule: dict[str, Any], addr: str) -> list[str]:
    """Build Hyprland/Hyprlua dispatcher commands for ``rule`` targeting ``addr``."""
    norm = hyprland.normalize_address(addr)
    if not norm:
        return []
    win_sel = f"address:{norm}"
    q_win = hyprland._lua_quote(win_sel)
    cmds: list[str] = []

    if rule.get("float") is not None:
        act = "on" if rule["float"] else "off"
        cmds.append(f'hl.dsp.window.float({{ action = "{act}", window = "{q_win}" }})')
    if rule.get("size"):
        w, h = int(rule["size"][0]), int(rule["size"][1])
        cmds.append(f'hl.dsp.window.resize({{ x = {w}, y = {h}, relative = false, window = "{q_win}" }})')
    if rule.get("move_pixel"):
        px, py = int(rule["move_pixel"][0]), int(rule["move_pixel"][1])
        cmds.append(f'hl.dsp.window.move({{ x = {px}, y = {py}, relative = false, window = "{q_win}" }})')
    elif rule.get("center"):
        cmds.append(f'hl.dsp.window.center({{ window = "{q_win}" }})')
    if rule.get("pin"):
        cmds.append(f"pin {win_sel}")
    if rule.get("workspace"):
        ws = hyprland._lua_quote(str(rule["workspace"]))
        follow = "false" if rule.get("silent", True) else "true"
        cmds.append(f'hl.dsp.window.move({{ workspace = "{ws}", follow = {follow}, window = "{q_win}" }})')
    if rule.get("fullscreen") in ("fullscreen", "maximized"):
        cmds.append(f'hl.dsp.window.fullscreen({{ mode = "{rule["fullscreen"]}", action = "set", window = "{q_win}" }})')
    if rule.get("focus"):
        cmds.append(f'hl.dsp.focus({{ window = "{q_win}" }})')

    return cmds


def summarize_rule(rule: dict[str, Any]) -> dict[str, Any]:
    """Return rule dict enriched with compact AXI ``match`` and ``actions`` summary fields."""
    match_parts: list[str] = []
    if rule.get("class_pattern"):
        match_parts.append(f"class~{rule['class_pattern']}")
    if rule.get("title_pattern"):
        match_parts.append(f"title~{rule['title_pattern']}")
    if rule.get("workspace_pattern"):
        match_parts.append(f"on_ws~{rule['workspace_pattern']}")

    act_parts: list[str] = []
    if rule.get("float") is True:
        act_parts.append("float")
    elif rule.get("float") is False:
        act_parts.append("tile")
    if rule.get("size"):
        act_parts.append(f"size={rule['size'][0]}x{rule['size'][1]}")
    if rule.get("move_pixel"):
        act_parts.append(f"move={rule['move_pixel'][0]},{rule['move_pixel'][1]}")
    elif rule.get("center"):
        act_parts.append("center")
    if rule.get("pin"):
        act_parts.append("pin")
    if rule.get("workspace"):
        suffix = "(silent)" if rule.get("silent", True) else ""
        act_parts.append(f"ws={rule['workspace']}{suffix}")
    if rule.get("fullscreen"):
        act_parts.append(str(rule["fullscreen"]))
    if rule.get("focus"):
        act_parts.append("focus")

    out = dict(rule)
    out["match"] = " ".join(match_parts)
    out["actions"] = ",".join(act_parts)
    return out
