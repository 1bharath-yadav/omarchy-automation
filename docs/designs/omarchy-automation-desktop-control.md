# Omarchy Automation: Accurate Desktop Execution, Grounding & Safety Gates

*   **Author:** 1bharath-yadav
*   **Status:** Proposed
*   **Date:** 2026-12-19

--------------------------------------------------------------------------------

## Overview

`omarchy-automation` is a local desktop control CLI (`AXI`-compliant) that lets any AI agent (Claude Code, Codex, Pi, OpenCode, or custom scripts) operate an Arch Linux + Hyprland (Omarchy) laptop accurately, safely, and without guessing raw screen pixel coordinates.

It builds on the existing AXI CLI in `scripts/cli.py`, keeps Omarchy's native command hierarchy (`omarchy ...`) as the primary control plane (never exposing raw `hyprctl` noise to agents), adds deterministic pointer and keyboard execution (`ydotool` and `wtype`), parses UI screens without AT-SPI2/accessibility APIs using `RapidOCR` + OmniParser `icon_detect_v3` (YOLOv9-E, 281 MB) + spatial-neighbor TOON tables + ASCII spatial layouts + `512×512` zoom-crop fallback, enforces desktop confirmation gates before destructive or consequential actions, and supports immediate abort via double `Esc` or physical user input override. Visual desktop annotations are emitted as structured overlay events for `omaviz` (designed separately).

## The Problem

1. **Existing automation is blind and unsafe:** `omarchy-automation` currently only discovers and runs native `omarchy` commands (`scripts/cli.py`). GUI mouse/keyboard steps (`ydotool` / `wtype`) rely on prompt-only instructions in `SKILL.md` with no screen perception, no verification after clicking, no confirmation prompt before destructive actions, and no abort kill switch.
2. **LLMs mispredict raw `(x, y)` coordinates:** Sending a raw screenshot and asking an LLM to output `(x, y)` pixel coordinates leads to frequent misclicks on dense toolbars, small controls, and multi-window layouts.
3. **AT-SPI2 is excluded and heavy GPU VLMs do not fit everyday laptop budgets:** Relying on AT-SPI2/accessibility trees is explicitly out of scope, while keeping a multi-gigabyte grounding VLM resident in memory is impractical on an Intel Core i5-13500H + integrated GPU / 16 GB RAM laptop alongside browsers and coding agents.
4. **Raw compositor commands waste tokens and cause errors:** Exposing `hyprctl` syntax and raw JSON dumps to LLMs produces brittle shell invocations. Omarchy already organizes desktop operations into clean, agent-readable routes (`omarchy commands --json`), so the automation CLI should extend that surface rather than bypass it.

## Goals

*   **Any-agent AXI CLI interface:** Expose all capabilities through a single AXI-compliant CLI (TOON stdout by default, `--json` option, minimal schemas, `--fields`, structured stdout errors, fast `--version`, content-first home view, and installable session hooks + generated `SKILL.md`) so any agent can invoke it over shell execution.
*   **Omarchy-first, zero raw `hyprctl` exposure:** Route window focus, tiling, workspace layouts, capture, launching, notifications, and OSD calls through `omarchy` routes first, keeping any internal compositor geometry lookups hidden behind clean `omarchy-automation` subcommands.
*   **Non-AT-SPI accurate screen grounding:** Convert screen/window captures into a deterministic ID-indexed TOON table (`id`, `kind`, `label`, `cell`, spatial neighbor context) plus an optional `120×40` ASCII spatial canvas using `RapidOCR` (ONNX) + OmniParser `icon_detect_v3` (YOLOv9-E ONNX/OpenVINO) + `dHash` icon caching + tile diffing, with a `512×512` native-resolution crop fallback when targets are unlabeled or ambiguous.
*   **Hardware-realistic laptop execution:** Run parsing and input cleanly on Intel Core i5-13500H CPU / integrated GPU within 16 GB system RAM without requiring a dedicated CUDA GPU or permanent multi-GB VLM residency.
*   **Enforced safety gates & instant human override:** Require explicit local desktop confirmation in the execution layer (not prompt text) before high-risk actions (`delete`, `send`, `submit`, `purchase`, `sudo`, or user-configured rules), and abort active runs immediately on `Esc` pressed twice or physical mouse/keyboard input.
*   **Overlay-ready event emission:** Emit structured target/action overlay events (target bounds, action type, status) for `omaviz` to render non-focus-stealing screen annotations once `omaviz` adds layer-shell overlay support.

## Non-Goals

*   **Voice control / live audio-video streaming:** Spoken commands, wake words, and real-time audio/video token streaming are excluded.
*   **AT-SPI2 / accessibility tree inspection:** Do not depend on `pyatspi`, AT-SPI DBus trees, or toolkit accessibility flags (`QT_ACCESSIBILITY`).
*   **Resident multi-GB grounding VLMs:** Do not bundle or require 3B–7B vision-language models (`UI-TARS`, `Phi-Ground`, `Florence-2`) as mandatory runtime dependencies.
*   **Implementing `omaviz` layer-shell rendering in this repo:** `omaviz` screen overlay rendering lives in `~/projects/omaviz` and will be covered in its own design doc against the socket/event contract defined here.
*   **Replacing `omp` browser relay:** In-browser DOM work continues to use browser automation where available; `omarchy-automation` handles desktop-level windows, native GUI apps, and fallback clicks.

