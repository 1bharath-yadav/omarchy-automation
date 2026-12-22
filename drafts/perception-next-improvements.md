# Perception Stack Next Improvements (Draft — Pending Benchmark)

Status: **Drafted aside for later experimentation and benchmarking.**
Source: Gemini Neon audit on 2026-12-22 against `badc026` (i5-13500H, Intel Iris Xe, 16 GB shared RAM, OpenVINO 2026.5, Hyprland `eDP-1` `1920x1080` scale `1.25`, no AT-SPI).

## Already Implemented
- OpenVINO `CACHE_DIR` blob caching in `scripts/icon_classifier.py` and `scripts/perception.py`.
- Margin-gated zero-shot labeling (`accept_sim=0.125`, `uncertain_sim=0.085`, `min_margin=0.015`, `~` prefix) in `scripts/icon_classifier.py`.
- Deleted `onnx/vision_model_int8.onnx` (stalled 300 s on Iris Xe OpenCL) and `onnx/text_model_fp16.onnx` (539 MB offline-only). Model dir is now `211 MB`.
- Self-neighbor bug fixed in `scripts/grounding_layout.py` (`if txt is el: continue`).

## Ranked Experiments to Benchmark

### 1. [REJECTED — see `benchmarks/EXPERIMENTS.md`] Swap `ch_v4` → `en_PP-OCRv5_mobile_rec` (fallback: `en_PP-OCRv4_mobile_rec`, ~7 MB)
- **Goal:** Accuracy, latency, simplicity.
- **Mechanism:** Keep DBNet `det` unchanged; replace only `rec` model + dictionary.
- **Why:** Eliminates CJK icon hallucinations (`口`, `三`, `八`, `日`, `四`) mathematically at the softmax layer, improves English word spacing (e.g. `UntitledWhiteboard`), and shrinks the CPU final linear projection layer.
- **Check:** Compare OCR accuracy, spacing, latency, and whether CJK-suppression heuristics in `grounding_layout.py` can be simplified (while still keeping an opt-in CJK mode if needed).
- **Prior-benchmark note:** `drafts/perception-speed-v2.md` recorded that earlier `en_PP-OCRv4_mobile_rec_onnx` and `en_PP-OCRv5_mobile_rec` tests were `1.5×–1.9×` slower and lost dotfiles in `benchmarks/EXPERIMENTS.md` — re-verify carefully against `ch_PP-OCRv4` before switching.

### 2. [DONE — `1d43ef3`] Replace `dHash` with tight-ink 16×16 L2-normalized cosine matching in `icons.db`
- **Goal:** Cache hit rate & robustness to Hyprland `1.25×` fractional scaling / YOLO box-padding jitter.
- **Current issue:** Same 14 GenOffice icons showed `Hamming 7–14` between static PNG blob and live `grim` capture.
- **Mechanism (zero ML overhead):**
  1. Polarity-normalize (same dark-bg invert).
  2. Tight ink-bbox crop (`abs(px - bg) > 15`) → square pad with 10% margin.
  3. Resize `INTER_AREA` to `16×16`, flatten to `float16[256]` (512 bytes in SQLite), L2-normalize.
  4. Lookup via vectorized NumPy dot product (`M @ q >= 0.92`) per `app_class` (`<0.1 ms`).
- **Benchmark:** Compare hit rate and false-positive rate across live `grim` capture vs static PNG blob vs dark/light theme flip.

### 3. Reduce `1748 MB` peak RSS (two options to compare)
- **[DONE — `1d43ef3`] Option A — Lazy load + idle unload TTL (60–120 s) + `libc.malloc_trim(0)`:** Reclaimed `370.3 MB` (`520.9 MB` → `150.7 MB`, ~78%).
- **[REJECTED — benchmarked]** Option B — `MobileCLIP2-S0` (`felixhrdyn/mobileclip2-s0-onnx`, `44 MB` vision): slower warm batch-16 (`408.8 ms` CPU / `617.7 ms` GPU vs `330.5 ms` SigLIP 2 Base FP16) and `0/16` top-1 / `2–3/16` top-3 on GenOffice Whiteboard icons. Keeping SigLIP 2 Base FP16 + idle unload TTL.

### 4. [DONE — `49c04b1`] Gate dirty-crop `icon_detect` by geometry + wire fallback on new icons
- **Goal:** Faster dirty-crop edits & consistent labels.
- **Mechanism:**
  - Skip `icon_detect` when dirty crop is `<48×48` or text-line shaped (e.g. `h < 28` and `w > 120`); carry forward cached icons outside the dirty region.
  - When `icon_detect` does run on a dirty crop (`full_icons is not None` in `scripts/perception.py`), pass newly discovered uncached icons through `icons.db` → `_classify_uncached_icons()`.

## Traps to Avoid (YAGNI)
- No vector DB (FAISS, Qdrant, `sqlite-vec`) for `icons.db` — 5,000 icons × 256 `float16` is 2.5 MB.
- No ORB or multi-scale dHash for flat 24×24 monochrome icons.
- No INT8 ViTs on Intel Iris Xe OpenCL (300 s stall verified).
- No concurrent `icon_detect` + `SigLIP 2` GPU execution on Iris Xe (`NUM_STREAMS=1`, `LATENCY` hint).
- Treat zero-shot icon classification strictly as a cold-start fallback; let `--learn-icons` + ink-normalized `icons.db` carry steady-state accuracy.
