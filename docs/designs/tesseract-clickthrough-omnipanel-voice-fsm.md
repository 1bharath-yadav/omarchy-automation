# Tesseract Clickthrough, Flexible OmniPanel, and Voice State Reliability

*   **Author:** 1bharath-yadav
*   **Status:** Approved
*   **Date:** 2026-12-25

--------------------------------------------------------------------------------

## Overview

This draft covers three tightly connected fixes and additions to the `archer.oa-hud` Wayland overlay (`ui/omarchy-shell-plugin/`) and the `oa-voice` bridge (`scripts/voice_*.py`):

1.  **Tesseract clickthrough:** Remove pointer hit-testing from the 4D tesseract and its backdrop so clicks always pass through to applications underneath.
2.  **Flexible OmniPanel with session search and selection:** Add a single, repositionable, agent-controllable QML panel driven over `hud.sock` that lets the user search and switch between saved conversation sessions (by voice or keyboard/pointer) and hosts future option lists without adding separate modals.
3.  **Voice state machine and transition reliability:** Fix the verified bugs causing `PROCESSING` to display the `LISTENING` animation and causing responses to block silently until the next prompt, and define explicit phases, `turn_id` fencing, and ordered state updates.

## The Problem

### 1. Tesseract blocks clicks to underlying apps
In `ui/omarchy-shell-plugin/Main.qml`, the `PanelWindow.mask` `Region` includes the `tesseract` item (which spans `tesseractSize + 2 * tesseractGlowPad`, wider than the visible cube). Any click in the top-center zone around the tesseract is intercepted by the HUD instead of reaching browser tabs, window titlebars, or menus underneath.

### 2. No session search, picker, or flexible panel
`VoiceSessionStore` (`scripts/voice_sessions.py`) already persists session pointers (`_active_session_id`, `_session_threads`, `codex`, `omp`) and appends JSONL transcripts under `~/.local/state/omarchy-automation/sessions/<id>.jsonl`. `VoiceBridge` (`scripts/voice_bridge.py`) already supports `cmd_resume_session(session_id)`, `cmd_new_session()`, and `cmd_switch_backend(target)`. However:

*   There is no local index or search over past session transcripts, titles, timestamps, or backends.
*   Saying "go back to the session where I worked on X" or "open sessions" has no local handler in `scripts/voice_self_control.py`.
*   `ui/omarchy-shell-plugin/` only renders `Tesseract3D`, `TesseractBackdrop`, and `SinglePill`. There is no panel container capable of displaying searchable lists, session pickers, or agent-controlled menus positioned where the user or agent needs them.

### 3. Voice state bugs: wrong animation and silent swallowed responses
Recent logs (`journalctl --user -u oa-voice.service` on 2026-12-25) and code inspection reveal four concrete failure mechanisms behind the two reported symptoms:

*   **Symptom A — `PROCESSING` displays the `LISTENING` animation:**
    1.  `PROCESSING_WATCHDOG_SEC = 30.0` (`scripts/voice_bridge.py`) triggers during long Codex tool calls because `CodexAppServerAdapter.send_user()` (`scripts/voice_backend_codex.py`) does not emit `tool_start` events on command/tool start to reset the watchdog. Logs confirm `error turn 32: agent stalled` (12:59:02) and `error turn 77: agent stalled` (13:11:30). `_recover_from_error()` flashes `ERROR` for 1.5 s and calls `_enter_listening()` without interrupting the still-running backend turn, so the HUD animates `LISTENING` while Codex is still executing.
    2.  `publish_hud_event()` (`scripts/hud_hub.py`) opens a separate Unix socket connection per message with no monotonic sequence number or `turn_id` fencing. Out-of-order state packets can overwrite `PROCESSING` with an earlier `LISTENING` packet.
    3.  `Tesseract3D.qml` maps `RECORDING` and `LISTENING` to the same visual state name (`"listening"`) and has no separate cue for `TOOL_RUNNING` or `DUCKED` (brief barge-in check while keeping the current turn alive).
*   **Symptom B — agent hears the prompt, stays silent despite having a response, and speaks after the next prompt:**
    1.  **Confirmed `_duck_event` deadlock (`scripts/voice_barge_in.py`):** When noise or short speech during `PROCESSING` triggers `action == "duck"`, `handle_duplex_chunk()` calls `bridge._duck_event.clear()`. When `confirm_barge_in()` finishes STT and gets `verdict != "interrupt"` with `from_speaking=False`, it calls `bridge._duplex.reset()` and returns without calling `bridge._duck_event.set()`. Every sentence the agent later pushes into `q` blocks forever at `await self._duck_event.wait()` in `_run_agent_and_tts()`. Output remains silent until a subsequent prompt resets `_duck_event.set()`.
    2.  **Un-drained backend turns:** When a turn times out in `_recover_from_error()` without calling `backend.interrupt()`, the prior backend turn stays active and its trailing text/completion can collide with the next prompt.

### Stress-Test Critique & Key Risks

*   **Clickthrough side effect:** Making the tesseract clickthrough means clicking the tesseract itself will never work (no click-to-toggle or drag-to-move on the cube). Control stays strictly on `Super+H`, voice commands, the pill (for gates), and the OmniPanel.
*   **Empty `Region` pitfall on Hyprland:** Setting `PanelWindow.mask` to `null` makes the entire surface block clicks on Wayland. Dynamically emptying a `Region` during transitions can cause transient stale input grabs on Qt 6.12 + Hyprland. Keeping a single mounted `Region` with an off-screen `1x1` rect (`x: -10, y: -10, width: 1, height: 1`) when no interactive element is visible avoids both full-screen input capture and Qt 6.12.1 `QQuick3DViewport::reindex()` crashes.
*   **Arbitrary OmniPanel coordinates:** Letting an agent pass raw `(x, y)` coordinates over `hud.sock` without clamping can push the panel off-screen or overlap the top pill. Every requested position must pass through QML screen-edge clamping and pill-avoidance before updating the `Region` mask.
*   **Keyboard focus hijacking:** Using `WlrKeyboardFocus.Exclusive` on an interactive OmniPanel blocks Hyprland global `Super+*` shortcuts. Using `WlrKeyboardFocus.OnDemand` only while the panel requires typing/selection, then releasing focus cleanly back to the prior window on submit or `Escape`, preserves desktop ergonomics.
*   **Wrong auto-switch risk:** Spoken session recall ("go back to the session where I worked on SQL") can jump into the wrong thread if matching is too aggressive. Only auto-resume when a single session clearly beats all others by score and margin; otherwise ask the user and offer to open the OmniPanel filtered to the query.

