# Live Multipurpose Agent HUD, Stateless Human Steering, and Stabilized Cross-App Control (`omarchy-automation` + `omarchy-hud`)

* **Author:** 1bharath-yadav
* **Status:** Draft
* **Date:** 2026-12-20

--------------------------------------------------------------------------------

## Overview

This design completes non-voice OpenAI Skydive parity across `omarchy-automation` and a standalone multipurpose Quickshell HUD plugin project (`~/projects/omarchy-hud`, evolved and renamed from `~/.config/omarchy/plugins/archer.safety-prompt`). The system establishes three clean boundaries:

1. **Separated Visual Surfaces (Zero `passist` Dependency):** `omarchy-hud` displays non-blocking top-center ambient status/progress pills, safety confirmation prompts, and future extensible prompt/task panels over `omarchy-shell`; Wayscriber (`annotate`) retains click-through pixel-space annotations on application windows; and `omaviz` remains dedicated exclusively to interactive 2D diagrams and 3D cutaway scenes (`draw|add|patch|control|clear|ping`).
2. **Stateless Human Yield & Continuation:** Physical mouse/keyboard input (`evdev`) interrupts active input batches without discarding context—flushing unexecuted actions safely, releasing `_act_lock`, and returning `interrupted_by_user` with `steps_executed`, `remaining_steps`, and a fresh `observe` snapshot so the calling agent resumes from actual screen state, while `Esc x 2` remains an instant hard abort (`aborted_by_user`).
3. **Bounded UI Stabilization & Cross-Window Execution:** `observe --until-stable` waits efficiently via tile hashes (`--stable-ms`, `--poll-ms`, blink immunity) with thread-safe OpenVINO/OCR lifecycle locking, and `act run` clears stale window snapshots across cross-window steps with inline `wait_text` / `expect_change` checks.

## The Problem

Three architectural gaps prevent `omarchy-automation` from matching Skydive's interactive speed, safety, and multi-app reliability on Arch Linux + Hyprland:

1. **Broken `omaviz.sock` Events & Missing Multipurpose HUD Host:** `daemon.py` currently emits `{"event":"status"|"highlight"|"clear"}` JSON lines to `$XDG_RUNTIME_DIR/omaviz.sock`, which `omaviz`'s `SocketServer` rejects or misparses as empty `draw` calls because `omaviz` expects validated scene `op` messages (`draw|add|patch|control|clear|ping`). Meanwhile, the existing top-center Quickshell confirmation UI lives in `~/.config/omarchy/plugins/archer.safety-prompt`, named narrowly around safety prompts rather than serving as a shared multipurpose agent HUD and prompt channel in `~/projects/`.
2. **Unsafe `AbortWatcher` Races & Hard-Abort-Only Interruption:** In `safety.py`, `AbortWatcher.process_evdev_event` fires an abort on the first `Esc` press during `_active_run` before detecting `Esc x 2` (`<= 0.40s`), `input_exec.py` does not mark `wtype` keystrokes as synthetic under remappers like `kanata`, and `_move_abs` updates `_expected_cursor` before cursor motion occurs. Furthermore, physical user intervention yields only a generic `aborted_by_user` with no structured `remaining_steps` or post-interrupt `observe` snapshot for clean agent continuation.
3. **Cross-Window Grounding Bugs & Unbounded Wait Churn:** In `daemon.py`, `act run` merges the top-level `frame_id` into every step, breaking cross-app batches when a step switches `window`. Additionally, `_ttl_loop` can call `perception.unload()` concurrently with active wait polling, and `observe` lacks a settled-screen mode (`--until-stable`) that ignores single-tile cursor blinks without exhausting CPU on PNG encode/decode loops. Finally, `cli.py` (497 lines) and `daemon.py` (489 lines) are both near the project's `< 500`-line file cap and must be modularized before adding new handlers.

## Goals

