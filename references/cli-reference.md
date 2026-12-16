# CLI reference

Entrypoint: `linux-automation <subcommand> [options]` (`~/.local/bin/linux-automation` -> `~/projects/linux-automation/scripts/linux-automation`).
All commands print human-readable output by default; add `--json` where noted
for machine-readable output.

## doctor

Health-check every backend and print a green/red table with the exact non-sudo
fix for each failure. **Never runs `sudo`/`pacman` itself.**

```
linux-automation doctor [--json]
```

Run this first on a new machine.

## a11y — AT-SPI accessibility tree (tier 2)

See [`a11y.md`](a11y.md) for the full guide.

```
linux-automation a11y switch [status|on|off]
linux-automation a11y check
linux-automation a11y apps
linux-automation a11y tree [--app NAME] [--depth N]            # default depth 6
linux-automation a11y find [--app NAME] [--role ROLE] [--name SUBSTR]
linux-automation a11y click [--path 0,2,1 | --app A --role R --name N]
linux-automation a11y type  [--path 0,2,1 | --app A --role R --name N] --text "the text"
linux-automation a11y read  [--path 0,2,1 | --app A --role R --name N]
```

`--path` is a comma-separated child-index list from the desktop root.

## browser — Chrome CDP via agent-browser (tier 1)

```
linux-automation browser status
linux-automation browser open    --url https://example.com
linux-automation browser click   --selector "css-or-xpath"
linux-automation browser type    --selector "input#q" --text "hello"
linux-automation browser scroll [--direction up|down|left|right] [--amount 500]
linux-automation browser extract [--selector S]       # element text or snapshot
linux-automation browser screenshot [--output PATH]
linux-automation browser pdf [--output PATH]
```

See [`browser.md`](browser.md). Delegates to the `agent-browser` CLI.

## window — Hyprland window management (tier 3)

Default `window list` emits minimal TOON columns (`address,class,title,workspace`); pass `--fields address,class,title,workspace,monitor,pid,stableId,bounds_logical,floating` for full metadata.

```
linux-automation window active                       # focused window summary
linux-automation window list                         # mapped clients (minimal schema)
linux-automation window focus        [--target CLASS|0xADDR|class:X|address:X|title:X]
linux-automation window move         --target WORKSPACE [--window ADDR] [--silent]
linux-automation window move-pixel   --target "X Y" [--window ADDR]
linux-automation window resize       --target "Wdelt Hdelt" [--window ADDR]
linux-automation window resize-pixel --target "W H" [--window ADDR]
linux-automation window close        [--window ADDR]
linux-automation window kill         [--window ADDR]
linux-automation window float        [--window ADDR]   # idempotent
linux-automation window tile         [--window ADDR]   # idempotent
linux-automation window fullscreen   [--window ADDR]   # idempotent
linux-automation window maximize     [--window ADDR]   # idempotent
linux-automation window minimize     [--window ADDR]
linux-automation window pin          [--window ADDR]
linux-automation window center       [--window ADDR]
```

## rule — Persistent reactive window rules (`openwindow`)

Rules persist in `~/.config/linux-automation/window_rules.json` and fire atomically via `[[BATCH]]` in `linux-automationd`'s `.socket2.sock` loop the instant `openwindow` fires.

```
linux-automation rule list
linux-automation rule add [--id ID] [--class PAT] [--title PAT] [--on-workspace WS]
                          [--float | --tile] [--center] [--pin]
                          [--workspace WS] [--follow] [--size WxH] [--move-pixel "X Y"]
                          [--fullscreen | --maximize] [--focus] [--apply]
linux-automation rule remove [--id] ID
linux-automation rule enable [--id] ID
linux-automation rule disable [--id] ID
linux-automation rule reload
```

## setup — AXI §7 SessionStart hooks & SKILL.md sync

```
linux-automation setup [--target all|claude|codex|opencode] [--scope user|project]
linux-automation setup --check
```

## workspace — workspaces + scratchpads (tier 3)

```
linux-automation workspace list
linux-automation workspace focus <name-or-id>
linux-automation workspace movetoworkspace <name-or-id>     # moves active window
linux-automation workspace toggle_special [name]            # default "special"
linux-automation workspace organize                         # enforce max 2 apps per workspace
```

Scratchpads on this setup (special workspaces): `obsidian`, `yazi`, `kitty`,
`quicknote`, `calendar`, `keep`, `tasks`, `gmail`, `hermes`. See
[`hyprland.md`](hyprland.md) for the full map.

## monitor (tier 3)

```
linux-automation monitor list
linux-automation monitor active
linux-automation monitor focus <name>
```

## screenshot

```
linux-automation screenshot [fullscreen|monitor|active|region] [--window TARGET] [--delay SECONDS] [--output PATH]
```

Default output dir: `$(xdg-user-dir PICTURES)/Screenshots/`. Prints the saved path.
`region` opens `slurp` for selection; `active` captures the focused window's geometry.

## ocr

```
linux-automation ocr [region|clipboard|file|active] [--file PATH] [--boxes]
```

- `region` — `slurp` a region, OCR it (default).
- `clipboard` — OCR the image currently in the clipboard.
- `active` — OCR the active window.
- `file` — OCR `--file PATH` (the source file is never deleted).
- `--boxes` — emit tesseract TSV (word-level bounding boxes + confidence).

Prints extracted text to stdout.

## clipboard

```
linux-automation clipboard copy   --text "some text"
linux-automation clipboard paste                       # print clipboard text
linux-automation clipboard history                     # cliphist list
linux-automation clipboard clear                       # wipe both wl-clipboard and cliphist
```

## mouse — coordinate input (tier 5)

```
linux-automation mouse move X Y
linux-automation mouse click X Y                       # X,Y optional; defaults 0,0
linux-automation mouse rightclick X Y
linux-automation mouse doubleclick X Y
linux-automation mouse drag X Y --to-x X2 --to-y Y2
linux-automation mouse scroll [X Y] [--dx N] [--dy N]
```

Input is serialized via an `fcntl` lock under `$XDG_RUNTIME_DIR/linux-automation-locks/input.lock`.

## keyboard — coordinate input (tier 5)

```
linux-automation keyboard type "some text"
linux-automation keyboard hotkey "ctrl+shift+t" [--window ADDR]
```

`type` and `hotkey` prefer `wtype` (Wayland-native) or Hyprland `sendshortcut` (when `--window` is given), falling back to `ydotool`.

## wait_for

```
linux-automation wait_for <event> [--match SUBSTR] [--timeout SECONDS]
```

Blocks on Hyprland `.socket2.sock` until `event` fires (`openwindow`, `closewindow`, `activewindow`, etc.).

## notify

```
linux-automation notify "Summary" ["body text"]
```

Wraps `notify-send`.

## launch

```
linux-automation launch "cmd --with args" [--workspace WORKSPACE] [--background]
```

Spawns the command detached in a planned workspace (or next available workspace with < 2 mapped windows). Enforces max 2 apps per workspace.

## learn

```
linux-automation learn
```

Re-scans `~/.config/hypr/**/*.lua`, SHA-256-hashes each file, and rebuilds
`knowledge/keybindings.json` only if something changed. Uses a balanced-paren
scanner so `hl.bind("K", hl.dsp.exec_cmd("grim ..."))` calls with nested parens
and string literals are captured intact.
