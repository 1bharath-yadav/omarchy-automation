# Dedicated Handover HUD (`archer.oa-hud` — Single Auto-Sizing Pill)

*   **Author:** 1bharath-yadav
*   **Status:** Approved
*   **Date:** 2026-12-22
*   **Predecessor Context:** [ui-framework-rune-vs-quickshell.md](./ui-framework-rune-vs-quickshell.md), [on-demand-warm-pool.md](./on-demand-warm-pool.md), [multi-agent-voice-bridge.md](./multi-agent-voice-bridge.md), and Gemini Neon single-pill audit (2026-12-22).

--------------------------------------------------------------------------------

## Overview

**`archer.oa-hud`** is a dedicated Quickshell/QML Omarchy shell plugin in [ui/omarchy-shell-plugin](../../ui/omarchy-shell-plugin) (separate from the multipurpose [omarchy-hud](/home/archer/projects/omarchy-hud) `archer.hud` plugin).

There are **no floating cards or gates scattered across the screen**. Everything renders inside **one single top-center pill** that stays ON while the warm session (`oa-session.target`) is active. The pill morphs horizontally to fit the current sentence or response text, applies a subtle sliding glyph shimmer while processing or streaming, and turns into a compact rounded-rectangular pill with inline **tickmark (`✓`)** and **crossmark (`✗`)** buttons whenever permission or guardrail approval is needed. Closing/stopping the pill shuts down the entire warm session (`oa-lease`, `oa-voice`, `ptts-server`, `omarchy-automation`).

![Single auto-sizing pill system](./assets/oa-hud-states.svg)

## The Problem

1.  **Separate cards and narration spam break focus:** Multipurpose `omarchy-hud` spawns large confirmation cards, task strips, and verbose narrator messages (`Observing screen...`, `Clicking Search...`). During active computer-use handover, one calm, predictable surface at top-center is easier to track and interrupt.
2.  **Fixed-width pills waste space or truncate text:** A static narrow pill hides meaningful response/permission text, while a static wide pill blocks browser tabs when idle. The pill needs smooth, jitter-free horizontal auto-sizing.
3.  **No live session-lifetime or inline control surface:** With the 15-minute warm session (`oa-lease.service`) and `oa-voice.service`, the user needs one place to see TTL/health, switch backend/model/tools/auto-approve, confirm guardrails, and stop the entire warm pool safely.
4.  **Theme drift & iGPU wake risk:** Hardcoded palettes ignore active Omarchy themes, and continuous animations (`ShaderEffect`, marquee scrolling, fullscreen glows) wake the Intel Iris Xe iGPU unnecessarily on 16 GB shared RAM.

## Goals

*   **Single surface only (`archer.oa-hud`):** One top-center `PanelWindow` handles every state — standby, waking, processing/acting, voice listening/speaking, streamed response text, `P0` inline permission (`[✗]` `[✓]`), `P1` inline choices (`1–4`), service errors, and 2-row inline controls/settings.
*   **Full-session close semantics:** Hold-to-Stop (`600 ms`) sends `STOP` to `oa-lease.service` and terminates `oa-session.target` (`oa-voice`, `ptts-server`, `omarchy-automation`).
*   **Jitter-free horizontal auto-sizing:** Expand/shrink the inner pill smoothly between `52 px` and `680 px` (on `1536` logical px wide `eDP-1` @ `1.25×` scale) using `24 px` width buckets, asymmetric hysteresis, and left-aligned clipped text.
*   **Subtle sliding text shimmer (`0 fps` idle):** Illuminate processing/streaming text glyphs via `QtQuick.Effects.MultiEffect` (`maskEnabled: true`, no `.qsb` shader build step), shutting off completely (`0 FBO`, `0 fps`) when settled or idle.
*   **Always one line (never two lines):** Every pill state — standby, waking, processing/acting, voice, response text, `P0` guardrail, `P1` choice, and error — is strictly single-line (`maximumLineCount: 1`, no vertical wrapping inside the pill).
*   **Safe inline guardrails:** Never allow approving a truncated command — lock `[✓]` / `Enter` when `cmdText.truncated` is true and show a compact `warning` truncation marker (`+N`) with click/`Space` to scroll horizontally inside the single line so the user sees the full command before `[✓]` unlocks. Enforce a `300 ms` `Enter`/`Y` lockout (`Esc`/`N` active at `0 ms`).
*   **100% Omarchy theme integration:** Bind surface, text, border, and state colors exclusively to `Commons.Color` (`popups.background`, `popups.text`, `muted`, `accent`, `warning`, `urgent`), `Style.font.menuFamily`, `Style.space(...)`, `Util.alpha`, and `Util.luminance`.

