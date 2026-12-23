# Configurable Live Screen Stream & 3-Tier Workspace Privacy Guard

*   **Author:** 1bharath-yadav
*   **Status:** Implemented (Phase 1 + Phase 2 live-verified on Hyprland `eDP-1`)
*   **Date:** 2026-12-23

--------------------------------------------------------------------------------

## Overview

`omarchy-automation` (`oa`) currently captures pixels only when an agent calls `oa observe` (or polls inside `capture_with_wait()` at `80 ms` intervals) and checks privacy only on the single focused/requested window. This design adds:

1.  A **3-tier workspace privacy guard** (`ALLOW` | `MASK` | `DENY`) across **all visible mapped windows and layer-shell modals** on the active Hyprland workspace, closing the tiling-leak gap with fractional-scale `#000000` masking in RAM before OCR, `dirty_crops`, disk writes, or buffering.
2.  An **opt-in, configurable screen frame stream** (default `2.0 fps` under `[stream]` in `~/.config/omarchy-automation/config.toml`) backed by a bounded `16 MB` two-tier RAM ring buffer, RLE static-frame deduplication, `privacy_gap` sandwich checks, and compact temporal views (`oa act` brackets, `oa stream timeline`, and a `2×2` `1280×720` contact sheet).

All Python modules stay in `scripts/` (matching the existing repository layout). Capture starts behind a small backend seam using the already-installed `grim -t ppm -` path (Phase 1), with an optional `native/oa_capture.c` helper (`ext-image-copy-capture-v1` + `memfd`) deferred to Phase 2 until `grim` overhead at `2 fps` is measured on `i5-13500H` + `Iris Xe`.

## The Problem

1.  **Tiling privacy leak (active bug today):** Checking only `activewindow` misses sensitive windows visible in an unfocused split on Hyprland. Full-monitor captures and `oa observe` calls expose password managers, auth prompts, or browser sign-in/checkout tabs tiled next to a terminal.
2.  **Single-snapshot blindness:** A single `oa observe` frame cannot show direction or timing of UI change (progress bars, opening dialogs, fading toasts) between agent turns.
3.  **Repeated cold capture cost:** Capturing on every think step repeats compositor grab latency and misses transient states that appeared while the model was reasoning.
4.  **Unbounded capture risk:** Continuous `2 fps` raw `1080p` RGB (`~6.2 MB/frame`, `~12.4 MB/s`) drains battery on `i5-13500H` + `Iris Xe`, prevents Hyprland `misc:vfr = true` from idling, and grows RAM quickly without session gating, deduplication, and hard byte caps.
5.  **Fractional-scale mask skew:** Hyprland IPC reports logical coordinates (`at`, `size`), while `grim` / `wl_shm` captures physical pixels relative to each monitor origin. Masking without subtracting `(mon.x, mon.y)`, multiplying by `mon.scale`, and padding for borders/shadows leaks edges of denied windows at `scale = 1.25` / `1.5`.

## Goals

*   Ship the 3-tier workspace privacy guard (`ALLOW` | `MASK` | `DENY`) across `oa observe`, `oa act`, and `oa stream` using the existing `HyprlandCompositor` IPC socket (no raw `hyprctl` subprocesses).
*   Expose `[stream]` in `~/.config/omarchy-automation/config.toml` (`enabled`, `fps`, `max_keyframes`, `ttl_sec`, `max_memory_mb`, `post_turn_tail_sec`, `history_scale`, `history_format`, `history_quality`).
*   Keep streaming off when `stream.enabled = false` or outside an active agent turn/lease (`post_turn_tail_sec` tail only).
*   Reuse existing `tile_hashes()`, `dirty_tiles()`, and `dirty_crops.py` helpers for RLE static-frame deduplication and change summaries.
*   Apply `#000000` masks in memory **before** RapidOCR, `dirty_crops`, disk writes, or ring-buffer insertion.
*   Provide compact temporal APIs: pre/post-action bracketing (`t_before`, `+250 ms`, `t_settled`), `oa stream timeline`, and `oa stream strip` (`2×2` at `640×360` per tile → `1280×720` JPEG, opt-in `--grid 2x3`).
*   Keep `grim -t ppm -` working out of the box with zero C build step in Phase 1, behind a clean seam for an optional Phase 2 `native/oa_capture.c` helper.

