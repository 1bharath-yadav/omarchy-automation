"""Tests for OpenVINO OCR adaptive batching, scroll fast path, and parallel execution."""

from __future__ import annotations

import threading
import time
from pathlib import Path

import numpy as np
from dirty_crops import detect_vertical_scroll, verify_scroll_elements
from grounding_layout import DetectedElement
from icon_cache import IconCache
from ov_ocr import run_adaptive_rec
from perception import PerceptionEngine
from PIL import Image, ImageDraw, ImageFont


def _load_font(size: int = 16) -> ImageFont.ImageFont | ImageFont.FreeTypeFont:
    for path in ("/usr/share/fonts/TTF/DejaVuSansMono.ttf", "/usr/share/fonts/TTF/DejaVuSans.ttf"):
        if Path(path).is_file():
            return ImageFont.truetype(path, size)
    return ImageFont.load_default()


def test_run_adaptive_rec_splits_widths_and_restores_order():
    calls: list[tuple[int, int]] = []

    class FakeTextRec:
        rec_batch_num = 6

        def __call__(self, imgs):
            calls.append((self.rec_batch_num, len(imgs)))
            return [(f"w{img.shape[1]}", 0.99) for img in imgs], 0.01

    rec = FakeTextRec()
    imgs = [
        np.zeros((24, 120, 3), dtype=np.uint8),
        np.zeros((24, 600, 3), dtype=np.uint8),
        np.zeros((24, 80, 3), dtype=np.uint8),
        np.zeros((24, 450, 3), dtype=np.uint8),
    ]
    out, _ = run_adaptive_rec(rec, imgs, narrow_thresh_px=320, narrow_batch=4)
    assert [t for t, _ in out] == ["w120", "w600", "w80", "w450"]
    assert (4, 2) in calls
    assert (1, 2) in calls
    assert rec.rec_batch_num == 6


def test_scroll_detection_keeps_static_chrome_shifts_body_and_marks_changed():
    w, h = 800, 600
    font = _load_font(18)
    prev = Image.new("RGB", (w, h), (22, 24, 28))
    draw = ImageDraw.Draw(prev)
    # Static top chrome
    draw.rectangle((0, 0, w, 46), fill=(40, 44, 52))
    draw.text((20, 14), "HeaderTab", fill=(240, 240, 245), font=font)
    # Repeating text body rows
    for row in range(18):
        y = 70 + row * 28
        draw.text((120, y), f"Line item {row:02d} — alpha beta gamma delta", fill=(220, 224, 230), font=font)

    prev_arr = np.asarray(prev)
    dy = -28
    curr_arr = prev_arr.copy()
    # Scroll only interior (y=50..560) up by 28px; top chrome stays fixed.
    interior = prev_arr[50:560, :]
    curr_arr[50 : 560 + dy, :] = interior[-dy:, :]
    curr_arr[560 + dy : 560, :] = (22, 24, 28)

    # Also mutate one right-hand region to simulate a split pane changing independently
    curr_arr[120:155, 620:760] = (180, 70, 70)

    got_dy = detect_vertical_scroll(prev_arr, curr_arr)
    assert got_dy == dy

    cached = [
        DetectedElement(1, "clickable_text", "HeaderTab", (18, 12, 130, 38), 0.99),
        DetectedElement(2, "clickable_text", "Line item 05", (118, 210, 500, 232), 0.99),
        DetectedElement(3, "clickable_text", "PaneWidget", (620, 120, 760, 155), 0.95),
    ]
    res = verify_scroll_elements(prev_arr, curr_arr, cached, got_dy)
    assert res is not None
    kept, dirty = res
    by_label = {el.label: el.box for el in kept}
    assert by_label["HeaderTab"] == (18, 12, 130, 38)  # static chrome preserved
    assert by_label["Line item 05"] == (118, 210 + dy, 500, 232 + dy)  # shifted
    assert "PaneWidget" not in by_label  # mutated split pane dropped
    assert any(b[0] <= 620 and b[2] >= 760 and b[1] <= 120 and b[3] >= 155 for b in dirty)


def test_perception_engine_runs_ocr_and_detector_in_parallel(tmp_path: Path):
    barrier = threading.Barrier(2, timeout=2.0)

    class SyncOcr:
        def detect(self, image):
            barrier.wait()
            time.sleep(0.02)
            return [((20, 20, 100, 44), "Save", 0.99)]

    class SyncDet:
        def detect(self, image):
            barrier.wait()
            time.sleep(0.02)
            return [((120, 20, 152, 44), 0.92)]

    cache = IconCache(tmp_path / "icons.db")
    eng = PerceptionEngine(ocr=SyncOcr(), detector=SyncDet(), icon_cache=cache)
    img = Image.new("RGB", (640, 360), (28, 30, 36))
    res = eng.parse(img, window_key="par")
    assert len(res.elements) == 2
    eng.unload()
    cache.close()


def test_rapid_ocr_clamps_thin_strip_det_upscale():
    from perception import RapidOcrBackend

    seen_limits: list[int] = []

    class FakeDet:
        limit_side_len = 736
        preprocess_op = object()

        def __call__(self, arr):
            seen_limits.append(self.limit_side_len)
            return [], 0.0

    class FakeOcr:
        text_det = FakeDet()
        text_rec = object()

    backend = RapidOcrBackend.__new__(RapidOcrBackend)
    backend._ocr = FakeOcr()

    # Wide thin strip (1920x90) must clamp limit_side_len to 32 and restore afterward.
    assert backend.detect(Image.new("RGB", (1920, 90), (20, 20, 20))) == []
    assert seen_limits == [32]
    assert backend._ocr.text_det.limit_side_len == 736
    assert backend._ocr.text_det.preprocess_op is not None
