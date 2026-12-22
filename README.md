<div align="center">

# Omarchy Automation

**Skydive, but as an AI agent skill for Omarchy.**  
**Harness is built in but model decides performance.**

<p>
  <a href="https://archlinux.org"><img src="https://img.shields.io/badge/Arch_Linux-1793D1?style=flat-square&logo=archlinux&logoColor=white" alt="Arch Linux" /></a>
  <a href="https://hyprland.org"><img src="https://img.shields.io/badge/Hyprland-58E1FF?style=flat-square&logo=hyprland&logoColor=111111" alt="Hyprland" /></a>
  <a href="https://wayland.freedesktop.org"><img src="https://img.shields.io/badge/Wayland-FFBC00?style=flat-square&logo=wayland&logoColor=111111" alt="Wayland" /></a>
  <a href="./pyproject.toml"><img src="https://img.shields.io/badge/Python-3.12+-3776AB?style=flat-square&logo=python&logoColor=white" alt="Python 3.12+" /></a>
  <a href="https://github.com/1bharath-yadav/omarchy-automation"><img src="https://img.shields.io/github/stars/1bharath-yadav/omarchy-automation?style=flat-square&logo=github" alt="GitHub Stars" /></a>
</p>

<p>
  <a href="https://youtu.be/gY4mydRAJ5w"><img src="https://img.shields.io/badge/Watch_6--Min_Demo-FF0000?style=for-the-badge&logo=youtube&logoColor=white" alt="Watch 6-Min Demo" /></a>
  <a href="#quick-start"><img src="https://img.shields.io/badge/Quick_Start-10B981?style=for-the-badge&logo=gnubash&logoColor=white" alt="Quick Start" /></a>
</p>

<p>
  <a href="#demo">Demo</a> •
  <a href="#comparison">Comparison</a> •
  <a href="#quick-start">Quick Start</a> •
  <a href="#core-loop">Core Loop</a> •
  <a href="#architecture">Architecture</a> •
  <a href="#safety">Safety</a> •
  <a href="#benchmarks">Benchmarks</a>
</p>

<br />

<a id="demo" href="https://youtu.be/gY4mydRAJ5w">
  <img src="https://img.youtube.com/vi/gY4mydRAJ5w/maxresdefault.jpg" alt="Watch Omarchy Automation — 6-Minute Live Showcase" width="840" />
</a>

</div>

---

Local-first Linux & Hyprland desktop control CLI (`oa` / `omarchy-automation`) for AI agents. Grounds any window using **parallel OpenVINO CPU `PP-OCRv4` + GPU `OmniParser v2 icon_detect` + `icons.db` (`--learn-icons`) + SigLIP 2 fallback + `4x` `dirty_crops` + scroll fast path**, previews intent via **Wayscriber**, and hands control back immediately on **`Esc`×2** — **no AT-SPI, no cloud VLM, no raw `hyprctl` guesswork.**

<details>
<summary><b>📺 6-Minute Live Showcase Chapters (1080p60, −14.7 LUFS)</b></summary>

| Time | Workflow | What Runs Live |
| :---: | :--- | :--- |
| `00:00` | Intro | Overview & visual language |
| `00:03` | Calendar | `Alt+A` Spotlight → saved invite |
| `00:22` | Spreadsheet | GenOffice 12-row SaaS P&L (`$296,020` rev · `73.5%` margin) |
| `00:45` | Live 3D Teaching | Qt 6 QML Raspberry Pi 5 exploded teardown |
| `02:09` | Live Whiteboard | BSD Conjecture from a blank canvas |
| `03:31` | Audacity Tutorial | Fade Out, Hall Reverb & `Ctrl+Z` dry/wet compare |
| `04:41` | Safety & Override | Confirm gates & `Esc`×2 instant stop |
| `05:00` | Multi-App Dev | `Alt+A` → `Kitty/tmux/agy` ↔ `Claude Desktop` relay + 4-app Hyprland layouts |
| `05:52` | Recap | Key workflows side by side |