* **Promote `archer.safety-prompt` to `~/projects/omarchy-hud`:** Create a clean, multipurpose Quickshell plugin repository with a versioned IPC schema supporting both blocking confirmation cards and non-blocking ambient HUD status/loading/step pills, symlinked into Omarchy's plugin directory, and remove broken `{event:...}` emits from `omarchy-automation`.
* **Safe Two-Tier Human Override:** Fix `AbortWatcher` single-`Esc` and synthetic-`wtype` races, keep `Esc x 2` as unconditional `aborted_by_user`, and make non-`Esc` physical input or `daemon pause` yield cleanly with `interrupted_by_user`, `steps_executed`, `remaining_steps`, and a fresh post-interrupt `observe` snapshot.
* **Settled Screen Stabilization & Cross-Window `act run`:** Add thread-safe `PerceptionEngine` model locking, active-observe TTL suppression, `observe --until-stable` (`--stable-ms`, blink tolerance), inline `wait_text` step support in `act run`, and clean `frame_id` reset whenever a step targets a new `window`.
* **Strict Code & Repo Hygiene:** Keep every Python module in `omarchy-automation` below 500 lines (`act_cli.py`, `observe_cli.py`, `hud_client.py`, `run_engine.py`), and hold zero dependencies or references to deprecated `passist`.

## Non-Goals

* Voice/audio barge-in or microphone wake-word steering.
* Unbounded `observe --watch` streaming over single-shot AXI CLI stdout, or hardware video-stream pipelines (`wf-recorder` H.264/multimodal streams).
* Daemon-stored stateful resume cursors (`PausedRunState` / `act resume`) that replay pre-pause coordinates without an agent re-observation check.
* Modifying `~/projects/omaviz/` C++/QML code to act as a transient status HUD, or designing future option-picker / multi-task Quickshell UI layouts inside `omarchy-hud` (deferred to its own later design).

## Open Questions

* **Question 1:** Does Hyprland `0.57.2`'s `hl.layer_rule` `no_screen_share = true` completely omit the `omarchy-hud` Quickshell layer from `grim -g` window captures, or does it blank/occlude top-edge pixels? (Verify empirically during implementation; if `grim` captures or blacks out the strip, hide/collapse the HUD banner or clear the capture strip cleanly around `capture_window()`.)

## Critical User Journeys (CUJs)

### CUJ 1: Non-Blocking Ambient Task Pill Alongside Active `omaviz` Explainer

* **Given:** A user has `omaviz` open displaying a 2D architecture diagram while `omarchy-automation` runs an automated workflow and `omarchy-shell` has `omarchy-hud` loaded.
* **When:** The agent executes `omarchy-automation act run --observe --stdin` across an active application window.
* **Then:** `omarchy-hud` shows a compact, top-center click-through progress pill without stealing keyboard focus or blocking pointer clicks, Wayscriber highlights targeted regions directly over the app when requested, `omaviz`'s open 2D diagram remains untouched (`omaviz.sock` receives no invalid `{event:...}` writes), and destructive commands still trigger the blocking confirmation card.

### CUJ 2: Human Takeover Mid-Batch and Stateless Continuation

* **Given:** `omarchy-automation act run --stdin` is executing step 2 of a 5-step sequence (`click` -> `paste` -> `wait_text` -> `click` -> `press`).
* **When:** The user physically moves the mouse (or invokes pause) because a dialog shifted, adjusts the UI manually, and lets the agent continue.
* **Then:** Pending `act run` steps stop immediately (with any held mouse button released and clipboard restored), `_act_lock` releases, and the CLI returns `status: "interrupted_by_user"`, `steps_executed`, `remaining_steps`, and a fresh `observe` snapshot so the calling agent inspects the updated screen and finishes the task cleanly. Meanwhile, pressing `Esc` twice within `400ms` returns `aborted_by_user` (`strict_exit: true` exit code `1`).

### CUJ 3: Stabilized Observation and Cross-App Workflow Verification

