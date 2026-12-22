"""Single-stroke LaTeX math compiler using lazy matplotlib.mathtext as a layout-only oracle."""

from __future__ import annotations

from typing import Any

from annotate_geom import fit_subpaths_to_box
from annotate_handwrite import get_style_font, lookup_glyph


class MissingMathDependencyError(RuntimeError):
    """Raised when `op: 'math'` runs without optional `matplotlib` installed."""


def _parse_mathtext_vector(latex: str, *, base_pt: float = 24.0) -> tuple[list[tuple[Any, ...]], list[tuple[Any, ...]]]:
    """Lazy-import matplotlib.mathtext and return positioned (glyphs, rects) in Y-up coords."""
    try:
        import matplotlib.mathtext as mt
        from matplotlib.font_manager import FontProperties
    except ImportError as exc:
        raise MissingMathDependencyError(
            "op='math' requires optional dependency 'matplotlib'; install with `uv sync --extra math` or `pip install matplotlib`"
        ) from exc

    cleaned = latex.strip()
    if not cleaned:
        return [], []
    expr = cleaned if (cleaned.startswith("$") and cleaned.endswith("$")) else f"${cleaned}$"
    parser = mt.MathTextParser("path")
    vp = parser.parse(expr, dpi=72, prop=FontProperties(size=base_pt))
    return list(vp.glyphs), list(vp.rects)


def compile_vector_parse(
    glyphs: list[tuple[Any, ...]],
    rects: list[tuple[Any, ...]],
    box: tuple[float, float, float, float],
    *,
    style: str = "tech",
    align: str = "center",
) -> list[list[tuple[float, float]]]:
    """Convert mathtext Y-up (glyphs, rects) into single-line open pen strokes fitted to box."""
    if not glyphs and not rects:
        return []
    key = style.strip().lower()
    if key not in ("tech", "neat", "script"):
        raise ValueError(f"unknown math style {style!r}; expected tech|neat|script")
    if align not in ("left", "center", "right"):
        raise ValueError(f"unknown align {align!r}; expected left|center|right")

    bx, by, bw, bh = (float(v) for v in box)
    if bw <= 1.0 or bh <= 1.0:
        raise ValueError("math box width and height must be > 0")

    primary = get_style_font(key)
    fallback = get_style_font("neat") if key != "neat" else None
    upm = max(1.0, primary.units_per_em)

    raw_strokes: list[list[tuple[float, float]]] = []
    # Keep natural left-to-right reading order across glyphs and bars.
    for entry in glyphs:
        _font, fontsize, codepoint, _gidx, ox, oy = entry[:6]
        ch = chr(int(codepoint))
        g = lookup_glyph(ch, primary, fallback)
        if not g.subpaths:
            continue
        fscale = float(fontsize) / upm
        gx0 = float(ox)
        gy0 = float(oy)
        # Flip Y-up mathtext coords to Y-down screen coords before uniform box fit.
        for sp in g.subpaths:
            pts = [(gx0 + px * fscale, -(gy0 + py * fscale)) for px, py in sp]
            if pts:
                raw_strokes.append(pts)

    for rx, ry, rw, rh in rects:
        x0, y0, w0, h0 = float(rx), float(ry), float(rw), float(rh)
        if w0 >= h0:
            yc = -(y0 + h0 * 0.5)
            raw_strokes.append([(x0, yc), (x0 + w0, yc)])
        else:
            xc = x0 + w0 * 0.5
            raw_strokes.append([(xc, -y0), (xc, -(y0 + h0))])

    if not raw_strokes:
        return []

    fitted = fit_subpaths_to_box(raw_strokes, (round(bx), round(by), round(bx + bw), round(by + bh)))
    if align != "center":
        all_xs = [pt[0] for sp in fitted for pt in sp]
        min_x, max_x = min(all_xs), max(all_xs)
        shift_x = (bx - min_x) if align == "left" else ((bx + bw) - max_x)
        fitted = [[(x + shift_x, y) for x, y in sp] for sp in fitted]
    return fitted


def layout_math(
    latex: str,
    box: tuple[float, float, float, float],
    *,
    style: str = "tech",
    align: str = "center",
    parse_fn: Any = None,
) -> list[list[tuple[float, float]]]:
    """Lay out a LaTeX math expression as single-stroke trajectories fitted inside box (x, y, w, h)."""
    if not latex or not latex.strip():
        return []
    glyphs, rects = (parse_fn or _parse_mathtext_vector)(latex)
    return compile_vector_parse(glyphs, rects, box, style=style, align=align)