</details>

---

<a id="comparison"></a>
## Why Not AT-SPI or Cloud Agents?

| Capability | `omarchy-automation` | OpenAI Skydive | Cloud VLM Agents | AT-SPI / DOM |
| :--- | :---: | :---: | :---: | :---: |
| **100% local execution** | OpenVINO + RapidOCR | Cloud | Cloud | Local |
| **Works on canvas / non-AT-SPI** | Vision + `dHash` | Vision | Vision | Fails |
| **Incremental diffing** | `16×9` `xxhash` + `4x` `dirty_crops` | Video stream | Full frames | DOM events |
| **Visual intent overlay** | Wayscriber click-through | Built-in | Rarely | None |
| **Kill-switch & gates** | `Esc`×2 `evdev` + `rules.toml` | Built-in | Basic | Script-only |
| **Token output format** | Compact `TOON` / `--json` | Proprietary | JSON / text | Verbose trees |

---

<a id="quick-start"></a>
## Quick Start

> [!NOTE]
> Requires **Arch Linux + Hyprland (Omarchy)**, `uv` (Python `3.12`/`3.13`), `ydotool`, `wtype`, `grim`, and `wl-clipboard`. Install `intel-compute-runtime` and `level-zero-loader` for Intel Iris Xe FP16 on OpenVINO `GPU`.

```sh
git clone https://github.com/1bharath-yadav/omarchy-automation.git
cd omarchy-automation
./scripts/setup.sh
./install.sh --restart-pipewire --sync-plugin
omarchy-automation setup --check
```

See [docs/INSTALL.md](docs/INSTALL.md) for the complete manifest of installed systemd units, PipeWire AEC3 echo-cancel config, plugin/skill symlinks, and full-duplex environment flags.

---

<a id="core-loop"></a>
## Core Loop

```sh
# 1. Navigate workspaces and native Omarchy routes (no raw hyprctl)
oa windows
oa workspace 9
oa run "omarchy hyprland focus app" -- chrome

# 2. Ground active window into an ID-indexed TOON table + 120×40 ASCII map (opt-in visual fallback when warned)
oa observe --ascii
oa observe --som --img-format webp
oa observe --crop F2 --crop-only

# 3. Preview intent on screen with Wayscriber before acting
oa annotate box --target 14
oa annotate text --target 14 --text "Click here"

# 4. Act safely (use --guard on web canvases to prevent hotkey leaks), replay macros, or compile verified audit traces
oa act click --target 14 --observe
oa act type --xy 380,342 --text "#3b82f6" --guard --select word --submit
oa act run --observe --stdin < macro.json
oa audit compile --app genoffice --since-min 15 --out macro.json
```

---

<a id="architecture"></a>
## Architecture

```mermaid
flowchart LR
    A["grim Capture"] --> B["16×9 xxhash Diff"]
    B -->|0 changed| C["Cache (0 ms)"]
    B -->|"<= 35% tiles"| D["4× dirty_crops"]
    B -->|"> 35% (scroll)"| S["Scroll-Shift Fast Path"]
    B -->|"> 35% / cold"| E["Full Frame"]
    D --> F["Parallel: OV CPU PP-OCRv4 + OV GPU OmniParser v2"]
    S --> F
    E --> F
    F --> G["dHash + SigLIP 2 Fallback + Spatial Merge"]
    G --> H["TOON / JSON + ASCII"]
    H --> I["Agent CLI"]
    I --> J{"rules.toml Gate"}
    J -->|Allow| K["ydotool / wtype + Wayscriber"]
    J -->|Confirm / Stop| L["omarchy-hud + Esc×2 evdev"]
```

---

<a id="safety"></a>
## Safety & Human Takeover

> [!IMPORTANT]
> Human input always wins. Double-tapping `Esc` (`≤ 400 ms`), pressing `SUPER + SHIFT + ESCAPE`, or touching your mouse/keyboard immediately aborts actuation.

