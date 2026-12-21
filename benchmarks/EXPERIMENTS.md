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

## Detail: Multi-Crop Decoupling & Real-World Icon Detector Shootout

1. **Decoupled detector scheduling (`scripts/perception.py`, `max_windows=32`):**
   - Synthetic `1920×1080` (`perception-v2.json`): `full_p50 = 281.5 ms`, `dirty_p50 = 284.6 ms`, **`scroll_p50 = 100.0 ms`** (down from `429.4 ms`, **4.3× faster**), `peak_rss_mb = 1,635.3 MB`, `click_in_box = 1.0`.
   - Real-world Hyprland captures (`yazi-sp` `1498×842`, `foot` `1920×1050`):
     - `yazi` full: **`572.3 ms`** (`83` els: `59` text, `24` icons)
     - `foot` full: **`967.6 ms`** (`62` els: `36` text, `26` icons)
     - `yazi` `2-crop` dirty (`9/144` tiles, `1×` full-frame YOLO): **`379.0 ms`**
     - `foot` scroll (`-42 px`, `144/144` tiles, `0×` YOLO): **`150.2 ms`** (down from `3,212.0 ms` pre-clamp)
2. **`laywens/uitag-yolo11s-ui-detect-v1`:**
   - License verified from README YAML as **`mit`** (not AGPL-3.0).
   - **Blocked:** gated repo — `hf download` as `Bharath4444` returned **HTTP 403** (`not in the authorized list`).
3. **`microsoft/OmniParser-v2.0` (`icon_detect/model.pt` → `YOLO11m`, `38.8 MB` OpenVINO FP16 IR, `[1, 5, 8400]`):**

| Detector (`640×640` letterbox, real frames) | Size | Device | Cached Compile | `yazi` | `foot` | `IoU@0.5` vs `v9e` |
| --- | ---: | :--- | ---: | ---: | ---: | :--- |
| **`icon_detect_v3` (`YOLOv9-E`)** | `111 MB` | `GPU` | `201.2 ms` | `184.5 ms` (`74` boxes) | `185.4 ms` (`30` boxes) | ref |
| `OmniParser-v2` (`YOLO11m`) | `38.8 MB` | `GPU` | **`144.6 ms`** | **`51.6 ms`** (`64` boxes) | **`52.8 ms`** (`42` boxes) | `yazi=45/74`, `foot=14/30` |
| `OmniParser-v2` (`YOLO11m`) | `38.8 MB` | `CPU t=4` | `359.9 ms` | `266.9 ms` (`64` boxes) | `265.3 ms` (`43` boxes) | `yazi=45/74`, `foot=14/30` |

   - **Visual check on real `yazi-sp`:** `YOLOv9-E` gives tighter icon-only boxes and catches bottom status chips (`NOR`, `24B`, `.agent-browser`), with one bogus box spanning the empty left pane. `OmniParser-v2` (`YOLO11m`) is **3.57× faster** and drops the left-pane false box, but misses `.cache`/`.claude` rows and the bottom-left status chips and stretches several row boxes horizontally.

## Detail: Real-World 3-Screenshot Suite (`reddit_dark`, `x_dark`, `gcal_light`)

Full-resolution captures (`1918×1078` dark Chrome Reddit, `1918×1078` dark Chrome X, `1917×1078` light Google Calendar).

### Pure OCR (`ch_PP-OCRv4` `det` + `rec`)

| Config | `reddit_dark` (`101` txt) | `x_dark` (`107` txt) | `gcal_light` (`115` txt) |
| --- | ---: | ---: | ---: |
| `ORT t=0, b=6` | `3,531 ms` (`d=558/r=2,943`) | `3,531 ms` (`d=585/r=2,910`) | `3,028 ms` (`d=537/r=2,469`) |
| `ORT t=4, b=6` | `2,682 ms` (`d=469/r=2,186`) | `2,662 ms` (`d=505/r=2,127`) | `2,079 ms` (`d=472/r=1,585`) |
| **`OV_CPU t=4` (adaptive)** | **`1,192 ms`** (`d=255/r=936`) | **`1,206 ms`** (`d=231/r=975`) | **`1,027 ms`** (`d=223/r=804`) |

### Icon Detector (`OV GPU.0`, `LATENCY`)

| Detector | Size | Cached Compile | `reddit_dark` | `x_dark` | `gcal_light` |
| --- | ---: | ---: | ---: | ---: | ---: |
| `icon_detect_v3` (`YOLOv9-E`) | `111 MB` | `173.2 ms` | `199.1 ms` (`55`) | `197.1 ms` (`66`) | `195.8 ms` (`33`) |
| **`OmniParser-v2` (`YOLO11m`)** | **`38.8 MB`** | **`105.4 ms`** | **`66.0 ms`** (`99`) | **`65.4 ms`** (`107`) | **`67.1 ms`** (`109`) |

