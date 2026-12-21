"""OpenVINO CPU inference shim and adaptive width batching for RapidOCR."""

from __future__ import annotations

import os
import threading
from pathlib import Path
from typing import Any

import numpy as np
from models import default_cache_dir

_INIT_LOCK = threading.Lock()
_DEFAULT_KEYS_FILE = "ch_v4_keys.txt"


def _load_or_extract_keys(model_path: str, cache_dir: Path) -> list[str]:
    """Read cached PP-OCRv4 character dict, extracting once via ORT metadata if absent."""
    keys_path = cache_dir / _DEFAULT_KEYS_FILE
    if keys_path.is_file():
        lines = keys_path.read_text(encoding="utf-8").splitlines()
        if lines:
            return lines

    import onnxruntime as ort

    sess = ort.InferenceSession(model_path, providers=["CPUExecutionProvider"])
    try:
        meta = sess.get_modelmeta().custom_metadata_map
        raw = meta.get("character", "")
    finally:
        del sess
    chars = raw.splitlines()
    if chars:
        cache_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        keys_path.write_text("\n".join(chars) + "\n", encoding="utf-8")
    return chars


class _OpenVinoOrtShim:
    """Minimal OrtInferSession-compatible wrapper backed by one locked OpenVINO InferRequest."""

    def __init__(
        self,
        config: dict[str, Any],
        core: Any,
        *,
        num_threads: int,
        cache_dir: Path,
        is_rec: bool,
    ) -> None:
        model_path = str(config["model_path"])
        props = {
            "PERFORMANCE_HINT": "LATENCY",
            "INFERENCE_NUM_THREADS": max(1, int(num_threads)),
        }
        self._compiled = core.compile_model(model_path, "CPU", props)
        self._outputs = list(self._compiled.outputs)
        self._input_names = [inp.any_name for inp in self._compiled.inputs]
        self._output_names = [out.any_name for out in self._outputs]
        self._req = self._compiled.create_infer_request()
        self._lock = threading.Lock()
        self._characters = _load_or_extract_keys(model_path, cache_dir) if is_rec else []

    def __call__(self, input_content: np.ndarray) -> list[np.ndarray]:
        arr = np.ascontiguousarray(input_content, dtype=np.float32)
        with self._lock:
            res = self._req.infer([arr])
            return [np.array(res[out], copy=True) for out in self._outputs]

    def have_key(self, key: str = "character") -> bool:
        return key == "character" and bool(self._characters)

    def get_character_list(self, key: str = "character") -> list[str]:
        return list(self._characters) if key == "character" else []

    def get_input_names(self) -> list[str]:
        return list(self._input_names)

    def get_output_names(self) -> list[str]:
        return list(self._output_names)


def create_rapidocr(
    *,
    cache_dir: Path | None = None,
    num_threads: int | None = None,
    backend: str | None = None,
) -> Any:
    """Construct RapidOCR using OpenVINO CPU (default, zero ORT arena retention) or ORT fallback."""
    from rapidocr_onnxruntime import RapidOCR

    chosen_backend = (backend or os.environ.get("OMARCHY_AUTOMATION_OCR_BACKEND", "openvino")).strip().lower()
    threads = int(num_threads or os.environ.get("OMARCHY_AUTOMATION_OCR_THREADS", "4"))
    threads = max(1, threads)
    ov_cache = cache_dir or default_cache_dir()
    ov_cache.mkdir(parents=True, exist_ok=True, mode=0o700)

    common_kwargs = {
        "use_cls": False,
        "max_side_len": 2560,
        "det_unclip_ratio": 1.35,
        "intra_op_num_threads": threads,
    }
    if chosen_backend == "ort":
        return RapidOCR(**common_kwargs)

    try:
        import openvino as ov
        import rapidocr_onnxruntime.ch_ppocr_det.text_detect as td
        import rapidocr_onnxruntime.ch_ppocr_rec.text_recognize as tr

        core = ov.Core()
        core.set_property({"CACHE_DIR": str(ov_cache)})

        def _make_det_shim(cfg: dict[str, Any]) -> _OpenVinoOrtShim:
            return _OpenVinoOrtShim(cfg, core, num_threads=threads, cache_dir=ov_cache, is_rec=False)

        def _make_rec_shim(cfg: dict[str, Any]) -> _OpenVinoOrtShim:
            return _OpenVinoOrtShim(cfg, core, num_threads=threads, cache_dir=ov_cache, is_rec=True)

        with _INIT_LOCK:
            orig_det = td.OrtInferSession
            orig_rec = tr.OrtInferSession
            td.OrtInferSession = _make_det_shim
            tr.OrtInferSession = _make_rec_shim
            try:
                return RapidOCR(**common_kwargs)
            finally:
                td.OrtInferSession = orig_det
                tr.OrtInferSession = orig_rec
    except (ImportError, RuntimeError, OSError, ValueError):
        return RapidOCR(**common_kwargs)


def run_adaptive_rec(
    text_rec: Any,
    img_list: list[np.ndarray],
    *,
    narrow_thresh_px: int = 320,
    narrow_batch: int = 4,
) -> tuple[list[tuple[str, float]], float]:
    """Run text_rec with batch=4 for narrow crops (<320px) and batch=1 for wide lines (>=320px)."""
    if not img_list:
        return [], 0.0
    if isinstance(img_list, np.ndarray):
        img_list = [img_list]

    narrow_idx: list[int] = []
    wide_idx: list[int] = []
    for idx, img in enumerate(img_list):
        if img.shape[1] < narrow_thresh_px:
            narrow_idx.append(idx)
        else:
            wide_idx.append(idx)

    results: list[tuple[str, float]] = [("", 0.0)] * len(img_list)
    total_elapse = 0.0
    orig_batch = getattr(text_rec, "rec_batch_num", narrow_batch)
    try:
        if narrow_idx:
            text_rec.rec_batch_num = max(1, int(narrow_batch))
            sub_res, elapse = text_rec([img_list[i] for i in narrow_idx])
            total_elapse += float(elapse)
            for idx, item in zip(narrow_idx, sub_res):
                results[idx] = item
        if wide_idx:
            text_rec.rec_batch_num = 1
            sub_res, elapse = text_rec([img_list[i] for i in wide_idx])
            total_elapse += float(elapse)
            for idx, item in zip(wide_idx, sub_res):
                results[idx] = item
    finally:
        text_rec.rec_batch_num = orig_batch
    return results, total_elapse
