"""Pure-stdlib geometry builders, SVG path parser, and Minimum Jerk trajectory sampler."""

from __future__ import annotations

import math
import random
import re
from dataclasses import dataclass
from typing import Any

SPEED_PX_PER_SEC: dict[str, tuple[float, float]] = {
    "fast": (1800.0, 0.025),
    "normal": (900.0, 0.06),
    "slow": (450.0, 0.12),
}

_SVG_CMD_RE = re.compile(r"[MmLlHhVvCcSsQqTtAaZz]")
_NUM_RE = re.compile(r"[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?")


@dataclass(frozen=True)
class TimedPoint:
    x: int
    y: int
    dt: float


def _lerp_pt(a: tuple[float, float], b: tuple[float, float], t: float) -> tuple[float, float]:
    return (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t)


def flatten_quad(
    p0: tuple[float, float],
    p1: tuple[float, float],
    p2: tuple[float, float],
    *,
    max_step_px: float = 4.0,
) -> list[tuple[float, float]]:
    hull = math.hypot(p1[0] - p0[0], p1[1] - p0[1]) + math.hypot(p2[0] - p1[0], p2[1] - p1[1])
    steps = max(4, min(64, math.ceil(hull / max(1.0, max_step_px))))
    pts: list[tuple[float, float]] = []
    for i in range(1, steps + 1):
        t = i / steps
        mt = 1.0 - t
        pts.append((mt * mt * p0[0] + 2 * mt * t * p1[0] + t * t * p2[0], mt * mt * p0[1] + 2 * mt * t * p1[1] + t * t * p2[1]))
    return pts


def flatten_cubic(
    p0: tuple[float, float],
    p1: tuple[float, float],
    p2: tuple[float, float],
    p3: tuple[float, float],
    *,
    max_step_px: float = 4.0,
) -> list[tuple[float, float]]:
    hull = (
        math.hypot(p1[0] - p0[0], p1[1] - p0[1])
        + math.hypot(p2[0] - p1[0], p2[1] - p1[1])
        + math.hypot(p3[0] - p2[0], p3[1] - p2[1])
    )
    steps = max(6, min(96, math.ceil(hull / max(1.0, max_step_px))))
    pts: list[tuple[float, float]] = []
    for i in range(1, steps + 1):
        t = i / steps
        mt = 1.0 - t
        x = (mt**3) * p0[0] + 3 * (mt**2) * t * p1[0] + 3 * mt * (t**2) * p2[0] + (t**3) * p3[0]
        y = (mt**3) * p0[1] + 3 * (mt**2) * t * p1[1] + 3 * mt * (t**2) * p2[1] + (t**3) * p3[1]
        pts.append((x, y))
    return pts


def _point_line_dist(pt: tuple[float, float], a: tuple[float, float], b: tuple[float, float]) -> float:
    dx, dy = b[0] - a[0], b[1] - a[1]
    denom = math.hypot(dx, dy)
    if denom < 1e-9:
        return math.hypot(pt[0] - a[0], pt[1] - a[1])
    return abs(dy * pt[0] - dx * pt[1] + b[0] * a[1] - b[1] * a[0]) / denom


def flatten_quad_adaptive(
    p0: tuple[float, float],
    p1: tuple[float, float],
    p2: tuple[float, float],
    *,
    flatness_px: float = 0.35,
    max_depth: int = 8,
) -> list[tuple[float, float]]:
    """Curvature-adaptive De Casteljau quadratic Bezier flattener (excludes p0, includes p2)."""
    out: list[tuple[float, float]] = []

    def _subdivide(
        a: tuple[float, float],
        b: tuple[float, float],
        c: tuple[float, float],
        depth: int,
    ) -> None:
        if depth >= max_depth or _point_line_dist(b, a, c) <= flatness_px:
            out.append(c)
            return
        ab = _lerp_pt(a, b, 0.5)
        bc = _lerp_pt(b, c, 0.5)
        mid = _lerp_pt(ab, bc, 0.5)
        _subdivide(a, ab, mid, depth + 1)
        _subdivide(mid, bc, c, depth + 1)

    _subdivide(p0, p1, p2, 0)
    return out