## Non-Goals

*   Moving existing modules out of `scripts/` into a new `src/oa/` tree.
*   Continuous video encoding (H.264/MP4/WebM) or saving frame histories to disk by default.
*   Sending streamed frames to cloud servers or external VLMs.
*   Recording audio or keystrokes alongside frames.
*   Always-on daemon capture while idle.
*   Adding `native/oa_capture.c` before measuring Phase 1 `grim -t ppm -` CPU, RSS, and latency at `2 fps` on this laptop.
*   Supporting non-Hyprland/X11 compositors.

## Critical User Journeys (CUJs)

### CUJ 1: Background denied split stays usable via in-memory masking

*   **Given**: `keepassxc` or a browser `Sign in` window is tiled on the left half of the active workspace; an allowed terminal is focused on the right half (`scale = 1.25`).
*   **When**: The agent runs `oa observe` (full monitor) or `oa observe --window <terminal>`.
*   **Then**: Full-monitor capture masks the left denied rect to `#000000` (with `6 px` border/shadow padding) in RAM before OCR/crops/disk output and returns `redacted_windows` metadata. `oa observe --window <terminal>` succeeds cleanly unless a floating denied window overlaps it. Any `oa act` click inside the denied rect returns `PRIVACY_BLOCKED` (`denied_privacy_zone`).

### CUJ 2: Focused denied window or auth layer-shell modal triggers hard refusal

*   **Given**: Focus moves to `1password`, a browser `Stripe Checkout` tab, or a layer-shell modal (`hyprpolkitagent`, `gcr-prompter`, `pinentry`) maps on the active workspace.
*   **When**: The agent runs `oa observe`, `oa act`, or the stream sampler ticks.
*   **Then**: `oa observe` and `oa act` return `denied_privacy_zone` immediately. The stream sampler discards any in-flight frame (sandwich check) and appends a `{type: "privacy_gap", start_ts, end_ts, reason}` marker without wiping earlier allowed history.

### CUJ 3: Pre-/post-action bracketing and latest-frame reuse

*   **Given**: `stream.enabled = true`, `stream.fps = 2.0`, active turn on an allowed window.
*   **When**: The agent runs `oa act` or `oa observe`.
*   **Then**: `oa act` pins `t_before` (`0 ms`), `t_immediate` (`+250 ms`), and `t_settled` (first frame with diff below threshold) from the ring buffer. `oa observe` may reuse the latest full-res slot when window address, bounds, scale, and age match freshness limits.

### CUJ 4: Temporal inspection via timeline or single `2×2` contact sheet

*   **Given**: A progress bar advances and a transient toast flashes during a 5-second pause.
*   **When**: The agent runs `oa stream timeline --last 6s` or `oa stream strip --last 6s`.
*   **Then**: `timeline` returns merged Hyprland `socket2` events, `privacy_gap` spans, diff percentages, and dirty-crop bounds (with optional lazy RapidOCR only on short-lived small crops). `strip` outputs one `1280×720` JPEG (`2×2`, `640×360` per tile, `2 px` dark gutter, `18 px` timestamp badges).

--------------------------------------------------------------------------------

## Technical Plan (Architecture)

### High-Level Data Flow

