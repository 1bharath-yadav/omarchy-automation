# Full Wayscriber Control and Human-Paced Drawing for `omarchy-automation`

* **Author:** 1bharath-yadav
* **Status:** Proposed
* **Date:** 2026-12-20

--------------------------------------------------------------------------------

## Overview

`omarchy-automation annotate` currently supports only seven basic actions (`box`, `circle`, `line`, `arrow`, `text`, `clear`, `hide`) rendered with constant-speed six-step linear pointer drags. This design extends `omarchy-automation annotate` into a complete Wayscriber controller so AI agents can both:

1. Sketch arbitrary curves, code-generated shapes, polygons, vectors, labels, and callouts live on screen using fast, human-paced pointer movement (Minimum Jerk acceleration plus Chaikin curve smoothing over arc-length resampled paths).
2. Operate Wayscriber's full interactive toolset—freehand pen, Shape Pen, highlighter/marker, laser pointer, eraser, text, sticky notes, step markers, blur, spotlight, quick colors, thickness/font sizing, undo/redo, clear, boards, freeze, zoom, and hide—while defaulting to transparent click-through mode.
3. Paste externally rendered PNG/JPEG figures (such as matplotlib plots, `omaviz` diagrams, or dense scientific schematics) from the clipboard (`wl-copy` + Wayscriber Command Palette `Ctrl+K` → `"Paste"`) when a diagram has too much text or detail to draw by mouse strokes.
4. Execute multi-step scripts (`annotate run --stdin`) inside a single draw session and automatically cancel or undo partial strokes if the user interrupts the run.

## The Problem

1. **Robotic and inaccurate pointer motion:** Constant-speed six-step linear drags look mechanical, drop intermediate pointer events on curved paths under Wayland, and overshoot sharp corners because the cursor never decelerates at vertices.
2. **Sharp split between simple boxes and complex diagrams:** Agents often explain code, UI workflows, or scientific concepts in two ways—watching a live human-speed sketch build step by step, or pinning an accurate rendered chart on screen. Today's `annotate` supports neither freehand paths/curves nor image pasting.
3. **Missing Wayscriber capabilities:** Built-in tools such as freehand pen (`F`), highlighter/marker (`H`), laser (`L`), eraser (`D`), sticky notes (`N`), quick colors (`R/G/B/Y/O/P/W/K`), thickness (`+/-`), boards (`Ctrl+W`, `Ctrl+B`, `Ctrl+Shift+T`), freeze (`Ctrl+Shift+F`), zoom (`Ctrl+Alt++/-/0`), and palette-only tools (`Step Marker Tool`, `Spotlight Tool`, `Blur Tool`, `Cycle Arrow Style`) are unavailable to agents.
4. **Unsafe interruption and tool-state leaks:** Single-shot commands toggle `--light-draw-on`/`--light-draw-off` per call, adding flicker between strokes. If a multi-second batch aborts mid-run on physical user input or double-`Esc`, completed strokes remain stranded on screen unless explicitly rolled back—and an active text editor or Shape Pen stroke requires careful handling so rollback removes the partial work cleanly.
5. **Clipboard destruction during figure paste:** Pasting rendered PNG/JPEG images via `wl-copy` overwrites whatever text or image the user currently holds in their Wayland clipboard unless saved and restored around the paste.

## Goals

