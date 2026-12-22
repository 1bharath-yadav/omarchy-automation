# Multipurpose Notch HUD and AXI CLI (`omarchy-hud`)

*   **Author:** 1bharath-yadav
*   **Status:** Proposed
*   **Date:** 2026-12-20

--------------------------------------------------------------------------------

## Overview

`omarchy-hud` (`~/.config/omarchy/plugins/archer.hud`) is upgraded from a split status pill and confirmation prompt into one top-bezel-attached morphing notch plugin paired with a standalone Agent eXperience Interface (AXI) CLI (`omarchy-hud`). Any local agent, script, or systemd job can drive four visual notch cards plus a keyboard-first option selector over a shared schema:

1. **Unified Status, Loading & Checklist Card** (Images 1 & 3): Left circular agent orb with ring animation, headline + subtitle, Stop/Pause button, expandable inline steer bar, bottom progress indicator, and optional collapsible checklist rows (`done` / `active` / `pending` / `error`) with a single action button.
2. **Safety & Review Confirm Gate Card** (Image 2): Top-flush amber-bordered notch with app/source context, action summary, `Cancel [esc]` and `Allow [↵]` pills, countdown bar (`fail-closed`), and `250ms` mount input lockout.
3. **Command Bar & Multi-Task Hub Drawer** (Image 4): Expanded command/steer pill (`WlrKeyboardFocus.OnDemand`) above a horizontal strip of compact 3-token task tiles (`status dot`, `short title`, `status tag` + waiting-prompt badge).
4. **Option Selector Card** (Capability A): `1`–`4` numbered choice rows with `Enter`/`Esc` shortcuts and an optional highlight callback for visual disambiguation on screen.
5. **Multipurpose AXI CLI (`omarchy-hud`)** (Capability B): Standalone Token-Oriented Object Notation (TOON) CLI (`--json` flag, `--version` fast path, synchronous `confirm` and `select` exit codes, and idempotent `status`/`checklist`/`task` mutations).

## The Problem

1. **Split Surfaces & Single-Backend Coupling**: Currently [StatusPill.qml](../../StatusPill.qml) and [PromptCard.qml](../../PromptCard.qml) render as separate QML windows driven by ad-hoc JSON strings over `omarchy shell hud ...`. Other CLI tools, background services, or agents cannot show checklists, option menus, or parallel task progress without building custom IPC payloads.
2. **Wayland Layer-Shell Focus & Mask Hazards**: Animating `mask: Region { item: pillItem }` directly while resizing causes Hyprland `wl_surface.set_input_region` re-commits every frame, which risks clipped edge clicks. Dropping `WlrKeyboardFocus.OnDemand` back to `None` near the top screen edge can also leave the underlying app window unfocused unless previous focus is tracked and restored cleanly.
3. **Card Preemption Races & Accidental Keystrokes**: Without priority tiers (`P0` Confirm > `P1` Choice > `P2` Pinned Hub > `P3` Status/Checklist) and a brief mount lockout, passive status updates can clobber blocking safety prompts or capture a trailing `Enter` press intended for an earlier step.
4. **Binary-Only User Interaction**: Current prompts support only binary `Allow`/`Cancel` or free-text steering; agents cannot ask structured 2–4 option questions directly from the notch.

## Goals

*   Deliver one top-flush morphing notch surface (`topLeftRadius: 0`, `topRightRadius: 0`) powered by a fixed-size `PanelWindow` and decoupled `inputHitbox` mask across all card modes.
*   Implement the four card modes cleanly: unified Status/Checklist card, fail-closed Confirm gate, 3-token Multi-Task Hub drawer, and 1–4 keyboard Option Selector.
*   Enforce 4-tier priority preemption (`P0..P3`), monotonic `seq`/`ttl_ms` expiry, `250ms` prompt mount lockout, and Hyprland active-window focus restoration on dismiss.
*   Ship a modular `omarchy-hud` AXI CLI (`< 250` lines per module) outputting TOON by default (`--json` escape hatch) with sub-50ms `--version` startup and synchronous blocking `confirm`/`select` exit codes.
*   Keep full backward compatibility with existing `omarchy-automation` IPC methods (`prompt`, `cancel`, `result`, `banner`, `clearBanner`, `openInput`, `closeInput`, `toggleInput`, `status`, `ping`).