```text
  [config.toml: [stream] + [gate]]
                  |
                  v
  +-----------------------------------+   socket2 events   +-------------------------+
  | 3-Tier Workspace Privacy Guard    |<------------------ | Hyprland IPC socket     |
  | (scripts/safety.py +              |                    | (clients, layers,       |
  |  scripts/compositor.py)           |                    |  monitors, socket2)     |
  |  -> ALLOW | MASK(rects) | DENY    |                    +-------------------------+
  +----------------+------------------+
                   |
         pre-check + post-check (sandwich)
                   |
                   v
  +-----------------------------------+
  | Capture Backend Seam              |   Phase 1: grim -t ppm - (zero build)
  | (scripts/capture_client.py)       |   Phase 2: native/oa_capture.c
  +----------------+------------------+            (ext-image-copy-capture-v1 + memfd,
                   |                                exit 42 on stopped)
                   v
  [apply_privacy_mask() -> #000000 in RAM BEFORE OCR / dirty_crops / disk / ring]
                   |
                   v
  +----------------------------------------------------------------+
  | Two-Tier RAM Ring Buffer (scripts/frame_stream.py)             |
  |  - Latest slot: 1x full-res RGB (~6.2 MB)                      |
  |  - History ring: <=30 RLE-deduped 960x540 JPEG/WebP (~25-60KB) |
  |  - Hard caps: max_memory_mb = 16, ttl_sec = 30, fps = 0.5..4.0 |
  |  - Privacy gaps + fused Hyprland event/crop timeline           |
  +----------------+---------------------+-------------------------+
                   |                     |
         +---------+---------+           +-------------+
         v                   v                         v
     oa observe        oa act bracket        oa stream status|timeline|strip
     (fresh reuse +    (t_before/+250ms      (2x2 640x360 -> 1280x720 JPEG,
      redacted_windows) /t_settled)           opt-in --grid 2x3)
```

### 3-Tier Workspace Privacy Policy

| Active Workspace Scenario | `oa observe` (Full Monitor) | `oa observe --window` | `oa act` (Click / Type) | `oa stream` Tick |
| :--- | :--- | :--- | :--- | :--- |
| Focused window matches denylist | `DENY` (`PRIVACY_BLOCKED`) | `DENY` | `DENY` | Skip + `privacy_gap` |
| Denied layer-shell / modal mapped (`hyprpolkitagent`, `gcr-prompter`, `pinentry`) | `DENY` | `DENY` | `DENY` | Skip + `privacy_gap` |
| Background tiled window matches denylist | `MASK` (`#000000` + `redacted_windows`) | `ALLOW` (unless overlapped by floating denied window) | `ALLOW` outside rect; `DENY` inside rect | `MASK` in RAM before buffer insert |
| Floating/pinned denied window overlaps allowed window | `MASK` (`#000000`) | `MASK` intersection (`DENY` if `> 50%` covered) | `DENY` inside floating rect | `MASK` in RAM before buffer insert |

**Fractional-scale mask math (critical invariant):**
For a denied window `(win_x, win_y, win_w, win_h)` on monitor `(mon_x, mon_y, mon_scale)` with `pad_px = 6`:
*   `px_x1 = max(0, int((win_x - mon_x) * mon_scale) - pad_px)`
*   `px_y1 = max(0, int((win_y - mon_y) * mon_scale) - pad_px)`
*   `px_x2 = min(frame_w, int((win_x - mon_x + win_w) * mon_scale) + pad_px)`
*   `px_y2 = min(frame_h, int((win_y - mon_y + win_h) * mon_scale) + pad_px)`

### Configuration Schema (`~/.config/omarchy-automation/config.toml`)

```toml
[stream]
enabled = false             # opt-in until live benchmark passes
fps = 2.0                   # clamped to 0.5..4.0
max_keyframes = 30          # unique changed frames retained in history ring
ttl_sec = 30                # expire entries older than ttl_sec
max_memory_mb = 16          # hard RAM cap across latest slot + history ring
post_turn_tail_sec = 8      # continue briefly after turn completes
history_scale = "960x540"   # encoded thumbnail size for history ring
history_format = "jpeg"     # jpeg | webp
history_quality = 78        # 50..90
strip_grid = "2x2"          # default 2x2 (640x360 tiles -> 1280x720); opt-in 2x3
```

### Contact Sheet Defaults

