# Omarchy Automation Benchmarks

Generated automatically from `benchmarks/results/baselines/*.json` via `uv run python benchmarks/compare.py --render-docs`. See [benchmarks/README.md](../benchmarks/README.md) for how to run benchmarks and promote baselines.

No committed baselines yet. Run Tier 1 or Tier 2 on AC power and promote with `compare.py --update-baseline`.

## SigLIP 2 Base Icon Classifier (`onnx-community/siglip2-base-patch16-224-ONNX`)

Measured on Intel Core i5-13500H / Intel Iris Xe (`OpenVINO AUTO:GPU,CPU`, static `batch_size=8`, 16 GenOffice Whiteboard left-toolbar icons):

| Variant | Compile | Batch-16 Inference | Peak RSS | Status |
| --- | --- | --- | --- | --- |
| `onnx/vision_model_fp16.onnx` | `1095.7 ms` | `1403.3 ms` cold (`87.7 ms/icon`); `~330.5 ms` warm (`20.6 ms/icon`) | `1748.3 MB` | Active default |
| `onnx/vision_model_int8.onnx` | `2010.7 ms` | Timed out at `300 s` on first OpenVINO inference | — | Deleted (`91 MB`) |
| `onnx/text_model_fp16.onnx` | Offline only | Used once to build `vocab_emb.npy` (`648 KB`, `216 × 768`) | — | Deleted (`539 MB`) |

Raw cosine top-1 margins on monochrome icons were `0.000–0.007`; vocab-mean-centered scoring (`l2(vocab - vocab.mean(0))`) widened median gap `~4×` (`0.003` → `0.011`) and is enabled in `scripts/icon_classifier.py`. Model directory size after cleanup: `211 MB`.

## Tier 1 & Tier 2 Run (`17d0319`, 2026-12-22)

Measured on `i5-13500H` / Intel `Iris Xe` (`15.3 GB` RAM, `OpenVINO 2026.5.1`, `RapidOCR 1.4.4`, `ac_online: false`, `powersave`):

### Tier 1 CPU Microbenchmarks (`60` runs, `1080p`)
`tile_hashes_1080p`: `1.311 ms` · `dirty_tiles`: `0.006 ms` · `extract_padded_dirty_crops`: `7.099 ms` · `detect_vertical_scroll`: `23.572 ms` · `verify_scroll_elements`: `0.681 ms` · `letterbox_image_640`: `17.117 ms` · `compute_dhash`: `0.072 ms` · `merge_ocr_and_icons`: `0.026 ms` · `enrich_neighbors`: `0.005 ms` · `sort_reading_order`: `0.011 ms` · `render_ascii_map`: `0.110 ms` · `peak_rss_mb`: `126.4 MB`.

### Tier 2 Perception (`15` runs, `synthetic_only`, `AUTO:GPU,CPU`, `OV_CPU t=4`)

| Metric | SigLIP 2 ON | SigLIP 2 OFF | Delta |
| --- | ---: | ---: | ---: |
| `compile_cached_ms` | `449.18 ms` | `470.50 ms` | noise |
| `full_frame_ms` (p50 / p95) | `614.945 ms` / `641.029 ms` | **`300.008 ms`** / `309.502 ms` | **`+314.9 ms` (2.05×)** |
| `dirty_crop_ms` (p50 / p95) | `98.546 ms` / `109.400 ms` | `107.872 ms` / `116.119 ms` | noise (not called) |
| `scroll_shift_ms` (p50 / p95) | `110.296 ms` / `130.926 ms` | `104.991 ms` / `135.865 ms` | noise (not called) |
| `peak_rss_mb` | `1738.9 MB` | **`1453.7 MB`** | **`+285.2 MB`** |
| `click_in_box` / `iou_50` / `ocr_cer` | `1.000` / `0.7778` / `0.000` | `1.000` / `0.7778` / `0.000` | identical |

*(Raw JSON artifacts saved under `.artifacts/benchmarks/`.)*

## Lazy-Unload TTL & 16×16 Inset Tight-Ink Cosine Matcher (2026-12-22)

