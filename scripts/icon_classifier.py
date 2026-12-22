"""Zero-shot SigLIP 2 Base (vision-only, OpenVINO) fallback classifier for IconCache misses."""

from __future__ import annotations

import ctypes
import gc
import json
import os
import time
from pathlib import Path
from typing import Any

import numpy as np
from models import default_cache_dir
from PIL import Image

INPUT_SIZE = 224
DEFAULT_BATCH_SIZE = 8
DEFAULT_IDLE_TTL_SEC = 90.0
# Calibrated against GenOffice Whiteboard monochrome toolbar icons with vocab-mean-centered embeddings.
DEFAULT_ACCEPT_SIM = 0.125
DEFAULT_UNCERTAIN_SIM = 0.085
DEFAULT_MIN_MARGIN = 0.015


def _trim_heap() -> None:
    """Return freed glibc heap arenas to the OS after unloading OpenVINO models."""
    gc.collect()
    try:
        libc = ctypes.CDLL("libc.so.6")
        if hasattr(libc, "malloc_trim"):
            libc.malloc_trim(0)
    except OSError:
        pass


def default_siglip_dir() -> Path:
    override = os.environ.get("OMARCHY_AUTOMATION_ICON_CLS_DIR")
    if override:
        return Path(override).expanduser()
    data_home = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share"))
    return data_home / "omarchy-automation" / "models" / "siglip2_icon"


def _find_vision_model(model_dir: Path) -> Path | None:
    for rel in (
        "vision_model.xml",
        "onnx/vision_model_fp16.onnx",
        "onnx/vision_model_int8.onnx",
        "onnx/vision_model.onnx",
    ):
        cand = model_dir / rel
        if cand.is_file():
            return cand
    return None


def _l2_normalize(arr: np.ndarray) -> np.ndarray:
    norms = np.linalg.norm(arr, axis=-1, keepdims=True)
    return arr / np.maximum(norms, 1e-8)


def _contrast_stretch_gray(gray: np.ndarray) -> np.ndarray:
    """Robust percentile min-max stretch (p2..p98 -> 0..255) for highlighted/low-contrast glyphs."""
    p2, p98 = np.percentile(gray, (2, 98))
    if p98 - p2 < 8.0:
        return gray
    stretched = (gray.astype(np.float32) - float(p2)) * (255.0 / float(p98 - p2))
    return np.clip(stretched, 0.0, 255.0).astype(np.uint8)


def _should_normalize_grayscale(arr: np.ndarray, border: np.ndarray) -> bool:
    """Normalize monochrome or saturated-highlight icons (e.g. yellow active pills); keep rich color icons."""
    border_f = border.astype(np.float32)
    border_sat = float(np.median(border_f.max(axis=1) - border_f.min(axis=1)))
    if border_sat >= 40.0:
        return True
    rgb_f = arr.astype(np.float32)
    chroma = rgb_f.max(axis=2) - rgb_f.min(axis=2)
    return float(np.percentile(chroma, 90)) < 35.0