*   **Default `2×2`:** `640×360` per tile → `1280×720` JPEG (`quality = 82`), downscaled with `cv2.INTER_AREA`, `2 px` dark gutter, `18 px` high-contrast timestamp badge (`t-5.5s`, `t-3.0s`, `t-1.0s`, `t-0.0s`). Keeps `11–14 px` desktop text at `3.7–4.7 px` (still readable for headings, modal titles, progress bars, and button states) within a single image-token budget.
*   **Opt-in `--grid 2x3`:** `480×270` per tile for macro-motion checks where text legibility is not needed.

--------------------------------------------------------------------------------

## Alternatives Considered

### Alternative A: Ship `native/oa_capture.c` Immediately in Phase 1

*   **Pros**: Lowest steady-state latency (`~1–3 ms/frame`), true zero-copy `memfd`, compositor damage rectangles, `< 1%` CPU.
*   **Cons**: Adds C build tooling (`gcc`, `wayland-scanner`, `wayland-protocols`), staging-protocol version churn (`ext-image-copy-capture-v1`), and `wl_output` hotplug edge cases before validating how often `oa stream` is actually used and how `grim -t ppm -` performs at `2 fps` on this machine.
*   **Reason for Rejection**: Deferred to Phase 2 behind `scripts/capture_client.py` seam. Phase 1 ships immediately with zero build step using `grim -t ppm -` and gets benchmarked first; `native/oa_capture.c` lands only if `grim` overhead exceeds budget (`> 15–25 ms/frame` or `> 3%` CPU).

### Alternative B: Pure Python Wayland Bindings (`pywayland` / `cffi`)

*   **Pros**: Single language in repo.
*   **Cons**: `cffi` compilation friction during `uv sync`, lags behind staging XMLs, extra buffer copies across `cffi`, and `asyncio` / `wl_display_prepare_read` deadlock hazards.
*   **Reason for Rejection**: Rejected in favor of `grim -t ppm -` (Phase 1) and standalone `native/oa_capture.c` (Phase 2).

### Alternative C: Always-On Stream While `oa-session.target` Is Warm

*   **Pros**: Frame history always available even before the first turn starts.
*   **Cons**: Breaks Hyprland `misc:vfr = true`, wakes Iris Xe twice per second continuously during idle coding/reading, wastes battery.
*   **Reason for Rejection**: Tied to active agent turn/lease plus `post_turn_tail_sec = 8`.

### Alternative D: Hard-Refuse All Captures Whenever Any Background Split Is Denied

*   **Pros**: Simpler privacy code path.
*   **Cons**: Breaks normal tiling workflows (e.g., keeping KeePassXC or a banking tab open in a side split while working in the focused terminal).
*   **Reason for Rejection**: Replaced by 3-tier `ALLOW` / `MASK` / `DENY` policy with fractional-scale `#000000` masking and `6 px` padding.

### Alternative E: Default `2×3` Contact Sheet (`480×270` per Tile)

*   **Pros**: Shows 6 timestamps instead of 4.
*   **Cons**: Shrinks `11–14 px` desktop text to `2.7–3.5 px`, turning toast messages and button labels into unreadable blur.
*   **Reason for Rejection**: Default set to `2×2` (`640×360` per tile → `1280×720`); `2×3` stays opt-in via `--grid 2x3`.

### Alternative F: New `src/oa/` Package Layout

*   **Pros**: Matches generic Python template conventions.
*   **Cons**: Splits modules across two directories (`scripts/` and `src/oa/`), breaking existing imports, tests, and systemd unit paths.
*   **Reason for Rejection**: All modules stay in `scripts/`.

--------------------------------------------------------------------------------

## Non-Functional Requirements

*   **Security & Privacy:** Denied-window checks run before capture and again after copy (sandwich check). Masking happens on the raw in-memory array before OCR, `dirty_crops`, disk writes, or ring-buffer insertion. No frames leave the machine and no histories touch disk by default.
*   **Performance & RAM:** `<= 16 MB` hard RAM cap (`6.2 MB` latest raw + `<= 10 MB` encoded history). Phase 1 `grim -t ppm -` benchmark target on `i5-13500H` + `Iris Xe`: measure CPU %, RSS, and frame-to-NumPy ms at `2 fps` over `60 s` to decide whether Phase 2 `native/oa_capture.c` is needed.
*   **Rollout & Rollback:** The 3-tier workspace privacy guard ships unconditionally (fixes an active leak). `[stream]` defaults to `enabled = false` until live benchmark verification passes; rollback is setting `enabled = false` in `config.toml`.

