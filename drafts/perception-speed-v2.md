# Perception Speed v2

*   **Author:** 1bharath-yadav
*   **Status:** In Review
*   **Date:** 2026-12-22

--------------------------------------------------------------------------------

## Overview

This document covers the next set of latency and memory improvements to the non-AT-SPI perception engine (`scripts/perception.py`, `scripts/dirty_crops.py`, `scripts/ov_ocr.py`). Building on the completed move to OpenVINO CPU `ch_PP-OCRv4` (`t=4`, `LATENCY`), adaptive width batching, parallel execution, and the scroll-shift fast path (`293.6 ms` synthetic full frame, `429.4 ms` synthetic scroll, `1.04 s` live dense terminal), the largest remaining costs are duplicate `YOLOv9-E` passes on multi-crop updates and the `~215 ms` per-pass cost of `icon_detect_v3` (`111 MB` `YOLOv9-E`).

## The Problem

Measured bottlenecks remaining in the current codebase (`benchmarks/EXPERIMENTS.md`):

1.  **Duplicate icon-detector execution on multi-crop updates:** In `scripts/perception.py`, the crop loop calls `self._run_parallel(sub_img)` for every rectangle in `crops`. Because `icon_detect_v3` (`YOLOv9-E`) always letterboxes to `640×640` and runs in `~215 ms` on `Iris Xe` `GPU.0`, `2` dirty/scroll crops spend `~430 ms` in icon detection alone — slower than a `~294 ms` full frame on sparse screens.
2.  **Heavy icon detector backbone:** `icon_detect_v3` (`111 MB` `model.bin`, `YOLOv9-E`) takes `~215–221 ms` warm and `~535–691 ms` cached compile on `Iris Xe` `GPU.0` under `powersave`.
3.  **Unbounded first-seen dynamic shape compilation and RSS overhead:** `scripts/perception.py` runs `ch_PP-OCRv4` with dynamic input shapes (`[?, 3, 48, ?]` and `[?, 3, H, W]`), and `benchmarks/perception/run_perception.py` recorded `peak_rss_mb=1,621.7 MB` on OpenVINO vs `1,221.0 MB` on ORT `t=4` (though live idle daemon RSS before unloading was lower).
4.  **`ch_PP-OCRv4` cold-start cache size:** `_prev_elements` and `_prev_rgb` currently cap at `max_windows=4`, evicting full-frame baselines quickly when switching between more than four windows.

## Goals

*   Eliminate duplicate `YOLOv9-E` runs on multi-crop dirty and scroll updates (at most one detector pass per `parse()`, or zero on verified text-only scrolls).
*   Evaluate and benchmark lighter pretrained UI-element detectors (`laywens/uitag-yolo11s-ui-detect-v1` and `microsoft/OmniParser-v2.0` `icon_detect`) against `icon_detect_v3` on accuracy (`click_in_box`, `iou_50`), warm latency, compile time, and peak RSS before switching defaults.
*   Evaluate warm-session memory levers inside OpenVINO (`ENABLE_MMAP=NO`, fixed shape-bucket pre-warming, larger `max_windows` LRU) strictly against measured latency deltas and the `5–6 GB` active budget.
*   Keep `click_in_box >= 0.99` and `ocr_cer` unchanged or better on `benchmarks/perception/run_perception.py` and real local captures (`yazi`, `foot` terminal).

## Non-Goals

*   Replacing `ch_PP-OCRv4` with `en_PP-OCRv4_mobile_rec_onnx` or `en_PP-OCRv5_mobile_rec` (both were already benchmarked slower by `1.5×–1.9×` and lost dotfiles in `benchmarks/EXPERIMENTS.md`).
*   Moving `ch_PP-OCRv4` `det` to OpenVINO `GPU.0` (already benchmarked slower than `OV_CPU t=4` with `11×` slower compile).
*   Adding a VLM (Ollama `d3:4b`, `Holo2-4B`, `LFM3-VL-2B`) into the default `oa observe` hot path.
*   Adding a raw-byte or `pixel >> 6` `xxhash64` crop cache (`3.2%` hit rate on `+4` luma shift; revisit only with a separate background-relative binary-mask experiment).
*   Changing the `systemd` lease lifecycle (covered in `./on-demand-warm-pool.md`).

