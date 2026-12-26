---
name: omarchy-automation
description: >-
  Control the live Omarchy Hyprland desktop through `oa` (`omarchy-automation`)
  and native `omarchy` routes. Use to observe screens (OCR, ASCII map, crops),
  click, drag, scroll, type, paste, press keys, batch GUI steps, manage windows
  and workspaces, draw screen overlays, or steer and abort active runs.
---

# Omarchy Automation (`oa`)

Use `oa` (`omarchy-automation`) and native `omarchy` routes for desktop control.
Notation: `{a|b}` = required choice, `[a|b]` = optional, `<x>` = value.

## Core Loop

1. **Focus/launch fast:** Focus running windows with `omarchy hyprland focus app <app>`. To open any app, command, or plugin, press `Super+x` (Spotlight), type + `Enter`.
2. **Shortcuts before GUI clicks:** Always prefer native keybinds/keyboard shortcuts (`oa act press --key <chord>`) over observing and clicking common UI controls (tabs, address bar, find, refresh, close, copy/paste, save). Only fall back to `oa observe` + click when no standard shortcut exists.
3. **Ground:** Run `oa observe --ascii` (or `--find <q>`) to read element `<id>`s and `A1..H8` grid cells; add `--crop <id|cell> [--crop-only]` for a 512x512 close-up. If toolbar icons lack labels, run `oa observe --learn-icons` once to learn their tooltips into `icons.db`.
4. **Act & batch:** Pass `--observe` (or `--expect-change`) to verify in one call. For multi-step flows, send one JSON script via `oa act run --stdin` or `oa annotate run --stdin` synchronized with `wait_text`, `--until-stable`, or `--wait-change`.

## Autonomous Exploration (Unfamiliar Apps)

When assigned a task inside an unfamiliar app, dialog, or workflow, **explore and complete it end-to-end instead of stopping to ask "can I do X next?"**:
- Observe first (`oa observe --ascii` / `--find <q>` / `--crop <id|cell> --crop-only`, plus `--learn-icons` when toolbar icons lack labels).
- Try keyboard shortcuts first, then click/type/scroll using grounded element IDs/cells, verifying state after each action (`--observe`, `--expect-change`, `--wait-text`, or `--until-stable`).
- Stop and ask the user **only** for destructive/irreversible actions, missing credentials/payments, or explicit safety-gate prompts (`cancelled_by_user`).

## Keyboard Shortcuts First

Use `oa act press --key <chord>` (faster, deterministic, zero OCR/click drift) wherever a standard shortcut applies:
- **Browser:** `Ctrl+t` new tab, `Ctrl+l` address bar, `Ctrl+w` close tab, `Ctrl+Shift+t` reopen tab, `Ctrl+Tab` / `Ctrl+Shift+Tab` switch tab, `Ctrl+r` reload, `Ctrl+f` find, `Alt+Left` / `Alt+Right` back/forward.
- **Editing & General:** `Ctrl+a` select all, `Ctrl+c` / `Ctrl+v` / `Ctrl+x` copy/paste/cut, `Ctrl+z` / `Ctrl+Shift+z` undo/redo, `Ctrl+s` save, `Enter` confirm, `Esc` dismiss/cancel.
- **Omarchy / Hyprland:** `Super+x` Spotlight launcher, `omarchy hyprland focus app <app>` focus window, `oa workspace <n>` switch workspace, `Ctrl+Shift+c` / `Ctrl+Shift+v` terminal copy/paste.

## Core Commands

