"""Unit tests for scripts/toolbar_edges.py."""

from __future__ import annotations

from PIL import Image, ImageDraw
from toolbar_edges import detect_perimeter_icon_boxes


def test_detect_perimeter_icon_boxes_recovers_dark_canvas_toolbar_icons() -> None:
    img = Image.new("RGB", (640, 480), (24, 24, 34))
    draw = ImageDraw.Draw(img)
    # Two bright toolbar glyphs inside the left <=80px strip (simulating + New, Settings).
    draw.line((20, 340, 44, 340), fill=(235, 235, 240), width=3)
    draw.line((32, 328, 32, 352), fill=(235, 235, 240), width=3)
    draw.ellipse((20, 400, 44, 424), outline=(235, 235, 240), width=3)
    # Center-canvas icon (>80px from every edge) must be ignored.
    draw.rectangle((300, 220, 330, 250), outline=(235, 235, 240), width=3)

    found = detect_perimeter_icon_boxes(img, existing_boxes=[], band_px=80)
    boxes = [b for b, _ in found]
    assert len(boxes) == 2
    assert all(b[2] <= 80 for b in boxes)

    # Deduplicate against an existing overlapping detection.
    deduped = detect_perimeter_icon_boxes(img, existing_boxes=[boxes[0]], band_px=80, iou_thresh=0.3)
    assert len(deduped) == 1
