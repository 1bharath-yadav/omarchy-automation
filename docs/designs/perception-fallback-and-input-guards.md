# Perception Image Fallback, Focus-Guarded Input, and Icon Invariance

*   **Author:** 1bharath-yadav
*   **Status:** Draft
*   **Date:** 2026-12-22

--------------------------------------------------------------------------------

## Overview

This design addresses four defects observed during a live `omarchy-automation` (`oa`) test on Sketchpad (`sketch.io/sketchpad/`) in Chrome (`1920x1080`, `scale: 1`). It proposes four narrow additions to the existing Python CLI and daemon:

1.  Opt-in image and Set-of-Mark (`--image`, `--som`) outputs for `oa observe`, paired with a one-line low-confidence warning in default TOON output.
2.  A focus-guarded text entry path for `oa act type` that checks target focus before sending input, uses pointer-scoped selection plus clipboard paste instead of `Ctrl+a` and raw `wtype`, and verifies written text via a small RapidOCR crop.
3.  Explicit `monitor.scale` reporting and strict separation between compositor absolute positioning (`hl.dsp.cursor.move`) and `ydotoold` button/scroll events, eliminating uncalibrated `EV_REL` pointer-acceleration drift.
4.  Grayscale polarity normalization, a deterministic chiral-pair tie-breaker (for `Undo`/`Redo` and directional arrows), and a perimeter toolbar edge pass to stop icons from dropping out or flipping labels on dark and highlighted toolbars.

All changes remain CLI-only, non-AT-SPI, and within existing module boundaries (`scripts/`).

## The Problem

Default `oa observe` emits compact TOON rows plus an optional ASCII grid and intentionally omits screenshots. That works on text-heavy apps, but the Sketchpad run exposed four concrete failure modes where text-only output and unguarded input broke execution:

1.  **Blind spots with no visual escape hatch:** On dark canvases (`frame_id: 34d3bfaffbed`), bottom-left toolbar icons (`+` New, Open, Save) vanished completely from `oa observe`, while color swatches (`Fill`, `Outline`) and numeric readouts (`Line Width`, `Blur`) were absent. Without an image or annotated overlay path, the controlling agent could not verify canvas state, open popovers, active yellow tool highlights, or mislabeled icons.
2.  **Canvas hotkey leakage during text entry:** Sending `Ctrl+a` and `wtype` after fixed sleeps (`0.025–0.14 s`) dropped focus during Chrome input transitions. `Ctrl+a` selected the entire Sketchpad DOM, `BackSpace` deleted the background layer, and single-letter characters (`s`, `c`, `p`, `t`) triggered global canvas hotkeys (stamping Stars, Clipart, Paths, and Text boxes).
3.  **Coordinate drift and stale scale assumptions:** Raw `YdotooldClient.move_abs` emits relative `EV_REL` deltas that Hyprland multiplies under pointer acceleration (`move_abs(20, 175)` landed at `(41, 351)`). Meanwhile, `eDP-1` ran at `scale: 1` (`1920x1080`) instead of `1.25`, causing repeated coordinate misses when callers assumed a cached scale.
4.  **Icon classification fragility and cold latency:** `scripts/icon_classifier.py` sends raw RGB icon crops to SigLIP 2 Base FP16 without the grayscale polarity normalization already used by `scripts/icon_cache.py`. Colored active highlights (`Paint bucket fill` on yellow) flipped to `Flag report`, `Star`/`Clipart` collapsed to `Flag report`, `Layers` misclassified as `~Flip vertical`, and `Undo` (left arrow) misclassified as `Redo` because ViT encoders trained with horizontal flips lose left/right chirality. Cold full-frame parses took `1144–2427 ms` (versus `329–337 ms` warm dirty-crop).

> **Critique of Generic External Advice:** Gemini Neon's research recommended adding OpenVINO `CACHE_DIR` and static batching from scratch, and suggested inverting "bright saturated highlights." Inspection of `scripts/icon_classifier.py` shows `CACHE_DIR` and fixed `batch_size=8` are already implemented, and a dark glyph on a bright yellow highlight is already dark-on-light—inverting it produces light-on-dark. The real fix for colored highlights is grayscale conversion plus contrast stretching (inverting only when border median luminance `< 128`). Similarly, keeping `oa` honest means checking whether the `1144–2427 ms` cold latency is mostly OpenVINO model load/compile after the 90s idle TTL rather than per-batch shape recompilation.

## Goals

*   Let agents request a privacy-masked visual fallback (`oa observe --image` or `oa observe --som`) on demand while keeping default `oa observe` output text-only.
*   Surface a single-line warning in TOON output when icon detection has low confidence, empty icon labels, or a large unlabeled canvas region, so the agent knows when to spend image tokens.
*   Prevent `oa act type` from leaking `Ctrl+a` or single-letter hotkeys onto web canvases or other non-input targets by verifying ROI focus before typing and OCR readback after pasting.
*   Guarantee exact `1:1` logical cursor positioning across monitor scale changes (`1.0`, `1.25`, or arbitrary fractional scales) with zero dependence on `ydotoold` `EV_REL` scaling.
*   Eliminate `Undo`/`Redo` chirality flips and active-highlight label flips on Sketchpad-style toolbars without adding a heavier vision model or AT-SPI/CDP dependencies.
*   Keep unit tests fast and isolated from local model weights (`OMARCHY_AUTOMATION_ICON_CLS=off`).

## Non-Goals