## Goals

*   **100% tesseract clickthrough:** Pointer events over `Tesseract3D` and `TesseractBackdrop` always pass straight to the window beneath them; only active interactive controls (`SinglePill` during `GUARDRAIL`/`P1` and `OmniPanel` while open) appear in `PanelWindow.mask`.
*   **Fast, unambiguous session recall:** Support local indexing and search over saved `oa-voice` sessions by topic/snippet, date, and backend. Auto-switch on one clear match; otherwise ask verbally whether to open the OmniPanel picker.
*   **One flexible OmniPanel:** Provide a single QML panel controlled over `hud.sock` (semantic anchors such as `pill`, `center`, `top-left`, `top-right`, `bottom-center`, `cursor`, or clamped `(x, y)`), supporting live search, keyboard navigation (`Up`/`Down`/`Enter`/`Escape`), mouse selection, and pluggable view modes (starting with `sessions`, extensible to other option lists without adding separate modal windows).
*   **Deterministic voice FSM & zero silent-response deadlocks:** Eliminate the `_duck_event` deadlock, emit backend tool-activity heartbeats to prevent false watchdog stalls, interrupt un-drained backend turns on watchdog timeout, fence HUD events with monotonic `(turn_id, seq)` ordering, and distinguish `LISTENING`, `RECORDING`, `TRANSCRIBING`, `THINKING`, `TOOL_RUNNING`, `SPEAKING`, and `DUCKED` phases clearly.
*   **Zero idle GPU cost & Omarchy styling:** Keep `PanelWindow` + `View3D` permanently mounted (no Qt 6.12.1 SIGABRT), keep idle at 0 fps, use Omarchy theme colors, and use borderless or inner-color-matched borders.

## Non-Goals

*   Re-introducing a multi-pane desktop dashboard or replacing the single-line `SinglePill` for live transcripts and replies.
*   Building a full transcript viewer/editor inside the OmniPanel (OmniPanel shows compact metadata and search snippets, then resumes the chosen session).
*   Indexing unrelated external tool histories unless explicitly opted in during Open Questions.
*   Changing STT (`hex transcribe`), TTS (`ptts-server`), or `oa-voice`'s transport protocol (keep native Codex/OMP/OpenCode/Claude adapters).
*   Re-enabling pointer dragging or clicking on the tesseract cube itself.

## Open Questions

*   **Question 1 (OmniPanel v1 views):** Should v1 of OmniPanel ship with only the `sessions` view (plus a generic `items` / `select` mode any command or agent can populate), or also include built-in `agents` (switch Codex/OMP/Claude/OpenCode) and `settings` views from day one?
*   **Question 2 (Session search scope):** Should session search index only `oa-voice` sessions (`~/.local/state/omarchy-automation/sessions/*.jsonl`), or also scan standalone Codex/OMP CLI sessions stored outside `oa-voice`?
*   **Question 3 (Auto-switch confidence threshold):** When the user asks to resume a session by topic, should the voice bridge auto-switch immediately when there is a single clear match, or always announce the matched session title and resume it in the same breath?
*   **Question 4 (Zero tesseract hit-area):** Confirm that removing pointer input from the tesseract completely (no click, hover, or drag on the cube itself) is acceptable.

## Critical User Journeys (CUJs)

### CUJ 1: Clicking through the tesseract while working
*   **Given**: `oa-voice` is active on top-center (`STANDBY`, `LISTENING`, `PROCESSING`, or `SPEAKING`) above a browser tab or window titlebar.
*   **When**: The user clicks anywhere inside the tesseract or its glow/backdrop area while no OmniPanel or interactive gate is open.
*   **Then**: The click lands directly on the browser tab or window underneath, with no focus loss and no interruption to the voice session.

### CUJ 2: Direct voice resume of an unambiguous previous session
*   **Given**: Three saved sessions exist, only one of which discusses `playground.sql` and whiteboard shortcuts.
*   **When**: The user says "Go back to my previous session about playground SQL."
*   **Then**: Local session search finds one clear match above threshold, resumes that session ID (`cmd_resume_session`), loads its native Codex/OMP thread pointer, speaks a short confirmation with the session summary and date, and continues the conversation in that thread.

### CUJ 3: Ambiguous session recall opens the flexible OmniPanel
*   **Given**: Two or more saved sessions match "whiteboard" (or zero sessions match a vague query like "that earlier chat").
*   **When**: The user says "Open the previous session where I worked on the whiteboard" (or "Open sessions").
*   **Then**: When ambiguous, `oa-voice` asks verbally "I found two sessions about whiteboard. Should I open the panel so you can pick one?" On confirmation (or directly for "open sessions"), the OmniPanel opens at the requested anchor (defaulting near the pill or a clamped `(x, y)` chosen by the agent), takes `WlrKeyboardFocus.OnDemand`, lets the user type to filter and select via `Up`/`Down`/`Enter` or click, resumes the selected session, closes the panel, and returns keyboard focus to the previous Hyprland window.

### CUJ 4: Agent-positioned generic OmniPanel list
*   **Given**: The agent wants the user to choose or inspect a list of options while preserving the main workspace view.
*   **When**: An agent or CLI pushes an OmniPanel command over `hud.sock` with a mode (for example `select` or `sessions`), items, optional initial query, and anchor (`top-right`, `center`, `cursor`, or explicit `{x, y}`).
*   **Then**: The panel opens clamped inside screen bounds without overlapping the pill, supports filtering and selection, sends the chosen item back over `hud.sock` (or cancels on `Escape`), and keeps all input outside the panel rect clickthrough.