- **Confirm gates:** Risky actions (`delete`, `send`, `submit`, `publish`, `sudo`, `rm -rf`) draw a Wayscriber target reticle and wait for an `omarchy-hud` Allow/Cancel prompt.
- **Privacy zones:** `deny_apps` (`1password`, `bitwarden`, `keepassxc`, `pinentry`) and `deny_titles` block both capture and input.
- **Runtime guards:** TOCTOU `focus_drift` checks, `no_change_3x` circuit breaker, credential-scrubbed `~/.local/state/omarchy-automation/audit.jsonl`, and `--restore-focus` on `act`.

<details>
<summary><b>⚙️ Companion Integrations & Config (<code>~/.config/omarchy-automation/rules.toml</code>)</b></summary>

- **Wayscriber live drawing:** `annotate run --stdin` draws SVG paths, Beziers, arcs, polygons, and labels in transparent click-through mode with partial-stroke undo on abort; `annotate paste --image` restores the clipboard afterward.
- **`archer.oa-hud` (Handover 3D Tesseract + Single-Line Pill):** Dedicated Quickshell / `QtQuick3D` plugin (`ui/omarchy-shell-plugin/`, separate from `archer.hud`) connected to `$XDG_RUNTIME_DIR/oa/hud.sock`. Shows a transparent, borderless 4D tesseract with soft radial dark inverse vignette and neon center glow just below the bar; all loading/voice states live on the tesseract + monospace ASCII/Braille micro-glyphs, while the single-line auto-sizing pill opens only for real transcription/response text or guardrail/P1/error prompts.
- **`oa-voice` (6-State Full-Duplex Voice Bridge):** Keeps one persistent `pw-record --raw` stream open across turns targeting `oa_aec_source` (PipeWire 1.6 WebRTC AEC3, auto-fallback to default mic) with `TEN-VAD` (`16 ms` hops, RMS fallback), continuous listening while open, headless `hex transcribe /dev/shm/oa-utt-*.wav`, and two-stage barge-in during `PROCESSING`/`SPEAKING` (`wpctl set-volume --pid` soft-ducking, backchannel resume on `"yeah"`/`"mm-hmm"`/`"okay"`, 15 ms zero-click fade-out on hard cancel, byte-accurate `heard_so_far [interrupted by user]` logging, and cancel-only `"stop"`/`"wait"` support). Also skips emoji/non-speakable TTS chunks and keeps the mic open on transient errors. Uses native per-CLI stdio adapters (`codex app-server`, `omp --mode rpc`, `opencode acp`, future `claude`) with persistent sessions (`voice_sessions.json` + `~/.local/state/omarchy-automation/sessions/<id>.jsonl`), voice self-control (`close`/`bye`, `new session`, `switch to <agent>`), FIFO `hud.sock` approval gating (`HudGateClient`), and an `asyncio.timeout(30)` progress watchdog.
- **`oa-lease` + Phonon TTS (`127.0.0.1:8880`):** 15-minute rolling warm session (`oa-session.target`) toggled with `SUPER + H` (wakes + starts listening; closes + interrupts cleanly). Direct chunked `audio/pcm` streaming to `pw-play` on Vulkan Iris Xe.
- **Agent hooks:** `setup.sh` installs `SessionStart` hooks for Claude Code, Codex, and OpenCode, keeping [SKILL.md](./SKILL.md) synced.

</details>

