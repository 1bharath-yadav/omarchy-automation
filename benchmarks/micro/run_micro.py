"""Tier 1 CPU/NumPy/Pillow microbenchmark runner using unified schema v1.0."""

from __future__ import annotations

import argparse
import gc
import sys
import time
from collections.abc import Callable
from pathlib import Path

import numpy as np

BENCH_DIR = Path(__file__).resolve().parents[1]
if str(BENCH_DIR) not in sys.path:
    sys.path.insert(0, str(BENCH_DIR))

from common import (
    REPO_ROOT,
    build_run_payload,
    ensure_scripts_on_path,
    peak_rss_mb,
    summarize_samples,
    write_json,
)
from fixtures.synthetic import (
    generate_dirty_pair,
    generate_scroll_pair,
    generate_synthetic_frames,
)

ensure_scripts_on_path()
from dirty_crops import (
    detect_vertical_scroll,
    extract_padded_dirty_crops,
    merge_crop_detections,
    verify_scroll_elements,
)
from grounding_layout import (
    enrich_neighbors,
    merge_ocr_and_icons,
    render_ascii_map,
    sort_reading_order,
)
from icon_cache import compute_dhash
from perception import dirty_tiles, letterbox_image, tile_hashes


def _build_cases() -> dict[str, Callable[[], object]]:
    case = generate_synthetic_frames([(1920, 1080)])[0]
    base_img = case.image
    dirty_img = generate_dirty_pair(base_img)
    base_rgb = np.ascontiguousarray(np.asarray(base_img))
    dirty_rgb = np.ascontiguousarray(np.asarray(dirty_img))
    hashes_a = tile_hashes(base_rgb)
    hashes_b = tile_hashes(dirty_rgb)

    ocr_items = [
        (t.box, t.label, 0.96) for t in case.targets if t.kind == "clickable_text"
    ]
    icon_boxes = [(t.box, 0.91) for t in case.targets if t.kind == "icon"]
    merged = merge_ocr_and_icons(ocr_items, icon_boxes)
    enrich_neighbors(merged)
    ordered = sort_reading_order(list(merged), *base_img.size)
    crop_box = (200, 200, 580, 380)
    crop_results = [(crop_box, [((40, 40, 180, 88), "Updated Status", 0.95)], [((10, 10, 36, 36), 0.88)])]
    scroll_before, scroll_after = generate_scroll_pair(base_img, dy=-42)
    scroll_prev_rgb = np.ascontiguousarray(np.asarray(scroll_before))
    scroll_curr_rgb = np.ascontiguousarray(np.asarray(scroll_after))

    return {
        "tile_hashes_1080p": lambda: tile_hashes(base_rgb),
        "dirty_tiles": lambda: dirty_tiles(hashes_a, hashes_b),
        "extract_padded_dirty_crops": lambda: extract_padded_dirty_crops(base_rgb, dirty_rgb),
        "detect_vertical_scroll": lambda: detect_vertical_scroll(scroll_prev_rgb, scroll_curr_rgb),
        "verify_scroll_elements": lambda: verify_scroll_elements(scroll_prev_rgb, scroll_curr_rgb, ordered, -42),
        "merge_crop_detections": lambda: merge_crop_detections(ordered, crop_results, base_img.size),
        "compute_dhash": lambda: compute_dhash(base_img, icon_boxes[0][0]),
        "merge_ocr_and_icons": lambda: merge_ocr_and_icons(ocr_items, icon_boxes),
        "enrich_neighbors": lambda: enrich_neighbors(merged),
        "sort_reading_order": lambda: sort_reading_order(list(merged), *base_img.size),
        "render_ascii_map": lambda: render_ascii_map(ordered, *base_img.size),
        "letterbox_image_640": lambda: letterbox_image(base_img, 640),
    }


def _time_case(fn: Callable[[], object], *, warmup: int, iterations: int) -> dict[str, float]:
    for _ in range(max(0, warmup)):
        fn()
    samples_ms: list[float] = []
    gc.collect()
    was_enabled = gc.isenabled()
    gc.disable()
    try:
        for _ in range(max(1, iterations)):
            t0 = time.perf_counter_ns()
            fn()
            samples_ms.append((time.perf_counter_ns() - t0) / 1_000_000.0)
    finally:
        if was_enabled:
            gc.enable()
    return summarize_samples(samples_ms)


def run_micro(*, iterations: int = 60, warmup: int = 5, suite_filter: str = "all") -> dict:
    cases = _build_cases()
    selected = (
        list(cases)
        if suite_filter == "all"
        else [name.strip() for name in suite_filter.split(",") if name.strip()]
    )
    unknown = [name for name in selected if name not in cases]
    if unknown:
        raise ValueError(f"unknown microbenchmark cases: {', '.join(unknown)}")

    results = {name: _time_case(cases[name], warmup=warmup, iterations=iterations) for name in selected}
    return build_run_payload(
        suite="micro_cpu_v1",
        tier="micro",
        config={
            "resolution": "1920x1080",
            "warmup_runs": warmup,
            "measured_runs": iterations,
            "cases": selected,
        },
        metrics={
            "cases": results,
            "peak_rss_mb": peak_rss_mb(),
        },
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run Tier 1 CPU/NumPy/Pillow microbenchmarks.")
    parser.add_argument("--iterations", type=int, default=60)
    parser.add_argument("--warmup", type=int, default=5)
    parser.add_argument("--suite", default="all", help="all or comma-separated case names")
    parser.add_argument("--out", default=str(REPO_ROOT / ".artifacts/benchmarks/micro-latest.json"))
    args = parser.parse_args(argv)

    payload = run_micro(iterations=args.iterations, warmup=args.warmup, suite_filter=args.suite)
    out_path = Path(args.out)
    write_json(out_path, payload)
    print(f"wrote {out_path} ({len(payload['metrics']['cases'])} cases)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
