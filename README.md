# Omarchy Automation

AXI CLI for Arch Linux + Hyprland (Omarchy): wraps native `omarchy` routes, provides non-AT-SPI screen grounding (`RapidOCR` + OpenVINO `YOLOv9-E` + `4x` `dirty_crops` + `dHash` icon cache), and enforces safety-gated pointer/key input.

## Setup

```sh
./scripts/setup.sh          # full idempotent setup (deps, bin links, rules.toml, models, systemd, hooks, HUD)
omarchy-automation setup --check
```

Install `intel-compute-runtime` and `level-zero-loader` for Intel Iris Xe FP16 inference on OpenVINO `GPU` (compiled kernels cached in `~/.cache/omarchy-automation/ov_cache`).

## Safety, Privacy & Pacing

- Config: `~/.config/omarchy-automation/rules.toml`
  - `[gate]`: `patterns`, `allow_apps`, `deny_apps`, `deny_titles`, `strict_exit`, `prompt_timeout_sec`.
  - `[execution]`: `action_speed` (`fast | balanced | deliberate` — pointer curves, drag segments, and `wtype -d` delay).
  - `[apps.<name>]`: per-app `action_speed` override and `instructions` surfaced on `observe`.
- **Guards**: Privacy-zone block before capture/actuation, Wayscriber target reticle during `omarchy-hud` confirmations, pre-actuation Hyprland TOCTOU `focus_drift` check, 3-step `no_change_3x` `circuit_breaker`, and credential scrubbing in `~/.local/state/omarchy-automation/audit.jsonl`.
- **Interrupts & Zero-Takeover**: Double-`Esc` (`<= 400 ms`) or `SUPER + SHIFT + ESCAPE` aborts (`aborted_by_user`); physical input, HUD **Stop**, or `daemon steer` (with focused app + primary-selection context) interrupts (`interrupted_by_user` + `steering_note`). Pass `--restore-focus` on `act` to return focus to your active window afterward.
- **Macro Compilation**: Run `omarchy-automation audit compile --app <name> [--out macro.json]` to turn verified `audit.jsonl` traces into replayable `act run` batches.

## Wayscriber Annotations

- `omarchy-automation annotate run --stdin` draws SVG paths, Beziers, arcs, polygons, and text in transparent click-through mode using minimum-jerk trajectories with automatic partial-stroke undo on abort.
- `omarchy-automation annotate paste --image <path>` pastes rendered images via Wayscriber while saving and restoring the Wayland clipboard.
