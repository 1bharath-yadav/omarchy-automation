# On-Demand Warm Session Pool

*   **Author:** 1bharath-yadav
*   **Status:** Approved
*   **Date:** 2026-12-22

--------------------------------------------------------------------------------

## Overview

This document defines a single, on-demand warm session lifecycle for the desktop automation, perception, speech, and agent-bridge processes on Arch Linux + Hyprland (`i5-13500H`, Intel `Iris Xe`, `15.3 GB` shared RAM). At idle, only a small lease daemon stays active (`~15 MB` RSS). On the first trigger, the full working set warms up inside a bounded memory slice (`5.8 GB` soft / `6.8 GB` hard cap), stays resident throughout active use and for `15` minutes after the last activity signal, and stops together when the lease expires.

## The Problem

Each component currently manages its own idle lifecycle independently:

*   `systemd/omarchy-automation.service` runs continuously at login (`PartOf=graphical-session.target`) and keeps its own `OMARCHY_AUTOMATION_MODEL_TTL=300` (`5 min`) timer in `scripts/daemon.py`. After `5` minutes idle, models unload and the next `oa observe` pays cached compile plus cold first-pass overhead (`~1.4–2.0 s` live).
*   `systemd/ptts-proxy.socket` and `systemd/ptts-proxy.service` maintain a separate `15 min` idle timeout (`systemd-socket-proxyd --exit-idle-time=15m`) around `ptts-server.service` (`StopWhenUnneeded=true`).
*   Any future voice agent bridge (`omp`, `codex`, `claude`) and any optional Tier 2 vision model would add a third and fourth separate idle timer.

Because timers do not coordinate, one component unloads while another is still in use, producing uneven latency spikes and risking concurrent memory overlap above what the `15.3 GB` machine can hold alongside a browser and editor. Raising every timer independently leaves RAM occupied even when the user is not running automation.

The project also spans more than window automation (perception, annotation, speech, HUD, and multi-agent voice control), raising the question of whether to keep or replace the `omarchy-automation` name.

## Goals

*   Keep baseline idle RSS for the entire stack under `50 MB` when no session is active.
*   On any trigger (CLI call, hotkey, voice start, or daemon call), bring all configured session services into a warm state together and keep them warm until `900 s` (`15 min`) after the last activity event across any participant.
*   Guard host memory with a cgroup ceiling (`MemoryMax=6.8G`, `MemorySwapMax=0`, no aggressive `MemoryHigh` throttle) paired with a `5 s` `MemAvailable` watchdog (`< 2.0 GiB` sheds optional Tier 2 or stops the session) because legacy `i915` GPU buffers can undercount cgroup `memory.current`.
*   Ensure a single worker crash restarts only that worker rather than tearing down the entire active session.
*   Preserve existing CLI exit codes, `Esc`×2 abort handling, and privacy rules in `~/.config/omarchy-automation/rules.toml`.

## Non-Goals

*   Replacing `systemd --user` with a custom process supervisor.
*   Keeping models resident across reboots or permanently at login.
*   Running Tier 2 VLM (`Holo2-4B` or `LFM3-VL-2B`) by default in every session before benchmarking its actual warm RSS on this machine.
*   Changing `scripts/perception.py` detection algorithms (covered in `./perception-speed-v2.md`).
*   Implementing voice streaming or CLI adapters (covered in `./multi-agent-voice-bridge.md`).

## Open Questions

None open. All design decisions for this draft are recorded below.

## Critical User Journeys (CUJs)

### CUJ 1: Cold Session Wake on First Trigger

*   **Given**: The user logged in more than `15` minutes ago; `oa-lease.service` is running (`~15 MB` RSS), and `oa-session.target` is inactive.
*   **When**: The user runs `oa observe` or presses the voice-session hotkey.
*   **Then**: The client sends a wake request over `$XDG_RUNTIME_DIR/oa/lease.sock`. The lease daemon starts `oa-session.target`, waits until participating units report ready (or times out with a clear error), records `last_activity_ns`, and serves the request. Subsequent requests within `15` minutes hit warm processes with zero model load delay.

### CUJ 2: Rolling 15-Minute Activity Extension

*   **Given**: A warm session is active and the user runs `oa observe` at `T+0`, sends a voice turn at `T+10m`, and runs `oa act click` at `T+22m`.
*   **When**: Each action completes or streams activity.
*   **Then**: Each component sends `PING\n` over `$XDG_RUNTIME_DIR/oa/lease.sock` (`AF_UNIX SOCK_STREAM`, short non-blocking timeout), resetting the `900 s` countdown to `T+37m`. Nothing unloads at `T+15m` or `T+25m`.

