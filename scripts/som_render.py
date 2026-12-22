"""Opt-in visual fallback rendering, privacy masking, rolling frame cache, and observe warnings."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import numpy as np
from grounding_layout import COL_LABELS, GRID_ROWS, DetectedElement
from PIL import Image, ImageDraw, ImageFont

DEFAULT_MAX_DIM = (1280, 720)
DEFAULT_KEEP_FRAMES = 10
_WARN_UNLABELED_COUNT = 2
_WARN_UNLABELED_RATIO = 0.25
_WARN_BLANK_AREA_RATIO = 0.60


def default_frames_dir() -> Path:
    cache_home = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache"))
    return cache_home / "omarchy-automation" / "frames"


def prune_frames_dir(frames_dir: Path, keep: int = DEFAULT_KEEP_FRAMES) -> None:
    """Keep only the newest `keep` PNG/WebP fallback frame files."""
    if keep < 0 or not frames_dir.is_dir():
        return
    files = sorted(
        (p for p in frames_dir.iterdir() if p.is_file() and p.suffix.lower() in (".png", ".webp")),
        key=lambda p: p.stat().st_mtime_ns,
        reverse=True,
    )
    for stale in files[keep:]:
        try:
            stale.unlink()
        except OSError:
            pass


def _is_password_like_label(label: str) -> bool:
    low = label.strip().lower()
    if not low:
        return False
    if any(tok in low for tok in ("password", "passphrase", "api key", "secret key", "token")):
        return True
    stripped = low.replace(" ", "")
    return len(stripped) >= 4 and all(ch in "•●*·" for ch in stripped)


def mask_sensitive_regions(
    image: Image.Image,
    elements: list[DetectedElement],
    *,
    password_boxes: list[tuple[int, int, int, int]] | None = None,
) -> Image.Image:
    """Redact password-field patterns and caller-supplied boxes before writing fallback images."""
    out = image.convert("RGB").copy()
    draw = ImageDraw.Draw(out)
    w, h = out.size
    boxes: list[tuple[int, int, int, int]] = list(password_boxes or [])
    for el in elements:
        if _is_password_like_label(el.label):
            boxes.append(el.box)
    for bx1, by1, bx2, by2 in boxes:
        x1 = max(0, min(w - 1, int(bx1) - 4))
        y1 = max(0, min(h - 1, int(by1) - 4))
        x2 = max(x1 + 1, min(w, int(bx2) + 4))
        y2 = max(y1 + 1, min(h, int(by2) + 4))
        draw.rectangle((x1, y1, x2, y2), fill=(0, 0, 0))
    return out


def downscale_image(
    image: Image.Image,
    max_w: int = DEFAULT_MAX_DIM[0],
    max_h: int = DEFAULT_MAX_DIM[1],
) -> tuple[Image.Image, float]:
    """Aspect-preserving downscale into max_w x max_h; never upscales."""
    rgb = image.convert("RGB")
    w, h = rgb.size
    if w <= 0 or h <= 0:
        return rgb, 1.0
    scale = min(1.0, max_w / float(w), max_h / float(h))
    if scale >= 1.0:
        return rgb, 1.0
    nw = max(1, round(w * scale))
    nh = max(1, round(h * scale))
    return rgb.resize((nw, nh), Image.Resampling.LANCZOS), scale


def _load_micro_font() -> ImageFont.ImageFont | ImageFont.FreeTypeFont:
    return ImageFont.load_default()


def render_som_image(
    image: Image.Image,
    elements: list[DetectedElement],
    *,
    max_w: int = DEFAULT_MAX_DIM[0],
    max_h: int = DEFAULT_MAX_DIM[1],
    password_boxes: list[tuple[int, int, int, int]] | None = None,
) -> Image.Image:
    """Render privacy-masked Set-of-Mark image with 1px outlines and offset micro-ID tags."""
    masked = mask_sensitive_regions(image, elements, password_boxes=password_boxes)
    canvas, scale = downscale_image(masked, max_w=max_w, max_h=max_h)
    draw = ImageDraw.Draw(canvas)
    font = _load_micro_font()
    cw, ch = canvas.size

    for el in elements:
        x1 = max(0, min(cw - 1, round(el.box[0] * scale)))
        y1 = max(0, min(ch - 1, round(el.box[1] * scale)))
        x2 = max(x1 + 1, min(cw - 1, round(el.box[2] * scale)))
        y2 = max(y1 + 1, min(ch - 1, round(el.box[3] * scale)))
        color = (0, 224, 255) if el.kind == "icon" else (255, 200, 40)
        draw.rectangle((x1, y1, x2, y2), outline=color, width=1)

        tag = str(el.id)
        tb = draw.textbbox((0, 0), tag, font=font)
        tw, th = max(6, tb[2] - tb[0]), max(8, tb[3] - tb[1])
        pad_x, pad_y = 2, 1
        box_w, box_h = tw + pad_x * 2, th + pad_y * 2
        # Offset above the element when space permits so tiny icons remain visible.
        tx = max(0, min(cw - box_w, x1))
        ty = y1 - box_h - 1 if y1 >= box_h + 1 else min(ch - box_h, y2 + 1)
        draw.rectangle((tx, ty, tx + box_w, ty + box_h), fill=color)
        draw.text((tx + pad_x, ty + pad_y - tb[1]), tag, fill=(12, 14, 20), font=font)
    return canvas


def save_fallback_frame(
    image: Image.Image,
    *,
    frame_id: str,
    kind: str = "image",
    fmt: str = "webp",
    quality: int = 90,
    frames_dir: Path | None = None,
    keep: int = DEFAULT_KEEP_FRAMES,
) -> Path:
    """Save a WebP/PNG fallback frame under the rolling cache dir and return its path."""
    norm_fmt = fmt.strip().lower()
    if norm_fmt not in ("webp", "png"):
        raise ValueError(f"unsupported image format {fmt!r}; expected 'webp' or 'png'")
    target_dir = frames_dir or default_frames_dir()
    target_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    out_path = target_dir / f"{frame_id}_{kind}.{norm_fmt}"
    if norm_fmt == "webp":
        image.save(out_path, format="WEBP", quality=int(quality), method=4)
    else:
        image.save(out_path, format="PNG", optimize=True)
    prune_frames_dir(target_dir, keep=keep)
    return out_path


def _largest_empty_grid_ratio(elements: list[DetectedElement], img_w: int, img_h: int) -> float:
    cols, rows = len(COL_LABELS), GRID_ROWS
    if img_w <= 0 or img_h <= 0:
        return 0.0
    occ = np.zeros((rows, cols), dtype=np.uint8)
    for el in elements:
        c1 = max(0, min(cols - 1, int(el.box[0] * cols / img_w)))
        c2 = max(0, min(cols - 1, int((max(el.box[0], el.box[2] - 1)) * cols / img_w)))
        r1 = max(0, min(rows - 1, int(el.box[1] * rows / img_h)))
        r2 = max(0, min(rows - 1, int((max(el.box[1], el.box[3] - 1)) * rows / img_h)))
        occ[r1 : r2 + 1, c1 : c2 + 1] = 1
    empty = int((occ == 0).sum())
    return empty / float(rows * cols)


def compute_observe_warning(elements: list[DetectedElement], img_size: tuple[int, int]) -> str | None:
    """Return a single-line hint when perception confidence drops or a large blank canvas exists."""
    icons = [el for el in elements if el.kind == "icon"]
    low_conf = [el for el in icons if not el.label or el.label.startswith("~")]
    unlabeled_ratio = (len(low_conf) / len(icons)) if icons else 0.0
    blank_ratio = _largest_empty_grid_ratio(elements, img_size[0], img_size[1])

    reasons: list[str] = []
    if len(low_conf) >= _WARN_UNLABELED_COUNT or (len(icons) >= 4 and unlabeled_ratio >= _WARN_UNLABELED_RATIO):
        reasons.append(f"{len(low_conf)} unlabeled/low_conf icons")
    if blank_ratio >= _WARN_BLANK_AREA_RATIO:
        reasons.append(f"blank_area={round(blank_ratio * 100)}%")
    if not reasons:
        return None
    return f"{', '.join(reasons)} -> retry with oa observe --som or --crop <cell>"


def build_fallback_artifacts(
    image: Any,
    elements: list[DetectedElement],
    *,
    frame_id: str,
    want_image: bool = False,
    want_som: bool = False,
    fmt: str = "webp",
    frames_dir: Path | None = None,
) -> dict[str, str]:
    """Generate requested privacy-masked --image and/or --som files and return path mapping."""
    if not want_image and not want_som:
        return {}
    pil_img = image if isinstance(image, Image.Image) else Image.fromarray(image, mode="RGB")
    out: dict[str, str] = {}
    if want_image:
        masked = mask_sensitive_regions(pil_img, elements)
        resized, _ = downscale_image(masked)
        out["image_path"] = str(save_fallback_frame(resized, frame_id=frame_id, kind="image", fmt=fmt, frames_dir=frames_dir))
    if want_som:
        som = render_som_image(pil_img, elements)
        out["som_path"] = str(save_fallback_frame(som, frame_id=frame_id, kind="som", fmt=fmt, frames_dir=frames_dir))
    return out