## Open Questions

*   **Question 1 (Detector License vs Performance):** *Decided by author:* benchmark `laywens/uitag-yolo11s-ui-detect-v1` (AGPL-3.0, local execution only) against `icon_detect_v3` (MIT) before deciding whether to replace the default.
*   **Question 2 (Icon Pass Policy on Dirty Crops):** *Decided by author:* skip icon detection on verified scrolls; run at most `1×` full-frame icon pass in parallel with cropped OCR on dirty updates.
*   **Question 3 (Shape Buckets vs Dynamic Shapes):** Does padding OCR `rec` inputs to fixed widths (`{160, 320, 640, 960, 1280}`) actually beat OpenVINO CPU's current dynamic kernel latency on `yazi` and `dense` terminal frames, or does extra padding erase the JIT savings? (Must benchmark before adopting.)
*   **Question 4 (Peak RSS Trade-off):** What caused `peak_rss_mb=1,621.7 MB` in `perception-ov-latest.json` (`+400 MB` over ORT `t=4`), and does `ENABLE_MMAP=NO` raise peak RSS further without a measurable latency gain on warm runs?
*   **Question 5 (Tier 3 E2E Benchmark Packaging):** `benchmarks/e2e/run_e2e.py` fails under `uv run` because `.venv/bin/omarchy-automation` shadows `~/.local/bin/omarchy-automation` and hits `ModuleNotFoundError: No module named 'cli'`. Fix in this plan or track separately?

## Critical User Journeys (CUJs)

### CUJ 1: Scrolling a Dense Terminal or File Manager

*   **Given**: `foot` or `yazi` is cached from a prior `oa observe` call.
*   **When**: The user scrolls vertically by `42 px`, dirtying `68/144` tiles.
*   **Then**: `detect_vertical_scroll()` and `verify_scroll_elements()` keep static chrome, shift unchanged body rows, and run OCR only on the exposed strip (plus any mutated split-pane crop) **without** running `YOLOv9-E` on each text crop.

### CUJ 2: Multi-Region Dirty Update

*   **Given**: Two disjoint regions change (`<= 35%` tiles total), for example a toolbar tooltip and a status indicator.
*   **When**: The agent calls `oa observe`.
*   **Then**: OCR runs on both padded crops, while icon detection runs at most once (not once per crop), keeping total latency at or below a full-frame pass.

### CUJ 3: Rapid Window Switching Across Active Apps

*   **Given**: The user switches among `8–16` open windows (browser, terminal, editor, file manager, settings).
*   **When**: The agent calls `oa observe` on a previously seen unchanged window.
*   **Then**: The larger LRU (`max_windows=32`) returns a tile-diff cache hit without re-running OCR or icon detection.

### CUJ 4: Deterministic Benchmark Gate Before Promoting a New Icon Detector

*   **Given**: A candidate smaller detector (`uitag-yolo11s` or `OmniParser-v2.0` `icon_detect`) is exported to OpenVINO IR in a scratch/cache directory.
*   **When**: `benchmarks/perception/run_perception.py` runs both the existing `icon_detect_v3` and the candidate on synthetic + local real screenshots.
*   **Then**: Promote the candidate only if warm latency drops materially AND small-icon recall (`16–32 px` toolbar glyphs) does not regress below target.

## Technical Plan (Architecture)

```text
parse(image, window_key)
  |
  +-- 0 dirty tiles -------------------> LRU cache hit (max_windows=32, < 2 ms)
  |
  +-- 1..50 dirty tiles (dirty crops) -> OCR per crop (OV CPU t=4, adaptive batch)
  |                                      + optional 1x full-frame icon pass (not N crops)
  |
  +-- > 50 dirty tiles (scroll match) -> verify_scroll_elements(dy)
  |                                      OCR on exposed strip + mutated regions ONLY
  |                                      (skip icon detector on text-only scroll)
  |
  +-- else (cold / layout shift) ------> Parallel: OV CPU OCR || 1x OV GPU icon detector
```

### Decision Options for Author Selection

#### A. Icon Detection Strategy on Multi-Crop / Scroll Updates (Decided)