def flatten_cubic_adaptive(
    p0: tuple[float, float],
    p1: tuple[float, float],
    p2: tuple[float, float],
    p3: tuple[float, float],
    *,
    flatness_px: float = 0.35,
    max_depth: int = 8,
) -> list[tuple[float, float]]:
    """Curvature-adaptive De Casteljau cubic Bezier flattener (excludes p0, includes p3)."""
    out: list[tuple[float, float]] = []

    def _subdivide(
        a: tuple[float, float],
        b: tuple[float, float],
        c: tuple[float, float],
        d: tuple[float, float],
        depth: int,
    ) -> None:
        err = max(_point_line_dist(b, a, d), _point_line_dist(c, a, d))
        if depth >= max_depth or err <= flatness_px:
            out.append(d)
            return
        ab = _lerp_pt(a, b, 0.5)
        bc = _lerp_pt(b, c, 0.5)
        cd = _lerp_pt(c, d, 0.5)
        abc = _lerp_pt(ab, bc, 0.5)
        bcd = _lerp_pt(bc, cd, 0.5)
        mid = _lerp_pt(abc, bcd, 0.5)
        _subdivide(a, ab, abc, mid, depth + 1)
        _subdivide(mid, bcd, cd, d, depth + 1)

    _subdivide(p0, p1, p2, p3, 0)
    return out


def svg_arc_to_points(
    x1: float,
    y1: float,
    rx: float,
    ry: float,
    phi_deg: float,
    large_arc: int,
    sweep: int,
    x2: float,
    y2: float,
    *,
    max_angle_step: float = math.pi / 36.0,
) -> list[tuple[float, float]]:
    """SVG Appendix B.2.4 endpoint-to-center arc conversion with lambda > 1 radii clamping."""
    if (x1 == x2 and y1 == y2) or rx == 0.0 or ry == 0.0:
        return [(x2, y2)]
    rx, ry = abs(rx), abs(ry)
    phi = math.radians(phi_deg % 360.0)
    cos_p, sin_p = math.cos(phi), math.sin(phi)
    dx, dy = (x1 - x2) * 0.5, (y1 - y2) * 0.5
    x1p = cos_p * dx + sin_p * dy
    y1p = -sin_p * dx + cos_p * dy
    lam = (x1p * x1p) / (rx * rx) + (y1p * y1p) / (ry * ry)
    if lam > 1.0:
        scale = math.sqrt(lam)
        rx *= scale
        ry *= scale
    rx2, ry2 = rx * rx, ry * ry
    x1p2, y1p2 = x1p * x1p, y1p * y1p
    num = max(0.0, rx2 * ry2 - rx2 * y1p2 - ry2 * x1p2)
    den = rx2 * y1p2 + ry2 * x1p2
    coef = math.sqrt(num / den) if den > 1e-12 else 0.0
    if bool(large_arc) == bool(sweep):
        coef = -coef
    cxp = coef * (rx * y1p) / ry
    cyp = -coef * (ry * x1p) / rx
    cx = cos_p * cxp - sin_p * cyp + (x1 + x2) * 0.5
    cy = sin_p * cxp + cos_p * cyp + (y1 + y2) * 0.5

    def vec_angle(ux: float, uy: float, vx: float, vy: float) -> float:
        dot = ux * vx + uy * vy
        mag = math.hypot(ux, uy) * math.hypot(vx, vy)
        ang = math.acos(max(-1.0, min(1.0, dot / mag))) if mag > 1e-12 else 0.0
        return -ang if (ux * vy - uy * vx) < 0 else ang

    ux, uy = (x1p - cxp) / rx, (y1p - cyp) / ry
    vx, vy = (-x1p - cxp) / rx, (-y1p - cyp) / ry
    theta1 = vec_angle(1.0, 0.0, ux, uy)
    dtheta = vec_angle(ux, uy, vx, vy)
    if not sweep and dtheta > 0:
        dtheta -= 2.0 * math.pi
    elif sweep and dtheta < 0:
        dtheta += 2.0 * math.pi
    steps = max(2, math.ceil(abs(dtheta) / max_angle_step))
    pts: list[tuple[float, float]] = []
    for i in range(1, steps):
        ang = theta1 + dtheta * (i / steps)
        ex, ey = rx * math.cos(ang), ry * math.sin(ang)
        pts.append((cos_p * ex - sin_p * ey + cx, sin_p * ex + cos_p * ey + cy))
    pts.append((x2, y2))
    return pts