## Open Questions

*   **Question 1 (i5-13500H runtime backend for `icon_detect_v3`):** Should `icon_detect_v3` (281 MB YOLOv9-E) target OpenVINO (CPU/Intel Iris Xe iGPU) or ONNXRuntime CPU by default, and what input resolution (`640` vs `960`/`1280`) gives the best balance of small-icon recall vs latency on i5-13500H?
*   **Question 2 (Input override detection mechanism on Wayland/Hyprland):** Which low-privilege mechanism (`evdev` read via `input` group vs compositor/socket cursor-delta polling) is cleanest on Arch + Omarchy for detecting physical mouse movement, key presses, and double-`Esc` abort without breaking security boundaries?
*   **Question 3 (Systemd unit cleanup):** The legacy `~/.config/systemd/user/linux-automation.service` still points to the removed `scripts/daemon.py` path and stays in an `activating` loop; should the new safety-guard / parser daemon replace that unit name with `omarchy-automation.service` and disable the old one?

## Critical User Journeys (CUJs)

### CUJ 1: Non-AT-SPI GUI Click & Form Entry Without Raw Coordinates

*   **Given**: A native GUI app (e.g., LibreOffice Calc, GIMP, or a legacy web form) is open on Hyprland, and an agent needs to click an icon button and type into a field.
*   **When**: The agent calls `omarchy-automation observe` (or MCP `observe`), receives a TOON element table + ASCII spatial map with `[14] icon (left of "Search")` and `[15] input "Filter"`, and runs `omarchy-automation act click --target 14` followed by `type --target 15 --text "..."`.
*   **Then**: `omarchy-automation` resolves `[14]` and `[15]` to verified window-relative screen coordinates, emits overlay highlight events, moves/clicks via `ydotool` and types via `wtype`, and returns post-action diff/verification status in TOON without the agent ever guessing raw `(x, y)` coordinates.

### CUJ 2: Destructive Action Confirmation Gate

*   **Given**: An agent has drafted an email reply, staged a file deletion in a file manager, or is about to click a `Send` / `Delete` / `Submit` control.
*   **When**: The agent invokes a gated action (e.g., clicking a target matched as `Send`/`Delete`, pressing `Return` on a confirmation dialog, or running a flagged route).
*   **Then**: The execution layer pauses before injecting the input, presents a desktop confirmation prompt showing the target app, action, and cropped preview/text, and executes only if the human explicitly approves; otherwise it returns a structured cancellation in TOON.

### CUJ 3: Mid-Run Human Takeover / `Esc×2` Abort

*   **Given**: An agent is executing a multi-step desktop sequence (`observe` -> `click` -> `type`).
*   **When**: The user moves the physical mouse, presses a key, or hits `Esc` twice.
*   **Then**: The safety watcher cancels any queued/active pointer or keyboard injection within one tick, clears any active overlay highlight, releases held mouse buttons if dragging, and returns an `aborted_by_user` status to the calling agent.

### CUJ 4: Deterministic Omarchy Window & App Control

*   **Given**: An agent needs to launch or focus an application, tile a floating window, or change workspace layout.
*   **When**: The agent runs `omarchy-automation run "omarchy hyprland focus app" -- kitty` or `omarchy-automation windows` (wrapped cleanly without exposing `hyprctl` flags).
*   **Then**: The command executes deterministically via Omarchy routes / clean wrapper state, reports compact TOON output (exit 0 on idempotent no-op, structured stdout error on invalid arguments), and avoids slow screenshot loops.

--------------------------------------------------------------------------------

## Technical Plan (Architecture)

### System Overview

`omarchy-automation` splits into a **thin, fast-starting AXI CLI** (`scripts/cli.py`) and a **long-lived local user daemon** (`omarchy-automationd` over `$XDG_RUNTIME_DIR/omarchy-automation.sock`). Keeping the CLI thin ensures `--version` and `run` stay instant, while the daemon holds the loaded ONNX/OpenVINO models (`RapidOCR` + `icon_detect_v3`), the SQLite `dHash` icon cache, the tile-diff state, and the active input/abort watcher.

```text
  Any Agent (Claude Code, Codex, Pi, OpenCode)
       │  shell exec (TOON stdout / exit 0,1,2)
       ▼
  omarchy-automation CLI (scripts/cli.py)
       ├──► omarchy <route>            (native window/launch/capture/osd)
       └──► $XDG_RUNTIME_DIR/omarchy-automation.sock  ──► omarchy-automationd
                                                            ├── Perception: grim + tile diff + RapidOCR + icon_detect_v3 + dHash
                                                            ├── Grounding:  ID table (TOON) + 120x40 ASCII + 512x512 crop fallback
                                                            ├── Execution:  ydotool (pointer) + wtype (text/keys) + post-verify
                                                            ├── Safety:     destructive-action gate + Escx2 / input-override watcher
                                                            └── Overlays:   JSON events -> $XDG_RUNTIME_DIR/omaviz.sock (optional)
```