### CUJ 3: Clean Cooldown After 15 Minutes Idle

*   **Given**: No heartbeat arrives for `900 s` after `T+22m`.
*   **When**: The lease timer expires at `T+37m`.
*   **Then**: The lease daemon stops `oa-session.target`. All `PartOf=` services exit within `TimeoutStopSec=5`, freeing CPU/iGPU memory back to `< 50 MB` idle baseline.

### CUJ 4: Single-Worker Crash Isolation

*   **Given**: An active warm session is running perception, TTS, and the voice bridge.
*   **When**: One worker crashes unexpectedly.
*   **Then**: Because the target uses `Wants=` and workers use `PartOf=`, `systemd` restarts only the failed worker (`Restart=on-failure`) without shutting down the other warm services or clearing their caches.

### CUJ 5: Memory Ceiling Protection

*   **Given**: A user opens heavy browser tabs while the warm session runs inside `oa-warm.slice`.
*   **When**: Combined CPU + `i915` GPU allocations push host `MemAvailable` below `2.0 GiB` (or anonymous heap hits `MemoryMax=6.8G`).
*   **Then**: The `5 s` watchdog inside `lease_daemon.py` sheds optional Tier 2 or stops `oa-session.target` before the kernel OOM-kills Hyprland or stalls Python/OpenVINO in swap.

## Technical Plan (Architecture)

```text
Trigger (CLI `oa` / voice hotkey / optional socket wake)
   |
   +--> Single AF_UNIX SOCK_STREAM: "WAKE\n" | "PING\n" | "STATUS\n"
   v
oa-lease.service (stdlib asyncio, ~15 MB RSS, OUTSIDE warm slice)
   |  - PartOf=graphical-session.target, After=graphical-session.target
   |  - 4-state machine: COLD -> STARTING -> WARM -> STOPPING -> COLD
   |  - pending_rewake flag handles heartbeat/WAKE arriving during STOPPING
   |  - startup check: systemctl --user is-active --quiet -> recover as WARM
   |  - 5 s watchdog: /proc/meminfo MemAvailable < 2.0 GiB + fdinfo drm-resident-memory
   |  - awaits systemctl --user start|stop oa-session.target (Type=notify READY=1)
   v
oa-session.target  [Wants= workers; NO BindsTo=]
   |
   +-- oa-warm.slice (MemoryMax=6.8G, MemorySwapMax=0; NO MemoryHigh throttle)
         |
         +-- omarchy-automation.service (Type=notify, TimeoutStartSec=25s, TTL=0, PartOf= target)
         +-- ptts-server.service        (Type=notify or ready check, TimeoutStartSec=25s, PartOf= target)
         +-- oa-voice.service     (optional, PartOf= target; persistent stdio agent bridge)
```

### Decision Options for Author Selection

#### A. Stack Coordination Topology

*   **Option 1: Target + Lease Daemon (`systemd --user` `Wants=` / `PartOf=`)**
    *   *Mechanism*: One small Python daemon (`~15 MB`) listens on `lease.sock`, starts `oa-session.target` on wake, resets a `900 s` timer on `SOCK_DGRAM` pings, and stops the target on expiry.
    *   *Trade-offs*: Single source of truth for idle expiry; atomic cooldown; easy inspection via `systemctl --user status`. Adds one always-on daemon and requires `Type=notify` or readiness polling on wake.
    *   *Failure conditions*: If `lease.service` crashes while the target is active, nothing stops the target until the lease restarts and begins a fresh countdown (or the user stops the target manually).
*   **Option 2: Independent Per-Service Idle Timers (`900 s` each)**
    *   *Mechanism*: Raise `OMARCHY_AUTOMATION_MODEL_TTL=900`, keep `systemd-socket-proxyd --exit-idle-time=15m`, and add a `900 s` idle exit inside the voice bridge.
    *   *Trade-offs*: Zero new coordination daemon; smallest code diff.
    *   *Failure conditions*: Timers drift apart (`TTS` unloads during a `16 min` vision-only task, or `perception` stays cold during voice-only chat); no shared cgroup memory ceiling unless a shared `.slice` is still added.
*   **Option 3: Single Monolith Supervisor Process**
    *   *Mechanism*: One Python process spawns and manages perception, TTS, and agent child processes directly without separate `systemd` units.
    *   *Trade-offs*: Simple IPC and exact shutdown ordering in Python.
    *   *Failure conditions*: Loses `systemd` per-service crash restart, journal logs, and easy standalone `systemctl --user` control of `ptts-server.service`.

#### B. Cold-Start Wake Scope (Decided: Eager Wake)

