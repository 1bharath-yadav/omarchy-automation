"""Dirty-region 4x frame differencing, halo crop merging, and core-zone detection stitching."""

from __future__ import annotations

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