### 1. AXI CLI Surface (`omarchy-automation`)

*   **Home view (no args):** Prints executable path (`~`-collapsed), one-line description, active safety/daemon status, active window summary, and 2–3 next-step hints in TOON.
*   **`commands` & `run`:** Preserves existing Omarchy route discovery (`--group`, `--fields`, `--all`, `--limit`) and literal-argv execution (`run "<route>" -- <args>`).
*   **`windows`:** Lists open windows (`address, app, title, workspace, focused, bounds`) in TOON without exposing raw `hyprctl` flags.
*   **`observe [--window <addr>] [--ascii] [--crop <cell|id>]`:** Captures the active window (or specified window), runs tile diffing + `RapidOCR` + `icon_detect_v3`, and emits:
    *   A compact TOON element table: `id, kind, label, cell, neighbor` (minimal default fields; `--fields` for `box, confidence, dhash`).
    *   Optional `120×40` ASCII spatial canvas (`--ascii`) showing `[id]` tags at proportional `(col, row)` positions.
    *   Optional `512×512` native-resolution PNG crop (`--crop`) saved to `$XDG_RUNTIME_DIR/omarchy-automation/crops/` when an unlabeled cluster is ambiguous.
*   **`act <click|dblclick|drag|scroll|type|press>`:**
    *   `click --target <id>` or `--cell <A1>` (never requires raw `x, y`, though `--xy` remains an explicit escape hatch).
    *   `type --text "..." [--target <id>]` and `press --key "<chord>"` via `wtype` / `ydotool`.
    *   Validates active window identity/bounds before injecting input, emits an `omaviz` target highlight event, executes, and returns post-action diff status.
*   **`setup` / `SKILL.md`:** Idempotent `setup` command to install `SessionStart` hooks (Claude Code, Codex, OpenCode) and a generated `SKILL.md` kept in sync with the CLI.

### 2. Non-AT-SPI Perception & Grounding Pipeline

1.  **Capture & Tile Diffing:** Capture target window/display via `grim`, split into a `16×9` tile grid, and hash each tile (`xxhash`). Unchanged tiles reuse cached detections (`0 ms` repeat inference).
2.  **Dual-Detector Pass:** Run `RapidOCR` (PP-OCRv4 ONNX) and OmniParser `icon_detect_v3` (YOLOv9-E 281 MB exported to ONNX/OpenVINO, `conf=0.15`, class-agnostic NMS `IoU > 0.5`).
3.  **OCR-Priority Merge:** When an OCR box and YOLO box overlap (`IoU > 0.6`), keep the tighter OCR box and promote it to `clickable_text` for accurate center-clicking.
4.  **`dHash` Cache & Spatial Neighbor Enrichment:** Compute a 64-bit `dHash` for remaining unlabeled icon boxes, check SQLite `(dhash, app_class) -> label`, and attach nearest OCR neighbor context (`left of "Search"`) in `<1 ms`—avoiding Florence-2's 1–1.8s latency and label hallucinations.

### 3. Safety Gates & Instant Abort

*   **Destructive Action Gate:** Before `act` executes, a policy check inspects the target label/context and command against gated patterns (`delete`, `remove`, `send`, `submit`, `publish`, `purchase`, `sudo`, `rm -rf`). If matched, `omarchy-automationd` pauses and triggers a desktop confirmation prompt (`omarchy menu select` / `zenity` or `omaviz` prompt); denial or timeout returns `status: cancelled_by_user` with exit code `0` (or `1` if configured strict).
*   **`Esc×2` & Physical Input Override:** A background input watcher monitors for double-`Esc` or physical mouse/keyboard events during an active `act` sequence. On trigger, it immediately cancels queued steps, releases any held `ydotool` mouse buttons (`0x80`), clears `omaviz` highlights, and returns `status: aborted_by_user`.

--------------------------------------------------------------------------------

## Alternatives Considered

### Alternative A: AT-SPI2 / Accessibility Tree Grounding

*   **Pros:** Deterministic widget roles, names, and bounding boxes on standard GTK/Qt apps without OCR or vision inference.
*   **Cons:** Fails on custom-rendered apps, terminals, Electron/canvas widgets without flags, and requires `QT_ACCESSIBILITY` / AT-SPI daemon overhead.
*   **Reason for Rejection:** Rejected by author: AT-SPI2/accessibility is explicitly excluded so the pipeline works uniformly from visual pixels across all Linux apps.

### Alternative B: Resident 3B–7B Grounding VLM (`Phi-Ground-4B`, `UI-TARS-1.5-7B`, `GUI-Actor-3B`)