* **Given:** A two-window workflow reads a value from an analytics window (`window A`), switches focus to a spreadsheet (`window B`), pastes data, and triggers recalculation.
* **When:** The agent invokes `observe --until-stable` on `window A` followed by a cross-window `act run --stdin` batch with per-step `window`, `wait_text`, and `expect_change`.
* **Then:** `--until-stable` ignores a 1-tile blinking cursor via bounded stability checks without running redundant OCR on idle frames, `act run` resets stale `frame_id` automatically when switching to `window B`, verifies `wait_text` / `changed_tiles > 0`, and returns the settled target frame cleanly.

--------------------------------------------------------------------------------

## Technical Plan (Architecture)

### 1. System Architecture & Component Separation

Three distinct presentation and control surfaces replace the broken `omaviz.sock` status emits without coupling `omaviz` or deprecated `passist`:

```text
+--------------------+     RPC (UNIX sock)      +------------------------------------------+
| omarchy-automation | -----------------------> | omarchy-automationd (daemon.py < 450 LOC)|
| CLI (<300 LOC)     |                          |  +-- run_engine.py (cross-win + yield)   |
|  +- observe_cli.py |                          |  +-- observe_ops.py (wait/until-stable)  |
|  +- act_cli.py     |                          |  +-- perception.py (RLock + LRU + PPM)   |
|  +- annotate_cli.py|                          |  +-- safety.py (Escx2 abort vs evdev)    |
+--------------------+                          |  +-- hud_client.py (coalescing queue)    |
                                                +------+------------------+----------------+
                                                       |                  |
                     Wayscriber click-through (app)    |                  | omarchy shell hud
                     +------------------------------+--+                  v
                     |                              |     +--------------------------------+
                     v                              |     | ~/projects/omarchy-hud         |
            +-----------------+                     |     | (archer.hud Quickshell plugin) |
            |   Wayscriber    |                     |     |  +- OverlayWindow (Prompt)     |
            | (app highlights)|                     |     |  +- OverlayWindow (Ambient HUD)|
            +-----------------+                     |     +--------------------------------+
                                                    |       namespace: omarchy-hud
            +-----------------+  explicit draw only |       no_screen_share = true
            |     omaviz      | <-------------------+     (omaviz.sock untouched by act)
            | (2D/3D scenes)  |
            +-----------------+
```

### 2. Multipurpose `~/projects/omarchy-hud` Plugin & Client (`hud_client.py`)

* **Standalone Plugin Repository:** Move/rename `~/.config/omarchy/plugins/archer.safety-prompt` into `~/projects/omarchy-hud` (`manifest.json` id: `archer.hud`, symlinked at `~/.config/omarchy/plugins/archer.hud`, keeping a clean deprecation/migration path from `archer.safety-prompt`).
* **`ShellIpc { target: "hud" }` Schema (Extensible for Multi-Agent Use):**
  * `prompt(payloadJson)` / `cancel(id)` / `result(id)`: Blocking confirmation card (`OverlayWindow`, `WlrKeyboardFocus.Exclusive`, masked to `card` item) keeping exact atomic result-file writes in `$XDG_RUNTIME_DIR/omarchy-hud/` (or `omarchy-automation/`). Accepts extensible `kind` metadata so future prompt/select/task modules can share the same plugin bus without breaking `confirm_desktop_action`.
  * `banner(payloadJson)` / `clearBanner(source)`: Non-blocking ambient pill (`OverlayWindow`, `WlrLayer.Overlay`, `WlrKeyboardFocus.None`, `WlrLayershell.namespace: "omarchy-hud"`, `mask: Region {}` when passive or `Region { item: hudPill }` for an optional Stop button). Payload keys: `{ "source": "automation", "state": "observing|acting|waiting|interrupted|error", "text": str, "step": int?, "total": int?, "ttlMs": int }` (auto-expires via `ttlMs`, bounded e.g. 5000ms for transient states).
  * `ping()` / `status()`: Readiness and current banner/prompt state inspection.