def preprocess_icon_crop(
    image: Image.Image,
    box: tuple[int, int, int, int],
    *,
    target_size: int = INPUT_SIZE,
    pad_px: int = 5,
    normalize_polarity: bool = False,
) -> np.ndarray:
    """Upscale and pad a tiny UI icon onto a matching-bg 224x224 canvas, normalized per SigLIP 2."""
    w, h = image.size
    x1 = max(0, int(box[0]) - pad_px)
    y1 = max(0, int(box[1]) - pad_px)
    x2 = min(w, int(box[2]) + pad_px)
    y2 = min(h, int(box[3]) + pad_px)
    if x2 <= x1 or y2 <= y1:
        return np.zeros((3, target_size, target_size), dtype=np.float32)

    crop = image.crop((x1, y1, x2, y2)).convert("RGB")
    arr = np.asarray(crop, dtype=np.uint8)
    border = np.concatenate([arr[0, :, :], arr[-1, :, :], arr[:, 0, :], arr[:, -1, :]], axis=0)
    border_f = border.astype(np.float32)
    border_sat = float(np.median(border_f.max(axis=1) - border_f.min(axis=1)))
    if border_sat >= 40.0 or (normalize_polarity and _should_normalize_grayscale(arr, border)):
        gray = np.asarray(crop.convert("L"), dtype=np.uint8)
        g_border = np.concatenate([gray[0, :], gray[-1, :], gray[:, 0], gray[:, -1]])
        # Invert only dark-background / dark-pill icons; bright yellow highlights stay dark-on-light.
        if normalize_polarity and g_border.size > 0 and float(np.median(g_border)) < 128.0:
            gray = 255 - gray
        gray = _contrast_stretch_gray(gray)
        crop = Image.fromarray(np.stack([gray, gray, gray], axis=-1), mode="RGB")
        arr = np.asarray(crop, dtype=np.uint8)
        border = np.concatenate([arr[0, :, :], arr[-1, :, :], arr[:, 0, :], arr[:, -1, :]], axis=0)
    bg_rgb = tuple(int(v) for v in np.median(border, axis=0))

    cw, ch = crop.size
    max_side = max(cw, ch)
    if max_side < 96:
        # Preserve crisp 1px outlines via integer upscale before placing onto solid canvas.
        factor = max(2, min(4, 128 // max(1, max_side)))
        nw, nh = min(target_size - 16, cw * factor), min(target_size - 16, ch * factor)
        resized = crop.resize((nw, nh), Image.Resampling.LANCZOS)
    elif max_side > target_size - 16:
        scale = (target_size - 16) / float(max_side)
        resized = crop.resize((max(1, round(cw * scale)), max(1, round(ch * scale))), Image.Resampling.LANCZOS)
    else:
        resized = crop

    canvas = Image.new("RGB", (target_size, target_size), bg_rgb)
    ox = (target_size - resized.width) // 2
    oy = (target_size - resized.height) // 2
    canvas.paste(resized, (ox, oy))

    pixels = np.asarray(canvas, dtype=np.float32) / 127.5 - 1.0
    return pixels.transpose(2, 0, 1)


_CHIRAL_PAIRS: tuple[tuple[str, str], ...] = (
    ("undo", "redo"),
    ("back", "forward"),
    ("rotate left", "rotate right"),
    ("indent", "outdent"),
    ("align left", "align right"),
    ("previous", "next"),
)


def resolve_chiral_pair(
    crop_gray: np.ndarray,
    top1_label: str,
    top2_label: str,
) -> str | None:
    """Break mirror-symmetric left/right icon ties via horizontal ink center-of-mass."""
    l1 = top1_label.lstrip("~").strip().lower()
    l2 = top2_label.lstrip("~").strip().lower()
    matched_pair: tuple[str, str] | None = None
    for left_kw, right_kw in _CHIRAL_PAIRS:
        has_l = (left_kw in l1) or (left_kw in l2)
        has_r = (right_kw in l1) or (right_kw in l2)
        if has_l and has_r and ((left_kw in l1) != (left_kw in l2)):
            matched_pair = (left_kw, right_kw)
            break
    if matched_pair is None or crop_gray.size == 0:
        return None
    left_kw, _ = matched_pair
    g = crop_gray.astype(np.float32)
    border = np.concatenate([g[0, :], g[-1, :], g[:, 0], g[:, -1]])
    bg = float(np.median(border)) if border.size else 255.0
    ink = np.abs(g - bg)
    # Weight strongly by high-ink pixels; arrow tips push center-of-mass toward target direction.
    total = float(ink.sum())
    if total < 1e-3:
        return None
    # Compare upper-half (arrow head) horizontal centroid relative to crop center.
    upper_h = max(1, g.shape[0] * 2 // 3)
    upper = ink[:upper_h, :]
    ut = float(upper.sum())
    if ut < 1e-3:
        return None
    xs = np.arange(g.shape[1], dtype=np.float32)
    com_x = float((upper * xs[None, :]).sum() / ut)
    mid = (g.shape[1] - 1) / 2.0
    # Left-leaning head => left_kw (e.g. Undo), right-leaning head => right_kw (e.g. Redo).
    if abs(com_x - mid) < max(0.35, g.shape[1] * 0.025):
        return None
    want_left = com_x < mid
    if want_left:
        return top1_label if left_kw in l1 else top2_label
    return top1_label if left_kw not in l1 else top2_label


def rank_embedding(
    vec: np.ndarray,
    vocab_emb: np.ndarray,
    labels: list[str],
    *,
    accept_sim: float = DEFAULT_ACCEPT_SIM,
    uncertain_sim: float = DEFAULT_UNCERTAIN_SIM,
    min_margin: float = DEFAULT_MIN_MARGIN,
    crop_gray: np.ndarray | None = None,
) -> tuple[str, float]:
    """Return ('Label' | '~Label' | '', top1_sim) using calibrated cosine + margin + chirality."""
    if len(labels) == 0 or vocab_emb.size == 0:
        return "", 0.0
    sims = vocab_emb @ _l2_normalize(vec.astype(np.float32))
    if sims.size == 1:
        top1_idx, top2_idx, top1, margin = 0, 0, float(sims[0]), 1.0
    else:
        top2 = np.argpartition(sims, -2)[-2:]
        top2 = top2[np.argsort(sims[top2])[::-1]]
        top1_idx, top2_idx = int(top2[0]), int(top2[1])
        top1 = float(sims[top1_idx])
        margin = top1 - float(sims[top2_idx])

    chosen = ""
    if top1 >= accept_sim and margin >= min_margin:
        chosen = labels[top1_idx]
    elif top1 >= uncertain_sim and margin >= min_margin * 0.5:
        chosen = f"~{labels[top1_idx]}"
    if chosen and crop_gray is not None and sims.size > 1 and margin < 0.06:
        resolved = resolve_chiral_pair(crop_gray, labels[top1_idx], labels[top2_idx])
        if resolved is not None:
            prefix = "~" if chosen.startswith("~") else ""
            chosen = f"{prefix}{resolved}"
    return chosen, top1


def _extract_image_embeds(outputs: list[np.ndarray]) -> np.ndarray:
    for out in outputs:
        arr = np.asarray(out, dtype=np.float32)
        if arr.ndim == 2:
            return arr
    raise RuntimeError(f"no 2D image embedding output found; got {[np.asarray(o).shape for o in outputs]}")


class SiglipIconClassifier:
    """Lazy-loaded OpenVINO SigLIP 2 vision-tower classifier using fixed-size batch chunks."""

    def __init__(
        self,
        model_dir: Path | None = None,
        *,
        cache_dir: Path | None = None,
        batch_size: int = DEFAULT_BATCH_SIZE,
        accept_sim: float = DEFAULT_ACCEPT_SIM,
        uncertain_sim: float = DEFAULT_UNCERTAIN_SIM,
        min_margin: float = DEFAULT_MIN_MARGIN,
        idle_ttl_sec: float | None = None,
        model_path: Path | None = None,
    ) -> None:
        self.model_dir = model_dir or default_siglip_dir()
        self.model_path = model_path
        self.cache_dir = cache_dir or default_cache_dir()
        self.batch_size = max(1, batch_size)
        self.accept_sim = accept_sim
        self.uncertain_sim = uncertain_sim
        self.min_margin = min_margin
        env_ttl = os.environ.get("OMARCHY_AUTOMATION_ICON_CLS_TTL_SEC")
        self.idle_ttl_sec = (
            idle_ttl_sec if idle_ttl_sec is not None else (float(env_ttl) if env_ttl else DEFAULT_IDLE_TTL_SEC)
        )
        self._compiled: Any = None
        self._outputs: list[Any] = []
        self._infer_request: Any = None
        self._vocab_emb: np.ndarray | None = None
        self._labels: list[str] = []
        self._last_used: float = 0.0
        self.last_load_ms: float = 0.0
        self.last_infer_ms: float = 0.0

    @property
    def is_loaded(self) -> bool:
        return self._compiled is not None and self._vocab_emb is not None

    def maybe_unload(self, *, now: float | None = None) -> bool:
        """Unload compiled OpenVINO state and trim heap if idle longer than idle_ttl_sec."""
        if not self.is_loaded or self.idle_ttl_sec <= 0:
            return False
        ts = time.monotonic() if now is None else now
        if (ts - self._last_used) >= self.idle_ttl_sec:
            self.unload()
            return True
        return False

    def available(self) -> bool:
        if os.environ.get("OMARCHY_AUTOMATION_ICON_CLS", "auto").strip().lower() in ("0", "off", "false", "no"):
            return False
        vis = self.model_path or _find_vision_model(self.model_dir)
        return bool(
            vis is not None
            and vis.is_file()
            and (self.model_dir / "vocab_emb.npy").is_file()
            and (self.model_dir / "vocab_meta.json").is_file()
        )

    def _ensure_loaded(self) -> bool:
        if self._compiled is not None and self._vocab_emb is not None:
            return True
        if not self.available():
            return False
        t_load = time.perf_counter_ns()
        import openvino as ov

        vis_path = self.model_path or _find_vision_model(self.model_dir)
        assert vis_path is not None
        meta = json.loads((self.model_dir / "vocab_meta.json").read_text(encoding="utf-8"))
        self._labels = [str(x) for x in meta.get("labels", [])]
        raw_vocab = np.load(self.model_dir / "vocab_emb.npy").astype(np.float32)
        # Subtract mean prompt vector to remove shared template bias and widen margins ~4x.
        self._vocab_emb = _l2_normalize(raw_vocab - raw_vocab.mean(axis=0, keepdims=True))

        self.cache_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        core = ov.Core()
        core.set_property({"CACHE_DIR": str(self.cache_dir)})
        device = os.environ.get("OMARCHY_AUTOMATION_OV_DEVICE", "AUTO:GPU,CPU")
        model = core.read_model(str(vis_path))
        # Fix static batch size to avoid OpenVINO Iris Xe GPU recompilations on varying icon counts.
        model.reshape({0: [self.batch_size, 3, INPUT_SIZE, INPUT_SIZE]})
        self._compiled = core.compile_model(model, device)
        self._outputs = list(self._compiled.outputs)
        self._infer_request = self._compiled.create_infer_request()
        self._last_used = time.monotonic()
        self.last_load_ms = round((time.perf_counter_ns() - t_load) / 1_000_000.0, 1)
        return True

    def unload(self) -> None:
        was_loaded = self._compiled is not None or self._vocab_emb is not None
        self._compiled = None
        self._outputs = []
        self._infer_request = None
        self._vocab_emb = None
        self._labels = []
        self._last_used = 0.0
        if was_loaded:
            _trim_heap()

    def classify_crops(self, image: Image.Image, boxes: list[tuple[int, int, int, int]]) -> list[str]:
        """Classify a list of icon boxes; returns '' for abstained/unavailable entries."""
        if not boxes:
            self.last_load_ms = 0.0
            self.last_infer_ms = 0.0
            return []
        was_loaded = self.is_loaded
        if not self._ensure_loaded():
            return [""] * len(boxes)
        if was_loaded:
            self.last_load_ms = 0.0
        self._last_used = time.monotonic()
        assert self._vocab_emb is not None
        t_inf = time.perf_counter_ns()
        tensors = [preprocess_icon_crop(image, b) for b in boxes]
        gray_crops = [
            np.asarray(
                image.crop((max(0, int(b[0])), max(0, int(b[1])), min(image.width, int(b[2])), min(image.height, int(b[3])))).convert("L"),
                dtype=np.uint8,
            )
            for b in boxes
        ]
        embeds: list[np.ndarray] = []
        bs = self.batch_size
        for start in range(0, len(tensors), bs):
            chunk = tensors[start : start + bs]
            valid = len(chunk)
            batch = np.zeros((bs, 3, INPUT_SIZE, INPUT_SIZE), dtype=np.float32)
            for idx, item in enumerate(chunk):
                batch[idx] = item
            res = self._infer_request.infer([batch])
            out_list = [res[o] for o in self._outputs]
            embeds.extend(_extract_image_embeds(out_list)[:valid])
        self.last_infer_ms = round((time.perf_counter_ns() - t_inf) / 1_000_000.0, 1)
        return [
            rank_embedding(
                vec,
                self._vocab_emb,
                self._labels,
                accept_sim=self.accept_sim,
                uncertain_sim=self.uncertain_sim,
                min_margin=self.min_margin,
                crop_gray=cg,
            )[0]
            for vec, cg in zip(embeds, gray_crops, strict=True)
        ]
