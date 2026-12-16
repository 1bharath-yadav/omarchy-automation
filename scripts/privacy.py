"""Privacy filtering, pycairo screenshot redaction, and TOCTOU epoch checks."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Iterable, Optional

import cairo

import coords

DEFAULT_BLOCKLIST: tuple[str, ...] = (
    "bitwarden",
    "1password",
    "keepass",
    "keepassxc",
    "lastpass",
    "dashlane",
    "proton pass",
    "authenticator",
    "polkit",
    "pinentry",
    "ssh-askpass",
    "seahorse",
    "gnome-keyring",
    "kwallet",
    "incognito",
    "private browsing",
    "bank",
)

SECRET_TITLE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?:^|[/\s])\.env(?:\.[a-z0-9_-]+)?(?:\s|$)", re.I),
    re.compile(r"\bid_(?:rsa|ed25519|ecdsa)\b", re.I),
    re.compile(r"\b(?:seed phrase|recovery phrase|private key|passkey)\b", re.I),
    re.compile(r"\bsecrets?\.(?:ya?ml|json|toml|env)\b", re.I),
)

CLIPBOARD_SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"),
    re.compile(r"^(?:gh[pousr]_[A-Za-z0-9_]{20,}|sk-(?:proj-|ant-)?[A-Za-z0-9_-]{20,})$", re.M),
)


def matches_sensitive_label(
    text: str | None,
    blocklist: Iterable[str] = DEFAULT_BLOCKLIST,
) -> bool:
    """Return True if ``text`` matches the window/layer privacy blocklist or secret patterns."""
    if not text:
        return False
    low = text.lower()
    if any(token.lower() in low for token in blocklist):
        return True
    return any(pat.search(text) for pat in SECRET_TITLE_PATTERNS)


def is_client_sensitive(client: dict, blocklist: Iterable[str] = DEFAULT_BLOCKLIST) -> bool:
    """Check a Hyprland client's class, initialClass, title, and initialTitle."""
    if not client or not client.get("mapped", True):
        return False
    for key in ("class", "initialClass", "title", "initialTitle"):
        if matches_sensitive_label(str(client.get(key) or ""), blocklist=blocklist):
            return True
    return False


def is_layer_sensitive(layer: dict, blocklist: Iterable[str] = DEFAULT_BLOCKLIST) -> bool:
    """Check a Hyprland layer surface namespace."""
    if not layer:
        return False
    return matches_sensitive_label(str(layer.get("namespace") or ""), blocklist=blocklist)


def iter_layers(layers_json: dict | None) -> list[dict]:
    """Flatten ``hyprctl -j layers`` monitor/level nesting into layer objects."""
    if not isinstance(layers_json, dict):
        return []
    out: list[dict] = []
    for mon_name, mon_data in layers_json.items():
        if not isinstance(mon_data, dict):
            continue
        levels = mon_data.get("levels") or {}
        if not isinstance(levels, dict):
            continue
        for level_key, items in levels.items():
            if not isinstance(items, list):
                continue
            for item in items:
                if isinstance(item, dict):
                    entry = dict(item)
                    entry.setdefault("_monitor", mon_name)
                    entry.setdefault("_level", level_key)
                    out.append(entry)
    return out


def sensitive_rects_in_region(
    capture_rect: tuple[int, int, int, int],
    clients: list[dict] | None = None,
    layers_json: dict | None = None,
    *,
    active_workspaces: set[int] | None = None,
    monitors: list[dict] | None = None,
    blocklist: Iterable[str] = DEFAULT_BLOCKLIST,
) -> list[tuple[int, int, int, int]]:
    """Return global logical redaction rectangles intersecting ``capture_rect``."""
    redactions: list[tuple[int, int, int, int]] = []

    for c in clients or []:
        ws_id = (c.get("workspace") or {}).get("id")
        if active_workspaces is not None and ws_id not in active_workspaces:
            continue
        if not is_client_sensitive(c, blocklist=blocklist):
            continue
        bounds = coords.client_logical_bounds(c, monitors)
        if not bounds:
            continue
        hit = coords.rects_intersect(capture_rect, (bounds[0], bounds[1], bounds[2], bounds[3]))
        if hit:
            redactions.append(hit)

    for layer in iter_layers(layers_json):
        if not is_layer_sensitive(layer, blocklist=blocklist):
            continue
        lx = int(layer.get("x", 0) or 0)
        ly = int(layer.get("y", 0) or 0)
        lw = int(layer.get("w", 0) or 0)
        lh = int(layer.get("h", 0) or 0)
        if lw <= 0 or lh <= 0:
            continue
        hit = coords.rects_intersect(capture_rect, (lx, ly, lw, lh))
        if hit:
            redactions.append(hit)

    return redactions


def redact_png(
    png_path: str | Path,
    capture_rect: tuple[int, int, int, int],
    redaction_rects: list[tuple[int, int, int, int]],
) -> int:
    """Paint opaque redaction boxes onto ``png_path`` using system ``pycairo``."""
    if not redaction_rects:
        return 0
    path = Path(png_path)
    surface = cairo.ImageSurface.create_from_png(str(path))
    img_w = surface.get_width()
    img_h = surface.get_height()
    cap_x, cap_y, cap_w, cap_h = capture_rect
    if cap_w <= 0 or cap_h <= 0 or img_w <= 0 or img_h <= 0:
        return 0

    sx = img_w / float(cap_w)
    sy = img_h / float(cap_h)
    ctx = cairo.Context(surface)
    ctx.set_source_rgb(0.07, 0.07, 0.08)
    count = 0
    for rx, ry, rw, rh in redaction_rects:
        px = max(0.0, (rx - cap_x) * sx)
        py = max(0.0, (ry - cap_y) * sy)
        pw = max(1.0, rw * sx)
        ph = max(1.0, rh * sy)
        ctx.rectangle(px, py, pw, ph)
        ctx.fill()
        count += 1

    tmp_path = path.with_suffix(".redacting.png")
    surface.write_to_png(str(tmp_path))
    os.chmod(tmp_path, 0o600)
    os.replace(tmp_path, path)
    return count


def capture_epochs_match(
    pre_snapshot: dict,
    post_snapshot: dict,
) -> tuple[bool, Optional[str]]:
    """Verify TOCTOU epoch integrity across a frame capture."""
    if pre_snapshot.get("active_addr") != post_snapshot.get("active_addr"):
        return False, "active_window_changed_during_capture"
    if pre_snapshot.get("epoch") != post_snapshot.get("epoch"):
        return False, "window_epoch_changed_during_capture"
    if pre_snapshot.get("sensitive_set") != post_snapshot.get("sensitive_set"):
        return False, "sensitive_surface_changed_during_capture"
    return True, None


def is_clipboard_sensitive(
    text: str | None,
    focused_client: dict | None = None,
    blocklist: Iterable[str] = DEFAULT_BLOCKLIST,
) -> tuple[bool, Optional[str]]:
    """Determine whether clipboard read should be blocked for privacy."""
    if focused_client and is_client_sensitive(focused_client, blocklist=blocklist):
        return True, f"focused window is privacy-blocked ({focused_client.get('class') or focused_client.get('title')})"
    if text:
        for pat in CLIPBOARD_SECRET_PATTERNS:
            if pat.search(text):
                return True, "clipboard contains secret key or token material"
    return False, None