def _scan_arc_args(chunk: str) -> list[float]:
    """Parse SVG arc arguments handling packed binary flags like `A 10 10 0 0120 30`."""
    vals: list[float] = []
    idx, n = 0, len(chunk)
    arg_pos = 0
    while idx < n:
        while idx < n and (chunk[idx].isspace() or chunk[idx] == ","):
            idx += 1
        if idx >= n:
            break
        slot = arg_pos % 7
        if slot in (3, 4) and chunk[idx] in ("0", "1"):
            vals.append(float(int(chunk[idx])))
            idx += 1
            arg_pos += 1
            continue
        m = _NUM_RE.match(chunk, idx)
        if not m:
            raise ValueError(f"invalid SVG arc number near {chunk[idx:idx + 12]!r}")
        vals.append(float(m.group(0)))
        idx = m.end()
        arg_pos += 1
    return vals


def parse_svg_path(d: str, *, adaptive: bool = False, flatness_px: float = 0.35) -> list[list[tuple[float, float]]]:
    """Parse SVG <path d='...'> into subpaths (M/m, L/l, H/h, V/v, C/c, S/s, Q/q, T/t, A/a, Z/z)."""
    matches = list(_SVG_CMD_RE.finditer(d or ""))
    if not matches:
        raise ValueError("SVG path has no valid commands")
    if d[: matches[0].start()].strip():
        raise ValueError("SVG path must start with a command")

    subpaths: list[list[tuple[float, float]]] = []
    cur_sub: list[tuple[float, float]] = []
    cx, cy = 0.0, 0.0
    sx, sy = 0.0, 0.0
    last_ctrl: tuple[float, float] | None = None
    last_cmd = ""

    for idx, match in enumerate(matches):
        cmd = match.group(0)
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(d)
        raw_args = d[match.end() : end]
        nums = _scan_arc_args(raw_args) if cmd in ("A", "a") else [float(m.group(0)) for m in _NUM_RE.finditer(raw_args)]

        if cmd in ("Z", "z"):
            if nums:
                raise ValueError(f"unexpected arguments for {cmd!r}")
            if cur_sub and cur_sub[-1] != (sx, sy):
                cur_sub.append((sx, sy))
            cx, cy = sx, sy
            last_ctrl = None
            last_cmd = cmd
            continue

        arity = {"M": 2, "L": 2, "T": 2, "H": 1, "V": 1, "Q": 4, "S": 4, "C": 6, "A": 7}[cmd.upper()]
        if not nums or len(nums) % arity != 0:
            raise ValueError(f"command {cmd!r} expects multiples of {arity} numbers, got {len(nums)}")
        rel = cmd.islower()
        ucmd = cmd.upper()

        for off in range(0, len(nums), arity):
            chunk = nums[off : off + arity]
            if ucmd == "M":
                nx = (cx + chunk[0]) if rel else chunk[0]
                ny = (cy + chunk[1]) if rel else chunk[1]
                if off == 0:
                    if cur_sub:
                        subpaths.append(cur_sub)
                    cur_sub = [(nx, ny)]
                    sx, sy = nx, ny
                else:
                    cur_sub.append((nx, ny))
                cx, cy = nx, ny
                last_ctrl = None
            else:
                if not cur_sub:
                    cur_sub = [(cx, cy)]
                if ucmd == "L":
                    nx = (cx + chunk[0]) if rel else chunk[0]
                    ny = (cy + chunk[1]) if rel else chunk[1]
                    cur_sub.append((nx, ny))
                    cx, cy = nx, ny
                    last_ctrl = None
                elif ucmd == "H":
                    cx = (cx + chunk[0]) if rel else chunk[0]
                    cur_sub.append((cx, cy))
                    last_ctrl = None
                elif ucmd == "V":
                    cy = (cy + chunk[0]) if rel else chunk[0]
                    cur_sub.append((cx, cy))
                    last_ctrl = None
                elif ucmd == "C":
                    p1 = (cx + chunk[0], cy + chunk[1]) if rel else (chunk[0], chunk[1])
                    p2 = (cx + chunk[2], cy + chunk[3]) if rel else (chunk[2], chunk[3])
                    p3 = (cx + chunk[4], cy + chunk[5]) if rel else (chunk[4], chunk[5])
                    cur_sub.extend(
                        flatten_cubic_adaptive((cx, cy), p1, p2, p3, flatness_px=flatness_px)
                        if adaptive else flatten_cubic((cx, cy), p1, p2, p3)
                    )
                    cx, cy = p3
                    last_ctrl = p2
                elif ucmd == "S":
                    p1 = (2 * cx - last_ctrl[0], 2 * cy - last_ctrl[1]) if (last_cmd in ("C", "c", "S", "s") and last_ctrl) else (cx, cy)
                    p2 = (cx + chunk[0], cy + chunk[1]) if rel else (chunk[0], chunk[1])
                    p3 = (cx + chunk[2], cy + chunk[3]) if rel else (chunk[2], chunk[3])
                    cur_sub.extend(
                        flatten_cubic_adaptive((cx, cy), p1, p2, p3, flatness_px=flatness_px)
                        if adaptive else flatten_cubic((cx, cy), p1, p2, p3)
                    )
                    cx, cy = p3
                    last_ctrl = p2
                elif ucmd == "Q":
                    p1 = (cx + chunk[0], cy + chunk[1]) if rel else (chunk[0], chunk[1])
                    p2 = (cx + chunk[2], cy + chunk[3]) if rel else (chunk[2], chunk[3])
                    cur_sub.extend(
                        flatten_quad_adaptive((cx, cy), p1, p2, flatness_px=flatness_px)
                        if adaptive else flatten_quad((cx, cy), p1, p2)
                    )
                    cx, cy = p2
                    last_ctrl = p1
                elif ucmd == "T":
                    p1 = (2 * cx - last_ctrl[0], 2 * cy - last_ctrl[1]) if (last_cmd in ("Q", "q", "T", "t") and last_ctrl) else (cx, cy)
                    p2 = (cx + chunk[0], cy + chunk[1]) if rel else (chunk[0], chunk[1])
                    cur_sub.extend(
                        flatten_quad_adaptive((cx, cy), p1, p2, flatness_px=flatness_px)
                        if adaptive else flatten_quad((cx, cy), p1, p2)
                    )
                    cx, cy = p2
                    last_ctrl = p1
                elif ucmd == "A":
                    nx = (cx + chunk[5]) if rel else chunk[5]
                    ny = (cy + chunk[6]) if rel else chunk[6]
                    cur_sub.extend(svg_arc_to_points(cx, cy, chunk[0], chunk[1], chunk[2], int(chunk[3]), int(chunk[4]), nx, ny))
                    cx, cy = nx, ny
                    last_ctrl = None
            last_cmd = cmd

    if cur_sub:
        subpaths.append(cur_sub)
    return [sp for sp in subpaths if sp]


