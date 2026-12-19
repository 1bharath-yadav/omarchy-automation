# Skydive Completion: Interactive Steering HUD, Cropped Perception, Paced Execution, and Audit Log

* **Author:** 1bharath-yadav
* **Status:** Draft
* **Date:** 2026-12-20

--------------------------------------------------------------------------------

## Overview

This design closes the remaining non-voice gaps between our current `omarchy-automation` + `omarchy-hud` stack and OpenAI Skydive's interactive desktop experience:

1. **Interactive Desktop Steering HUD (`~/projects/omarchy-hud` + Daemon Inbox):** Add a selectively clickable **Stop/Interrupt** button, expandable text field (`WlrKeyboardFocus.OnDemand`), drag positioning, and a Hyprland toggle shortcut to `omarchy-hud`, connected to a TTL-bounded steering inbox inside `omarchy-automationd` (`steer` / `steering_note`) so typed mid-task corrections reach any CLI agent without stealing target app context or spawning conflicting agent processes.
2. **Dirty-Region Cropped OCR & Icon Detection (`omarchy-automation`):** Replace unconditional full-frame `RapidOCR` + `YOLOv9-E` re-inference when only localized screen regions change with `4x`-downscaled frame differencing, padded halo crops, and core-zone border filtering so static areas reuse cached detections without clipping labels at crop edges.
3. **Configurable `act` Speed Presets & Safety Audit Log (`omarchy-automation`):** Add `deliberate`, `balanced`, and `fast` execution pacing for pointer motion and typing (`rules.toml` + CLI `--speed` override), record gated/executed runs to a bounded `$XDG_STATE_HOME/omarchy-automation/audit.jsonl` log, and clean up legacy `archer.safety-prompt` and `passist` Hyprland bindings.

## The Problem

Four concrete usability and efficiency gaps remain after commit `0d1914d` (`omarchy-automation`) and `6ead92a` (`omarchy-hud`):

1. **Display-Only HUD Requires Terminal Switching for Steering:** `StatusPill.qml` is currently 100% click-through (`mask: Region {}`) with no visible Stop button or expandable prompt input. Interrupting or redirecting a misbehaving automation batch requires pressing keys blindly or switching workspaces back to the terminal—which dismisses transient menus/popovers in the target app.
2. **Full-Frame Inference Cost on Localized UI Updates:** Currently, changing even 2 tiles (e.g., typing into a cell or opening a small menu) triggers full-resolution `RapidOCR` and `640x640` `YOLOv9-E` inference over the entire window inside `PerceptionEngine.parse()`.
3. **No `act` Action Speed Pacing:** While `annotate` supports human-paced trajectories via `sample_minimum_jerk`, `act` teleports pointer clicks immediately (`_move_abs`) and hardcodes an 8-segment `drag`, offering no `deliberate` / `balanced` / `fast` cadence setting.
4. **No Persistent Action Audit Trail & Legacy Config Clutter:** Safety gate decisions and executed steps have no structured local audit log, `~/.config/omarchy/shell.json` still loads legacy `archer.safety-prompt`, and `~/.config/hypr/bindings.lua` still retains deprecated `passist` keybindings alongside active tools.

## Goals

* **Interactive Click-Through HUD Steering:** Allow clicking Stop or toggling an expandable text box inside `omarchy-hud` (`SUPER + H` or configured toggle shortcut) to interrupt an active run immediately and queue a TTL-bounded `steering_note` delivered on the agent's very next `act`/`observe` call.
* **Localized Dirty-Region Perception:** Re-run `RapidOCR` and `YOLOv9-E` only on padded dirty crops (falling back to full-frame when dirty area exceeds a threshold or initial capture has no cache), cutting per-step latency on localized updates while keeping element IDs and labels unclipped.
* **Configurable `act` Pacing & Audit Log:** Support `deliberate`, `balanced`, and `fast` pacing in `rules.toml` and `act` calls, and append structured decision/run events to a bounded `audit.jsonl` file.
* **Config Hygiene:** Remove `archer.safety-prompt` from `~/.config/omarchy/shell.json`, clean deprecated `passist` bindings in `~/.config/hypr/bindings.lua`, and keep every `.py` module in `omarchy-automation` below 500 lines.

## Non-Goals