*   Auto-attaching images to every `oa observe` call (would bloat multi-turn agent context and violate low-token AXI defaults).
*   Replacing `HyprlandCompositor.move_cursor` with a new `wlr-virtual-pointer-unstable-v1` C/Rust daemon (Hyprland IPC already provides exact `1:1` logical positioning with zero extra runtime dependencies).
*   Using AT-SPI accessibility APIs or Chrome DevTools Protocol (`--remote-debugging-port`) for DOM focus inspection.
*   Solving freehand artistic rasterization or automatic color-palette tone mapping for arbitrary photos (out of scope for desktop control primitives).
*   Replacing SigLIP 2 Base FP16 with a new neural classifier or adding PyTorch at runtime.

## Open Questions

*   **Question 1 (Image Fallback Format & Delivery):** Should `oa observe --image` / `--som` return only a local file path (e.g., under `/run/user/1000/omarchy-automation/` or `~/.cache/omarchy-automation/frames/`) sized for `read_file` / agent image loading, or also support an optional `--inline-base64` flag for callers without filesystem access?
*   **Question 2 (`oa act type --guard` Default):** Should focus-guard checks (`pixel-delta` + triple-click + `wl-copy` paste + OCR readback) be opt-in via `--guard` first, or enabled by default whenever `--target` / `--cell` / `--xy` is passed to `oa act type` (with `--raw` bypassing it)?
*   **Question 3 (HUD Overlap During Capture):** Should `oa observe` hide or ignore the top-center `oa-hud` floating tesseract during capture (mirroring `--with-overlays` behavior for Wayscriber), since it currently sits over Chrome's URL bar?
*   **Question 4 (OpenVINO Idle Unload vs Latency):** The 90s `idle_ttl_sec` reclaims ~370 MB RSS but triggers `1.1–2.4 s` cold reloads on the next full-frame observe. Should TTL remain 90s, or only measure/tune after separating cold load latency from warm-parse latency?

## Critical User Journeys (CUJs)

### CUJ 1: Agent Inspects a Dark or Unlabeled Canvas App

*   **Given**: Chrome is focused on Sketchpad (`1920x1080`, `scale: 1`). Several toolbar icons are unlabeled or low-confidence and the canvas occupies >60% of the window.
*   **When**: The agent runs `oa observe --ascii`, sees a compact warning line listing unlabeled/low-confidence count and canvas coverage, and follows up with `oa observe --som` (or `oa observe --crop A2`).
*   **Then**: The CLI writes a privacy-masked image capped at `<= 1280x720` (for `--som` / `--image`; raw native resolution for `--crop`), returns its path plus the element table, leaves canvas interiors unobstructed by SoM tags, and keeps subsequent default `oa observe` calls text-only.

### CUJ 2: Agent Edits a Numeric or Hex Input on a Web Canvas App

*   **Given**: Sketchpad's `Line Width` or `Outline` hex color box is visible and the user app binds `s`, `c`, `p`, `t`, and `BackSpace` as global canvas shortcuts.
*   **When**: The agent runs `oa act type --xy 380,342 --text "#3b82f6"` (with guard active).
*   **Then**: `oa` captures a small ROI around `(380, 342)`, clicks, waits for transition settle, asserts a focus-ring/caret pixel delta, selects existing content with double/triple-click (never `Ctrl+a`), pastes `#3b82f6` via `wl-copy` + `Ctrl+v` while saving/restoring the clipboard, and verifies `#3b82f6` via RapidOCR on the ROI. If focus failed, `oa` aborts before pasting and returns `status: focus_mismatch` with zero leaked canvas hotkeys.

### CUJ 3: Agent Targets Coordinates Across Monitor Scale Changes

*   **Given**: A user switches `eDP-1` between `scale: 1` (`1920x1080` logical) and `scale: 1.25` (`1536x864` logical).
*   **When**: The agent runs `oa observe` and `oa act click --xy X,Y` or `oa act drag`.
*   **Then**: `oa` reports the live `scale` and logical window dimensions, maps captured physical pixels through live monitor scale into `1:1` logical pixels, and moves the cursor via `HyprlandCompositor.move_cursor` (never uncalibrated `YdotooldClient.move_abs` `EV_REL` deltas).

### CUJ 4: Agent Reads Highlighted and Directional Toolbar Icons

*   **Given**: Sketchpad renders monochrome dark-on-light, light-on-dark, and yellow-highlighted active toolbar buttons alongside `Undo` and `Redo` arrows.
*   **When**: The agent runs `oa observe` on the window.
*   **Then**: Icons along the perimeter toolbar bands are detected on dark canvases, grayscale contrast-normalized before SigLIP 2 classification, and checked deterministically against left/right orientation templates when the top-2 predictions form a chiral pair.

--------------------------------------------------------------------------------

## Technical Plan (Architecture)

The design adds four small, self-contained mechanisms directly onto existing `scripts/` boundaries without introducing new daemons, AT-SPI, CDP, or extra ML runtimes.

