"""Unit tests for scripts/som_render.py."""

from __future__ import annotations

import os
import time
from pathlib import Path

import numpy as np
from grounding_layout import DetectedElement
from PIL import Image
from som_render import (
    compute_observe_warning,
    downscale_image,
    mask_sensitive_regions,
    prune_frames_dir,
    render_som_image,
    save_fallback_frame,
)


def _el(eid: int, kind: str, label: str, box: tuple[int, int, int, int], cell: str = "A1") -> DetectedElement:
    return DetectedElement(id=eid, kind=kind, label=label, box=box, confidence=0.9, cell=cell)


def test_downscale_image_caps_1280x720_and_never_upscales() -> None:
    big = Image.new("RGB", (1920, 1080), (40, 40, 40))
    scaled, factor = downscale_image(big)
    assert scaled.size == (1280, 720)
    assert abs(factor - (1280 / 1920)) < 1e-6

    small = Image.new("RGB", (640, 360), (40, 40, 40))
    same, factor2 = downscale_image(small)
    assert same.size == (640, 360)
    assert factor2 == 1.0


def test_mask_sensitive_regions_blacks_out_password_fields() -> None:
    img = Image.new("RGB", (300, 200), (220, 220, 220))
    els = [
        _el(1, "clickable_text", "Password", (20, 20, 120, 50)),
        _el(2, "clickable_text", "••••••", (20, 70, 120, 100)),
        _el(3, "clickable_text", "Save", (200, 140, 260, 170)),
    ]
    masked = mask_sensitive_regions(img, els)
    arr = np.asarray(masked)
    assert arr[35, 70].tolist() == [0, 0, 0]
    assert arr[85, 70].tolist() == [0, 0, 0]
    assert arr[155, 230].tolist() == [220, 220, 220]


def test_render_som_image_preserves_canvas_and_draws_tags() -> None:
    img = Image.new("RGB", (1920, 1080), (15, 20, 30))
    els = [_el(1, "icon", "Pen", (10, 100, 42, 132)), _el(2, "clickable_text", "Save", (10, 900, 80, 940))]
    som = render_som_image(img, els)
    assert som.size == (1280, 720)
    arr = np.asarray(som)
    # Center canvas interior must remain untouched.
    assert arr[360, 640].tolist() == [15, 20, 30]
    # Border region near icon 1 should contain cyan outline/tag pixels.
    roi = arr[55:95, 0:40]
    assert (roi[:, :, 2] > 200).any()


def test_prune_frames_dir_keeps_newest(tmp_path: Path) -> None:
    base_t = time.time() - 100.0
    for i in range(13):
        p = save_fallback_frame(Image.new("RGB", (64, 64), (i, i, i)), frame_id=f"f{i:02d}", fmt="png", frames_dir=tmp_path, keep=20)
        os.utime(p, (base_t + i, base_t + i))
    prune_frames_dir(tmp_path, keep=10)
    remaining = sorted(p.name for p in tmp_path.glob("*.png"))
    assert len(remaining) == 10
    assert "f00_image.png" not in remaining
    assert "f12_image.png" in remaining


def test_compute_observe_warning_triggers_on_low_conf_and_blank_canvas() -> None:
    # Dense labeled UI -> no warning.
    dense: list[DetectedElement] = []
    eid = 1
    for r in range(8):
        for c in range(8):
            dense.append(_el(eid, "clickable_text", f"Item {eid}", (c * 120 + 5, r * 90 + 5, c * 120 + 80, r * 90 + 40)))
            eid += 1
    assert compute_observe_warning(dense, (960, 720)) is None

    # Sparse dark canvas with unlabeled icons -> warning fires.
    sparse = [
        _el(1, "icon", "", (10, 100, 38, 128)),
        _el(2, "icon", "~Flag report", (10, 150, 38, 178)),
    ]
    warn = compute_observe_warning(sparse, (1920, 1080))
    assert warn is not None
    assert "unlabeled/low_conf" in warn
    assert "blank_area=" in warn
    assert "oa observe --som" in warn