*   **Pros:** Higher raw accuracy on dense 4K/CAD/IDE icons (`ScreenSpot-Pro` 42%–51.5%) without a separate detector/OCR stage.
*   **Cons:** Requires ~2.8–5.5 GB VRAM/RAM and ~0.4–1.6 s per turn, which is impractical on an Intel Core i5-13500H + integrated GPU / 16 GB RAM laptop running browsers and coding agents.
*   **Reason for Rejection:** Rejected by author: Chosen Option 1 (`RapidOCR` + `icon_detect_v3` + `512×512` crop fallback) keeps memory low while still allowing the calling multimodal agent to inspect crops when needed.

### Alternative C: Full OmniParser v2 with Florence-2 `icon_caption`

*   **Pros:** Automatically generates text captions for unlabeled icons.
*   **Cons:** Batch-captioning 60–120 icons adds ~1.0–1.8 s per frame and frequently produces generic or wrong labels on Arch/Neovim/Waybar/developer glyphs.
*   **Reason for Rejection:** Rejected by author: Replaced with `<1 ms` spatial neighbor context (`left of "Search"`) plus a SQLite `dHash` icon cache and `512×512` crop fallback.

### Alternative D: Raw `hyprctl` + Blind `(x, y)` Pointer Coordinates

*   **Pros:** Minimal code; wraps `hyprctl` and `ydotool` directly.
*   **Cons:** Exposes noisy compositor syntax to LLMs, duplicates Omarchy's own `omarchy hyprland` routes, and forces LLMs to guess raw pixel coordinates.
*   **Reason for Rejection:** Rejected by author: `omarchy-automation` must wrap Omarchy's cleaner command surface and never expose raw `hyprctl` or require raw `(x, y)` guessing.

### Alternative E: Dual CLI + MCP Server

*   **Pros:** Native tool schemas for MCP-only clients.
*   **Cons:** Doubles interface maintenance, schema drift, and daemon lifecycle complexity.
*   **Reason for Rejection:** Rejected by author: Keep `omarchy-automation` strictly CLI-only (AXI/TOON), which any coding agent can invoke via shell execution.

--------------------------------------------------------------------------------

## Non-Functional Requirements

*   **Memory & Compute Budget (Intel Core i5-13500H, 16 GB RAM, integrated GPU):** Model weights (`RapidOCR` PP-OCRv4 ONNX + `icon_detect_v3` YOLOv9-E ONNX/OpenVINO ~281 MB) must stay under 1.2 GB RSS combined in `omarchy-automationd`, with lazy model unloading after configurable idle TTL so browser and coding-agent RAM is preserved.
*   **Input & Safety Latency:** Safety gate policy checks and `Esc×2` / physical input override checks must react within `<20 ms` so active pointer drags or queued keystrokes halt before reaching another target.
*   **Security & Privacy:** Screenshots, `512×512` crops, and `dHash` entries remain local under `$XDG_RUNTIME_DIR` / `$XDG_CACHE_HOME` with `0700` directory permissions; secrets or password fields are never persisted to disk logs.
*   **Graceful Rollback:** Preserving `commands` and `run` routes in `scripts/cli.py` ensures existing `omarchy` automation workflows keep working even if the daemon is stopped (`--no-daemon` or direct `run` path).

--------------------------------------------------------------------------------

## Detailed Implementation Plan

### Implementation Phases & Checkpoints

Execute implementation in four incremental phases, verifying each checkpoint before starting the next:

*   **Phase 1 — Packaging, Models & Perception (`pyproject.toml`, `uv.lock`, `scripts/models.py`, `scripts/perception.py`):** Lock dependencies, download/export `icon_detect_v3` to OpenVINO FP16 IR + `RapidOCR` ONNX, and pass `test_perception.py` on synthetic UI images.
*   **Phase 2 — Compositor, Input & Safety (`scripts/compositor.py`, `scripts/input_exec.py`, `scripts/safety.py`):** Implement Hyprland IPC + `grim` scaling, `ydotool`/`wtype` execution, `rules.toml` gating, and virtual-device-filtered `evdev` / cursor-delta abort; pass `test_safety.py`, `test_input_exec.py`, and compositor unit tests.
*   **Phase 3 — Daemon & Overlay Events (`scripts/daemon.py`, `systemd/omarchy-automation.service`):** Wire the UNIX socket server (`$XDG_RUNTIME_DIR/omarchy-automation.sock`), model idle TTL, `act` lock, and best-effort `omaviz.sock` event emission; pass `test_daemon_ipc.py`.
*   **Phase 4 — AXI CLI, Hook/Skill Sync & Docs (`scripts/omarchy-automation`, `scripts/cli.py`, `scripts/axi_format.py`, `scripts/setup_integrations.py`, `SKILL.md`, `README.md`):** Expose all subcommands, TOON/JSON formatting, `SessionStart` hook registration, `SKILL.md` `--check`, and legacy `linux-automation.service` cleanup; pass `test_cli.py`, `ruff`, `--check`, i5-13500H benchmark, and live E2E smoke test.

### Contracts & Schemas