```text
+------------------------------------------------------------------------------+
|                              oa CLI (scripts/)                               |
|  observe [--image | --som | --crop]           act type [--guard | --raw]     |
+------------------+----------------------------------------+------------------+
                   |                                        |
                   v                                        v
+----------------------------------+     +-------------------------------------+
|        scripts/daemon.py         |     |          scripts/daemon.py          |
|  capture_with_wait() + live      |     |  evaluate_gate() + bounds check     |
|  monitor scale (compositor.py)   |     |  -> FocusGuard (focus_guard.py)     |
+------------------+---------------+     +------------------+------------------+
                   |                                        |
                   v                                        v
+----------------------------------+     +-------------------------------------+
|   Perception Pipeline            |     |  4-Stage Focus-Guarded Type         |
|   1. YOLOv9-E + RapidOCR         |     |  1. Grab 120x40 ROI before click    |
|   2. Perimeter toolbar edge pass |     |  2. move_cursor + click + 200ms     |
|      (<=80px borders only)       |     |     -> assert ROI pixel delta       |
|   3. IconCache (16x16 cosine +   |     |  3. Double/triple-click select      |
|      dHash, polarity-normalized) |     |     -> atomic wl-copy + Ctrl+v      |
|   4. SigLIP 2 (grayscale stretch |     |     (save/restore clipboard)        |
|      + bg<128 invert)            |     |  4. RapidOCR ROI readback verify    |
|   5. Chiral-pair tie-breaker     |     |     -> abort as focus_mismatch      |
|      (Undo/Redo, Left/Right)     |     +------------------+------------------+
|   6. compute_observe_warning()   |                        |
+------------------+---------------+                        v
                   |                     +-------------------------------------+
                   v                     |  Positioning & Input Boundary       |
+----------------------------------+     |  - Position: compositor.move_cursor |
|   Visual Fallback (som_render)   |     |    (exact 1:1 logical pixels)       |
|   - Opt-in only (--image/--som)  |     |  - Click/drag/scroll: ydotoold      |
|   - Privacy blackout pass first  |     |    button/key events only           |
|   - <=1280x720 WebP(q=90)/PNG    |     +-------------------------------------+
|   - Thin 1px boxes + offset IDs  |
|     leaving canvas unobstructed  |
+----------------------------------+
```

### Component 1: Opt-In Visual Fallback & Warning (`som_render.py`, `observe_cli.py`, `observe_ops.py`)

*   **Default stays text-only:** `oa observe` continues emitting compact TOON rows plus optional `--ascii`. No image is saved or linked unless `--image`, `--som`, or `--crop` is passed.
*   **Low-confidence warning line:** `compute_observe_warning(elements, img_size)` scans the parsed frame and emits a single optional `warning:` field when either (a) unlabeled or tilde-prefixed (`~`) icon count crosses a threshold (`>= 2` icons or `>= 25%` of detected icons), or (b) the largest element-free rectangle covers `>= 60%` of the window (canvas-like app). Example:
    `warning: "4 unlabeled/low_conf icons, blank_area=71% -> retry with oa observe --som or --crop <cell>"`
*   **Privacy masking before disk write:** Before saving `--image` or `--som`, apply a fast local blackout pass using existing `rules.toml` privacy app checks (refusing full capture on blocked apps unless explicitly allowed) and masking detected password-input clusters / lock-icon rows.
*   **Rendering rules:**
    *   `--image`: resize preserving aspect ratio to max `1280x720` and save as PNG (lossless text) or WebP (`q=90`, default WebP or PNG configurable; `read_file` accepts both).
    *   `--som`: same `<= 1280x720` cap, draw thin `1 px` high-contrast bounding boxes and small offset micro-tags with element IDs (`1..N`) strictly for detected elements, avoiding opaque fills so canvas interiors stay visible.
    *   `--crop` / `--crop-only`: stays raw native `1:1` resolution for inspecting small color swatches, hex inputs, and misclassified icons.
*   **Artifact lifecycle:** Save fallback images under `$XDG_CACHE_HOME/omarchy-automation/frames/` with a short rolling cap (e.g., last 10 files) to avoid unbounded disk growth.

### Component 2: Focus-Guarded Text Entry (`focus_guard.py`, `act_cli.py`, `input_exec.py`)

*   **Why no cursor-shape query:** Hyprland does not expose a reliable synchronous IPC query for client-set `wp_cursor_shape_v1` shapes across Chrome and XWayland. Focus verification relies on local pixel change plus OCR readback instead.
*   **4-stage guarded sequence** (triggered by `--guard`, or when replacing text in web/canvas targets; bypassed by `--raw`):
    1.  **Pre-click ROI snapshot:** Capture a `120x40` logical crop centered on `target_xy` (clipped to window bounds) before moving/clicking.
    2.  **Click + focus delta gate:** Move via `compositor.move_cursor`, click, wait `200 ms` (covers Chrome/CSS focus transitions), re-capture the ROI, and compute mean absolute pixel difference (ignoring the blinking cursor center if needed) plus edge/border ring change. If delta falls below threshold, abort with `status: focus_mismatch` before sending any key or clipboard event.
    3.  **Scoped selection + atomic paste:** Select existing field contents via **triple-click** (or **double-click** for single numeric/hex tokens via `--select word`), never `Ctrl+a`. Save the current Wayland clipboard, write text via `wl-copy`, send `Ctrl+v`, wait briefly (`80 ms`), and restore the saved clipboard in a `finally` block. Atomic paste prevents single-letter canvas hotkeys (`s`, `c`, `p`, `t`, `BackSpace`) from firing even if focus unexpectedly drops.
    4.  **Post-paste OCR readback:** Re-capture the `120x40` ROI and run RapidOCR (`text_rec` on the cropped box, or detector+rec if multi-token). Compare normalized text against expected input. If mismatched, return `status: focus_mismatch` along with `expected` and `observed_text` fields instead of pressing `Return` or reporting `ok`.