```bash
# Windows, workspaces & fast native routes
oa windows
oa workspace <n|name>
oa window {focus|move|close} [--window <addr>] [--workspace <n>] [--follow]
omarchy hyprland focus app <app>
oa act press --key Super+x # open Spotlight (apps/commands/plugins)
omarchy launch or focus <pattern>
omarchy hyprland window {tile|minimize|pop|tiled fullscreen toggle}
omarchy hyprland workspace layout toggle
omarchy clipboard paste text --universal "<s>"
oa commands [--group <g>]

# Screen grounding
oa observe [--window <addr>] [--ascii] [--find <q>] [--region A1:C4]
oa observe [--image|--som] [--img-format webp|png]   # opt-in privacy-masked visual fallback (<=1280x720)
oa observe {--wait-text <t>|--wait-change|--until-stable} [--timeout-ms <ms>]
oa observe --crop <id|cell> [--crop-only] [--with-overlays]
oa observe [--window <addr>] --learn-icons   # hover unlabeled icons -> cache tooltips

# Gated actions (click/dblclick also accept bare <id>; common flags: --observe --expect-change --restore-focus --speed fast|balanced|deliberate)
oa act {click|dblclick} {--target <id>|--cell <A1>|--xy <x,y>}
oa act drag --from {id:<n>|cell:<A1>|xy:<x,y>} --to {id:<n>|cell:<A1>|xy:<x,y>}
oa act scroll --dir {up|down|left|right} [--steps <n>] [--target <id>]
oa act {type|paste} {--text <s>|--stdin} [--target <id>]   # type: --raw | --guard [--select word|all] [--submit]; paste: --key <paste-chord>
oa act press --key <chord> [--target <id>]
oa act draw --shape circle|ellipse|rect|box|line|arrow|poly|polyline|pen|bezier|arc|path [--box <x,y,w,h>|--center <x,y> --radius <r>|--sides <n>|--points <json>|--from <loc> --to <loc>|--start <deg> --end <deg>|--d <svg>] [--speed fast|balanced|deliberate]   # direct canvas shapes (no Wayscriber)
oa act handwrite --text <s> [--box <x,y,w,h>] [--style tech|neat|script] [--align left|center|right] [--seed <n>] [--speed fast|balanced|deliberate]   # direct canvas strokes (no Wayscriber)
oa act math --latex <s> [--box <x,y,w,h>] [--style tech|neat|script] [--align left|center|right] [--speed fast|balanced|deliberate]
oa act run {--stdin|--file <p>} [--observe] [--restore-focus] [--speed fast|balanced|deliberate]

# Overlays (annotate run op keys: box|circle|line|arrow=from/to, text|sticky=xy/text, path=d, poly=center/radius/sides, paste=image, style=color)
oa annotate {box|circle|line|arrow} {--target <id>|--cell <A1>|--from <loc> --to <loc>}
oa annotate {text|sticky} {--target <id>|--cell <A1>} --text <s>
oa annotate run {--stdin|--file <p>}
oa annotate {clear|hide|freeze|undo|redo}

# Multi-agent swarm (herdr/tmux + isolated worktrees, visible on HUD)
oa swarm spawn --agent omp|codex --name <id> --task "<s>" [--worktree auto|git|treehouse|none] [--backend herdr|tmux]
oa swarm {ls|peek <id>|send <id> --text "<s>" [--wait]|keys <id> <k...>|wait [<id>] [--hud]|stop <id>|view set|clear|server start|status|link --from <a> --to <b>}

# Daemon & safety
oa daemon {status|start|stop|abort|interrupt|steer [--text <s>]}
oa safety {status|rules}
```

## Canonical Examples

```bash
oa workspace 9
oa act run --stdin <<< '{"steps":[{"action":"press","key":"Super+x"},{"action":"type","text":"GenOffice"},{"action":"press","key":"Enter"}]}'
oa observe --ascii --find "Submit"
oa act click --target 14 --observe --speed balanced
oa act run --observe --stdin <<< '{"steps":[{"action":"click","target":14},{"action":"wait_text","text":"Ready","timeout_ms":1500},{"action":"paste","target":15,"text":"=SUM(A1:A5)"},{"action":"press","key":"Enter"}]}'
oa annotate run --stdin <<< '{"coord_space":"norm","anchor":"cell:C3","ops":[{"op":"style","color":"yellow"},{"op":"box","from":[0.05,0.05],"to":[0.95,0.95]},{"op":"arrow","from":[0.1,0.9],"to":[0.6,0.5]},{"op":"text","xy":[0.5,0.9],"text":"Label"}]}'
```

## Safety & Pacing

- For visible/demo steps, use `--speed balanced` or `--speed deliberate` and type short inputs incrementally.
- Destructive actions prompt via visual reticle (`cancelled_by_user` is final); privacy rules live in `oa safety rules`, focus drift returns `focus_drift`, and 3 zero-change steps trip `circuit_breaker`.
- `Esc`x2 (`<=400ms`), `SUPER+SHIFT+ESCAPE`, or `oa daemon abort` aborts (`aborted_by_user`); physical input, `oa daemon interrupt`, or `oa daemon steer --text "..."` pauses with `interrupted_by_user`.

## References (Load on Demand)

- **Bootstrap, memory (`mem-recall`/`mem-log`), `rules.toml`, & hardware:** [references/bootstrap-and-memory.md](references/bootstrap-and-memory.md)
- **Omarchy OS routes & config:** `~/.agents/skills/omarchy/SKILL.md`
- **2D/3D explainers & TTS:** `~/.agents/skills/omaviz/SKILL.md` (`omaviz-build`) · `tts-say "<s>"`
- **More flags/subcommands:** `oa <cmd> --help` (`audit`, `run`, `setup`, `annotate path|paste|pen|marker|laser|eraser|board|setup-wayscriber`)