def regular_polygon(
    cx: float,
    cy: float,
    radius: float,
    sides: int,
    rotation_deg: float = -90.0,
) -> list[tuple[float, float]]:
    if sides < 3:
        raise ValueError(f"polygon needs at least 3 sides, got {sides}")
    if radius <= 0:
        raise ValueError(f"polygon radius must be > 0, got {radius}")
    base = math.radians(rotation_deg)
    pts = [(cx + radius * math.cos(base + 2 * math.pi * i / sides), cy + radius * math.sin(base + 2 * math.pi * i / sides)) for i in range(sides)]
    pts.append(pts[0])
    return pts


def elliptical_arc(
    cx: float,
    cy: float,
    rx: float,
    ry: float,
    start_deg: float,
    end_deg: float,
    *,
    max_angle_step_deg: float = 5.0,
) -> list[tuple[float, float]]:
    if rx <= 0 or ry <= 0:
        raise ValueError("arc radii must be > 0")
    span = end_deg - start_deg
    steps = max(2, math.ceil(abs(span) / max(1.0, max_angle_step_deg)))
    return [
        (cx + rx * math.cos(math.radians(start_deg + span * (i / steps))), cy + ry * math.sin(math.radians(start_deg + span * (i / steps))))
        for i in range(steps + 1)
    ]


