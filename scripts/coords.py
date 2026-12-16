"""Hyprland multi-monitor and Wayland/XWayland coordinate transforms."""

from __future__ import annotations

from typing import Optional


def monitor_logical_size(mon: dict) -> tuple[int, int]:
    """Return ``(width, height)`` in Hyprland global logical pixels."""
    w = int(mon.get("width", 0) or 0)
    h = int(mon.get("height", 0) or 0)
    scale = float(mon.get("scale", 1.0) or 1.0)
    transform = int(mon.get("transform", 0) or 0)
    if transform % 2 == 1:
        w, h = h, w
    if scale <= 0:
        scale = 1.0
    return round(w / scale), round(h / scale)


def monitor_logical_rect(mon: dict) -> tuple[int, int, int, int]:
    """Return monitor ``(x, y, width, height)`` in global logical coordinates."""
    lw, lh = monitor_logical_size(mon)
    return int(mon.get("x", 0) or 0), int(mon.get("y", 0) or 0), lw, lh


def monitor_physical_size(mon: dict) -> tuple[int, int]:
    """Return raw physical framebuffer ``(width, height)`` adjusted for transform."""
    w = int(mon.get("width", 0) or 0)
    h = int(mon.get("height", 0) or 0)
    if int(mon.get("transform", 0) or 0) % 2 == 1:
        w, h = h, w
    return w, h


def find_monitor_for_point(x: float, y: float, monitors: list[dict]) -> Optional[dict]:
    """Find the monitor whose logical rect contains global point ``(x, y)``."""
    for mon in monitors or []:
        if mon.get("disabled"):
            continue
        mx, my, mw, mh = monitor_logical_rect(mon)
        if mx <= x < mx + mw and my <= y < my + mh:
            return mon
    for mon in monitors or []:
        if mon.get("focused") and not mon.get("disabled"):
            return mon
    return monitors[0] if monitors else None


def find_monitor_for_rect(rect: tuple[int, int, int, int], monitors: list[dict]) -> Optional[dict]:
    """Find the monitor containing the center of ``(x, y, w, h)``."""
    rx, ry, rw, rh = rect
    return find_monitor_for_point(rx + rw / 2.0, ry + rh / 2.0, monitors)


def global_to_monitor_local(x: float, y: float, mon: dict) -> tuple[float, float]:
    """Convert global logical coordinates into monitor-local logical coordinates."""
    return x - float(mon.get("x", 0) or 0), y - float(mon.get("y", 0) or 0)


def monitor_local_to_global(lx: float, ly: float, mon: dict) -> tuple[float, float]:
    """Convert monitor-local logical coordinates into global logical coordinates."""
    return lx + float(mon.get("x", 0) or 0), ly + float(mon.get("y", 0) or 0)


def logical_to_physical(lx: float, ly: float, mon: dict) -> tuple[int, int]:
    """Convert global logical point ``(lx, ly)`` to physical pixels on ``mon``."""
    scale = float(mon.get("scale", 1.0) or 1.0)
    mx = float(mon.get("x", 0) or 0)
    my = float(mon.get("y", 0) or 0)
    return round((lx - mx) * scale), round((ly - my) * scale)


def physical_to_logical(px: float, py: float, mon: dict) -> tuple[int, int]:
    """Convert physical pixels on ``mon`` back to global logical coordinates."""
    scale = float(mon.get("scale", 1.0) or 1.0)
    if scale <= 0:
        scale = 1.0
    mx = float(mon.get("x", 0) or 0)
    my = float(mon.get("y", 0) or 0)
    return round(mx + px / scale), round(my + py / scale)


def client_logical_bounds(client: dict, monitors: list[dict] | None = None) -> Optional[list[int]]:
    """Return ``[x, y, w, h]`` in global logical coords for a Hyprland client."""
    at = client.get("at")
    size = client.get("size")
    if not isinstance(at, list) or not isinstance(size, list) or len(at) < 2 or len(size) < 2:
        return None
    x, y, w, h = int(at[0]), int(at[1]), int(size[0]), int(size[1])
    if w <= 0 or h <= 0:
        return None
    # Note: Hyprland >= 0.40 reports logical `at`/`size` directly for Wayland clients;
    # XWayland with fractional scaling without force_zero_scaling scales via client metadata.
    if client.get("xwayland") and monitors:
        mon_id = client.get("monitor")
        mon = next((m for m in monitors if m.get("id") == mon_id), None)
        if mon is not None:
            lw, lh = monitor_logical_size(mon)
            pw, ph = monitor_physical_size(mon)
            scale = float(mon.get("scale", 1.0) or 1.0)
            if scale > 1.0 and (w > lw or h > lh) and (pw >= w and ph >= h):
                return [x, y, round(w / scale), round(h / scale)]
    return [x, y, w, h]


def rects_intersect(
    a: tuple[int, int, int, int], b: tuple[int, int, int, int]
) -> Optional[tuple[int, int, int, int]]:
    """Return intersection ``(x, y, w, h)`` of two rectangles, or ``None``."""
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    x1 = max(ax, bx)
    y1 = max(ay, by)
    x2 = min(ax + aw, bx + bw)
    y2 = min(ay + ah, by + bh)
    if x2 <= x1 or y2 <= y1:
        return None
    return x1, y1, x2 - x1, y2 - y1
