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

if [[ ! -f "${CFG_DIR}/rules.toml" ]]; then
  cat > "${CFG_DIR}/rules.toml" <<'TOML'
[gate]
patterns = ["delete", "remove", "send", "submit", "publish", "purchase", "sudo", "rm -rf"]
allow_apps = []
deny_apps = [
  "1password",
  "bitwarden",
  "keepassxc",
  "polkit-gnome-authentication-agent-1",
  "org.kde.polkit-kde-authentication-agent-1",
  "gcr-prompter",
  "pinentry",
]
deny_titles = ["pinentry", "unlock keyring", "polkit agent"]
strict_exit = false
prompt_timeout_sec = 30

[execution]
action_speed = "fast"
TOML
fi

if [[ ! -f "${MODEL_XML}" ]]; then
  uv run scripts/omarchy-automation setup --models
fi

# Phonon TTS (socket-activated on :8880 with 15m idle unload; WAV playback via tts-say)
ln -sfn "${REPO_DIR}/scripts/tts-say" "${BIN_DIR}/tts-say"
if [[ ! -x "${BIN_DIR}/ptts-openai-server" ]] && command -v docker >/dev/null 2>&1; then
  ptts_cid="$(docker create ghcr.io/gradium-ai/ptts-openai-server:latest-vulkan)"
  docker cp "${ptts_cid}:/usr/local/libexec/ptts/ptts-openai-server-x86-64-v3" "${BIN_DIR}/ptts-openai-server"
  docker rm "${ptts_cid}" >/dev/null
  chmod +x "${BIN_DIR}/ptts-openai-server"
fi
UNIT_DIR="${XDG_CONFIG_HOME:-${HOME}/.config}/systemd/user"
mkdir -p "${UNIT_DIR}"
install -m 644 "${REPO_DIR}/systemd/ptts-server.service" "${REPO_DIR}/systemd/ptts-proxy.socket" "${REPO_DIR}/systemd/ptts-proxy.service" "${UNIT_DIR}/"
systemctl --user daemon-reload
if [[ -x "${BIN_DIR}/ptts-openai-server" ]]; then
  if systemctl --user is-active --quiet ptts-proxy.socket || ! ss -ltn | grep -qE ':8880\b'; then
    systemctl --user enable --now ptts-proxy.socket
  else
    systemctl --user enable ptts-proxy.socket
    echo "ptts-proxy.socket enabled; stop existing listener on :8880 then run: systemctl --user start ptts-proxy.socket" >&2
  fi
fi

uv run scripts/omarchy-automation setup --hypr --systemd
uv run scripts/omarchy-automation setup
uv run scripts/omarchy-automation setup --check --json
