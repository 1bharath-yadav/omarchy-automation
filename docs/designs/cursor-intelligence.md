# Cursor Intelligence: Single-Stroke Handwriting, Math, and Clean Wayscriber Overlay

*   **Author:** 1bharath-yadav
*   **Status:** Proposed
*   **Date:** 2026-12-22

--------------------------------------------------------------------------------

## Overview

`omarchy-automation annotate` already executes human-paced SVG paths, Bézier curves, polygons, primitives, typed text, clipboard-preserving image pastes, and atomic `Ctrl+Z` rollback on top of `wayscriber 0.9.32` (`scripts/annotate_geom.py`, `scripts/annotate_wayscriber.py`). However, it cannot physically write legible text or math equations with cursor pen strokes, it lacks pen-down/pen-up settle timing in `_stream_stroke()`, and no clean-overlay `~/.config/wayscriber/config.toml` is tracked or installed.

This design adds deterministic cursor handwriting (`op: "handwrite"`), single-stroke math layout (`op: "math"`), endpoint settle timing and curvature-adaptive Bézier flattening, and an optional clean-overlay Wayscriber configuration wired into `./install.sh` and `docs/INSTALL.md`. All planning and semantics remain with the LLM; all glyph geometry, layout, and pointer trajectories are computed in pure Python on CPU with zero PyTorch or ONNX runtime overhead.

## The Problem

1.  **Typed text is not handwriting:** Wayscriber's `text` and `sticky` ops open an editor and type characters via `wtype`. Agents cannot write directly inside freehand canvases, annotate with pen strokes, or draw legible formulas stroke-by-stroke.
2.  **Asking the LLM for raw stroke coordinates fails:** Generating dozens of pointer coordinates per letter wastes output tokens, introduces shape errors, and produces uneven spacing and alignment.
3.  **Endpoint clipping and dropped dots:** In `scripts/annotate_wayscriber.py`, `_stream_stroke()` moves to the start point, waits `12 ms`, emits `0x40` (pen-down), immediately starts moving, and emits `0x80` (pen-up) with zero settle delay after the final coordinate. Under Wayland coalescing and Wayscriber's stroke filtering, short strokes (dots on `i`, `j`, `.`) and stroke starts/ends risk clipping or disappearing.
4.  **Wayscriber default UI clutter and smoothing lag:** No `~/.config/wayscriber/config.toml` exists on disk. Wayscriber defaults show onboarding hints, status bars, toolbars, and non-zero `pen_smoothing`, which lags behind fast `ydotool` trajectories and rounds sharp letter vertices (`V`, `M`, `E`, `4`). Moreover, Wayscriber persists interactive UI toggles into `~/.local/share/wayscriber/runtime-ui.toml`, which can silently override `config.toml`.
5.  **Multi-stroke undo mismatch:** A single handwritten word or equation emits multiple `mouse_down -> mouse_up` strokes. Without returning and tracking stroke counts per high-level op, undoing one handwritten phrase requires guessing how many `Ctrl+Z` chords to send.

## Goals

*   **Declarative handwriting (`op: "handwrite"`):** Convert text strings, anchor bounding boxes, style presets (`tech`, `neat`, `script`), alignment (`left`, `center`, `right`), and speed presets (`fast`, `normal`, `slow`) into single-line stroke trajectories with automatic word wrapping and uniform box fitting.
*   **Single-stroke math (`op: "math"`):** Lay out common LaTeX subsets (`^`, `_`, `\frac`, `\sqrt`, `\sum`, `\int`, `\lim`, basic matrices/brackets, Greek letters, and operators) as open single-line pen strokes rather than hollow outline glyphs.
*   **Clean stroke execution physics:** Add configurable post-`0x40` pen-down and pre-`0x80` pen-up settle delays in `_stream_stroke()`, curvature-adaptive De Casteljau cubic/quadratic Bézier flattening (`ε ≈ 0.35 px`), and preset-controlled natural variation (zero jitter in `tech`; low-frequency baseline drift, slight slant, and `±3%` scale variance in `neat`/`script`).
*   **Zero heavy runtime dependencies:** Use pure Python standard library (`xml.etree.ElementTree`, `math`) plus bundled open-source single-line SVG fonts (and optional `Hershey-Fonts` 2.1.0, pure Python, 0 dependencies, ~63 KB) — no PyTorch, TensorFlow, `cairosvg`, or `svgpathtools` required at runtime.
*   **Clean-overlay Wayscriber configuration:** Provide a verified `wayscriber/config.toml` (only valid `wayscriber 0.9.32` keys under `[ui]`, `[ui.toolbar]`, `[drawing]`, `[presenter_mode]`, `[performance]`) installed via `./install.sh` and documented in `docs/INSTALL.md`, without modifying existing user configs silently.
*   **Accurate abort and undo accounting:** Keep natural writing order inside words (no TSP reordering of glyph strokes), support `Esc`×2 mid-phrase abort with atomic rollback of all strokes emitted so far, and return per-op `stroke_count` alongside `committed_undos`.