*   **Optional `--submit`:** Only press `Return` after Stage 4 confirms readback match.

### Component 3: Exact `1:1` Logical Positioning & Scale Reporting (`compositor.py`, `ydotool_socket.py`, `observe_ops.py`)

*   **Single positioning contract:** All absolute cursor positioning in `oa` uses `HyprlandCompositor.move_cursor(x, y)` (`hl.dsp.cursor.move`). `YdotooldClient` is used exclusively for button down/up, scroll, and key events.
*   **Guard `YdotooldClient.move_abs`:** Mark `YdotooldClient.move_abs()` as uncalibrated/non-Hyprland fallback in docstrings and emit a clear warning (or disallow silent fallback when `HYPRLAND_INSTANCE_SIGNATURE` is set) so scripts cannot accidentally trigger Hyprland's `~2×` `EV_REL` pointer acceleration.
*   **Expose live monitor geometry:** Return `scale` and `logical_size: [w, h]` in `oa observe` (top-level metadata, plus `window` dict) so agents always know whether `eDP-1` is currently `scale: 1` (`1920x1080`) or `scale: 1.25` (`1536x864`). `compositor.py` already queries `j/monitors` and converts via `image_px_to_logical()` using exact `img_size` ratios—keep that path single-source.

### Component 4: Highlight-Invariant Icons, Chirality Check & Toolbar Edge Pass (`icon_classifier.py`, `dirty_crops.py`)