- **SigLIP 2 `maybe_unload()` + `malloc_trim(0)` (`idle_ttl_sec=90.0` default):**
  `rss_before = 44.2 MB` → `rss_loaded = 520.9 MB (+476.7 MB)` → `rss_after_trim = 150.7 MB` (**`370.3 MB` reclaimed**, ~78%).
- **16×16 inset tight-ink cosine (`inset=0.12, ink_thresh=35.0, min_cosine=0.90`, `512 B` `float16[256]`) vs `dHash` (`<= 4` bits) on 16 GenOffice Whiteboard toolbar icons:**
  - `±3 px` asymmetric YOLO box jitter: `dHash = 6/16` vs **`cos16 = 13/16` (`median = 1.00`)**
  - `0.8× → 1.0×` fractional scale roundtrip: `dHash = 15/16` vs `cos16 = 12/16` (`median = 0.95`)
  - Distinct icon false positives (`120` pairs): `dHash = 0` vs `cos16 = 0` (`max_offdiag_cos = 0.826`)
  - Cost: `0.218 ms/icon` (`compute_icon_vec`)

## Dirty-Crop Geometry Gating & Icon-Size Filter (2026-12-22)

- Added `should_run_icon_detect()` (`text_line_max_h=136`, `text_line_min_aspect=2.5`, `min_dim=48`, overlapping cached icons always run), cached-icon `dhash`/`label` reuse (`iou >= 0.70`), and `is_icon_sized_box()` (`12–84 px`, aspect `0.45–2.2`) gating `_classify_uncached_icons()`.
- Tier 2 (`15` runs, `synthetic_only`, `AUTO:GPU,CPU`, `OV_CPU t=4`, `powersave`, SigLIP 2 ON):

| Metric | Before (`17d0319`) | Naive Dirty SigLIP | Gated (`is_icon_sized_box`) |
| --- | ---: | ---: | ---: |
| `full_frame_ms` (p50) | `614.945 ms` | `592.374 ms` | **`442.254 ms` (`−172.7 ms`, `−28%`)** |
| `dirty_crop_ms` (p50 / p95) | `98.546 ms` / `109.400 ms` | `254.320 ms` / `258.454 ms` | **`98.124 ms` / `104.538 ms`** |
| `scroll_shift_ms` (p50) | `110.296 ms` | `109.359 ms` | **`107.239 ms`** |
| `peak_rss_mb` | `1738.9 MB` | `1738.5 MB` | **`1725.0 MB`** |
| `click_in_box` / `iou_50` / `ocr_cer` | `1.000` / `0.7778` / `0.000` | `1.000` / `0.7778` / `0.000` | `1.000` / `0.7778` / `0.000` |

## MobileCLIP2-S0 vs SigLIP 2 Base FP16 (2026-12-22, Rejected)

Benchmarked `felixhrdyn/mobileclip2-s0-onnx` (`44 MB` vision, `243 MB` text, `256×256`, `512`-dim) against the same 16 GenOffice Whiteboard left-toolbar icons and 216-label vocabulary:

| Model | Compile | Warm Batch-16 | RSS Delta | Top-1 | Top-3 | Median Gap |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| **SigLIP 2 Base FP16** (`AUTO:GPU,CPU`, active) | `1095.7 ms` | **`330.5 ms` (`20.6 ms/icon`)** | `~285–477 MB` | **`9–10/16`** | **`12–13/16`** | **`0.011`** (centered) |
| MobileCLIP2-S0 (`OV-CPU`) | `476.9 ms` | `408.8 ms` (`25.6 ms/icon`) | `+178.4 MB` | `0/16` | `2–3/16` | `0.002` / `0.006` |
| MobileCLIP2-S0 (`OV-AUTO:GPU,CPU`) | `489.7 ms` | `617.7 ms` (`38.6 ms/icon`) | `+376.2 MB` | `0/16` | `2–3/16` | `0.002` / `0.006` |

**Decision:** Keep `SigLIP 2 Base FP16` with idle-unload TTL (`90 s`) + `malloc_trim(0)`. Temporary download `/tmp/mobileclip2_s0_bench` removed.