#### Daemon Socket Wire Protocol (`$XDG_RUNTIME_DIR/omarchy-automation.sock`, `0600`)

Newline-delimited JSON requests `{"id": "<req_id>", "method": "<name>", "params": {...}}` returning `{"id": "<req_id>", "ok": true, "result": {...}}` or `{"id": "<req_id>", "ok": false, "error": {"code": "<err_code>", "message": "<text>", "help": "<cmd>"}}`:

*   `windows`: `params: {"fields"?: [...]}` -> `result: {"count": int, "total": int, "windows": [{"address", "app", "title", "workspace", "focused", "x", "y", "w", "h", "scale"}]}`.
*   `observe`: `params: {"window"?: "<addr>", "ascii"?: bool, "crop"?: "<id|cell>", "fields"?: [...], "limit"?: int}` -> `result: {"window": {...}, "frame_id": str, "count": int, "total": int, "elements": [{"id", "kind", "label", "cell", "neighbor", "box", "confidence", "dhash"}], "ascii_map"?: str, "crop_path"?: str}`.
*   `act`: `params: {"action": "click|dblclick|drag|scroll|type|press", "frame_id"?: str, "window"?: "<addr>", "target"?: int, "cell"?: str, "xy"?: [int, int], "from"?: ..., "to"?: ..., "dir"?: str, "steps"?: int, "text"?: str, "key"?: str, "confirm_token"?: str}` -> `result: {"status": "ok|cancelled_by_user|aborted_by_user", "window": "<addr>", "changed_tiles": int}` (errors: `stale_window`, `unknown_target`, `daemon_busy`, `input_failed`).
*   `safety_status`: `params: {}` -> `result: {"evdev_active": bool, "fallback_mode": "none|cursor_delta", "rules_path": str, "pattern_count": int, "strict_exit": bool}`.
*   `abort`: `params: {}` -> `result: {"aborted": bool, "had_active_run": bool}` (idempotent).

#### Overlay Event Schema (`$XDG_RUNTIME_DIR/omaviz.sock`, best-effort)

Daemon opens a non-blocking connect (`100 ms` timeout) and ignores missing-socket or connection-refused errors:

*   `{"event": "highlight", "x": int, "y": int, "w": int, "h": int, "label": str, "action": str}`
*   `{"event": "status", "state": "observing|acting|waiting_confirm|aborted|idle", "text": str}`
*   `{"event": "clear"}`

#### Safety Rules Config (`$XDG_CONFIG_HOME/omarchy-automation/rules.toml`)

```toml
[gate]
patterns = ["delete", "remove", "send", "submit", "publish", "purchase", "sudo", "rm -rf"]
allow_apps = []
strict_exit = false
prompt_timeout_sec = 30
```

### Target Files to Create or Modify

#### 1. `./pyproject.toml` & `./uv.lock` (Create)

*   **Type / Scope:** Project metadata, pinned `uv` lockfile, and dependency groups.
*   **Proposed Changes:**
    *   Set `requires-python = ">=3.12"` with build metadata (`hatchling`) and `[project.scripts]` (`omarchy-automation = "cli:main"`).
    *   Keep core CLI runtime stdlib-only (`dependencies = []`) and split optional/dependency groups: `[dependency-groups] daemon = ["openvino>=2025.0", "rapidocr-onnxruntime>=1.4", "onnxruntime>=1.20", "pillow>=11.0", "xxhash>=3.5", "evdev>=1.7", "numpy>=2.0"]`, `export = ["huggingface-hub>=0.27", "onnx>=1.17", "torch>=2.5"]`, `dev = ["pytest>=8.3", "pytest-cov>=6.0", "ruff>=0.8"]`.
    *   Configure `[tool.pytest.ini_options]` with `pythonpath = ["scripts"]` and `testpaths = ["tests"]`.
    *   Generate and commit `uv.lock` for reproducible resolution.
*   **Rationale:** Locks OpenVINO (`AUTO:GPU,CPU`) + `RapidOCR` ONNX as the selected runtime while keeping `cli.py` dependency-free and reproducible.

#### 2. `./scripts/omarchy-automation` (Modify)

*   **Type / Scope:** CLI entrypoint wrapper.
*   **Proposed Changes:** Keep `scripts/cli.py`'s existing leaf `--version`/`-v`/`-V` fast path so `cli.main(["--version"])` tests continue to pass, and add the same bare-flag check in `scripts/omarchy-automation` before `from cli import main` so shell calls skip importing `argparse`, `json`, and `subprocess`.
*   **Rationale:** Keeps `--version` startup fast without importing the CLI module graph while preserving unit-test compatibility.

#### 3. `./scripts/cli.py` (Modify)

