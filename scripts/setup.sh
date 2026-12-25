#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SIBLING_HUD="$(dirname "${REPO_DIR}")/omarchy-hud/scripts/setup.sh"
BIN_DIR="${HOME}/.local/bin"
CFG_DIR="${XDG_CONFIG_HOME:-${HOME}/.config}/omarchy-automation"
SKILLS_DIR="${HOME}/.agents/skills"
MODEL_XML="${XDG_DATA_HOME:-${HOME}/.local/share}/omarchy-automation/models/icon_detect_v3/model.xml"

chmod +x "${REPO_DIR}/scripts/omarchy-automation" "${REPO_DIR}/scripts/setup.sh"
mkdir -p "${BIN_DIR}" "${CFG_DIR}" "${SKILLS_DIR}"

if [[ -x "${SIBLING_HUD}" ]]; then
  "${SIBLING_HUD}"
fi

cd "${REPO_DIR}"
uv sync --group daemon --group dev

cat > "${BIN_DIR}/omarchy-automation" <<EOF
#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="\${OMARCHY_AUTOMATION_HOME:-${REPO_DIR}}"
EXEC_BIN="\${PROJECT_DIR}/scripts/omarchy-automation"

if [[ ! -x "\${EXEC_BIN}" ]]; then
  echo "omarchy-automation: missing executable at \${EXEC_BIN}" >&2
  exit 127
fi

exec "\${EXEC_BIN}" "\$@"
EOF
chmod +x "${BIN_DIR}/omarchy-automation"
ln -sfn "${BIN_DIR}/omarchy-automation" "${BIN_DIR}/oa"

if [[ -d "${SKILLS_DIR}/omarchy-automation" && ! -L "${SKILLS_DIR}/omarchy-automation" ]]; then
  rm -rf "${SKILLS_DIR}/omarchy-automation"
fi
ln -sfn "${REPO_DIR}" "${SKILLS_DIR}/omarchy-automation"
if [[ -d "${HOME}/.claude" ]]; then
  mkdir -p "${HOME}/.claude/skills"
  ln -sfn "${REPO_DIR}" "${HOME}/.claude/skills/omarchy-automation"
fi

if [[ ! -f "${CFG_DIR}/config.toml" && ! -f "${CFG_DIR}/rules.toml" ]]; then
  cat > "${CFG_DIR}/config.toml" <<'TOML'
[voice]
default_backend = "omp"     # codex | omp | opencode | claude
fallback_backend = "omp"
model = ""
tools = "bash"
sandbox = "false"
auto_approve = false
duplex = true
earcon = false              # 50ms local chime after non-empty STT transcript
audio_profile = ""          # auto | headset | speaker
vad = "auto"                # auto | rms
vad_start_prob = 0.52
vad_end_prob = 0.35
# prompt_file = "~/.config/omarchy-automation/voice_prompt.txt"

[agents.codex]
model = ""                  # e.g. "gpt-5.4" (empty = codex default)
effort = "low"              # turn/start reasoning effort: low | medium | high | xhigh
service_tier = ""           # optional serviceTier (e.g. "fast" | "flex")
approval_policy = ""        # "" (auto from auto_approve) | "on-request" | "untrusted" | "never"
sandbox = "false"           # "false" (danger-full-access) | "read-only" | "workspace-write" | "auto"
ephemeral = false           # false = persist thread for thread/resume
extra_args = []             # e.g. ["-c", "mcp_optional_startup_grace_ms=0"]

[agents.omp]
model = ""                  # fuzzy or provider/model (empty = omp default)
thinking = "off"            # off | minimal | low | medium | high | xhigh | max | auto
profile = ""                # optional isolated --profile name
service_tier = ""           # optional --service-tier
tools = "bash"              # "none" | "bash" | comma-separated built-in/extension tools
auto_approve = false
no_context_files = true     # skip repo AGENTS.md / CLAUDE.md discovery
no_rules = true             # skip rules discovery
no_skills = true            # skip skills discovery
no_judge = true             # restrict judge calls to active provider
no_spotlight = true         # restrict Spotlight calls to active provider
session_dir = ""            # optional override for --session-dir
add_dirs = []               # repeatable --add-dir paths

[agents.opencode]
model = ""                  # provider/model (sent via ACP session/set_config_option)
effort = ""                 # variant/effort (sent only if advertised by session)
mode = ""                   # primary agent name (sent via ACP session/set_mode)
auto_approve = false
cwd = ""                    # optional absolute cwd override
log_level = ""              # optional --log-level (error | warn | info | debug)
extra_args = []             # optional extra CLI args

