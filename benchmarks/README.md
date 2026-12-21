# Benchmarks

Reproducible performance and grounding accuracy benchmarks for `omarchy-automation`, isolated from [../tests/](../tests/). Raw runs and temporary artifacts go under `.artifacts/benchmarks/` (gitignored).

## Tiers

1. **Tier 1 (`micro/run_micro.py`):** Pure CPU/NumPy/Pillow hot paths (`tile_hashes`, `dirty_tiles`, `extract_padded_dirty_crops`, `merge_crop_detections`, `compute_dhash`, `merge_ocr_and_icons`, `enrich_neighbors`, `sort_reading_order`, `render_ascii_map`, `letterbox_image`). Runs anywhere with no models or display server.
2. **Tier 2 (`perception/run_perception.py`):** Offline `OpenVinoIconDetector` + `RapidOcrBackend` + `dirty_crops` on deterministic Pillow UI frames plus optional locally cached real Hyprland screenshots in `~/.cache/omarchy-automation/bench-data/` matching `fixtures/grounding_v1.jsonl`. Records `compile_cold_ms` (with `--measure-cold-compile`), `compile_cached_ms`, `full_frame_ms`, `dirty_crop_ms`, `peak_rss_mb`, and accuracy (`click_in_box`, `iou_50`, `ocr_cer`).
3. **Tier 3 (`e2e/run_e2e.py`):** Local-only Hyprland session checks (`windows`, `safety status`, `observe`).

## Commands

```sh
# Tier 1: CPU microbenchmarks
uv run python benchmarks/micro/run_micro.py --iterations 60 --out .artifacts/benchmarks/micro-latest.json

# Tier 2: Offline perception (Intel Iris Xe / AUTO:GPU,CPU)
uv run python benchmarks/perception/run_perception.py --device AUTO:GPU,CPU --runs 30 --out .artifacts/benchmarks/perception-latest.json

# Compare candidate run against committed baseline (defaults: 15% p50 latency, 1% accuracy)
uv run python benchmarks/compare.py benchmarks/results/baselines/i5-13500h-ov-gpu.json .artifacts/benchmarks/perception-latest.json

# Interleaved A/B check against HEAD for <10% tuning
uv run python benchmarks/compare.py --ab --baseline-ref HEAD --tier perception --pairs 5

# Promote a clean AC-powered run to baseline and regenerate docs/benchmarks.md
uv run python benchmarks/compare.py --update-baseline i5-13500h-ov-gpu .artifacts/benchmarks/perception-latest.json
```

See [../docs/benchmarks.md](../docs/benchmarks.md) for committed baseline summaries.