## Non-Goals

*   Separate floating cards, secondary windows, or screen-edge glow overlays.
*   Rewriting the UI in Rust/`anomalyco/rune` (deferred; see [ui-framework-rune-vs-quickshell.md](./ui-framework-rune-vs-quickshell.md)).
*   Modifying `/home/archer/projects/omarchy-hud` (`archer.hud`) or anything under `/usr/share/omarchy/`.
*   Raw `hyprctl` calls from QML.
*   Horizontal marquee scrolling (continuous 60 fps repaint and hard to read).
*   Fake audio-reactive mic bars when Hex does not expose mic RMS levels.

--------------------------------------------------------------------------------

## Technical Plan (Architecture)

### 1. System & IPC Topology

```mermaid
flowchart LR
    UI["archer.oa-hud (Quickshell)<br/>Single PanelWindow (704px fixed)<br/>mask: Region { item: pill }"]
    LEASE["oa-lease.service<br/>lease.sock + hud.sock (NDJSON)"]
    VOICE["oa-voice.service<br/>voice.sock (codex/omp/claude + PCM RMS)"]
    OA["omarchy-automationd<br/>observe / act / evdev Esc×2 / yield"]
    PTTS["ptts-server<br/>127.0.0.1:8880"]

    UI <-->|"NDJSON push/cmd (hud.sock)"| LEASE
    VOICE -->|"state, text, rms, health"| LEASE
    OA -->|"acting, gate, audit, capture_mask"| LEASE
    LEASE -->|"WAKE / STOP / extend"| PTTS
    LEASE -->|"yield / resume / set_config / gate_reply"| VOICE
    LEASE -->|"yield / resume / gate_reply"| OA
```

*   `oa-lease.service` stays stdlib-only and hosts `hud.sock` (`$XDG_RUNTIME_DIR/oa/hud.sock`, mode `0600`) with non-blocking bounded writes (slow UI subscribers are dropped rather than stalling the `5 s` memory watchdog).

### 2. Orthogonal State Machine (Rendered in One Pill)

```mermaid
stateDiagram-v2
    [*] --> OFF
    OFF --> WAKING: WAKE / oa daemon start
    WAKING --> STANDBY: READY
    WAKING --> ERROR: timeout > 25s
    STANDBY --> ACTING: automation / voice turn starts
    ACTING --> YIELDED: evdev input / click pill
    YIELDED --> ACTING: Resume
    ACTING --> GUARDRAIL: P0 confirm / P1 choice needed
    GUARDRAIL --> ACTING: approve / pick
    GUARDRAIL --> STANDBY: deny / Esc / timeout
    ACTING --> STANDBY: turn done / Esc×2
    YIELDED --> STANDBY: Esc×2
    STANDBY --> OFF: Hold-to-Stop (600ms) / lease expiry
    YIELDED --> OFF: Hold-to-Stop (600ms) / lease expiry
    ERROR --> STANDBY: dismiss / retry ok
```

Voice overlays the same pill (`IDLE` | `MUTED` | `LISTENING` | `TRANSCRIBING` | `THINKING` | `SPEAKING`) without spawning any extra surface.

### 3. Single-Pill Geometry & Anti-Jitter Auto-Width

| Mode | Width (logical px) | Height | Radius | Visual Contents | Layer |
| :--- | :--- | :---: | :---: | :--- | :--- |
| `STANDBY` | `52 px` (`76` if TTL `< 2:00`) | `26 px` | `13 px` (`h/2`) | Static dot + `▾` (amber timer when TTL `< 2 m`) | `Top` |
| `WAKING` | `112 px` | `28 px` | `14 px` | `Waking…` + thin `2 px` bottom shimmer | `Top` |
| `ACTING` / Streaming | `96–680 px` (auto) | `28 px` | `14 px` | Pulsing `accent` dot + shimmering **1-line** text + elapsed `0:14` | `Overlay` |
| `VOICE` (`LISTENING`/`SPEAKING`) | `128–680 px` (auto) | `30 px` | `15 px` | Mic/waveform (`s16le` PCM RMS `≤ 20 fps`) + optional **1-line** shimmering text + `[×]` | `Overlay` |
| `YIELDED` | `176 px` | `30 px` | `15 px` | Static `warning` dot + `Paused` + `[Resume]` + `[×]` | `Top` |
| `GUARDRAIL` (`P0` inline) | `240–680 px` (auto) | `34 px` | `10 px` | `warning`/`urgent` border + **1-line** text (h-scroll if truncated) + `[✗]` `[✓]` | `Overlay` |
| `P1 CHOICE` | `260–680 px` (auto) | `34 px` | `10 px` | Concise prompt + single-row `[1 …] [2 …] [3 …] [✗]` (elided labels if tight) | `Overlay` |
| `SERVICE ERROR` | `240–520 px` (auto) | `34 px` | `10 px` | `urgent` border + `● TTS offline (:8880) [↻] [✗]` | `Overlay` |
| `CONTROLS` (click pill) | `520 px` | `78 px` | `12 px` | Row 1: backend/tools/auto-approve/TTL/`[+15m]`; Row 2: `Last: …` + `[Hold to Stop]` | `Top` |