## Non-Goals

*   **Neural handwriting synthesis (RNN/MDN/diffusion):** Rejected due to heavy dependencies, ~80-character drift limits, lack of math/symbol coverage, and poor legibility at overlay sizes.
*   **Browser-based glyph collection or custom font editor:** Out of scope; users can drop custom single-line `.svg` fonts into a config directory later if desired.
*   **Arbitrary full-LaTeX typesetting engine:** Do not target exotic TikZ, multi-page AMS environments, or full TeX macro expansion. Unsupported commands should degrade visibly or return an explicit `unsupported_latex` error instead of guessing hollow outlines.
*   **TSP stroke reordering inside words:** Reordering letter strokes minimizes pen-up travel at the cost of unnatural backward cursor jumps during live screen recording.
*   **Pressure sensitivity simulation:** `ydotool` emits pointer events without tablet pressure axes; varying stroke width via Wayland tablet emulation is out of scope.
*   **Auto-overwriting existing user `~/.config/wayscriber/config.toml`:** `install.sh` must back up or skip when a user-modified file already exists.
*   **Replacing Wayscriber's existing `text` / `sticky` ops:** Typed text remains the right tool for dense labels and crisp UI callouts; `handwrite` and `math` are additive ops.

## Open Questions

*   **Question 1 (Resolved by author — Option B):** `op: "math"` uses `matplotlib.mathtext` strictly as a lazy-imported layout oracle (~120 ms cold import on first math op, 0 ms impact on normal `oa` calls) to extract `(char, x, y, scale)` glyph placements and rule rectangles, then renders every glyph with our single-line SVG/Hershey stroke table and every bar/overbar/bracket rule as a single open stroke.
*   **Question 2 (Font bundling vs external download):** Should the 3 SIL OFL single-line SVG fonts (`ReliefSingleLineSVG-Regular.svg`, `EMSReadability.svg`, `EMSAllure.svg`) be vendored directly into `assets/fonts/` (with license files) or fetched by `install.sh`?
*   **Question 3 (Wayscriber `config.toml` exact schema on `0.9.32`):** Before writing `wayscriber/config.toml`, verify every key against `wayscriber 0.9.32` startup logs (no unknown-key warnings) and test `runtime-ui.toml` interaction plus `pen_smoothing = 0` vs `1` visually on `eDP-1` (`scale = 1.25`).
*   **Question 4 (Presenter mode activation):** Should `annotate run` leave `presenter_mode` activation strictly in `wayscriber/config.toml` (auto-enabled on launch) or toggle `Ctrl+Shift+M` only when requested? Note that `wayscriber --daemon-toggle` opens the overlay with whatever `enabled` state `presenter_mode` and `runtime-ui.toml` hold.

## Critical User Journeys (CUJs)

### CUJ 1: Neat Handwritten Explanation on Whiteboard or Transparent Overlay

*   **Given**: `wayscriber --daemon` is running with clean-overlay settings (`pen_smoothing = 0` or `1`, hidden toolbars/hints, `tool_behavior = "keep"`), and `omarchy-automation.service` is active.
*   **When**: An agent sends `{ "op": "handwrite", "text": "O(n log n) merge step", "box": [420, 180, 520, 90], "style": "neat", "speed": "fast" }` to `oa annotate run --stdin`.
*   **Then**: The text wraps and fits uniformly inside `[420, 180, 520, 90]`, writes stroke-by-stroke with smooth curves and no clipped dots or rounded corners, displays zero onboarding tips/toasts/toolbars, and returns `{ "status": "ok", "stroke_count": N, "committed_undos": N }`.

### CUJ 2: Single-Stroke Math Derivation With Mid-Run Abort Safety

*   **Given**: A whiteboard or blackboard overlay is open.
*   **When**: An agent sends `{ "op": "math", "latex": "\\int_0^\\infty e^{-x^2} dx = \\frac{\\sqrt{\\pi}}{2}", "box": [300, 220, 620, 160], "style": "tech" }`. If the user double-taps `Esc` halfway through the fraction bar, execution halts immediately.
*   **Then**: Normally, every symbol, fraction bar, and radical overbar renders as single open pen strokes (no hollow double-traced outlines). On abort, `ydotool` releases `0x80`, all completed strokes in the phrase are undone via `Ctrl+Z`, and control returns to the user.

### CUJ 3: Clean-Overlay Setup for a New User

*   **Given**: A new Arch/Omarchy user clones the repo and runs `./install.sh`.
*   **When**: `./install.sh` checks `~/.config/wayscriber/config.toml`.
*   **Then**: If absent, it installs `wayscriber/config.toml` and prints its path (documented in `docs/INSTALL.md`). If present, it preserves the user's file instead of overwriting it.