*   **Chosen by author:** Skip icon detection on verified scrolls; run at most `1×` full-frame icon pass in parallel with the OCR crop loop on dirty updates.
*   *Accepted trade-off:* A brand-new icon scrolled into a terminal/file-manager strip stays undetected until the next full `observe`.

#### B. Icon Detector Model Replacement (Decided: Benchmark `laywens/uitag-yolo11s-ui-detect-v1`)

*   **Chosen by author:** Benchmark `laywens/uitag-yolo11s-ui-detect-v1` (`~19 MB`, `9` UI classes, AGPL-3.0) exported to OpenVINO IR against `icon_detect_v3` (`111 MB`, MIT) on synthetic + real local screenshots (`yazi`, `foot`) before replacing the default.
*   *Accepted trade-off:* Requires mapping `9` UI classes back to `"icon"` (or extending element kinds) and keeping AGPL-3.0 limited to local evaluation unless license terms are accepted for distribution.

### Stress-Test & Blind Spots

*   **Icon recall blind spot in synthetic tests:** `benchmarks/fixtures/synthetic.py` only has `2` geometric toolbar icons (`search_icon`, `close_icon`). Promoting a new detector based solely on `click_in_box=1.0` on those `2` synthetic shapes would miss regressions on dense `16×16` real desktop icons. Real local screenshots must be added to `~/.cache/omarchy-automation/bench-data/` before switching detectors.
*   **`ENABLE_MMAP=NO` risk:** Disabling mmap forces OpenVINO to copy weights into anonymous heap RAM, raising resident RSS even if pages were already warm in the OS page cache. Only enable it if cold-after-idle micro-stutters actually occur in measurements.
*   **Shape-bucket pre-warming risk:** Forcing `rec` crops into fixed widths `{160, 320, 640, 960, 1280}` adds wasted FLOPs when a `180 px` crop pads up to `320 px` or a `330 px` crop pads up to `640 px`. Benchmark both dynamic shapes and bucketed padding on `yazi` and `dense` terminal before keeping bucket logic.
*   **Duplicate-box risk when `run_detector=False`:** If a scroll or dirty crop reveals a *new* icon inside the exposed strip, skipping YOLO leaves it invisible until the next full pass. Track `skipped_detector: bool` in `ParseResult` or allow callers to request full detection explicitly when a previous click showed `no_change`.

## Alternatives Considered

### Alternative A: NNCF INT8 Quantization of `ch_PP-OCRv4` First

*   **Pros**: Raptor Lake `i5-13500H` has AVX-VNNI; potential `1.3×–1.7×` CPU speedup on `det` and `rec`.
*   **Cons**: Requires building a `200–300` real desktop/terminal crop calibration dataset and verifying no punctuation/dotfile regressions (`CTC` head sensitivity). Takes more effort than removing the obvious `2×` YOLO bug.
*   **Reason for Rejection**: Deferred as a follow-up after fixing duplicate multi-crop YOLO execution and testing lighter icon detectors.

### Alternative B: OpenCV Morphological / Edge Heuristics Instead of YOLO

*   **Pros**: `< 10 ms` CPU, zero ML weights.
*   **Cons**: High false-positive/false-negative rate on flat, dark, borderless Wayland/GTK themes (documented in `benchmarks/EXPERIMENTS.md`).
*   **Reason for Rejection**: Unreliable icon recall across desktop apps compared to fine-tuned YOLO weights.

### Alternative C: `en_PP-OCRv4_mobile_rec_onnx` or `en_PP-OCRv5_mobile_rec`

*   **Pros**: Smaller character dictionaries (`97` and `438` classes vs `6,625`).
*   **Cons**: Already measured `1.5×–1.9×` slower than bundled `ch_PP-OCRv4_rec` on `OV_CPU t=4` and introduced dotfile errors (`.augment → ,augment` / `augment`).
*   **Reason for Rejection**: Measured slower and lower dotfile accuracy in `benchmarks/EXPERIMENTS.md`.

## Non-Functional Requirements

