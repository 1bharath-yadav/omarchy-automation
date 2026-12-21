# Omarchy Automation

**Skydive, but as an AI agent skill for Omarchy** — **harness is built in but model decides performance.**  
Local-first Linux / Hyprland desktop control CLI for AI agents: OpenVINO `YOLOv9-E` + `RapidOCR` + `4x` `dirty_crops` + `Wayscriber` live visual overlays + hardware `Esc`x2 kill-switch—**no AT-SPI, no cloud VLM, no raw `hyprctl` guesswork.**

> **6-Minute Live Showcase (`1080p60`, `-14.7 LUFS`):** Recorded end-to-end on Arch + Hyprland across **7 real workflows** — Calendar (`Alt+A` to saved invite), GenOffice 12-row SaaS P&L (`$296,020` rev · `73.5%` margin), live Qt 6 QML 3D Raspberry Pi 5 teardown, from-blank BSD Conjecture whiteboard, Audacity dry-vs-reverb tutorial, safety confirm gates + `Esc ×2` instant stop, and a live `Kitty/tmux/agy` ↔ `Claude Desktop` relay with 4-app Hyprland layouts (`floating` / `scrolling` / `dwindle`), resizing, and gaps. *(Link the published YouTube video here once live.)*

---

## Why This Exists

- **AT-SPI breaks on modern UIs:** Electron apps, `<canvas>` / WebGL viewports, Figma/Excalidraw, PipeWire patchbays (`qpwgraph`), and custom Wayland windows routinely expose incomplete or empty accessibility trees.
- **Cloud VLM desktop agents leak privacy and add latency:** Streaming screenshots to remote servers adds seconds per step and exposes credentials, notifications, and private tabs.
- **Blind `(x, y)` guessing misfires:** `omarchy-automation` grounds screens locally into ID-indexed `TOON` tables (`id`, `kind`, `label`, `cell`, spatial neighbor), draws intent on screen via `Wayscriber` before acting, and hands control back on `Esc`x2 or physical mouse/keyboard input.

## How It Compares

| Capability | `omarchy-automation` | OpenAI Skydive | Cloud VLM Agents | AT-SPI / DOM Tools |
| --- | --- | --- | --- | --- |
| **100% Local Execution** | Yes (`OpenVINO` + `RapidOCR`) | No | No | Yes |
| **Works on Canvas / Non-AT-SPI** | Yes (vision + `dHash`) | Yes | Yes | No |
| **Incremental Frame Diffing** | `16x9` `xxhash` + `4x` `dirty_crops` | Video stream | Full screenshot | DOM events |
| **Visual Intent Overlay** | `Wayscriber` click-through canvas | Built-in | Rarely | None |
| **Hardware Kill-Switch & Gates** | `Esc`x2 `evdev` + `rules.toml` + `omarchy-hud` | Built-in | Basic | Script-only |
| **Agent Output Format** | Token-compact `TOON` + `--json` | Proprietary | JSON / text | Raw tree dumps |

---

## 60-Second Quickstart

Requires **Arch Linux + Hyprland (Omarchy)**, `uv` (Python `3.12`/`3.13`), `ydotool`, `wtype`, `grim`, and `wl-clipboard`. For Intel Iris Xe FP16 inference on `OpenVINO GPU`, install `intel-compute-runtime` and `level-zero-loader`.

```sh
git clone https://github.com/1bharath-yadav/omarchy-automation.git
cd omarchy-automation
./scripts/setup.sh          # deps, bin links, rules.toml, OpenVINO models, systemd, hooks, HUD, Phonon TTS
omarchy-automation setup --check
```

### Core Loop

```sh
# 1. List windows, switch workspaces, or run native Omarchy routes (`oa` = `omarchy-automation`, zero raw hyprctl)
oa windows
oa workspace 9
oa window move --workspace 9 --window 0x...
oa run "omarchy hyprland focus app" -- chrome

# 2. Capture active window -> ID-indexed TOON table + 120x40 ASCII spatial map (or fast --crop-only)
oa observe --ascii
oa observe --crop F2 --crop-only
oa observe --crop F2 --crop-only --with-overlays

# 3. Preview intent on screen with Wayscriber before acting
oa annotate box --target 14
oa annotate text --target 14 --text "Click here"

# 4. Execute safety-gated actions and compile verified traces into replayable macros
oa act click --target 14 --observe
oa act run --observe --stdin < macro.json
oa audit compile --app genoffice --since-min 15 --out macro.json
```

---

## Architecture