### CUJ 5: Long tool call and transient cough do not cause wrong state or silent drop
*   **Given**: The user asks a question that triggers a 35-second tool call in Codex, and coughs briefly mid-processing.
*   **When**: The cough triggers barge-in `duck` and STT returns empty/non-interrupt, and the tool call emits start/progress events before finishing.
*   **Then**: The HUD remains in `THINKING` / `TOOL_RUNNING` (never flashing `LISTENING`), `_duck_event` is reliably restored so TTS plays immediately when the response arrives, and the watchdog stays alive while the backend reports tool activity. If a turn genuinely hangs past timeout, `oa-voice` interrupts the backend turn cleanly before returning to `LISTENING`.

--------------------------------------------------------------------------------

## Technical Plan (Architecture)

```text
+------------------------------------------------------------------------------+
| Hyprland / Wayland (eDP-1 / focused monitor)                                 |
|                                                                              |
|  [PanelWindow: oa-handover-pill (always mounted, View3D lives here)]         |
|    - Tesseract3D + TesseractBackdrop  --> ALWAYS clickthrough (NOT in mask)  |
|    - SinglePill (1-line text / gate)  --> in mask ONLY during GUARDRAIL / P1 |
|    - mask: single static Region { off-screen 1x1 (-10,-10) when inactive }   |
|                                                                              |
|  [PanelWindow: oa-omni-panel (no View3D, visible only when panel.open)]      |
|    - WlrKeyboardFocus: OnDemand while open, None when closed                 |
|    - Clamped anchor ("pill"|"center"|"top-left"|"top-right"|                 |
|      "bottom-center"|"cursor") OR clamped {x, y} + pill-avoidance            |
|    - Pluggable view loader: "sessions" (default) | "select" (generic items)  |
+-----------------------------^--------------------------|---------------------+
                              | NDJSON events            | panel_reply /
                              | (state w/ turn_id, seq,  | gate_reply
                              |  phase, ducked, panel)   |
+-----------------------------|--------------------------v---------------------+
| oa-lease.service (HudHub over $XDG_RUNTIME_DIR/oa/hud.sock)                  |
|   - Tracks state, active panel, gate, last (turn_id, seq)                    |
|   - Relays panel_open / panel_update / panel_close / panel_reply             |
+-----------------------------^--------------------------|---------------------+
                              | publish_hud_event        | hud.sock subscribe
                              | (ordered queue OR        |
                              |  turn_id + seq)          |
+-----------------------------|--------------------------v---------------------+
| oa-voice.service (VoiceBridge)                                               |
|   - Phase-split FSM: IDLE / LISTENING / RECORDING / TRANSCRIBING /           |
|     THINKING / TOOL_RUNNING / SPEAKING / ERROR (+ ducked bool flag)          |
|   - Fixed _duck_event lifecycle (always restored in every non-interrupt path)|
|   - Backend tool_start heartbeats (Codex + OMP) reset watchdog               |
|   - Watchdog timeout interrupts backend turn cleanly before LISTENING        |
|   - Pending verbal yes/no confirmation for ambiguous session picker prompt   |
|   - Reuses VoiceSessionStore + list_session_logs() + search_session_logs()   |
+------------------------------------------------------------------------------+
```

### 1. Tesseract Clickthrough (`ui/omarchy-shell-plugin/Main.qml`)

*   Keep `PanelWindow` (`oa-handover-pill`) and `Tesseract3D` (`View3D`) permanently mounted to preserve the Qt 6.12.1 `QQuick3DViewport::reindex()` crash workaround.
*   Remove `tesseract` from `PanelWindow.mask` unconditionally.
*   Keep a **single static `Region` instance** (never swap `mask` to `null` on Hyprland):
    *   When `hud.isGuardrail || hud.isP1`, expose `pill`'s target rect (snapped to `targetPillWidth`, avoiding frame-by-frame mask churn during width animation).
    *   Otherwise expose a `1x1` off-screen rect at `x: -10, y: -10, width: 1, height: 1`. Hyprland clips input regions to `[0, 0, W, H]`, so the entire visible HUD (including the tesseract, backdrop, and non-gate text pill) passes 100% of pointer clicks straight through to apps underneath.

### 2. Flexible OmniPanel & Positioning (`ui/omarchy-shell-plugin/components/OmniPanel.qml`)

*   **Surface layout:** Two options exist; this draft uses **Option A (dedicated second `PanelWindow` for `OmniPanel` with no `View3D`)** as the baseline proposal, while documenting Option B (single fullscreen `PanelWindow`) for your choice at the gate:
    *   No `View3D` inside the OmniPanel window, so toggling `visible: hud.panelOpen` cannot trigger the Qt 6.12.1 `QQuick3DViewport::reindex()` crash.
    *   Main `oa-handover-pill` stays compact (`764x200`) instead of committing full-screen compositor damage on Iris Xe during idle or voice animation.
    *   `WlrLayershell.namespace: "oa-omni-panel"`, `WlrLayer.Overlay`, `WlrKeyboardFocus: hud.panelOpen ? WlrKeyboardFocus.OnDemand : WlrKeyboardFocus.None`, `ExclusionMode.Ignore`.
    *   Safe focus lifecycle: set `panelOpen = true`, wait one frame via `Qt.callLater()` before calling `searchInput.forceActiveFocus()`. On submit or `Escape`, clear focus first, then set `panelOpen = false` so Hyprland restores keyboard focus to the previous window without calling `hyprctl`.
*   **Positioning contract (screen-clamped + pill-avoidance):**
    *   Accepts `anchor`: `"pill"` (default, centered below pill), `"center"`, `"top-left"`, `"top-right"`, `"bottom-center"`, `"cursor"`, or explicit numeric `x`, `y` (logical coordinates on the active monitor).
    *   Always clamps inside `[12, screenWidth - panelWidth - 12]` horizontally and `[barMargin, screenHeight - panelHeight - 12]` vertically, shifting below `pill` if a requested rect overlaps the visible pill.
    *   `anchor: "cursor"` uses the pointer position captured by `oa` / Hyprland once at open time (never moves per frame, avoiding Wayland input-region lag).