### What We Send to the Agent Every Session
1. **Once on session start/resume:** `DEFAULT_VOICE_PROMPT` (or `~/.config/omarchy-automation/voice_prompt.txt`) via Codex `developerInstructions` or OMP `--append-system-prompt`, keeping each CLI's native tool/safety prompt intact.
2. **Every normal voice turn:** Only your raw transcribed text (`turn/start` or `prompt` message) — the agent already holds the conversation history in its native persistent session (`thread/resume` or `--resume`).
3. **Only on the first turn after `switch <backend>`:** Prepends one compact `[Prior context: user: ... | assistant: ...]` line from recent canonical `sessions/<id>.jsonl` turns for cross-agent handoff.
4. **Runtime policy flags (on start/resume):** `sandbox` (configurable via `OA_VOICE_SANDBOX`; default `false` in `oa-voice.service`), `approvalPolicy` (`on-request` / `never`), `model`, and `effort="low"` (Codex) / `--thinking off` (OMP).
5. **Never sent:** No screenshots, no UI narration spam, no bloated JSON tool schemas, and no full re-sent transcript arrays (preserving prompt caching).

---

<a id="benchmarks"></a>
## Benchmarks

Measured on `i5-13500H` (4P+8E) + Intel `Iris Xe` (`16 GB` RAM, Arch Linux, `powersave` governor, `OpenVINO 2026.5.1`, `RapidOCR 1.4.4`):

| Metric | Prior (ORT OCR) | Current (`OV_CPU t=4` + Parallel) | Notes |
| :--- | ---: | ---: | :--- |
| Cached model load | `558.0 ms` | **`535.5 ms`** | `~/.cache/omarchy-automation/ov_cache` |
| Full-frame `p50` (`1080p` synthetic) | `974.0 ms` (`707.9 ms` ORT `t=4`) | **`293.6 ms`** | **3.3×** faster (**2.4×** vs ORT `t=4`) |
| Dirty-crop `p50` (`~1–3%` changed) | `645.6 ms` (`749.5 ms` ORT `t=4`) | **`306.1 ms`** | **2.1×** faster |
| Scroll-shift `p50` (`-42 px`, `68/144` dirty) | `1,618.3 ms` (ORT `t=4`) | **`429.4 ms`** | Inner-strip match + thin-strip clamp |
| Live `oa observe` (dense terminal, warm) | `6.8–7.3 s` | **`1.04 s`** | `89/144` dirty tiles |
| Grounding (`click_in_box` / `iou_50` / `ocr_cer`) | `1.000` / `1.000` / `0.000` | `1.000` / `1.000` / `0.000` | Synthetic UI suite |

Env overrides: `OMARCHY_AUTOMATION_OCR_BACKEND=openvino|ort` (default `openvino`), `OMARCHY_AUTOMATION_OCR_THREADS=4`. See [benchmarks/README.md](./benchmarks/README.md) and [benchmarks/EXPERIMENTS.md](./benchmarks/EXPERIMENTS.md) for the full log of adopted & rejected experiments (including Ollama `d3:4b`, `en_PP-OCRv4/v5`, and OpenVINO GPU `det`).

---

## Built With

<p>
  <img src="https://skillicons.dev/icons?i=linux,python,bash,git,sqlite" alt="Built with Linux, Python, Bash, Git, SQLite" />
</p>

## Design Docs

- [Installation & Config Manifest](./docs/INSTALL.md)
- [Benchmarks Summary](./docs/benchmarks.md)
- [Desktop Control Architecture](./docs/designs/omarchy-automation-desktop-control.md)
- [On-Demand Warm Session Pool](./docs/designs/on-demand-warm-pool.md)
- [Multi-Agent Voice Bridge](./docs/designs/multi-agent-voice-bridge.md)
- [Harness Engineering Research](./docs/designs/harness-engineering-research.md)
- [Handover 3D Tesseract Pill (`archer.oa-hud`)](./docs/designs/oa-handover-pill.md)
- [UI Framework: Rune vs Quickshell](./docs/designs/ui-framework-rune-vs-quickshell.md)
- [Interactive HUD & Dirty Crops](./docs/designs/skydive-interactive-hud-and-crops.md)
- [HUD & Live Steering](./docs/designs/omarchy-hud-and-steering.md)
- [Wayscriber Human Drawing](./docs/designs/wayscriber-human-drawing.md)
- [Agent Skill Reference](./SKILL.md) · [Repository Guide](./AGENTS.md)
