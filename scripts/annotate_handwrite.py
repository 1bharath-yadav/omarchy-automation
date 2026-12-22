"""Pure-stdlib single-line SVG 1.1 <font> parser and handwriting trajectory layouter."""

from __future__ import annotations

import math
import random
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from annotate_geom import parse_svg_path

REPO_ROOT = Path(__file__).resolve().parents[1]
FONTS_DIR = REPO_ROOT / "assets" / "fonts"

STYLE_FONT_FILES: dict[str, str] = {
    "tech": "ReliefSingleLineSVG-Regular.svg",
    "neat": "EMSReadability.svg",
    "script": "EMSAllure.svg",
}

STYLE_PROFILES: dict[str, dict[str, float]] = {
    "tech": {"drift_amp": 0.0, "drift_wl": 180.0, "slant_deg": 0.0, "slant_jitter_deg": 0.0, "scale_jitter": 0.0},
    "neat": {"drift_amp": 0.6, "drift_wl": 180.0, "slant_deg": 0.0, "slant_jitter_deg": 2.0, "scale_jitter": 0.02},
    "script": {"drift_amp": 1.0, "drift_wl": 160.0, "slant_deg": 6.0, "slant_jitter_deg": 1.0, "scale_jitter": 0.03},
}

# Built-in single-stroke fallback glyphs in [0..500] x [0..700] Y-up font coordinates.
FALLBACK_GLYPHS: dict[str, tuple[float, list[list[tuple[float, float]]]]] = {
    "π": (480.0, [[(40, 480), (440, 480)], [(160, 480), (140, 0)], [(340, 480), (340, 80), (370, 0), (420, 20)]]),
    "α": (460.0, [[(420, 420), (310, 120), (220, 20), (120, 20), (60, 120), (60, 320), (140, 440), (240, 440), (320, 300), (390, 40), (440, 20)]]),
    "β": (420.0, [[(80, -160), (80, 540), (180, 660), (310, 640), (350, 520), (290, 380), (160, 360), (320, 340), (380, 220), (340, 60), (220, 0), (100, 20)]]),
    "γ": (400.0, [[(40, 420), (190, 20)], [(360, 420), (190, 20), (140, -180)]]),
    "Δ": (480.0, [[(240, 680), (440, 0), (40, 0), (240, 680)]]),
    "Σ": (460.0, [[(420, 680), (60, 680), (280, 340), (60, 0), (420, 0)]]),
    "Ω": (500.0, [[(60, 0), (190, 0), (110, 160), (90, 360), (160, 580), (250, 660), (340, 580), (410, 360), (390, 160), (310, 0), (440, 0)]]),
    "∞": (520.0, [[(260, 240), (170, 360), (70, 340), (40, 240), (70, 140), (170, 120), (260, 240), (350, 360), (450, 340), (480, 240), (450, 140), (350, 120), (260, 240)]]),
    "±": (420.0, [[(210, 520), (210, 160)], [(60, 340), (360, 340)], [(60, 40), (360, 40)]]),
    "×": (400.0, [[(80, 420), (320, 140)], [(320, 420), (80, 140)]]),
    "·": (240.0, [[(120, 280)]]),
    "⋅": (240.0, [[(120, 280)]]),
    "∙": (240.0, [[(120, 280)]]),
    "≤": (420.0, [[(360, 500), (60, 320), (360, 140)], [(60, 40), (360, 40)]]),
    "≥": (420.0, [[(60, 500), (360, 320), (60, 140)], [(60, 40), (360, 40)]]),
    "≠": (420.0, [[(60, 360), (360, 360)], [(60, 200), (360, 200)], [(300, 500), (120, 60)]]),
    "→": (480.0, [[(40, 260), (440, 260)], [(330, 370), (440, 260), (330, 150)]]),
    "∇": (480.0, [[(40, 640), (440, 640), (240, 0), (40, 640)]]),
    "∂": (420.0, [[(120, 560), (200, 660), (320, 620), (360, 440), (340, 180), (260, 20), (140, 20), (70, 140), (80, 280), (180, 360), (300, 320), (350, 200)]]),
    "∫": (320.0, [[(280, 680), (210, 720), (170, 620), (150, -80), (110, -180), (40, -140)]]),
    "∑": (460.0, [[(420, 680), (60, 680), (280, 340), (60, 0), (420, 0)]]),
    "−": (400.0, [[(60, 260), (340, 260)]]),
    "—": (520.0, [[(40, 260), (480, 260)]]),
    "√": (440.0, [[(20, 280), (110, 320), (210, -40), (420, 740)]]),
    "θ": (400.0, [[(200, 660), (90, 560), (60, 340), (90, 100), (200, 10), (310, 100), (340, 340), (310, 560), (200, 660)], [(75, 340), (325, 340)]]),
    "λ": (420.0, [[(110, 680), (180, 680), (360, 0)], [(230, 420), (60, 0)]]),
    "μ": (440.0, [[(90, -180), (110, 440)], [(105, 160), (170, 20), (270, 20), (330, 180), (340, 440)], [(335, 140), (365, 20), (410, 40)]]),
    "ρ": (420.0, [[(100, -180), (100, 260), (140, 400), (260, 440), (350, 340), (350, 140), (260, 20), (120, 20)]]),
    "σ": (460.0, [[(420, 430), (220, 430), (110, 360), (60, 220), (90, 80), (200, 20), (300, 80), (330, 220), (280, 360), (200, 430)]]),
    "ε": (380.0, [[(330, 400), (220, 450), (100, 390), (90, 280), (190, 230), (260, 230)], [(190, 230), (80, 170), (90, 50), (220, 10), (340, 70)]]),
    "ϵ": (380.0, [[(330, 400), (220, 450), (100, 390), (90, 280), (190, 230), (260, 230)], [(190, 230), (80, 170), (90, 50), (220, 10), (340, 70)]]),
    "φ": (460.0, [[(240, 680), (220, -180)], [(170, 430), (70, 320), (70, 120), (170, 20), (290, 20), (390, 120), (390, 320), (290, 430), (170, 430)]]),
    "ω": (520.0, [[(110, 420), (50, 240), (80, 60), (170, 20), (260, 140), (260, 280), (260, 140), (350, 20), (440, 60), (470, 240), (410, 420)]]),
    "≈": (440.0, [[(40, 320), (130, 390), (220, 320), (310, 250), (400, 320)], [(40, 160), (130, 230), (220, 160), (310, 90), (400, 160)]]),
    "∈": (400.0, [[(340, 460), (160, 460), (60, 340), (60, 180), (160, 60), (340, 60)], [(60, 260), (310, 260)]]),
}