*   **Styling (user design preference):**
    *   Uses Omarchy theme tokens from `Style.qml` (`Commons.Color.popups.background`, `text`, `accent`, `accentAlt`, `warning`, `urgent`).
    *   Borderless or border color strictly matched to inner background color (no contrasting border stroke).
    *   Reuses compact monospace metadata badges (session ID prefix, backend, relative age, turn count).
*   **Flexible view contract (`hud.sock` NDJSON):**
    *   `panel_open` (or `{"t": "panel", "action": "open", ...}`):
        ```json
        {
          "t": "panel",
          "action": "open",
          "id": "p-9f3a",
          "mode": "sessions",
          "title": "Sessions",
          "query": "whiteboard",
          "placeholder": "Search sessions...",
          "anchor": "pill",
          "x": null,
          "y": null,
          "width": 440,
          "items": [
            {
              "id": "f1fdbef5d1d9",
              "title": "Whiteboard shortcuts and SQL tutor",
              "subtitle": "codex · 42 turns · 5m ago",
              "snippet": "...shortcuts for this annotation tool...",
              "meta": { "backend": "codex" }
            }
          ]
        }
        ```
    *   `panel_update`: updates `items`, `title`, `query`, or anchor in place without closing or stealing focus.
    *   `panel_close`: closes a specific `id` (or active panel if omitted).
    *   `panel_reply` (HUD → `hud.sock` → subscribers):
        ```json
        { "cmd": "panel_reply", "id": "p-9f3a", "mode": "sessions", "status": "selected", "value": "f1fdbef5d1d9", "query": "whiteboard" }
        ```
        (`status`: `"selected"` | `"cancelled"` | `"query_changed"` when live-filtering requests backend refresh.)
    *   **Priority rule:** A `GUARDRAIL` or `P1` safety gate visually preempts `OmniPanel` without wiping `searchInput.text` or `items`, restoring the panel when the gate resolves.
    *   **Mode extensibility:** `OmniPanel.qml` uses a single search bar + keyboard-navigable list shell (`Up`/`Down`/`Enter`/`Escape` + click). `mode: "sessions"` displays session metadata + snippet; `mode: "select"` displays any arbitrary `{id, title, subtitle, snippet}` list pushed by `oa-voice`, `oa`, or future plugins. No new `PanelWindow` or modal is needed for future menus (such as backend switching or quick settings).

### 3. Session Indexing, Matching, and Voice Flow (`scripts/voice_sessions.py`, `scripts/voice_self_control.py`, `scripts/voice_bridge.py`)

*   **Reuse existing functions:** `list_session_logs()` and `search_session_logs()` already exist in `scripts/voice_sessions.py` and are already wired to `voice.sock` (`sessions` and `search`).
*   **Extend `scripts/voice_sessions.py` with two small helpers:**
    *   `summarize_session_item(path)`: enriches `list_session_logs()` entries with a compact `title` (first non-empty user message, capped to ~56 chars) and `snippet` (latest matching turn or last user prompt).
    *   `rank_session_matches(query, log_dir=None, limit=10)`: deterministic token-overlap + substring + recency scorer returning `[(score, session_item), ...]`. Tokenizes words (`len >= 2`, dropping stop words like `the`, `about`, `worked`, `previous`, `session`, `chat`).
    *   Decision rule (`match_best_session`):
        *   **Clear match:** top score meets minimum threshold (`>= 2` matched query tokens or exact multi-word phrase hit) AND either only one match exists or `top_score >= second_score * 1.5` (and `top_score - second_score >= 1.5`). Action: resume immediately via `cmd_resume_session(session_id)` and speak a 1-sentence confirmation naming the session title/date.
        *   **Ambiguous or zero matches:** store a short-lived `pending_panel_prompt` (`kind="open_sessions_panel"`, `query=query`, `expires_at=now+20s`) on `VoiceBridge`, speak `"I found N matching sessions. Should I open the panel so you can pick one?"` (or `"I couldn't find one clear match. Should I open the sessions panel?"`).
        *   If the user answers yes (`"yes"`, `"open it"`, `"sure"`, `"show me"`), `VoiceBridge` opens `OmniPanel` with `mode: "sessions"`, `query`, and ranked `items`, and listens for `panel_reply`. If the user answers no (`"no"`, `"never mind"`, `"cancel"`), clear `pending_panel_prompt` and stay on the current session.
*   **Voice self-control triggers (`scripts/voice_self_control.py`):**
    *   Add deterministic zero-LLM intents:
        *   `open_panel` (`"open sessions"`, `"show sessions"`, `"open session panel"`, `"show my threads"`, `"open panel"`).
        *   `find_session` (`"go to previous session about <q>"`, `"open session about <q>"`, `"switch to session <q>"`, `"resume session <q>"`, `"back to the session where I worked on <q>"`).
        *   `confirm_pending` / `deny_pending` evaluated only when `bridge._pending_panel_prompt` is active (mirroring existing gate confirmation handling).
*   **`voice.sock` & `hud.sock` wiring:**
    *   `oa-voice` subscribes to `hud.sock` (reusing the pattern in `scripts/voice_hud_gate.py`) to receive `panel_reply` events and invoke `cmd_resume_session(value)` when `mode == "sessions"` and `status == "selected"`.
    *   On `panel_reply` with `status == "selected"` for `sessions`, `oa-voice` switches thread, speaks `"Resumed <title>."`, and closes the panel.
    *   Add CLI helper `oa-voice` / `voice_bridge.py panel` (optional future convenience — not required for voice flow) and expose `open_sessions_panel(query="")` directly via `voice.sock` (`{"cmd":"sessions_panel","arg":"..."}`).

### 4. Voice State Machine & Transition Fixes

#### Explicit Phase Model (`voice` + `phase` + `ducked` + `turn_id` + `seq`)

