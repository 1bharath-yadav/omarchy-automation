---
name: omarchy-automation
description: >-
  Control the live Omarchy Hyprland desktop deterministically via Omarchy CLI routes
  and non-AT-SPI visual screen grounding (`observe` / `act` with safety gates and
  `Esc`x2 abort). Use for focusing or tiling windows, clicking UI targets by ID or
  grid cell, typing or pasting text, and running Hyprland desktop workflows.
---

# Omarchy Automation (`oa`)

**STRICT RULE:** Always use `oa` (symlinked to `omarchy-automation`) or native `omarchy` commands instead of raw `hyprctl`, and NEVER use AT-SPI/accessibility APIs.

## Session Preflight (Read First on Fresh Agents)

If your harness only loaded `SKILL.md` (without global agent instructions):
- **Recall user preferences & app quirks:** Run `~/.agents/scripts/mem-recall "<app or task>"` (if present) or read `~/.agents/memories/preferences.md`, `~/.agents/memories/mistakes.md`, `~/.agents/memories/workflows.md`, and `~/.agents/AGENTS.md`.
- **Inspect runtime rules & readiness:** Run `oa safety rules` (`~/.config/omarchy-automation/rules.toml` for `deny_apps`, `patterns`, `action_speed`, `[apps.<name>]`) and `oa setup --check` (cold-start bootstrap & full env details: [references/bootstrap-and-memory.md](references/bootstrap-and-memory.md)).
- **Persist newly verified preferences/quirks:** Run `~/.agents/scripts/mem-log --cat <pref|app|mistake|workflow> --scope <global|repo> --rule "..." --evidence "..."`.

Use native `omarchy` commands directly whenever a fast, deterministic route exists:

- Focus or launch apps: `omarchy hyprland focus app <app>`, `omarchy launch or focus <pattern>` (Chrome binary is `google-chrome-stable`)
- Spotlight quick-launcher (`Alt+a`): `oa act press --key "Alt+a"` (or `omarchy-shell shell toggle io.github.maajix.spotlight '{}'`) opens Omarchy Spotlight (Raycast-style search for apps, Omarchy commands, actions, and plugins)—type query + `Return` instead of hunting menus
- Manage layouts: `omarchy hyprland window tile|minimize|pop|tiled fullscreen toggle`, `omarchy hyprland workspace layout toggle`
- Paste long text quickly: `omarchy clipboard paste text --universal "<text>"`
- Discover every native route: `oa commands --group <group>`

Use `oa` (`omarchy-automation`) for workspace/window control, non-AT-SPI GUI targeting, and safety-gated pointer/key input:

```sh
oa windows
oa workspace 9
oa window move --workspace 9 --window 0x...
oa window focus --window 0x...
oa window close --window 0x...
oa observe --ascii
oa observe --find "Chart" --region C2:H8
oa observe --wait-change --timeout-ms 2000
oa observe --until-stable --stable-ms 300 --blink-tiles 1
oa observe --crop 14
oa observe --crop F2 --crop-only        # ~160-240ms 512x512 PNG crop without OCR/YOLO
oa observe --crop F2 --crop-only --with-overlays  # keep Wayscriber overlay visible in proof crop
oa act click --target 14 --observe
oa act click --target 14 --speed balanced --expect-change
oa act drag --from id:14 --to cell:F4 --speed deliberate
oa act scroll --dir down --steps 4 --target 14
oa act type --target 15 --text "query"   # auto-pastes formulas/edge-spaces
oa act paste --target 15 --text "=SUM(A1:A5)"
oa act press --key "Ctrl+Shift+C"
oa act run --observe --stdin <<'EOF'
{"steps":[{"action":"click","target":14},{"action":"wait_text","text":"Ready","timeout_ms":1500},{"action":"paste","target":15,"text":"=SUM(A1:A5)"},{"action":"press","key":"Return"}]}
EOF
oa act click --target 14 --restore-focus
oa daemon steer --text "pick the second column instead"
oa audit tail -n 20
oa audit compile --app genoffice --since-min 15 --out /tmp/macro.json
oa annotate box --target 14
oa annotate arrow --target 14
oa annotate text --target 14 --text "Click here"
oa annotate path --d "M 0 0 C 40 0 60 60 100 60" --target 14
oa annotate paste --image /tmp/chart.png --cell D4
oa annotate run --stdin <<'EOF'
{"coord_space":"norm","anchor":"cell:C3","ops":[{"op":"style","color":"yellow"},{"op":"box","from":[0.05,0.05],"to":[0.95,0.95]},{"op":"arrow","from":[0.1,0.9],"to":[0.6,0.5]},{"op":"text","xy":[0.5,0.9],"text":"Label"}]}
EOF
oa annotate clear
oa annotate hide
```

`annotate run` op keys: `box|circle|line|arrow` use `from`/`to`; `text|sticky` use `xy`/`text`; `poly` uses `center`/`radius`/`sides` (or `points`); `path` uses `d`; `paste` uses `image` (+ `xy`); `style` uses `color`.

## Grounding & Safety Rules

- **Human-paced interaction (default for visible/demo work):** When emulating clicks, typing, dragging, or drawing, pace actions like a real human instead of firing instantaneously like a machine—use `--speed balanced` or `--speed deliberate`, add brief natural pauses between steps, and type/draw incrementally (avoid instant clipboard dumps for short visible inputs unless needed for formulas/edge-spaces) so both the UI and viewer can follow clearly.
- Never guess raw `(x, y)` coordinates when `observe` can assign `[ID]` targets (`clickable_text`, `icon` with neighbor hints) or `A1..H8` cells; use `--crop <id|cell>` for a native `512x512` close-up on ambiguous icon clusters.
- Destructive actions trigger a visual Wayscriber reticle + `omarchy-hud` confirmation (`cancelled_by_user` is final); `[gate] deny_apps`/`deny_titles` block privacy zones, active focus drift returns `focus_drift`, and 3 consecutive `0`-change actions trip `circuit_breaker`.
- Pressing `Esc` twice (`<=400ms`), `SUPER+SHIFT+ESCAPE`, or `omarchy-automation daemon abort` aborts (`aborted_by_user`); physical input, HUD **Stop**, `omarchy-automation daemon interrupt`, or `daemon steer` interrupts (`interrupted_by_user` + `steering_note`).

## Companion Stack & References (Load on Demand)

- **Bootstrap, Memory, Hardware (`Iris Xe` OpenVINO, `uv` 3.12/3.13) & `rules.toml`:** [references/bootstrap-and-memory.md](references/bootstrap-and-memory.md)
- **Desktop HUD (`status`, `checklist`, `confirm`, `select`, `task`):** `~/.agents/skills/omarchy-hud/SKILL.md` (`omarchy-hud`)
- **Omarchy OS / Hyprland Routes & Customization:** `~/.agents/skills/omarchy/SKILL.md` (`omarchy`)
- **2D/3D Visual Explainers & Local Phonon TTS:** `~/.agents/skills/omaviz/SKILL.md` (`omaviz-build`) & `tts-say "<text>"` (WAV playback via `:8880`; never `--stream`)
