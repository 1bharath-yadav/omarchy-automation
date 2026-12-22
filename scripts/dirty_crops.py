"""Dirty-region 4x frame differencing, halo crop merging, and core-zone detection stitching."""

from __future__ import annotations

from dataclasses import replace

import cv2
import numpy as np
from grounding_layout import DetectedElement, box_iou, merge_ocr_and_icons


def _boxes_overlap(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> bool:
    return a[0] <= b[2] and b[0] <= a[2] and a[1] <= b[3] and b[1] <= a[3]


def merge_overlapping_boxes(boxes: list[tuple[int, int, int, int]]) -> list[tuple[int, int, int, int]]:
    """Iteratively merge any overlapping or touching (x1, y1, x2, y2) rectangles."""
    pending = list(boxes)
    merged: list[tuple[int, int, int, int]] = []
    while pending:
        cur = pending.pop(0)
        changed = True
        while changed:
            changed = False
            rest: list[tuple[int, int, int, int]] = []
            for other in pending:
                if _boxes_overlap(cur, other):
                    cur = (
                        min(cur[0], other[0]),
                        min(cur[1], other[1]),
                        max(cur[2], other[2]),
                        max(cur[3], other[3]),
                    )
                    changed = True
                else:
                    rest.append(other)
            pending = rest
        merged.append(cur)
    merged.sort(key=lambda b: (b[1], b[0]))
    return merged


def extract_padded_dirty_crops(
    prev_rgb: np.ndarray,
    curr_rgb: np.ndarray,
    *,
    scale: int = 4,
    diff_thresh: int = 12,
    pad_x: int = 64,
    pad_y: int = 32,
    max_area_ratio: float = 0.50,
) -> list[tuple[int, int, int, int]] | None:
    """Compute merged padded dirty regions between two RGB frames; None signals full-frame fallback."""
    if prev_rgb.shape != curr_rgb.shape or curr_rgb.ndim != 3:
        return None
    h, w, _ = curr_rgb.shape
    if h <= 0 or w <= 0:
        return None

    sc = max(1, int(scale))
    dw = max(1, w // sc)
    dh = max(1, h // sc)
    prev_small = cv2.resize(prev_rgb, (dw, dh), interpolation=cv2.INTER_AREA)
    curr_small = cv2.resize(curr_rgb, (dw, dh), interpolation=cv2.INTER_AREA)

    diff = cv2.absdiff(prev_small, curr_small)
    gray = diff.max(axis=2)
    _, mask = cv2.threshold(gray, int(diff_thresh), 255, cv2.THRESH_BINARY)
    if cv2.countNonZero(mask) == 0:
        return []

    kx = max(3, min(24, dw // 16))
    ky = max(3, min(12, dh // 16))
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (kx, ky))
    dilated = cv2.dilate(mask, kernel, iterations=1)
    contours, _ = cv2.findContours(dilated, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not contours:
        return []

    padded: list[tuple[int, int, int, int]] = []
    for cnt in contours:
        rx, ry, rw, rh = cv2.boundingRect(cnt)
        x1 = max(0, rx * sc - pad_x)
        y1 = max(0, ry * sc - pad_y)
        x2 = min(w, (rx + rw) * sc + pad_x)
        y2 = min(h, (ry + rh) * sc + pad_y)
        if x2 > x1 and y2 > y1:
            padded.append((x1, y1, x2, y2))

    merged = merge_overlapping_boxes(padded)
    total_area = sum((b[2] - b[0]) * (b[3] - b[1]) for b in merged)
    if total_area / float(w * h) > max_area_ratio:
        return None
    return merged


def snap_dirty_rects_to_cached_boxes(
    crops: list[tuple[int, int, int, int]],
    cached_elements: list[DetectedElement],
    img_w: int,
    img_h: int,
    *,
    pad_x: int = 12,
    pad_y: int = 4,
    max_area_ratio: float = 0.50,
) -> list[tuple[int, int, int, int]] | None:
    """Expand dirty crop boxes to enclose intersecting cached element boxes so edge words are not clipped."""
    if not crops or not cached_elements or img_w <= 0 or img_h <= 0:
        return crops
    snapped: list[tuple[int, int, int, int]] = []
    for x1, y1, x2, y2 in crops:
        changed = True
        while changed:
            changed = False
            for el in cached_elements:
                bx1, by1, bx2, by2 = el.box
                if bx1 < x2 and bx2 > x1 and by1 < y2 and by2 > y1:
                    nx1 = max(0, min(x1, bx1 - pad_x))
                    ny1 = max(0, min(y1, by1 - pad_y))
                    nx2 = min(img_w, max(x2, bx2 + pad_x))
                    ny2 = min(img_h, max(y2, by2 + pad_y))
                    if (nx1, ny1, nx2, ny2) != (x1, y1, x2, y2):
                        x1, y1, x2, y2 = nx1, ny1, nx2, ny2
                        changed = True
        snapped.append((x1, y1, x2, y2))
    merged = merge_overlapping_boxes(snapped)
    total_area = sum((b[2] - b[0]) * (b[3] - b[1]) for b in merged)
    if total_area / float(img_w * img_h) > max_area_ratio:
        return None
    return merged


def is_icon_sized_box(
    box: tuple[int, int, int, int],
    *,
    min_px: int = 12,
    max_px: int = 84,
    min_aspect: float = 0.45,
    max_aspect: float = 2.2,
) -> bool:
    """Return True for compact icon-shaped boxes (excluding wide text buttons/cards/banners)."""
    bw = box[2] - box[0]
    bh = box[3] - box[1]
    if not (min_px <= bw <= max_px and min_px <= bh <= max_px):
        return False
    ratio = bw / max(1.0, float(bh))
    return min_aspect <= ratio <= max_aspect


def should_run_icon_detect(
    crops: list[tuple[int, int, int, int]],
    cached_elements: list[DetectedElement],
    *,
    min_dim: int = 48,
    text_line_max_h: int = 136,
    text_line_min_aspect: float = 2.5,
) -> bool:
    """Return False to skip full-frame icon_detect on tiny or single-line text dirty crops."""
    if not crops:
        return False
    cached_icons = [el.box for el in cached_elements if el.kind == "icon"]
    for crop in crops:
        x1, y1, x2, y2 = crop
        cw = x2 - x1
        ch = y2 - y1
        if any(_boxes_overlap(crop, ibox) for ibox in cached_icons):
            return True
        if cw < min_dim or ch < min_dim:
            continue
        if ch <= text_line_max_h and (cw / max(1.0, float(ch))) >= text_line_min_aspect:
            continue
        return True
    return False


def crop_core_zone(
    crop_box: tuple[int, int, int, int],
    img_w: int,
    img_h: int,
    *,
    border_px: int = 12,
) -> tuple[int, int, int, int]:
    """Return the inner core rectangle excluding halo borders that do not touch frame edges."""
    x1, y1, x2, y2 = crop_box
    cx1 = 0 if x1 <= 0 else min(x2, x1 + border_px)
    cy1 = 0 if y1 <= 0 else min(y2, y1 + border_px)
    cx2 = img_w if x2 >= img_w else max(cx1, x2 - border_px)
    cy2 = img_h if y2 >= img_h else max(cy1, y2 - border_px)
    return (cx1, cy1, cx2, cy2)


def _in_box(px: float, py: float, box: tuple[int, int, int, int]) -> bool:
    return box[0] <= px <= box[2] and box[1] <= py <= box[3]


def merge_crop_detections(
    cached_elements: list[DetectedElement],
    crop_results: list[
        tuple[
            tuple[int, int, int, int],
            list[tuple[tuple[int, int, int, int], str, float]],
            list[tuple[tuple[int, int, int, int], float]],
        ]
    ],
    img_size: tuple[int, int],
    *,
    border_px: int = 12,
    iou_thresh: float = 0.3,
) -> list[DetectedElement]:
    """Replace cached detections inside crop cores with core-filtered full-coord crop detections."""
    img_w, img_h = img_size
    cores = [crop_core_zone(crop_box, img_w, img_h, border_px=border_px) for crop_box, _, _ in crop_results]

    survivors: list[DetectedElement] = []
    for el in cached_elements:
        cx = (el.box[0] + el.box[2]) / 2.0
        cy = (el.box[1] + el.box[3]) / 2.0
        if any(_in_box(cx, cy, core) or box_iou(el.box, core) > iou_thresh for core in cores):
            continue
        survivors.append(el)

    kept_fresh: list[DetectedElement] = []
    for (ox, oy, _, _), core, ocr_items, icon_boxes in (
        (cb, c, o, i) for (cb, o, i), c in zip(crop_results, cores)
    ):
        mapped_ocr = [((bx1 + ox, by1 + oy, bx2 + ox, by2 + oy), txt, conf) for (bx1, by1, bx2, by2), txt, conf in ocr_items]
        mapped_icons = [((bx1 + ox, by1 + oy, bx2 + ox, by2 + oy), conf) for (bx1, by1, bx2, by2), conf in icon_boxes]
        for el in merge_ocr_and_icons(mapped_ocr, mapped_icons):
            cx = (el.box[0] + el.box[2]) / 2.0
            cy = (el.box[1] + el.box[3]) / 2.0
            if not _in_box(cx, cy, core):
                continue
            if any(box_iou(el.box, prev.box) > 0.65 and el.kind == prev.kind for prev in kept_fresh):
                continue
            if any(box_iou(el.box, surv.box) > 0.65 and el.kind == surv.kind for surv in survivors):
                continue
            kept_fresh.append(el)

    return survivors + kept_fresh


def detect_vertical_scroll(
    prev_rgb: np.ndarray,
    curr_rgb: np.ndarray,
    *,
    chrome_px: int = 50,
    max_shift: int = 300,
    min_corr: float = 0.96,
    max_diff_frac: float = 0.05,
) -> int | None:
    """Detect an integer vertical scroll shift dy inside the window interior; None if no clean scroll."""
    if prev_rgb.shape != curr_rgb.shape or curr_rgb.ndim != 3:
        return None
    h, w, _ = curr_rgb.shape
    if h < 200 or w < 200:
        return None

    margin_y = min(chrome_px, h // 6)
    x1, x2 = int(w * 0.10), int(w * 0.90)
    cy = h // 2
    strip_h = min(48, max(16, (h - 2 * margin_y) // 4))
    sy_top = cy - strip_h // 2
    sy_bot = sy_top + strip_h
    if sy_top < margin_y or sy_bot > h - margin_y or x2 - x1 < 40:
        return None

    prev_g = cv2.cvtColor(prev_rgb[:, x1:x2], cv2.COLOR_RGB2GRAY)
    curr_g = cv2.cvtColor(curr_rgb[:, x1:x2], cv2.COLOR_RGB2GRAY)
    strip = prev_g[sy_top:sy_bot, :]
    if float(strip.std()) < 8.0:
        return None

    limit = min(max_shift, h // 3)
    search_top = max(margin_y, sy_top - limit)
    search_bot = min(h - margin_y, sy_bot + limit)
    if search_bot - search_top <= strip_h:
        return None

    res = cv2.matchTemplate(curr_g[search_top:search_bot, :], strip, cv2.TM_CCOEFF_NORMED)
    _, max_val, _, max_loc = cv2.minMaxLoc(res)
    dy = (search_top + max_loc[1]) - sy_top
    if max_val < min_corr or dy == 0 or abs(dy) > limit:
        return None

    # Verify ≥95% of overlapping inner-band pixels match within ±15 luma (tolerates cursor blink/selection).
    inner_top, inner_bot = margin_y, h - margin_y
    ov_prev_top = max(inner_top, inner_top - dy)
    ov_prev_bot = min(inner_bot, inner_bot - dy)
    if ov_prev_bot - ov_prev_top < strip_h:
        return None
    prev_ov = prev_g[ov_prev_top:ov_prev_bot, :].astype(np.int16)
    curr_ov = curr_g[ov_prev_top + dy : ov_prev_bot + dy, :].astype(np.int16)
    diff_frac = float((np.abs(prev_ov - curr_ov) > 15).mean())
    return int(dy) if diff_frac < max_diff_frac else None


def verify_scroll_elements(
    prev_rgb: np.ndarray,
    curr_rgb: np.ndarray,
    cached_elements: list[DetectedElement],
    dy: int,
    *,
    mad_thresh: float = 10.0,
    pad_px: int = 24,
    max_area_ratio: float = 0.50,
) -> tuple[list[DetectedElement], list[tuple[int, int, int, int]]] | None:
    """Keep static chrome, shift scrolled elements by dy, and return dirty boxes for changed regions."""
    h, w, _ = curr_rgb.shape
    prev_g = cv2.cvtColor(prev_rgb, cv2.COLOR_RGB2GRAY)
    curr_g = cv2.cvtColor(curr_rgb, cv2.COLOR_RGB2GRAY)

    # Exposed band at bottom (scroll down, dy < 0) or top (scroll up, dy > 0).
    exp_h = max(64, abs(dy) + 2 * pad_px)
    if dy < 0:
        exposed: tuple[int, int, int, int] = (0, max(0, h - exp_h), w, h)
    else:
        exposed = (0, 0, w, min(h, exp_h))

    kept: list[DetectedElement] = []
    dirty_boxes: list[tuple[int, int, int, int]] = [exposed]

    for el in cached_elements:
        x1, y1, x2, y2 = el.box
        cx1, cy1 = max(0, x1), max(0, y1)
        cx2, cy2 = min(w, x2), min(h, y2)
        if cx2 <= cx1 or cy2 <= cy1:
            continue
        patch = prev_g[cy1:cy2, cx1:cx2].astype(np.int16)
        unshifted_mad = float(np.abs(patch - curr_g[cy1:cy2, cx1:cx2].astype(np.int16)).mean())

        ny1, ny2 = cy1 + dy, cy2 + dy
        shifted_mad: float | None = None
        if 0 <= ny1 and ny2 <= h:
            shifted_mad = float(np.abs(patch - curr_g[ny1:ny2, cx1:cx2].astype(np.int16)).mean())

        # Prefer shifted only when it is strictly closer than unshifted (catches 1-char diffs in repeating lines).
        if shifted_mad is not None and shifted_mad < mad_thresh and shifted_mad + 0.5 < unshifted_mad:
            shifted_box = (x1, y1 + dy, x2, y2 + dy)
            cy_mid = (shifted_box[1] + shifted_box[3]) / 2.0
            if not (exposed[1] <= cy_mid <= exposed[3]):
                kept.append(replace(el, box=shifted_box))
            continue
        if unshifted_mad < mad_thresh:
            kept.append(el)
            continue

        # Neither static nor cleanly shifted: re-detect its current neighborhood.
        dirty_boxes.append((max(0, cx1 - pad_px), max(0, cy1 - pad_px), min(w, cx2 + pad_px), min(h, cy2 + pad_px)))

    merged = merge_overlapping_boxes(dirty_boxes)
    total_area = sum((b[2] - b[0]) * (b[3] - b[1]) for b in merged)
    if total_area / float(w * h) > max_area_ratio:
        return None
    return kept, merged
