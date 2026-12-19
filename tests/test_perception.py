from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest
from grounding_layout import DetectedElement, box_iou, cell_bounds
from icon_cache import IconCache, compute_dhash
from models import ModelError, install_from_dir, model_status, verify_manifest
from perception import (
    PerceptionEngine,
    decode_yolov9_heads,
    decode_yolov9_output,
    letterbox_image,
)
from PIL import Image, ImageDraw


class FakeOcr:
    def __init__(self, items):
        self.items = items
        self.calls = 0

    def detect(self, image):
        self.calls += 1
        return list(self.items)


class FakeDetector:
    def __init__(self, boxes):
        self.boxes = boxes
        self.calls = 0

    def detect(self, image):
        self.calls += 1
        return list(self.boxes)


def _synthetic_ui(width: int = 1280, height: int = 720) -> Image.Image:
    img = Image.new("RGB", (width, height), (28, 30, 36))
    draw = ImageDraw.Draw(img)
    draw.rectangle([40, 20, 120, 52], fill=(70, 130, 180))
    draw.rectangle([140, 20, 260, 52], fill=(50, 55, 65))
    draw.rectangle([40, 120, 200, 160], fill=(180, 60, 60))
    return img


def test_tile_diff_cache_hit_and_invalidation(tmp_path: Path):
    img = _synthetic_ui()
    ocr = FakeOcr([((140, 20, 260, 52), "Search", 0.98)])
    det = FakeDetector([
        ((40, 20, 80, 52), 0.91),
        ((142, 21, 258, 51), 0.85),  # overlaps OCR > 0.6 -> suppressed
    ])
    cache = IconCache(tmp_path / "icons.db")
    engine = PerceptionEngine(ocr=ocr, detector=det, icon_cache=cache)

    first = engine.parse(img, window_key="w1", app_class="kitty", include_ascii=True)
    assert first.cache_hit is False
    assert first.changed_tiles == 144
    assert ocr.calls == 1
    assert det.calls == 1
    assert [el.kind for el in first.elements] == ["icon", "clickable_text"]
    assert first.elements[0].neighbor == 'left of "Search"'
    assert first.ascii_map is not None
    assert "[1]" in first.ascii_map
    assert "[2] Search" in first.ascii_map

    second = engine.parse(img, window_key="w1", app_class="kitty")
    assert second.cache_hit is True
    assert second.changed_tiles == 0
    assert ocr.calls == 1
    assert det.calls == 1

    modified = img.copy()
    ImageDraw.Draw(modified).rectangle([900, 500, 980, 540], fill=(220, 220, 220))
    third = engine.parse(modified, window_key="w1", app_class="kitty")
    assert third.cache_hit is False
    assert 0 < third.changed_tiles < 144
    assert ocr.calls == 2
    cache.close()


def test_dhash_icon_cache_and_crop_bounds(tmp_path: Path):
    img = _synthetic_ui(800, 600)
    box = (40, 20, 80, 52)
    h = compute_dhash(img, box)
    assert len(h) == 16

    cache = IconCache(tmp_path / "icons.db")
    cache.store(h, "kitty", "Settings")

    ocr = FakeOcr([((140, 20, 260, 52), "Search", 0.99)])
    det = FakeDetector([(box, 0.88)])
    engine = PerceptionEngine(ocr=ocr, detector=det, icon_cache=cache)

    res = engine.parse(img, window_key="w2", app_class="kitty", crop_spec="1", crops_dir=tmp_path / "crops")
    assert res.elements[0].label == "Settings"
    assert res.crop_path is not None
    crop_img = Image.open(res.crop_path)
    assert crop_img.size == (512, 512)

    res_cell = engine.parse(img, window_key="w2", app_class="kitty", crop_spec="A1", crops_dir=tmp_path / "crops")
    assert res_cell.crop_path is not None and Path(res_cell.crop_path).is_file()
    cache.close()


