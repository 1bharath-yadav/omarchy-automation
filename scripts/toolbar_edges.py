"""Perimeter toolbar-band edge detector to recover dark-canvas icons missed by YOLOv9-E."""

from __future__ import annotations

import cv2
import numpy as np
from dirty_crops import is_icon_sized_box
from grounding_layout import box_iou
from PIL import Image

DEFAULT_BAND_PX = 80
DEFAULT_IOU_THRESH = 0.30
DEFAULT_CONF = 0.42


def _extract_strip_boxes(
    gray: np.ndarray,
    *,
    ox: int,
    oy: int,
    min_std: float = 10.0,
) -> list[tuple[int, int, int, int]]:
    sh, sw = gray.shape[:2]
    if sh < 12 or sw < 12 or float(np.std(gray)) < min_std:
        return []
    # Only scan strips with a mostly flat toolbar background (skip photo/video thumbnail rows).
    bg_med = float(np.median(gray))
    flat_frac = float(np.mean(np.abs(gray.astype(np.float32) - bg_med) <= 18.0))
    if flat_frac < 0.55:
        return []
    # Adaptive thresholding captures both light-on-dark and dark-on-light glyphs.
    blur = cv2.GaussianBlur(gray, (3, 3), 0)
    bw_light = cv2.adaptiveThreshold(blur, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, 15, -6)
    bw_dark = cv2.adaptiveThreshold(blur, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY_INV, 15, 6)
    # Use whichever polarity has sparse foreground (glyphs occupy far less area than background).
    frac_l = float(np.count_nonzero(bw_light)) / float(bw_light.size)
    frac_d = float(np.count_nonzero(bw_dark)) / float(bw_dark.size)
    mask = bw_light if frac_l <= frac_d else bw_dark
    if min(frac_l, frac_d) < 0.002 or min(frac_l, frac_d) > 0.45:
        return []

    # Small dilation joins broken strokes inside a single glyph without merging adjacent buttons.
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (3, 3))
    joined = cv2.dilate(mask, kernel, iterations=1)
    contours, _ = cv2.findContours(joined, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    boxes: list[tuple[int, int, int, int]] = []
    for cnt in contours:
        x, y, w, h = cv2.boundingRect(cnt)
        # Skip thin 1-2px separator lines and giant borders.
        if w < 12 or h < 12 or w > 84 or h > 84:
            continue
        area_ratio = float(cv2.countNonZero(mask[y : y + h, x : x + w])) / float(max(1, w * h))
        if area_ratio < 0.05 or area_ratio > 0.92:
            continue
        # Reject solid flat button rectangles (no internal glyph stroke variation).
        pad = max(2, min(w, h) // 6)
        interior = gray[y + pad : max(y + pad + 1, y + h - pad), x + pad : max(x + pad + 1, x + w - pad)]
        if interior.size < 9 or float(np.std(interior)) < 12.0:
            continue
        box = (ox + x, oy + y, ox + x + w, oy + y + h)
        if is_icon_sized_box(box):
            boxes.append(box)
    return boxes


def detect_perimeter_icon_boxes(
    image: Image.Image,
    *,
    existing_boxes: list[tuple[int, int, int, int]],
    band_px: int = DEFAULT_BAND_PX,
    iou_thresh: float = DEFAULT_IOU_THRESH,
) -> list[tuple[tuple[int, int, int, int], float]]:
    """Detect missed toolbar icons along the four <=band_px perimeter strips."""
    gray_full = np.asarray(image.convert("L"), dtype=np.uint8)
    h, w = gray_full.shape[:2]
    b = max(24, int(band_px))
    if w < 48 or h < 48:
        return []

    strips = [
        (0, 0, w, min(h, b)),                  # top
        (0, max(0, h - b), w, h),              # bottom
        (0, 0, min(w, b), h),                  # left
        (max(0, w - b), 0, w, h),              # right
    ]
    raw_boxes: list[tuple[int, int, int, int]] = []
    for x1, y1, x2, y2 in strips:
        raw_boxes.extend(_extract_strip_boxes(gray_full[y1:y2, x1:x2], ox=x1, oy=y1))

    accepted: list[tuple[int, int, int, int]] = []
    for cand in raw_boxes:
        if any(box_iou(cand, ex) >= iou_thresh for ex in existing_boxes):
            continue
        if any(box_iou(cand, ex) >= iou_thresh for ex in accepted):
            continue
        accepted.append(cand)
    return [(box, DEFAULT_CONF) for box in accepted]
