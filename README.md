# Omarchy Automation

Deterministic AXI CLI for Arch Linux + Hyprland (Omarchy): wraps Omarchy's native routes without exposing raw `hyprctl` noise, adds non-AT-SPI screen grounding (`RapidOCR` + OmniParser `icon_detect_v3` via OpenVINO + `dHash` cache + `120×40` ASCII layout + `512×512` zoom crops), enforces desktop confirmation gates for destructive actions, and aborts active runs on double-`Esc` or physical user input.

## Setup

```sh
uv sync --group daemon --group dev
uv run omarchy-automation setup --models    # requires `--group export` if exporting from model.pt
uv run omarchy-automation setup --systemd   # installs omarchy-automation.service and disables legacy linux-automation.service
```

For Intel Iris Xe FP16 acceleration via OpenVINO `GPU`, install `intel-compute-runtime` (with `level-zero-loader`); otherwise OpenVINO `AUTO:GPU,CPU` runs on `CPU` with compiled kernel caching in `~/.cache/omarchy-automation/ov_cache`.

## Agent Integrations

Install `SessionStart` hooks (Claude Code, Codex, OpenCode) or regenerate/verify `SKILL.md`:

```sh
omarchy-automation setup            # installs hooks + updates SKILL.md
omarchy-automation setup --check    # exits 0 if SKILL.md is in sync
```

## Safety & Abort

- Policy rules live in `~/.config/omarchy-automation/rules.toml` (`[gate] patterns`, `allow_apps`, `strict_exit`, `prompt_timeout_sec`).
- Destructive prompts use the `archer.safety-prompt` Omarchy shell overlay (`omarchy shell safety-prompt`) with `omarchy menu select` and `zenity` fallbacks.
- Press `Esc` twice within `400 ms` or move/type physically to abort an active `act`/`annotate` run, or invoke `omarchy-automation daemon abort`.

## Wayscriber Annotations

- `omarchy-automation annotate run --stdin` draws multi-stroke figures (SVG `<path>`, Beziers, arcs, polygons, polylines, text, sticky notes) using Minimum Jerk human-paced pointer trajectories in transparent click-through mode by default, and automatically cancels/undoes partial strokes (`Escape` + `Ctrl+Z`) if aborted.
- `omarchy-automation annotate paste --image <path>` copies a rendered PNG/JPEG figure and pastes it via Wayscriber's Command Palette while restoring prior clipboard contents.