* **Fast, natural live sketching:** Move the pointer with a 5th-order Minimum Jerk velocity curve sampled at ~100–120 Hz over `hl.dsp.cursor.move`, using Chaikin smoothing (for freehand splines) and vertex deceleration at sharp turns (`angle > 35 deg`), with configurable speed presets (`fast`, `normal`, `slow`, or duration multiplier).
* **Code-generated arbitrary geometry:** Support explicit polylines, regular/freeform polygons, circles/ellipses, arcs, quadratic/cubic Beziers, and common SVG `<path>` commands (`M/m`, `L/l`, `H/h`, `V/v`, `C/c`, `Q/q`, `A/a`, `Z/z`) with pure standard-library math and zero extra PyPI dependencies.
* **Complete Wayscriber tool and view coverage:** Expose tool switching, quick colors, thickness/font sizing, presets `1..5`, boards (`transparent`, `whiteboard`, `blackboard`), freeze, zoom, step markers, spotlight, blur, arrow-style cycling, text, sticky notes, undo/redo, clear, and hide—without editing user `~/.config/wayscriber/config.toml` by default or clicking toolbar pixels.
* **Batch scripting with transparent default and safe rollback:** Run multi-operation JSON scripts (`annotate run --stdin`) in a single transparent click-through draw session by default; on `aborted_by_user`, cancel any in-progress stroke or open text box with `Escape`, release held buttons/modifiers, and undo finished batch strokes (`Ctrl+Z`) before returning click-through passthrough (`--light-draw-off`).
* **Complex figure paste with clipboard protection:** Support `annotate paste --image <path>` using `wl-copy` + `Ctrl+K` → `"Paste"` (avoiding Hyprland's global `Ctrl+Alt+V` hijack) at grounded target/cell/coordinate positions, preserving existing text/small clipboard contents best-effort via `wl-paste`.
* **Consistent coordinate resolution and modular code:** Resolve every coordinate against `--window` / `--frame` / `--target` / `--cell`, normalized `[0..1]` box coordinates, or logical display space through one helper, keeping modules focused and under the `< 200-500` line file budget in `~/.agents/AGENTS.md`.

## Non-Goals

* **Mutating Wayscriber `session-*.json` files directly:** Bypassing live pointer input skips visible human-paced drawing and races with Wayscriber's autosave lock.
* **Bundling heavy SVG or plotting dependencies:** Do not add `svgpathtools`, `cairosvg`, `matplotlib`, or `scipy` to `omarchy-automation` runtime dependencies. Agents generate plots in external scripts (or `omaviz`) and pass paths/polylines or rendered PNG/JPEG files to `annotate`.
* **Auto-editing user Wayscriber config:** Do not write shortcuts into `~/.config/wayscriber/config.toml` automatically during normal runs; read existing bindings if present and fall back to Command Palette (`Ctrl+K`) for unbound effects.
* **AT-SPI2 or voice control:** Excluded by existing repository constraints.
* **Modifying upstream Wayscriber source code:** Everything must work against the packaged `/usr/bin/wayscriber` daemon.

## Open Questions

* **Question 1 (Resolved — Extra colors):** Wayscriber binds keys `R/G/B/Y/O/P/W/K` to the first 8 `[[drawing.quick_colors]]` entries (built-in defaults when `config.toml` is absent) and provides 5 saved tool presets (`1..5`). Reading user `[keybindings]` from `~/.config/wayscriber/config.toml` when present lets agents use any custom bindings too, while keeping standard palettes `R..K` and presets `1..5` guaranteed out of the box.
* **Question 2 (Resolved by author — Leave explicit board/freeze focused until dismissed):** When a batch explicitly switches to `whiteboard`, `blackboard`, or `freeze` (rather than staying on `transparent`), normal batch exit skips `--light-draw-off` and leaves the full overlay focused on screen until the user or a follow-up `annotate board transparent` / `annotate hide` dismisses it. Aborts while drawing still trigger rollback (`Escape` + `Ctrl+Z` x `committed_undos`).
* **Question 3 (Resolved empirically — `Ctrl+Alt+V` and Paste Placement):** Live testing on Hyprland showed that Hyprland's global keybind `Ctrl+Alt+V` (`Paste last Hex dictation`) intercepts `Ctrl+Alt+V` before Wayscriber receives it, and Wayscriber's light-passthrough draw mode ignores palette/paste chords unless full overlay focus is active. Opening full overlay focus via `wayscriber --daemon-toggle`, moving the cursor to `(x, y)`, and sending `Ctrl+K` → `"Paste"` → `Return` pasted the test `120×80` PNG cleanly in ~12 ms at `display_bounds=(x - w/2, y - h/2, w, h)` (centered on the pointer), after which `wayscriber --light-toggle` restores click-through visibility with drawings intact.

## Critical User Journeys (CUJs)

### CUJ 1: Fast Human-Paced Live Explanation Over an Open Window

* **Given**: An IDE, browser, or PDF window is open and visible under Hyprland (`wayscriber.service` and `omarchy-automation.service` are active).
* **When**: An agent runs `omarchy-automation observe --window <addr>` to locate UI landmarks, then pipes a multi-step script into `omarchy-automation annotate run --window <addr> --frame <id> --stdin` switching color to yellow, circling an expression with an organic hand-drawn ellipse, sketching a smooth curved arrow (`Shift`/Bezier spline), and dropping a `"Check loop invariant"` text callout.
* **Then**: The agent switches Wayscriber once into `--light-draw-on`, executes each smooth ~100–120 Hz stroke so a human watching sees fluid hand motion, finishes cleanly with `--light-draw-off`, and returns control of the window beneath without leaving toolbar clutter or stale focus.

### CUJ 2: Code-Generated Scientific Figure and Clipboard Paste Hybrid

* **Given**: An agent wants to explain a physics vector diagram or plot an equation on a blank or frozen backdrop.
* **When**: For vector sketches, the agent feeds generated SVG path strings (`M ... C ... L ...`) or polygon coordinate arrays to `annotate path` / `annotate run --stdin`, watching Wayscriber trace the axes, curve, and labels stroke-by-stroke; for dense raster plots or multi-panel matplotlib figures, the agent saves a PNG and runs `annotate paste --image /tmp/plot.png --cell C2`.
* **Then**: Simple mathematical sketches animate cleanly as editable strokes in `1` undo step each, while dense raster figures paste onto the canvas via clipboard (with prior clipboard text restored afterward) and remain visible in click-through mode.

### CUJ 3: Clean Mid-Batch Abort and Automatic Rollback

* **Given**: An agent is 4 strokes into a 10-stroke `annotate run` sequence and currently dragging stroke 5 (or typing inside a `T` text box).
* **When**: The user moves the physical mouse (`> 12 px`), presses a physical key, or hits `Esc` twice.
* **Then**: `AbortWatcher` sets the abort flag immediately, the runner sends `Escape` to cancel the uncommitted 5th stroke/open editor without creating an undo entry, releases held mouse buttons and modifier keys, replays `Ctrl+Z` 4 times to remove strokes 1–4, restores passthrough (`--light-draw-off`), and returns `status: aborted_by_user` with `undone_steps: 4`.

## Technical Plan (Architecture)

### System Overview & Data Flow

```text
  Agent / Script (JSON ops via CLI flags or `annotate run --stdin`)
        │
        ▼
  cli.py (AXI parser, `annotate` subcommands + stdin batch JSON)
        │  Unix RPC (`annotate`)
        ▼
  daemon.py (`AutomationService._handle_annotate`)
    ├── 1. Verify target window & focus (`_ensure_visible_focus`)
    ├── 2. Resolve anchor boxes / normalized coords -> logical screen `(x, y)`
    └── 3. Start `AbortWatcher.begin_run(...)`
        │
        ▼
  annotate_wayscriber.py (Batch Session, Tool Dispatcher, Clipboard & Rollback)
    ├── Overlay state: transparent `--light-draw-on` (default)
    │                  or `--daemon-toggle` full focus for `paste` / `Ctrl+K` / boards
    ├── Geometry & Motion (`annotate_geom.py`):
    │     SVG `<path>` / Beziers / polygons -> corner-split subpaths
    │     -> optional Chaikin smooth -> 5th-order Minimum Jerk resampling (~100-120 Hz)
    │     -> `hl.dsp.cursor.move({x,y})` + `ydotool` click/modifier holds
    ├── Tool/Palette Dispatch:
    │     Default shortcuts -> `~/.config/wayscriber/config.toml` overrides -> `Ctrl+K` palette
    ├── Clipboard Guard (`wl-paste` -> `wl-copy` -> `Ctrl+K Paste` -> wait 250ms -> restore)
    └── Rollback on `aborted_by_user`:
          `Escape` (drop open stroke/text) -> release btn/mods -> `Ctrl+Z` x committed_undos -> `--light-draw-off`
```

### 1. Human-Paced Trajectory & Code-Generated Geometry (`scripts/annotate_geom.py`)

This pure-stdlib module converts declarative drawing specs into timed `(x, y, dt_sec)` cursor trajectories with zero extra runtime packages:

* **Supported primitives:**
  * `pen` / `polyline`: explicit `[(x, y), ...]` points, with optional Chaikin corner-cutting (`smooth_iters: 0..3`) for organic curves.
  * `polygon`: regular `n`-gon (`center, radius, sides, rotation_deg`) or arbitrary closed/open `vertices`.
  * `bezier`: quadratic (`p0, p1, p2`) or cubic (`p0, p1, p2, p3`) adaptive flattening.
  * `arc`: center/radii/start-end angle arc.
  * `svg_path`: SVG `<path d="...">` tokenizer and converter supporting `M/m`, `L/l`, `H/h`, `V/v`, `C/c`, `S/s`, `Q/q`, `T/t`, `A/a` (SVG Appendix B.2.4 endpoint-to-center parameterization with $\lambda > 1$ radii clamping to prevent `sqrt` domain errors), and `Z/z`. Each `M/m` starts a separate stroke (`release -> reposition -> press`); `Z/z` closes back to subpath start.
* **Vertex deceleration & sub-strokes:** Continuous paths are scanned for turning angles `> 35°`. A subpath splits into velocity segments at sharp corners so Minimum Jerk slows cleanly into each vertex and accelerates out along the next edge, while keeping left mouse button (`0x40`) held down across consecutive non-`M` vertices so Wayscriber records the entire continuous figure as **one editable stroke** (`1` undo step).
* **5th-order Minimum Jerk arc-length resampling:**
  * Build cumulative Euclidean arc-length `cum_len` along each segment so curves and straight spans never bunch or stretch unevenly.
  * Map normalized time $\tau \in [0, 1]$ via $s(\tau) = 10\tau^3 - 15\tau^4 + 6\tau^5$.
  * Compute segment duration using a Fitts-like scaling law capped by speed preset (`fast`: ~1200 px/s base, `normal`: ~750 px/s, `slow`: ~400 px/s, min `0.10s`, max `2.5s` per segment unless overridden by `duration_ms`), sampled at `100–120 Hz` (`~8–10 ms` per step). Because each `hl.dsp.cursor.move` IPC call takes ~`0.04 ms` median, pacing stays accurate.
  * For `style="freehand"`, add faint tapered perpendicular tremor (`jitter_px * sin(pi * tau)`, default `0.6 px` clamped inside endpoints) so annotations look naturally hand-drawn; set `jitter_px = 0.0` for geometric/axis plots.

### 2. Coordinate Resolution & Anchor Framing

All coordinate inputs flow through one resolver in `daemon.py` before reaching the batch runner:

* **Three coordinate modes (`coord_space` per batch or op):**
  1. `screen_logical` (default when no anchor box is given): `1536×864` on `eDP-1` (`1920×1080` at `1.25` scale). Supports `[x, y]`, `id:<n>`, `cell:<A1..H8>`, `xy:<x,y>`.
  2. `window_px`: pixel coordinates relative to `--window` captured `grim` image, mapped via `image_px_to_logical(...)`.
  3. `norm`: `[0.0..1.0]` normalized `(u, v)` mapped inside the resolved anchor bounding box (`--target`, `--cell`, or `--window` bounds, defaulting to screen logical bounds). Ideal for code-generated SVG paths (`fit_box`) and matplotlib-style normalized overlays without hardcoding display resolution.

### 3. Full Wayscriber Control, Palette Fallback & Session Modes (`scripts/annotate_wayscriber.py`)

* **Session lifecycle:**
  * Every batch starts transparent by default using `wayscriber --light-draw-on` (plus `0.10s` settle). Single-session batching eliminates per-stroke toggling flicker.
  * Operations that require Wayscriber keyboard/focus handling unavailable during passthrough or intercepted by Hyprland (`paste`, `palette` commands, solid boards `whiteboard`/`blackboard`, or `freeze`) transition cleanly to focused overlay via `--daemon-toggle` (when `wayscriber` layer is not yet in interactive mode), perform the action, and return to click-through via `--light-toggle` + `--light-draw-off` when back on `transparent`.
* **Action mapping (three-tier lookup, never clicks toolbar pixels):**
  1. **User `config.toml` overrides:** Parse `[keybindings]` / `[keybindings.*]` from `~/.config/wayscriber/config.toml` once if the file exists.
  2. **Built-in defaults:**
     * Tools: `pen` (`F`), `shape_pen` (`S`), `marker` (`H`), `laser` (`L`), `eraser` (`D`), `select` (`V`), `text` (`T`), `sticky` (`N`), plus drag-modifier geometric shapes (`line` `Shift`, `box` `Ctrl`, `circle` `Tab`, `arrow` `Ctrl+Shift`).
     * Colors: `red` (`R`), `green` (`G`), `blue` (`B`), `yellow` (`Y`), `orange` (`O`), `pink` (`P`), `white` (`W`), `black` (`K`), presets `1..5`, thickness delta (`+`/`-` steps), font size delta (`Ctrl+Shift++`/`-`), marker opacity (`Ctrl+Alt+Up`/`Down`).
     * Canvas & view: `undo` (`Ctrl+Z`), `redo` (`Ctrl+Y`), `clear` (`E`), `board` (`Ctrl+W`, `Ctrl+B`, `Ctrl+Shift+T`), `page` (`Ctrl+Alt+N`, `Ctrl+Alt+Left`/`Right`, `Ctrl+Alt+D`, `Ctrl+Alt+Delete`), `freeze` (`Ctrl+Shift+F`), `zoom` (`Ctrl+Alt++`/`-`/`0`/`L`).
  3. **Command Palette (`Ctrl+K`) fallback for unbound tools:** When `~/.config/wayscriber/config.toml` leaves runtime effects unbound, open palette (`wtype -M ctrl -k k -m ctrl`), wait `0.15s`, type exact label (`"Spotlight Tool"`, `"Blur Tool"`, `"Step Marker Tool"`, `"Cycle Arrow Style"`, `"Cycle Blur Style"`, `"Reset Step Markers"`, `"Paste"`), wait `0.08s`, press `Return`.

### 4. Complex Figure Paste with Clipboard Guard

* `annotate paste --image <path>` (or batch op `{"op": "paste", "image": "<path>", ...}`):
  1. Validate readable PNG/JPEG file and read image dimensions using `PIL.Image` (already in daemon dependencies).
  2. Resolve target center `(cx, cy)` from `--target`, `--cell`, `--xy`, or window/screen center (since Wayscriber centers pasted images on cursor coordinates).
  3. Snapshot existing clipboard: run `wl-paste --list-types` (`timeout=0.5s`); filter out metadata pseudo-targets (`TARGETS`, `MULTIPLE`, `TIMESTAMP`, `SAVE_TARGETS`, `DELETE`); choose primary payload MIME (`image/png`, `text/html`, `text/uri-list`, or `text/plain;charset=utf-8`) and capture raw bytes with `wl-paste --no-newline --type <mime>`. Record `empty=True` if exit code != 0.
  4. Load image into clipboard (`wl-copy --type image/png` or `image/jpeg`), ensure interactive Wayscriber overlay, move cursor to `(cx, cy)`, invoke Command Palette `"Paste"` (avoiding Hyprland's `Ctrl+Alt+V` collision), sleep `250 ms` so Wayscriber reads `wl_data_offer`, then restore previous clipboard (`wl-copy --type <mime>` or `wl-copy --clear`).
  5. Restore transparent click-through (`--light-toggle` + `--light-draw-off`) so the figure floats cleanly above working windows (`1` undo entry registered).

### 5. Interrupt Safety & Transaction Rollback

* **`AbortWatcher` compatibility:** Every keystroke and drag (`0x40`, `0x80`, modifier codes, `wtype` text/palette keys, and rollback `Ctrl+Z`) registers its evdev codes via `expect_synthetic_keys(..., ttl_sec=...)` before emission so `kanata` re-emissions never self-abort, while physical user movement/keys or `Esc×2` trigger `abort_event` within one polling tick (`50 ms` fallback / immediate evdev). Every cursor step calls `on_cursor_move((nx, ny))` right before `hl.dsp.cursor.move`.
* **Tracked undo ledger (`committed_undos`):**
  * Increment `committed_undos += 1` after each completed stroke (`pen`, `polyline`, `polygon`, `bezier`, `arc`, `svg_path` stroke, `line`, `box`, `circle`, `arrow`, `marker`, `eraser`, `blur`, `spotlight`, `step_marker`, `text`, `sticky`, `paste`). `laser` adds `0`. Tool/color/size changes add `0`.
  * Track live editing state (`drag_held`, `held_mods`, `text_editor_open`).
* **Abort cleanup sequence (`finally`):**
  1. If `aborted_by_user` triggered during an active stroke or open `T`/`N`/`Ctrl+K` input, send `Escape` first so Wayscriber discards the uncommitted fragment without creating an undo entry.
  2. Release any held mouse button (`0x80`) and modifier keys (`:0`).
  3. Pause abort re-check during rollback and issue `Ctrl+Z` `committed_undos` times (with `0.03s` spacing) so all strokes from the aborted batch disappear atomically.
  4. Return Wayscriber to `--light-draw-off` (or hide overlay if previously hidden with no other drawings).

### 6. CLI Surface & Module Boundaries (`AGENTS.md` Budget)

* Keep all Python modules well under the `< 200-500` line ceiling:
  * **Create `scripts/annotate_geom.py`** (~200–250 lines): Minimum Jerk sampler, Chaikin smoother, corner splitter, Bezier/arc/polygon builders, SVG `<path>` parser, normalized coordinate mapper.
  * **Create `scripts/annotate_wayscriber.py`** (~250–320 lines): Wayscriber shortcut/config table, `Ctrl+K` palette dispatcher, clipboard backup/restore paste helper, batch session runner, and `Escape` + `Ctrl+Z` rollback executor.
  * **Modify `scripts/input_exec.py`** (stays ~320 lines): Delegate `annotate_wayscriber` / `annotate_batch` cleanly to `annotate_wayscriber.py`, removing ad-hoc annotation logic from `InputExecutor`.
  * **Modify `scripts/daemon.py`** (stays ~460 lines): Expand `_handle_annotate` to normalize batch ops / anchor boxes / `paste` images and call the controller.
  * **Modify `scripts/cli.py`** (trim or extract shared field/printer helper if needed so `cli.py` drops back `< 500` lines, currently `504` lines): Add `annotate run --stdin|--file`, `annotate path`, `annotate poly`, `annotate pen|marker|laser|eraser|sticky|paste|undo|redo|board|freeze|style` alongside existing `box|circle|line|arrow|text|clear|hide`.

## Alternatives Considered

### Alternative A: Mutate Wayscriber `session-*.json` Files Directly on Disk

*   **Pros**: Instant creation of arbitrary geometric shapes, text, and embedded images with exact floating-point precision and zero cursor motion.
*   **Cons**: Bypasses live on-screen rendering (violating the requirement to watch fast human-paced drawing unfold), races with Wayscriber's autosave worker and `.lock` files (`session-wayland_1-*.json.lock`), and risks losing uncommitted strokes or active undo history when Wayscriber saves over the file.
*   **Reason for Rejection**: Rejected by author: direct JSON edits remove visible live drawing and create file-lock/autosave race conditions against the running `wayscriber` process.

### Alternative B: Extend Fixed-Step Linear Drags Without Trajectory or Path Math

*   **Pros**: Minimal code changes inside `input_exec.py` (only a few lines per shape).
*   **Cons**: Constant-speed six-step drags look robotic, produce polygonal kinks on curves under Wayland `wl_pointer`, overshoot corners without deceleration, and cannot render arbitrary code-generated Bezier/arc/SVG paths or continuous multi-segment scientific figures.
*   **Reason for Rejection**: Rejected by author: linear fixed-step drags cannot deliver smooth human-paced motion or arbitrary code-generated vector curves.

### Alternative C: Auto-Write Shortcuts Into `~/.config/wayscriber/config.toml`

*   **Pros**: Eliminates the ~0.23s `Ctrl+K` command-palette lookup delay for runtime-only Wayscriber tools (`Spotlight Tool`, `Blur Tool`, `Step Marker Tool`, `Cycle Arrow Style`) and moves paste off `Ctrl+Alt+V`.
*   **Cons**: Modifies user-owned dotfiles behind the user's back, conflicts with `~/.config/wayscriber` custom setups or Wayscriber's own live configurator backups, and breaks on fresh machines that lack those custom bindings.
*   **Reason for Rejection**: Rejected by author: reading `~/.config/wayscriber/config.toml` when present and falling back to `Ctrl+K` palette dispatch (while drawing polygons via our own geometry engine) works out of the box without mutating user config.

### Alternative D: Paste-Only Diagrams vs. Live-Stroke-Only Diagrams

*   **Pros**: Picking one path avoids maintaining both a geometry/trajectory engine and a clipboard PNG paste pipeline.
*   **Cons**: Paste-only eliminates live human-paced sketching during interactive explanations; live-stroke-only is too slow and cluttered for dense scatter plots, heatmaps, axis tick labels, and complex multi-panel scientific charts.
*   **Reason for Rejection**: Rejected by author: combining fast human-paced stroke trajectories for live diagrams with `wl-copy` + `Ctrl+K` PNG/JPEG paste for dense figures covers both use cases cleanly.

--------------------------------------------------------------------------------

## Non-Functional Requirements

*   **Latency & Pacing**: Pointer sampling runs at ~100–120 Hz (`~8–10 ms` per step). Each `hl.dsp.cursor.move` call takes ~`0.04 ms` median, keeping CPU overhead negligible on Intel i5-13500H while producing smooth motion. Long batches remain interruptible on every sample step (`abort_event.is_set()`).
*   **Clipboard Privacy & Restore Safety**: Clipboard reads use `wl-paste --list-types` and `wl-paste --no-newline` with a `0.5s` timeout so stalled external clipboard owners cannot wedge the daemon; after pasting, waiting `250 ms` before restoring avoids overwriting the PNG offer before Wayscriber reads the pipe.
*   **Dependency Budget**: Zero new runtime packages (`pyproject.toml` stays unchanged); SVG path math, Chaikin smoothing, and Minimum Jerk sampling use Python standard library `math` and `re`, while image size validation uses existing `PIL.Image`.
*   **Rollback Reliability**: Every batch keeps a local undo counter (`committed_undos`) and sends `Escape` before `Ctrl+Z` on abort so partial strokes or open `T`/`N`/`Ctrl+K` inputs never strand artifacts or shift undo counts.

--------------------------------------------------------------------------------

### Additional Resources

*   Predecessor Brief: [concepts_brief.md](../../concepts_brief.md)
*   Existing Desktop Control Design: [omarchy-automation-desktop-control.md](./omarchy-automation-desktop-control.md)
*   Local Wayscriber Reference: `/usr/share/doc/wayscriber/README.md` and `/usr/share/doc/wayscriber/config.example.toml`

--------------------------------------------------------------------------------

## Detailed Implementation Plan

### Batch JSON & CLI Contract

Every `annotate run --stdin` / `--file` payload accepts either a JSON object or JSON lines (normalized to one batch payload):

```json
{
  "window": "0x...",
  "frame_id": "abc123",
  "anchor": "cell:B2",
  "coord_space": "screen_logical",
  "speed": "fast",
  "jitter_px": 0.6,
  "board": "transparent",
  "ops": [
    {"op": "style", "color": "yellow", "thickness": 2},
    {"op": "tool", "tool": "pen"},
    {"op": "path", "d": "M 0.1 0.2 C 0.4 0.05 0.6 0.35 0.9 0.2 Z", "fit_box": [100, 100, 500, 300], "smooth_iters": 2},
    {"op": "arrow", "from": [0.2, 0.8], "to": [0.7, 0.5]},
    {"op": "text", "xy": [0.2, 0.85], "text": "Peak gain"},
    {"op": "paste", "image": "/tmp/chart.png", "xy": [0.5, 0.5]},
    {"op": "wait", "ms": 150}
  ]
}
```

*   **Supported `ops` vocabulary (case-insensitive names):**
    *   **Stroke/shape ops (`undo_weight = 1` per subpath `M` or shape; `0` for `laser`):** `pen`, `marker`, `eraser`, `polyline` (with `points: [[x,y], ...]`), `polygon` (`center, radius, sides, rotation_deg` OR `vertices`), `bezier` (`points` len 3 or 4), `arc` (`center, rx, ry, start_deg, end_deg`), `path` (`d` SVG path string, optional `fit_box`, `smooth_iters`), `box`, `circle`, `line`, `arrow`, `laser`, `blur`, `spotlight`, `step_marker`, `text`, `sticky`, `paste`.
    *   **State/view ops (`undo_weight = 0`):** `tool` (`pen|shape_pen|marker|laser|eraser|select|blur|spotlight|step_marker`), `style` (`color`, `thickness` integer steps `-10..10`, `font_size` integer steps `-10..10`, `marker_opacity` integer steps `-10..10`, `preset` `1..5`, `arrow_style`, `blur_style`), `board` (`transparent|whiteboard|blackboard`), `page` (`prev|next|new|dup|delete`), `freeze` (`toggle`), `zoom` (`in|out|reset|lock`), `undo` (`steps`), `redo` (`steps`), `clear`, `hide`, `wait` (`ms`), `reset_step_markers`, `reset_arrow_labels`.
*   **Single CLI shortcuts under `omarchy-automation annotate`:** Keep existing `box|circle|line|arrow|text|clear|hide` flags intact, and add `run (--stdin | --file)`, `path --d ...`, `poly (--points JSON | --center X,Y --sides N --radius R)`, `pen|marker|laser|eraser --points JSON`, `sticky --text ...`, `paste --image PATH`, `style`, `board`, `freeze`, `undo`, `redo`.

### Target Files to Create/Modify

#### 1. `scripts/annotate_geom.py` (Create — target ~220 lines)

*   **Type / Scope**: Pure-stdlib geometry, SVG path parser, and trajectory sampler.
*   **Proposed Changes**:
    *   Define dataclasses `TimedPoint(x: int, y: int, dt: float)` and `Subpath(points: list[tuple[float, float]], sharp_splits: list[int])`.
    *   Implement `parse_svg_path(d: str) -> list[list[tuple[float, float]]]` supporting `M/m`, `L/l`, `H/h`, `V/v`, `C/c`, `S/s`, `Q/q`, `T/t`, `A/a` (SVG Appendix B.2.4 endpoint-to-center arc conversion with $\lambda > 1$ radii scaling and $\le 5^\circ$ chord sampling), and `Z/z` closure. Raise `ValueError` on malformed commands.
    *   Implement `regular_polygon(cx, cy, radius, sides, rotation_deg=0.0)` and `elliptical_arc(cx, cy, rx, ry, start_deg, end_deg)`.
    *   Implement `chaikin_smooth(points, iterations=2)` preserving endpoints.
    *   Implement `split_sharp_corners(points, angle_threshold_deg=35.0) -> list[list[tuple[float, float]]]` so sharp vertices decelerate cleanly while staying one continuous held-button stroke.
    *   Implement `sample_minimum_jerk(points, *, speed="fast", duration_ms=None, hz=110, jitter_px=0.6) -> list[TimedPoint]` computing cumulative Euclidean arc length, dynamic Fitts-like duration (`fast`: base ~`1200 px/s`, `normal`: ~`750 px/s`, `slow`: ~`400 px/s`, clamped `0.08s..2.5s` per segment unless explicit `duration_ms`), 5th-order $s(\tau)=10\tau^3-15\tau^4+6\tau^5$, and tapered perpendicular tremor (`jitter_px * sin(pi * tau)`).
    *   Implement `map_points(points, coord_space, anchor_box, win)` to convert `norm`, `window_px`, or `screen_logical` coordinates into rounded screen logical `(x, y)` tuples.

#### 2. `scripts/annotate_wayscriber.py` (Create — target ~310 lines)

*   **Type / Scope**: Wayscriber controller, keybinding/palette dispatcher, clipboard paste guard, and abort rollback engine.
*   **Proposed Changes**:
    *   Define static key tables (`DEFAULT_TOOL_KEYS`, `COLOR_KEYS`, `DRAG_MOD_CODES`, `BOARD_KEYS`, `PALETTE_LABELS`) verified against `/usr/share/doc/wayscriber/config.example.toml` (`F`, `S`, `H`, `L`, `D`, `V`, `T`, `N`, `R/G/B/Y/O/P/W/K`, `+/-`, `Ctrl+W`, `Ctrl+B`, `Ctrl+Shift+T`, `Ctrl+Shift+F`, `Ctrl+Z`, `Ctrl+Y`, `E`, and exact Command Palette labels `"Spotlight Tool"`, `"Blur Tool"`, `"Step Marker Tool"`, `"Cycle Arrow Style"`, `"Cycle Blur Style"`, `"Reset Step Markers"`, `"Paste"`).
    *   Implement `load_wayscriber_keybindings(config_path: Path | None = None) -> dict[str, list[str]]` reading `[keybindings]` from `~/.config/wayscriber/config.toml` if present.
    *   Implement `ClipboardSnapshot` + `snapshot_clipboard()` / `restore_clipboard()` using `wl-paste --list-types` (`0.5s` timeout, filtering synthetic X11 targets, picking highest-priority MIME, reading `--no-newline`), setting `wl-copy --type <image/png|image/jpeg>`, waiting `250 ms` after `"Paste"` palette return, and restoring (`wl-copy --type ...` or `wl-copy --clear`).
    *   Implement `WayscriberController` holding collaborators `(run_cmd, move_cursor, on_cursor_move, on_synthetic_keys, is_overlay_active)` with unified `run_single(...)` and `run_batch(ops, *, board="transparent", abort_event=None) -> dict[str, Any]`:
        *   Tracks `overlay_mode` (`"hidden" | "light_draw" | "full"`), `active_board`, `drag_held`, `held_mods`, `text_editor_open`, and `committed_undos`.
        *   Enters `--light-draw-on` for transparent drawing batches; automatically transitions to full focus (`--daemon-toggle` / `--light-toggle`) when `paste`, `Ctrl+K` palette commands, `whiteboard`/`blackboard`, or `freeze` run.
        *   Streams `TimedPoint` slices via `move_cursor` + `on_cursor_move`, checking `abort_event.is_set()` on every step and sleeping `pt.dt`.
        *   On completion when `active_board == "transparent"` and not frozen: restores `--light-draw-off`. On explicit `whiteboard`, `blackboard`, or `freeze`: keeps overlay focused until dismissed per Question 2 resolution.
        *   On `abort_event.is_set()`: sends `Escape` if `drag_held` or `text_editor_open`, releases `0x80` and `held_mods`, registers rollback synthetic keys `[29, 44]`, sends `Ctrl+Z` `committed_undos` times, enforces passthrough (`--light-draw-off` or hide), and returns `{"status": "aborted_by_user", "undone_steps": committed_undos}`.

#### 3. `scripts/annotate_cli.py` (Create — target ~140 lines)

*   **Type / Scope**: CLI parser registration and RPC argument builder extracted from `scripts/cli.py` to keep `cli.py` below 500 lines.
*   **Proposed Changes**:
    *   Implement `register_annotate_parser(subparsers, parser_cls, add_target_flags_fn)` defining `box|circle|line|arrow|text|clear|hide` plus `run`, `path`, `poly`, `pen`, `marker`, `laser`, `eraser`, `sticky`, `paste`, `style`, `board`, `freeze`, `undo`, `redo`.
    *   Implement `handle_annotate(args, *, rpc_call_fn, emit_error_fn, emit_result_fn) -> int` reading `--stdin` / `--file` JSON payloads, normalizing single subcommands into the unified `"annotate"` RPC request schema with extended timeout (`timeout=120.0` for `run` batches), and validating coordinates/image paths early (`exit code 2` on invalid input).

#### 4. `scripts/cli.py` (Modify — drops from 504 to ~450 lines)

*   **Type / Scope**: Main AXI entrypoint wiring.
*   **Proposed Changes**:
    *   Replace inline `ann` argparse setup (lines 133–145) and `_annotate` handler (lines 373–397) with imports from `annotate_cli.py`, preserving all existing CLI flags, AXI TOON/`--json` formatting, and exit codes.

#### 5. `scripts/input_exec.py` (Modify — stays ~280 lines)

*   **Type / Scope**: Input execution façade.
*   **Proposed Changes**:
    *   Construct and delegate `annotate_wayscriber(...)` and `annotate_batch(...)` cleanly to `WayscriberController` in `annotate_wayscriber.py` instead of duplicating drag/key/toggle logic inside `InputExecutor`.

#### 6. `scripts/daemon.py` (Modify — stays ~470 lines)

*   **Type / Scope**: RPC handler and coordinate normalization.
*   **Proposed Changes**:
    *   Update `_handle_annotate` in `AutomationService` to support both legacy single-shape params and batch `ops` / `anchor` / `coord_space` / `image` payloads, resolving all anchor specs (`window`, `frame_id`, `target`, `cell`, `xy`, `fit_box`) into logical bounds/coordinates before calling `executor.annotate_batch(...)`.
    *   Keep abort-watcher synchronization (`begin_run` / `end_run`) wrapping the entire batch and pause abort re-check cleanly during rollback `Ctrl+Z` replay.

#### 7. `scripts/setup_integrations.py`, `SKILL.md`, `README.md` (Modify)

*   **Type / Scope**: Agent skill documentation sync.
*   **Proposed Changes**:
    *   Update `render_skill_md()` in `setup_integrations.py` with examples for `annotate run --stdin`, `annotate path`, `annotate paste --image`, `annotate board`, `annotate style`, and `annotate hide`, then regenerate `SKILL.md` so `omarchy-automation setup --check` passes. Add concise CLI notes in `README.md`.

#### 8. `tests/test_annotate_geom.py` (Create — target ~140 lines)

*   **Type / Scope**: Pure-unit test suite for geometry, SVG parsing, and Minimum Jerk sampling.
*   **Proposed Changes**:
    *   Verify SVG `M/L/H/V/C/S/Q/T/A/Z` parsing including relative commands and degenerate/clamped elliptical arcs ($\lambda > 1$, `rx=0`).
    *   Verify Minimum Jerk monotonicity, exact endpoints ($s(0)=0, s(1)=1$), velocity profile peaking near $\tau = 0.5$, corner splitting (`angle > 35°`), Chaikin smoothing endpoint retention, and `norm` / `window_px` coordinate mapping.

#### 9. `tests/test_annotate_wayscriber.py` (Create — target ~160 lines)

*   **Type / Scope**: Unit tests for Wayscriber tool/palette dispatch, clipboard restore, and abort rollback.
*   **Proposed Changes**:
    *   Verify batch session wraps strokes in a single `--light-draw-on` ... `--light-draw-off` pair.
    *   Verify user `config.toml` custom bindings override defaults and unbound effects fall back to `Ctrl+K` Command Palette (`"Spotlight Tool"`, `"Blur Tool"`, `"Step Marker Tool"`, `"Cycle Arrow Style"`, `"Paste"`).
    *   Verify clipboard save/restore handles empty clipboard (`wl-copy --clear`), non-empty MIME payload (`--no-newline`), and `wl-paste` timeout without raising.
    *   Verify `abort_event` triggers `Escape` -> button/modifier release -> `Ctrl+Z` x `committed_undos` (`0` for `laser`, `1` per stroke/text/paste) -> passthrough/hide, and explicit `whiteboard` / `freeze` exits skip `--light-draw-off` per Question 2.

#### 10. `tests/test_input_exec.py`, `tests/test_daemon_ipc.py`, `tests/test_cli.py` (Modify)

*   **Type / Scope**: Integration & CLI regression tests.
*   **Proposed Changes**:
    *   Update `test_input_exec.py` for delegated `annotate_wayscriber` / `annotate_batch` compatibility.
    *   Add batch RPC coordinate-normalization (`norm`, `fit_box`, `cell`) and `paste` dispatch tests to `test_daemon_ipc.py`.
    *   Add CLI subcommand parsing tests (`run --stdin`, `path`, `poly`, `paste`, `board`, `style`, invalid `--xy` / missing `--image` exit code `2`) to `test_cli.py`.

### Verification Plan

*   **Static Analysis & Linting**: `uv run ruff check scripts tests` (zero errors; confirm all `scripts/*.py` files remain `< 500` lines via `wc -l scripts/*.py`).
*   **Unit & IPC Test Suite**: `uv run pytest -q` across all existing and new test modules (`test_annotate_geom.py`, `test_annotate_wayscriber.py`, `test_cli.py`, `test_daemon_ipc.py`, `test_input_exec.py`, `test_safety.py`, `test_compositor_models_setup.py`, `test_perception.py`).
*   **Skill & Hook Sync**: `omarchy-automation setup && omarchy-automation setup --check` (`skill_in_sync: true`).
*   **Live Wayscriber E2E Verification** (against running `omarchy-automation.service` and `wayscriber.service`, saving/restoring clipboard and leaving screen clean afterward):
    1. Pipe a multi-op `annotate run --stdin` script with `color`, `path` (SVG cubic curve + sharp corner), `poly` (triangle), `arrow`, and `text` over a target window; confirm smooth cursor pacing, `status: ok`, and light passthrough restored (`wayscriber-toolbar` absent, underlying window clickable).
    2. Run `annotate paste --image <temp_png> --cell D4`; verify clipboard pre/post text matches and Wayscriber logs confirm `Pasted external image`.
    3. Trigger abort (`omarchy-automation daemon abort` or simulated abort event during a multi-stroke batch); verify `Escape` + `Ctrl+Z` rollback removes partial strokes cleanly (`undone_steps` matches completed strokes) and screen/session returns clean.

--------------------------------------------------------------------------------

*Drafted with EGM*