* **Hyprland Capture Isolation:** Add a standalone sourced rule `~/.config/hypr/omarchy-hud.lua` (with clean uninstall in `setup_integrations.py`) applying `hl.layer_rule({ match = { namespace = "^omarchy-hud$" }, no_screen_share = true, no_anim = true, blur = false })` so `grim` omits the HUD pill from desktop captures while remaining visible to the user.
* **Non-Blocking Coalescing Sender (`scripts/hud_client.py`):** Replaces `emit_omaviz_event` in `daemon.py`. Uses a 1-slot background worker thread (`latest_banner` overwrites pending unsent updates) calling `omarchy shell hud banner` / `clearBanner` with short timeouts so `act` and `observe` hot paths never block on shell IPC, and gracefully no-ops if `omarchy-shell` is stopped. `omaviz.sock` is never written to by `daemon.py`.

### 3. Hardware Override, Race Fixes & Stateless Continuation (`safety.py`, `input_exec.py`, `run_engine.py`)

* **`AbortWatcher` Two-Channel Split (`safety.py`):**
  * Replace the single `abort_event` trigger path with two orthogonal `threading.Event` flags:
    1. `abort_event`: Armed exclusively by `Esc x 2` within `esc_window_sec` (`0.40s`, tracked across active runs and CLI `daemon abort`).
    2. `interrupt_event`: Armed during `_active_run` by physical non-`Esc` key presses (`ev_type == 1, ev_value != 0, ev_code != ESC_CODE`, skipping `kanata`/passthrough synthetic keys), physical pointer motion (`ev_type == 2, abs(ev_value) >= 2`), cursor-delta fallback (`fallback_mode == "cursor_delta"`), or CLI `daemon interrupt` / HUD stop button.
  * Fix single-`Esc` bug: pressing `Esc` once records `_last_esc_ts` without firing the generic `ev_type == 1` handler; only a second `Esc` within `0.40s` triggers `abort_event` (single `Esc` alone can be ignored or configured separately, preventing premature kill of `Esc x 2`).
* **Synthetic Key & Cursor Ordering (`input_exec.py`):**
  * Call `self._mark_synthetic(KEY_CODES, ttl_sec)` *before* `wtype` key/paste/press invocations so remappers forwarding keycodes do not self-trigger `interrupt_event`.
  * Update `self._on_cursor_move((x, y))` immediately *after* `move_cursor` / `ydotool mousemove` finishes (avoiding false delta triggers on `_run_cursor_poll`).
  * Ensure intra-step unwind: `drag` releases left button (`0x80`) and `_paste_text` restores prior clipboard in `finally:` on both `abort_event` and `interrupt_event`.
* **Stateless Continuation (`run_engine.py`):**
  * `_handle_act` delegates `act run` loops to `run_engine.execute_run(...)`. On `interrupt_event` (checked between steps and inside waits), execution stops cleanly, releases `_act_lock`, captures a fresh compact `observe` snapshot of the current window (best-effort if window still exists), and returns:
    `{ "status": "interrupted_by_user", "steps_executed": k, "remaining_steps": steps[k:], "changed_tiles": total, "frame_id": ..., "elements": [...] }` (exit code `0`).
  * On `abort_event`, returns `{ "status": "aborted_by_user", "steps_executed": k, "strict_exit": ... }` without re-observing (exit code `1` when `strict_exit = true`).

### 4. Fast PPM Polling, `--until-stable`, Locking & Cross-Window `act run`

* **Fast Uncompressed `grim -t ppm` Capture (`compositor.py`):**
  * Add `capture_window_rgb(win)` returning a NumPy `(H, W, 3)` uint8 array by invoking `grim -t ppm -g "<x>,<y> <w>x<h>" -` and slicing after the 3-line `P6` header (`~3-8ms` vs `~45-90ms` PNG compression). `tile_hashes(image)` accepts either `PIL.Image.Image` or `np.ndarray` directly, constructing `Image.fromarray` only when dirty tiles trigger OCR/OpenVINO or `--crop`.
