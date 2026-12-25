<div align="center">

<img src="./assets/brand-tesseract.webp" width="160" height="160" alt="omarchy-automation 4D tesseract" />

# Omarchy Automation

**System 1 for your OS — local desktop control for AI agents on Omarchy.**

<p>
  <a href="https://archlinux.org"><img src="https://img.shields.io/badge/Arch_Linux-1793D1?style=flat-square&logo=archlinux&logoColor=white" alt="Arch Linux" /></a>
  <a href="https://hyprland.org"><img src="https://img.shields.io/badge/Hyprland-58E1FF?style=flat-square&logo=hyprland&logoColor=111111" alt="Hyprland" /></a>
  <a href="https://wayland.freedesktop.org"><img src="https://img.shields.io/badge/Wayland-FFBC00?style=flat-square&logo=wayland&logoColor=111111" alt="Wayland" /></a>
  <a href="./pyproject.toml"><img src="https://img.shields.io/badge/Python-3.12+-3776AB?style=flat-square&logo=python&logoColor=white" alt="Python 3.12+" /></a>
  <a href="https://github.com/1bharath-yadav/omarchy-automation"><img src="https://img.shields.io/github/stars/1bharath-yadav/omarchy-automation?style=flat-square&logo=github" alt="GitHub Stars" /></a>
</p>

<p>
  <a href="#quick-start"><img src="https://img.shields.io/badge/Quick_Start-10B981?style=for-the-badge&logo=gnubash&logoColor=white" alt="Quick Start" /></a>
</p>

<p>
  <a href="#comparison">Comparison</a> •
  <a href="#quick-start">Quick Start</a> •
  <a href="#core-loop">Core Loop</a> •
  <a href="#how-it-works">How It Works</a> •
  <a href="#safety">Safety</a> •
  <a href="#benchmarks">Benchmarks</a> •
  <a href="#design-docs">Design Docs</a>
</p>

</div>

---

`omarchy-automation` (`oa`) lets an AI agent — or your voice — see what is on your Omarchy screen, click, type, and draw directly inside desktop apps, ask permission before risky steps, and hand control back the moment you tap `Esc` twice or move your mouse. Screen reading and privacy rules run locally on your machine, and direct CLIs or MCP tools are preferred whenever a structured route already exists.

---

<a id="comparison"></a>
## Why `omarchy-automation`?

| Capability | `omarchy-automation` | Cloud Computer-Use Agents | Accessibility-Tree Tools |
| :--- | :---: | :---: | :---: |
| **Runs locally** | Yes (no screenshot streaming) | No (cloud vision) | Yes |
| **Works in any visual app or canvas** | Yes | Yes | Often fails |
| **Shows live guides on screen** | Yes (click-through overlays) | Rarely | No |
| **Approval gates & instant takeover** | Built in (`Esc`×2 or move mouse) | Basic | Script-only |
| **Agent-friendly output** | Compact, structured text | Verbose JSON / images | Large element trees |

---

<a id="quick-start"></a>
## Quick Start

Requires **Arch Linux + Hyprland (Omarchy)**.

```sh
git clone https://github.com/1bharath-yadav/omarchy-automation.git
cd omarchy-automation
./scripts/setup.sh
./install.sh --restart-pipewire --sync-plugin
omarchy-automation setup --check
```

See [docs/INSTALL.md](./docs/INSTALL.md) for runtime prerequisites, hardware notes, installed services, plugin/skill symlinks, and configuration options.

---

<a id="core-loop"></a>
## Core Loop

```sh
# 1. Focus windows and switch workspaces
oa windows
oa workspace 9
oa run "omarchy hyprland focus app" -- chrome

# 2. Inspect what is on screen (plus optional image fallback when needed)
oa observe --ascii
oa observe --som --img-format webp
oa observe --crop F2 --crop-only

# 3. Preview intent directly on screen before acting
oa annotate box --target 14
oa annotate text --target 14 --text "Click here"

# 4. Act safely, replay macros, or compile verified audit traces
oa act click --target 14 --observe
oa act type --xy 380,342 --text "#3b82f6" --guard --select word --submit
oa act run --observe --stdin < macro.json
oa audit compile --app genoffice --since-min 15 --out macro.json
```

---

<a id="how-it-works"></a>
## How It Works

1. **Capture & diff locally:** Reads the active screen on your machine (and optionally maintains a lightweight rolling screen stream), skipping work when nothing changed and focusing only on updated regions or scrolls.
2. **Ground visible controls:** Matches text, buttons, and learned app icons into compact numbered targets for the agent, with an optional annotated image fallback when a layout is ambiguous.
3. **Check rules & act:** Applies your privacy and confirmation rules before clicking, typing, scrolling, or drawing guides on screen.

See [docs/designs/](./docs/designs/) for full technical write-ups.

---

