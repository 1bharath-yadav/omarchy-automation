# Bootstrap, Memory & Companion Stack

Read this Tier-3 reference only when setting up a fresh machine, loading/saving user preferences manually, configuring `config.toml`, or checking companion Omarchy tools.

## 1. Cross-Session Memory & User Preferences (`~/.agents/`)

If `~/.agents/` was not automatically loaded into your system prompt (e.g., an external harness or subagent loading only `SKILL.md`):

- **Read before acting:**
  - `~/.agents/AGENTS.md` — global operating rules, hardware/Python rules, and research workflow.
  - `~/.agents/memories/preferences.md` — pinned user & local app preferences (`[hardware]`, `[python]`, `[desktop]`, `[tts]`, `[research]`, `[global]`).
  - `~/.agents/memories/mistakes.md` & `~/.agents/memories/workflows.md` — verified pitfalls and reusable multi-step loops.
  - `~/.agents/scripts/INDEX.md` — reusable scripts (`mem-recall`, `mem-log`, `tts-say`, etc.).
- **CLI helpers (`~/.agents/scripts/`):**
  - Search before debugging or guessing app quirks: `~/.agents/scripts/mem-recall "<keyword>"`
  - Persist new verified user preferences, app quirks, or mistakes:
    `~/.agents/scripts/mem-log --cat <pref|app|mistake|workflow> --scope <global|repo> --rule "<concise rule <=180 chars>" --evidence "<verified proof>"`

## 2. Unified Configuration (`config.toml`)

Inspect effective safety policy anytime via `oa safety rules` (`~/.config/omarchy-automation/config.toml`; falls back to legacy `rules.toml` when `config.toml` is absent). Precedence is `OA_*` env > `[agents.<name>]` > `[voice]` > default. Supported per-agent sections: `[agents.codex]` (`effort`, `service_tier`, `approval_policy`, `sandbox`, `ephemeral`, `extra_args`), `[agents.omp]` (`thinking`, `profile`, `service_tier`, `tools`, `no_context_files`, `no_rules`, `no_skills`, `no_judge`, `no_spotlight`, `session_dir`, `add_dirs`), `[agents.opencode]` (`model`, `effort`, `mode`, `cwd`, `log_level`, `extra_args`), and `[agents.claude]` (`model`, `fallback_model`, `effort`, `bare`, `permission_mode`, `tools`, `allowed_tools`, `disallowed_tools`, `add_dirs`, `persist_sessions`).

```toml
[voice]
default_backend = "codex" # codex | omp | opencode | claude
fallback_backend = "omp"
tools = "bash"
sandbox = "false"
duplex = true

[tts]
host = "127.0.0.1"
port = 8880
voice = "default"

[lease]
ttl_sec = 900
min_mem_mb = 2048

[execution]
action_speed = "fast" # deliberate | balanced | fast

[gate]
mode = "smart"
patterns = ["delete", "remove", "send", "submit", "publish", "purchase", "sudo", "rm -rf"]
allow_apps = []
deny_apps = ["1password", "bitwarden", "keepassxc", "polkit-gnome-authentication-agent-1", "pinentry"]
deny_titles = ["pinentry", "unlock keyring", "polkit agent"]
strict_exit = false
prompt_timeout_sec = 30

# Per-app overrides returned inside `oa observe` as `app_instructions`:
[apps.genoffice]
action_speed = "balanced"
instructions = "Use F2 before typing formulas into cells."
```

## 3. Hardware, Runtime & Omarchy Constraints

- **Host Profile:** `Intel Core i5-13500H` + `Iris Xe` (`16 GB` RAM), `Arch Linux` + `Hyprland` (`eDP-1`, `1920x1080`, `scale = 1.25`).
- **OpenVINO & `uv`:** Inference runs on Intel Iris Xe (`OpenVINO GPU` / `AUTO:GPU,CPU` + `intel-compute-runtime` + `level-zero-loader`). Use `uv` with Python `3.12`/`3.13`. Never install CUDA or `nvidia-*` wheels.
- **Hard Bans:** Never use AT-SPI2/accessibility APIs, and never invoke raw `hyprctl` (`oa` + native `omarchy` cover windows, workspaces, focus, and clipboards cleanly).
- **Quick Navigation:** `Super+x` (`oa act press --key "Super+x"`) or `omarchy-shell shell toggle io.github.maajix.spotlight '{}'` opens Omarchy Spotlight (Raycast-style search for apps, Omarchy commands, actions, and plugins). Chrome binary is `google-chrome-stable`.

## 4. Cold-Start Setup & Verification

```sh
~/projects/omarchy-automation/scripts/setup.sh
oa setup --check --json
oa daemon status
```

`setup.sh` syncs `uv`, links `~/.local/bin/oa` + `tts-say`, symlinks `~/.agents/skills/omarchy-automation` (and `~/.claude/skills/omarchy-automation`), configures `ptts-proxy.socket` (`127.0.0.1:8880`), installs OpenVINO YOLOv9-E weights, enables `omarchy-automation.service`, and registers Claude/Codex/OpenCode `SessionStart` hooks.

## 5. Companion Tools (`~/.agents/skills/` & `~/.local/bin/`)

- **`omarchy-hud`** (`~/.agents/skills/omarchy-hud/SKILL.md`): Top-notch desktop HUD for `status`, `checklist`, blocking `confirm` gates, `1-4` `select` prompts, and `task` hub (`SUPER+H`).
- **`omarchy`** (`~/.agents/skills/omarchy/SKILL.md`): Native desktop routes (`hyprland focus app`, `clipboard paste`, `launch or focus`, themes, shell IPC).
- **`omaviz`** (`~/.agents/skills/omaviz/SKILL.md`): 2D/3D explainer diagrams (`omaviz-build`).
- **`tts-say`** (`~/.local/bin/tts-say`): Local Phonon Vulkan TTS (`tts-say "Step ready"`); synthesizes WAV via `:8880` and plays through `pw-play` (do not pass `--stream`).
- **Browser & Search:** `chrome-devtools-axi` for DOM/JS automation, and `omp` browser relay Google AI Mode (`udm=50` + **Neon**) for research.