*   **Performance & Latency**: Track `full_frame_ms.p50`, `dirty_crop_ms.p50`, `scroll_shift_ms.p50`, `compile_cached_ms`, and `peak_rss_mb` via `benchmarks/perception/run_perception.py`.
*   **Memory**: Stay within the `<prefix>-warm.slice` budget (`<= 1.8 GB` for perception alone, including `max_windows=32` at `~192 MB`).
*   **Rollout & Rollback**: Keep `OMARCHY_AUTOMATION_DETECTOR_DIR` (or env override) selectable so reverting a detector change requires no code rollback.

### Additional Resources

*   `./scripts/perception.py`
*   `./scripts/dirty_crops.py`
*   `./scripts/ov_ocr.py`
*   `./benchmarks/EXPERIMENTS.md`
*   `./benchmarks/perception/run_perception.py`

### Future Improvements

*   **NNCF INT8 `ch_PP-OCRv4` calibration**: Run after collecting `200–300` local desktop/terminal text crops.
*   **Background-relative binary-mask crop cache**: Re-test `xxhash64` crop caching only if `rec` on dense non-scrolling updates stays above `250 ms`.

--------------------------------------------------------------------------------

## Detailed Implementation Plan

### Target Files to Create/Modify

#### 1. `scripts/perception.py` (Modify)

*   **Type / Scope**: Core perception engine (note: currently `471` lines; extract helper if changes push past `500` lines).
*   **Proposed Changes**:
    *   Decouple detector calls from the per-crop loop in `PerceptionEngine.parse()` according to the chosen Option A strategy (zero detector calls on verified scroll path unless mutated element was an icon; at most `1` detector call on dirty crop path, overlapping the OCR crop loop on `_get_executor()`).
    *   Raise default `max_windows` from `4` to `32` (configurable via `OMARCHY_AUTOMATION_MAX_WINDOWS`).
    *   Optional: support `OMARCHY_AUTOMATION_OV_MMAP` (`YES`/`NO`) and shape-bucket pre-warming only if scratch benchmarks confirm a net gain.

#### 2. `scripts/models.py` (Modify, only if Option B.2 or B.3 is selected)

*   **Type / Scope**: Model dir & manifest verification.
*   **Proposed Changes**: Support selecting an alternate detector directory (`uitag_yolo11s` or `omniparser_v2_icon`) with SHA256 manifest verification and clean rollback to `icon_detect_v3`.

#### 3. `benchmarks/perception/run_perception.py` (Modify)

*   **Type / Scope**: Tier 2 perception benchmark runner.
*   **Proposed Changes**: Add `--detector-dir` CLI flag, record `detector_model` and `max_windows` in `config`, and add a 2-crop disjoint dirty-update metric (`multi_crop_ms`) to prevent future duplicate-YOLO regressions.

#### 4. `benchmarks/EXPERIMENTS.md` (Modify)

*   **Type / Scope**: Experiment ledger.
*   **Proposed Changes**: Record measured results for multi-crop YOLO deduplication, `uitag-yolo11s` vs `OmniParser-v2.0` vs `icon_detect_v3` (speed, compile, RSS, real-screenshot icon recall), `max_windows=32`, and shape-bucket / `ENABLE_MMAP` checks.

#### 5. `tests/test_perception_perf.py` (Modify)

*   **Type / Scope**: Unit tests.
*   **Proposed Changes**: Add a regression test asserting that a `2`-crop dirty update invokes `detector.detect()` at most once (and `0` times on a verified text-only scroll), and that `max_windows=32` retains more than `4` cached windows.

### Verification Plan

*   **Unit Tests**: `uv run pytest -q`
*   **Static Analysis & Linting**: `uv run ruff check scripts/ benchmarks/ tests/`
*   **Benchmarks**:
    *   Run `uv run python benchmarks/perception/run_perception.py --ocr-backend openvino --ocr-threads 4 --runs 10 --out .artifacts/benchmarks/perception-v2.json`.
    *   Verify `multi_crop_ms.p50 <= full_frame_ms.p50 * 1.1` and `scroll_shift_ms.p50` drops below `~180 ms` on synthetic scroll.
    *   If evaluating a replacement detector, test against real `yazi` and `foot` screenshots alongside synthetic frames before updating defaults.

--------------------------------------------------------------------------------

*Drafted with EGM*