def test_decode_yolov9_output_nms_and_letterbox():
    img = Image.new("RGB", (1280, 720), (0, 0, 0))
    tensor_in, scale, pad = letterbox_image(img, 640)
    assert tensor_in.shape == (1, 3, 640, 640)

    # Construct [1, 5, 3] tensor in letterbox 640x640 coordinates
    raw = np.zeros((1, 5, 3), dtype=np.float32)
    raw[0, :, 0] = [320, 320, 40, 40, 0.9]
    raw[0, :, 1] = [321, 321, 40, 40, 0.6]  # overlaps box 0 -> suppressed by NMS
    raw[0, :, 2] = [100, 200, 20, 20, 0.1]  # below conf_thresh 0.15 -> filtered
    boxes = decode_yolov9_output(raw, conf_thresh=0.15, iou_thresh=0.5, scale=scale, pad=pad, img_size=img.size)
    assert len(boxes) == 1
    assert boxes[0][1] == pytest.approx(0.9)

    # Test 6-tensor multi-scale TorchScript/OpenVINO head decoding
    cls80 = np.full((1, 1, 80, 80), -10.0, dtype=np.float32)
    box80 = np.zeros((1, 4, 80, 80), dtype=np.float32)
    cls80[0, 0, 20, 30] = 3.0  # logit 3.0 -> sigmoid > 0.95
    box80[0, :, 20, 30] = [2.0, 2.0, 2.0, 2.0]  # 4*8 = 32px box around cell (30,20)
    heads = [
        cls80,
        box80,
        np.full((1, 1, 40, 40), -10.0, dtype=np.float32),
        np.zeros((1, 4, 40, 40), dtype=np.float32),
        np.full((1, 1, 20, 20), -10.0, dtype=np.float32),
        np.zeros((1, 4, 20, 20), dtype=np.float32),
    ]
    hboxes = decode_yolov9_heads(heads, conf_thresh=0.15, iou_thresh=0.5, scale=scale, pad=pad, img_size=img.size)
    assert len(hboxes) == 1
    assert hboxes[0][1] > 0.9


def test_cell_bounds_and_iou_validation():
    assert box_iou((0, 0, 10, 10), (20, 20, 30, 30)) == 0.0
    assert box_iou((0, 0, 10, 10), (0, 0, 10, 10)) == 1.0
    assert cell_bounds("A1", 800, 800) == (0, 0, 100, 100)
    with pytest.raises(ValueError):
        cell_bounds("Z9", 800, 800)
    assert DetectedElement(1, "icon", "", (0, 0, 10, 10), 0.5).to_dict()["id"] == 1


def test_models_local_ir_checksum_verification(tmp_path: Path):
    src = tmp_path / "src_ir"
    src.mkdir()
    (src / "model.xml").write_text("<net/>", encoding="utf-8")
    (src / "model.bin").write_bytes(b"weights")
    (src / "LICENSE").write_text("MIT", encoding="utf-8")

    dest = tmp_path / "dest_ir"
    manifest = install_from_dir(src, dest)
    assert "model.xml" in manifest["sha256"]
    assert model_status(dest)["ready"] is True

    # Corrupt model.bin and verify integrity check fails
    (dest / "model.bin").write_bytes(b"tampered")
    with pytest.raises(ModelError):
        verify_manifest(dest)
    assert model_status(dest)["ready"] is False