**Anti-jitter rules (mandatory):**
1.  **Fixed `PanelWindow` (`704 px` = `680 + 24 px` margin):** Animate only the inner centered `pillRect`; bind `mask: Region { item: pillRect }` so Wayland never reallocates surface buffers.
2.  **`24 px` quantization:** `desiredWidth = Math.min(680, Math.max(minW, Math.ceil(rawWidth / 24) * 24))`.
3.  **Asymmetric hysteresis:** Grow debounced `100 ms`; shrink only when `desiredWidth < targetWidth - 48` for `600 ms` (or immediately on state reset).
4.  **`OutCubic` `180 ms` width/radius morph:** No spring overshoot while tokens stream.
5.  **Left-aligned clipped text:** Anchor text left inside its clipped container so existing words never slide sideways while the pill widens.

### 4. Text Shimmer (`QtQuick.Effects.MultiEffect`, Omarchy Colors)

*   Base `Text` renders in `Util.alpha(Commons.Color.popups.text, 0.72)` while `shimmerActive == true` (`Commons.Color.popups.text` at `1.0` when settled).
*   A diagonal translucent highlight band (`Util.alpha(Commons.Color.popups.text, 0.0)` → `Commons.Color.popups.text` / `accent` tint → `0.0`) sweeps left-to-right (`1600 ms`, `Easing.InOutSine`, `450 ms` pause) through `MultiEffect { maskEnabled: true; maskSource: baseText }`.
*   When `shimmerActive == false`, `SequentialAnimation` stops, `MultiEffect.visible = false`, and `layer.enabled = false` — freeing the tiny FBO and returning compositor damage to **`0 fps`**.

### 5. Real Omarchy Token Mapping

| Semantic Role | Omarchy Expression | Notes |
| :--- | :--- | :--- |
| Pill surface | `Util.alpha(Commons.Color.popups.background, 0.90)` | Theme-aware translucent dark/light surface |
| Primary text | `Commons.Color.popups.text` | Automatic contrast per active theme |
| Muted text / hints | `Commons.Color.muted` | Timers, `Last:` audit, secondary labels |
| Subtle border | `Util.alpha(Commons.Color.popups.text, 0.10)` | `1 px` default rim |
| Acting / shimmer tint | `Commons.Color.accent` | Pulsing dot, `[Resume]`, active choice |
| Yielded / P0 guardrail | `Commons.Color.warning` | `1.5 px` border on confirmations, TTL `< 2 m` |
| Error / destructive / stop | `Commons.Color.urgent` | `rm`/`sudo`/`dd`/`mkfs` commands, service errors, Hold-to-Stop |
| Button ink on accent/warn | `Util.luminance(c) > 0.45 ? "#101010" : "#ffffff"` | Verified contrast helper from existing `omarchy-hud` |
| Font & spacing | `Style.font.menuFamily`, `Style.font.bodySmall`, `Style.font.caption`, `Style.space(...)` | Matches installed Omarchy shell |

### 6. Security, Edge Cases & `grim` Avoidance

