"""Non-AT-SPI perception engine: tile diffing, RapidOCR, OpenVINO YOLOv9-E, and dHash."""

from __future__ import annotations

import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

import numpy as np
import xxhash
from dirty_crops import (
    detect_vertical_scroll,
    extract_padded_dirty_crops,
    is_icon_sized_box,
    merge_crop_detections,
    should_run_icon_detect,
    snap_dirty_rects_to_cached_boxes,
    verify_scroll_elements,
)
from grounding_layout import (
    DetectedElement,
    box_iou,
    cell_bounds,
    enrich_neighbors,
    merge_ocr_and_icons,
    render_ascii_map,
    save_crop,
    sort_reading_order,
)
from icon_cache import IconCache, compute_dhash, compute_icon_vec
from models import default_cache_dir, default_models_dir, verify_manifest
from ov_ocr import create_rapidocr, run_adaptive_rec
from PIL import Image


class OcrBackend(Protocol):
    def detect(self, image: Image.Image) -> list[tuple[tuple[int, int, int, int], str, float]]: ...


class IconDetectorBackend(Protocol):
    def detect(self, image: Image.Image) -> list[tuple[tuple[int, int, int, int], float]]: ...


def tile_hashes(image: Any, cols: int = 16, rows: int = 9) -> list[str]:
    """Compute xxhash64 digests for a cols x rows grid of PIL Image or (H, W, 3) ndarray tiles."""
    arr = image if isinstance(image, np.ndarray) else np.asarray(image.convert("RGB"))
    h, w, _ = arr.shape
    tw = max(1, w // cols)
    th = max(1, h // rows)
    digests: list[str] = []
    for r in range(rows):
        y1 = r * th
        y2 = h if r == rows - 1 else (r + 1) * th
        for c in range(cols):
            x1 = c * tw
            x2 = w if c == cols - 1 else (c + 1) * tw
            tile = np.ascontiguousarray(arr[y1:y2, x1:x2])
            digests.append(xxhash.xxh64(tile.tobytes()).hexdigest())
    return digests


def dirty_tiles(prev: list[str] | None, curr: list[str]) -> list[int]:
    if prev is None or len(prev) != len(curr):
        return list(range(len(curr)))
    return [idx for idx, (a, b) in enumerate(zip(prev, curr)) if a != b]


def letterbox_image(image: Image.Image, target_size: int = 640) -> tuple[np.ndarray, float, tuple[int, int]]:
    """Resize preserving aspect ratio into a target_size x target_size NCHW float32 tensor."""
    rgb = image.convert("RGB")
    w, h = rgb.size
    scale = min(target_size / max(1, w), target_size / max(1, h))
    nw = max(1, round(w * scale))
    nh = max(1, round(h * scale))
    resized = rgb.resize((nw, nh), Image.Resampling.BILINEAR)
    canvas = np.full((target_size, target_size, 3), 114, dtype=np.uint8)
    pad_x = (target_size - nw) // 2
    pad_y = (target_size - nh) // 2
    canvas[pad_y : pad_y + nh, pad_x : pad_x + nw] = np.asarray(resized)
    chw = canvas.transpose(2, 0, 1).astype(np.float32) / 255.0
    return np.expand_dims(chw, axis=0), scale, (pad_x, pad_y)


def _nms(boxes: np.ndarray, scores: np.ndarray, iou_thresh: float) -> list[int]:
    if len(boxes) == 0:
        return []
    x1, y1, x2, y2 = boxes[:, 0], boxes[:, 1], boxes[:, 2], boxes[:, 3]
    areas = np.maximum(0.0, x2 - x1) * np.maximum(0.0, y2 - y1)
    order = scores.argsort()[::-1]
    keep: list[int] = []
    while order.size > 0:
        i = int(order[0])
        keep.append(i)
        if order.size == 1:
            break
        xx1 = np.maximum(x1[i], x1[order[1:]])
        yy1 = np.maximum(y1[i], y1[order[1:]])
        xx2 = np.minimum(x2[i], x2[order[1:]])
        yy2 = np.minimum(y2[i], y2[order[1:]])
        inter = np.maximum(0.0, xx2 - xx1) * np.maximum(0.0, yy2 - yy1)
        iou = inter / np.maximum(1e-6, areas[i] + areas[order[1:]] - inter)
        order = order[1:][iou <= iou_thresh]
    return keep


def decode_yolov9_output(
    tensor: np.ndarray,
    *,
    conf_thresh: float = 0.35,
    iou_thresh: float = 0.5,
    scale: float,
    pad: tuple[int, int],
    img_size: tuple[int, int],
) -> list[tuple[tuple[int, int, int, int], float]]:
    """Decode single-class YOLOv9-E [1, 5, N] output tensor into clipped image boxes."""
    arr = np.asarray(tensor, dtype=np.float32)
    if arr.ndim == 3:
        arr = arr[0]
    if arr.shape[0] == 5 and arr.shape[1] != 5:
        arr = arr.T
    if arr.ndim != 2 or arr.shape[1] < 5:
        return []

    scores = arr[:, 4]
    mask = scores >= conf_thresh
    if not np.any(mask):
        return []
    filtered = arr[mask]
    scores = scores[mask]

    cx, cy, bw, bh = filtered[:, 0], filtered[:, 1], filtered[:, 2], filtered[:, 3]
    pad_x, pad_y = pad
    x1 = (cx - bw / 2.0 - pad_x) / scale
    y1 = (cy - bh / 2.0 - pad_y) / scale
    x2 = (cx + bw / 2.0 - pad_x) / scale
    y2 = (cy + bh / 2.0 - pad_y) / scale

    w, h = img_size
    boxes = np.stack(
        [
            np.clip(x1, 0, w),
            np.clip(y1, 0, h),
            np.clip(x2, 0, w),
            np.clip(y2, 0, h),
        ],
        axis=1,
    )
    valid = (boxes[:, 2] > boxes[:, 0]) & (boxes[:, 3] > boxes[:, 1])
    boxes, scores = boxes[valid], scores[valid]
    keep = _nms(boxes, scores, iou_thresh)
    return [((int(boxes[i, 0]), int(boxes[i, 1]), int(boxes[i, 2]), int(boxes[i, 3])), float(scores[i])) for i in keep]


def decode_yolov9_heads(
    outputs: list[np.ndarray],
    *,
    conf_thresh: float = 0.15,
    iou_thresh: float = 0.5,
    scale: float,
    pad: tuple[int, int],
    img_size: tuple[int, int],
    input_size: int = 640,
) -> list[tuple[tuple[int, int, int, int], float]]:
    """Decode TorchScript/OpenVINO multi-scale [(1,1,H,W), (1,4,H,W), ...] heads."""
    by_hw: dict[tuple[int, int], dict[int, np.ndarray]] = {}
    for raw in outputs:
        arr = np.asarray(raw, dtype=np.float32)
        if arr.ndim != 4:
            continue
        _, ch, gh, gw = arr.shape
        by_hw.setdefault((gh, gw), {})[ch] = arr[0]

    all_boxes: list[np.ndarray] = []
    all_scores: list[np.ndarray] = []
    pad_x, pad_y = pad
    w, h = img_size

    for (gh, gw), pair in sorted(by_hw.items(), key=lambda item: item[0][0], reverse=True):
        if 1 not in pair or 4 not in pair:
            continue
        stride = input_size // max(1, gw)
        logits = pair[1][0].reshape(-1)
        probs = 1.0 / (1.0 + np.exp(-np.clip(logits, -30.0, 30.0)))
        mask = probs >= conf_thresh
        if not np.any(mask):
            continue

        shift = stride // 2
        xs = np.arange(0, input_size, stride, dtype=np.float32)[:gw] + shift
        ys = np.arange(0, input_size, stride, dtype=np.float32)[:gh] + shift
        grid_y, grid_x = np.meshgrid(ys, xs, indexing="ij")
        ax = grid_x.reshape(-1)[mask]
        ay = grid_y.reshape(-1)[mask]

        ltrb = pair[4].reshape(4, -1)[:, mask] * float(stride)
        x1 = (ax - ltrb[0] - pad_x) / scale
        y1 = (ay - ltrb[1] - pad_y) / scale
        x2 = (ax + ltrb[2] - pad_x) / scale
        y2 = (ay + ltrb[3] - pad_y) / scale
        boxes = np.stack([np.clip(x1, 0, w), np.clip(y1, 0, h), np.clip(x2, 0, w), np.clip(y2, 0, h)], axis=1)
        valid = (boxes[:, 2] > boxes[:, 0]) & (boxes[:, 3] > boxes[:, 1])
        if np.any(valid):
            all_boxes.append(boxes[valid])
            all_scores.append(probs[mask][valid])

    if not all_boxes:
        return []
    merged_boxes = np.concatenate(all_boxes, axis=0)
    merged_scores = np.concatenate(all_scores, axis=0)
    keep = _nms(merged_boxes, merged_scores, iou_thresh)
    return [((int(merged_boxes[i, 0]), int(merged_boxes[i, 1]), int(merged_boxes[i, 2]), int(merged_boxes[i, 3])), float(merged_scores[i])) for i in keep]


class RapidOcrBackend:
    """PP-OCRv4 using RapidOCR postproc backed by OpenVINO CPU (fallback ORT)."""

    def __init__(self) -> None:
        self._ocr = create_rapidocr()

    def detect(self, image: Image.Image) -> list[tuple[tuple[int, int, int, int], str, float]]:
        rgb = image.convert("RGB")
        scale = 1.5 if (rgb.width < 640 and rgb.height < 480 and rgb.width > 0 and rgb.height > 0) else 1.0
        if scale != 1.0:
            rgb = rgb.resize((round(rgb.width * scale), round(rgb.height * scale)), Image.Resampling.BICUBIC)
        arr = np.asarray(rgb)
        if hasattr(self._ocr, "text_det") and hasattr(self._ocr, "text_rec"):
            text_det = self._ocr.text_det
            ah, aw = arr.shape[:2]
            orig_limit = getattr(text_det, "limit_side_len", 736)
            orig_op = getattr(text_det, "preprocess_op", None)
            clamp_strip = min(ah, aw) < orig_limit and max(ah, aw) >= 640
            try:
                if clamp_strip:
                    # Prevent DBNet limit_type='min' from upscaling thin strips (e.g. 1920x90 -> 15712x736).
                    text_det.limit_side_len = 32
                    text_det.preprocess_op = None
                dt_boxes, _ = text_det(arr)
            finally:
                if clamp_strip:
                    text_det.limit_side_len = orig_limit
                    text_det.preprocess_op = orig_op
            if dt_boxes is None or len(dt_boxes) == 0:
                return []
            dt_boxes = self._ocr.sorted_boxes(dt_boxes)
            crop_list = self._ocr.get_crop_img_list(arr, dt_boxes)
            rec_res, _ = run_adaptive_rec(self._ocr.text_rec, crop_list)
            f_boxes, f_rec = self._ocr.filter_result(dt_boxes, rec_res)
            if not f_boxes or not f_rec:
                return []
            result = [(quad, txt, conf) for quad, (txt, conf) in zip(f_boxes, f_rec)]
        else:
            result, _ = self._ocr(arr)
        if not result:
            return []
        items: list[tuple[tuple[int, int, int, int], str, float]] = []
        for quad, text, conf in result:
            xs = [round(pt[0] / scale) for pt in quad]
            ys = [round(pt[1] / scale) for pt in quad]
            items.append(((min(xs), min(ys), max(xs), max(ys)), str(text), float(conf)))
        return items


class OpenVinoIconDetector:
    """OmniParser v2 icon_detect (default) / YOLOv9-E fallback on OpenVINO AUTO:GPU,CPU."""

    def __init__(self, model_dir: Path | None = None, cache_dir: Path | None = None) -> None:
        import openvino as ov

        target_dir = model_dir or default_models_dir()
        verify_manifest(target_dir)
        cache = cache_dir or default_cache_dir()
        cache.mkdir(parents=True, exist_ok=True, mode=0o700)
        core = ov.Core()
        core.set_property({"CACHE_DIR": str(cache)})
        device = os.environ.get("OMARCHY_AUTOMATION_OV_DEVICE", "AUTO:GPU,CPU")
        self._compiled = core.compile_model(str(target_dir / "model.xml"), device)
        self._outputs = list(self._compiled.outputs)
        self._infer_request = self._compiled.create_infer_request() if hasattr(self._compiled, "create_infer_request") else None

    @staticmethod
    def is_low_variance_icon(gray: np.ndarray, box: tuple[int, int, int, int]) -> bool:
        """Reject faint background/dot-grid false positives (std < 8 and ink < 2%)."""
        h, w = gray.shape[:2]
        x1, y1, x2, y2 = max(0, box[0]), max(0, box[1]), min(w, box[2]), min(h, box[3])
        if x2 - x1 < 4 or y2 - y1 < 4:
            return True
        crop = gray[y1:y2, x1:x2]
        if float(np.std(crop)) >= 8.0:
            return False
        bg = float(np.median(crop))
        return float(np.mean(np.abs(crop - bg) > 20.0)) < 0.02

    def detect(self, image: Image.Image) -> list[tuple[tuple[int, int, int, int], float]]:
        inp, scale, pad = letterbox_image(image, 640)
        res = self._infer_request.infer([inp]) if self._infer_request is not None else self._compiled([inp])
        tensors = [res[out] for out in self._outputs]
        raw = (
            decode_yolov9_output(tensors[0], scale=scale, pad=pad, img_size=image.size)
            if len(tensors) == 1
            else decode_yolov9_heads(tensors, scale=scale, pad=pad, img_size=image.size)
        )
        if not raw:
            return []
        rgb = np.asarray(image.convert("RGB"), dtype=np.uint8)
        gray = rgb[:, :, 0].astype(np.float32) * 0.299 + rgb[:, :, 1].astype(np.float32) * 0.587 + rgb[:, :, 2].astype(np.float32) * 0.114
        return [(box, score) for box, score in raw if not self.is_low_variance_icon(gray, box)]


@dataclass
class ParseResult:
    elements: list[DetectedElement]
    changed_tiles: int
    cache_hit: bool
    ascii_map: str | None = None
    crop_path: str | None = None
    crop_count: int = 0
    warning: str | None = None
    image_path: str | None = None
    som_path: str | None = None
    timings: dict[str, float] | None = None


class PerceptionEngine:
    """Tile-diffed RapidOCR + icon_detect_v3 + dHash + spatial-neighbor grounding."""

    def __init__(
        self,
        *,
        ocr: OcrBackend | None = None,
        detector: IconDetectorBackend | None = None,
        icon_cache: IconCache | None = None,
        icon_classifier: Any | None = None,
        max_windows: int | None = None,
    ) -> None:
        self._ocr = ocr
        self._detector = detector
        self._icon_cache = icon_cache or IconCache()
        self._icon_classifier = icon_classifier
        self._icon_classifier_init = icon_classifier is not None
        env_max = os.environ.get("OMARCHY_AUTOMATION_MAX_WINDOWS")
        resolved_max = max_windows if max_windows is not None else (int(env_max) if env_max else 32)
        self._max_windows = max(1, resolved_max)
        self._lock = threading.RLock()
        self._prev_hashes: dict[str, list[str]] = {}
        self._prev_elements: dict[str, list[DetectedElement]] = {}
        self._prev_rgb: dict[str, np.ndarray] = {}
        self._executor: ThreadPoolExecutor | None = None

    def _get_executor(self) -> ThreadPoolExecutor:
        if self._executor is None:
            self._executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="oa-perc")
        return self._executor

    def _get_ocr(self) -> OcrBackend:
        with self._lock:
            if self._ocr is None:
                self._ocr = RapidOcrBackend()
            return self._ocr

    def _get_detector(self) -> IconDetectorBackend:
        with self._lock:
            if self._detector is None:
                self._detector = OpenVinoIconDetector()
            return self._detector

    def _get_icon_classifier(self) -> Any | None:
        with self._lock:
            if not self._icon_classifier_init:
                self._icon_classifier_init = True
                from icon_classifier import SiglipIconClassifier

                cand = SiglipIconClassifier()
                self._icon_classifier = cand if cand.available() else None
            return self._icon_classifier

    def _classify_uncached_icons(self, pil_img: Image.Image, elements: list[DetectedElement]) -> tuple[float, float]:
        misses = [
            el for el in elements
            if el.kind == "icon" and not el.label and is_icon_sized_box(el.box)
        ]
        if not misses:
            if self._icon_classifier is not None and hasattr(self._icon_classifier, "maybe_unload"):
                self._icon_classifier.maybe_unload()
            return 0.0, 0.0
        clf = self._get_icon_classifier()
        if clf is None:
            return 0.0, 0.0
        labels = clf.classify_crops(pil_img, [el.box for el in misses])
        for el, lbl in zip(misses, labels, strict=True):
            if lbl:
                el.label = lbl
        return float(getattr(clf, "last_load_ms", 0.0)), float(getattr(clf, "last_infer_ms", 0.0))

    def unload(self) -> None:
        with self._lock:
            if self._executor is not None:
                self._executor.shutdown(wait=True)
                self._executor = None
            if self._icon_classifier is not None and hasattr(self._icon_classifier, "unload"):
                self._icon_classifier.unload()
            self._icon_classifier = None
            self._icon_classifier_init = False
            self._ocr = None
            self._detector = None
            self._prev_hashes.clear()
            self._prev_elements.clear()
            self._prev_rgb.clear()

    def _run_parallel(
        self, sub_img: Image.Image
    ) -> tuple[list[tuple[tuple[int, int, int, int], str, float]], list[tuple[tuple[int, int, int, int], float]]]:
        ocr = self._get_ocr()
        detector = self._get_detector()
        ex = self._get_executor()
        f_ocr = ex.submit(ocr.detect, sub_img)
        f_det = ex.submit(detector.detect, sub_img)
        return f_ocr.result(), f_det.result()

    def _detect_full_frame(self, pil_img: Image.Image, app_class: str) -> tuple[list[DetectedElement], dict[str, float]]:
        from toolbar_edges import detect_perimeter_icon_boxes

        t0 = time.perf_counter_ns()
        ocr_items, icon_boxes = self._run_parallel(pil_img)
        det_ocr_ms = round((time.perf_counter_ns() - t0) / 1_000_000.0, 1)

        t_edge = time.perf_counter_ns()
        existing = [item[0] for item in ocr_items] + [item[0] for item in icon_boxes]
        edge_icons = detect_perimeter_icon_boxes(pil_img, existing_boxes=existing)
        edge_ms = round((time.perf_counter_ns() - t_edge) / 1_000_000.0, 1)
        if edge_icons:
            icon_boxes = [*icon_boxes, *edge_icons]

        elements = merge_ocr_and_icons(ocr_items, icon_boxes)
        for el in elements:
            if el.kind == "icon":
                el.dhash = compute_dhash(pil_img, el.box)
                vec = compute_icon_vec(pil_img, el.box)
                cached_label = self._icon_cache.lookup(el.dhash, app_class, vec=vec)
                if cached_label:
                    el.label = cached_label
        cls_load_ms, cls_infer_ms = self._classify_uncached_icons(pil_img, elements)
        enrich_neighbors(elements)
        timings = {
            "det_ocr_ms": det_ocr_ms,
            "edge_ms": edge_ms,
            "cls_load_ms": cls_load_ms,
            "cls_infer_ms": cls_infer_ms,
        }
        return sort_reading_order(elements, *pil_img.size), timings

    def _refresh_cache_lru(
        self, window_key: str, hashes: list[str], elements: list[DetectedElement], curr_rgb: np.ndarray
    ) -> None:
        self._prev_hashes.pop(window_key, None)
        self._prev_elements.pop(window_key, None)
        self._prev_rgb.pop(window_key, None)
        self._prev_hashes[window_key] = hashes
        self._prev_elements[window_key] = elements
        self._prev_rgb[window_key] = curr_rgb
        while len(self._prev_elements) > self._max_windows:
            oldest = next(iter(self._prev_elements))
            self._prev_elements.pop(oldest, None)
            self._prev_hashes.pop(oldest, None)
            self._prev_rgb.pop(oldest, None)

    def parse(
        self,
        image: Any,
        *,
        window_key: str = "desktop",
        app_class: str = "unknown",
        include_ascii: bool = False,
        crop_spec: str | None = None,
        crops_dir: Path | None = None,
    ) -> ParseResult:
        pil_img = image if isinstance(image, Image.Image) else Image.fromarray(image, mode="RGB")
        curr_rgb = np.ascontiguousarray(image if isinstance(image, np.ndarray) else np.asarray(pil_img.convert("RGB")))
        with self._lock:
            hashes = tile_hashes(curr_rgb)
            dirty = dirty_tiles(self._prev_hashes.get(window_key), hashes)
            crop_count = 0
            timings: dict[str, float] | None = None
            if not dirty and window_key in self._prev_elements:
                elements = self._prev_elements.pop(window_key)
                self._prev_elements[window_key] = elements
                self._prev_hashes[window_key] = self._prev_hashes.pop(window_key)
                if window_key in self._prev_rgb:
                    self._prev_rgb[window_key] = self._prev_rgb.pop(window_key)
                if self._icon_classifier is not None and hasattr(self._icon_classifier, "maybe_unload"):
                    self._icon_classifier.maybe_unload()
                cache_hit = True
            else:
                prev_rgb = self._prev_rgb.get(window_key)
                cached_els = self._prev_elements.get(window_key)
                max_dirty_tiles = max(1, int(0.35 * len(hashes)))
                scroll_base_els: list[DetectedElement] | None = None
                crops: list[tuple[int, int, int, int]] | None = None
                if prev_rgb is not None and cached_els is not None and 0 < len(dirty) <= max_dirty_tiles:
                    crops = extract_padded_dirty_crops(prev_rgb, curr_rgb)
                    if crops:
                        crops = snap_dirty_rects_to_cached_boxes(crops, cached_els, *pil_img.size)
                elif prev_rgb is not None and cached_els is not None and len(dirty) > max_dirty_tiles:
                    dy = detect_vertical_scroll(prev_rgb, curr_rgb)
                    if dy is not None:
                        verified = verify_scroll_elements(prev_rgb, curr_rgb, cached_els, dy)
                        if verified is not None:
                            scroll_base_els, crops = verified
                if crops:
                    is_scroll = scroll_base_els is not None
                    ocr = self._get_ocr()
                    prev_icons = [el for el in (cached_els or []) if el.kind == "icon"]
                    run_det = (not is_scroll) and should_run_icon_detect(crops, cached_els or [])
                    if not run_det:
                        # Skip icon detector on verified text scrolls or tiny/text-line dirty crops.
                        crop_results = [(cb, ocr.detect(pil_img.crop(cb)), []) for cb in crops]
                        full_icons: list[tuple[tuple[int, int, int, int], float]] | None = None
                    else:
                        # Run OCR per dirty crop alongside at most 1x full-frame icon pass.
                        detector = self._get_detector()
                        ex = self._get_executor()
                        f_icons = ex.submit(detector.detect, pil_img)
                        crop_results = [(cb, ocr.detect(pil_img.crop(cb)), []) for cb in crops]
                        full_icons = f_icons.result()
                    base_els = scroll_base_els if scroll_base_els is not None else (cached_els or [])
                    elements = merge_crop_detections(base_els, crop_results, pil_img.size)
                    new_icons: list[DetectedElement] = []
                    if full_icons is not None:
                        ocr_els = [el for el in elements if el.kind == "clickable_text"]
                        icon_els = merge_ocr_and_icons([], full_icons)
                        elements = merge_ocr_and_icons(
                            [(el.box, el.label, el.confidence) for el in ocr_els],
                            [(el.box, el.confidence) for el in icon_els],
                        )
                        for el in elements:
                            if el.kind != "icon":
                                continue
                            # Reuse cached dhash/label for unchanged icons to avoid re-hashing & SigLIP cost.
                            match = next((p for p in prev_icons if box_iou(el.box, p.box) >= 0.70), None)
                            if match is not None:
                                el.dhash = match.dhash
                                if not el.label and match.label:
                                    el.label = match.label
                            else:
                                new_icons.append(el)
                    for el in elements:
                        if el.kind == "icon" and not el.dhash:
                            el.dhash = compute_dhash(pil_img, el.box)
                            vec = compute_icon_vec(pil_img, el.box)
                            cached_label = self._icon_cache.lookup(el.dhash, app_class, vec=vec)
                            if cached_label:
                                el.label = cached_label
                    if new_icons:
                        # Classify only brand-new uncached icons (0 ms when no new icons appeared).
                        self._classify_uncached_icons(pil_img, new_icons)
                    elif self._icon_classifier is not None and hasattr(self._icon_classifier, "maybe_unload"):
                        self._icon_classifier.maybe_unload()
                    enrich_neighbors(elements)
                    elements = sort_reading_order(elements, *pil_img.size)
                    crop_count = len(crops)
                else:
                    elements, timings = self._detect_full_frame(pil_img, app_class)
                self._refresh_cache_lru(window_key, hashes, elements, curr_rgb)
                cache_hit = False

            from som_render import compute_observe_warning

            warning = compute_observe_warning(elements, pil_img.size)
            ascii_map = render_ascii_map(elements, *pil_img.size) if include_ascii else None
            crop_path: str | None = None
            if crop_spec:
                center = self._resolve_crop_center(crop_spec, elements, *pil_img.size)
                saved = save_crop(pil_img, center, out_path=(crops_dir / f"crop_{center[0]}_{center[1]}.png") if crops_dir else None)
                crop_path = str(saved)
            return ParseResult(
                elements=elements,
                changed_tiles=len(dirty),
                cache_hit=cache_hit,
                ascii_map=ascii_map,
                crop_path=crop_path,
                crop_count=crop_count,
                warning=warning,
                timings=timings,
            )

    @staticmethod
    def _resolve_crop_center(spec: str, elements: list[DetectedElement], img_w: int, img_h: int) -> tuple[int, int]:
        token = spec.strip()
        if token.isdigit():
            target_id = int(token)
            match = next((el for el in elements if el.id == target_id), None)
            if match is None:
                raise ValueError(f"unknown element id {target_id}")
            return ((match.box[0] + match.box[2]) // 2, (match.box[1] + match.box[3]) // 2)
        bx1, by1, bx2, by2 = cell_bounds(token, img_w, img_h)
        return ((bx1 + bx2) // 2, (by1 + by2) // 2)
