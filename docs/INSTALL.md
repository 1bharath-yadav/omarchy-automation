# Installation & Config Manifest

Run `./install.sh` from the repository root to install all local configuration files and symlinks idempotently:

```bash
./install.sh --restart-pipewire --sync-plugin
```

Flags:
- `--restart-pipewire`: restarts `pipewire`, `pipewire-pulse`, and `wireplumber` so `oa_aec_source` becomes active immediately.
- `--sync-plugin`: runs [ui/omarchy-shell-plugin/sync.sh](../ui/omarchy-shell-plugin/sync.sh) to link `archer.oa-hud` and restart `omarchy-shell`.
- `--enable-units`: enables the systemd user units under `~/.config/systemd/user/`.

## Installed Files & Symlinks

| Repo Source | Installed Path | Purpose |
| --- | --- | --- |
| `pipewire/60-oa-echo-cancel.conf` | `~/.config/pipewire/pipewire.conf.d/60-oa-echo-cancel.conf` | PipeWire 1.6+ WebRTC AEC3 virtual echo-cancelled mic (`oa_aec_source`) for full-duplex barge-in. `oa-voice` auto-uses it when present and falls back to the default mic otherwise. |
| `wayscriber/config.toml` | `~/.config/wayscriber/config.toml` | Clean-overlay Wayscriber 0.9.32 config (`pen_smoothing = 0`, hidden hints/toolbars/toasts, `tool_behavior = "keep"`). Installed only when absent so existing user config is preserved. Note: `~/.local/share/wayscriber/runtime-ui.toml` can override UI visibility toggles — reset via Wayscriber Settings or remove while stopped. |
| `systemd/oa-lease.service` | `~/.config/systemd/user/oa-lease.service` | On-demand warm pool lease daemon (15 min idle TTL). |
| `systemd/oa-session.target` | `~/.config/systemd/user/oa-session.target` | Target grouping leased warm services (`oa-voice`, `omarchy-automation`, `ptts-server`). |
| `systemd/oa-warm.slice` | `~/.config/systemd/user/oa-warm.slice` | Resource slice for warm session services. |
| `systemd/oa-voice.service` | `~/.config/systemd/user/oa-voice.service` | Multi-agent full-duplex voice bridge daemon (`OA_VOICE_DUPLEX=1` default). |
| `systemd/omarchy-automation.service` | `~/.config/systemd/user/omarchy-automation.service` | Desktop perception & action daemon (`oa`). |
| `systemd/ptts-server.service` | `~/.config/systemd/user/ptts-server.service` | Local Phonon TTS HTTP PCM streaming server (`127.0.0.1:8880`). |
| `ui/omarchy-shell-plugin/` | `~/.config/omarchy/plugins/archer.oa-hud` (symlink) | Single-pill Omarchy shell handover HUD plugin. |
| `.` (repo root) | `~/.agents/skills/omarchy-automation` (symlink) | Live skill link for Omarchy agents (`codex`, `omp`, `opencode`). |
| `.` (repo root) | `~/.claude/skills/omarchy-automation` (symlink) | Live skill link for Claude Code. |
| `~/.local/bin/omarchy-automation` | `~/.local/bin/oa` (symlink) | Short CLI alias. |

## Optional Hyprland Layer Rule & Keybind

Place in `~/.config/hypr/omarchy-automation-plugin.lua` and `require` it from `~/.config/hypr/hyprland.lua` (omit `no_screen_share = true`, which draws a black box in `grim`):

```lua
hl.layer_rule({
    name = "oa-handover-pill-overlay",
    match = { namespace = "^oa-handover-pill$" },
    no_anim = true,
    blur = false,
})
```

Keybind example: bind `SUPER + H` to toggle the handover HUD/voice session.

## Verification

```bash
pw-link -l | grep oa_aec || true          # Verify AEC3 monitor link after PipeWire restart
oa setup --check                          # Verify SKILL.md symlink sync
systemctl --user status oa-lease.service  # Check warm lease daemon
```

## Runtime State & Caches (Not Committed)

| Path | Contents |
| --- | --- |
| `~/.cache/omarchy-automation/icons.db` | Ground-truth SQLite icon labels + shortcuts harvested by `oa observe --learn-icons`. |
| `~/.local/share/omarchy-automation/models/` | Local OpenVINO / ONNX models (`omniparser_v2_icon`, `siglip2_icon`, `ten_vad`). |
| `~/.local/state/omarchy-automation/sessions/` | Voice session JSONL logs (0600 permissions). |
| `~/.local/state/omarchy-automation/voice_sessions.json` | Native agent thread/session pointers and prompt/sandbox hashes. |
| `~/.config/omarchy-automation/config.toml` | Unified config for `[voice]`, `[agents.{codex,omp,opencode,claude}]`, `[tts]`, `[lease]`, `[execution]`, `[gate]`, and `[apps.*]`. Precedence: `OA_*` env > `[agents.<name>]` > `[voice]` > default. Legacy `rules.toml` is still read as a fallback when `config.toml` is absent. |
| `~/.config/omarchy-automation/voice_prompt.txt` | Optional custom voice system prompt override (or set `[voice].prompt_file`). |

## Environment Overrides (Optional)

Environment variables override `config.toml` for one-off runs or systemd drop-ins:

| Variable | `config.toml` Key | Default | Purpose |
| --- | --- | --- | --- |
| `OA_VOICE_BACKEND` | `[voice].default_backend` | `codex` | Default voice agent (`codex`, `omp`, `opencode`, `claude`). |
| `OA_VOICE_FALLBACK_BACKEND` | `[voice].fallback_backend` | `omp` | Fallback when default CLI is unavailable. |
| `OA_VOICE_MODEL` | `[voice].model` | `""` | Optional model override passed to the agent backend. |
| `OA_VOICE_TOOLS` | `[voice].tools` | `bash` | Tool list passed to agent backends (`none`, `bash`, etc.). |
| `OA_VOICE_SANDBOX` | `[voice].sandbox` | `false` | Sandbox mode passed to agent backends. |
| `OA_VOICE_AUTO_APPROVE` | `[voice].auto_approve` | `false` | Auto-approve agent actions without prompting. |
| `OA_VOICE_DUPLEX` | `[voice].duplex` | `true` | Full-duplex barge-in during `PROCESSING` and `SPEAKING`. |
| `OA_VOICE_EARCON` | `[voice].earcon` | `true` | Play a soft `50 ms` local chime when TEN-VAD endpoints speech. |
| `OA_VOICE_AEC_SOURCE` | `[voice].aec_source` | `oa_aec_source` | PipeWire AEC source name (falls back to default mic if missing). |
| `OA_VOICE_AUDIO_PROFILE` | `[voice].audio_profile` | `""` (auto) | Force `headset` or `speaker` barge-in thresholds. |
| `OA_VOICE_VAD` / `OA_VAD_START_PROB` / `OA_VAD_END_PROB` | `[voice].vad*` | `auto` / `0.65` / `0.48` | VAD engine and probability hysteresis thresholds. |
| `OA_TTS_HOST` / `OA_TTS_PORT` / `OA_TTS_VOICE` | `[tts].*` | `127.0.0.1` / `8880` / `default` | Phonon TTS server connection and voice. |
| `OA_LEASE_TTL_SEC` / `OA_LEASE_MIN_MEM_MB` | `[lease].*` | `900` / `2048` | Warm session idle TTL and memory floor. |
