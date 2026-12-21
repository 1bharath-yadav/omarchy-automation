# Omarchy Automation Benchmark Suite and Result Storage

*   **Author:** 1bharath-yadav
*   **Status:** Proposed
*   **Date:** 2026-12-20

--------------------------------------------------------------------------------

## Overview

`omarchy-automation` relies on multi-stage screen perception (`RapidOCR`, OpenVINO `YOLOv9-E`, `dirty_crops`, and `dHash` icon caching) and Hyprland/Wayland input execution (`ydotool`, `wtype`). Today, [tests/](file:///home/archer/projects/omarchy-automation/tests) only checks correctness using mocked perception and mocked compositor calls, and prior on-device measurements exist only as ad-hoc notes in [omarchy-automation-desktop-control.md](file:///home/archer/projects/omarchy-automation/docs/designs/omarchy-automation-desktop-control.md#L337). This design adds a reproducible benchmark suite and a low-noise result storage workflow in `/home/archer/projects/omarchy-automation` so latency, memory, and grounding accuracy changes can be measured and compared across commits without bloating git history.

## The Problem

Without a dedicated benchmark structure and storage policy:

1. **No repeatable regression signal:** Changes to `perception.py`, `dirty_crops.py`, `icon_cache.py`, or OpenVINO runtime settings have no automated baseline comparison for cold start, warm `p50`/`p95` latency, peak RSS memory, or click-in-box accuracy.
2. **Risk of slowing unit tests or polluting git:** Putting model-loading or desktop benchmarks inside `tests/` slows regular `pytest` runs, while committing raw run logs, screenshots, or binary databases inflates the repository.
3. **Environment drift hides real regressions:** On `Intel Core i5-13500H` + `Iris Xe` (`16 GB` RAM), cold-start and inference timings depend heavily on OpenVINO device selection (`GPU` vs. `CPU`), kernel cache state (`ov_cache`), and power profile. Unstructured numbers cannot tell apart a code regression from a config or environment change.

## Goals

*   **Isolate benchmarks from unit tests:** Keep `tests/` fast and mocked while placing microbenchmarks, offline perception benchmarks, and live Hyprland E2E tasks under a dedicated root-level `benchmarks/` directory.
*   **Measure both speed and accuracy:** Track cold start (`ms`), warm latency (`mean`, `p50`, `p95`, `max` in `ms`), peak RSS (`MB`), and grounding accuracy (`click_in_box`, `IoU@0.5`, OCR error rate) with explicit warmup discipline.
*   **Keep git diffs clean and small:** Commit only lightweight task manifests, hardware-keyed JSON baselines, and generated Markdown summary tables (`docs/benchmarks.md`); ignore raw run outputs, debug images, and cached screenshot datasets.
*   **Catch regressions before promoting baselines:** Provide a comparison CLI that diffs a candidate run against a committed baseline JSON and exits non-zero when latency or accuracy crosses configured thresholds.
*   **Enforce existing hardware targets:** Verify the `< 250 ms` warm parse latency and `< 1.2 GB` daemon RSS budgets on `i5-13500H` defined in [omarchy-automation-desktop-control.md](file:///home/archer/projects/omarchy-automation/docs/designs/omarchy-automation-desktop-control.md#L337).

## Non-Goals

*   Building or operating an external benchmark dashboard, web server, SQLite history store, or Airspeed Velocity (`asv`) site.
*   Committing multi-megabyte screenshot corpora, screen recordings, or model weights (`.xml`, `.bin`, `.onnx`) into git or Git LFS.
*   Enforcing strict wall-clock timing gates on shared cloud CI runners where noisy neighbors skew latency.
*   Benchmarking unrelated sibling repositories (`omarchy-hud`, `omaviz`) or Phonon TTS (`ptts-openai-server`).

## Open Questions

None. (Resolved: Tier 1 uses a unified stdlib `time.perf_counter_ns` runner; Tier 2 uses a hybrid synthetic generator + optional local real-app screenshot cache; regression gating uses a two-tier `p50` `15–20%` laptop policy with AC/governor pre-flight and `--ab` mode.)

## Critical User Journeys (CUJs)

### CUJ 1: Run Offline Perception Benchmark and Check for Regressions

*   **Given**: A developer edits `scripts/perception.py` or `scripts/dirty_crops.py` on an `i5-13500H` machine with OpenVINO models installed.
*   **When**: They run the Tier 2 perception benchmark to `.artifacts/benchmarks/latest.json` and run the comparison command against `benchmarks/results/baselines/i5-13500h-ov-gpu.json`.
*   **Then**: The CLI prints a compact diff table (`metric | baseline | current | delta | status`) showing `cold_start_ms`, warm `p50`/`p95` latency, `peak_rss_mb`, and accuracy, and exits non-zero if a metric regresses past the allowed threshold.

### CUJ 2: Intentionally Promote a New Baseline

*   **Given**: A clean working tree (`git status --porcelain` empty) after an optimization passes regression checks.
*   **When**: The developer runs the baseline promotion command for their hardware profile.
*   **Then**: The committed baseline JSON under `benchmarks/results/baselines/` updates with deterministic sorted keys and rounded floats, and `docs/benchmarks.md` regenerates in sync without leaving raw artifacts tracked by git.

### CUJ 3: Run Fast Microbenchmarks Without Models or Display Server

*   **Given**: A developer or CI job runs in a headless environment without `omarchy-automation` models or Hyprland running.
*   **When**: They run Tier 1 (`benchmarks/micro/`).
*   **Then**: Pure Python/NumPy/Pillow hot paths (`dirty_crops`, `dHash`, grid assignment, ASCII layout) execute in seconds without loading OpenVINO or touching live windows.

## Technical Plan (Architecture)

### 1. Repository Layout and Storage Boundary

All benchmark code, manifests, and committed baselines live under `benchmarks/` at the repository root, completely outside `tests/` (`testpaths = ["tests"]` in `pyproject.toml`). Raw run outputs, screenshots, and debug overlays are written to `.artifacts/benchmarks/` (gitignored) or `~/.cache/omarchy-automation/bench-data/`.

```text
omarchy-automation/
├── benchmarks/
│   ├── README.md                  # Hardware profiles, power rules, run commands
│   ├── common.py                  # Shared JSON schema, git/env/power probes, quantiles
│   ├── compare.py                 # Baseline diff, threshold exit codes, docs renderer
│   ├── fixtures/
│   │   ├── synthetic.py           # Deterministic 1080p/1440p Pillow UI generator
│   │   └── grounding_v1.jsonl     # Manifest (image sha256, boxes, expected text)
│   ├── micro/
│   │   └── run_micro.py           # Tier 1: stdlib perf_counter_ns CPU hot paths
│   ├── perception/
│   │   └── run_perception.py      # Tier 2: OpenVINO + RapidOCR + dirty_crops
│   ├── e2e/
│   │   └── run_e2e.py             # Tier 3: live Hyprland focus/observe/act tasks
│   └── results/baselines/         # Committed hardware-keyed JSON baselines
│       ├── i5-13500h-ov-gpu.json
│       └── i5-13500h-ov-cpu.json
├── docs/
│   └── benchmarks.md              # Auto-generated summary tables from baselines/*.json
└── .artifacts/benchmarks/         # Gitignored: latest.json, raw runs, debug PNGs
```

### 2. Three-Tier Execution Model

```text
+--------------------+      +-------------------------+      +------------------------+
| Tier 1: micro/     |      | Tier 2: perception/     |      | Tier 3: e2e/           |
| No models/Hyprland |      | Real models, static PNG |      | Live Hyprland session  |
+---------+----------+      +------------+------------+      +-----------+------------+
          |                              |                               |
          v                              v                               v
  benchmarks/common.py (git SHA, CPU/RAM/power sysfs, p50/p95/RSS, schema v1.0)
          |                              |                               |
          +------------------------------+-------------------------------+
                                         |
                                         v
                         .artifacts/benchmarks/<run>.json
                                         |
                                         v
                  benchmarks/compare.py (diff vs baselines/*.json)
                      |                                    |
        regression > threshold                     --update-baseline
            (exit non-zero)                  (requires clean git + AC power)
                                                           |
                                                           v
                                     benchmarks/results/baselines/<profile>.json
                                            + regenerated docs/benchmarks.md
```

*   **Tier 1 (`benchmarks/micro/run_micro.py`):** Times pure CPU/NumPy/Pillow functions directly from `scripts/` (`tile_hashes`, `dirty_tiles`, `extract_padded_dirty_crops`, `merge_crop_detections`, `compute_dhash`, `merge_ocr_and_icons`, `enrich_neighbors`, `sort_reading_order`, `render_ascii_map`, `letterbox_image`) using `time.perf_counter_ns`. Runs 5 discarded warmup iterations, disables or collects Python GC around timed loops, and aggregates `50–100` measured iterations into `mean`, `p50`, `p95`, and `max` (`ms`).
*   **Tier 2 (`benchmarks/perception/run_perception.py`):** Benchmarks `PerceptionEngine`, `OpenVinoIconDetector`, and `RapidOcrBackend` without a compositor.
    *   **Hybrid dataset loading:** Uses `benchmarks/fixtures/synthetic.py` to render deterministic 1080p (`1920x1080`) and 1440p frames with ground-truth boxes/labels by default so CI and fresh clones always run. When local real-app screenshots matching `benchmarks/fixtures/grounding_v1.jsonl` SHA256s exist in `~/.cache/omarchy-automation/bench-data/`, it evaluates both subsets and records per-subset accuracy (`click_in_box`, `IoU@0.5`, OCR character error rate).
    *   **Cold/Cached/Warm separation:** Separately measures `compile_cold_ms` (optional flag using a fresh temporary `CACHE_DIR`), `compile_cached_ms` (normal `~/.cache/omarchy-automation/ov_cache` load), and `infer_p50_ms` / `infer_p95_ms` after 3–5 discarded warmup frames, plus `peak_rss_mb` (`resource.getrusage`). Also measures `dirty_crops` localized-update latency vs. full-frame parse latency.
*   **Tier 3 (`benchmarks/e2e/run_e2e.py`):** Local-only Hyprland runner executing deterministic tasks (e.g., open/focus test window, `observe`, `act`, verify pixel/OCR postcondition) and reporting `pass_rate`, `steps_to_complete`, and `wall_ms`. Never runs in headless CI.

### 3. Unified Run Schema (`schema_version = "1.0"`)

Every runner emits one deterministic JSON structure produced by `benchmarks/common.py`:

*   **`git`**: `{ commit, branch, dirty }`
*   **`environment`**: `{ os, cpu, ram_gb, python, openvino_version, rapidocr_version, ac_online, cpu_governor }`
*   **`config`**: `{ tier, dataset_mode, openvino_device, ov_cache_warm, detector_model, detector_sha256, resolution, warmup_runs, measured_runs }`
*   **`metrics`**:
    *   Tier 1: `{ cases: { <name>: { mean_ms, p50_ms, p95_ms, max_ms } } }`
    *   Tier 2: `{ compile_cold_ms, compile_cached_ms, full_frame_ms: { mean, p50, p95, max }, dirty_crop_ms: { mean, p50, p95, max }, peak_rss_mb, accuracy: { click_in_box, iou_50, ocr_cer } }`
    *   Tier 3: `{ pass_rate, tasks_passed, tasks_total, median_steps, wall_ms: { mean, p50, p95, max } }`

Baseline JSON files committed to `benchmarks/results/baselines/` format floats to fixed precision (`0.1 ms`, `0.001` accuracy) with `indent=2, sort_keys=True` so git diffs remain small and readable.

### 4. Laptop Regression Policy and Baseline Promotion (`benchmarks/compare.py`)

*   **Pre-flight environment check:** Reads `/sys/class/power_supply/*/online` and `/sys/devices/system/cpu/cpu0/cpufreq/scaling_governor`. Warns during `compare.py` if unplugged or in `powersave`, and refuses `--update-baseline` unless AC power is online and `git status --porcelain` is clean (explicit `--allow-dirty` / `--allow-battery` overrides exist for local diagnostics only).
*   **Static gating (`p50` + accuracy):** Compares candidate `infer_p50_ms` (or `full_frame_ms.p50`) against the baseline with a default `15–20%` (`0.15`–`0.20`) tolerance (configurable via `--max-latency-regression`) and accuracy drop threshold (`0.01`), printing a compact Markdown table (`metric | baseline | current | delta | status`) and exiting non-zero on regression. `p95` and `compile_cached_ms` are displayed in the table for visibility without triggering laptop scheduler false alarms.
*   **Interleaved A/B mode (`--ab`):** For sub-`10%` optimization checks, alternates repeated runs between a baseline git ref/worktree (or config) and the current working tree inside one thermal session, reporting paired `p50` deltas.
*   **Doc sync (`--render-docs` / `--update-baseline`):** Regenerates `docs/benchmarks.md` directly from `benchmarks/results/baselines/*.json` so checked-in benchmark numbers cannot drift from committed JSON baselines.

## Alternatives Considered

### Alternative A: `pytest-benchmark` or `pyperf` for Tier 1, plus `asv` / SQLite / Git LFS for History

*   **Pros**: `pytest-benchmark` provides built-in round calibration and outlier statistics; `pyperf` isolates CPython jitter across worker spawns; Airspeed Velocity (`asv`) and SQLite store long multi-commit time series, and Git LFS handles large binary artifacts.
*   **Cons**: `pytest-benchmark` adds a dev dependency and produces a nested JSON schema incompatible with Tier 2/3 runners (and pytest flags can collide with unit tests); `pyperf` adds multi-process startup overhead to `0.1–15 ms` NumPy/Pillow array calls; `asv` requires dedicated benchmark hardware and build environments; SQLite produces opaque binary git diffs; Git LFS adds contributor setup friction.
*   **Reason for Rejection**: Rejected by author (for `pytest-benchmark` and `pyperf` in favor of a unified stdlib `time.perf_counter_ns` runner sharing the Tier 2/3 JSON schema). `asv`, SQLite, and Git LFS are omitted because deterministic, rounded JSON baselines in git plus generated Markdown tables give readable diffs without extra infrastructure.

### Alternative B: Synthetic-Only or Cache-Only Tier 2 Dataset

*   **Pros**: A synthetic-only Pillow generator needs zero external files or cache directory; a cache-only dataset has one loader path and tests only real desktop captures.
*   **Cons**: Synthetic-only frames lack Wayland `1.25x` fractional scaling blur, translucent terminal backgrounds, window shadows, and real icon glyphs, allowing `YOLOv9-E` and `RapidOCR` to score artificially high while failing on real apps. Cache-only breaks completely on fresh clones and CI runners that lack `~/.cache/omarchy-automation/bench-data/`.
*   **Reason for Rejection**: Rejected by author in favor of the hybrid loader (committed synthetic generator for universal smoke/latency runs + optional local real-app cache backed by a committed SHA256 `.jsonl` manifest).

### Alternative C: Strict `10%` `p95` Static Gate or Advisory-Only Comparison

*   **Pros**: A single `10%` `p95` threshold requires no sysfs power inspection or `--ab` runner; advisory-only (`exit 0`) never blocks local experiments.
*   **Cons**: On `Intel Core i5-13500H` + `Iris Xe` (`16 GB` shared RAM), battery mode, background Hyprland windows, thermal throttling, and OpenVINO `ov_cache` state cause `p95` tail spikes that trigger frequent false failures under a `10%` static threshold. Advisory-only mode provides no automated regression barrier unless `--strict` is remembered manually.
*   **Reason for Rejection**: Rejected by author in favor of the two-tier laptop policy (separating `compile_cold_ms` / `compile_cached_ms` / `infer_p50_ms`, checking AC power and governor before baseline updates, gating static runs on `p50` at `15–20%`, and offering `--ab` interleaved checks for `< 10%` tuning).

### Alternative D: Placing Benchmarks Inside `tests/` or Committing Raw Run Artifacts

*   **Pros**: Reuses existing `pytest` discovery with no new top-level folder and preserves every historical screenshot and raw run JSON inside git.
*   **Cons**: Slows unit test execution, risks accidental OpenVINO model loading or Hyprland window focus changes during `pytest`, and permanently bloats git history with megabytes of PNGs and noisy timestamped outputs.
*   **Reason for Rejection**: Keeping `benchmarks/` separate from `tests/` preserves fast mocked unit tests, and `.gitignore`-ing `.artifacts/` keeps git diffs focused on baselines and code.

--------------------------------------------------------------------------------

## Non-Functional Requirements

*   **Security & Privacy**: Real desktop screenshots can contain personal tabs, emails, or tokens. Raw captures and debug overlays stay strictly under `~/.cache/omarchy-automation/bench-data/` and `.artifacts/benchmarks/` (gitignored) and are never committed to the repository.
*   **Determinism & Hardware Variance**: Tier 2 runs separate OpenVINO compilation (`compile_cold_ms` / `compile_cached_ms`) from warmed inference (`infer_p50_ms` / `infer_p95_ms`), disable or collect GC in Tier 1 timed loops, and block `--update-baseline` when on battery or `powersave` governor.
*   **Repository Footprint**: Committed files under `benchmarks/results/baselines/` use sorted keys and fixed float rounding (`0.1 ms`, `0.001` accuracy) so baseline updates stay small and diff-reviewable.

--------------------------------------------------------------------------------

### Additional Resources

*   [omarchy-automation-desktop-control.md](file:///home/archer/projects/omarchy-automation/docs/designs/omarchy-automation-desktop-control.md) (`i5-13500H` `< 250 ms` warm parse latency and `< 1.2 GB` RSS targets)
*   [skydive-interactive-hud-and-crops.md](file:///home/archer/projects/omarchy-automation/docs/designs/skydive-interactive-hud-and-crops.md) (`dirty_crops` localized perception strategy)
*   [pyproject.toml](file:///home/archer/projects/omarchy-automation/pyproject.toml) (`testpaths = ["tests"]` and installed `daemon` / `dev` dependencies)

--------------------------------------------------------------------------------

## Detailed Implementation Plan

All implementation work adds the `benchmarks/` harness, baseline/doc sync scripts, unit tests for the benchmark tooling, and ignore rules without modifying `scripts/` production runtime logic or `pyproject.toml` dependencies.

### Target Files to Create/Modify

#### 1. `.gitignore` (Modify)

*   **Type / Scope**: Git ignore rules (`/home/archer/projects/omarchy-automation/.gitignore`).
*   **Proposed Changes**: Append `.artifacts/` so raw benchmark run JSONs, temporary `ov_cache` directories, and debug screenshots are never committed.

#### 2. `benchmarks/common.py` (Create)

*   **Type / Scope**: Shared benchmark schema, telemetry, and timing helper module (`/home/archer/projects/omarchy-automation/benchmarks/common.py`).
*   **Proposed Changes**:
    *   Import `default_cache_dir`, `default_models_dir`, and `sha256_file` from `models` (adding `scripts/` to `sys.path` or running via `uv run`).
    *   `collect_git_metadata() -> dict`: Read `commit` (`git rev-parse --short HEAD`), `branch`, and `dirty` (`bool(git status --porcelain)`).
    *   `collect_environment() -> dict`: Read OS/kernel, CPU model (`/proc/cpuinfo`), RAM GB (`/proc/meminfo`), Python version, installed `openvino` / `rapidocr_onnxruntime` versions, AC online status (`/sys/class/power_supply/*/online`), and CPU governor (`/sys/devices/system/cpu/cpu0/cpufreq/scaling_governor`).
    *   `summarize_samples(samples_ms: list[float]) -> dict`: Compute `mean`, `p50` (median), `p95` (`statistics.quantiles(..., n=20)[18]` when `len >= 2` else single sample), and `max`, with optional baseline rounding (`0.1` ms).
    *   `peak_rss_mb() -> float`: Read `resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0`.
    *   `build_run_payload(suite, tier, config, metrics) -> dict`: Emit `schema_version = "1.0"`, `timestamp_utc`, `git`, `environment`, `config`, and `metrics`.
    *   `write_json(path: Path, payload: dict, *, round_baseline: bool = False) -> None`: Create parent directories and dump deterministic JSON (`indent=2, sort_keys=True`).

#### 3. `benchmarks/fixtures/synthetic.py` (Create)

*   **Type / Scope**: Tier 2 synthetic screenshot and ground-truth generator (`/home/archer/projects/omarchy-automation/benchmarks/fixtures/synthetic.py`).
*   **Proposed Changes**:
    *   `generate_synthetic_frames(resolutions: list[tuple[int, int]] = [(1920, 1080), (2560, 1440)]) -> list[SyntheticCase]`: Deterministically render crisp UI frames (buttons, text labels, sidebar icons, menu items) via Pillow with fixed colors/layout and exact expected bounding boxes (`(x1, y1, x2, y2)`), target click points, and expected text strings.
    *   `generate_dirty_pair(base_img: Image.Image) -> Image.Image`: Produce a paired frame changing a small region (`~10%` area) so Tier 2 measures `dirty_crops` latency separately from full-frame parsing.
    *   `load_local_cache_pack(manifest_path: Path, cache_dir: Path) -> list[ManifestCase]`: Parse `grounding_v1.jsonl`, verify SHA256 against files in `~/.cache/omarchy-automation/bench-data/`, and return available real-screenshot test cases (skipping missing local files cleanly while recording `dataset_mode` counts).

#### 4. `benchmarks/fixtures/grounding_v1.jsonl` (Create)

*   **Type / Scope**: Lightweight ground-truth manifest for local cached screenshots (`/home/archer/projects/omarchy-automation/benchmarks/fixtures/grounding_v1.jsonl`).
*   **Proposed Changes**: Store JSONL schema entries (`{"id", "filename", "sha256", "resolution", "targets": [{"label", "kind", "box": [x1, y1, x2, y2]}]}`) with zero committed PNG blobs. Populated locally when capturing real Hyprland screenshots into `~/.cache/omarchy-automation/bench-data/`.

#### 5. `benchmarks/micro/run_micro.py` (Create)

*   **Type / Scope**: Tier 1 CPU/NumPy/Pillow microbenchmark CLI (`/home/archer/projects/omarchy-automation/benchmarks/micro/run_micro.py`).
*   **Proposed Changes**:
    *   CLI flags: `--iterations` (default `60`), `--warmup` (default `5`), `--out` (default `.artifacts/benchmarks/micro-latest.json`), `--suite` (`all` or comma-separated case names).
    *   Time pure CPU functions from `scripts/`: `tile_hashes`, `dirty_tiles`, `extract_padded_dirty_crops`, `merge_crop_detections`, `compute_dhash`, `merge_ocr_and_icons`, `enrich_neighbors`, `sort_reading_order`, `render_ascii_map`, and `letterbox_image` on pre-allocated 1080p arrays/frames.
    *   Run 5 discarded warmup iterations, run `gc.collect()` and temporarily `gc.disable()` around each timed loop (`time.perf_counter_ns`), re-enabling GC in `finally`.
    *   Emit `schema_version = "1.0"` JSON via `benchmarks/common.py`.

#### 6. `benchmarks/perception/run_perception.py` (Create)

*   **Type / Scope**: Tier 2 offline OpenVINO + RapidOCR + `dirty_crops` benchmark CLI (`/home/archer/projects/omarchy-automation/benchmarks/perception/run_perception.py`).
*   **Proposed Changes**:
    *   CLI flags: `--device` (`AUTO:GPU,CPU`, `GPU`, `CPU`), `--runs` (default `30`), `--warmup` (default `3`), `--measure-cold-compile` (time `OpenVinoIconDetector` once against a fresh temporary `CACHE_DIR`), `--manifest` (default `benchmarks/fixtures/grounding_v1.jsonl`), `--cache-dir` (default `~/.cache/omarchy-automation/bench-data`), `--out` (default `.artifacts/benchmarks/perception-latest.json`).
    *   Set `OMARCHY_AUTOMATION_OV_DEVICE` before instantiating `OpenVinoIconDetector` and `RapidOcrBackend` inside `PerceptionEngine`.
    *   Record `compile_cold_ms` (if `--measure-cold-compile` passed, else `null`), `compile_cached_ms` (initial `OpenVinoIconDetector()` + `RapidOcrBackend()` load using persistent `ov_cache`), discard `--warmup` frames, then record `full_frame_ms` and `dirty_crop_ms` (`mean`, `p50`, `p95`, `max`) plus `peak_rss_mb`.
    *   Compute per-subset accuracy metrics (`click_in_box`, `iou_50`, `ocr_cer`) for synthetic cases and (when local cache PNGs exist) real-app cases, using `box_iou` from `grounding_layout.py`.

#### 7. `benchmarks/e2e/run_e2e.py` (Create)

*   **Type / Scope**: Tier 3 live Hyprland desktop task benchmark CLI (`/home/archer/projects/omarchy-automation/benchmarks/e2e/run_e2e.py`).
*   **Proposed Changes**:
    *   CLI flags: `--tasks` (default `all`), `--out` (default `.artifacts/benchmarks/e2e-latest.json`), `--timeout-sec` (default `30`).
    *   Pre-flight check verifying `HYPRLAND_INSTANCE_SIGNATURE` and `omarchy-automation` daemon availability; exit cleanly with explicit status if not in a live Hyprland session.
    *   Run self-contained local desktop tasks (e.g., focus test window, `observe`, `act`, verify pixel/OCR postcondition, restore focus/cleanup) and emit `pass_rate`, `tasks_passed`, `tasks_total`, `median_steps`, and `wall_ms`.

#### 8. `benchmarks/compare.py` (Create)

*   **Type / Scope**: Regression diff CLI, baseline promoter, interleaved `--ab` runner, and doc renderer (`/home/archer/projects/omarchy-automation/benchmarks/compare.py`).
*   **Proposed Changes**:
    *   CLI modes/flags: positional `<baseline.json> <candidate.json>` (or `--ab --baseline-ref <git-ref> --tier <micro|perception>`), `--max-latency-regression` (default `0.15`), `--max-accuracy-drop` (default `0.01`), `--update-baseline`, `--allow-dirty`, `--allow-battery`, `--render-docs`.
    *   Pre-flight checks: warn if `ac_online` is `false` or `cpu_governor == "powersave"`; refuse `--update-baseline` unless git working tree is clean (`--allow-dirty` override) and AC is online (`--allow-battery` override).
    *   Diff logic: compare `p50` latencies (`full_frame_ms.p50`, `dirty_crop_ms.p50`, Tier 1 case `p50_ms`) and accuracy (`click_in_box`, `iou_50`, `ocr_cer`) against thresholds, print a Markdown table (`metric | baseline | current | delta | status`), and exit `1` on regression.
    *   `--ab` mode: create a temporary `git worktree` for `--baseline-ref`, alternate `N` (default `5`) paired runs between baseline worktree and current working tree in one session, and report paired `p50` delta.
    *   `--render-docs` / `--update-baseline`: write rounded baseline JSON to `benchmarks/results/baselines/<profile>.json` and regenerate `docs/benchmarks.md` from all `benchmarks/results/baselines/*.json`.

#### 9. `benchmarks/results/baselines/.gitkeep` and `docs/benchmarks.md` (Create)

*   **Type / Scope**: Baseline storage directory placeholder and generated documentation summary (`/home/archer/projects/omarchy-automation/benchmarks/results/baselines/.gitkeep`, `/home/archer/projects/omarchy-automation/docs/benchmarks.md`).
*   **Proposed Changes**: Create `.gitkeep` and an initial `docs/benchmarks.md` generated by `compare.py --render-docs` (linking to `../benchmarks/README.md`), ready to be populated by `i5-13500h-ov-gpu.json` and `i5-13500h-ov-cpu.json` on AC power.

#### 10. `benchmarks/README.md` and `README.md` (Create / Modify)

*   **Type / Scope**: Benchmark usage documentation (`/home/archer/projects/omarchy-automation/benchmarks/README.md`, `/home/archer/projects/omarchy-automation/README.md`).
*   **Proposed Changes**: Document the three tiers, optional `~/.cache/omarchy-automation/bench-data/` setup, exact `uv run python ...` commands, AC-power rules, and cross-link `./benchmarks/README.md` and `./docs/benchmarks.md` from root `README.md`.

#### 11. `tests/test_benchmarks.py` (Create)

*   **Type / Scope**: Fast unit tests for benchmark infrastructure (`/home/archer/projects/omarchy-automation/tests/test_benchmarks.py`).
*   **Proposed Changes**:
    *   Test `summarize_samples` (`p50`/`p95` math), `build_run_payload` schema keys, and deterministic baseline float rounding.
    *   Test `generate_synthetic_frames` and `generate_dirty_pair` deterministic output and non-empty ground-truth boxes.
    *   Test `compare.py` regression pass/fail exit codes (`<= 15%` vs `> 15%` `p50` regression, `> 1%` accuracy drop), `--update-baseline` rejection on dirty git or battery power, and `docs/benchmarks.md` Markdown rendering without loading OpenVINO or Hyprland.

### Verification Plan

*   **Unit Tests:** `uv run pytest` passes all existing tests plus `tests/test_benchmarks.py` (keeping `pytest` scoped to `tests/`).
*   **Static Analysis & Linting:** `uv run ruff check scripts tests benchmarks` passes with zero errors.
*   **Tier 1 Smoke & Schema Check:** `uv run python benchmarks/micro/run_micro.py --iterations 10 --out .artifacts/benchmarks/micro-smoke.json` writes valid `schema_version = "1.0"` JSON.
*   **Tier 2 Synthetic Check (on local `i5-13500H`):** `uv run python benchmarks/perception/run_perception.py --device AUTO:GPU,CPU --runs 10 --out .artifacts/benchmarks/perception-smoke.json` verifies `< 250 ms` warm `full_frame_ms.p50` and `< 1.2 GB` `peak_rss_mb`.
*   **Comparator & Doc Sync Check:** `uv run python benchmarks/compare.py --render-docs` regenerates `docs/benchmarks.md` cleanly and `git status` shows `.artifacts/` ignored.

--------------------------------------------------------------------------------

<!-- Provenance: Indicates initial structural drafting via EGM. -->

*Drafted with EGM*