def chaikin_smooth(points: list[tuple[float, float]], iterations: int = 2) -> list[tuple[float, float]]:
    """Corner-cutting spline smoothing preserving endpoints (handles closed loops cleanly)."""
    pts = list(points)
    if len(pts) < 3 or iterations <= 0:
        return pts
    closed = math.hypot(pts[0][0] - pts[-1][0], pts[0][1] - pts[-1][1]) < 1e-6
    for _ in range(min(4, iterations)):
        if closed and len(pts) >= 4:
            ring = pts[:-1]
            nxt: list[tuple[float, float]] = []
            for i in range(len(ring)):
                p0, p1 = ring[i], ring[(i + 1) % len(ring)]
                nxt.append(_lerp_pt(p0, p1, 0.25))
                nxt.append(_lerp_pt(p0, p1, 0.75))
            nxt.append(nxt[0])
            pts = nxt
        else:
            nxt = [pts[0]]
            for i in range(len(pts) - 1):
                nxt.append(_lerp_pt(pts[i], pts[i + 1], 0.25))
                nxt.append(_lerp_pt(pts[i], pts[i + 1], 0.75))
            nxt.append(pts[-1])
            pts = nxt
    return pts


def split_sharp_corners(
    points: list[tuple[float, float]],
    angle_threshold_deg: float = 35.0,
) -> list[list[tuple[float, float]]]:
    """Split a polyline at corners exceeding threshold so velocity decelerates smoothly at vertices."""
    if len(points) < 3:
        return [list(points)] if points else []
    cos_thresh = math.cos(math.radians(angle_threshold_deg))
    segments: list[list[tuple[float, float]]] = []
    cur: list[tuple[float, float]] = [points[0]]
    for i in range(1, len(points) - 1):
        ax, ay = points[i][0] - cur[-1][0], points[i][1] - cur[-1][1]
        bx, by = points[i + 1][0] - points[i][0], points[i + 1][1] - points[i][1]
        cur.append(points[i])
        ma, mb = math.hypot(ax, ay), math.hypot(bx, by)
        if ma < 1e-6 or mb < 1e-6:
            continue
        dot = max(-1.0, min(1.0, (ax * bx + ay * by) / (ma * mb)))
        if dot < cos_thresh:
            segments.append(cur)
            cur = [points[i]]
    cur.append(points[-1])
    segments.append(cur)
    return [seg for seg in segments if len(seg) >= 2]


def _arc_length(points: list[tuple[float, float]]) -> list[float]:
    cum = [0.0]
    for i in range(1, len(points)):
        cum.append(cum[-1] + math.hypot(points[i][0] - points[i - 1][0], points[i][1] - points[i - 1][1]))
    return cum