## Non-Goals

*   Hover-to-Peek pointer expansion (defers hover-bounce/flicker risks; explicit `SUPER + H` toggle and click controls handle expansion cleanly).
*   3-Anchor Auto-Dodge sliding across the monitor edge (existing horizontal drag handles occlusion; keeping the surface centered avoids full-width transparent layer masking).
*   Dedicated Driver's Seat Paused window card (paused/interrupted states render inline inside Card 1 via `state: "paused"` + `Resume`/`Steer` controls).
*   Voice/audio waveform capture inside QML or direct LLM hosting inside Quickshell.

## Open Questions

*   *(No blocking open questions; Option 1 `omarchy-shell` IPC + atomic JSON files is locked below, and `select` stays backend-agnostic by returning the chosen option to the caller rather than coupling directly to `omarchy-automation` annotate.)*

## Critical User Journeys (CUJs)

### CUJ 1: Unified Active Task & Checklist Notification

*   **Given:** A script or agent runs multi-step setup (`setup`, `build`, or GUI run) while the user works in another window.
*   **When:** It invokes `omarchy-hud checklist --id setup --title "Environment Setup" --steps '[...]' --cta "Open Settings"`.
*   **Then:** The top notch expands smoothly (`OutCubic`) with zero keyboard grab (`WlrKeyboardFocus.None`), displaying the left orb, step rows (`done` green ring, `pending` amber ring, `active` blue pulse), and optional CTA button; when `Stop` is clicked or TTL expires, it collapses without stealing window focus.

### CUJ 2: Blocking Safety Confirm Gate Over Background Updates

*   **Given:** The user has the Multi-Task Hub drawer (`P2`) open or a background script is updating Status (`P3`).
*   **When:** `omarchy-hud confirm --app mail --title "Send to Jev?" --timeout-sec 30` runs (`P0`).
*   **Then:** The notch preempts immediately with an amber border, snapshots the focused Hyprland window, engages a `250ms` key lockout before arming `Esc`/`Enter`, stashes Hub state underneath, returns exit `0` (`allow`) or `1` (`cancel`/`timeout` fail-closed), restores Hub/focus cleanly, and prints TOON/JSON decision output.

### CUJ 3: Keyboard-First Disambiguation via Option Selector

*   **Given:** An agent detects multiple matching UI buttons or git branches and needs a user choice.
*   **When:** It invokes `omarchy-hud select --title "Which Export button?" --option "1:Top bar (Chrome)" --option "2:Sidebar (PDF)"`.
*   **Then:** The selector card displays numbered pill rows (`1`–`4`); pressing `2` or clicking row 2 selects option 2 cleanly, returns `omarchy-hud select` exit `0` with structured choice output, and restores keyboard focus to the previous window.

### CUJ 4: Multipurpose Command Bar & Parallel Task Hub (`SUPER + H`)

*   **Given:** Multiple background jobs (`tasks[]`) have registered status via `omarchy-hud task set --id api --label "Rate-limit /chat" --state working`.
*   **When:** The user presses `SUPER + H` (or clicks the compact notch).
*   **Then:** The notch reveals the floating command/steer pill (`WlrKeyboardFocus.OnDemand`) above the horizontal row of compact task tiles; submitting text routes steering or commands without losing app context, and clicking a tile waiting on a `P0`/`P1` prompt promotes that prompt directly.

--------------------------------------------------------------------------------

## Technical Plan (Architecture)

### 1. System Architecture & Data Flow