<a id="safety"></a>
## Safety & Human Takeover

> [!IMPORTANT]
> Human input always wins. Double-tapping `Esc` (`≤ 400 ms`), pressing `SUPER + SHIFT + ESCAPE`, or touching your mouse or keyboard immediately aborts the active action.

- **Confirm gates:** Risky actions (`delete`, `send`, `submit`, `publish`, `sudo`, `rm -rf`) highlight the target on screen and wait for an Allow/Cancel prompt.
- **Privacy rules:** Configurable app and title denylists block sensitive windows (password managers, sign-in dialogs, payment prompts) from both capture and input.
- **Runtime guards:** Checks for unexpected focus changes, stops after repeated no-op actions, scrubs credentials from the audit log, and can restore focus when finished.

<details>
<summary><b>Companion Integrations & Config (<code>~/.config/omarchy-automation/config.toml</code>)</b></summary>

- **Live screen drawing:** Annotates windows with shapes, curves, handwriting, math, and labels in transparent click-through mode, with undo on cancel and clipboard restore when pasting images.
- **Handover overlay pill:** Optional desktop plugin (`SUPER + H`) showing a borderless status indicator and a single-line pill that appears only for live speech transcripts, responses, or approval prompts.
- **Local voice bridge:** Continuous full-duplex voice control with a soft 50 ms acknowledgment chime, barge-in interruption, and native session adapters for supported coding agents.
- **On-demand warm session:** Keeps supporting local services warm for 15 minutes while active, then releases them cleanly when idle.
- **Agent skill sync:** `setup.sh` keeps [SKILL.md](./SKILL.md) linked into supported agent harnesses.

See [docs/INSTALL.md](./docs/INSTALL.md) and [docs/designs/multi-agent-voice-bridge.md](./docs/designs/multi-agent-voice-bridge.md) for setup details and internal flags.

</details>

### What We Send to the Agent Every Session
- **Once on start or resume:** A short voice/behavior prompt alongside the agent's own native instructions.
- **On each normal turn:** Only your transcribed message — conversation history stays inside the agent's native session.
- **When switching agents:** One compact summary line of recent turns so the new agent picks up context.
- **Configured policy:** Sandbox, approval mode, and model preferences from `config.toml`.
- **Never sent:** No screenshots by default, no noisy UI narration, and no re-sent full transcripts.

---

<a id="benchmarks"></a>
## Benchmarks

Full frame observations run in a few hundred milliseconds on integrated laptop graphics with exact target accuracy across synthetic and real-world desktop captures. See [docs/benchmarks.md](./docs/benchmarks.md), [benchmarks/README.md](./benchmarks/README.md), and [benchmarks/EXPERIMENTS.md](./benchmarks/EXPERIMENTS.md) for measured timings, hardware details, and tested alternatives.

---

## Built With

<p>
  <img src="https://skillicons.dev/icons?i=linux,python,bash,git,sqlite" alt="Built with Linux, Python, Bash, Git, SQLite" />
</p>

<a id="design-docs"></a>
## Design Docs

- [Installation & Config Manifest](./docs/INSTALL.md)
- [Benchmarks Summary](./docs/benchmarks.md)
- [Desktop Control Architecture](./docs/designs/omarchy-automation-desktop-control.md)
- [Live Screen Stream & Privacy Masking](./docs/designs/live-screen-stream.md)
- [Perception Fallback & Input Guards](./docs/designs/perception-fallback-and-input-guards.md)
- [Cursor Intelligence (Handwriting & Math)](./docs/designs/cursor-intelligence.md)
- [On-Demand Warm Session Pool](./docs/designs/on-demand-warm-pool.md)
- [Multi-Agent Voice Bridge](./docs/designs/multi-agent-voice-bridge.md)
- [Harness Engineering Research](./docs/designs/harness-engineering-research.md)
- [Handover Pill (`archer.oa-hud`)](./docs/designs/oa-handover-pill.md)
- [UI Framework: Rune vs Quickshell](./docs/designs/ui-framework-rune-vs-quickshell.md)
- [Interactive HUD & Screen Crops](./docs/designs/skydive-interactive-hud-and-crops.md)
- [HUD & Live Steering](./docs/designs/omarchy-hud-and-steering.md)
- [Wayscriber Human Drawing](./docs/designs/wayscriber-human-drawing.md)
- [Agent Skill Reference](./SKILL.md) · [Repository Guide](./AGENTS.md)

## Acknowledgements

- **[Firstmate](https://github.com/kunchenguid/firstmate)** by Kun Chen — inspiration for `oa swarm`'s Git worktree + pluggable `herdr`/`tmux` worker orchestration pattern, dedicated workspace isolation, AF_UNIX `pane.agent_status_changed` push event waiting, protocol-22 `agent.view` grouping, and restart-proof fleet-ledger transition tracking.
