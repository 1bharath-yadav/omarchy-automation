# Perception Experiments Log

Measured record of everything tested on `i5-13500H` (4P + 8E) + Intel `Iris Xe` (`16 GB` shared RAM, Arch Linux / Hyprland `1920x1080`, scale `1.25`, `powersave` governor, `OpenVINO 2026.5.1`, `RapidOCR 1.4.4`) so rejected ideas are not re-tested.

## Summary: Adopted vs. Rejected

| Experiment | Verdict | Measured Result | Why |
| --- | :---: | --- | --- |
| **OpenVINO CPU `ch_PP-OCRv4` (`det` + `rec`, `t=4`, `LATENCY`, `CACHE_DIR`)** | **Adopted** | `yazi` OCR: `1,918 → 497 ms` (**3.86×**); `dense` OCR: `3,659 → 884 ms` (**4.14×**); `syn` 1080p full: `974 → 281 ms` (**3.5×**) | Drop-in shim (`scripts/ov_ocr.py`) avoids keeping ORT arenas resident; `t=4` pins to P-cores |
| **Adaptive width batching (`<320 px → b=4`, `>=320 px → b=1`)** | **Adopted** | `yazi` (59 narrow): `417 ms` (`b=1`: `491 ms`); `dense` (18/18): `728 ms` (`b=4`: `783 ms`) | Eliminates padding waste on wide terminal lines |
| **Parallel OCR (`OV_CPU t=4`) + YOLOv9-E (`OV_GPU.0`)** | **Adopted** | `yazi`: `731 → 527 ms` (`-205 ms`, 95% YOLO hidden); `dense`: `1,108 → 931 ms` (`-177 ms`); `syn`: `410 → 261 ms` | OpenVINO releases GIL; modest TDP sharing on battery |
| **Inner-strip vertical scroll-shift fast path (`cv2.matchTemplate`)** | **Adopted** | `dense (-42 px)` scroll: `3,212 → 431 ms` (after thin-strip fix); static chrome kept, mutated split-panes dropped | Skips full-frame `det` when `>35%` tiles dirty due to vertical scroll |
| **Thin-strip DBNet upscale clamp (`min<736, max>=640 → limit_side_len=32`)** | **Adopted** | `dense` scroll: `3,212 → 431 ms` (**7.4×**); peak RSS: `3,365 → 1,548 MB` (**-1.82 GB**) | RapidOCR's `limit_type='min'` upscaled `1920×90` strips to `15,712×736` |
| **ORT thread pinning (`intra_op_num_threads=4`)** | **Adopted (fallback)** | `yazi`: `1,918 → 1,247 ms`; `dense`: `3,659 → 3,117 ms` | Fallback path when `OMARCHY_AUTOMATION_OCR_BACKEND=ort` |
| **`en_PP-OCRv5_mobile_rec` (438-class, OV CPU `t=4`)** | **Rejected** | `yazi`: `612 ms` (`b=4`), `dense`: `1,128 ms` (`b=1`), `syn`: `72 ms`, compile `330 ms` | **1.5×–1.9× slower** than bundled `ch_PP-OCRv4_rec` (`413–453 / 730 / 47 ms`) and misread dotfiles (`.augment → ,augment`) |
| **`en_PP-OCRv4_mobile_rec_onnx` (97-class, OV CPU `t=4`)** | **Rejected** | `yazi`: `677 ms` (`b=4`), `dense`: `1,213 ms` (`b=1`), `syn`: `82 ms`, compile `249 ms` | **1.5×–1.7× slower** than bundled `ch_PP-OCRv4_rec` and dropped/added leading dots (`augment`, `. cargo`) |
| **OpenVINO `GPU` for `ch_PP-OCRv4_det`** | **Rejected** | `yazi`: `91.4 ms`, `dense`: `178.3 ms`, `syn`: `204.2 ms`, compile `2,566 ms` | Slower than `OV_CPU t=4` (`84.1 / 138.1 / 140.4 ms`), **11× slower compile**, and contends with YOLO on `GPU.0` |
| **`INFERENCE_NUM_THREADS=8` on `i5-13500H`** | **Rejected** | `ch_v4` `yazi`: `991 ms` (`b=4`) vs `413 ms` at `t=4` | **2.4× slower** due to P-core / E-core barrier stalls under `powersave` |
| **Fixed `rec_batch_num=16` (ORT CPU)** | **Rejected** | `yazi` (`t=4`): `1,630 ms` vs `1,247 ms` at `b=6` | Padding explosion across heterogeneous box widths |
| **Trimmed 2-bit luma `xxhash64` crop cache (`pixel >> 6`)** | **Rejected (as-is)** | `63.5 µs/crop`, `0/5` confusable collisions, **35.8%** hit on `+2 px` border jitter, **3.2%** hit on `+4` luma shift | Fixed `>> 6` bucket boundaries break under small brightness/AA shifts; revisit only with a background-relative binary mask |
| **Ollama `d3:4b` (`/v1/systemone`, Q8_0 Vulkan)** | **Rejected for `observe`** | Text warm `1.71 s`; vision `640×360` `3.78–4.78 s`, `960×540` `8.21 s`, `1280×720` `15.68 s`; `1920×1080` 4q batch **HTTP 500 / 120 s timeout**; `7.7–11.9 GB` RAM | Non-autoregressive (`output_tokens: 0`); rejects `point`/`box`/`bbox`/`coordinates` (`choice`/`score`/`noul` only) and re-encodes image per slot inside `-c 4096` unified KV cache |