```mermaid
flowchart LR
    A["grim Window Capture"] --> B["16x9 xxhash Tile Diff"]
    B -->|0 changed| C["Cached Elements (0 ms)"]
    B -->|"< 35% area"| D["4x dirty_crops Halo"]
    B -->|">= 35% or cold"| E["Full Frame"]
    D --> F["OpenVINO YOLOv9-E + RapidOCR"]
    E --> F
    F --> G["OCR-Priority Merge + dHash SQLite + Neighbors"]
    G --> H["AXI TOON / JSON + 120x40 ASCII + 512x512 Crop"]
    H --> I["Agent CLI Loop"]
    I --> J{"Safety Gate (rules.toml)"}
    J -->|Allow| K["ydotool / wtype + Wayscriber"]
    J -->|Confirm / Steer| L["omarchy-hud + Escx2 evdev Abort"]
```

---

## Safety, Privacy & Human Takeover

Configured via `~/.config/omarchy-automation/rules.toml`:

- **Instant Kill-Switch:** Double-tap `Esc` (`<= 400 ms`) or press `SUPER + SHIFT + ESCAPE` (monitored via `evdev`) to abort immediately (`aborted_by_user`). Physical pointer/keyboard input, HUD **Stop**, or `omarchy-automation daemon steer --text "..."` interrupts cleanly (`interrupted_by_user` + `steering_note`).
- **Destructive Action Gates:** Patterns (`delete`, `remove`, `send`, `submit`, `publish`, `purchase`, `sudo`, `rm -rf`) draw a Wayscriber target reticle and block on an `omarchy-hud` Allow/Cancel prompt.
- **Privacy Zones & Guards:** `deny_apps` (`1password`, `bitwarden`, `keepassxc`, `pinentry`, polkit agents) and `deny_titles` block both capture and input; TOCTOU `focus_drift` checks abort on unexpected focus changes; 3 consecutive zero-change actions trip `no_change_3x` `circuit_breaker`.
- **Audit Log & Zero-Takeover:** Actions log (with credentials scrubbed) to `~/.local/state/omarchy-automation/audit.jsonl`. Pass `--restore-focus` on `act` to return focus to your prior window.

---

## Benchmarks & Use Cases

> **Observed local smoke run** on `13th Gen Intel Core i5-13500H` + `Iris Xe` (`16 GB` RAM, Arch Linux, `AUTO:GPU,CPU`, **on battery / `powersave` governor** — AC baseline promotion pending):

| Metric | Observed (Battery / `powersave`) | Notes |
| --- | ---: | --- |
| Cached OpenVINO + RapidOCR load (`compile_cached_ms`) | `558.0 ms` | Persistent `~/.cache/omarchy-automation/ov_cache` |
| Full-frame perception `p50` (`full_frame_ms.p50`) | `974.0 ms` | `1920x1080` synthetic UI (`5` measured runs, `3` warmup) |
| Localized dirty-crop `p50` (`dirty_crop_ms.p50`) | `645.6 ms` | `~1–3%` updated region via `4x` `dirty_crops` |
| Peak daemon/runner RSS (`peak_rss_mb`) | `893.7 MB` | Within `< 1.2 GB` target |
| Synthetic grounding accuracy (`click_in_box` / `iou_50` / `ocr_cer`) | `1.000` / `1.000` / `0.000` | Tier 2 synthetic UI suite |

- **Benchmark Suite & Regression CLI:** See [benchmarks/README.md](./benchmarks/README.md) and [docs/benchmarks.md](./docs/benchmarks.md) (`micro/`, `perception/`, `e2e/`, and `compare.py --ab`).
- **24 Skydive-Class Real-World Scenarios:** Tracked in [usecases.md](./usecases.md) across coding, spreadsheets/office, browser research, media/diagrams, Hyprland sysadmin, and multi-app workflows.

---

## Companion Integrations

- **Wayscriber Live Drawing:** `omarchy-automation annotate run --stdin` draws SVG paths, Beziers, arcs, polygons, and labels in transparent click-through mode with minimum-jerk trajectories and automatic partial-stroke undo on abort; `annotate paste --image` restores the Wayland clipboard afterward.
- **Desktop HUD (`omarchy-hud`):** Non-blocking status pills, Allow/Cancel confirmations, and `SUPER + H` steering drawer.
- **Local Phonon TTS (`tts-say`):** Socket-activated `ptts-proxy.socket` (`127.0.0.1:8880`, Vulkan on Iris Xe) auto-unloads after 15 minutes idle to keep `16 GB` RAM free when silent.
- **Agent Hooks:** `setup.sh` installs `SessionStart` hooks for Claude Code, Codex, and OpenCode, and keeps `SKILL.md` synced via `omarchy-automation setup --check`.

---

## Design Docs & Contributing

- Architecture and design specs live in [docs/designs/](./docs/designs/) (`omarchy-automation-desktop-control.md`, `skydive-interactive-hud-and-crops.md`, `omarchy-hud-and-steering.md`, `wayscriber-human-drawing.md`, `benchmark-suite-and-storage.md`).
- **High-value contributions:** Sway/Niri compositor geometry adapter, real-app screenshot entries for `benchmarks/fixtures/grounding_v1.jsonl`, and running/recording scenarios in [usecases.md](./usecases.md).