@dataclass(frozen=True)
class SvgGlyph:
    unicode: str
    advance: float
    subpaths: tuple[tuple[tuple[float, float], ...], ...]
    y_min: float
    y_max: float


@dataclass(frozen=True)
class SvgFont:
    name: str
    units_per_em: float
    ascent: float
    descent: float
    cap_height: float
    default_advance: float
    glyphs: dict[str, SvgGlyph]


def _local_tag(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


@lru_cache(maxsize=8)
def load_svg_font(font_path: str | Path) -> SvgFont:
    """Parse an SVG 1.1 <font> file with Y-up coordinates and Relief-SingleLine horiz-adv-x fallback."""
    path = Path(font_path)
    root = ET.parse(path).getroot()
    font_el = next((el for el in root.iter() if _local_tag(el.tag) == "font"), None)
    if font_el is None:
        raise ValueError(f"no <font> element in {path}")
    default_adv = float(font_el.get("horiz-adv-x") or 500.0)
    ff = next((el for el in font_el if _local_tag(el.tag) == "font-face"), None)
    name = (ff.get("font-family") if ff is not None else None) or path.stem
    upm = float((ff.get("units-per-em") if ff is not None else None) or 1000.0)
    ascent = float((ff.get("ascent") if ff is not None else None) or 800.0)
    descent = float((ff.get("descent") if ff is not None else None) or -200.0)
    cap_h = float((ff.get("cap-height") if ff is not None else None) or (ascent * 0.8))

    glyphs: dict[str, SvgGlyph] = {}
    for el in font_el:
        if _local_tag(el.tag) != "glyph":
            continue
        uni = el.get("unicode")
        if not uni or uni in glyphs:
            continue
        # Fix Relief-SingleLine Issue #6: vertical glyphs (I, |) omit horiz-adv-x.
        adv_raw = el.get("horiz-adv-x")
        adv = float(adv_raw) if adv_raw not in (None, "") else default_adv
        d = (el.get("d") or "").strip()
        if not d:
            glyphs[uni] = SvgGlyph(unicode=uni, advance=adv, subpaths=(), y_min=0.0, y_max=0.0)
            continue
        try:
            sps = parse_svg_path(d, adaptive=True, flatness_px=4.0)
        except ValueError:
            continue
        all_ys = [pt[1] for sp in sps for pt in sp]
        y_min = min(all_ys) if all_ys else 0.0
        y_max = max(all_ys) if all_ys else 0.0
        frozen = tuple(tuple(sp) for sp in sps if sp)
        glyphs[uni] = SvgGlyph(unicode=uni, advance=adv, subpaths=frozen, y_min=y_min, y_max=y_max)

    return SvgFont(
        name=name,
        units_per_em=upm,
        ascent=ascent,
        descent=descent,
        cap_height=cap_h,
        default_advance=default_adv,
        glyphs=glyphs,
    )


def get_style_font(style: str) -> SvgFont:
    key = style.strip().lower()
    if key not in STYLE_FONT_FILES:
        raise ValueError(f"unknown handwrite style {style!r}; expected tech|neat|script")
    return load_svg_font(str(FONTS_DIR / STYLE_FONT_FILES[key]))


def lookup_glyph(ch: str, primary: SvgFont, fallback: SvgFont | None = None) -> SvgGlyph:
    """Resolve character from primary SVG font, fallback font, or built-in polyline table."""
    if ch in primary.glyphs:
        return primary.glyphs[ch]
    if fallback is not None and ch in fallback.glyphs:
        return fallback.glyphs[ch]
    if ch in FALLBACK_GLYPHS:
        adv, sps = FALLBACK_GLYPHS[ch]
        all_ys = [pt[1] for sp in sps for pt in sp]
        return SvgGlyph(
            unicode=ch,
            advance=adv,
            subpaths=tuple(tuple(sp) for sp in sps),
            y_min=min(all_ys) if all_ys else 0.0,
            y_max=max(all_ys) if all_ys else 0.0,
        )
    if ch.isspace():
        return SvgGlyph(unicode=ch, advance=primary.default_advance * 0.9, subpaths=(), y_min=0.0, y_max=0.0)
    return SvgGlyph(unicode=ch, advance=primary.default_advance, subpaths=(), y_min=0.0, y_max=0.0)


def _measure_line_units(line: str, primary: SvgFont, fallback: SvgFont | None) -> float:
    total = 0.0
    prev: SvgGlyph | None = None
    for ch in line:
        g = lookup_glyph(ch, primary, fallback)
        if prev is not None and prev.subpaths and g.subpaths and (prev.y_max < g.y_min or g.y_max < prev.y_min):
            # Zone-aware optical kerning: tuck slightly when vertical ink zones don't overlap.
            total -= primary.units_per_em * 0.04
        total += g.advance
        prev = g
    return total


def _wrap_text(text: str, max_units: float, primary: SvgFont, fallback: SvgFont | None) -> list[str]:
    lines: list[str] = []
    for para in text.splitlines() or [""]:
        words = para.split(" ")
        cur = ""
        for w in words:
            cand = w if not cur else f"{cur} {w}"
            if not cur or _measure_line_units(cand, primary, fallback) <= max_units:
                cur = cand
            else:
                lines.append(cur)
                cur = w
        lines.append(cur)
    return lines


def layout_handwriting(
    text: str,
    box: tuple[float, float, float, float],
    *,
    style: str = "neat",
    align: str = "left",
    seed: int | None = None,
) -> list[list[tuple[float, float]]]:
    """Compile text into ordered screen-space single-line pen strokes fitted inside box (x, y, w, h)."""
    if not text or not text.strip():
        return []
    key = style.strip().lower()
    if key not in STYLE_PROFILES:
        raise ValueError(f"unknown handwrite style {style!r}; expected tech|neat|script")
    if align not in ("left", "center", "right"):
        raise ValueError(f"unknown align {align!r}; expected left|center|right")
    bx, by, bw, bh = (float(v) for v in box)
    if bw <= 1.0 or bh <= 1.0:
        raise ValueError("handwrite box width and height must be > 0")

    primary = get_style_font(key)
    fallback = get_style_font("neat") if key != "neat" else None
    prof = STYLE_PROFILES[key]
    rand = random.Random(seed if seed is not None else 42)

    line_step_u = primary.units_per_em * 1.25
    # Find largest uniform scale so wrapped text fits inside [bw, bh].
    lo, hi = 0.005, bh / max(1.0, primary.ascent - primary.descent)
    best_scale = lo
    best_lines = [text.strip()]
    for _ in range(18):
        mid = (lo + hi) * 0.5
        lines = _wrap_text(text, bw / mid, primary, fallback)
        max_w = max((_measure_line_units(ln, primary, fallback) for ln in lines), default=0.0)
        total_h = (len(lines) - 1) * line_step_u + (primary.ascent - primary.descent)
        if max_w * mid <= bw and total_h * mid <= bh:
            best_scale = mid
            best_lines = lines
            lo = mid
        else:
            hi = mid

    scale = best_scale
    total_h_px = ((len(best_lines) - 1) * line_step_u + (primary.ascent - primary.descent)) * scale
    top_y = by + max(0.0, (bh - total_h_px) * 0.5)
    out: list[list[tuple[float, float]]] = []

    for li, line in enumerate(best_lines):
        line_w_px = _measure_line_units(line, primary, fallback) * scale
        if align == "center":
            pen_x = bx + (bw - line_w_px) * 0.5
        elif align == "right":
            pen_x = bx + (bw - line_w_px)
        else:
            pen_x = bx
        base_y = top_y + (primary.ascent + li * line_step_u) * scale
        prev: SvgGlyph | None = None
        word_slant_deg = prof["slant_deg"] + (rand.uniform(-prof["slant_jitter_deg"], prof["slant_jitter_deg"]) if prof["slant_jitter_deg"] else 0.0)

        for ch in line:
            if ch.isspace():
                word_slant_deg = prof["slant_deg"] + (rand.uniform(-prof["slant_jitter_deg"], prof["slant_jitter_deg"]) if prof["slant_jitter_deg"] else 0.0)
            g = lookup_glyph(ch, primary, fallback)
            if prev is not None and prev.subpaths and g.subpaths and (prev.y_max < g.y_min or g.y_max < prev.y_min):
                pen_x -= primary.units_per_em * 0.04 * scale
            g_scale = scale * (1.0 + rand.uniform(-prof["scale_jitter"], prof["scale_jitter"]) if prof["scale_jitter"] else 1.0)
            drift = prof["drift_amp"] * math.sin((pen_x - bx) * (2.0 * math.pi / prof["drift_wl"])) if prof["drift_amp"] else 0.0
            tan_s = math.tan(math.radians(word_slant_deg)) if word_slant_deg else 0.0
            for sp in g.subpaths:
                pts = [
                    (
                        pen_x + gx * g_scale + gy * g_scale * tan_s,
                        base_y + drift - gy * g_scale,
                    )
                    for gx, gy in sp
                ]
                if pts:
                    out.append(pts)
            pen_x += g.advance * scale
            prev = g
    return out
