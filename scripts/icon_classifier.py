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


def preprocess_icon_crop(
    image: Image.Image,
    box: tuple[int, int, int, int],
    *,
    target_size: int = INPUT_SIZE,
    pad_px: int = 5,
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


def rank_embedding(
    vec: np.ndarray,
    vocab_emb: np.ndarray,
    labels: list[str],
    *,
    accept_sim: float = DEFAULT_ACCEPT_SIM,
    uncertain_sim: float = DEFAULT_UNCERTAIN_SIM,
    min_margin: float = DEFAULT_MIN_MARGIN,
) -> tuple[str, float]:
    """Return ('Label' | '~Label' | '', top1_sim) using calibrated cosine + margin thresholds."""
    if len(labels) == 0 or vocab_emb.size == 0:
        return "", 0.0
    sims = vocab_emb @ _l2_normalize(vec.astype(np.float32))
    if sims.size == 1:
        top1_idx, top1, margin = 0, float(sims[0]), 1.0
    else:
        top2 = np.argpartition(sims, -2)[-2:]
        top2 = top2[np.argsort(sims[top2])[::-1]]
        top1_idx = int(top2[0])
        top1 = float(sims[top2[0]])
        margin = top1 - float(sims[top2[1]])

    if top1 >= accept_sim and margin >= min_margin:
        return labels[top1_idx], top1
    if top1 >= uncertain_sim and margin >= min_margin * 0.5:
        return f"~{labels[top1_idx]}", top1
    return "", top1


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
            return []
        if not self._ensure_loaded():
            return [""] * len(boxes)
        self._last_used = time.monotonic()
        assert self._vocab_emb is not None
        tensors = [preprocess_icon_crop(image, b) for b in boxes]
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
        return [
            rank_embedding(
                vec,
                self._vocab_emb,
                self._labels,
                accept_sim=self.accept_sim,
                uncertain_sim=self.uncertain_sim,
                min_margin=self.min_margin,
            )[0]
            for vec in embeds
        ]