--------------------------------------------------------------------------------

## Technical Plan (Architecture)

The design extends the existing `annotate` pipeline without changing its IPC transport, safety gates, or coordinate model. The LLM emits only declarative intent (`text`/`latex`, `box`, `style`, `speed`, `align`); deterministic Python modules compile that intent into timed screen-space strokes fed into `WayscriberController._stream_stroke()`.

```text
LLM / Agent CLI
  oa annotate run --stdin   (or: oa annotate handwrite / oa annotate math)
  { op: "handwrite" | "math", text|latex, box: [x, y, w, h], style, speed, align }
        │
        ▼
┌──────────────────────────────────────────────────────────────────────┐
│ scripts/annotate_cli.py  ->  scripts/wayscriber_keymap.py            │
│ Resolve anchor box via map_points() (screen_logical | window_px |    │
│ norm). No raw coordinates required from the LLM.                     │
└───────────────────────────────┬──────────────────────────────────────┘
                                │
          ┌─────────────────────┴─────────────────────┐
          ▼                                           ▼
┌──────────────────────────────┐      ┌──────────────────────────────┐
│ scripts/annotate_handwrite.py│      │ scripts/annotate_math.py     │
│ - XML <glyph> SVG parser     │      │ - Lazy matplotlib.mathtext   │
│ - assets/fonts/*.svg (OFL)   │      │   layout oracle (no outlines)│
│   * tech:   ReliefSingleLine │      │ - Positioned glyph/rule list │
│   * neat:   EMSReadability   │      │   (nested frac, limits, tall │
│   * script: EMSAllure        │      │   delimiters, matrices)      │
│ - Optical kerning + wrap/fit │      │ - Single-line bars/overbars  │
│ - Controlled drift & slant   │      │ - Maps glyphs to font/Hershey│
└──────────────┬───────────────┘      └──────────────┬───────────────┘
               └──────────────────┬──────────────────┘
                                  ▼
┌──────────────────────────────────────────────────────────────────────┐
│ scripts/annotate_geom.py                                             │
│ - flatten_cubic_adaptive() / flatten_quad_adaptive() (De Casteljau,  │
│   flatness epsilon = 0.35 px)                                        │
│ - sample_minimum_jerk() (5th-order polynomial, 35 deg corner split)  │
└───────────────────────────────┬──────────────────────────────────────┘
                                │
                                ▼
┌──────────────────────────────────────────────────────────────────────┐
│ scripts/annotate_wayscriber.py                                       │
│ - _stream_stroke(): move -> 12 ms -> 0x40 -> 14 ms settle -> move... │
│   -> 16 ms settle -> 0x80 (zero clipped starts/ends or dropped dots) │
│ - Natural writing order per glyph/word (no TSP jump inside words)    │
│ - Returns { status, ops_executed, committed_undos, stroke_count }    │
│ - Esc x2 abort releases 0x80 and sends Ctrl+Z x committed_undos      │
└───────────────────────────────┬──────────────────────────────────────┘
                                │
                                ▼
               wayscriber 0.9.32 (wayscriber/config.toml)
               clean overlay: pen_smoothing = 1, hidden UI/hints
```

### Component Breakdown