*   **Type / Scope:** Thin stdlib-only AXI CLI frontend.
*   **Proposed Changes:**
    *   Update `_home()` to show executable path (`~`-collapsed), daemon/safety health, focused window summary, and 2–3 next-step hints.
    *   Add subcommands with exact flags:
        *   `windows [--fields <cols>] [--limit N] [--json]`
        *   `observe [--window <addr>] [--ascii] [--crop <id|cell>] [--fields <cols>] [--limit N] [--json]`
        *   `act click [--target <id> | --cell <A1> | --xy <x,y>] [--window <addr>] [--frame <id>]`
        *   `act dblclick [--target <id> | --cell <A1> | --xy <x,y>] [--window <addr>] [--frame <id>]`
        *   `act drag --from <spec> --to <spec> [--window <addr>] [--frame <id>]` (`<spec>` is `id:<n>`, `cell:<A1>`, or `xy:<x,y>`)
        *   `act scroll --dir <up|down|left|right> --steps <N> [--target <id> | --cell <A1> | --xy <x,y>]`
        *   `act type (--text <str> | --stdin) [--target <id> | --cell <A1>]`
        *   `act press --key <chord> [--target <id> | --cell <A1>]`
        *   `safety status [--json]` and `safety rules [--json]`
        *   `daemon start [--foreground]`, `daemon stop`, `daemon status [--json]`, `daemon abort`
        *   `setup [--claude] [--codex] [--opencode] [--models] [--systemd] [--check]`
    *   Route `windows`, `observe`, `act`, `safety`, and `daemon status`/`abort` over `$XDG_RUNTIME_DIR/omarchy-automation.sock`. When the socket is absent or refused, exit `1` with `error: daemon not running` and `help: Run omarchy-automation daemon start` (or run `observe`/`windows` inline when `--no-daemon` is explicitly passed; keep `commands` and `run` direct over `omarchy`).
    *   Update `AxiParser.error()` to inspect `"--json" in sys.argv` so usage errors (`exit 2`) emit JSON when `--json` is present alongside an invalid flag, and print valid flags for the failing subcommand inline.
*   **Rationale:** Exposes complete, deterministic CLI flag contracts for all desktop actions without leaking raw `hyprctl` syntax or Python tracebacks.

#### 4. `./scripts/axi_format.py` (Modify)

*   **Type / Scope:** Output formatting helpers.
*   **Proposed Changes:**
    *   Extend `to_toon()` to emit multiline string values (such as `ascii_map`) using YAML-style `ascii_map: |` indented lines.
    *   Fix `emit_error()` or remove the unused `exit_code` parameter so error emission and exit status stay consistent.
    *   Add truncation helper for `observe` element lists when `--limit` caps output, pointing to `--limit <total>` and `--crop <id|cell>` (no undefined `--full` flag).
*   **Rationale:** Ensures `observe` spatial canvases and bounded element lists render cleanly in TOON and JSON.

#### 5. `./scripts/daemon.py` (Create)

*   **Type / Scope:** Local user daemon (`omarchy-automationd`).
*   **Proposed Changes:** Bind `$XDG_RUNTIME_DIR/omarchy-automation.sock` (`0600`), handle newline-delimited JSON requests (`windows`, `observe`, `act`, `safety_status`, `abort`), lazy-load perception models on first `observe` and unload after `300 s` idle (`OMARCHY_AUTOMATION_MODEL_TTL`), serialize `act` calls under one `threading.Lock`, emit best-effort events to `$XDG_RUNTIME_DIR/omaviz.sock`, and handle `SIGTERM`/`SIGINT` cleanly.
*   **Rationale:** Eliminates per-call model startup delay and owns the single execution lock, tile-diff state, and abort flag.

#### 6. `./scripts/compositor.py` (Create)

*   **Type / Scope:** Internal Hyprland IPC & screen capture adapter.
*   **Proposed Changes:** Query `$XDG_RUNTIME_DIR/hypr/$HYPRLAND_INSTANCE_SIGNATURE/.socket.sock` directly using `j/clients`, `j/activewindow`, `j/monitors`, and `j/cursorpos`. Capture active/target windows via `grim -g "<x>,<y> <w>x<h>"` using Hyprland logical geometry, and compute exact logical↔physical scale mapping (`px = round((logical_x - mon_x) * scale)` and `logical_x = mon_x + px / scale`, handling non-integer scales such as `1.25` on `eDP-1`). Never print raw Hyprland payloads to CLI stdout.
*   **Rationale:** Keeps `grim` pixel boxes aligned with Hyprland logical coordinates on scaled monitors while hiding compositor internals.

#### 7. `./scripts/perception.py` (Create)

*   **Type / Scope:** Non-AT-SPI screen parsing & grounding engine.
*   **Proposed Changes:**
    *   Hash a `16×9` tile grid (`xxhash`) against the prior frame buffer to skip unchanged tiles.
    *   Run `RapidOCR` (`rapidocr-onnxruntime` PP-OCRv4) and `icon_detect_v3` (OpenVINO `AUTO:GPU,CPU` with `CACHE_DIR=$XDG_CACHE_HOME/omarchy-automation/ov_cache`, `640×640` input, `[1, 5, 8400]` tensor decode, `conf=0.15`, class-agnostic NMS `IoU > 0.5`).
    *   Merge OCR and detector boxes (`IoU > 0.6` keeps the tighter OCR box as `clickable_text`), look up and update the SQLite `dHash` cache (`$XDG_CACHE_HOME/omarchy-automation/icons.db`), attach nearest OCR neighbor context (`left of "Search"`), assign cells `A1`..`H8`, sort in top-to-bottom/left-to-right reading order to assign `[ID]` targets, render the `120×40` `ascii_map`, and write `512×512` PNG crops under `$XDG_RUNTIME_DIR/omarchy-automation/crops/` (`0700`) on `--crop`.