| Field | Values | Purpose |
| :--- | :--- | :--- |
| `voice` | `IDLE`, `LISTENING`, `RECORDING`, `PROCESSING`, `SPEAKING`, `ERROR` | Backward-compatible coarse state kept for existing clients/tests |
| `phase` | `idle`, `listening`, `recording`, `transcribing`, `thinking`, `tool_running`, `speaking`, `error` | Fine-grained UI animation state for `Tesseract3D` and `SinglePill` |
| `ducked` | `true` / `false` | Audio-only barge-in check flag; **never** switches visual state to `LISTENING` |
| `turn_id` | monotonic `int` | Fences every event/chunk; stale `turn_id < current` is dropped |
| `seq` | monotonic `int` per process | Ordered event ID; `HudHub` and `HudState.qml` ignore `seq <= lastSeq` |

#### Exact State Transition Rules & Bug Fixes

1.  **Fix `_duck_event` deadlock (`scripts/voice_barge_in.py`):**
    *   In `confirm_barge_in()`, **every** non-interrupt exit path (`verdict != "interrupt"`, exception, or `rc != 0`) must restore `bridge._duck_event.set()`, regardless of `from_speaking`.
    *   During `PROCESSING`, `action == "duck"` does **not** need to clear `_duck_event` for `pw-play` (nothing is playing yet) — instead keep a separate boolean `self._barge_check_active` / emit `ducked: true` so TTS playback is only gated when `state == "SPEAKING"`, eliminating silent blocking during `PROCESSING` completely.
2.  **Fix `PROCESSING` → `LISTENING` flicker & false watchdog stalls (`scripts/voice_backend_codex.py`, `scripts/voice_bridge.py`):**
    *   Emit `AgentEvent(kind="tool_start", text=...)` in `CodexAppServerAdapter.send_user()` on tool/command item starts (e.g. `item/started`, `item/commandExecution/outputDelta`, `item/fileChange/*`) and `AgentEvent(kind="text_delta", text=...)` on message deltas so `_on_backend_event()` resets the watchdog during long tool calls.
    *   Update `phase` to `tool_running` on `tool_start` (back to `thinking` once text deltas resume, `speaking` once TTS chunk 1 starts).
    *   Split timeouts: keep a longer timeout while a tool is actively executing (`TOOL_WATCHDOG_SEC = 90.0`) vs idle text wait (`PROCESSING_WATCHDOG_SEC = 45.0`).
    *   When a turn genuinely times out or errors inside `_run_agent_and_tts()`, **always** call `await self.backend.interrupt()` (and wait briefly for settle or respawn on timeout) **before** `_enter_listening()`, so the backend cannot emit the late response during the next prompt.
3.  **Strict ordered HUD emission (`scripts/hud_hub.py`, `scripts/voice_bridge.py`, `ui/omarchy-shell-plugin/HudState.qml`):**
    *   Add monotonic `seq` in `VoiceBridge._set_state()` and attach `turn_id` and `phase` and `ducked` to every `{"t": "state", ...}` message.
    *   `HudHub.ingest_event()` drops state messages whose `seq` is older than the last accepted `seq` from the same emitter epoch (`epoch` resets on `oa-voice` restart, preventing stale drops after service restart).
    *   `HudState.qml` maps `phase` directly to `Tesseract3D.visualState`:
        *   `listening` (idle, waiting for speech) → calm static dots (`·  ·  ·`), `accent` color
        *   `recording` (active mic speech detected) → animated listen dots, `accentAlt` color
        *   `transcribing` / `thinking` → orbit spinner (`◐ ◓ ◑ ◒`)
        *   `tool_running` → horizontal progress arrow (`─▸`) with subtle pulse
        *   `speaking` → Braille sine-wave ribbon
        *   `ducked: true` during `speaking`/`thinking`/`tool_running` → subtle visual pulse on current glyph, **no** switch to `listening` animation until barge-in is confirmed and `turn_id` increments.
4.  **Serialize rapid HUD emits in `oa-voice`:**
    *   Instead of opening ad-hoc sockets from overlapping callbacks, keep one monotonic `seq` assigned synchronously on the asyncio event loop before dispatching `publish_hud_event`. Even if two short-lived sockets complete out of order in the kernel, `HudHub` drops the older `seq` deterministically.
5.  **Verify turn-completion guard against stale backend output:**
    *   In `CodexAppServerAdapter.send_user()`, verify the `turn/completed` event matches `self._active_turn_id_str` when present; discard notifications belonging to an already-aborted turn so a late `turn/completed` cannot prematurely mark a new turn settled.

--------------------------------------------------------------------------------

## Alternatives Considered

### Alternative A: Single full-screen `PanelWindow` for tesseract, pill, and OmniPanel

*   **Pros:** One Wayland layer surface, one `Region` mask, one `WlrKeyboardFocus` binding, no cross-window coordinate math between `SinglePill` and `OmniPanel`.
*   **Cons:** Forces the always-mounted `View3D` layer surface to span the full monitor (`1920x1080` logical / higher physical pixels on HiDPI), increasing compositor damage and memory/bandwidth cost on Intel Iris Xe even when only a small top-center cube is animating. Also couples OmniPanel visibility changes into the same window holding `View3D`, increasing surface-recommit churn around Qt 6.12.1's `QQuick3DViewport::reindex()` crash path.
*   **Reason for Rejection:** Separate `oa-omni-panel` (`PanelWindow` with no `View3D`) keeps the `View3D` surface fixed at `764x200` and isolates interactive panel lifecycle from QtQuick3D.

### Alternative B: `mask: null` or empty `Region {}` for tesseract clickthrough

*   **Pros:** Slightly fewer lines of QML than maintaining a `1x1` off-screen rect.
*   **Cons:** On Wayland (`wl_surface.set_input_region`), `mask: null` makes the entire surface block pointer clicks. Toggling between `null` and a `Region` instance or emptying all child shapes mid-animation causes stale `wl_region` commits and transient full-screen input grabs on Qt 6.12 + Hyprland.
*   **Reason for Rejection:** A single mounted `Region` that switches its geometry to an off-screen `1x1` rect (`x: -10, y: -10`) avoids both full-screen input capture and `wl_region` reallocation races.