1.  **Font Assets (`assets/fonts/`)**
    *   Three SIL Open Font License (OFL) single-line SVG fonts, parsed with stdlib `xml.etree.ElementTree` (no external parser needed):
        *   `tech`: `ReliefSingleLineSVG-Regular.svg` (from `isdat-type/Relief-SingleLine` `fonts/open_svg/`; note exact filename). **Required parser fix (upstream Issue #6):** `horiz-adv-x` is missing on all-vertical glyphs (`i`, `I`, `|`), so missing attributes MUST fall back to the parent `<font horiz-adv-x="...">` default advance width instead of `0`.
        *   `neat`: `EMSReadability.svg` (legible single-line print with safer ASCII/code punctuation coverage than script fonts).
        *   `script`: `EMSAllure.svg` (single-line cursive with natural entry/exit tails; fall back to `EMSReadability` for missing code/punctuation glyphs such as `_`, `~`, `\`, `{`, `}`, `|`).
    *   Parser requirements: handle SVG 1.1 Y-up flip (`y_screen = baseline_y - y_font * scale` using `<font-face ascent="...">`), full relative path commands (`m/l/h/v/c/s/q/t/z`), implicit repeated commands after `M`/`m`, and `Z`/`z` closed loops.
    *   A small built-in glyph fallback table (or optional `Hershey-Fonts` 2.1.0, pure Python, 0 deps, ~63 KB) covers Greek/math symbols (`greek`, `symbolic`, `mathlow`, `mathupp`) without failing a word.
    *   License attribution is stored alongside the fonts in `assets/fonts/LICENSES.md`.

2.  **Handwriting Compiler (`scripts/annotate_handwrite.py`)**
    *   Parses `<font>`, `<missing-glyph>`, `<glyph unicode="..." horiz-adv-x="..." d="...">` once and caches glyphs in memory per font file.
    *   Flips SVG font Y-axis (`y_screen = baseline_y - y_font * scale`) because SVG fonts define `y` upward.
    *   **Word wrap & uniform box fit:** Binary-searches or solves the largest `scale` so wrapped lines fit within `[w, h]` (respecting `line_height = 1.35 * cap_height` and optional `align = "left" | "center" | "right"`).
    *   **Natural variation (preset-gated):**
        *   `tech`: zero baseline drift, zero slant jitter, zero scale jitter.
        *   `neat`: subtle sinusoidal baseline wander (`A = 0.6 px`, wavelength `180 px`), `±2°` slant, `±2%` glyph scale jitter.
        *   `script`: sinusoidal baseline wander (`A = 1.0 px`, wavelength `160 px`), `+6°` forward shear with `±1°` per-word jitter, `±3%` scale jitter.
        *   High-frequency random tremor is excluded inside `handwrite` because it reads as mouse jitter rather than hand momentum.
    *   **Optical kerning:** Compresses advance width slightly only when adjacent glyph vertical ink zones do not overlap, avoiding uneven gaps like `To`, `AV`, or `te`.
    *   Outputs `list[list[tuple[float, float]]]` (ordered subpaths in logical screen coords) so `WayscriberController` executes them directly with `jitter_px = 0.0` (variation is already baked smoothly at glyph level).

3.  **Single-Stroke Math Compiler (`scripts/annotate_math.py`)**
    *   Uses `matplotlib.mathtext.MathTextParser("path")` / `get_text_width_height_descent` (or `mathtext` `Hlist`/`Vlist` box tree) strictly as a **layout oracle**, lazy-imported only when `op: "math"` runs (zero startup cost for non-math commands).
    *   Handles nested fractions, `\sum`/`\int`/`\lim` limits, tall `\left(\right)` delimiters, subscripts/superscripts, Greek letters, and matrices without re-implementing TeX box math.
    *   Converts every emitted glyph placement `(unicode_char, x, y, fontsize)` into our single-line SVG/Hershey stroke dictionary (never emitting Matplotlib's hollow outline paths).
    *   Converts horizontal/vertical rule boxes (fraction bars, `\sqrt` overbars, matrix bracket stems) into single open strokes.
    *   If `matplotlib` is not installed in the active environment, returns an explicit `missing_optional_dependency` error suggesting `uv sync --extra math` (or `pip install matplotlib`).

4.  **Direct `ydotoold` Socket, Adaptive Flattening & Settle Timing (`scripts/annotate_geom.py`, `scripts/annotate_wayscriber.py`, `scripts/input_exec.py`)**
    *   **Eliminate subprocess-per-point overhead:** Spawning `ydotool` per `110 Hz` point burns ~2–5 ms per call (30–55% of the `9.09 ms` frame budget) and adds jitter. Reuse a single persistent `AF_UNIX` connection to `$YDOTOOL_SOCKET` (when `self._move_cursor` is absent) or `hl.dsp.cursor.move` + direct socket clicks (`0x40`/`0x80`), dropping per-point overhead to `<0.05 ms`.
    *   Add `flatten_cubic_adaptive()` and `flatten_quad_adaptive()` using recursive De Casteljau subdivision stopping when `max(d1, d2) < flatness_px` (default `0.35 px`, depth cap `8`). Existing `flatten_cubic()` / `flatten_quad()` remain unchanged for backwards compatibility.
    *   In `WayscriberController._stream_stroke()`:
        *   With persistent socket / IPC (no spawn jitter): wait **`8 ms`** after `0x40` (pen-down) before first drag move, **`10 ms`** after final `move_abs` before `0x80` (pen-up), and **`16 ms`** hold for single-point dots (`i`, `j`, `.`). When falling back to `ydotool` subprocess, keep wider `14 ms` / `16 ms` / `22 ms` settles.
        *   Shaves `~1.2 s` off a 30-char phrase compared to `14+16 ms` subprocess settles.
    *   Track `stroke_count` per executed op and include it in the `run_batch()` return dict.

5.  **Atomic Abort Rollback & Clean-Overlay Wayscriber Setup (`wayscriber/config.toml` + `install.sh`)**
    *   **Fast abort rollback:** Sending 100 rapid `Ctrl+Z` chords takes ~3 s and drops strokes if coalesced. When `committed_undos > 15` and the batch started on a clean canvas (or dedicated agent page), send a single **Clear** (`<20 ms`) on `Esc`×2 abort; fall back to `Ctrl+Z × N` only when `N <= 15` (over persistent socket/wtype).
    *   Track a minimal, verified `wayscriber/config.toml` with:
        *   `[ui]`: `show_onboarding_hints = false`, `show_light_mode_toasts = false`
        *   `[ui.toolbar]`: `show_tool_preview = false`, `top_display_mode = "micro"`
        *   `[drawing]`: `pen_smoothing = 0` (avoids corner rounding on `V`, `M`, `E`, `4`, `\sqrt`; `1` max if user overrides for `script`)
        *   `[presenter_mode]`: `hide_status_bar = true`, `hide_toolbars = true`, `hide_tool_preview = true`, `toolbar_mode = "hidden"`, `close_help_overlay = true`, `tool_behavior = "keep"`, `show_toast = false`, `enable_input_hud = false`
    *   `install.sh` copies `wayscriber/config.toml` when absent, **and** prints a warning if an existing `config.toml` or `~/.local/share/wayscriber/runtime-ui.toml` exists (never silently overwriting user config or hand-editing `runtime-ui.toml`). An optional `oa annotate setup-wayscriber` helper backs up and merges `[presenter_mode]` + `pen_smoothing = 0` safely.

### Declarative Op Schema

```json
{
  "op": "handwrite",
  "text": "O(n log n) merge step",
  "box": [420, 180, 520, 90],
  "style": "neat",
  "speed": "fast",
  "align": "left"
}
```

```json
{
  "op": "math",
  "latex": "\\nabla \\cdot E = \\frac{\\rho}{\\varepsilon_0}",
  "box": [420, 290, 480, 140],
  "style": "tech",
  "speed": "normal"
}
```

CLI shortcuts mirror the existing `annotate path` / `annotate poly` pattern:
*   `oa annotate handwrite --text "..." --box X,Y,W,H [--style tech|neat|script] [--speed fast|normal|slow] [--align left|center|right] [--color <c>]`
*   `oa annotate math --latex "..." --box X,Y,W,H [--style tech|neat] [--speed fast|normal|slow] [--color <c>]`

### Known Risks & Trade-Offs

*   **Stroke-count rollback latency:** A 40-character phrase emits ~80–120 individual pen strokes. If aborted mid-phrase, sending 100 `Ctrl+Z` chords at `30 ms` each takes ~3 seconds. Mitigation: keep `handwrite` aimed at concise labels/phrases/equations (use `text` for long paragraphs), and consider adding a `max_strokes` guard (default `400`).
*   **`runtime-ui.toml` override:** If the user previously toggled toolbars interactively in Wayscriber, `~/.local/share/wayscriber/runtime-ui.toml` can override `config.toml`. Mitigation: document the reset command in `docs/INSTALL.md` (`rm ~/.local/share/wayscriber/runtime-ui.toml`).
*   **Shape Pen accidental activation:** If Wayscriber is left in Shape Pen instead of standard freehand Pen, short curved letters can auto-snap into circles/lines. Mitigation: `annotate_wayscriber.py` already tracks `active_tool` and selects standard `pen` before freehand strokes.

--------------------------------------------------------------------------------

## Alternatives Considered

### Alternative A: Neural Handwriting Synthesis (`pywritesmooth` / Alex Graves MDN-LSTM / ONNX)

*   **Pros**: Produces non-repeating cursive variation across words without static font files.
*   **Cons**: Unmaintained 2018–2021 PyTorch/TensorFlow repos; stateful autoregressive sampling requires custom ONNX KV/loop plumbing; ~80-character drift limit; poor legibility at overlay sizes; no Greek/math/code symbol coverage; adds heavy RAM/runtime overhead on 16 GB shared-RAM Iris Xe hardware.
*   **Reason for Rejection**: Rejected for this design: deterministic single-line SVG Bézier fonts with controlled low-frequency drift/slant produce cleaner, faster, zero-ML handwriting and cover code/math punctuation.

### Alternative B: `stroke-scribe` PyPI Package

*   **Pros**: Cited in earlier brainstorming notes as a text-to-single-stroke SVG converter.
*   **Cons**: Verified not to exist as a Python handwriting package on PyPI (only unrelated `scribe`, `stroke`, and a Windows COM control).
*   **Reason for Rejection**: Unavailable / invalid dependency.

### Alternative C: `utrost/VHS` (Vector Handwriting System) Full Integration

*   **Pros**: Supports user-captured personal alphabets with multiple glyph variants, zone-aware optical kerning, and digraph ligatures.
*   **Cons**: Adds a browser-based GlyphCollector UI and external repo lifecycle unrelated to `omarchy-automation`'s CLI-only architecture.
*   **Reason for Rejection**: Borrow only the design concepts (optical zone-aware kerning and subtle per-glyph variation); skip the repo and UI.

### Alternative D: Standard Outline Fonts (TeX / MathJax / Cairo SVG Export)

*   **Pros**: Perfect typographic rendering and full Unicode/LaTeX coverage.
*   **Cons**: Exports closed perimeter outlines, causing the cursor to trace the hollow border of every letter twice rather than drawing natural pen strokes.
*   **Reason for Rejection**: Produces double-traced hollow letters instead of single-stroke writing.

### Alternative E: `subprocess.run(["ydotool", ...])` Per 110 Hz Trajectory Point

*   **Pros**: Reuses existing shell invocation pattern with zero socket-framing code.
*   **Cons**: ~2–5 ms fork/exec/connect overhead per event burns 30–55% of the `9.09 ms` frame budget at `110 Hz`, causing timing jitter and sluggish 6.5–8.5 s writes for a 30-char phrase.
*   **Reason for Rejection**: Replace with a persistent `AF_UNIX` `$YDOTOOL_SOCKET` client (`<0.05 ms/event`, allowing shorter `8 ms`/`10 ms` settles).

### Alternative F: `Ctrl+Z × N` Unbounded Rollback on `Esc`×2 Abort

*   **Pros**: Preserves unrelated user drawings on the same canvas.
*   **Cons**: 100 rapid `Ctrl+Z` chords take ~3 s and risk leaving orphaned strokes if Wayscriber coalesces or drops key events.
*   **Reason for Rejection**: Use a single atomic **Clear** (`<20 ms`) when `committed_undos > 15` on a clean/dedicated agent page; reserve `Ctrl+Z × N` for `N <= 15`.

### Alternative G: TSP Stroke Reordering Inside Words

*   **Pros**: Minimizes pen-up cursor travel distance.
*   **Cons**: Jumps backward erratically (crossing `t` or dotting `i` out of order), which looks unnatural during live screen annotation.
*   **Reason for Rejection**: Keep natural writing order inside characters and words; apply greedy nearest-neighbor ordering only to disconnected diagram primitives if added later.

--------------------------------------------------------------------------------

## Non-Functional Requirements

*   **Performance & Latency**: Persistent `AF_UNIX` `$YDOTOOL_SOCKET` client targets `<0.05 ms` per pointer event (vs ~2–5 ms per subprocess call), sustaining `110 Hz` Minimum Jerk streaming with `8 ms` pen-down / `10 ms` pen-up / `16 ms` dot-hold settles. `matplotlib` is lazy-imported strictly inside `op: "math"` so normal `oa` commands incur `0 ms` import overhead.
*   **Memory & Dependencies**: Zero PyTorch, TensorFlow, ONNX, or browser UI dependencies. Bundled SIL OFL single-line SVG fonts stay compact (`<500 KB` total) and parse once into an in-memory cache. `matplotlib` is declared as an optional extra (`[project.optional-dependencies] math`).
*   **Safety & Rollback**: Keep `Esc`×2 abort polling active between and inside every stroke. Release `0x80` on abort before issuing rollback. On clean/dedicated agent canvases with `committed_undos > 15`, issue one atomic **Clear** (`<20 ms`) rather than 100 `Ctrl+Z` chords; otherwise send `Ctrl+Z × committed_undos`.
*   **Config Preservation**: `install.sh` never overwrites an existing `~/.config/wayscriber/config.toml` and never hand-edits `~/.local/share/wayscriber/runtime-ui.toml`. `oa annotate setup-wayscriber` creates a timestamped `.bak` copy before merging `[presenter_mode]` / `pen_smoothing`.

--------------------------------------------------------------------------------

## Detailed Implementation Plan

### Target Files to Create/Modify

#### 1. `assets/fonts/ReliefSingleLineSVG-Regular.svg`, `assets/fonts/EMSReadability.svg`, `assets/fonts/EMSAllure.svg`, `assets/fonts/LICENSES.md` ([Create])

*   **Type / Scope**: Static SIL OFL single-line SVG font assets and license attributions.
*   **Proposed Changes**: Vendor the three verified single-line `<font>` SVG files (exact upstream filename `ReliefSingleLineSVG-Regular.svg` for `tech`; `EMSReadability.svg` for `neat`; `EMSAllure.svg` for `script`) and document upstream URLs and SIL OFL attributions in `LICENSES.md`.

#### 2. `scripts/ydotool_socket.py` ([Create])

*   **Type / Scope**: Pure-stdlib persistent Unix-socket client for `ydotoold`.
*   **Proposed Changes**: Implement a thread-safe `AF_UNIX` client targeting `$YDOTOOL_SOCKET` (default `$XDG_RUNTIME_DIR/.ydotool_socket`) supporting `move_abs(x, y)`, `mouse_down(btn)`, `mouse_up(btn)`, and `key_chord(codes)` using `ydotoold`'s binary `uinput_event` framing. Gracefully report unavailability so `InputExecutor` can fall back to `ydotool` subprocess calls if the socket protocol version mismatches or fails to connect.

#### 3. `scripts/annotate_geom.py` ([Modify])

*   **Type / Scope**: Geometry & trajectory sampling library.
*   **Proposed Changes**: Add `flatten_cubic_adaptive(p0, p1, p2, p3, flatness_px=0.35, max_depth=8)` and `flatten_quad_adaptive(p0, p1, p2, flatness_px=0.35, max_depth=8)` using recursive De Casteljau subdivision. Update `parse_svg_path()` only if needed to support implicit repeated commands after `M`/`m`, `s`/`t` shorthand reflection, and `Z`/`z` closed-loop return lines cleanly. Keep existing `flatten_cubic()`, `flatten_quad()`, and `sample_minimum_jerk()` signatures intact.

#### 4. `scripts/annotate_handwrite.py` ([Create])

*   **Type / Scope**: Single-line SVG font parser and handwriting layout engine.
*   **Proposed Changes**:
    *   `load_svg_font(font_path)` caching `<font>` metadata (`ascent`, `descent`, `units-per-em`, default `horiz-adv-x`) and parsed `<glyph>` records; **must** fall back to `<font horiz-adv-x="...">` when a glyph omits `horiz-adv-x` (fixes `Relief-SingleLine` Issue #6 for `i`, `I`, `|`).
    *   Handle SVG 1.1 Y-up flip (`y_screen = baseline_y - y_font * scale`) and fallback to `EMSReadability` for missing punctuation/code glyphs in `EMSAllure`, then built-in Greek/symbol polyline fallback table.
    *   `layout_handwriting(text, box, *, style="neat", align="left", seed=None) -> list[list[tuple[float, float]]]`: word wrapping, uniform scale fit inside `box = [x, y, w, h]`, zone-aware optical kerning, and preset-gated drift/slant/scale jitter (`tech`: none; `neat`: subtle; `script`: forward slant + word jitter). No high-frequency tremor and no TSP reordering inside words.

#### 5. `scripts/annotate_math.py` ([Create])

*   **Type / Scope**: Single-stroke LaTeX layout compiler using lazy `matplotlib.mathtext` oracle.
*   **Proposed Changes**:
    *   `layout_math(latex, box, *, style="tech", align="center") -> list[list[tuple[float, float]]]`.
    *   Lazy-import `matplotlib.mathtext` (`MathTextParser` / box list visitor) to extract positioned glyph descriptors `(char, x, y, scale)` and rule boxes `(x, y, w, h)` for fractions, radicals, limits, tall delimiters, and matrices.
    *   Substitute single-line strokes from `annotate_handwrite` (plus Greek/math polyline fallback / optional `Hershey-Fonts` 2.1.0 mapping) at each glyph box — never emitting closed outline paths.
    *   Emit horizontal fraction/radical rules and vertical delimiter stems as open single strokes, then uniformly scale/align to `box`. Raise explicit `missing_optional_dependency` if `matplotlib` is absent.

#### 6. `scripts/input_exec.py` ([Modify])

*   **Type / Scope**: Cursor & button actuation layer.
*   **Proposed Changes**: Wire an optional persistent `ydotool_socket.YdotooldClient` inside `InputExecutor` for `_move_abs()` (when `_move_cursor` is not set) and `_click_btn()`, with clean reconnect and subprocess fallback on error.

#### 7. `scripts/annotate_wayscriber.py` ([Modify])

*   **Type / Scope**: Wayscriber batch controller.
*   **Proposed Changes**:
    *   In `_stream_stroke()`: add configurable `pen_down_settle_s` (`0.008` persistent socket / `0.014` subprocess), `pen_up_settle_s` (`0.010` / `0.016`), and single-point dot hold (`0.016` / `0.022`) so dots (`i`, `j`, `.`) and stroke ends are never clipped.
    *   Handle `kind == "handwrite"` and `kind == "math"` inside `run_batch()` (defaulting to standard freehand `pen`, `jitter_px = 0.0` since natural variation is baked at glyph level, enforcing `max_strokes = 400`).
    *   Track `stroke_count` per executed op and return it alongside `committed_undos` in `run_batch()`.
    *   In `_rollback()`: when `committed_undos > 15` and the batch started on a clean/dedicated agent page, issue a single **Clear** chord (`<20 ms`) instead of looping `Ctrl+Z` 100 times; keep `Ctrl+Z × N` for `N <= 15`.

#### 8. `scripts/annotate_cli.py` & `scripts/wayscriber_keymap.py` ([Modify])

*   **Type / Scope**: CLI parser and RPC dispatch layer.
*   **Proposed Changes**:
    *   Register `oa annotate handwrite --text ... --box X,Y,W,H [--style tech|neat|script] [--speed fast|normal|slow] [--align left|center|right] [--color <c>]`.
    *   Register `oa annotate math --latex ... --box X,Y,W,H [--style tech|neat] [--speed fast|normal|slow] [--color <c>]`.
    *   Register `oa annotate setup-wayscriber [--check | --apply]` (backs up existing `~/.config/wayscriber/config.toml` to `.bak`, merges `[presenter_mode]` + `pen_smoothing = 0`, warns if `~/.local/share/wayscriber/runtime-ui.toml` exists without editing it).
    *   Update `run` epilog and single-op builder in `wayscriber_keymap.py`.

#### 9. `wayscriber/config.toml`, `install.sh`, `docs/INSTALL.md`, `pyproject.toml`, `SKILL.md` ([Create / Modify])

*   **Type / Scope**: Clean-overlay config, installer manifest, optional extra, and agent skill reference.
*   **Proposed Changes**:
    *   `wayscriber/config.toml` ([Create]): minimal clean-overlay config (`[ui]`, `[ui.toolbar]`, `[drawing] pen_smoothing = 0`, `[presenter_mode]` with `tool_behavior = "keep"` and all UI chrome/hints/toasts hidden).
    *   `install.sh` ([Modify]): install `wayscriber/config.toml` to `~/.config/wayscriber/config.toml` only when absent; emit warning if an existing `config.toml` or `runtime-ui.toml` is found.
    *   `docs/INSTALL.md` ([Modify]): document `wayscriber/config.toml`, `setup-wayscriber`, and the `runtime-ui.toml` reset note.
    *   `pyproject.toml` ([Modify]): add optional dependency group `[project.optional-dependencies] math = ["matplotlib>=3.8"]` (keep base install dependency-free).
    *   `SKILL.md` ([Modify]): add concise `handwrite` and `math` examples via `scripts/setup_integrations.py` so `oa setup --check` stays in sync.

#### 10. `tests/test_annotate_handwrite.py` & `tests/test_annotate_math.py` ([Create])

*   **Type / Scope**: Unit tests covering font parsing, math layout, adaptive flattening, settle timing, rollback policy, and socket framing.
*   **Proposed Changes**:
    *   Test `ReliefSingleLineSVG-Regular.svg` missing `horiz-adv-x` fallback (`i`, `I`, `|`), Y-up inversion, relative path commands (`m/l/h/v/c/s/q/t/z`), word wrap, box fit, optical kerning, and preset jitter (`tech` deterministic vs `neat`/`script` drift).
    *   Test `layout_math()` on `x^2`, `\frac{1}{1+\frac{1}{x^2}}`, `\sqrt{a+b}`, `\sum_{i=1}^n`, `\int_0^\infty`, `\left(\frac{a}{b}\right)`, Greek symbols, and clean `missing_optional_dependency` error when `matplotlib` is mocked absent.
    *   Test `flatten_cubic_adaptive()` flatness bound, `_stream_stroke()` settle sleeps + single-point dot hold, `Clear` rollback for `>15` strokes vs `Ctrl+Z` for `<=15`, and `YdotooldClient` binary framing against a mock `AF_UNIX` socket.

### Verification Plan

*   **Static Analysis & Linting**: `uv run ruff check scripts/ tests/`
*   **Unit Tests**: `uv run pytest -q` (including new `test_annotate_handwrite.py` and `test_annotate_math.py`, plus existing `test_annotate_geom.py` and `test_annotate_wayscriber.py`)
*   **Skill Sync Check**: `oa setup --check` → `skill_in_sync: true`
*   **Config Verification (live)**: Run `wayscriber --daemon` with `wayscriber/config.toml` and verify zero unknown-key warnings in logs plus zero visible toolbars/hints/toasts.
*   **Live Visual & Abort E2E (`eDP-1`, `scale = 1.25`)**:
    *   Run `oa annotate handwrite` (`tech`, `neat`, `script`) on a whiteboard backdrop; capture screenshot and confirm `i`/`I`/`|` spacing, crisp corners (`V`, `M`, `E`, `4`), and unclipped dots.
    *   Run `oa annotate math` on `\int_0^\infty \frac{e^{-x^2}}{\sqrt{\pi}} dx` and confirm single-stroke open glyphs (no hollow outlines) and clean single-line bars.
    *   Double-tap `Esc` mid-phrase on a >20-stroke write and verify `<20 ms` clean rollback with no stuck `0x40` button or modifier.
*   **Performance Benchmark**: Measure 30-char `handwrite` wall-clock time comparing subprocess `ydotool` vs persistent `AF_UNIX` socket (expect `<0.05 ms/event` and `~1.2 s` reduction from trimmed settles).

--------------------------------------------------------------------------------

<!-- Provenance: Indicates initial structural drafting via EGM. -->

*Drafted with EGM*
