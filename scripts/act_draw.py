"""Pure-stdlib direct-canvas shape & SVG path builder for `oa act draw` (full annotate_geom parity)."""

from __future__ import annotations

import math
from typing import Any

from annotate_geom import (
    chaikin_smooth,
    elliptical_arc,
    fit_subpaths_to_box,
    flatten_cubic_adaptive,
    flatten_quad_adaptive,
    parse_svg_path,
    regular_polygon,
)

DRAW_SHAPES = ("circle", "ellipse", "rect", "line", "arrow", "poly", "polyline", "bezier", "arc", "path")


def _box_center_radii(box: tuple[float, float, float, float]) -> tuple[float, float, float, float]:
    bx, by, bw, bh = box
    return bx + bw * 0.5, by + bh * 0.5, max(1.0, bw * 0.5), max(1.0, bh * 0.5)


def _arrow_subpaths(
    p0: tuple[float, float],
    p1: tuple[float, float],
    *,
    head_len: float | None = None,
) -> list[list[tuple[float, float]]]:
    dx, dy = p1[0] - p0[0], p1[1] - p0[1]
    length = math.hypot(dx, dy)
    if length < 1e-6:
        raise ValueError("arrow start and end points must differ")
    ang = math.atan2(dy, dx)
    hlen = float(head_len) if head_len is not None else max(10.0, min(28.0, length * 0.18))
    spread = math.radians(28.0)
    left = (p1[0] - hlen * math.cos(ang - spread), p1[1] - hlen * math.sin(ang - spread))
    right = (p1[0] - hlen * math.cos(ang + spread), p1[1] - hlen * math.sin(ang + spread))
    return [[p0, p1], [left, p1, right]]


def _parse_points(points: list[tuple[float, float]] | list[list[float]] | None) -> list[tuple[float, float]]:
    if not points:
        return []
    out: list[tuple[float, float]] = []
    for p in points:
        if len(p) != 2:
            raise ValueError("each point must be [x, y]")
        out.append((float(p[0]), float(p[1])))
    return out


def build_draw_subpaths(
    shape: str,
    *,
    box: tuple[float, float, float, float] | None = None,
    center: tuple[float, float] | None = None,
    radius: float | None = None,
    rx: float | None = None,
    ry: float | None = None,
    sides: int = 5,
    rotation_deg: float = -90.0,
    start_deg: float = 0.0,
    end_deg: float = 180.0,
    from_xy: tuple[float, float] | None = None,
    to_xy: tuple[float, float] | None = None,
    points: list[tuple[float, float]] | list[list[float]] | None = None,
    closed: bool = True,
    svg_d: str | None = None,
    smooth_iters: int = 0,
) -> list[list[tuple[float, float]]]:
    """Build logical-screen polylines for a direct-canvas draw command."""
    kind = (shape or "").strip().lower()
    aliases = {"square": "rect", "rectangle": "rect", "box": "rect", "polygon": "poly", "pen": "polyline"}
    kind = aliases.get(kind, kind)
    pts = _parse_points(points)

    if kind == "path":
        d = (svg_d or "").strip()
        if not d:
            raise ValueError("draw path requires non-empty --d SVG path string")
        sps = parse_svg_path(d, adaptive=True)
        if not sps:
            raise ValueError("SVG path produced no strokes")
        if box is not None:
            bx, by, bw, bh = box
            sps = fit_subpaths_to_box(sps, (round(bx), round(by), round(bw), round(bh)))
        return [chaikin_smooth(sp, smooth_iters) if smooth_iters > 0 else sp for sp in sps]

    if kind == "polyline":
        if len(pts) < 2:
            raise ValueError("draw polyline requires at least 2 points in --points")
        iters = smooth_iters if smooth_iters > 0 else (2 if shape.strip().lower() == "pen" else 0)
        return [chaikin_smooth(pts, iters) if iters > 0 else pts]

    if kind == "bezier":
        if len(pts) == 3:
            return [[pts[0], *flatten_quad_adaptive(pts[0], pts[1], pts[2])]]
        if len(pts) == 4:
            return [[pts[0], *flatten_cubic_adaptive(pts[0], pts[1], pts[2], pts[3])]]
        raise ValueError("draw bezier requires 3 (quadratic) or 4 (cubic) points in --points")

    if kind in ("line", "arrow"):
        if from_xy is not None and to_xy is not None:
            p0, p1 = (float(from_xy[0]), float(from_xy[1])), (float(to_xy[0]), float(to_xy[1]))
        elif box is not None:
            bx, by, bw, bh = box
            p0, p1 = (bx, by + bh * 0.5), (bx + bw, by + bh * 0.5)
        else:
            raise ValueError(f"draw {kind} requires --from/--to or --box")
        return [[p0, p1]] if kind == "line" else _arrow_subpaths(p0, p1)

    if kind == "rect":
        if box is not None:
            bx, by, bw, bh = box
        elif center is not None and (radius is not None or rx is not None):
            cx, cy = center
            hw = float(rx if rx is not None else radius)
            hh = float(ry if ry is not None else hw)
            bx, by, bw, bh = cx - hw, cy - hh, hw * 2.0, hh * 2.0
        else:
            raise ValueError("draw rect requires --box or --center with --radius")
        if bw <= 0 or bh <= 0:
            raise ValueError("rect width and height must be > 0")
        return [[(bx, by), (bx + bw, by), (bx + bw, by + bh), (bx, by + bh), (bx, by)]]

    if kind == "poly" and pts:
        if len(pts) < 2:
            raise ValueError("draw poly with --points requires at least 2 vertices")
        if closed and pts[0] != pts[-1]:
            pts.append(pts[0])
        return [pts]

    if kind in ("circle", "ellipse", "poly", "arc"):
        if center is not None:
            cx, cy = float(center[0]), float(center[1])
            def_rx = def_ry = float(radius) if radius is not None else 80.0
        elif box is not None:
            cx, cy, def_rx, def_ry = _box_center_radii(box)
        else:
            raise ValueError(f"draw {kind} requires --center/--radius or --box")

        eff_rx = float(rx if rx is not None else (radius if radius is not None else def_rx))
        eff_ry = float(ry if ry is not None else (radius if radius is not None else def_ry))
        if kind == "circle":
            r = float(radius) if radius is not None else min(eff_rx, eff_ry)
            return [elliptical_arc(cx, cy, r, r, 0.0, 360.0, max_angle_step_deg=5.0)]
        if kind == "ellipse":
            return [elliptical_arc(cx, cy, eff_rx, eff_ry, 0.0, 360.0, max_angle_step_deg=5.0)]
        if kind == "arc":
            return [elliptical_arc(cx, cy, eff_rx, eff_ry, float(start_deg), float(end_deg), max_angle_step_deg=5.0)]
        r = float(radius) if radius is not None else min(eff_rx, eff_ry)
        if not math.isfinite(r) or r <= 0:
            raise ValueError("polygon radius must be > 0")
        return [regular_polygon(cx, cy, r, int(sides), float(rotation_deg))]

    raise ValueError(f"unknown draw shape {shape!r}; expected {'|'.join(DRAW_SHAPES)}")


def default_shape_box(win: Any) -> tuple[float, float, float, float]:
    """Compute a centered inner box inside a window for omitted --box/--center."""
    side = max(120.0, min(win.w, win.h) * 0.42)
    return (
        float(win.x + (win.w - side) * 0.5),
        float(win.y + (win.h - side) * 0.5),
        side,
        side,
    )