### Alternative C: Dedicated `SessionPicker.qml` modal separate from future panels

*   **Pros:** Slightly simpler initial schema because the panel only handles session rows.
*   **Cons:** Every future interactive overlay (agent switcher, tool options, quick settings, or agent-provided choices) would require another `PanelWindow`, another `Region`/`WlrKeyboardFocus` rule, and priority/z-order coordination with `GUARDRAIL`/`P1` gates.
*   **Reason for Rejection:** A single `OmniPanel` shell with `mode: "sessions" | "select"` handles both session picking and arbitrary option lists over one `hud.sock` contract and one keyboard focus lifecycle.

### Alternative D: Route all session-recall phrases through the LLM backend

*   **Pros:** Handles heavily paraphrased references ("that chat after lunch where the font broke") without expanding local regexes.
*   **Cons:** Adds several seconds of cloud round-trip latency and token cost, forces the active agent to inspect session files manually on every switch, and increases risk of wrong-session switches when scores are close.
*   **Reason for Rejection:** Local deterministic scoring (`match_best_session()`) over canonical JSONL logs handles direct phrases in a few milliseconds, never switches silently on ambiguous matches, and falls back to asking to open the OmniPanel.

### Alternative E: Cancel the backend turn immediately on barge-in `duck`

*   **Pros:** Eliminates waiting for barge-in STT before stopping an unwanted reply.
*   **Cons:** Any cough, fan spike, or brief room noise cancels multi-second Codex/OMP tool calls and drops the response silently, causing the exact "listens then goes silent" failure reported.
*   **Reason for Rejection:** Two-stage barge-in keeps audio ducking reversible (and only gates `pw-play` while actually `SPEAKING`), commits cancellation only after confirmed non-backchannel speech, and drops stale packets via monotonic `(epoch, seq, turn_id)` fencing.

### Alternative F: Replace short-lived `publish_hud_event()` calls with a persistent `oa-voice` → `hud.sock` writer only

*   **Pros:** Guarantees TCP-like stream ordering over one Unix socket connection.
*   **Cons:** Adds reconnect/backpressure complexity for other short-lived emitters (`oa` CLI, `daemon.py`, tests) that share `publish_hud_event()`.
*   **Reason for Rejection:** Adding monotonic `(epoch, seq, turn_id)` fencing on state messages solves out-of-order drops across all emitters while keeping `publish_hud_event()` simple and fire-and-forget. `oa-voice` only needs a persistent reader subscription on `hud.sock` to receive `panel_reply` and `gate_reply` events.

--------------------------------------------------------------------------------

## Non-Functional Requirements

*   **Latency & GPU overhead:** `oa-handover-pill` stays `764x200` and 0 fps in `OFF`/idle; `oa-omni-panel` stays unmapped (`visible: false`, no `View3D`) until requested; local session search reads only JSONL logs under `~/.local/state/omarchy-automation/sessions/` (`< 20 ms` typical).
*   **Security & Privacy:** OmniPanel never renders secret windows or raw unmasked desktop captures; session JSONL files remain `0600`; `panel_open` clamps geometry on screen and respects `GUARDRAIL`/`P1` gate preemption.
*   **Backward compatibility & rollback:** Existing `voice` values (`IDLE`, `LISTENING`, `RECORDING`, `PROCESSING`, `SPEAKING`, `ERROR`) remain unchanged for current clients; new `phase`, `ducked`, `epoch`, `seq`, and `turn_id` fields are additive.

--------------------------------------------------------------------------------

## Detailed Implementation Plan

All changes stay modular inside existing component boundaries (keeping modules well under 500 lines) and preserve backward compatibility for existing `hud.sock` and `voice.sock` clients. Implementation runs in three ordered slices so each slice can be verified independently.

### Target Files to Create/Modify

#### 1. `./ui/omarchy-shell-plugin/Main.qml` (Modify — Slice 1 & Slice 2)
*   **Type / Scope**: Quickshell LayerShell root window (`archer.oa-hud`).
*   **Proposed Changes**:
    *   Remove `tesseract` from `PanelWindow.mask` unconditionally so `Tesseract3D` and `TesseractBackdrop` are always clickthrough.
    *   Keep a single static `Region` instance (never assign `null` mask): expose `pill`'s snapped target rect only when `hud.isGuardrail || hud.isP1`; otherwise expose an off-screen `1x1` rect (`x: -10, y: -10, width: 1, height: 1`).
    *   Mount a separate `PanelWindow` (`WlrLayershell.namespace: "oa-omni-panel"`, `WlrLayer.Overlay`, `ExclusionMode.Ignore`, `visible: hud.panelOpen && !hud.isGuardrail && !hud.isP1`, no `View3D`) hosting `OmniPanel`.
    *   Bind `WlrKeyboardFocus.OnDemand` when `OmniPanel` is open and `WlrKeyboardFocus.None` when closed; on open, defer `searchInput.forceActiveFocus()` by one frame via `Qt.callLater()`; on dismiss, clear input focus before setting `panelOpen = false` so Hyprland restores focus to the prior window.

#### 2. `./ui/omarchy-shell-plugin/components/OmniPanel.qml` (Create — Slice 2)
*   **Type / Scope**: Reusable QML search-and-select panel component.
*   **Proposed Changes**:
    *   Borderless or inner-color-matched card styled strictly from `Style.qml` Omarchy theme tokens (dark and light theme safe).
    *   Props/contract bound to `hud.panel`: `id`, `mode` (`"sessions" | "select"`), `title`, `query`, `placeholder`, `items`, `anchor` (`"pill" | "center" | "top-left" | "top-right" | "bottom-center" | "cursor"`), `x`, `y`, `width`.
    *   Pure position clamping helper keeping the panel inside `[12, screenWidth - width - 12]` and `[barMargin, screenHeight - height - 12]`, shifting below `pill` if a requested rect overlaps the top pill.
    *   Live client-side substring filter across `title`, `subtitle`, and `snippet`, preserving `query` state across transient `GUARDRAIL`/`P1` gate preemption.
    *   Keyboard navigation (`Up`/`Down` move highlight, `Enter` submits `status: "selected"`, `Escape` emits `status: "cancelled"`) and pointer click selection.