`IoU@0.5` overlap (`YOLO11m` vs `v9e`): `reddit_dark=30/55`, `x_dark=48/66`, `gcal_light=13/33`.

### End-to-End Full-Frame Wall-Clock (`OCR + Icon Detect + Merge/Sort`)

| Pipeline | `reddit_dark` | `x_dark` | `gcal_light` |
| --- | ---: | ---: | ---: |
| Baseline `ORT t=0` + `v9e` (seq) | `3,706 ms` (`149e/48i`) | `3,653 ms` (`161e/54i`) | `3,161 ms` (`143e/28i`) |
| `ORT t=4` + `v9e` (seq) | `2,869 ms` (`149e/48i`) | `3,174 ms` (`161e/54i`) | `2,263 ms` (`143e/28i`) |
| Current `OV_t4 \|\| v9e` | `1,182 ms` (`149e/48i`) | `1,234 ms` (`161e/54i`) | `1,022 ms` (`143e/28i`) |
| **`OV_t4 \|\| YOLO11m` (`38.8 MB`)** | **`1,168 ms`** (`196e/95i`) | **`1,207 ms`** (`213e/106i`) | **`1,018 ms`** (`223e/108i`) |

**Visual & architectural findings:**
- **`OV_t4` OCR (`1.03–1.21 s`) is now 100% of the critical path** on dense `1080p` web apps, so replacing `v9e` (`197 ms`) with `YOLO11m` (`66 ms`) saves only `~4–27 ms` end-to-end when run in parallel — **but `YOLO11m` wins decisively on real-world icon/button recall and size (`2.9×` smaller, `3.0×` faster GPU, `1.6×` faster cached compile).**
- On `gcal_light`, `YOLOv9-E` missed `≡`, `<`/`>`, `Search`, `?`, `⚙`, `Week ▾`, the `Bharath Yadav` checkbox, Waybar tray icons, and all calendar event blocks; `YOLO11m` caught all of them (with minor wallpaper-dot boxes on the left margin and 1 empty 3 AM grid box).
- On `x_dark`, `YOLOv9-E` missed `Profile`, `More`, Chrome extension icons, Waybar tray icons, tab/infobar `×` buttons, and post action icons; `YOLO11m` caught all of them (with 1 large box wrapping a text post body).

## Detail: NNCF INT8 `ch_PP-OCRv4_rec` (Rejected)

Quantized `ch_PP-OCRv4_rec_infer.onnx` (`10.86 MB`) with `nncf.quantize(..., preset=MIXED, subset_size=250, fast_bias_correction=True)` calibrated on real crops from all 5 screenshots (`3.16 MB` output):

| Frame | FP32 (`OV_CPU t=4`) | INT8 (`OV_CPU t=4`) | Speedup | Exact Match | CER vs FP32 |
| --- | ---: | ---: | ---: | ---: | ---: |
| `reddit_dark` (`109` crops) | `942.6 ms` | `758.9 ms` | `1.24×` | `65/109` (`59.6%`) | `5.66%` |
| `x_dark` (`119` crops) | `970.6 ms` | `792.5 ms` | `1.22×` | `69/119` (`58.0%`) | `7.23%` |
| `gcal_light` (`118` crops) | `798.1 ms` | `617.7 ms` | `1.29×` | `84/118` (`71.2%`) | `6.54%` |

- **Rejected:** `1.22×–1.29×` speedup (`-180 ms`) is not worth `5.7–7.2%` CER (`Google → Gogle`, `0 → θ`, `98% → 98% +`). Keeping FP32 `ch_PP-OCRv4_rec` as default.

## Open Follow-Ups (Not Yet Tested)

1. **Request HF access for `laywens/uitag-yolo11s-ui-detect-v1` (MIT)** and re-run the real-world shootout (`yazi`, `foot`, and focused Chrome).
2. **NNCF INT8 quantization** of `ch_PP-OCRv4` (`det` + `rec`) calibrated on real desktop/terminal crops (Raptor Lake AVX-VNNI).
3. **Populate `~/.cache/omarchy-automation/bench-data/` + `grounding_v1.jsonl`** with labeled real-world screenshots (currently synthetic-only).
4. **Tier 2 semantic fallback** (lazy-loaded `Holo2-4B` Vulkan or `LFM3-VL-2B` OpenVINO) strictly for unlabeled/ambiguous targets.