--------------------------------------------------------------------------------

## Detailed Implementation Plan

### Target Files to Create/Modify

#### 1. `scripts/compositor.py` (Modify)

*   **Type / Scope**: Hyprland IPC adapter.
*   **Proposed Changes**: Extend `WindowInfo` (or add a companion `VisibleWindow` dataclass) to expose `floating: bool`, `pinned: bool`, `hidden: bool`, `monitor_x: int`, `monitor_y: int`, and `monitor_w/h` alongside existing fields. Add `list_workspace_windows()` (filtered to active workspace, `mapped == true`, `hidden == false`) and `list_mapped_layers()` via existing `query_hypr_json("j/clients" | "j/layers" | "j/monitors")` — zero raw `hyprctl` calls.

#### 2. `scripts/safety.py` (Modify)

*   **Type / Scope**: Privacy & policy engine.
*   **Proposed Changes**: Add `PrivacyVerdict` (`action: "allow" | "mask" | "deny"`, `reason: str`, `mask_rects: tuple[tuple[int, int, int, int], ...]`, `redacted_windows: tuple[str, ...]`), `logical_rect_to_px_rect(win_rect, mon_origin, scale, frame_size, pad_px=6)`, `check_workspace_privacy(policy, *, windows, layers, target_window=None, full_monitor=True) -> PrivacyVerdict`, `apply_privacy_mask(rgb_array, mask_rects) -> np.ndarray`, and `point_in_denied_rect(x, y, mask_rects) -> bool`. Apply the `> 50%` overlap hard-refusal rule for floating denied windows covering `--window` targets.

#### 3. `scripts/daemon.py` (Modify)

*   **Type / Scope**: Core automation service.
*   **Proposed Changes**: Replace the single-window `match_privacy_zone()` check in `observe_snapshot()` and `_handle_act()` with `check_workspace_privacy()`. Apply `apply_privacy_mask()` immediately after `_grab_fast()` before OCR, `dirty_crops`, crop saving, `--image`/`--som` rendering, or buffering; include `redacted_windows` in `observe` responses. Refuse `oa act` coordinates falling inside any denied rect. Attach optional `FrameStream` lifecycle hooks (start on active turn when `stream.enabled = true`, stop after `post_turn_tail_sec`).

#### 4. `scripts/capture_client.py` (Create)

*   **Type / Scope**: Capture backend seam (`~120–160` lines).
*   **Proposed Changes**: Define `CaptureFrame(rgb, ts_ns, w, h, damage_rects)` and `CaptureClient` protocol. Implement `GrimCaptureClient` using `grim -t ppm -` (reusing `parse_ppm` / monitor geometry logic from `scripts/compositor.py`). Leave clean probe seam for optional Phase 2 `NativeCaptureClient` spawning `native/oa_capture` (auto-respawning on exit code `42`).

#### 5. `scripts/frame_stream.py` (Create)

*   **Type / Scope**: Two-tier RAM ring buffer + temporal renderer (`~240–280` lines).
*   **Proposed Changes**: Implement `StreamConfig` (loaded from `[stream]` in `oa_config.py`), `FrameEntry`, `PrivacyGap`, `RingBuffer` (`1` latest raw RGB slot + `deque` of up to `max_keyframes` JPEG/WebP `960×540` keyframes, RLE static-frame dedup via `tile_hashes()` / `dirty_tiles()`, `ttl_sec` and `max_memory_mb` enforcement, sandwich privacy check using `check_workspace_privacy()`), action bracket pinning (`t_before`, `t_immediate +250 ms`, `t_settled`), `timeline(last_sec)` fusion (Hyprland `socket2` events + diff % + dirty crops + optional lazy RapidOCR on transient crops), and `render_contact_sheet(grid="2x2")` (`640×360` per tile → `1280×720` JPEG, `quality=82`, `cv2.INTER_AREA`, `2 px` dark gutter, `18 px` timestamp badge).