*   **Chosen by author: Eager Wake.** First trigger starts `omarchy-automation.service`, `ptts-server.service`, and `oa-voice.service` in parallel via `oa-session.target` `Wants=` and keeps all three resident until `900 s` after the last heartbeat.
*   *Rejected alternative (Lazy Wake Inside a Shared Lease):* Rejected by author to avoid a cold TTS/agent pause when switching from vision/CLI actions to voice mid-session.
*   *Accepted trade-off:* Higher baseline RAM and battery draw during CLI-only sessions and a longer first-ever wake (`~1.5–3+ s` while Vulkan TTS and OpenVINO initialize).

### Stress-Test & Blind Spots (Verified Against Host Kernel 7.3 + `systemd 262` + `i915`)

*   **`i915` GPU buffers undercount cgroup v2 `MemoryMax`:** `user-1000.slice` exposes only `cpu memory pids` (no `dmem` controller), and this laptop runs legacy `i915` (45 refs; `xe` has 0 refs). Active OpenVINO `GPU.0` and Vulkan `ptts-server` buffers can leave `memory.current` under-reporting actual physical RAM by `500 MB–1.5 GB`. Keep `MemoryMax=6.8G` as a heap-leak cap only, and add a `5 s` `/proc/meminfo` (`MemAvailable < 2.0 GiB`) + `/proc/<pid>/fdinfo/*` (`drm-resident-memory`) watchdog inside `lease_daemon.py`.
*   **`MemoryHigh=5.8G` + `MemorySwapMax=1G` throttling trap:** Crossing `MemoryHigh` triggers synchronous kernel throttling (`mem_cgroup_handle_over_high`), and swapping ML tensors turns `120 ms` perception into multi-second stalls. Drop `MemoryHigh` (or place it right under `MemoryMax` at `6.6G`) and set `MemorySwapMax=0`.
*   **`ptts-proxy.socket` orphan leak:** Removing `StopWhenUnneeded=true` from `ptts-server.service` while keeping `ptts-proxy.socket` lets a cold call to `127.0.0.1:8880` start `ptts-server.service` outside the target and leak it permanently after `ptts-proxy.service` exits idle. Either drop the proxy units and bind `ptts-server.service` directly on `:8880`, or replace `Requires=` with `ExecStartPre=` calling `WAKE`.
*   **`Type=simple` early-return race:** `omarchy-automation.service` is currently `Type=simple`, so `systemctl --user start oa-session.target` returns in `~5 ms` before Python binds `omarchy-automation.sock` or compiles OpenVINO models. Switch workers to `Type=notify` (sending `READY=1` to `NOTIFY_SOCKET` after bind + warm-up) with `TimeoutStartSec=25s` so a wedged NEO shader compile fails cleanly instead of hanging `WAKE`.
*   **Stop-vs-heartbeat race & crash recovery:** A `PING` arriving right after the `900 s` timer triggers `systemctl --user stop` is dropped unless `lease_daemon.py` tracks `COLD -> STARTING -> WARM -> STOPPING -> COLD` with `pending_rewake`. On daemon startup, run `systemctl --user is-active --quiet oa-session.target` so a restart while warm restores `state = WARM` with a fresh `900 s` lease instead of leaking RAM.
*   **Clean `SIGTERM` exit status:** Set `SuccessExitStatus=SIGTERM 143` (or exit `0` on `SIGTERM`) so target stops do not mark units failed in `systemctl --failed`.
*   **`BindsTo=` hazard:** Using `BindsTo=` on `oa-session.target` causes one crashed worker to stop the entire target and wipe healthy caches. Only `Wants=` on the target and `PartOf=` on workers avoids cascading teardown.
*   **Model-TTL double-timer conflict:** `scripts/daemon.py` runs `maybe_unload_models()` every `300 s`. Disable it (`OMARCHY_AUTOMATION_MODEL_TTL=0`) when leased.
*   **Hyprland env ordering:** `omarchy-automation.service` requires `WAYLAND_DISPLAY` and `HYPRLAND_INSTANCE_SIGNATURE` in `systemctl --user show-environment` before `graphical-session.target`. Attach `PartOf=graphical-session.target` and `After=graphical-session.target` to `oa-lease.service`.
*   **Project naming decision:** Decided by author — keep `omarchy-automation` (`oa`) for CLI, config, state, cache, and `omarchy-automation.service`; use `oa-warm.slice`, `oa-session.target`, `oa-lease.service`, and `oa-voice.service` for the new units.

## Alternatives Considered

### Alternative A: Keep `omarchy-automation.service` Running Continuously With Higher TTL (`3600 s`)