```text
  Any Agent / CLI / Script (`omarchy-automation`, `omp`, bash, systemd)
             |
             v   `omarchy-hud <cmd> [flags] [--json]`
+-----------------------------------------------------------------------+
| CLI Boundary (`cli/omarchy-hud`, Python)                              |
|  - Leaf `--version`/`-v`/`-V` fast path before loading CLI graph      |
|  - Schema validation, fail-loud flags, TOON serialization on stdout   |
|  - Blocking waiter for `confirm` (allow|cancel|timeout) & `select`    |
+------------------------------------+----------------------------------+
                                     |  `omarchy-shell hud <fn> <json>` + runtime prompt_<id>.json
                                     v
+-----------------------------------------------------------------------+
| Quickshell Plugin (`~/.config/omarchy/plugins/archer.hud`)            |
|  - `AgentHud.qml`: P0..P3 Priority Router, seq/TTL pruning,           |
|    250ms prompt mount lockout, Hyprland focus snapshot/restore        |
|  - Fixed-size `PanelWindow` (`transparent`, `mask: Region` on         |
|    unanimated `inputHitbox` Item)                                     |
|  - `NotchShell.qml` -> (`StatusCard` [with optional Checklist] |      |
|    `ConfirmCard` | `SelectCard` | `HubDrawer`)                        |
+-----------------------------------------------------------------------+
```

### 2. Fixed-Window Hitbox & Hyprland Focus Isolation

*   **Fixed `PanelWindow` (`AgentHud.qml`)**: Allocate `PanelWindow` once at maximum drawer dimensions (`implicitWidth: Style.space(620)`, `implicitHeight: Style.space(260)`), `anchors.top: true`, `margins.top: 0`, `color: "transparent"`, `WlrLayershell.layer: WlrLayer.Overlay`, `WlrLayershell.exclusionMode: ExclusionMode.Ignore`, `WlrLayershell.namespace: "omarchy-hud"`.
*   **Decoupled `inputHitbox` (`Region`)**: Bind `mask: Region { item: hitbox }` where `hitbox` is an invisible `Item` centered inside `PanelWindow` (`width = Math.max(notch.width, targetWidth) + pad`, `height = Math.max(notch.height, targetHeight) + pad` when expanding; shrinks only after size animations settle, collapsing to `0x0` when hidden). This avoids re-committing clipped regions per frame and eliminates Wayland buffer reallocations during transitions.
*   **Focus Snapshot & Restoration**: Before raising `WlrKeyboardFocus.OnDemand` (Command Bar CTA, Confirm, or Selector), read `hyprctl activewindow -j` once via `Process` and store `lastWindowAddress`. When leaving keyboard-active modes, drop `WlrKeyboardFocus` to `WlrKeyboardFocus.None` first, wait one tick (`20ms`), and refocus `address:<lastWindowAddress>` unless the user focused a different client window.

### 3. Priority Lattice, Preemption & Anti-Stale Guards

All active views resolve deterministically through a two-slot controller (`activeModal` queue + `backgroundState`) inside `AgentHud.qml`:

| Priority | Slot / Card | Preemption Rule | Focus Mode |
| --- | --- | --- | --- |
| `P0` | **Confirm Gate** (`confirm`) | Preempts all cards immediately; stashes active `P2`/`P3` underneath until resolved | `OnDemand` (`Esc` / `Enter` + buttons) |
| `P1` | **Option Selector** (`select`) | Queues behind `P0`; preempts `P2`/`P3` | `OnDemand` (`1`–`4`, `Esc`, `Enter`) |
| `P2` | **Hub Drawer** (`hub` / `inputOpen`) | Pinned when opened by `SUPER + H` or click; incoming `P3` updates update task tiles cleanly | `OnDemand` (Command Bar) |
| `P3` | **Unified Status / Checklist** (`status`, `checklist`, `loading`) | Updates in place by monotonic `seq`; auto-expires via `ttl_ms` | `None` |

*   **Monotonic `seq`, `request_id` & `ttl_ms`**: Out-of-order `P3` packets with lower `seq` for the same `source` are dropped. Task tiles and passive banners carry explicit `ttl_ms` so dead processes clean themselves up.
*   **`250ms` Mount Input Lockout**: When a `P0` Confirm or `P1` Selector mounts, keyboard accelerators (`Enter`, `Esc`, `1`–`4`) ignore keypresses for `250ms` so a trailing keystroke from the previous action cannot mis-trigger the new prompt.
*   **Fail-Closed Countdown**: Confirm timers never auto-allow; expiry finalizes as `timeout` -> non-zero exit code. Hovering or focusing pauses timer progress cleanly only for non-destructive info states, while blocking prompts keep explicit manual resolution.

