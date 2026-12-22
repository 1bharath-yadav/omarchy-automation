"""Tier 2 offline OpenVINO + RapidOCR + dirty_crops perception benchmark runner."""

from __future__ import annotations

import argparse
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

import numpy as np

BENCH_DIR = Path(__file__).resolve().parents[1]
if str(BENCH_DIR) not in sys.path:
    sys.path.insert(0, str(BENCH_DIR))

from common import (
    DEFAULT_CACHE_DATA_DIR,
    REPO_ROOT,
    build_run_payload,
    ensure_scripts_on_path,
    peak_rss_mb,
    summarize_samples,
    write_json,
)
from fixtures.synthetic import (
    GroundingCase,
    generate_dirty_pair,
    generate_scroll_pair,
    generate_synthetic_frames,
    load_local_cache_pack,
)

ensure_scripts_on_path()
from grounding_layout import DetectedElement, box_iou
from icon_cache import IconCache
from models import default_cache_dir, default_models_dir, sha256_file
from perception import OpenVinoIconDetector, PerceptionEngine, RapidOcrBackend


def _edit_distance(a: str, b: str) -> int:
    if a == b:
        return 0
    if not a:
        return len(b)
    if not b:
        return len(a)
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, start=1):
        curr = [i]
        for j, cb in enumerate(b, start=1):
            cost = 0 if ca == cb else 1
            curr.append(min(curr[-1] + 1, prev[j] + 1, prev[j - 1] + cost))
        prev = curr
    return prev[-1]


def evaluate_case_accuracy(case: GroundingCase, elements: list[DetectedElement]) -> dict[str, float]:
    """Compute click_in_box, IoU@0.5, and OCR CER for one labeled frame."""
    if not case.targets:
        return {"click_in_box": 1.0, "iou_50": 1.0, "ocr_cer": 0.0}

    clicks_hit = 0
    iou_hits = 0
    cer_edits = 0
    cer_chars = 0

    for target in case.targets:
        tx1, ty1, tx2, ty2 = target.box
        best_iou = 0.0
        best_el: DetectedElement | None = None
        best_text_el: DetectedElement | None = None
        best_text_score = -1.0
        for el in elements:
            iou = box_iou(target.box, el.box)
            if iou > best_iou:
                best_iou = iou
                best_el = el
            if el.kind == "clickable_text" and el.label:
                cx = (el.box[0] + el.box[2]) / 2.0
                cy = (el.box[1] + el.box[3]) / 2.0
                inside = tx1 <= cx <= tx2 and ty1 <= cy <= ty2
                if inside or iou > 0:
                    score = (1.0 if inside else 0.0) + iou
                    if score > best_text_score:
                        best_text_score = score
                        best_text_el = el
        if best_el is not None:
            cx = (best_el.box[0] + best_el.box[2]) / 2.0
            cy = (best_el.box[1] + best_el.box[3]) / 2.0
            if tx1 <= cx <= tx2 and ty1 <= cy <= ty2:
                clicks_hit += 1
        if best_iou >= 0.5:
            iou_hits += 1
        if target.kind == "clickable_text" and target.label:
            pred_label = best_text_el.label if best_text_el is not None else ""
            cer_edits += _edit_distance(target.label.lower(), pred_label.lower())
            cer_chars += len(target.label)

    total = float(len(case.targets))
    return {
        "click_in_box": clicks_hit / total,
        "iou_50": iou_hits / total,
        "ocr_cer": (cer_edits / float(cer_chars)) if cer_chars > 0 else 0.0,
    }


def _aggregate_accuracy(cases: list[GroundingCase], engine: PerceptionEngine) -> dict[str, float]:
    if not cases:
        return {}
    scores = [evaluate_case_accuracy(c, engine.parse(c.image, window_key=f"acc_{c.case_id}").elements) for c in cases]
    n = float(len(scores))
    return {
        "click_in_box": round(sum(s["click_in_box"] for s in scores) / n, 4),
        "iou_50": round(sum(s["iou_50"] for s in scores) / n, 4),
        "ocr_cer": round(sum(s["ocr_cer"] for s in scores) / n, 4),
    }