* Voice/microphone capture, audio barge-in, or spoken replies.
* Direct LLM hosting inside Quickshell or spawning background agent CLIs from the HUD (`Option B`).
* Unbounded screen recording streams (`wf-recorder` H.264/PipeWire video pipelines).
* Multi-option wizard/task-board QML cards inside `omarchy-hud` (keep Option C / future selector slots clean in schema, defer full selector UI to its own task).

## Open Questions

* **Question 1:** When `WlrKeyboardFocus.OnDemand` expands the `TextField` in `AgentHud.qml` on Hyprland `0.57.2`, does collapsing back to `WlrKeyboardFocus.None` restore focus immediately to the previously focused app window cleanly without closing active app popups? (Verify live on Hyprland during Phase 1 testing.)

## Critical User Journeys (CUJs)

### CUJ 1: Mid-Task HUD Steering Without Leaving the Target App

* **Given:** An agent is executing an `act run` batch on a browser or spreadsheet while `StatusPill.qml` shows step progress at top-center (`WlrKeyboardFocus.None`, click-through except on the pill's Stop/Edit controls).
* **When:** The user clicks the pill's Stop button or presses the HUD toggle shortcut, types `"pick the second column instead"`, and presses `Enter`.
* **Then:** `omarchy-hud` dispatches `daemon steer --interrupt --text ...`, `omarchy-automationd` halts unexecuted steps immediately with button/clipboard cleanup and stores the `steering_note` (30s TTL), and both the aborted/interrupted response and any immediate subsequent `act`/`observe` call surface `steering_note` so the agent pivots in the same conversation without spawning a new process or switching workspaces.

### CUJ 2: Fast Localized Grounding After Small UI Mutations

* **Given:** Window `0x1` already has cached elements from a prior `observe` call.
* **When:** Typing into one input field or toggling a small menu changes < 25% of the screen area, and `observe` (or `act --observe`) runs next.
* **Then:** `PerceptionEngine` computes padded dirty crops covering the changed region + `64x32` halo, runs `RapidOCR` + `YOLOv9-E` only on those crops, drops cropped fragments whose centers fall outside each crop's inner core zone, replaces overlapping cached boxes, and returns updated elements in reading order with full window coverage.

### CUJ 3: Deliberate Action Speed & Safety Audit Trail

* **Given:** `[gate]` / `[execution]` in `rules.toml` sets `action_speed = "balanced"` (or `--speed deliberate` is passed to `act`).
* **When:** The agent clicks a button or runs a `delete` confirmation gate.
* **Then:** Cursor movement follows a bounded minimum-jerk curve at the requested speed while checking `abort_event` / `interrupt_event` per step, and the gate outcome (`allowed` / `cancelled_by_user`) plus action summary is written to `$XDG_STATE_HOME/omarchy-automation/audit.jsonl`.

--------------------------------------------------------------------------------

## Technical Plan (Architecture)

### 1. System Architecture & Component Boundaries

```text
  [Global Keybind: SUPER+H]
             |  omarchy shell hud toggleInput
             v
+--------------------------------------+
| ~/projects/omarchy-hud (archer.hud)  |
|  - StatusPill.qml:                   |
|     - Compact bar: status + Stop btn |
|     - Expandable TextField (OnDemand)|
|  - mask: Region { item: pillItem }   |
+------------------+-------------------+
                   | Process: omarchy-automation daemon steer (--interrupt) --text "..."
                   v
+--------------------------------------------------------------+
| omarchy-automationd (daemon.py < 460 LOC)                    |
|  +- steering.py (SteeringInbox TTL=30s + audit.jsonl logger) |
|  +- perception.py + dirty_crops.py (4x absdiff + halo + NMS) |
|  +- input_exec.py (fast/balanced/deliberate minimum-jerk)    |
|  +- run_engine.py (delivers steering_note on interrupt/next) |
+--------------------------------------------------------------+
```

### 2. Interactive `omarchy-hud` Controls & Selectively Masked Surface

* **Expandable `PanelWindow` (`AgentHud.qml` & `StatusPill.qml`):**
  * Keep `bannerOverlay` permanently sized to hold collapsed or expanded heights (`implicitHeight: Style.space(120)`), `anchors.top: true`, `color: "transparent"`, `WlrLayershell.exclusionMode: ExclusionMode.Ignore`, `WlrLayershell.namespace: "omarchy-hud"`.
  * Set `mask: Region { item: pillItem }` when `bannerVisible || inputOpen` (empty `Region {}` when fully hidden). Only the compact pill or Stop button receives pointer clicks; all surrounding area stays click-through.
  * Toggle `WlrLayershell.keyboardFocus`: `WlrKeyboardFocus.None` when displaying status (`inputOpen == false`), switching to `WlrKeyboardFocus.OnDemand` only while `inputOpen == true` (`Qt.callLater(() => promptField.forceActiveFocus())`). Pressing `Esc` or submitting returns focus to `WlrKeyboardFocus.None`.
  * Expose `toggleInput()` / `openInput()` / `closeInput()` on `ShellIpc { target: "hud" }`.
  * Allow dragging horizontally along the top screen edge (offset stored in `AgentHud.qml`) and include a compact Stop (`×`) button + Edit (`✎`) icon in `StatusPill.qml` that run `omarchy-automation daemon interrupt` or `daemon steer --interrupt --text "<text>"` via Quickshell `Process`.

### 3. Daemon Steering Inbox & Audit Logger (`scripts/steering.py`, < 120 LOC)

* **Thread-Safe `SteeringInbox`:** Stores at most the latest pending steering note `(text, created_at, seq)` with `ttl_sec = 30.0`.
  * `daemon steer [--no-interrupt] --text "..."` (or `--stdin`): pushes `text` into inbox, triggers `watcher.trigger_interrupt()` when interrupting (also cancelling active sleep loops in `run_engine.py`), and updates the HUD pill (`"Steering queued"`).
  * `consume()` hook at entry of `AutomationService.observe_snapshot` and `_handle_act`, plus inside `run_engine`'s `interrupted_by_user` builder: any unconsumed, non-expired `steering_note` is attached directly to the JSON/TOON response (`steering_note: "..."`) so the active agent pivots on its very next step without opening a new CLI session.
* **Bounded `AuditLogger`:** Writes compact NDJSON lines (`ts`, `event`, `app`, `action`, `target`, `status`, `rule`) to `$XDG_STATE_HOME/omarchy-automation/audit.jsonl`, rotating `audit.jsonl` -> `audit.jsonl.1` when size exceeds `512 KiB`. Covers confirmation prompts (`confirm_allow`, `confirm_cancel`), interrupts/aborts, and `act` outcomes.

### 4. Dirty-Region Cropped OCR & Icon Detection (`scripts/dirty_crops.py`, < 140 LOC)

* **Padded Connected-Component Crops (`extract_padded_dirty_crops`):**
  * Retain previous RGB NumPy frames per `window_key` inside `PerceptionEngine._prev_rgb` (same 16-window LRU as `_prev_hashes`/`_prev_elements`).
  * When cached `elements` exist and `dirty_tiles` changed `1..N` tiles representing `< 35%` of total frame area, compute a `4x` downscaled `cv2.absdiff`, threshold (`> 15`), dilate with a horizontal kernel `(24, 12)` to fuse adjacent characters in a line, extract bounding boxes, add halo padding (`pad_x = 64, pad_y = 32` clamped to frame bounds), and merge overlapping rectangles.
  * If total merged crop area exceeds `50%` of the frame, fall back cleanly to single-pass full-frame inference.
* **Core-Zone Filtering & Stale Cache Replacement:**
  * Run `ocr.detect(crop)` and `detector.detect(crop)` per merged crop, map detections back to full-window pixels, discard fragments whose centers fall inside a `12px` crop border (unless that crop edge coincides with the window boundary), invalidate previously cached elements overlapping each crop's inner core zone (`IoU > 0.3` or center inside core), append the new detections, apply IoU/reading-order deduplication (`enrich_neighbors`, `sort_reading_order`), and refresh `_prev_rgb` + `_prev_hashes`.

### 5. Configurable Action Speeds & System Config Hygiene (`input_exec.py`, `safety.py`)

* **Action Speed Presets (`fast` | `balanced` | `deliberate`):**
  * Read default `action_speed` from `[gate]` (or `[execution]`) in `~/.config/omarchy-automation/rules.toml` (`"fast"` default for backward compatibility), overridable via `omarchy-automation act <subcmd> --speed ...` or per-step JSON `"speed"`.
  * When `speed` is `balanced` or `deliberate`, interpolate cursor travel from current pointer (`cursor_fn()`) to target via existing `sample_minimum_jerk` from `annotate_geom.py` (checking `abort_event`/`interrupt_event` per segment), and use paced `drag` step counts (`balanced`: 14 steps, `deliberate`: 24 steps).
* **Hyprland & Shell Cleanup:**
  * Remove `"archer.safety-prompt"` from `~/.config/omarchy/shell.json` once `archer.hud` handles all prompts.
  * Replace legacy `passist` bindings in `~/.config/hypr/bindings.lua` (`SUPER + H` -> `omarchy-shell hud toggleInput`, `SUPER + SHIFT + ESCAPE` -> `omarchy-automation daemon abort`).

--------------------------------------------------------------------------------

## Alternatives Considered

### Alternative A: Fixed-Grid Tile Slicing for Cropped Inference

* **Pros:** Uses existing `16x9` `tile_hashes` coordinates directly with zero `cv2` contour/dilation logic.
* **Cons:** Slicing directly along fixed grid edges cuts multi-word button labels and icons in half across tile borders, causing OCR truncation and missed icon detections.
* **Reason for Rejection:** Padded macro-region connected components (`64x32` halo + `12px` core-zone border filtering) keep whole buttons/text lines intact inside one crop while dropping boundary fragments cleanly.

### Alternative B: Separate Steering Daemon Socket Inside `omarchy-hud`

* **Pros:** Lets external scripts subscribe directly to `omarchy-hud` for text prompts without calling `omarchy-automationd`.
* **Cons:** Duplicates socket management inside QML/Process wrappers and forces `omarchy-automation` to poll another daemon before executing steps.
* **Reason for Rejection:** Rejected by author (`Option A`): routing `steer` directly into `omarchy-automationd` via CLI/UNIX RPC keeps cancellation atomic with `interrupt_event` and preserves session continuity across any coding agent.

--------------------------------------------------------------------------------

## Non-Functional Requirements

* **Focus Safety:** `bannerOverlay` stays `WlrKeyboardFocus.None` unless the user explicitly expands the text field (`WlrKeyboardFocus.OnDemand`) and immediately restores `WlrKeyboardFocus.None` on submit/`Esc`.
* **Perception Accuracy Guard:** Cropped OCR/YOLO runs only when cached frames exist and merged dirty crops stay `<= 50%` of frame area; otherwise full-frame inference runs automatically.
* **Modularity:** Every `.py` module under `scripts/` remains `< 500` lines (`daemon.py` < 470, `perception.py` < 420, `input_exec.py` < 450, `steering.py` < 130, `dirty_crops.py` < 150).

--------------------------------------------------------------------------------

## Detailed Implementation

### Phase 1: Interactive `~/projects/omarchy-hud` Controls & Desktop Cleanup

1. **Modify `/home/archer/projects/omarchy-hud/StatusPill.qml`**:
   * Add horizontal drag handle, clickable **Stop** button (`×` when running), **Edit/Steer** toggle button (`✎`), and collapsible `TextField` row below the pill bar (`inputOpen` state), styled with `Commons.Color` and `Style`. Rationale: Enables single-click interrupt and mid-task text steering without leaving the target app.
2. **Modify `/home/archer/projects/omarchy-hud/AgentHud.qml`**:
   * Resize `bannerOverlay` height to hold expanded input (`implicitHeight: Style.space(120)`), keep `shown: root.bannerVisible || root.inputOpen || root.opened == false && root.pinVisible`, set dynamic `mask: Region { item: pillItem }` when visible (empty `Region {}` otherwise), switch `WlrLayershell.keyboardFocus` cleanly (`root.inputOpen ? WlrKeyboardFocus.OnDemand : WlrKeyboardFocus.None`), add `toggleInput()`, `openInput()`, `closeInput()` on `ShellIpc { target: "hud" }`, and launch Quickshell `Process` (`omarchy-automation daemon interrupt` / `omarchy-automation daemon steer --interrupt --text <val>`) on Stop/Submit.
   * Update `/home/archer/projects/omarchy-hud/scripts/verify_ipc.sh` to verify `toggleInput` / `closeInput` + `status` JSON cleanly.
3. **Modify `/home/archer/.config/omarchy/shell.json` & `/home/archer/.config/hypr/bindings.lua`**:
   * Remove legacy `{"id": "archer.safety-prompt"}` from `shell.json`.
   * Replace `passist-ctl` bindings at lines 64-67 of `bindings.lua` with `SUPER + H` (`omarchy-shell hud toggleInput`) and `SUPER + SHIFT + ESCAPE` (`omarchy-automation daemon abort`), then verify with `hyprctl reload && hyprctl configerrors` and test `WlrKeyboardFocus.OnDemand` restoration live (resolving Open Question 1).

### Phase 2: Steering Inbox, Audit Log, Cropped Perception & `act` Speed Pacing

4. **Create `/home/archer/projects/omarchy-automation/scripts/steering.py`** (< 130 lines):
   * Implement `SteeringInbox` (`push(text, ttl_sec=30.0)`, `consume()`, `peek()`) and `AuditLogger` (`log(event, **fields)` appending compact NDJSON to `$XDG_STATE_HOME/omarchy-automation/audit.jsonl` with `512 KiB` rotation).
5. **Create `/home/archer/projects/omarchy-automation/scripts/dirty_crops.py`** (< 150 lines):
   * Implement `extract_padded_dirty_crops(prev_rgb, curr_rgb, scale=4, pad_x=64, pad_y=32, max_area_ratio=0.50)` and `merge_crop_detections(cached_elements, crops_with_results, img_size, border_px=12, iou_thresh=0.5)`. Rationale: Preserves unclipped labels and icons across dirty boundaries without modifying `grounding_layout.py` complexity.
6. **Modify `/home/archer/projects/omarchy-automation/scripts/perception.py`**:
   * Store LRU-bounded `_prev_rgb` alongside `_prev_hashes`/`_prev_elements`; when `dirty_tiles` hits between `0 < len(dirty) <= max_dirty_tiles` (e.g., `<= 35%` of `144` tiles) and crops fit `max_area_ratio <= 0.50`, invoke `dirty_crops` to run OCR/YOLO per crop and merge into cached elements; otherwise run full-frame inference cleanly.
7. **Modify `/home/archer/projects/omarchy-automation/scripts/safety.py` & `/home/archer/projects/omarchy-automation/scripts/input_exec.py`**:
   * Extend `SafetyPolicy` in `safety.py` to load `action_speed` (`fast|balanced|deliberate`, default `fast`) from `[gate]` / `[execution]` in `rules.toml`.
   * Add optional `speed: str = "fast"` and `cursor_fn` to `InputExecutor` in `input_exec.py`, reusing `sample_minimum_jerk` from `annotate_geom.py` for `balanced` (`normal`) and `deliberate` (`slow`) pointer travel and paced `drag` interpolation while honoring `abort_event`/`interrupt_event` per segment.
8. **Modify `/home/archer/projects/omarchy-automation/scripts/daemon.py` & `/home/archer/projects/omarchy-automation/scripts/run_engine.py`**:
   * Attach `SteeringInbox` and `AuditLogger` to `AutomationService`; handle RPC `method == "steer"` (`text`, `interrupt=True`), surface `steering_note` on `observe_snapshot`, `_handle_act`, and `execute_run` interrupted/completed results, log confirmation/act/interrupt audit entries, and pass configured `--speed` (or policy default) into `InputExecutor.execute`.

### Phase 3: CLI Flags, Docs & Tests

9. **Modify `/home/archer/projects/omarchy-automation/scripts/act_cli.py`, `scripts/cli.py`, `scripts/setup_integrations.py`, & `SKILL.md`**:
   * Add `--speed {fast,balanced,deliberate}` on `act` (`click`, `dblclick`, `drag`, `scroll`, `run`), add `omarchy-automation daemon steer [--no-interrupt] (--text ... | --stdin)`, include `action_speed` in `safety rules`, update `render_skill_md()`, and run `omarchy-automation setup`.
10. **Update Tests (`tests/test_perception.py`, `tests/test_input_exec.py`, `tests/test_daemon_ipc.py`, `tests/test_cli.py`, `tests/test_safety.py`)**:
    * Test `extract_padded_dirty_crops` + `PerceptionEngine` cropped incremental cache updates (`crop_calls` vs full-frame fallback).
    * Test `SteeringInbox` TTL expiry, `daemon steer` + `steering_note` injection on next `act`/`observe`, and `AuditLogger` rotation.
    * Test `balanced` / `deliberate` multi-segment `InputExecutor` pointer motion + interrupt safety, `safety rules` `action_speed`, and `omarchy-hud` live Stop/Expand toggle + focus return.
    * Verify full `uv run ruff check scripts tests`, `uv run pytest -q`, `wc -l scripts/*.py`, `setup --check`, and `verify_ipc.sh`.