* **Bounded `--until-stable` (`observe_ops.py`, `observe_cli.py`):**
  * Extend `capture_with_wait` with `until_stable: bool`, `stable_ms: int = 300`, `poll_ms: int = 80`, `blink_tiles: int = 1`: polls `capture_window_rgb` + `tile_hashes`, tolerating at most `blink_tiles` oscillating cursor tiles if all other tiles remain static for `stable_ms`, then runs `PerceptionEngine.parse` once on the settled frame (`timed_out: bool` returned).
* **Thread-Safe Model Lifecycle (`perception.py`, `daemon.py`):**
  * Protect `_get_ocr`, `_get_detector`, `parse`, and `unload` in `PerceptionEngine` with a `threading.RLock`.
  * Track `_active_observes` refcount in `AutomationService` so `_ttl_loop` skips `unload()` while `observe` / wait loops run, and bound `_prev_hashes`/`_prev_elements` to an LRU of at most 16 window keys.
* **Cross-Window `act run` (`run_engine.py`):**
  * When a step in `steps` sets `"window"` to a different address than the batch default, drop any inherited parent `frame_id` automatically (requiring that step to either specify its own `"frame_id"`, target by `"cell"`/`"xy"`, or precede itself with `"action": "observe"` / `"action": "wait_text"`).
  * Support inline `"action": "wait_text"` (`text`, `timeout_ms`, `window`) and `"action": "observe"` (`window`, `find`, `region`, `until_stable`) steps so multi-window flows update snapshots mid-batch.

### 5. Module Extraction (`< 500` Lines / File Target)

* `scripts/cli.py` (< 220 lines): thin top-level parser + dispatcher (`commands`, `run`, `windows`, `safety`, `daemon`, `setup`) delegating to `observe_cli.py`, `act_cli.py`, and `annotate_cli.py`.
* `scripts/observe_cli.py` & `scripts/act_cli.py` (< 180 lines each): subcommand registration and flag-to-RPC parameter translation.
* `scripts/daemon.py` (< 320 lines): RPC server, lifecycle, `FrameSnapshot` LRU cache, and thin dispatch into `run_engine.py` and `observe_ops.py`.
* `scripts/run_engine.py` (< 220 lines): cross-window step loop, HUD banner updates, inline `observe`/`wait_text`, and stateless `interrupted_by_user` continuation builder.
* `scripts/hud_client.py` (< 110 lines): thread-safe coalescing client for `omarchy shell hud`.

--------------------------------------------------------------------------------

## Alternatives Considered

### Alternative A: Dual-Window `LayerShellQt` HUD Inside `~/projects/omaviz`

* **Pros:** Keeps 2D/3D explainer rendering and automation status pills in one Qt 6 binary with typed NDJSON socket replies over `$XDG_RUNTIME_DIR/omaviz.sock`.
* **Cons:** Forces `LayerShellQt` build and packaging dependencies onto `omaviz`, introduces tricky `xdg_toplevel` vs `zwlr_layer_surface_v1` lifecycle separation inside `main.cpp`/`ViewerWindow.qml`, and requires running or autostarting an always-on `omaviz` HUD background process.
* **Reason for Rejection:** Rejected by author: a standalone multipurpose Quickshell plugin (`~/projects/omarchy-hud`) reuses the always-running `omarchy-shell` host with its own schema and rules so other agents can share prompts, loading states, and future task/option UIs while keeping `omaviz` cleanly scoped to diagrams and 3D cutaways.

### Alternative B: Stateful Daemon Pause Cursor (`PausedRunState` + `act resume`)

* **Pros:** Lets a human click Pause, adjust a single control, and click Resume directly on the HUD without waiting for another AI agent turn when screen pixels outside the target did not shift.
* **Cons:** Requires daemon cursor persistence, `paused_run_pending` lock conflict handling, and frame re-grounding logic; any human click, scroll, focus change, or edit during pause risks stale coordinates or double-submitting a step the user already completed manually.
* **Reason for Rejection:** Rejected by author: stateless interruption (`interrupted_by_user` returning `steps_executed`, `remaining_steps`, and a fresh post-interrupt `observe` snapshot) matches closed-loop computer-use designs cleanly without fragile cursor reconciliation.

