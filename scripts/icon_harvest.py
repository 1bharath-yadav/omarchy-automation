"""On-demand hover-tooltip harvester for populating IconCache with ground-truth app labels."""

from __future__ import annotations

import re
import subprocess
import time
from collections.abc import Callable
from typing import Any

import numpy as np
from compositor import CompositorError, WindowInfo, image_px_to_logical, parse_ppm_rgb
from grounding_layout import DetectedElement
from icon_cache import IconCache, compute_dhash, compute_icon_vec
from PIL import Image

_SHORTCUT_RE = re.compile(r"\s*[\(\[]?((?:Ctrl|Alt|Shift|Meta|Cmd)\+[A-Za-z0-9]+|[A-Z0-9])[\)\]]?$")
_EDGE_NOISE_CHARS = "|_·][`'\""


def clamped_roi(
    cx: int,
    cy: int,
    bounds_w: int,
    bounds_h: int,
    *,
    roi_w: int = 360,
    roi_h: int = 220,
) -> tuple[int, int, int, int]:
    """Return a fixed-size ROI shifted inward so it stays strictly inside [0, W] x [0, H]."""
    rw = min(roi_w, max(1, bounds_w))
    rh = min(roi_h, max(1, bounds_h))
    x1 = max(0, min(bounds_w - rw, int(cx) - rw // 2))
    y1 = max(0, min(bounds_h - rh, int(cy) - rh // 2))
    return (x1, y1, x1 + rw, y1 + rh)


def _rect_edge_distance(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> float:
    dx = max(0, a[0] - b[2], b[0] - a[2])
    dy = max(0, a[1] - b[3], b[1] - a[3])
    return (dx * dx + dy * dy) ** 0.5


def find_tooltip_box(
    before_rgb: np.ndarray,
    after_rgb: np.ndarray,
    icon_box_in_roi: tuple[int, int, int, int],
    *,
    diff_thresh: int = 18,
    icon_pad_px: int = 6,
) -> tuple[int, int, int, int] | None:
    """Locate a newly appeared tooltip bounding box inside an ROI while ignoring hover pills/carets."""
    import cv2

    if before_rgb.shape != after_rgb.shape or before_rgb.size == 0:
        return None
    rh, rw = before_rgb.shape[:2]
    b_gray = cv2.cvtColor(before_rgb, cv2.COLOR_RGB2GRAY)
    a_gray = cv2.cvtColor(after_rgb, cv2.COLOR_RGB2GRAY)
    diff = cv2.absdiff(b_gray, a_gray)
    mask = (diff > diff_thresh).astype(np.uint8) * 255

    # Zero out the icon button itself + hover-pill margin so button highlights never OCR as tooltips.
    ix1, iy1, ix2, iy2 = icon_box_in_roi
    mx1 = max(0, ix1 - icon_pad_px)
    my1 = max(0, iy1 - icon_pad_px)
    mx2 = min(rw, ix2 + icon_pad_px)
    my2 = min(rh, iy2 + icon_pad_px)
    mask[my1:my2, mx1:mx2] = 0

    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (15, 5))
    closed = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel)
    contours, _ = cv2.findContours(closed, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)

    best: tuple[float, tuple[int, int, int, int]] | None = None
    for cnt in contours:
        x, y, w, h = cv2.boundingRect(cnt)
        area = w * h
        if not (18 <= w <= 320 and 12 <= h <= 80 and 200 <= area <= 25_000):
            continue
        if (w / max(1.0, float(h))) < 1.2:
            continue
        touches = int(x <= 1) + int(y <= 1) + int(x + w >= rw - 1) + int(y + h >= rh - 1)
        if touches >= 2:
            continue
        cbox = (x, y, x + w, y + h)
        dist = _rect_edge_distance(cbox, icon_box_in_roi)
        if not (4.0 <= dist <= 65.0):
            continue
        # Prefer the closest compact tooltip box.
        if best is None or dist < best[0]:
            pad = 4
            best = (dist, (max(0, x - pad), max(0, y - pad), min(rw, x + w + pad), min(rh, y + h + pad)))
    return best[1] if best is not None else None


def clean_tooltip_text(raw_text: str, conf: float, *, min_conf: float = 0.70) -> tuple[str, str] | None:
    """Clean tooltip OCR text and split optional trailing shortcut ('Circle (O)' -> ('Circle', 'O'))."""
    if conf < min_conf:
        return None
    lines = [ln.strip(_EDGE_NOISE_CHARS + " ") for ln in raw_text.splitlines() if ln.strip()]
    if not lines or len(lines) > 2:
        return None
    joined = " ".join(lines).strip(_EDGE_NOISE_CHARS + " ")
    if not joined or len(joined) > 48:
        return None
    shortcut = ""
    if m := _SHORTCUT_RE.search(joined):
        candidate = joined[: m.start()].strip(_EDGE_NOISE_CHARS + " ")
        if candidate:
            joined = candidate
            shortcut = m.group(1)
    if not joined or not any(ch.isalnum() for ch in joined):
        return None
    return joined, shortcut


def capture_region_rgb(x: int, y: int, w: int, h: int) -> np.ndarray:
    """Capture a small logical screen region via `grim` (cursor omitted by default)."""
    if w <= 0 or h <= 0:
        raise CompositorError(f"invalid region size {w}x{h}")
    proc = subprocess.run(["grim", "-t", "ppm", "-g", f"{x},{y} {w}x{h}", "-"], capture_output=True, check=False)
    if proc.returncode != 0 or not proc.stdout:
        msg = proc.stderr.decode("utf-8", errors="replace").strip()
        raise CompositorError(f"grim region capture failed: {msg or proc.returncode}")
    return parse_ppm_rgb(proc.stdout)


def harvest_icon_tooltip(
    *,
    win: WindowInfo,
    img_size: tuple[int, int],
    base_img: Image.Image,
    icon_el: DetectedElement,
    ocr: Any,
    icon_cache: IconCache,
    move_cursor_fn: Callable[[int, int], None],
    capture_region_fn: Callable[[int, int, int, int], np.ndarray] = capture_region_rgb,
    initial_wait_ms: int = 150,
    poll_ms: int = 100,
    max_wait_ms: int = 850,
    settle_ms: int = 90,
) -> str | None:
    """Hover one unlabeled icon, diff clamped ROI, OCR tooltip, and persist in IconCache."""
    img_w, img_h = img_size
    bx1, by1, bx2, by2 = icon_el.box
    icx = (bx1 + bx2) // 2
    icy = (by1 + by2) // 2
    lx, ly = image_px_to_logical(float(icx), float(icy), win, img_size)

    roi_lx1, roi_ly1, roi_lx2, roi_ly2 = clamped_roi(lx - win.x, ly - win.y, win.w, win.h)
    abs_x = win.x + roi_lx1
    abs_y = win.y + roi_ly1
    rw = roi_lx2 - roi_lx1
    rh = roi_ly2 - roi_ly1

    before = capture_region_fn(abs_x, abs_y, rw, rh)
    bh, bw = before.shape[:2]
    sx = bw / max(1.0, float(rw))
    sy = bh / max(1.0, float(rh))
    sx_img = (img_w / max(1.0, float(win.w)))
    sy_img = (img_h / max(1.0, float(win.h)))
    icon_in_roi = (
        round((bx1 / sx_img - roi_lx1) * sx),
        round((by1 / sy_img - roi_ly1) * sy),
        round((bx2 / sx_img - roi_lx1) * sx),
        round((by2 / sy_img - roi_ly1) * sy),
    )

    move_cursor_fn(lx, ly)
    elapsed = initial_wait_ms
    time.sleep(initial_wait_ms / 1000.0)
    tbox: tuple[int, int, int, int] | None = None
    after = before
    while elapsed <= max_wait_ms:
        after = capture_region_fn(abs_x, abs_y, rw, rh)
        tbox = find_tooltip_box(before, after, icon_in_roi)
        if tbox is not None:
            time.sleep(settle_ms / 1000.0)
            after = capture_region_fn(abs_x, abs_y, rw, rh)
            tbox = find_tooltip_box(before, after, icon_in_roi) or tbox
            break
        time.sleep(poll_ms / 1000.0)
        elapsed += poll_ms

    if tbox is None:
        return None
    tx1, ty1, tx2, ty2 = tbox
    tip_img = Image.fromarray(after[ty1:ty2, tx1:tx2], mode="RGB")
    ocr_items = ocr.detect(tip_img)
    if not ocr_items:
        return None
    raw_text = "\n".join(txt for _b, txt, _c in ocr_items)
    avg_conf = sum(c for _b, _t, c in ocr_items) / len(ocr_items)
    cleaned = clean_tooltip_text(raw_text, avg_conf)
    if cleaned is None:
        return None
    label, shortcut = cleaned
    dhash = icon_el.dhash or compute_dhash(base_img, icon_el.box)
    vec = compute_icon_vec(base_img, icon_el.box)
    icon_el.dhash = dhash
    icon_cache.store(dhash, win.app, label, shortcut, vec=vec)
    return f"{label} [{shortcut}]" if shortcut else label


def _is_edge_toolbar_icon(box: tuple[int, int, int, int], img_w: int, img_h: int) -> bool:
    cx = (box[0] + box[2]) / 2.0
    cy = (box[1] + box[3]) / 2.0
    return cx <= img_w * 0.18 or cx >= img_w * 0.82 or cy <= img_h * 0.18 or cy >= img_h * 0.82


def harvest_toolbar_icons(
    *,
    compositor: Any,
    perception: Any,
    win: WindowInfo,
    base_img: Image.Image,
    elements: list[DetectedElement],
    max_icons: int = 32,
    abort_event: Any = None,
    interrupt_event: Any = None,
) -> int:
    """Sweep unlabeled icons (edge-docked toolbars first) to populate IconCache."""
    img_w, img_h = base_img.size
    unlabeled = [el for el in elements if el.kind == "icon" and not el.label]
    # Prioritize edge-docked toolbar icons so center-canvas clutter never starves toolbars.
    targets = sorted(
        unlabeled,
        key=lambda el: (0 if _is_edge_toolbar_icon(el.box, img_w, img_h) else 1, el.box[1] // 16, el.box[0]),
    )[:max_icons]
    if not targets:
        return 0
    ocr = perception._get_ocr()
    icon_cache = perception._icon_cache
    orig_pos = compositor.cursor_pos()
    learned = 0
    try:
        for el in targets:
            if (abort_event is not None and abort_event.is_set()) or (interrupt_event is not None and interrupt_event.is_set()):
                break
            # Adjacent toolbar icons often skip hover delay after the first tooltip opens.
            label = harvest_icon_tooltip(
                win=win,
                img_size=base_img.size,
                base_img=base_img,
                icon_el=el,
                ocr=ocr,
                icon_cache=icon_cache,
                move_cursor_fn=compositor.move_cursor,
            )
            if label:
                el.label = label
                learned += 1
    finally:
        try:
            compositor.move_cursor(orig_pos[0], orig_pos[1])
        except (CompositorError, OSError):
            pass
    return learned