### 4. Card Components & Visual Contract (`components/`)

*   **`NotchShell.qml`**: Top-flush surface (`topLeftRadius: 0`, `topRightRadius: 0`, `bottomLeftRadius: Style.space(20)`, `bottomRightRadius: Style.space(20)`), reactive theme background (`Util.alpha(Commons.Color.popups.background, 0.96)`), thin semantic border (subtle surface border when idle/active, `Commons.Color.warning` when `confirm`, `Commons.Color.urgent` on error), `200ms OutCubic` size morph, and `60ms` delayed content opacity fade.
*   **`AgentOrb.qml`**: `34px` circular emblem on left edge with animated circular ring/pulse colored by state (`accent` working, `warning` paused/confirm, `muted` idle, green done).
*   **`StatusCard.qml` (Unified Execution, Loading & Checklist — Images 1 & 3)**: Single header row (`AgentOrb` + bold title + muted `step`/`subtitle` + `Stop`/`Resume` pill + `Edit` toggle) + thin bottom progress bar (linear fraction `0..1` or indeterminate pulse when `progress < 0`) + optional `steps[]` checklist (`status`: `done` | `active` | `pending` | `error`) + optional `cta` pill button (`label`, `id`) returning a `cta:<id>` event when clicked.
*   **`ConfirmCard.qml` (Image 2)**: App/source kicker, bold question text, optional short detail line, `Cancel [esc]` and accent `Allow [↵]` pill buttons, linear amber countdown bar.
*   **`SelectCard.qml` (Option Selector — Capability A)**: Header + up to 4 clickable numbered pill rows (`1`–`4` badge + label + optional secondary hint) + `Cancel [esc]` + optional highlighted target index returned in structured output.
*   **`HubDrawer.qml` (Image 4)**: Collapsed top notch badge + floating command/steer input bar (`"Type command or steer… Super+H"`) + horizontal scrollable strip of 3-token task chips (`status dot`, `short title`, `status text` + waiting prompt indicator dot). Submitting command text emits `omarchy-automation daemon steer --interrupt` (default) or invokes an explicit registered handler (`onCommand`).

### 5. Multipurpose AXI CLI (`cli/omarchy-hud`)

*   **Zero-Import Fast Path**: `cli/omarchy-hud` handles `-v`, `-V`, `--version` from a leaf module (`version.py`) before importing `argparse`, IPC, or formatting code.
*   **TOON Default & `--json`**: Emits TOON on stdout (status mutations return single-line idempotent acknowledgement; lists emit `count` / `total` / `helps`; errors emit structured `error:` + `help:` on stdout with non-zero exit).

| Command | Mode | Exit Codes |
| --- | --- | --- |
| `omarchy-hud` (no args) | Inspect live HUD card & active task tiles | `0` ok, `1` shell unreachable |
| `omarchy-hud status --title ... [--step 2 --total 5 --progress 0.4 --source ...] [--ttl-ms 5000]` | Non-blocking `P3` status/loader update | `0` ok |
| `omarchy-hud checklist --title ... --steps-json ... [--cta-label ...]` | Non-blocking `P3` status + checklist | `0` ok |
| `omarchy-hud confirm --title ... [--subtitle ...] [--allow Allow --cancel Cancel --timeout-sec 30]` | Blocking `P0` modal | `0` allow, `1` cancel/timeout |
| `omarchy-hud select --title ... --option "id:Label" [--option ...]` | Blocking `P1` 1–4 selector | `0` picked, `1` cancel/timeout |
| `omarchy-hud task set|done|clear --id ... [--title ... --state working|ready|warn|info]` | Update Image 4 Hub task strip | `0` ok (idempotent clear/done) |
| `omarchy-hud hub open|close|toggle` | Toggle Hub + Command Bar focus | `0` ok |
| `omarchy-hud clear [--source ...]` | Clear non-blocking `P3` card (idempotent) | `0` ok |