*   **Grayscale contrast & dark-only inversion (`icon_classifier.py`):** Update `preprocess_icon_crop()` to match the polarity discipline already in `icon_cache.py`:
    1.  Convert crop to grayscale (`L`), compute border median luminance (`bg`).
    2.  Invert (`255 - gray`) **only** when `bg < 128` (dark-mode / dark-selected buttons). Do **not** invert bright saturated highlights (such as Sketchpad's `#f4ea57` yellow active button, which already contains a dark glyph on a high-luminance background).
    3.  Apply robust percentile min-max contrast stretch (`p2..p98` → `0..255`) so low-contrast icons pop cleanly, then replicate to 3-channel RGB for SigLIP 2 input.
    *   *Important nuance:* Validate this change against the existing GenOffice 16-icon benchmark before merging; if raw RGB performs better on multi-color icons (e.g., colored file badges), apply grayscale normalization only when border saturation exceeds a threshold or crop chroma variance is low (monochrome/highlighted toolbar icons).
*   **Deterministic chiral-pair tie-breaker (`icon_classifier.py`):** Define a small table of known mirror-symmetric icon pairs (`Undo`/`Redo`, `Back`/`Forward`, `Rotate left`/`Rotate right`, `Indent`/`Outdent`, `Align left`/`Align right`). When SigLIP 2's top-2 candidates belong to the same chiral pair (within a narrow margin), compare the normalized crop's horizontal center-of-mass / left-vs-right Sobel gradient asymmetry (and optional mirrored template match against cached icon vectors) to assign direction deterministically in `< 1 ms`.
*   **Perimeter toolbar edge pass (`dirty_crops.py` / `perception.py`):** On full-frame parses, run a lightweight adaptive-threshold + contour pass strictly across the four perimeter bands (`<= 80 px` from each window edge, where vertical/horizontal toolbars live). Filter candidate boxes by `is_icon_sized_box()` (`12–84 px`, aspect `0.45–2.2`), suppress any box overlapping existing OCR or YOLOv9-E boxes (`IoU >= 0.3`), and merge survivors into the icon queue. This recovers dark-canvas icons (`+` New, Open, Save) dropped by YOLOv9-E without scanning the full canvas.
*   **Cold-latency diagnosis before TTL change:** Add phase timing breakdown (`det_ms`, `ocr_ms`, `edge_ms`, `cls_load_ms`, `cls_infer_ms`) to `observe` debug/JSON timing so we verify whether `1144–2427 ms` is OpenVINO model reload after `idle_ttl_sec=90` before altering the TTL or adding extra batch buckets (since `CACHE_DIR` and static `batch_size=8` already exist).

--------------------------------------------------------------------------------

## Alternatives Considered

### Alternative A: Auto-attach screenshots on every `oa observe` call

*   **Pros**: Eliminates a second CLI round-trip when the controlling model needs visual context immediately.
*   **Cons**: Sends `~1,200–2,700` extra image tokens per turn even on simple terminal or text-form workflows, degrades multi-turn context efficiency, and expands privacy exposure on disk.
*   **Reason for Rejection**: Rejected by author: violates AXI low-token defaults. An explicit `--image` / `--som` flag paired with a one-line `warning:` field lets the agent spend image tokens only when perception confidence drops or a large unlabeled canvas appears.

### Alternative B: Raw screenshots only (no Set-of-Mark `--som` mode)

*   **Pros**: Simplest implementation; zero overlay drawing logic; works well for specialized GUI-grounding models (such as UI-TARS) that predict pixel coordinates directly.
*   **Cons**: General-purpose multimodal models still make pixel-regression errors on dense toolbars and lose the direct mapping between visual icons and `oa` target IDs (`click 48`).
*   **Reason for Rejection**: Offering both `--som` (thin `1 px` non-occluding boxes + offset IDs) and `--image` / native `--crop` covers both discrete ID grounding and raw visual inspection (color swatches, canvas pixels, tiny inputs).

### Alternative C: AT-SPI accessibility tree or Chrome DevTools Protocol (`--remote-debugging-port`) for focus verification

*   **Pros**: Exposes exact DOM `<input>` focus, element names, and values directly without screenshots or OCR.
*   **Cons**: Violates the project's non-AT-SPI constraint (`~/.agents/AGENTS.md`); CDP requires launching browsers with remote debugging enabled and breaks on non-Chromium native apps, Wayland overlays, and arbitrary desktop windows.
*   **Reason for Rejection**: Rejected by author: `oa` stays strictly non-AT-SPI and compositor-generic for input verification. The 4-stage pixel-delta + triple-click + clipboard-paste + RapidOCR ROI readback guard works uniformly across web canvases and native apps without browser launch flags.

### Alternative D: Query Hyprland cursor shape (`wp_cursor_shape_v1`) to detect I-beam text inputs

*   **Pros**: Would confirm a text field before clicking when an app sets an I-beam cursor.
*   **Cons**: Hyprland does not expose a reliable synchronous IPC query for client-set Wayland cursor shapes across Chrome and XWayland windows.
*   **Reason for Rejection**: Too brittle across app toolkits; replaced by pre/post-click `120x40` ROI pixel-delta checking and post-paste RapidOCR readback.

### Alternative E: Replace `HyprlandCompositor.move_cursor` with `wlr-virtual-pointer-unstable-v1` or flat-accel `ydotoold` `EV_REL`

*   **Pros**: `wlr-virtual-pointer-unstable-v1` is compositor-agnostic across wlroots compositors; flat-accel `EV_REL` keeps everything on `ydotoold`.
*   **Cons**: `wlr-virtual-pointer` requires a new native Wayland client helper plus manual multi-monitor bounding-box math. `EV_REL` still drifts from integer rounding and dynamic monitor scale changes (`1.0` vs `1.25`), and requires users to mutate `hyprland.conf` pointer accel profiles.
*   **Reason for Rejection**: Rejected for scope and maintenance cost: `HyprlandCompositor.move_cursor` (`hl.dsp.cursor.move`) already provides exact `1:1` logical positioning with zero extra daemons or user config edits.

### Alternative F: Replace SigLIP 2 Base FP16 with a larger vision model or OCR-only pipeline

*   **Pros**: A larger VLM or fine-tuned icon classifier might improve zero-shot accuracy on unusual web icons.
*   **Cons**: Exceeds the `16 GB` Intel Iris Xe memory/latency envelope (earlier `MobileCLIP2-S0` and `vision_model_int8.onnx` benchmarks were already rejected in [docs/benchmarks.md](../benchmarks.md)), while OCR-only drops unlabeled toolbar icons completely.
*   **Reason for Rejection**: Grayscale contrast normalization, dark-only polarity inversion, chiral-pair tie-breaking, and an `80 px` perimeter edge pass target the exact failure modes observed on Sketchpad at `< 5 ms` incremental cost.

--------------------------------------------------------------------------------

## Non-Functional Requirements

*   **Security & Privacy**: `--image` and `--som` refuse or redact windows blocked by `~/.config/omarchy-automation/rules.toml` privacy rules and black out detected password-field patterns before saving files. Clipboard contents saved during `focus_guard` paste are always restored in a `finally` block (matching existing `_paste_text` behavior).
*   **Performance & Latency**:
    *   Default `oa observe` adds `< 10 ms` overhead (perimeter edge pass runs only on full-frame parses, `compute_observe_warning()` is pure in-memory geometry math).
    *   `focus_guard` adds `~230–320 ms` per guarded text entry (`200 ms` settle + two tiny `120x40` captures + one RapidOCR crop readback).
    *   `--image` / `--som` downscale to `<= 1280x720` (`~1,229` tokens on frontier VLMs vs `~2,700` at `1920x1080`).
    *   Chiral-pair tie-breaker runs in `< 1 ms` per ambiguous icon pair.
*   **Memory & Storage**: Rolling frame cache capped at the last `10` generated images (`$XDG_CACHE_HOME/omarchy-automation/frames/`). No extra ML weights downloaded; `OMARCHY_AUTOMATION_ICON_CLS=off` keeps unit tests fully isolated.
*   **Backward Compatibility**: Existing `oa observe` flags and default TOON fields stay unchanged; new fields (`warning`, `image_path`, `som_path`, `scale`, `logical_size`) are additive.

--------------------------------------------------------------------------------

## Detailed Implementation Plan

All new logic lands in three small helper modules (`< 200` lines each) so existing larger files (`scripts/daemon.py`, `scripts/perception.py`, `scripts/input_exec.py`) receive only minimal wiring edits. No implementation code is included here; only public interfaces, behavior contracts, and test scope.

### Recommended Delivery Slices

1.  **Slice 1 — Visual Fallback & Warning (`som_render.py` + `observe` CLI/ops):** Ship `--image`, `--som`, `warning:`, privacy masking, rolling frame cache, and live `scale`/`logical_size` metadata.
2.  **Slice 2 — Focus-Guarded Text Entry (`focus_guard.py` + `act type`):** Ship `--guard`, `--select {word,all}`, `--submit`, ROI pixel-delta verification, atomic clipboard paste, and RapidOCR ROI readback (`status: focus_mismatch`).
3.  **Slice 3 — Positioning Guard & Icon Invariance (`toolbar_edges.py` + `icon_classifier.py` + `ydotool_socket.py`):** Ship `YdotooldClient.move_abs` warning/guard, grayscale contrast normalization with dark-only inversion, `< 1 ms` chiral-pair tie-breaker, `80 px` perimeter toolbar edge pass, and phase timing breakdown (`cls_load_ms` vs `cls_infer_ms`).
4.  **Slice 4 — Docs & Live Verification (`SKILL.md`, `README.md`, live Sketchpad re-run):** Sync skill/docs and re-test against Chrome Sketchpad on workspace 1.

### Target Files to Create/Modify

#### 1. `scripts/som_render.py` (Create)

*   **Type / Scope**: New Python module (`~160` lines), zero external deps beyond Pillow/NumPy/OpenCV already installed.
*   **Proposed Changes**:
    *   `default_frames_dir() -> Path`: returns `$XDG_CACHE_HOME/omarchy-automation/frames` (mode `0o700`).
    *   `prune_frames_dir(frames_dir: Path, keep: int = 10) -> None`: deletes oldest PNG/WebP files beyond `keep`.
    *   `mask_sensitive_regions(image: Image.Image, elements: list[DetectedElement], *, password_boxes: list[tuple[int, int, int, int]] | None = None) -> Image.Image`: paints opaque blackout rectangles over detected password-field/bullet-cluster regions and any caller-supplied boxes before saving.
    *   `downscale_image(image: Image.Image, max_w: int = 1280, max_h: int = 720) -> tuple[Image.Image, float]`: aspect-preserving Lanczos resize; returns `(resized, scale_factor)`.
    *   `render_som_image(image: Image.Image, elements: list[DetectedElement], *, max_w: int = 1280, max_h: int = 720, password_boxes: list[tuple[int, int, int, int]] | None = None) -> Image.Image`: masks sensitive regions, downscales, draws `1 px` high-contrast boxes and small offset micro-ID tags (`1..N`) without opaque fills so canvas interiors remain visible.
    *   `save_fallback_frame(image: Image.Image, *, frame_id: str, kind: str, fmt: str = "webp", quality: int = 90) -> Path`: writes `<frame_id>_<kind>.<ext>`, calls `prune_frames_dir(..., keep=10)`, returns path.
    *   `compute_observe_warning(elements: list[DetectedElement], img_size: tuple[int, int]) -> str | None`: computes unlabeled/tilde-prefixed (`~`) icon count and largest element-free grid coverage; emits a one-line warning string when `(unlabeled_or_low_conf >= 2 or ratio >= 0.25)` or `blank_area >= 0.60`, otherwise `None`.
*   **Rationale**: Keeps image rendering, privacy redaction, rolling cache cleanup, and low-confidence hinting isolated from `perception.py` and `grounding_layout.py`.

#### 2. `scripts/toolbar_edges.py` (Create)

*   **Type / Scope**: New Python module (`~130` lines), OpenCV/NumPy perimeter edge detector.
*   **Proposed Changes**:
    *   `detect_perimeter_icon_boxes(image: Image.Image, *, existing_boxes: list[tuple[int, int, int, int]], band_px: int = 80, iou_thresh: float = 0.3) -> list[tuple[int, int, int, int]]`: runs adaptive threshold + external contour extraction strictly on the four perimeter strips (`top`, `bottom`, `left`, `right`, width/height `<= band_px`). Filters contours through `dirty_crops.is_icon_sized_box()`, merges nearby fragmented strokes of a single glyph (small dilation kernel), drops boxes overlapping `existing_boxes` at `IoU >= iou_thresh`, and returns surviving `(x1, y1, x2, y2)` boxes.
*   **Rationale**: Recovers dark-canvas toolbar icons (`+` New, Open, Save) dropped by YOLOv9-E without scanning the center canvas or bloating `dirty_crops.py` (`354` lines).

#### 3. `scripts/focus_guard.py` (Create)

*   **Type / Scope**: New Python module (`~170` lines), self-contained 4-stage focus guard for `oa act type`.
*   **Proposed Changes**:
    *   `DEFAULT_ROI_SIZE = (120, 40)`, `DEFAULT_SETTLE_MS = 200`, `DEFAULT_DELTA_THRESH = 2.0`.
    *   Schema `FocusGuardResult`: `{status: "ok" | "focus_mismatch", stage: "pre_click" | "focus_delta" | "readback", expected: str, observed_text: str, roi_delta: float}`.
    *   `capture_roi(compositor, win, center_xy, size=DEFAULT_ROI_SIZE) -> np.ndarray`: captures a logical ROI clipped to window bounds (reusing `capture_window_rgb` / `grim`).
    *   `compute_roi_delta(before: np.ndarray, after: np.ndarray) -> float`: mean absolute luminance delta across the ROI plus border-ring highlight check.
    *   `normalize_readback(text: str) -> str`: strips whitespace and compares case-insensitively for hex codes (`#rrggbb`) and numeric values (tolerating trailing units like `px`).
    *   `run_guarded_type(...) -> FocusGuardResult`: orchestrates (1) pre-click ROI snapshot, (2) `move_cursor` + click + settle sleep + pixel-delta check (aborting as `focus_mismatch` before any keyboard/clipboard event), (3) double-click (`select="word"`) or triple-click (`select="all"`) followed by atomic `wl-copy` + `Ctrl+v` paste with clipboard save/restore, (4) post-paste ROI capture + RapidOCR crop recognition (aborting before optional `Return` submit if mismatch).
*   **Rationale**: Isolates web-canvas focus verification from `input_exec.py` (`516` lines) and guarantees zero leaked `Ctrl+a` or single-letter hotkeys on focus drop.

#### 4. `scripts/observe_cli.py` (Modify)

*   **Type / Scope**: CLI flag definitions and response shaping (`99` lines currently).
*   **Proposed Changes**:
    *   Add `--image` (`action="store_true"`), `--som` (`action="store_true"`), and `--img-format` (`choices=["webp", "png"]`, default `"webp"`).
    *   Forward flags in `obs_p` to daemon/inline handler.
    *   Pass through additive output keys: `image_path`, `som_path`, `warning`, `scale`, `logical_size`, and `timings` (when present).
    *   When `warning` is present, append a concise help hint pointing to `oa observe --som` or `oa observe --crop <cell>`.
*   **Rationale**: Exposes opt-in visual fallback and live monitor scale cleanly at the CLI surface without changing default TOON output.

#### 5. `scripts/observe_ops.py` (Modify)

*   **Type / Scope**: Observe response builder (`162` lines currently).
*   **Proposed Changes**:
    *   In `build_observe_response()`, add `scale: win.scale`, `logical_size: [win.w, win.h]`, optional `warning` from `compute_observe_warning()`, and optional `image_path`, `som_path`, and `timings` from `ParseResult`.
*   **Rationale**: Makes live monitor scale and low-confidence hints part of every observe payload across daemon and `--no-daemon` paths.

#### 6. `scripts/perception.py` (Modify)

*   **Type / Scope**: Minimal wiring in `ParseResult` and `PerceptionEngine.parse()` (`569` lines currently).
*   **Proposed Changes**:
    *   Add optional fields to `ParseResult`: `warning: str | None = None`, `image_path: str | None = None`, `som_path: str | None = None`, `timings: dict[str, float] | None = None`.
    *   On full-frame parses, call `detect_perimeter_icon_boxes()` from `toolbar_edges.py` and merge surviving boxes before `IconCache` / SigLIP 2 classification.
    *   Record phase timings (`det_ms`, `ocr_ms`, `edge_ms`, `cls_load_ms`, `cls_infer_ms`).
    *   Keep `--image` / `--som` rendering outside `PerceptionEngine.parse()` (or triggered by caller in `daemon.py` after privacy checks) so `PerceptionEngine` remains pure pixel-to-elements logic.
*   **Rationale**: Minimal surgical touch to `perception.py` while adding perimeter icon recovery and cold-latency diagnostics.

#### 7. `scripts/daemon.py` (Modify)

*   **Type / Scope**: Minimal request routing in `observe` and `act` handlers (`661` lines currently).
*   **Proposed Changes**:
    *   In `observe`: if `params.get("image")` or `params.get("som")` is true, check `rules.toml` privacy rules via existing safety policy (refusing capture on blocked apps with an explicit error), call `som_render.save_fallback_frame()` / `render_som_image()`, and attach `image_path` / `som_path`.
    *   In `act`: for `action == "type"` when `params.get("guard")` is true (and not `params.get("raw")`), delegate execution to `focus_guard.run_guarded_type()` using the daemon's `compositor`, `executor`, `perception` OCR backend, and `win`. Return `status: focus_mismatch` (plus `stage`, `expected`, `observed_text`, `roi_delta`) on failure.
*   **Rationale**: Enforces privacy rules before any image hits disk and routes guarded typing cleanly through existing `evaluate_gate()` + focus-drift checks.

#### 8. `scripts/icon_classifier.py` (Modify)

*   **Type / Scope**: Preprocessing and chirality post-check (`270` lines currently).
*   **Proposed Changes**:
    *   In `preprocess_icon_crop()`: add optional `normalize_polarity: bool = True` mode that converts monochrome or high-border-saturation crops (e.g., yellow active highlights) to grayscale, inverts **only** when border median luminance `< 128`, applies `p2..p98` percentile contrast stretch, and expands back to 3-channel RGB. Preserve raw RGB bypass when chroma variance indicates a multi-color non-UI-highlight icon (verified against the GenOffice 16-icon benchmark before merging).
    *   Add `_CHIRAL_PAIRS: tuple[tuple[str, str], ...]` (`Undo`/`Redo`, `Back`/`Forward`, `Rotate left`/`Rotate right`, `Indent`/`Outdent`, `Align left`/`Align right`) and `resolve_chiral_pair(crop_gray, top1_label, top2_label, *, cached_vecs=None) -> str | None`: checks horizontal center-of-mass / Sobel X-gradient asymmetry when top-2 labels form a chiral pair within a narrow cosine margin.
    *   Track `last_load_ms` and `last_infer_ms` attributes on `SiglipIconClassifier` so `perception.py` can report `cls_load_ms` vs `cls_infer_ms`.
*   **Rationale**: Directly addresses yellow-highlight label flips (`Paint bucket` → `Flag report`) and `Undo`/`Redo` chirality flips without swapping models or adding extra runtime dependencies.

#### 9. `scripts/act_cli.py` (Modify)

*   **Type / Scope**: CLI flags on `act type` (`140` lines currently).
*   **Proposed Changes**:
    *   Add `--guard` (`action="store_true"`, enable 4-stage focus guard), `--select` (`choices=["all", "word"]`, default `"all"` → triple-click vs double-click), and `--submit` (`action="store_true"`, press `Return` only after OCR readback matches).
    *   Reject incompatible combinations (`--guard` + `--raw`) with exit code `2`.
    *   Forward flags in `params`.
*   **Rationale**: Keeps default `oa act type` backward-compatible while giving web-canvas workflows an explicit deterministic safety path.

#### 10. `scripts/ydotool_socket.py` (Modify)

*   **Type / Scope**: Docstring and Hyprland guard (`154` lines currently).
*   **Proposed Changes**:
    *   Document `move_abs()` as uncalibrated relative `EV_REL` fallback (subject to compositor pointer acceleration).
    *   Add an optional `allow_uncalibrated: bool = False` keyword argument or emit a one-time `warnings.warn(...)` when `HYPRLAND_INSTANCE_SIGNATURE` is set, pointing callers to `HyprlandCompositor.move_cursor`.
*   **Rationale**: Prevents future scripts and tests from silently inheriting Hyprland's `~2×` `EV_REL` acceleration multiplier.

#### 11. `scripts/input_exec.py` (Modify)

*   **Type / Scope**: Minimal helper exposure (`516` lines currently).
*   **Proposed Changes**:
    *   Expose a small reusable helper `click_multi(x, y, count, env)` (double/triple click via `self._move_abs` + `self._click_btn`) and reuse existing `self._paste_text()` so `focus_guard.py` does not duplicate clipboard save/restore or `wl-copy` logic.
*   **Rationale**: Keeps clipboard handling single-source inside `InputExecutor`.

#### 12. `SKILL.md` and `README.md` (Modify)

*   **Type / Scope**: Agent skill and user docs.
*   **Proposed Changes**:
    *   Document `oa observe --image` / `--som` / `--img-format`, the `warning:` hint pattern, `oa act type --guard --select word --submit`, and the `move_cursor`-only positioning rule.
    *   Run `oa setup --check` to confirm `skill_in_sync: true`.
*   **Rationale**: Ensures agents know when to request `--som` or `--crop` and when to pass `--guard` on canvas apps.

#### 13. Test Files (Create & Modify)

*   **`tests/test_som_render.py` (Create)**: test `downscale_image()` cap (`<= 1280x720`), `render_som_image()` non-opaque outlines & ID tags, `mask_sensitive_regions()` blackout, `prune_frames_dir(keep=10)`, and `compute_observe_warning()` thresholds (text-only returns `None`, dark canvas / low-conf icons emit warning).
*   **`tests/test_toolbar_edges.py` (Create)**: test synthetic dark canvas with `24x24` perimeter icons recovered, center-canvas noise ignored (`> 80 px` from edge), and `IoU >= 0.3` deduplication against existing boxes.
*   **`tests/test_focus_guard.py` (Create)**: mock compositor/executor/OCR to verify (a) zero-delta ROI aborts at `stage="focus_delta"` with zero paste/key events, (b) positive delta triggers triple-click/double-click + clipboard paste + restore, (c) mismatched OCR readback returns `status="focus_mismatch"` without pressing `Return`, (d) matching readback with `--submit` presses `Return`.
*   **`tests/test_icon_classifier.py` (Modify)**: test dark-only inversion (yellow highlight stays dark-on-light and stretches contrast; dark background inverts to dark-on-light), `resolve_chiral_pair()` distinguishes left-pointing `Undo` from right-pointing `Redo`, and `last_load_ms` / `last_infer_ms` tracking.
*   **`tests/test_cli.py` (Modify)**: test `--image`, `--som`, `--img-format`, `--guard`, `--select`, `--submit`, and `--guard --raw` usage error (`exit 2`).
*   **`tests/test_daemon_ipc.py` (Modify)**: test privacy refusal when `--image` / `--som` targets a blocked app, and `focus_mismatch` response passthrough.

### Verification Plan

*   **Static Analysis & Linting**: `uv run ruff check scripts/ tests/`
*   **Unit Tests**: `uv run pytest -q` (must keep `OMARCHY_AUTOMATION_ICON_CLS=off` test isolation and pass all existing `160+` tests plus new suites)
*   **Skill Sync Check**: `oa setup --check` (`skill_in_sync: true`)
*   **Benchmark Regression Check**: Re-run existing GenOffice 16-icon classification benchmark comparing raw vs grayscale-contrast-normalized preprocessing and record `det_ms`, `ocr_ms`, `edge_ms`, `cls_load_ms`, and `cls_infer_ms` before tuning TTL.
*   **Live E2E Verification (Chrome Sketchpad on WS1)**:
    1.  Run `oa observe --ascii` on blank dark Sketchpad and verify `warning:` fires, `scale` matches `hyprctl monitors -j`, and `+` / Open / Save icons appear in elements.
    2.  Run `oa observe --som` and `oa observe --image`, visually confirm `<= 1280x720`, non-occluded canvas, readable micro-IDs, and rolling cache cap.
    3.  Verify `Undo` / `Redo` labels are distinct and active yellow `Paint bucket fill` does not flip to `Flag report`.
    4.  Run `oa act type --xy 380,342 --text "#3b82f6" --guard --select word --submit` on Sketchpad's hex color input and confirm exact color swatch update with zero leaked canvas hotkeys; repeat against an empty canvas coordinate and confirm clean `status: focus_mismatch` abort with zero Stars/Clipart/deletions.

--------------------------------------------------------------------------------

<!-- Provenance: Indicates initial structural drafting via EGM. -->

*Drafted with EGM*