*   **Rationale:** Produces ID-indexed targets in consistent reading order without AT-SPI2 or Florence-2 latency.

#### 8. `./scripts/models.py` (Create)

*   **Type / Scope:** Model downloader and OpenVINO IR export helper.
*   **Proposed Changes:** Implement `omarchy-automation setup --models`: fetch `icon_detect_v3/model.pt` (281 MB) and `icon_detect_v3/LICENSE` from `microsoft/OmniParser-v2.0` (`refs/pr/37`, pinned commit), verify SHA-256 checksums, export static `640×640` ONNX (`opset 17`, `--simplify`) using `MultimediaTechLab/YOLO`'s `export.py` (MIT YOLOv9-E—not `ultralytics`), convert to OpenVINO FP16 IR via `openvino.convert_model` / `ovc`, and store `model.xml` + `model.bin` + `manifest.json` under `$XDG_DATA_HOME/omarchy-automation/models/icon_detect_v3/` (also supporting `--from-dir` for offline pre-exported IR).
*   **Rationale:** Automates the MIT YOLOv9-E export cleanly with checksum verification outside runtime `observe` calls.

#### 9. `./scripts/input_exec.py` (Create)

*   **Type / Scope:** Deterministic pointer and keyboard injector.
*   **Proposed Changes:**
    *   Resolve target IDs/cells to scaled display coordinates; verify the target window address matches and bounds stayed within `<= 4 px` (`stale_window` error, exit `1` on mismatch).
    *   Ensure `YDOTOOL_SOCKET` defaults to `$XDG_RUNTIME_DIR/.ydotool_socket` when unset.
    *   Execute pointer steps via `ydotool mousemove --absolute -- <x> <y>`, `ydotool click 0xC0/0x40/0x80`, and `ydotool mousemove -w -- <dx> <dy>` (never non-existent `ydotool scroll`).
    *   Translate chord strings (e.g., `Ctrl+Shift+C`) to `wtype -M ctrl -M shift -k c -m shift -m ctrl` (supporting `shift`, `capslock`, `ctrl`, `logo`, `win`, `alt`, `altgr` plus `libxkbcommon` key names) and type literal strings via `wtype -- <text>`.
    *   Check the safety abort event before every step and attempt mouse-button release (`ydotool click 0x80`) in `finally` blocks when a drag is interrupted or fails.
*   **Rationale:** Aligns `ydotool`/`wtype` calls with actual system binaries and prevents stuck buttons or stale-window clicks.

#### 10. `./scripts/safety.py` (Create)

*   **Type / Scope:** Safety policy gate & physical input / `Esc×2` abort watcher.
*   **Proposed Changes:**
    *   Load `$XDG_CONFIG_HOME/omarchy-automation/rules.toml` (falling back to built-in defaults) and match pending `act` target labels, neighbor text, and `type`/`press` payloads against `[gate].patterns` unless `app` is in `allow_apps`.
    *   Prompt on desktop using `omarchy menu select "<app>: <action> on <target>?" Approve Cancel` (with `zenity --question --timeout=<sec>` fallback); return `cancelled_by_user` (`exit 0`, or `exit 1` if `strict_exit = true`) on Cancel or timeout.
    *   Run a background `evdev` listener over `/dev/input/event*` during active `act` execution, **explicitly excluding virtual/uinput devices** (`BUS_VIRTUAL` or device name containing `ydotool` / `uinput`) so `ydotool` injections never trigger self-abort; trigger abort on physical pointer/key events or two `KEY_ESC` presses within `400 ms`. Fall back to `j/cursorpos` polling (`> 12 px` logical delta per `50 ms`) if `/dev/input` is unreadable, documenting that fallback detects pointer takeover and CLI `daemon abort` rather than raw keystrokes.
*   **Rationale:** Enforces confirmation and abort checks in the executor without false self-aborts from `ydotool`.

#### 11. `./scripts/setup_integrations.py` (Create)

*   **Type / Scope:** Agent hook installer, `SKILL.md` generator/checker, and systemd installer.
*   **Proposed Changes:**
    *   Register idempotent `SessionStart` hooks using PATH-verified executable paths: Claude Code (`~/.claude/settings.json` `hooks.SessionStart`), Codex (`~/.codex/hooks.json` + `~/.codex/config.toml` `[features].hooks = true`), and OpenCode (`~/.config/opencode/plugins/omarchy-automation.js`).
    *   Generate `./SKILL.md` (static usage guide without live state) from one shared command template and verify freshness via `setup --check`.
    *   Handle `setup --systemd`: if `~/.config/systemd/user/linux-automation.service` exists, run `systemctl --user disable --now linux-automation.service` and remove the legacy unit file, then symlink/install `systemd/omarchy-automation.service` and run `systemctl --user enable --now omarchy-automation.service`.