### Alternative C: Unbounded `observe --watch` NDJSON Streaming & Copied SVG Diagram Builders

* **Pros:** Continuously pushes frame deltas on an open stream and reuses static diagram compilation scripts locally inside `omarchy-automation`.
* **Cons:** Breaks `rpc_client.py`'s single-request/single-response UNIX socket model and AXI one-shot CLI semantics, burns CPU on continuous full-frame polls, and duplicates `omaviz`'s built-in theme and SVG rendering.
* **Reason for Rejection:** Rejected by author / ergonomics (`egm-zoom-out` & `egm-readiness`): bounded `observe --until-stable` with fast PPM hashing provides clean screen stabilization in a single CLI call, and `omarchy-hud` + `omaviz` cover HUD banners and diagrams without copying deprecated `passist` code.

--------------------------------------------------------------------------------

## Non-Functional Requirements

* **Latency & CPU Budget:** Uncompressed `grim -t ppm` polling avoids PNG zlib overhead (~3–8ms capture vs ~45–90ms PNG); OpenVINO/RapidOCR runs only when `dirty_tiles` exceeds the `blink_tiles` threshold.
* **Safety & Concurrency:** `AbortWatcher` separates `Esc x 2` hard abort (`<= 400ms`) from non-`Esc` physical interruption (`interrupt_event`), unwinds held buttons and clipboard state in `finally:`, and synchronizes `PerceptionEngine` load/parse/unload under `threading.RLock`.
* **Modularity & Rollback:** Every `.py` module in `omarchy-automation` stays strictly below 500 lines (`cli.py`, `daemon.py` split cleanly); `omarchy-hud` uses a standalone symlink + sourced `omarchy-hud.lua` rule so rollback removes the symlink, plugin ID entry, and `require("hypr.omarchy-hud")` without touching `/usr/share/omarchy/`.

--------------------------------------------------------------------------------

## Detailed Implementation

### Phase 1: Multipurpose `~/projects/omarchy-hud` Plugin & System Wiring

1. **Create repository `/home/archer/projects/omarchy-hud/`** (migrated and evolved from `/home/archer/.config/omarchy/plugins/archer.safety-prompt/`):
   * **Create `/home/archer/projects/omarchy-hud/manifest.json`**: Set plugin `id` to `"archer.hud"`, `name` to `"Omarchy Agent HUD"`, `keepLoaded: true`, and `entryPoints.panel` to `"AgentHud.qml"`. Rationale: Establishes a multipurpose plugin identity instead of `safety-prompt` for shared cross-agent use.
   * **Create `/home/archer/projects/omarchy-hud/AgentHud.qml`**: Host `ShellIpc { target: "hud" }` exposing versioned methods:
     * `prompt(payloadJson)` / `cancel(requestId)` / `result(requestId)` (blocking top-center confirmation card with `OverlayWindow` focused mode `WlrKeyboardFocus.Exclusive` and atomic JSON decision write).
     * `banner(payloadJson)` / `clearBanner(source)` (non-blocking top-center status/loading pill on a second `OverlayWindow` with `shownLayer: WlrLayer.Overlay`, `shownKeyboardFocus: WlrKeyboardFocus.None`, `WlrLayershell.namespace: "omarchy-hud"`, `mask: Region {}` unless interactive stop control enabled, and `ttlMs` auto-expiry).
     * `status()` / `ping()` for agent liveness and state inspection.
     * *Rationale:* Separates blocking modal focus from passive ambient overlays while leaving extensible `kind` slots for future option-selector/task-list components.
   * **Create `/home/archer/projects/omarchy-hud/PromptCard.qml`** (refactored from `SafetyCard.qml`) & **`/home/archer/projects/omarchy-hud/StatusPill.qml`** + copy **`i18n/`** translations: Preserves keyboard shortcuts (`Esc`/`Enter`) and countdown bar on prompt cards while adding compact pill layout (`state` dot, concise text, optional `step/total` badge).
   * **Create `/home/archer/projects/omarchy-hud/scripts/verify_ipc.sh` (or QML smoke check)**: Verifies `omarchy shell hud ping`, `banner`/`clearBanner`, and `prompt`/`cancel` file round-trips.