### 6. Selected IPC Transport (`omarchy-shell` IPC + Runtime JSON Result Files)

*   `cli/omarchy-hud` sends `ShellIpc` commands via `omarchy-shell hud <method> <json>` (matching [AgentHud.qml](../../AgentHud.qml) and `omarchy-automation`), while blocking `confirm` and `select` calls await atomic writes to `$XDG_RUNTIME_DIR/omarchy-hud/prompt_<id>.json` (`20ms` stat poll / `inotify`) with explicit fail-closed timeout cleanup.

## Alternatives Considered

### Alternative A: Dedicated `omarchy-hud-d` Unix Socket Daemon + QML `Socket` Client

*   **Pros:** Sub-millisecond blocking RPC latency and daemon-side task state surviving shell reloads.
*   **Cons:** Introduces a second resident background daemon, a systemd user unit, and socket reconnect/reconciliation state inside QML.
*   **Reason for Rejection:** Rejected by author (`option 1`): keeping Quickshell `ShellIpc` + atomic runtime JSON result files eliminates daemon/reconnect complexity while remaining fast enough for human-paced prompts and status updates.

### Alternative B: Resizing `PanelWindow` + Animating `mask: Region { item: pill }` Directly

*   **Pros:** Minimal code with no separate `inputHitbox` item.
*   **Cons:** Resizing the Wayland layer surface allocates buffers during transitions and forces per-frame `wl_surface.set_input_region` commits, risking dropped trailing clicks along rounded edges mid-animation.
*   **Reason for Rejection:** Replaced by a fixed-size transparent `PanelWindow` combined with an unanimated `inputHitbox` that expands immediately and shrinks after transitions finish.

### Alternative C: Hover-to-Peek, 3-Anchor Auto-Dodge, and Standalone Paused Card

*   **Pros:** Automatic hover previews, top-edge coordinate avoidance, and a dedicated takeover screen.
*   **Cons:** Hover-to-Peek causes pointer-bounce flicker near top browser tabs; 3-Anchor Auto-Dodge requires full-width layer masking when horizontal drag + `SUPER + H` already handle occlusion; a separate Paused card duplicates `StatusCard` controls.
*   **Reason for Rejection:** Deferred/folded from Neon evaluation (`A + B` scope): `Option Selector` + `AXI CLI` deliver broader multipurpose utility without Wayland hover/edge hazards, while `paused` renders inline inside `StatusCard`.

### Alternative D: Flat `currentCard` Enum Without Priority Preemption

*   **Pros:** Single state variable inside `AgentHud.qml`.
*   **Cons:** Background `status` or `checklist` ticks silently overwrite an active `confirm` prompt or pinned Hub drawer.
*   **Reason for Rejection:** Replaced by the 4-tier priority queue (`P0` Confirm > `P1` Selector > `P2` Hub > `P3` Status/Checklist) + `250ms` modal mount lockout.

--------------------------------------------------------------------------------

## Non-Functional Requirements

*   **File Modularity:** Keep every QML component and Python module strictly below `250` lines cleanly separated by responsibility (`components/` and `cli/`).
*   **Focus & Input Safety:** Maintain `WlrKeyboardFocus.None` unless a modal or Command Bar is active; snapshot/restore Hyprland `lastWindowAddress` on dismiss; enforce `250ms` keyboard mount lockout on `P0`/`P1`.
*   **Shell Hot-Reload Survival:** Atomic writes (`prompt_<id>.json.tmp` -> `prompt_<id>.json`) and idempotent IPC methods keep shell reloads safe without orphaned locks or zombie processes.

--------------------------------------------------------------------------------

## Detailed Implementation