*   **Pros**: One env-var change (`OMARCHY_AUTOMATION_MODEL_TTL=3600`); zero new units.
*   **Cons**: Holds `~1–1.6 GB` RAM for an hour after any stray `oa observe`, does not coordinate `ptts-server` or voice bridge lifetimes, and provides no shared `MemoryMax` guardrail.
*   **Reason for Rejection**: Contradicts the requirement for minimal idle RAM and a single `15`-minute shared warm window.

### Alternative B: `BindsTo=` on `oa-session.target`

*   **Pros**: Guarantees all-or-nothing state if any required unit disappears.
*   **Cons**: One transient crash in TTS or OCR tears down every other healthy warm service and forces full re-initialization.
*   **Reason for Rejection**: Fails the crash-isolation requirement; `Wants=` + `PartOf=` achieves coordinated start/stop without cascading crashes.

### Alternative C: `systemd` Built-Ins Only (`RuntimeMaxSec=`, `.timer`, `sd-varlink`)

*   **Pros**: Zero custom lease daemon process.
*   **Cons**: `RuntimeMaxSec=` is a fixed wall-clock cap (kills active sessions mid-utterance at minute 15); `.timer` cannot reset on lightweight IPC pings without restarting a dummy unit on every event; `systemd-socket-proxyd` only tracks one socket; `sd-varlink` adds unnecessary protocol code when `systemctl --user` only runs on `COLD <-> WARM` transitions (`~10` times/day).
*   **Reason for Rejection**: None of the built-in primitives implement a rolling multi-service idle lease cleanly.

## Non-Functional Requirements

*   **Security & Privacy**: `lease.sock` must live under `$XDG_RUNTIME_DIR` with `0700` directory mode / `0600` socket mode so only the owning user can wake or extend the session.
*   **Performance & Latency**: Single `AF_UNIX SOCK_STREAM` socket with a short non-blocking timeout (`<= 50 ms`) for `PING\n` (returns `OK\n` without blocking on `systemctl` because `lease_daemon.py` uses `asyncio.create_subprocess_exec`). Avoid dual `SOCK_DGRAM` + `SOCK_STREAM` code paths.
*   **Rollout & Rollback**: Ship behind new systemd units without deleting existing `omarchy-automation.service` or `ptts-proxy.socket` until verified; rollback is `systemctl --user disable --now oa-lease.service` and re-enabling the existing units.

### Additional Resources

*   `./systemd/omarchy-automation.service`
*   `./systemd/ptts-proxy.socket`
*   `./systemd/ptts-proxy.service`
*   `./systemd/ptts-server.service`
*   `./scripts/daemon.py`
*   `./benchmarks/EXPERIMENTS.md`

### Future Improvements

*   **Status HUD / CLI view**: Extend `oa daemon status` to report lease state (`cold` / `warm`), remaining seconds until cooldown, and current `oa-warm.slice` RSS.
*   **Optional Tier 2 VLM slot (deferred by author)**: Keep Tier 2 VLM strictly outside `oa-session.target` until a candidate (`Holo2-4B` or `LFM3-VL-2B`) is benchmarked locally for warm RSS and latency.

--------------------------------------------------------------------------------

## Detailed Implementation Plan

### Target Files to Create/Modify

#### 1. `scripts/lease_daemon.py` (Create)

*   **Type / Scope**: Python `asyncio` daemon (`< 220` lines, stdlib-only).
*   **Proposed Changes**: Bind a single `$XDG_RUNTIME_DIR/oa/lease.sock` (`AF_UNIX SOCK_STREAM`, mode `0600`) accepting `"WAKE\n"`, `"PING\n"`, and `"STATUS\n"`. Implement the `COLD -> STARTING -> WARM -> STOPPING -> COLD` state machine with `pending_rewake` and `asyncio.Event` wake coalescing. On startup, check `systemctl --user is-active --quiet oa-session.target` to recover active sessions as `WARM`. Run `systemctl --user start|stop` via `asyncio.create_subprocess_exec` with `30 s` `asyncio.wait_for` timeout. Run a `5 s` memory watchdog reading `/proc/meminfo` (`MemAvailable < 2.0 GiB`) and `/proc/<pid>/fdinfo/*` (`drm-resident-memory`). Exit `0` cleanly on `SIGTERM`/`SIGINT`.

#### 2. `scripts/lease_client.py` (Create)

*   **Type / Scope**: Small Python helper (`< 80` lines, stdlib-only).
*   **Proposed Changes**: Expose `touch_lease()` (short-timeout `PING\n` over `SOCK_STREAM`, swallows missing-socket/timeout) and `wake_lease(timeout_sec)` (blocking `"WAKE\n"` handshake). Used by CLI and daemon handlers.