*   **Command truncation lockout (single-line):** When `cmdText.truncated` is true on a permission request, `[✓]` and `Enter`/`Y` remain disabled (`opacity: 0.35`) and a compact `(+N)` hint renders in `Commons.Color.warning`. Clicking the text or pressing `Space` scrolls horizontally across the full command inside the same single-line pill (`Flickable` horizontal, `maximumLineCount: 1`) and unlocks `[✓]` once the tail is viewed.
*   **High-risk command tint:** Commands matching destructive patterns (`rm `, `sudo `, `dd `, `mkfs`, `chmod -R`, `| sh`) promote border and `[✓]` fill from `Commons.Color.warning` to `Commons.Color.urgent`.
*   **Keyboard focus & `300 ms` lockout:** `P0` uses `WlrKeyboardFocus.Exclusive`; `P1` uses `OnDemand`. Ignore `Enter`/`Y` for the first `300 ms`; `Esc`/`N` deny works at `0 ms`.
*   **`Esc`×2 matrix:** `ACTING` → abort + drop to `STANDBY`; `LISTENING`/`SPEAKING`/`THINKING` → cancel voice turn + stay `STANDBY`; `GUARDRAIL`/`P1` → deny/cancel + `STANDBY`; `STANDBY` → no-op (prevents accidental session teardown when hitting `Esc` in editors).
*   **`grim` screenshot avoidance:** Do **not** use Hyprland `no_screen_share` (draws a solid black rectangle). Before `grim`, `omarchy-automationd` sends `{"t":"capture_mask","hide":true}` → pill sets `opacity = 0` (stays mapped to avoid remap flicker), waits 1 frame (`~16 ms`), then restores `opacity = 1` on `hide: false`.
*   **Multi-monitor pin:** Bind `screen: Hyprland.focusedMonitor` in `STANDBY`/`LISTENING`; pin to target monitor during `ACTING`.

## Alternatives Considered

### Alternative A: Separate Floating Cards (`P0`/`P1`/Drawer) Across the Screen

*   **Pros**: Generous vertical space for multi-line command diffs and long option lists.
*   **Cons**: Breaks visual calm during computer-use handover and adds multiple focus/mask regions.
*   **Reason for Rejection**: Rejected by author: everything stays inside one single top-center pill that is always one line (never two lines).

### Alternative B: Rewrite the UI in Rust (`anomalyco/rune`)

*   **Pros**: Headless `--snap` PNG verification, analytic springs, cross-platform support.
*   **Cons**: Pre-release `dev`-branch API churn, slower compile loop, and `~60–150 MB+` extra Vulkan/i915 shared RAM on Iris Xe.
*   **Reason for Rejection**: Rejected by author: keep Quickshell inside the already-running Omarchy shell (`docs/designs/ui-framework-rune-vs-quickshell.md`).

### Alternative C: `ShaderEffect` or Marquee Scrolling for Text Shimmer/Overflow

*   **Pros**: Custom GLSL effects or continuous scrolling of long lines.
*   **Cons**: `ShaderEffect` requires pre-compiling `.qsb` shader binaries in Qt 6; horizontal marquee forces continuous `60 fps` repaints on Iris Xe.
*   **Reason for Rejection**: `QtQuick.Effects.MultiEffect` (`maskEnabled: true`) ships built into Qt 6 with zero build step and drops cleanly to `0 fps` / `0 FBO` when idle.

### Alternative D: Hyprland `no_screen_share = true` for `grim` Avoidance

*   **Pros**: One-line compositor rule.
*   **Cons**: Renders a solid black rectangle over the pill region in `grim` screenshots.
*   **Reason for Rejection**: Opacity hide via `{"t":"capture_mask","hide":true}` keeps the layer mapped without black boxes or surface-remap flicker.

--------------------------------------------------------------------------------

## Non-Functional Requirements

*   **Performance (`16 GB` shared Iris Xe):** `0 fps` (zero running timers/animations/FBOs) in `STANDBY`, `YIELDED`, and idle `GUARDRAIL`. `MultiEffect` FBO is tiny (`≤ 680 × 30 px`) and freed whenever `shimmerActive == false`. Waveform RMS capped at `20 fps` (`50 ms`).
*   **Security:** Single-line `P0` truncation lockout prevents blind approval of hidden shell arguments; `300 ms` `Enter`/`Y` lockout prevents accidental keystroke approval; `hud.sock` is `0600` inside `0700` `$XDG_RUNTIME_DIR/oa/`.
*   **Reliability:** Non-blocking bounded writes on `hud.sock` drop slow UI subscribers instead of stalling `oa-lease.service`'s `5 s` memory watchdog.

--------------------------------------------------------------------------------

## Detailed Implementation Plan

### Target Files to Create/Modify

#### 1. `ui/omarchy-shell-plugin/manifest.json` (Modify)
*   Set plugin ID to `"archer.oa-hud"`, name `"Omarchy Handover Pill"`, `keepLoaded: true`, entry point `Main.qml`.