1.  **Create [components/NotchShell.qml](../../components/NotchShell.qml)** (`< 120` lines):
    *   Implement the shared top-bezel-attached notch frame (`topLeftRadius: 0`, `topRightRadius: 0`, `bottomLeftRadius: Style.space(20)`, `bottomRightRadius: Style.space(20)`), reactive `Commons.Color.popups.background` surface, thin semantic border (`subtle`, `warning`, `urgent`, `accent`), `200ms OutCubic` width/height morph animations, `60ms` content fade delay, and horizontal drag signal (`draggedDelta(dx)`). Rationale: Eliminates duplicated container geometry and animation timing across all four card views.
2.  **Create [components/AgentOrb.qml](../../components/AgentOrb.qml)** (`< 90` lines):
    *   Implement the `34px` left circular orb with semantic ring state (`working` animated blue pulse, `confirm` warm amber static ring, `paused` amber double-bar, `done` green check ring, `error` urgent red ring, `idle` muted ring). Rationale: Gives visual continuity between compact status pills, safety prompts, and checklist cards.
3.  **Create [components/StatusCard.qml](../../components/StatusCard.qml)** (`< 210` lines) & **Remove legacy [StatusPill.qml](../../StatusPill.qml)**:
    *   Build the unified Execution, Loading, Paused, and Checklist view inside one component: left `AgentOrb`, bold headline + muted subtitle (`step`/`total`), `Edit` toggle button, contextual `Stop`/`Resume` pill button, collapsible `steps[]` checklist rows (`status: done|active|pending|error` with semantic indicator rings), optional single action button (`ctaLabel`/`ctaId` -> emits `ctaClicked(id)`), and bottom progress bar (`0..1` determinate or indeterminate sweep when `progress < 0`). Keep `paused` inline when `state === "paused"`. Rationale: Unifies Images 1 and 3 cleanly without layout jumps or duplicated QML trees.
4.  **Create [components/ConfirmCard.qml](../../components/ConfirmCard.qml)** (`< 190` lines) & **Remove legacy [PromptCard.qml](../../PromptCard.qml)**:
    *   Render `AgentOrb`, muted app/source subtitle, bold prompt headline, up to 4 optional detail lines, pill buttons `Cancel [esc]` and accent `Allow [↵]`, and linear amber countdown timer bar, emitting `cancelClicked()` and `allowClicked()`. Rationale: Preserves existing safety prompt ergonomics inside the unified `NotchShell` geometry.
5.  **Create [components/SelectCard.qml](../../components/SelectCard.qml)** (`< 170` lines):
    *   Render `AgentOrb`, muted context subtitle, question title, `1`–`4` numbered vertical choice pills (`key` badge + `label` + optional `hint`), and bottom `Cancel [esc]` hint bar, emitting `optionSelected(index, id, label)` and `cancelClicked()`. Rationale: Implements blocking keyboard-first disambiguation (`P1`).
6.  **Create [components/HubDrawer.qml](../../components/HubDrawer.qml)** (`< 190` lines):
    *   Render the collapsed top orb header, floating command/steer pill (`TextField` + shortcut hint `Super+H` + submit arrow), and horizontal scrollable row of 3-token task chips (`status dot/ring`, concise title capped cleanly with ellipsis, state footer `Working` / `PR ready` / `Waiting`, plus pulsing dot if waiting on `P0`/`P1`), emitting `submitCommand(text)`, `taskActivated(id)`, `closeRequested()`. Rationale: Implements the Image 4 expanded Hub Drawer cleanly with interactive task promotion.