#### 3. `systemd/oa-warm.slice`, `systemd/oa-session.target`, `systemd/oa-lease.service` (Create)

*   **Type / Scope**: systemd user units.
*   **Proposed Changes**: Define `MemoryMax=6.8G`, `MemorySwapMax=0` (no aggressive `MemoryHigh` throttle) in the slice; define `Wants=` for member services in the target (no `BindsTo=`); enable only `oa-lease.service` with `PartOf=graphical-session.target`, `After=graphical-session.target`, and `SuccessExitStatus=SIGTERM 143`.

#### 4. `systemd/omarchy-automation.service` and `systemd/ptts-server.service` (Modify); `systemd/ptts-proxy.socket` and `systemd/ptts-proxy.service` (Remove)

*   **Type / Scope**: Existing systemd user units.
*   **Proposed Changes**: Move processes into `Slice=oa-warm.slice`, attach `PartOf=oa-session.target`, switch `omarchy-automation.service` to `Type=notify`, set `TimeoutStartSec=25s`, `TimeoutStopSec=5`, `SuccessExitStatus=SIGTERM 143`, and `OMARCHY_AUTOMATION_MODEL_TTL=0`. Decided by author: remove `ptts-proxy.socket` and `ptts-proxy.service`, remove `StopWhenUnneeded=true` from `ptts-server.service`, and bind `ptts-server.service` directly to `127.0.0.1:8880`. Note: callers using `scripts/tts-say` must ensure `WAKE` runs first if `oa-session.target` is cold.

#### 5. `scripts/daemon.py` and `scripts/rpc_client.py` (Modify)

*   **Type / Scope**: Existing daemon RPC server and client.
*   **Proposed Changes**: In `daemon.py`, send `READY=1` to `NOTIFY_SOCKET` (stdlib `AF_UNIX SOCK_DGRAM`) after socket bind + optional model warm-up, disable internal TTL unload when `OMARCHY_AUTOMATION_MODEL_TTL=0`, exit `0` cleanly on `SIGTERM`, and call `touch_lease()` on every `observe`, `act`, `annotate`, and `daemon steer` RPC. In `rpc_client.py`, replace `start_daemon_background()`'s raw `sys.executable` spawn (decided by author) so `oa daemon start` calls `wake_lease()` and `oa daemon stop` calls `systemctl --user stop oa-session.target`.

#### 6. `scripts/setup.sh` and `scripts/setup_integrations.py` (Modify)

*   **Type / Scope**: Installer and health check.
*   **Proposed Changes**: Install/enable `oa-lease.service` and unit files, keep backward-compatible symlinks if renamed, and verify slice/lease health in `setup --check`.

#### 7. `tests/test_lease.py` (Create)

*   **Type / Scope**: Unit tests.
*   **Proposed Changes**: Test monotonic deadline extension on heartbeat, expiry triggering stop callback with fake clock, non-blocking `touch_lease()` on missing socket, and `OMARCHY_AUTOMATION_MODEL_TTL=0` disabling internal unload in `AutomationService.maybe_unload_models()`.

### Verification Plan

*   **Unit Tests**: `uv run pytest -q` (must pass all existing `67` tests plus new `test_lease.py`, covering the 4-state machine, `pending_rewake` during `STOPPING`, crash recovery when target is already active, concurrent `WAKE` coalescing, `MemAvailable` watchdog trigger, and `OMARCHY_AUTOMATION_MODEL_TTL=0`).
*   **Static Analysis & Linting**: `uv run ruff check scripts/ tests/`
*   **Manual Integration**:
    *   Verify `systemctl --user show-environment | grep -E 'WAYLAND_DISPLAY|HYPRLAND_INSTANCE_SIGNATURE'`.
    *   Verify idle RSS after stopping `oa-session.target` (`systemd-cgtop` / `systemctl --user status oa-warm.slice`).
    *   Trigger `oa observe` from cold, confirm `WAKE` blocks until `READY=1` and never hits `ConnectionRefusedError`.
    *   Hit `127.0.0.1:8880` while cold and confirm `ptts-server.service` does not orphan outside the lease.
    *   Run with short test TTL (`lease_ttl_sec=10`), send a `PING` mid-stop, confirm `pending_rewake` recovers cleanly; then let `10 s` expire and confirm `systemctl --failed` is empty.
    *   Kill one worker (`SIGKILL`), verify `systemd` restarts only that worker while peers stay up.

--------------------------------------------------------------------------------

*Drafted with EGM*