#### 3. `./ui/omarchy-shell-plugin/HudState.qml` (Modify — Slice 2 & Slice 3)
*   **Type / Scope**: NDJSON socket state store in QML.
*   **Proposed Changes**:
    *   Add properties: `phase` (default `"idle"`), `ducked` (bool), `turnId` (int), `lastEpoch` (string), `lastSeq` (int), `panel` (object or `null`), `panelOpen` (computed bool).
    *   In `handleMessage()`, drop `t: "state"` messages whose `epoch === lastEpoch` and `seq <= lastSeq`; reset `lastSeq` when `epoch` changes (handles `oa-voice` restart).
    *   Handle `t: "panel"` messages (`action: "open" | "update" | "close"`), preserving typed `query` during `update` when the user is actively editing.
    *   Add `replyPanel(status, value, query)` helper emitting `{"cmd":"panel_reply", ...}` over `hud.sock` and closing the panel cleanly on `"selected"` / `"cancelled"`.
    *   Ensure `state.session === "OFF"` clears `panel` alongside `gate` and `controlsOpen`.

#### 4. `./ui/omarchy-shell-plugin/components/Tesseract3D.qml` (Modify — Slice 3)
*   **Type / Scope**: 4D hypercube visual state mapping.
*   **Proposed Changes**:
    *   Prefer `hud.phase` over coarse `hud.voice` when deriving `visualState`: map `"listening"` (calm dots, `accent`), `"recording"` (animated dots, `accentAlt`), `"transcribing"` / `"thinking"` (orbit spinner), `"tool_running"` (progress arrow glyph), `"speaking"` (Braille wave), `"error"` (`×`), `"paused"` (`⏸`).
    *   Keep current non-listening `visualState` unchanged when `hud.ducked === true`; show only a subtle pulse cue on the active glyph so transient barge-in checks never flash `LISTENING`.

#### 5. `./ui/omarchy-shell-plugin/Style.qml` (Modify — Slice 2)
*   **Type / Scope**: Shared visual/layout tokens.
*   **Proposed Changes**:
    *   Add compact dimension constants for `OmniPanel` (`omniPanelWidth`, `omniPanelMaxHeight`, `omniPanelPad`, `omniRowHeight`, `omniScreenMargin`). No hardcoded colors.

#### 6. `./scripts/hud_hub.py` (Modify — Slice 2 & Slice 3)
*   **Type / Scope**: `hud.sock` NDJSON state hub.
*   **Proposed Changes**:
    *   Track `self.panel: dict[str, Any] | None`, `self.last_epoch: str`, `self.last_seq: int`, and include `phase`, `ducked`, `turn_id`, `epoch`, `seq` in `self.state`.
    *   In `ingest_event()` for `"state"`, reject stale packets where `epoch == self.last_epoch` and `seq <= self.last_seq`; reset when `epoch` changes.
    *   In `ingest_event()` for `"panel"`, store/update/clear `self.panel` and broadcast to subscribers; include active `panel` in `snapshot_events()` so shell reloads recover open panel state.

#### 7. `./scripts/lease_daemon.py` (Modify — Slice 2)
*   **Type / Scope**: `hud.sock` command relay.
*   **Proposed Changes**:
    *   In `_handle_hud_cmd()`, add `panel_reply` handling alongside `gate_reply`: close/clear stored panel on `"selected"` or `"cancelled"` and broadcast `{"t": "panel_reply", "id": ..., "mode": ..., "status": ..., "value": ..., "query": ...}` to subscribers.

#### 8. `./scripts/voice_sessions.py` (Modify — Slice 2)
*   **Type / Scope**: Local session registry and transcript search helpers.
*   **Proposed Changes**:
    *   Reuse existing `list_session_logs()` and `search_session_logs()`.
    *   Add `summarize_session_item(path)` returning `session_id`, `title`, `subtitle` (backend, turn count, relative age), `snippet`, `backend`, `turns`, `updated_at`.
    *   Add `rank_session_matches(query, log_dir=None, limit=10)` with stop-word stripping, token overlap + substring + recency scoring.
    *   Add `match_best_session(query, log_dir=None)` returning `(best_item_or_None, ranked_items, reason)` where auto-resume requires a clear single winner (`>= 2` matched tokens or exact phrase hit, and `top >= second * 1.5` with delta `>= 1.5`).

#### 9. `./scripts/voice_self_control.py` (Modify — Slice 2)
*   **Type / Scope**: Zero-LLM spoken self-control parser & executor.
*   **Proposed Changes**:
    *   Add actions `"open_panel"` and `"find_session"` to `SelfAction`.
    *   Parse unambiguous phrases for opening the session picker (`"open sessions"`, `"show sessions"`, `"open session panel"`, `"show my threads"`, `"open panel"`) and topic recall (`"go to previous session about <q>"`, `"open session about <q>"`, `"resume session <q>"`, `"back to the session where I worked on <q>"`).
    *   In `execute_self_command()`, call `bridge.open_sessions_panel(query=...)` for `open_panel` and `bridge.recall_session(query=...)` for `find_session`.
    *   Add `"yes"` / `"open it"` / `"sure"` and `"no"` / `"never mind"` handling helper for `pending_panel_prompt` confirmation.

#### 10. `./scripts/voice_barge_in.py` (Modify — Slice 3)
*   **Type / Scope**: Full-duplex barge-in orchestration.
*   **Proposed Changes**:
    *   Only clear `bridge._duck_event` and duck `pw-play` when `mode == "speaking"`. During `PROCESSING`, emit `ducked: true` without blocking TTS playback.
    *   Ensure **every** non-interrupt exit path in `confirm_barge_in()` (exception, non-zero STT rc, `verdict != "interrupt"`, stale `turn_id` mismatch when no newer turn owns the event) restores `ducked: false` and calls `bridge._duck_event.set()`.
    *   Keep visual `phase` unchanged while `ducked: true`; only transition to `LISTENING` after barge-in is confirmed and `turn_id` increments.

