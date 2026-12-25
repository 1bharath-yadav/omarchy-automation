# Installation & Config Manifest

Run `./install.sh` from the repository root to install all local configuration files and symlinks idempotently:

```bash
./install.sh --sync-plugin
```

Flags:
- `--sync-plugin`: runs [ui/omarchy-shell-plugin/sync.sh](../ui/omarchy-shell-plugin/sync.sh) to link `archer.oa-hud` and restart `omarchy-shell`.
- `--enable-units`: enables the systemd user units under `~/.config/systemd/user/`.

## Installed Files & Symlinks

| Repo Source | Installed Path | Purpose |
| --- | --- | --- |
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
oa setup --check                          # Verify SKILL.md symlink sync
systemctl --user status oa-lease.service  # Check warm lease daemon
```

## Runtime State & Caches (Not Committed)

| Path | Contents |
| --- | --- |
| `~/.cache/omarchy-automation/icons.db` | Ground-truth SQLite icon labels + shortcuts harvested by `oa observe --learn-icons`. |
| `~/.local/share/omarchy-automation/models/` | Local OpenVINO / ONNX models (`omniparser_v2_icon`, `siglip2_icon`, `silero_vad`). |
| `~/.local/state/omarchy-automation/sessions/` | Voice session JSONL logs (0600 permissions). |
| `~/.local/state/omarchy-automation/voice_sessions.json` | Native agent thread/session pointers and prompt/sandbox hashes. |
| `~/.config/omarchy-automation/config.toml` | Unified config for `[voice]`, `[agents.{codex,omp,opencode,claude}]`, `[tts]`, `[lease]`, `[execution]`, `[gate]`, and `[apps.*]`. Precedence: `OA_*` env > `[agents.<name>]` > `[voice]` > default. Legacy `rules.toml` is still read as a fallback when `config.toml` is absent. |
| `~/.config/omarchy-automation/voice_prompt.txt` | Optional custom voice system prompt override (or set `[voice].prompt_file`). |

## Environment Overrides (Optional)

Environment variables override `config.toml` for one-off runs or systemd drop-ins:

| Variable | `config.toml` Key | Default | Purpose |
| --- | --- | --- | --- |
| `OA_VOICE_BACKEND` | `[voice].default_backend` | `omp` | Default voice agent (`codex`, `omp`, `opencode`, `claude`). |
| `OA_VOICE_FALLBACK_BACKEND` | `[voice].fallback_backend` | `omp` | Fallback when default CLI is unavailable. |
| `OA_VOICE_MODEL` | `[voice].model` | `""` | Optional model override passed to the agent backend. |
| `OA_VOICE_TOOLS` | `[voice].tools` | `bash` | Tool list passed to agent backends (`none`, `bash`, etc.). |
| `OA_VOICE_SANDBOX` | `[voice].sandbox` | `false` | Sandbox mode passed to agent backends. |
| `OA_VOICE_AUTO_APPROVE` | `[voice].auto_approve` | `false` | Auto-approve agent actions without prompting. |
| `OA_VOICE_DUPLEX` | `[voice].duplex` | `true` | Full-duplex barge-in during `PROCESSING` and `SPEAKING`. |
| `OA_VOICE_EARCON` | `[voice].earcon` | `false` | Optional `50 ms` chime after a non-empty STT transcript. |
| `OA_VOICE_AUDIO_PROFILE` | `[voice].audio_profile` | `""` (auto) | Force `headset` or `speaker` barge-in thresholds. |
| `OA_STT_PROVIDER` / `OA_STT_LANGUAGE` | `[voice].stt_*` | `hex` / `auto` | STT provider (`hex` or `sarvam`) and Hex language (`auto` omits `--language`). |
| `OA_VOICE_VAD` / `OA_VAD_START_PROB` / `OA_VAD_END_PROB` | `[voice].vad*` | `auto` / `0.62` / `0.35` | VAD engine (Silero v5 ONNX or `rms`) and probability hysteresis thresholds. |
| `OA_TTS_PROVIDER` | `[tts].provider` | `phonon` | TTS provider (`phonon` local or `sarvam` streaming `linear16` PCM; falls back to `phonon`). |
| `OA_TTS_HOST` / `OA_TTS_PORT` / `OA_TTS_VOICE` | `[tts].*` | `127.0.0.1` / `8880` / `default` | Local Phonon TTS server connection and voice. |
| `SARVAM_API_KEY` | `~/.env` / env | `""` | API key for Sarvam AI STT/TTS (optional; auto-falls back to local Hex/Phonon). |
| `OA_WARM_<NAME>` | `[warm].<name>` | `omp=warm`, `codex=lazy` | Preload policy (`warm` \| `lazy` \| `off`) for `omp`, `codex`, `opencode`, `claude`, `ptts`, `perception`. |
| `OA_SWARM_BACKEND` / `OA_SWARM_AGENT` / `OA_SWARM_WORKTREE` / `OA_SWARM_MAX_WORKERS` | `[swarm].*` | `auto` / `omp` / `auto` / `3` | Multi-agent swarm backend (`herdr`/`tmux`), agent kind, worktree tool, and cap. |
| `OA_LEASE_TTL_SEC` / `OA_LEASE_MIN_MEM_MB` | `[lease].*` | `900` / `2048` | Warm session idle TTL and memory floor. |

## Troubleshooting: Voice Duplex, Audio & HUD Fixes

Documented root causes and permanent fixes verified live on Hyprland + PipeWire 1.6 + Quickshell Qt 6.12:

1. **Assistant hears its own voice / self-interrupts on laptop speakers**
   - **Mitigation ([voice_duplex.py](../scripts/voice_duplex.py), [voice_barge_in.py](../scripts/voice_barge_in.py)):** `oa-voice` captures directly from the default PipeWire mic (the unused `oa_aec_source` virtual mic was removed). Non-headset speaker barge-in relies on tightened thresholds (`vad_prob: 0.80`, `tts_rms_ratio: 0.45`, `duck_ms: 280`, `confirm_ms: 600`) and `is_echo_of_assistant()` token-overlap suppression against the last ~2 spoken sentences (explicit stop words like `"stop"`/`"wait"` always pass through).

2. **Final words cut off during speech**
   - **Root causes:** `pw-play --raw` tears down on stdin EOF before draining PipeWire's ring buffer; HTTP chunked transfer can split 2-byte `s16le` samples across chunks; inter-sentence gaps can underrun.
   - **Fix ([voice_tts.py](../scripts/voice_tts.py)):** Carry odd trailing bytes across HTTP chunks (`_pcm_carry`), append `50 ms` silence between sentences, and in `PcmSpeaker.finish()` write a fade-out + `220 ms` zero silence pad, `await proc.stdin.drain()`, `write_eof()`, and `close()` before `proc.wait()`.

3. **Phantom quiet chime while idle**
   - **Root cause:** Ambient noise blips triggered VAD (formerly TEN-VAD, now Silero v5 ONNX) → `_on_utterance()` played `play_earcon()` before STT ran, even when `hex transcribe` returned empty.
   - **Fix ([voice_bridge.py](../scripts/voice_bridge.py), [setup.sh](../scripts/setup.sh)):** Default `earcon = false`, move `play_earcon()` into `_process_utterance()` strictly after a non-empty STT transcript, and return `RECORDING` → `LISTENING` on `discarded_blip` via `_on_speech_cancel()`.

4. **HUD pill text flickering & horizontal scroll**
   - **Root causes:** `MultiEffect` shimmer layer inside a resizing pill reallocated offscreen FBOs every frame; `captionText.x` had 3 competing drivers (declarative binding, `Behavior on x`, `SequentialAnimation` + imperative `x = 0`).
   - **Fix ([SinglePill.qml](../ui/omarchy-shell-plugin/components/SinglePill.qml), [shimmer.frag](../ui/omarchy-shell-plugin/components/shimmer.frag)):** Remove timing meters and `MultiEffect`; use a lightweight direct text-only fragment shader (`shimmer.frag.qsb`, bright text with subtle dim sweeping band); use `renderType: Text.QtRendering` with a single declarative `x` binding driven by `speakProgress` (`0 → 1` linear scroll during `SPEAKING`, follow-tail during `PROCESSING`).

5. **OMP RPC turn desync (`elapsed_ms: 1.5`, empty reply)**
   - **Root cause:** `omp/19.8.12` emits both `prompt_result (sessionSettled: true)` and a trailing `{"type":"session_settled"}` frame. Returning on `prompt_result` left `session_settled` unread in stdout, immediately terminating the next turn in ~1.5 ms while `omp` kept running in the background.
   - **Fix ([voice_backends.py](../scripts/voice_backends.py)):** Ignore unmatched `prompt_result` IDs and stale `session_settled` frames before `prompt_result`, drain trailing `session_settled` (1 s timeout), stop yielding `"\n"` on `tool_execution_start`, and raise `BackendError` on `status == "error"`.