def run_perception(
    *,
    device: str = "AUTO:GPU,CPU",
    ocr_backend: str = "openvino",
    ocr_threads: int = 4,
    runs: int = 30,
    warmup: int = 3,
    measure_cold_compile: bool = False,
    manifest_path: Path | None = None,
    cache_dir: Path | None = None,
) -> dict[str, Any]:
    os.environ["OMARCHY_AUTOMATION_OV_DEVICE"] = device
    os.environ["OMARCHY_AUTOMATION_OCR_BACKEND"] = ocr_backend
    os.environ["OMARCHY_AUTOMATION_OCR_THREADS"] = str(max(1, int(ocr_threads)))
    model_dir = default_models_dir()
    ov_cache = default_cache_dir()
    ov_cache_warm = ov_cache.is_dir() and any(ov_cache.iterdir())
    detector_xml = model_dir / "model.xml"
    detector_sha = sha256_file(detector_xml) if detector_xml.is_file() else None

    compile_cold_ms: float | None = None
    if measure_cold_compile:
        tmp_cache = Path(tempfile.mkdtemp(prefix="oa-ov-cold-"))
        try:
            t0 = time.perf_counter_ns()
            OpenVinoIconDetector(model_dir=model_dir, cache_dir=tmp_cache)
            compile_cold_ms = round((time.perf_counter_ns() - t0) / 1_000_000.0, 2)
        finally:
            shutil.rmtree(tmp_cache, ignore_errors=True)

    t_compile = time.perf_counter_ns()
    detector = OpenVinoIconDetector(model_dir=model_dir, cache_dir=ov_cache)
    ocr = RapidOcrBackend()
    compile_cached_ms = round((time.perf_counter_ns() - t_compile) / 1_000_000.0, 2)

    tmp_db_dir = Path(tempfile.mkdtemp(prefix="oa-bench-icons-"))
    try:
        engine = PerceptionEngine(ocr=ocr, detector=detector, icon_cache=IconCache(tmp_db_dir / "icons.db"))
        syn_cases = generate_synthetic_frames([(1920, 1080), (2560, 1440)])
        real_cases = load_local_cache_pack(
            manifest_path or (BENCH_DIR / "fixtures/grounding_v1.jsonl"),
            cache_dir or DEFAULT_CACHE_DATA_DIR,
        )

        primary = syn_cases[0]
        base_rgb = np.ascontiguousarray(np.asarray(primary.image))
        dirty_rgb = np.ascontiguousarray(np.asarray(generate_dirty_pair(primary.image)))
        scroll_before, scroll_after = generate_scroll_pair(primary.image, dy=-42)
        scroll_prev_rgb = np.ascontiguousarray(np.asarray(scroll_before))
        scroll_curr_rgb = np.ascontiguousarray(np.asarray(scroll_after))

        for i in range(max(1, warmup)):
            engine.parse(base_rgb, window_key=f"warmup_{i}")

        full_samples_ms: list[float] = []
        for i in range(max(1, runs)):
            t0 = time.perf_counter_ns()
            engine.parse(base_rgb, window_key=f"full_{i}")
            full_samples_ms.append((time.perf_counter_ns() - t0) / 1_000_000.0)

        dirty_samples_ms: list[float] = []
        for i in range(max(1, runs)):
            key = f"dirty_{i}"
            engine.parse(base_rgb, window_key=key)
            t0 = time.perf_counter_ns()
            engine.parse(dirty_rgb, window_key=key)
            dirty_samples_ms.append((time.perf_counter_ns() - t0) / 1_000_000.0)

        scroll_samples_ms: list[float] = []
        for i in range(max(1, runs)):
            key = f"scroll_{i}"
            engine.parse(scroll_prev_rgb, window_key=key)
            t0 = time.perf_counter_ns()
            engine.parse(scroll_curr_rgb, window_key=key)
            scroll_samples_ms.append((time.perf_counter_ns() - t0) / 1_000_000.0)

        syn_acc = _aggregate_accuracy(syn_cases, engine)
        real_acc = _aggregate_accuracy(real_cases, engine)
        accuracy = dict(real_acc if real_acc else syn_acc)
        if real_acc:
            accuracy["synthetic"] = syn_acc
            accuracy["real_cache"] = real_acc
    finally:
        engine.unload()
        shutil.rmtree(tmp_db_dir, ignore_errors=True)

    return build_run_payload(
        suite="perception_grounding_v1",
        tier="perception",
        config={
            "dataset_mode": "hybrid" if real_cases else "synthetic_only",
            "synthetic_cases": len(syn_cases),
            "real_cache_cases": len(real_cases),
            "openvino_device": device,
            "ocr_backend": ocr_backend,
            "ocr_threads": max(1, int(ocr_threads)),
            "ov_cache_warm": ov_cache_warm,
            "detector_model": f"{model_dir.name}/model.xml",
            "detector_sha256": detector_sha,
            "resolution": "1920x1080",
            "warmup_runs": warmup,
            "measured_runs": runs,
        },
        metrics={
            "compile_cold_ms": compile_cold_ms,
            "compile_cached_ms": compile_cached_ms,
            "full_frame_ms": summarize_samples(full_samples_ms),
            "dirty_crop_ms": summarize_samples(dirty_samples_ms),
            "scroll_shift_ms": summarize_samples(scroll_samples_ms),
            "peak_rss_mb": peak_rss_mb(),
            "accuracy": accuracy,
        },
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run Tier 2 offline OpenVINO + RapidOCR benchmarks.")
    parser.add_argument("--device", default="AUTO:GPU,CPU", choices=["AUTO:GPU,CPU", "GPU", "CPU"])
    parser.add_argument("--ocr-backend", default="openvino", choices=["openvino", "ort"])
    parser.add_argument("--ocr-threads", type=int, default=4)
    parser.add_argument("--runs", type=int, default=30)
    parser.add_argument("--warmup", type=int, default=3)
    parser.add_argument("--measure-cold-compile", action="store_true")
    parser.add_argument("--manifest", default=str(BENCH_DIR / "fixtures/grounding_v1.jsonl"))
    parser.add_argument("--cache-dir", default=str(DEFAULT_CACHE_DATA_DIR))
    parser.add_argument("--out", default=str(REPO_ROOT / ".artifacts/benchmarks/perception-latest.json"))
    args = parser.parse_args(argv)

    payload = run_perception(
        device=args.device,
        ocr_backend=args.ocr_backend,
        ocr_threads=args.ocr_threads,
        runs=args.runs,
        warmup=args.warmup,
        measure_cold_compile=args.measure_cold_compile,
        manifest_path=Path(args.manifest),
        cache_dir=Path(args.cache_dir),
    )
    out_path = Path(args.out)
    write_json(out_path, payload)
    m = payload["metrics"]
    print(
        f"wrote {out_path} | compile_cached={m['compile_cached_ms']}ms "
        f"| full_p50={m['full_frame_ms']['p50']}ms | dirty_p50={m['dirty_crop_ms']['p50']}ms "
        f"| scroll_p50={m['scroll_shift_ms']['p50']}ms | rss={m['peak_rss_mb']}MB "
        f"| click_in_box={m['accuracy']['click_in_box']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
