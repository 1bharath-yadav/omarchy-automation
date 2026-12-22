<div align="center">

# omarchy-hud

**Top-bezel morphing Quickshell HUD and AXI CLI for Omarchy Hyprland.**  
Unified `P0..P3` overlay plugin (`~/.config/omarchy/plugins/archer.hud`) for safety gates, choice cards, live checklists, and multi-task steering.

<p>
  <a href="https://archlinux.org"><img src="https://img.shields.io/badge/Arch_Linux-1793D1?style=flat-square&logo=archlinux&logoColor=white" alt="Arch Linux" /></a>
  <a href="https://hyprland.org"><img src="https://img.shields.io/badge/Hyprland-58E1FF?style=flat-square&logo=hyprland&logoColor=111111" alt="Hyprland" /></a>
  <a href="https://wayland.freedesktop.org"><img src="https://img.shields.io/badge/Wayland-FFBC00?style=flat-square&logo=wayland&logoColor=111111" alt="Wayland" /></a>
  <a href="./AgentHud.qml"><img src="https://img.shields.io/badge/Quickshell-QML-41CD52?style=flat-square&logo=qt&logoColor=white" alt="Quickshell QML" /></a>
  <a href="./pyproject.toml"><img src="https://img.shields.io/badge/Python-3.12+-3776AB?style=flat-square&logo=python&logoColor=white" alt="Python 3.12+" /></a>
</p>

<p>
  <a href="#setup--verify"><img src="https://img.shields.io/badge/Quick_Start-10B981?style=for-the-badge&logo=gnubash&logoColor=white" alt="Quick Start" /></a>
  <a href="https://youtu.be/gY4mydRAJ5w?t=281"><img src="https://img.shields.io/badge/See_Safety_Demo-FF0000?style=for-the-badge&logo=youtube&logoColor=white" alt="See Safety Demo" /></a>
</p>

<p>
  <a href="#priority-tiers">Priority Tiers</a> •
  <a href="#cli">CLI</a> •
  <a href="#setup--verify">Setup &amp; Verify</a> •
  <a href="#design">Design</a>
</p>

</div>

---

<a id="priority-tiers"></a>
## Priority Tiers (`P0..P3`)

| Tier | Mode | Purpose |
| :---: | :--- | :--- |
| **`P0`** | `confirm` | Amber-rimmed safety gate (`Esc` / `Allow [↵]`, countdown bar, `250 ms` key lockout, fail-closed timeout) |
| **`P1`** | `select` | Numbered `1`–`4` choice selector with keyboard shortcuts and structured result |
| **`P2`** | `hub` | Floating command/steer bar (`Super+H`, auto-attaches focused app + selection) and horizontal task tile strip |
| **`P3`** | `status` / `checklist` | Execution/loading/paused pill with collapsible status rows (`done\|active\|pending\|error`), optional CTA, and Stop/Resume |

> [!TIP]
> `omarchy-hud` follows your focused Hyprland monitor automatically and outputs compact **TOON** by default (`--json` on any subcommand).

---

<a id="cli"></a>
## CLI (`~/.local/bin/omarchy-hud`)

```sh
omarchy-hud --version
omarchy-hud status --title "Pressing Search" --step 3 --total 5
omarchy-hud confirm --subtitle "mail" --title "Send email?" --timeout-sec 30
omarchy-hud hub toggle
```

<details>
<summary><b>More Commands (Checklists, Selectors &amp; Task Tiles)</b></summary>

```sh
omarchy-hud                                                           # inspect live mode & task tiles
omarchy-hud checklist --title "Setup" --source app \
  --step-item "done:OpenVINO" --step-item "active:Checks" --step-item "pending:Display"
omarchy-hud select --title "Which button?" --option "1:Top Bar" --option "2:Sidebar"
omarchy-hud task set --id api --source api --title "Rate-limit" --state working
omarchy-hud task done --id api
omarchy-hud task clear
omarchy-hud clear --source app
```

</details>

---

<a id="setup--verify"></a>
## Setup & Verify

```sh
./scripts/setup.sh
uv run --with pytest --with ruff ruff check cli/omarchy-hud cli tests
uv run --with pytest pytest -q
scripts/verify_ipc.sh
```

---

<a id="design"></a>
## Docs

- [Multipurpose Notch HUD & AXI CLI Design](./docs/designs/multipurpose-notch-hud-and-axi-cli.md)
- [Agent Skill Reference](./SKILL.md)

## Built With

<p>
  <img src="https://skillicons.dev/icons?i=qt,python,linux,bash,git" alt="Built with Qt/QML, Python, Linux, Bash, Git" />
</p>
