---
name: omarchy-automation
description: >-
  Control the live Omarchy Hyprland desktop deterministically via Omarchy CLI routes
  and non-AT-SPI visual screen grounding (`observe` / `act` with safety gates and
  `Esc`x2 abort). Use for focusing or tiling windows, clicking UI targets by ID or
  grid cell, typing or pasting text, and running Hyprland desktop workflows.
---

# Omarchy Automation

Use native `omarchy` commands directly whenever a fast, deterministic route exists—this avoids extra parsing turns and code overhead:

- Focus or launch apps: `omarchy hyprland focus app <app>`, `omarchy launch or focus <pattern>`
- Manage windows & layouts: `omarchy hyprland window tile|minimize|pop|tiled fullscreen toggle`, `omarchy hyprland workspace layout toggle`
- Paste long text quickly: `omarchy clipboard paste text --universal "<text>"`
- Discover every native route: `omarchy-automation commands --group <group>`

Use `omarchy-automation` for non-AT-SPI GUI targeting, coordinate grounding, and safety-gated pointer/key input:

```sh
omarchy-automation windows
omarchy-automation observe --ascii
omarchy-automation observe --find "Chart" --region C2:H8
omarchy-automation observe --wait-change --timeout-ms 2000
omarchy-automation observe --until-stable --stable-ms 300 --blink-tiles 1
omarchy-automation observe --crop 14
omarchy-automation act click --target 14 --observe
omarchy-automation act click --target 14 --speed balanced --expect-change
omarchy-automation act drag --from id:14 --to cell:F4 --speed deliberate
omarchy-automation act scroll --dir down --steps 4 --target 14
omarchy-automation act type --target 15 --text "query"   # auto-pastes formulas/edge-spaces
omarchy-automation act paste --target 15 --text "=SUM(A1:A5)"
omarchy-automation act press --key "Ctrl+Shift+C"
omarchy-automation act run --observe --stdin <<'EOF'
{"steps":[{"action":"click","target":14},{"action":"wait_text","text":"Ready","timeout_ms":1500},{"action":"paste","target":15,"text":"=SUM(A1:A5)"},{"action":"press","key":"Return"}]}
EOF
omarchy-automation daemon steer --text "pick the second column instead"
omarchy-automation annotate box --target 14
omarchy-automation annotate arrow --target 14
omarchy-automation annotate text --target 14 --text "Click here"
omarchy-automation annotate path --d "M 0 0 C 40 0 60 60 100 60" --target 14
omarchy-automation annotate paste --image /tmp/chart.png --cell D4
omarchy-automation annotate run --stdin <<'EOF'
{"coord_space":"norm","anchor":"cell:C3","ops":[{"op":"style","color":"yellow"},{"op":"box","from":[0.05,0.05],"to":[0.95,0.95]},{"op":"arrow","from":[0.1,0.9],"to":[0.6,0.5]},{"op":"text","xy":[0.5,0.9],"text":"Label"}]}
EOF
omarchy-automation annotate clear
omarchy-automation annotate hide
```

`annotate run` op keys: `box|circle|line|arrow` use `from`/`to`; `text|sticky` use `xy`/`text`; `poly` uses `center`/`radius`/`sides` (or `points`); `path` uses `d`; `paste` uses `image` (+ `xy`); `style` uses `color`.

## Grounding & Safety Rules

- Never guess raw `(x, y)` coordinates when `observe` can assign `[ID]` targets (`clickable_text`, `icon` with neighbor hints) or `A1..H8` cells; use `--crop <id|cell>` for a native `512x512` close-up on ambiguous icon clusters.
- Destructive or consequential actions (`delete`, `remove`, `send`, `submit`, `publish`, `purchase`, `sudo`) trigger a desktop confirmation prompt (`archer.hud`); treat `cancelled_by_user` as final and do not retry without user instruction.
- Pressing `Esc` twice (`<=400ms`), `SUPER+SHIFT+ESCAPE`, or `omarchy-automation daemon abort` aborts an active run (`aborted_by_user`); physical non-`Esc` input, Stop on `archer.hud`, or `omarchy-automation daemon interrupt` / `steer` interrupts cleanly and returns `interrupted_by_user` + any queued `steering_note`.