def sample_minimum_jerk(
    points: list[tuple[float, float]],
    *,
    speed: str = "fast",
    duration_ms: float | None = None,
    hz: int = 110,
    jitter_px: float = 0.6,
    corner_angle_deg: float = 35.0,
    rng: random.Random | None = None,
) -> list[TimedPoint]:
    """Resample polyline across sharp-corner segments using 5th-order Minimum Jerk timing."""
    if not points:
        return []
    if len(points) == 1:
        return [TimedPoint(round(points[0][0]), round(points[0][1]), 0.0)]
    if speed not in SPEED_PX_PER_SEC:
        raise ValueError(f"unknown speed preset {speed!r}; expected fast|normal|slow")
    px_per_sec, min_seg_s = SPEED_PX_PER_SEC[speed]
    rand = rng or random.Random()
    sub_segs = split_sharp_corners(points, corner_angle_deg)
    seg_lengths = [_arc_length(s)[-1] for s in sub_segs]
    total_all = sum(seg_lengths)
    if total_all < 1e-6:
        return [TimedPoint(round(points[0][0]), round(points[0][1]), 0.0), TimedPoint(round(points[-1][0]), round(points[-1][1]), 0.02)]

    out: list[TimedPoint] = []
    for seg_idx, seg in enumerate(sub_segs):
        cum = _arc_length(seg)
        seg_len = cum[-1]
        if seg_len < 1e-6:
            continue
        if duration_ms is not None and duration_ms > 0:
            dur = max(0.03, (duration_ms / 1000.0) * (seg_len / total_all))
        else:
            dur = max(min_seg_s, min(2.5, (seg_len / px_per_sec) + 0.04 * math.log2(seg_len / 12.0 + 1.0)))
        steps = max(2, round(dur * hz))
        dt = dur / steps
        pt_i = 0
        start_step = 0 if not out else 1
        for step in range(start_step, steps + 1):
            tau = step / steps
            s = (10.0 * tau**3) - (15.0 * tau**4) + (6.0 * tau**5)
            target = s * seg_len
            while pt_i < len(cum) - 2 and cum[pt_i + 1] < target:
                pt_i += 1
            span = cum[pt_i + 1] - cum[pt_i]
            local_t = (target - cum[pt_i]) / span if span > 1e-9 else 0.0
            p0, p1 = seg[pt_i], seg[pt_i + 1]
            x = p0[0] + local_t * (p1[0] - p0[0])
            y = p0[1] + local_t * (p1[1] - p0[1])
            if jitter_px > 0 and 0 < step < steps:
                dx, dy = p1[0] - p0[0], p1[1] - p0[1]
                mag = math.hypot(dx, dy)
                if mag > 1e-6:
                    nx, ny = -dy / mag, dx / mag
                    amp = rand.gauss(0.0, jitter_px) * math.sin(math.pi * tau)
                    x += nx * amp
                    y += ny * amp
            out.append(TimedPoint(round(x), round(y), dt if step > 0 or not out else 0.0))
        if seg_idx < len(sub_segs) - 1 and out:
            last = out[-1]
            out[-1] = TimedPoint(last.x, last.y, max(last.dt, 0.015))
    return out


def map_points(
    points: list[tuple[float, float]],
    *,
    coord_space: str = "screen_logical",
    anchor_box: tuple[int, int, int, int] = (0, 0, 1536, 864),
    win: Any | None = None,
    img_size: tuple[int, int] | None = None,
) -> list[tuple[float, float]]:
    """Map raw points in `screen_logical`, `norm`, or `window_px` into logical screen coordinates."""
    if coord_space == "screen_logical":
        return [(float(x), float(y)) for x, y in points]
    if coord_space == "norm":
        x1, y1, x2, y2 = anchor_box
        w, h = max(1, x2 - x1), max(1, y2 - y1)
        return [(x1 + float(x) * w, y1 + float(y) * h) for x, y in points]
    if coord_space == "window_px":
        if win is None or not img_size or img_size[0] <= 0 or img_size[1] <= 0:
            raise ValueError("coord_space='window_px' requires an observe window frame")
        return [(win.x + (float(x) / img_size[0]) * win.w, win.y + (float(y) / img_size[1]) * win.h) for x, y in points]
    raise ValueError(f"unknown coord_space {coord_space!r}")


def fit_subpaths_to_box(
    subpaths: list[list[tuple[float, float]]],
    fit_box: tuple[int, int, int, int],
) -> list[list[tuple[float, float]]]:
    """Scale arbitrary-coordinate subpaths uniformly to fit inside `fit_box` preserving aspect ratio."""
    all_pts = [pt for sp in subpaths for pt in sp]
    if not all_pts:
        return subpaths
    xs, ys = [p[0] for p in all_pts], [p[1] for p in all_pts]
    min_x, max_x = min(xs), max(xs)
    min_y, max_y = min(ys), max(ys)
    sw = max(1e-6, max_x - min_x)
    sh = max(1e-6, max_y - min_y)
    bx1, by1, bx2, by2 = fit_box
    bw, bh = max(1.0, float(bx2 - bx1)), max(1.0, float(by2 - by1))
    scale = min(bw / sw, bh / sh)
    ox = bx1 + (bw - sw * scale) * 0.5
    oy = by1 + (bh - sh * scale) * 0.5
    return [[(ox + (x - min_x) * scale, oy + (y - min_y) * scale) for x, y in sp] for sp in subpaths]