#### 11. `./scripts/voice_backend_codex.py` (Modify — Slice 3)
*   **Type / Scope**: Codex app-server adapter.
*   **Proposed Changes**:
    *   Emit `AgentEvent(kind="tool_start", text=...)` when tool/command execution items begin or stream output (`item/started`, `item/commandExecution/outputDelta`, `item/fileChange/*`) and `AgentEvent(kind="text_delta", text=...)` on message deltas so the voice watchdog stays alive and `phase` shifts to `tool_running`.
    *   Guard `turn/completed` against `self._active_turn_id_str` when set so a late completion from an interrupted turn cannot mark the current turn settled.

#### 12. `./scripts/voice_bridge.py` (Modify — Slice 2 & Slice 3)
*   **Type / Scope**: Voice FSM, HUD emitter, and session panel orchestration.
*   **Proposed Changes**:
    *   Add `self.phase`, `self.ducked`, `self._hud_epoch` (fresh UUID per process start), `self._hud_seq` (monotonic int incremented synchronously before emitting), `self._tool_active` (bool), and `self._pending_panel_prompt` (dict or `None`, 20 s TTL).
    *   Include `phase`, `ducked`, `turn_id`, `epoch`, and `seq` in every `{"t": "state", ...}` message emitted by `_set_state()`.
    *   Update `_on_backend_event()` to set `phase = "tool_running"` and extend watchdog to `TOOL_WATCHDOG_SEC = 90.0` on `tool_start`; restore `phase = "thinking"` and `PROCESSING_WATCHDOG_SEC = 45.0` on `text_delta`.
    *   In `_run_agent_and_tts()`, always `await self._cancel_active_turn(wait_backend=True)` (or respawn on abort timeout) on `TimeoutError` / backend error before `_recover_from_error()` enters `LISTENING`, preventing un-drained backend replies from leaking into the next turn.
    *   Add `open_sessions_panel(query="", anchor="pill", x=None, y=None)`, `recall_session(query)`, and a background `hud.sock` listener task (reusing the subscription pattern from `scripts/voice_hud_gate.py`) that handles `panel_reply` (`status == "selected"` calls `cmd_resume_session(value)` and speaks a brief confirmation).
    *   In `_process_utterance()`, check `self._pending_panel_prompt` before normal agent routing so yes/no answers either open the OmniPanel filtered to the stored query or cancel cleanly.

#### 13. `./scripts/voice_ipc.py` (Modify — Slice 2)
*   **Type / Scope**: `voice.sock` command dispatcher.
*   **Proposed Changes**:
    *   Add `"sessions_panel"` command forwarding to `bridge.open_sessions_panel(query=arg)`.

#### 14. Tests (Modify — Slices 1–3)
*   `./tests/test_voice_sessions.py`: Add unit tests for `summarize_session_item`, `rank_session_matches`, and `match_best_session` (single clear match, ambiguous tie, zero match).
*   `./tests/test_voice_self_control.py`: Add unit tests for `open_panel`, `find_session`, and pending-panel yes/no resolution.
*   `./tests/test_voice_duplex.py`: Add regression tests covering the `_duck_event` deadlock fix during `PROCESSING` (non-interrupt STT, exception, `rc != 0`), keeping `phase` unchanged while `ducked: true`, and watchdog interrupt before `_enter_listening()`.
*   `./tests/test_voice_bridge.py`: Add tests for monotonic `(epoch, seq, turn_id)` emission, `tool_running` watchdog extension, and Codex stale `turn/completed` filtering.
*   `./tests/test_hud_sock.py`: Add tests for stale `seq` rejection, `epoch` reset on restart, `panel` snapshot replay, and `panel_reply` routing.

#### 15. Plugin Sync & Optional Hyprland Rule
*   Run `./ui/omarchy-shell-plugin/sync.sh` after any QML change so `archer.oa-hud` reloads (per `AGENTS.md`).
*   `~/.config/hypr/omarchy-automation-plugin.lua`: Optional rule matching `^oa-omni-panel$` with `no_anim = true, blur = false` only if live testing shows unwanted compositor blur/animation on `OmniPanel`.

### Verification Plan

*   **Unit Tests:** `.venv/bin/python -m pytest tests/test_voice_sessions.py tests/test_voice_self_control.py tests/test_voice_duplex.py tests/test_voice_bridge.py tests/test_hud_sock.py -q`
*   **Static Analysis:** `ruff check scripts/hud_hub.py scripts/lease_daemon.py scripts/voice_sessions.py scripts/voice_self_control.py scripts/voice_barge_in.py scripts/voice_backend_codex.py scripts/voice_bridge.py scripts/voice_ipc.py tests/`
*   **Plugin Sync & Reload:** `./ui/omarchy-shell-plugin/sync.sh` and confirm zero QML errors in `omarchy-shell` logs.
*   **Live Desktop Verification:**
    1.  Click directly on the tesseract and its glow/backdrop while Chrome/terminal sits underneath; verify clicks pass straight through with no focus loss.
    2.  Publish `panel` open events with anchors `"pill"`, `"top-right"`, `"center"`, and out-of-bounds `{x: 9999, y: 9999}`; confirm clamping, pill-avoidance, live search filtering, `Up`/`Down`/`Enter`/`Escape` focus return, and `panel_reply` round-trip.
    3.  Test voice recall with one unambiguous query (auto-resumes + speaks confirmation), one ambiguous query (asks to open panel, confirm `"yes"` opens filtered OmniPanel), and `"open sessions"` (opens directly).
    4.  Test live voice turn with a long tool call (`> 30 s`) and a brief cough/noise during `PROCESSING`; verify HUD stays in `THINKING`/`TOOL_RUNNING` (never flashes `LISTENING`) and TTS speaks immediately upon completion with no waiting for a second prompt.

--------------------------------------------------------------------------------

*Drafted with EGM*