def test_ppm_decode_and_until_stable_ignores_blink_tile(tmp_path: Path):
    from compositor import parse_ppm_rgb
    from observe_ops import capture_with_wait

    rgb = np.zeros((40, 60, 3), dtype=np.uint8)
    rgb[10:20, 15:25] = [12, 34, 56]
    ppm = b"P6\n60 40\n255\n" + rgb.tobytes()
    decoded = parse_ppm_rgb(ppm)
    assert decoded.shape == (40, 60, 3)
    assert tuple(decoded[12, 18]) == (12, 34, 56)

    # Simulate a blinking caret touching only 1 tile (top-left) across polls
    f_a = Image.new("RGB", (320, 180), (20, 20, 20))
    f_b = f_a.copy()
    ImageDraw.Draw(f_b).rectangle([2, 2, 6, 10], fill=(240, 240, 240))

    class BlinkComp:
        def __init__(self) -> None:
            self.n = 0

        def capture_window(self, win):
            self.n += 1
            return f_a if (self.n % 2 == 0) else f_b

    win = type("W", (), {"address": "0x1", "app": "foot"})()
    ocr = FakeOcr([((20, 20, 80, 40), "Prompt", 0.99)])
    det = FakeDetector([])
    cache = IconCache(tmp_path / "icons.db")
    eng = PerceptionEngine(ocr=ocr, detector=det, icon_cache=cache)
    _img, parsed, timed_out = capture_with_wait(
        BlinkComp(), eng, win, until_stable=True, stable_ms=25, blink_tiles=1, timeout_ms=400, poll_ms=5
    )
    assert timed_out is False
    assert parsed.elements[0].label == "Prompt"
    cache.close()


def test_dirty_crops_extraction_and_full_frame_fallback():
    from dirty_crops import extract_padded_dirty_crops

    base = np.full((720, 1280, 3), 24, dtype=np.uint8)
    assert extract_padded_dirty_crops(base, base.copy()) == []

    small_change = base.copy()
    small_change[340:370, 700:820] = (230, 230, 230)
    crops = extract_padded_dirty_crops(base, small_change)
    assert crops is not None and len(crops) == 1
    x1, y1, x2, y2 = crops[0]
    assert x1 <= 700 - 64 and y1 <= 340 - 32
    assert x2 >= 820 + 64 and y2 >= 370 + 32

    huge_change = base.copy()
    huge_change[40:680, 80:1200] = (200, 200, 200)
    assert extract_padded_dirty_crops(base, huge_change) is None


def test_perception_engine_cropped_inference_and_core_border_filtering(tmp_path: Path):
    base = _synthetic_ui(1280, 720)
    updated = base.copy()
    ImageDraw.Draw(updated).rectangle([700, 340, 820, 372], fill=(210, 210, 210))

    class CropAwareOcr:
        def __init__(self) -> None:
            self.sizes: list[tuple[int, int]] = []

        def detect(self, image: Image.Image):
            self.sizes.append(image.size)
            if image.size == (1280, 720):
                return [
                    ((40, 20, 120, 52), "Save", 0.99),
                    ((700, 340, 820, 372), "OldLabel", 0.95),
                ]
            # Inside localized crop: return an inner detection + a sliced 12px border fragment that must drop
            w, h = image.size
            return [
                ((64, 32, min(w - 20, 184), min(h - 20, 64)), "NewLabel", 0.98),
                ((1, 20, 10, 40), "BorderClip", 0.80),
            ]

    ocr = CropAwareOcr()
    det = FakeDetector([])
    cache = IconCache(tmp_path / "icons.db")
    eng = PerceptionEngine(ocr=ocr, detector=det, icon_cache=cache)

    first = eng.parse(base, window_key="w1")
    assert first.crop_count == 0
    assert sorted(el.label for el in first.elements) == ["OldLabel", "Save"]

    second = eng.parse(updated, window_key="w1")
    assert second.cache_hit is False
    assert second.crop_count == 1
    assert ocr.sizes[1] != (1280, 720)
    labels = sorted(el.label for el in second.elements)
    assert labels == ["NewLabel", "Save"]

    # Full-screen repaint (>50% area) falls back cleanly to full-frame inference
    full_repaint = Image.new("RGB", (1280, 720), (240, 240, 240))
    third = eng.parse(full_repaint, window_key="w1")
    assert third.crop_count == 0
    assert ocr.sizes[2] == (1280, 720)
    cache.close()