2. **Omarchy Shell & Hyprland Config Wiring (User Config Only — Never Edit `/usr/share/omarchy/`)**:
   * **Create symlink `/home/archer/.config/omarchy/plugins/archer.hud`** -> `/home/archer/projects/omarchy-hud`.
   * **Modify `/home/archer/.config/omarchy/shell.json`**: Register `{"id": "archer.hud"}` in `"plugins"` alongside (during transition) or replacing `{"id": "archer.safety-prompt"}`.
   * **Create `/home/archer/.config/hypr/omarchy-hud.lua`** and **Modify `/home/archer/.config/hypr/hyprland.lua`**: Add `require("hypr.omarchy-hud")` defining `hl.layer_rule({ name = "omarchy-hud-overlay", match = { namespace = "^omarchy-hud$" }, no_screen_share = true, no_anim = true, blur = false })`, then validate via `hyprctl reload` and `hyprctl configerrors`. Empirically verify `grim -g` capture invisibility on Hyprland `0.57.2` (solving Open Question 1).

### Phase 2: `omarchy-automation` HUD Bridge, Hardware Override Fixes & Wait/Run Engine

3. **Create `/home/archer/projects/omarchy-automation/scripts/hud_client.py`** (< 110 lines):
   * Implements a non-blocking single-slot coalescing background worker calling `omarchy shell hud banner` and `clearBanner` (using `subprocess.run` with short timeouts), gracefully no-oping if `omarchy-shell` is unavailable.
   * Replaces all calls to `emit_omaviz_event` in `daemon.py` (`omaviz.sock` is no longer touched).
4. **Modify `/home/archer/projects/omarchy-automation/scripts/safety.py`**:
   * Update `_confirm_via_shell_plugin` to call `omarchy shell hud prompt` first, falling back to `safety-prompt`, then `omarchy menu select` / `zenity` if `omarchy-shell` is not loaded.
   * Split `AbortWatcher` signals into `abort_event` (armed strictly on `Esc x 2` within `esc_window_sec` or manual abort) and `interrupt_event` (armed during `_active_run` on physical non-`Esc` `EV_KEY` / `EV_REL >= 2` or `cursor_delta` fallback), eliminating the bug where the first `Esc` press fired immediate abort before a second `Esc` could be detected.
   * Support `trigger_interrupt()` cleanly alongside `trigger_abort()`.
5. **Modify `/home/archer/projects/omarchy-automation/scripts/input_exec.py`**:
   * Mark synthetic `wtype` key codes via `self._mark_synthetic(...)` before `wtype` text/chord/`_paste_text` invocations so key remappers do not trigger false `interrupt_event`s.
   * Update `self._on_cursor_move((x, y))` immediately *after* pointer displacement finishes in `_move_abs`.
   * Check both `abort_event` and `interrupt_event` inside `execute` loops (`drag`, `wait` helpers) with `finally:` cleanup releasing mouse `0x80` and restoring clipboard; return `{"status": "interrupted_by_user"}` vs `{"status": "aborted_by_user"}`.
6. **Modify `/home/archer/projects/omarchy-automation/scripts/compositor.py` & `/home/archer/projects/omarchy-automation/scripts/perception.py`**:
   * Add `capture_window_rgb(win)` using `grim -t ppm -g ... -` -> NumPy `(H, W, 3)` array (and keep `capture_window(win)` returning `PIL.Image` cleanly).
   * Update `tile_hashes` in `perception.py` to accept both `PIL.Image.Image` and `np.ndarray`; wrap `PerceptionEngine._get_ocr`, `_get_detector`, `parse`, and `unload` in `threading.RLock`, and cap `_prev_hashes`/`_prev_elements` to an LRU of 16 windows.
