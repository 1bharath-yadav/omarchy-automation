"""Parse Hyprland Lua configs and maintain the keybindings knowledge cache."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re

KNOWLEDGE_DIR = Path(__file__).parent.parent / "knowledge"


def get_file_hash(filepath: Path) -> str:
    """Return SHA256 hex digest of ``filepath``."""
    if not filepath.exists():
        return ""
    hasher = hashlib.sha256()
    with open(filepath, "rb") as f:
        hasher.update(f.read())
    return hasher.hexdigest()


def _strip_quotes(s: str) -> str:
    s = s.strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in ('"', "'"):
        return s[1:-1]
    return s


def _scan_balanced_args(src: str, pos: int) -> tuple[list[str], int]:
    """Split top-level call arguments inside balanced parentheses."""
    args: list[str] = []
    depth = 0
    buf: list[str] = []
    quote = None
    i = pos
    n = len(src)
    while i < n:
        c = src[i]
        if quote:
            buf.append(c)
            if c == quote and src[i - 1] != "\\":
                quote = None
            i += 1
            continue
        if c in ('"', "'"):
            quote = c
            buf.append(c)
        elif c in "([{":
            depth += 1
            buf.append(c)
        elif c in ")]}":
            if depth == 0:
                if buf:
                    args.append("".join(buf))
                return args, i + 1
            depth -= 1
            buf.append(c)
        elif c == "," and depth == 0:
            args.append("".join(buf))
            buf = []
        else:
            buf.append(c)
        i += 1
    return args, i


def extract_lua_binds(content: str) -> list[dict]:
    """Extract ``hl.bind(...)``, ``o.bind(...)``, and ``o.bind_hold(...)`` bindings."""
    binds: list[dict] = []
    needles = ("hl.bind(", "o.bind(", "o.bind_hold(")
    i = 0
    n = len(content)
    while i < n:
        best_idx = -1
        best_needle = ""
        for needle in needles:
            pos = content.find(needle, i)
            if pos != -1 and (best_idx == -1 or pos < best_idx):
                if pos == 0 or not (content[pos - 1].isalnum() or content[pos - 1] == "_"):
                    best_idx = pos
                    best_needle = needle
        if best_idx == -1:
            break

        j = best_idx + len(best_needle)
        args, end = _scan_balanced_args(content, j)
        i = end
        if not args:
            continue

        keys = _strip_quotes(args[0])
        if best_needle == "hl.bind(":
            action = args[1].strip() if len(args) > 1 else ""
            opts = args[2] if len(args) > 2 else ""
            desc = ""
            if opts:
                m = re.search(r'description\s*=\s*"([^"]+)"', opts)
                if m:
                    desc = m.group(1)
            binds.append({"keys": keys, "action": action, "description": desc})
        elif best_needle == "o.bind(":
            desc = _strip_quotes(args[1]) if len(args) > 1 else ""
            action = _strip_quotes(args[2]) if len(args) > 2 else ""
            binds.append({"keys": keys, "action": action, "description": desc})
        elif best_needle == "o.bind_hold(":
            press_desc = _strip_quotes(args[1]) if len(args) > 1 else ""
            press_act = _strip_quotes(args[2]) if len(args) > 2 else ""
            rel_desc = _strip_quotes(args[3]) if len(args) > 3 else ""
            rel_act = _strip_quotes(args[4]) if len(args) > 4 else ""
            binds.append({
                "keys": keys,
                "action": f"press: {press_act}; release: {rel_act}".strip(),
                "description": f"{press_desc} / {rel_desc}".strip(" /"),
            })
    return binds


def learn_configs() -> dict:
    """Parse Hyprland configs and rebuild knowledge cache when changed."""
    KNOWLEDGE_DIR.mkdir(parents=True, exist_ok=True)
    cache_file = KNOWLEDGE_DIR / "cache.json"
    cache: dict = {}
    if cache_file.exists():
        with open(cache_file, "r") as f:
            cache = json.load(f)

    hypr_dir = Path(os.path.expanduser("~/.config/hypr"))
    lua_files = sorted(hypr_dir.rglob("*.lua")) if hypr_dir.is_dir() else []
    current_hashes = {str(f): get_file_hash(f) for f in lua_files}

    if cache.get("hashes") == current_hashes:
        return {"ok": True, "updated": False, "file_count": len(lua_files), "reason": "configs unchanged"}

    all_binds = []
    for f in lua_files:
        all_binds.extend(extract_lua_binds(f.read_text(errors="ignore")))

    with open(KNOWLEDGE_DIR / "keybindings.json", "w") as f:
        json.dump(all_binds, f, indent=2)

    cache["hashes"] = current_hashes
    with open(cache_file, "w") as f:
        json.dump(cache, f, indent=2)
    return {"ok": True, "updated": True, "bind_count": len(all_binds), "file_count": len(lua_files)}