[agents.claude]
model = ""                  # alias ("sonnet", "haiku") or full model ID
fallback_model = ""         # --fallback-model
effort = "low"              # low | medium | high | xhigh | max
bare = true                 # skip hooks, skills, plugins, MCP, CLAUDE.md
permission_mode = "dontAsk" # dontAsk | acceptEdits | auto | manual | plan | bypassPermissions
tools = "default"           # "" (none) | "default" | comma-separated list
allowed_tools = []          # --allowedTools
disallowed_tools = []       # --disallowedTools
add_dirs = []               # repeatable --add-dir paths
persist_sessions = true     # false -> --no-session-persistence

[tts]
host = "127.0.0.1"
port = 8880
voice = "default"

[warm]
# warm = preload on Super+H | lazy = start on first use | off = disabled
omp = "warm"
codex = "lazy"
opencode = "off"
claude = "off"
ptts = "lazy"
perception = "warm"

[swarm]
backend = "herdr"           # auto (herdr if running, else tmux) | herdr | tmux
default_agent = "omp"
worktree_tool = "auto"      # auto (treehouse if treehouse.toml, else git) | git | treehouse | none
max_workers = 3

[lease]
ttl_sec = 900
min_mem_mb = 2048

[hud]
emblem_size = 56            # px (clamped 24..160; live-reloaded by archer.oa-hud)

# Opt-in live frame ring buffer (Phase 1 uses grim -t ppm -; default off until benchmarked).
# [stream]
# enabled = false
# fps = 2.0
# max_keyframes = 30
# ttl_sec = 30
# max_memory_mb = 16
# post_turn_tail_sec = 8
# history_scale = "960x540"
# history_format = "jpeg"
# history_quality = 78
# strip_grid = "2x2"
# min_diff_tiles = 1

[execution]
action_speed = "fast"

[gate]
mode = "smart"
patterns = ["delete", "remove", "send", "submit", "publish", "purchase", "sudo", "rm -rf"]
allow_apps = []
# Leave deny_apps, deny_titles, and deny_titles_browser commented to inherit built-in
# password/auth/wallet/sign-in/MFA/checkout/banking defaults from scripts/safety.py.
# Override any list explicitly here if needed.
# deny_apps = ["1password", "bitwarden", "keepassxc", "hyprpolkitagent", "pinentry"]
# deny_titles = ['\b(pinentry|unlock\s+keyring|polkit\s+agent)\b']
# deny_titles_browser = ['(^|\s[-—|·]\s)(sign\s+in|log\s+in|login)(\s[-—|·]\s|$)']
strict_exit = false
prompt_timeout_sec = 30
TOML
elif [[ ! -f "${CFG_DIR}/config.toml" && -f "${CFG_DIR}/rules.toml" ]]; then
  echo "  note: using legacy ${CFG_DIR}/rules.toml (rename or merge into config.toml to configure [voice], [tts], [lease])"
fi

if [[ ! -f "${MODEL_XML}" ]]; then
  uv run scripts/omarchy-automation setup --models
fi

# Phonon TTS (managed by oa-session.target on :8880; WAV playback via tts-say)
ln -sfn "${REPO_DIR}/scripts/tts-say" "${BIN_DIR}/tts-say"
if [[ ! -x "${BIN_DIR}/ptts-openai-server" ]] && command -v docker >/dev/null 2>&1; then
  ptts_cid="$(docker create ghcr.io/gradium-ai/ptts-openai-server:latest-vulkan)"
  docker cp "${ptts_cid}:/usr/local/libexec/ptts/ptts-openai-server-x86-64-v3" "${BIN_DIR}/ptts-openai-server"
  docker rm "${ptts_cid}" >/dev/null
  chmod +x "${BIN_DIR}/ptts-openai-server"
fi
UNIT_DIR="${XDG_CONFIG_HOME:-${HOME}/.config}/systemd/user"
mkdir -p "${UNIT_DIR}"
systemctl --user disable --now ptts-proxy.socket ptts-proxy.service 2>/dev/null || true
rm -f "${UNIT_DIR}/ptts-proxy.socket" "${UNIT_DIR}/ptts-proxy.service"
install -m 644 "${REPO_DIR}/systemd/ptts-server.service" "${UNIT_DIR}/"

uv run scripts/omarchy-automation setup --hypr --systemd
uv run scripts/omarchy-automation setup
uv run scripts/omarchy-automation setup --check --json