7. **Modify `/home/archer/projects/omarchy-automation/scripts/observe_ops.py`**:
   * Add `until_stable`, `stable_ms`, `poll_ms`, and `blink_tiles` support to `capture_with_wait`, polling `capture_window_rgb` + `tile_hashes` without invoking OCR/YOLO until non-blinking tiles stay settled for `stable_ms` (or timeout/interrupt).
   * If Open Question 1 empirical testing shows `no_screen_share` blanks or leaks in `grim`, call `hud_client.clear_banner()` or suppress banner before `capture_window` calls inside `observe_ops.py`.
8. **Create `/home/archer/projects/omarchy-automation/scripts/run_engine.py`** (< 220 lines):
   * Implements cross-window `act run` execution: tracks active step window, resets inherited batch `frame_id` whenever a step specifies a different `"window"`, supports inline `"action": "observe"` and `"action": "wait_text"` steps, emits coalesced `hud_client` progress banners (`step/total`), and on `interrupt_event` releases control cleanly and returns `status: "interrupted_by_user"`, `steps_executed`, `remaining_steps`, and a fresh post-interrupt `observe` snapshot.

### Phase 3: CLI Extraction (< 500 Lines/File), Docs & Verification

9. **Create `/home/archer/projects/omarchy-automation/scripts/observe_cli.py`** (< 160 lines) & **`/home/archer/projects/omarchy-automation/scripts/act_cli.py`** (< 180 lines) and **Modify `/home/archer/projects/omarchy-automation/scripts/cli.py`** (< 260 lines) & **`/home/archer/projects/omarchy-automation/scripts/daemon.py`** (< 340 lines):
   * Move `observe` parser/handler (including `--until-stable`, `--stable-ms`, `--blink-tiles`) into `observe_cli.py` and `act` parser/handler into `act_cli.py`.
   * Add `daemon interrupt` alongside `daemon abort`; update `daemon.py` with `_active_observes` refcount guarding `_ttl_loop` model unloading, delegate `_handle_act` runs to `run_engine.py`, and remove `emit_omaviz_event` / `omaviz_sock` coupling.
10. **Modify `/home/archer/projects/omarchy-automation/scripts/setup_integrations.py`, `/home/archer/projects/omarchy-automation/SKILL.md`, & `/home/archer/projects/omarchy-automation/README.md`**:
    * Add `setup --hypr` (optional idempotent installer/uninstaller for `omarchy-hud.lua`) and update `render_skill_md()` with `--until-stable`, `wait_text`/`observe` batch steps, `interrupted_by_user` semantics, and `daemon interrupt`; run `omarchy-automation setup` + `setup --check`.
11. **Modify/Create Tests**:
    * Update `/home/archer/projects/omarchy-automation/tests/test_daemon_ipc.py` (replace `omaviz.sock` assertions with fake `HudClient` assertions, test `interrupted_by_user` `remaining_steps`, cross-window `frame_id` reset, and TTL lock safety).
    * Update `/home/archer/projects/omarchy-automation/tests/test_safety.py` & `tests/test_input_exec.py` (single-`Esc` vs `Esc x 2` ordering, non-`Esc` `interrupt_event`, synthetic `wtype` masking, post-move cursor update, mid-drag/paste interrupt unwind).
    * Update `/home/archer/projects/omarchy-automation/tests/test_perception.py` & `tests/test_cli.py` (`capture_window_rgb` PPM parsing, `--until-stable` blink-tile tolerance, `observe_cli`/`act_cli` flags, `daemon interrupt`, `setup --check`).
    * Run full verification loop: `uv run ruff check scripts tests`, `uv run pytest -q`, `wc -l scripts/*.py` (all `< 500`), `omarchy-automation setup --check`, `hyprctl configerrors`, and live E2E HUD banner + `Esc x 2` / physical interrupt check.