7.  **Refactor [AgentHud.qml](../../AgentHud.qml)** (`< 245` lines):
    *   Replace dual `bannerOverlay` / `promptOverlay` windows with a single fixed-size `PanelWindow` (`implicitWidth: Style.space(620)`, `implicitHeight: Style.space(260)`, `color: "transparent"`, `WlrLayershell.namespace: "omarchy-hud"`) containing an unanimated `inputHitbox` (`Region` mask expanding eagerly and shrinking after morph timers finish) and a `NotchShell` host routing `P0..P3` state.
    *   Implement focus snapshot (`hyprctl activewindow -j`) on entering `OnDemand` focus and restore on drop to `None`, monotonic `seq` + `ttl_ms` pruning for `P3` banners and `tasks[]`, `250ms` key lockout on `P0`/`P1` mount, atomic `$XDG_RUNTIME_DIR/omarchy-hud/prompt_<id>.json` result writes for `confirm`/`select`/`cta`, and `ShellIpc { target: "hud" }` methods:
        *   Existing preserved API: `prompt(payloadJson)`, `cancel(requestId)`, `result(requestId)`, `banner(payloadJson)`, `clearBanner(source)`, `openInput()`, `closeInput()`, `toggleInput()`, `status()`, `ping()`.
        *   New multipurpose API: `select(payloadJson)`, `checklist(payloadJson)`, `taskUpsert(payloadJson)`, `taskRemove(taskId)`, `ctaResult(requestId)`.
    *   Rationale: Centralizes priority preemption, input-region safety, and backward compatibility with `omarchy-automation`.
8.  **Update [i18n/en.json](../../i18n/en.json)**:
    *   Add localized strings for `selectHint`, `pausedLabel`, `resumeLabel`, `hubPlaceholder`, `emptyTasks`, and default CTA labels. Rationale: Keeps all UI copy theme/i18n consistent.
9.  **Create AXI CLI package ([pyproject.toml](../../pyproject.toml), [cli/version.py](../../cli/version.py), [cli/axi_out.py](../../cli/axi_out.py), [cli/hud_ipc.py](../../cli/hud_ipc.py), [cli/omarchy-hud](../../cli/omarchy-hud))**:
    *   `pyproject.toml`: Minimal stdlib runtime (`requires-python = ">=3.12,<3.14"`) + `pytest`/`ruff` dev dependencies.
    *   `cli/version.py` (`< 10` lines): Leaf `VERSION = "0.2.0"` constant with zero imports.
    *   `cli/axi_out.py` (`< 120` lines): Minimal TOON encoder, `--json` switch, pre-computed counts (`count`/`total`), and structured stdout error formatter (`error:` + `help:`).
    *   `cli/hud_ipc.py` (`< 180` lines): Strict payload builders (`status`, `checklist`, `confirm`, `select`, `task`), `omarchy-shell hud <fn> <json>` subprocess caller with error translation, and atomic `prompt_<id>.json` watcher (`20ms` stat loop + deadline `fail-closed` cleanup).
    *   `cli/omarchy-hud` (`< 210` lines): Executable CLI entry point handling `-v`/`-V`/`--version` before graph imports; zero-arg live status + task home view (`omarchy-hud`), strict `allow_abbrev=False` parser rejecting unknown flags, and subcommands `status`, `checklist`, `confirm`, `select`, `task set|done|clear`, `hub open|close|toggle`, `clear`. Rationale: Exposes the notch cleanly to every script and coding agent using AXI conventions.
10. **Create [tests/test_cli.py](../../tests/test_cli.py)** (`< 220` lines):
    *   Test `--version` latency vs bare Python startup floor, unknown-flag exit `2` (`error:` on stdout), TOON & `--json` output shapes across all subcommands, blocking `confirm` (`0` allow / `1` cancel / `1` timeout), `select` (`0` + selected id / `1` cancel), and idempotent `clear`/`task done`. Rationale: Guarantees AXI compliance and regression safety without needing a live compositor in unit CI.
11. **Update [scripts/verify_ipc.sh](../../scripts/verify_ipc.sh), [README.md](../../README.md), create [SKILL.md](../../SKILL.md), and link `~/.local/bin/omarchy-hud`**:
    *   Expand `verify_ipc.sh` to verify `status`, `checklist`, `select`, `taskUpsert`/`taskRemove`, `toggleInput`/`closeInput`, focus retention, and `journalctl` QML error absence after `omarchy restart shell`.
    *   Document CLI flags, JSON/TOON contracts, and install `~/.local/bin/omarchy-hud` symlink in `README.md` / `SKILL.md`.
    *   Run `omarchy-automation` safety test (`safety_status` + desktop `confirm` fallback check) to confirm zero regressions on existing callers.