#### 6. `scripts/stream_cli.py` & `scripts/cli.py` (Create / Modify)

*   **Type / Scope**: CLI surface (`~140` lines).
*   **Proposed Changes**: Register `oa stream status|timeline|strip` (`--last 6s`, `--grid 2x2|2x3`, `--ocr-transient`, `--json`), following existing TOON-default / `--json` AXI conventions.

#### 7. `scripts/setup.sh`, `docs/INSTALL.md`, `~/.config/omarchy-automation/config.toml` (Modify)

*   **Type / Scope**: Config template & documentation.
*   **Proposed Changes**: Document commented `[stream]` defaults (`enabled = false`, `fps = 2.0`, `max_keyframes = 30`, `ttl_sec = 30`, `max_memory_mb = 16`, `post_turn_tail_sec = 8`, `strip_grid = "2x2"`).

#### 8. `tests/test_safety.py`, `tests/test_frame_stream.py` (Modify / Create)

*   **Type / Scope**: Offline unit test suite (no Hyprland required).
*   **Proposed Changes**:
    *   `tests/test_safety.py`: Expand to cover `30`-case false-positive fixture (Stripe docs, GitHub OAuth PRs, `auth.py`, localhost dev login, pricing pages, tax/medical article titles), `ALLOW`/`MASK`/`DENY` matrix (focused, layer-shell modal, background tiled split, floating overlap `<= 50%` vs `> 50%`), `1.25×` and `1.5×` fractional-scale + multi-monitor mask math, and `point_in_denied_rect()`.
    *   `tests/test_frame_stream.py`: Verify RLE dedup (`10` identical frames = `1` slot with extended `duration_ms`), `16 MB` hard cap eviction, `ttl_sec` expiry, `privacy_gap` sandwich-check drops (denied pre-check or post-check), `t_before`/`t_immediate`/`t_settled` bracketing, and exact `1280×720` JPEG output from `2×2` contact sheet (`2×3` opt-in).

#### 9. Phase 2 — Deferred Until Benchmarked (`native/oa_capture.c`, `native/Makefile`)

*   **Type / Scope**: Optional standalone C helper (not created in Phase 1).
*   **Trigger**: Only create if Phase 1 `grim -t ppm -` benchmark at `2 fps` for `60 s` on `i5-13500H` + `Iris Xe` exceeds `15–25 ms/frame` or `3%` CPU. Uses `ext-image-copy-capture-v1` + `zwlr_screencopy_manager_v1` fallback, double-buffered `memfd` (`SCM_RIGHTS`), 1-line JSON frame headers with compositor `damage_rects`, and exit code `42` on `stopped`.

### Verification Plan

*   **Static Analysis & Linting:** `uv run ruff check scripts/ tests/`
*   **Unit Tests:** `uv run pytest -q tests/test_safety.py tests/test_gate_policy.py tests/test_oa_config.py tests/test_frame_stream.py` (plus full `tests/` regression pass)
*   **Live Hyprland Tiling-Leak Test:** Open a dummy denied window (`foot` or browser with title `"Sign in - Example"`) tiled next to an allowed terminal at `scale = 1.25`; verify `oa observe` masks the denied rect completely to `#000000`, returns `redacted_windows`, and `oa act click` inside the rect returns `denied_privacy_zone`.
*   **Phase 1 Benchmark (`i5-13500H` / `Iris Xe`):** Sample `grim -t ppm -` at `2 fps` for `60 s`; record median/p95 frame-to-NumPy latency, RSS, and CPU % to decide whether Phase 2 `native/oa_capture.c` is warranted.

--------------------------------------------------------------------------------

### Reconciliation Against `concepts_brief.md`

*   No contradictions found. `concepts_brief.md` references this design as the planned configurable `2 fps` stream and documents window privacy rules (`deny_apps`, `deny_titles`, `[apps.*]`) for the launch film.

--------------------------------------------------------------------------------

*Drafted with EGM*