## Detail: Ollama `d3:4b` Coordinate Grounding Tests

Tested on synthetic `1920×1080` frame (`Save Report`, `Export CSV`, `search_icon`, `close_icon`) and live `yazi-sp`:

- **No grid (`640×360` JPEG):** `present_save_report=0.9985` (pass), `present_delete_all=0.0002` (pass), `present_search_icon=0.0003` (miss), `quad_save_report=top_left` (pass), `quad_search_icon=top_left` (miss), **8×8 grid bins: `0/4` exact**.
- **Icon crops (`128×128` PNG):** `close_crop=close` (`p=0.95`, `1.7 s`), `search_crop=close` (`p=0.67`, miss, `1.7 s`).
- **Live `yazi-sp` (`640×360`, 3q batch, `11.6 s`):** `is_dark_theme=0.995` (pass), `has_dialog=0.025` (pass), `app_type=video_player` (`0.355` vs `terminal_file_manager` `0.201`, miss).
- **Labeled `16×9` grid (`960×540`, `120×120 px` cells):** `4/5` exact (`Save Report` COL `3/3`, ROW `2/2`; `Export CSV` COL `6/5` edge, ROW `2/2`; `search_icon` COL `15/15`, conf `0.85`). Latency: `8.9–9.7 s` per axis (`~18–20 s` per target).
- **Labeled `32×18` grid (`960×540`, `60×60 px` cells):** `3/4` exact (`Save Report` COL `8/6`, ROW `3/3`; `search_icon` COL `30/30`, ROW `1/1`). At `1280×720`: `Save Report` COL `6/6` (conf `0.50`, `18.3 s`), ROW `3/3` (conf `0.59`, `18.1 s`) = **`~36 s` per target**.

## Detail: RapidOCR `ORT` Thread & Batch Sweep (Baseline `ch_PP-OCRv4`)

| Frame | `t=0, b=6` | `t=0, b=16` | `t=2, b=6` | `t=4, b=6` | `t=4, b=16` | `t=8, b=6` |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `yazi` (`1498×842`, 59 boxes) | `1,918.1 ms` | `2,039.1 ms` | `1,755.7 ms` | **`1,247.0 ms`** | `1,630.0 ms` | `1,435.6 ms` |
| `dense` (`1920×1050`, 36 wide) | `3,658.7 ms` | `3,790.6 ms` | `4,041.4 ms` | **`3,116.9 ms`** | `3,361.3 ms` | `3,329.3 ms` |

## Detail: Tier 2 Suite (`benchmarks/perception/run_perception.py`)

Measured on `AC` + `powersave` governor (`1920×1080` synthetic UI, `click_in_box=1.0` on both):

| Backend (`--ocr-threads 4`) | `compile_cached_ms` | `full_frame_ms.p50` | `dirty_crop_ms.p50` | `scroll_shift_ms.p50` | `peak_rss_mb` |
| --- | ---: | ---: | ---: | ---: | ---: |
| `ort` (`--runs 5`, prior narrow scroll fixture) | `577.7 ms` | `707.9 ms` | `749.5 ms` | `1,618.3 ms` | `1,221.0 MB` |
| **`openvino`** (`--runs 10`, wide scroll `68/144` dirty) | **`535.5 ms`** | **`293.6 ms`** | **`306.1 ms`** | **`429.4 ms`** | `1,621.7 MB` |

Tier 1 microbenchmark highlights (`micro_cpu_v1`, 30 iterations): `tile_hashes_1080p` `1.31 ms`, `extract_padded_dirty_crops` `7.04 ms`, `detect_vertical_scroll` `23.49 ms`, `verify_scroll_elements` `0.68 ms`.

*(Note: Tier 3 `benchmarks/e2e/run_e2e.py` currently hits `.venv/bin/omarchy-automation` ahead of `~/.local/bin/omarchy-automation` under `uv run`, which fails with `ModuleNotFoundError: No module named 'cli'`; pre-existing packaging issue, not modified here.)*

## Open Follow-Ups (Not Yet Tested)

1. **Avoid duplicate `YOLOv9-E` passes across multiple dirty/scroll crops:** `YOLOv9-E` has a fixed `~215 ms` `640×640` cost per crop, so 2 crops cost `~430 ms` in YOLO alone (longer than a `~280 ms` full frame on sparse UIs). Skip YOLO on text-only scroll strips or merge into one pass.
2. **Lighter icon detector (`YOLOv8n` / `YOLO11n` INT8 on OV GPU):** target `215 ms → 30–50 ms` warm once OCR drops below `~300 ms`.
3. **NNCF INT8 quantization** of `ch_PP-OCRv4` (`det` + `rec`) calibrated on real desktop/terminal crops (Raptor Lake AVX-VNNI).
4. **Tier 2 semantic fallback** (lazy-loaded `Holo2-4B` Vulkan or `LFM3-VL-2B` OpenVINO) strictly for unlabeled/ambiguous targets.