#### 2. `ui/omarchy-shell-plugin/Style.qml` (Create)
*   `< 80` lines. Maps surface, text, border, and state colors exclusively to Omarchy `Commons.Color` (`popups.background`, `popups.text`, `muted`, `accent`, `warning`, `urgent`), `Style.font.menuFamily`, `Style.space(...)`, `Util.alpha`, and `Util.luminance`.

#### 3. `ui/omarchy-shell-plugin/HudState.qml` (Create)
*   `< 200` lines. Single NDJSON `Socket` client connected to `$XDG_RUNTIME_DIR/oa/hud.sock`, managing orthogonal `session` (`OFF`/`STANDBY`/`WAKING`/`ACTING`/`YIELDED`/`GUARDRAIL`/`P1`/`ERROR`) and `voice` (`IDLE`/`MUTED`/`LISTENING`/`TRANSCRIBING`/`THINKING`/`SPEAKING`) states, `24 px` width-quantization hysteresis state, `ttlSec`, `health`, `config`, `audit`, `captureMasked`, and command senders (`yield`, `resume`, `stop_session`, `extend_lease`, `barge_in`, `gate_reply`, `set_config`).

#### 4. `ui/omarchy-shell-plugin/components/ShimmerText.qml` (Create)
*   `< 90` lines. Strict single-line (`maximumLineCount: 1`) text with `QtQuick.Effects.MultiEffect` (`maskEnabled: true`) diagonal sheen sweep (`1600 ms` `InOutSine` + `450 ms` pause), allocating zero FBOs and running `0 fps` when `active == false`.

#### 5. `ui/omarchy-shell-plugin/components/SinglePill.qml` (Create)
*   `< 240` lines. The **one** pill surface: capsule (`h/2`) ↔ rounded-rect (`10 px`) morph, `OutCubic` `180 ms` width/radius animations, left-aligned clipped single-line content, inline `[✗]`/`[✓]` guardrail buttons (`300 ms` `Enter`/`Y` lockout + horizontal `Flickable` truncation lockout), single-row `P1` chips, voice bars (`≤ 20 fps`), service error `[↻]`/`[✗]`, and 2-row inline controls on click (including `600 ms` Hold-to-Stop).

#### 6. `ui/omarchy-shell-plugin/Main.qml` (Create)
*   `< 120` lines. Fixed-width `PanelWindow` (`704 px` max) with dynamic `WlrLayer.Top`/`Overlay`, `WlrKeyboardFocus` (`None`/`OnDemand`/`Exclusive`), `mask: Region { item: pill }`, multi-monitor focus/pin binding, and `capture_mask` opacity toggle.

#### 7. `scripts/lease_daemon.py` (Modify)
*   Add lightweight stdlib `asyncio` NDJSON `hud.sock` (`0600`) fan-in/fan-out alongside `lease.sock` with bounded non-blocking subscriber writes so slow UI clients never stall the memory watchdog.

#### 8. `scripts/hud_client.py` (Modify)
*   Route `oa` daemon state/audit/gate/`capture_mask` events through `hud.sock` (remove verbose narration spam like `"Observing window"`).

#### 9. `scripts/voice_tts.py` & `scripts/voice_bridge.py` (Modify)
*   Push compact voice state transitions, streamed 1-line response text, and throttled `s16le` PCM RMS (`≤ 20 fps`, computed via `array('h')`) to `hud.sock`.

#### 10. `scripts/daemon.py` (Modify)
*   Emit `capture_mask` (`hide: true/false`) around `grim` captures and emit silent audit entries + `ACTING`/`YIELDED` transitions to `hud.sock`.

#### 11. `scripts/setup_integrations.py` (Modify)
*   Optionally symlink `~/.config/omarchy/plugins/archer.oa-hud` → `ui/omarchy-shell-plugin` without touching `archer.hud`.

#### 12. `tests/test_hud_sock.py` (Create)
*   Unit tests covering `hud.sock` NDJSON fan-in/fan-out, slow-client drop safety, `capture_mask` round-trip, `gate_reply` correlation, and `stop_session` wiring.

### Verification Plan

*   `uv run ruff check scripts/ tests/`
*   `uv run pytest -q`
*   Symlink `~/.config/omarchy/plugins/archer.oa-hud` → `ui/omarchy-shell-plugin`, run `omarchy-shell shell reloadPlugins`, and verify live single-line pill rendering, horizontal auto-width morph, shimmer `0 fps` idle stop, inline `[✗]`/`[✓]` guardrail with single-line horizontal truncation lockout, `capture_mask` around `grim`, and `Hold to Stop Session` tearing down `oa-session.target`.