*   **Rationale:** Provides ambient session-start context across agents, keeps `SKILL.md` in sync, and cleans up any legacy systemd unit safely.

#### 12. `./systemd/omarchy-automation.service` (Create)

*   **Type / Scope:** User systemd service unit.
*   **Proposed Changes:** Define `[Unit]` (`PartOf=graphical-session.target`, `After=graphical-session.target`), `[Service]` (`Type=simple`, `Restart=on-failure`, `RestartSec=2`, `WorkingDirectory=%h/projects/omarchy-automation`, `ExecStart=%h/projects/omarchy-automation/.venv/bin/python %h/projects/omarchy-automation/scripts/daemon.py`, `PassEnvironment=HYPRLAND_INSTANCE_SIGNATURE WAYLAND_DISPLAY XDG_RUNTIME_DIR DBUS_SESSION_BUS_ADDRESS YDOTOOL_SOCKET`), and `[Install]` (`WantedBy=graphical-session.target`).
*   **Rationale:** Runs `omarchy-automationd` under systemd with the Wayland, Hyprland, and `ydotool` environment variables needed for live desktop access.

#### 13. `./SKILL.md` & `./README.md` (Modify)

*   **Type / Scope:** Agent skill and user documentation.
*   **Proposed Changes:** Regenerate `./SKILL.md` (outcome-focused frontmatter, static CLI reference without live state) and update `./README.md` with setup instructions (`uv sync`, `setup --models`, `setup --systemd`, optional `intel-compute-runtime` for Iris Xe FP16 acceleration, `rules.toml`, `Esc×2` abort, and hook vs skill install options).
*   **Rationale:** Aligns user and agent documentation with the implemented CLI and safety model.

#### 14. `./tests/test_cli.py`, `./tests/test_perception.py`, `./tests/test_safety.py`, `./tests/test_input_exec.py`, `./tests/test_daemon_ipc.py`, `./tests/test_compositor_models_setup.py` (Modify / Create)

*   **Type / Scope:** Automated unit and socket test suite (`pytest` + `pytest-cov`).
*   **Proposed Changes:**
    *   Update `test_cli.py` for new subcommands, `--json` propagation in `AxiParser.error()` (`exit 2`), TOON schemas, and `--version` startup latency ceiling (`< 50 ms` relative to bare Python floor).
    *   Create `test_perception.py` covering tile-diff cache hits, OCR-priority IoU merging, `dHash` lookup, spatial neighbor tagging, reading-order ID assignment, `120×40` ASCII placement, and `512×512` crop bounds.
    *   Create `test_safety.py` covering `rules.toml` matching, prompt cancellation/timeout, `Esc×2` `400 ms` window, `ydotool` virtual-device exclusion, and `12 px` cursor-delta fallback.
    *   Create `test_input_exec.py` covering `1.25` monitor scale conversion, `<= 4 px` stale-window rejection, `ydotool mousemove -w` scroll calls, `wtype` chord flags, and cleanup button-release invocation (`0x80`) on mocked failure/abort.
    *   Create `test_daemon_ipc.py` (real UNIX socket round-trips with mocked backends) and `test_compositor_models_setup.py` (Hyprland JSON parsing, SHA-256 checksum rejection, hook JSON/TOML idempotency, and `SKILL.md --check`).
*   **Rationale:** Verifies every module, IPC contract, and safety guard without relying on live mouse/keyboard side effects in unit runs.

### Verification Plan

*   **Unit & Socket Tests:** `uv run pytest --cov=scripts --cov-branch --cov-report=term-missing` across all 6 test files (pass threshold: 100% test pass, >= 85% branch coverage on `perception.py`, `safety.py`, and `cli.py`).
*   **Static Analysis & Sync Check:** `uv run ruff check scripts tests` and `uv run omarchy-automation setup --check`.
*   **On-Device Benchmark (i5-13500H):** Measure `icon_detect_v3` (`640×640` OpenVINO `AUTO:GPU,CPU` with `CACHE_DIR`) + `RapidOCR` cold/warm latency and peak RSS on both 1080p and 1440p Wayland captures (pass thresholds: `< 250 ms` warm parse latency and `< 1.2 GB` daemon RSS).
*   **Live Desktop E2E Smoke Check:** Launch a floating test terminal (`omarchy launch floating terminal with presentation -- ...`) displaying `Approve` and `Delete` test controls; verify `omarchy-automation windows`, `observe --ascii`, `act click --target <id>`, destructive prompt cancellation on `Delete`, `Esc×2` abort mid-drag, and close the test window on cleanup.

--------------------------------------------------------------------------------

<!-- Provenance: Indicates initial structural drafting via EGM. -->

*Drafted with EGM*
