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

if [[ -d "${SKILLS_DIR}/omarchy-automation" && ! -L "${SKILLS_DIR}/omarchy-automation" ]]; then
  rm -rf "${SKILLS_DIR}/omarchy-automation"
fi
ln -sfn "${REPO_DIR}" "${SKILLS_DIR}/omarchy-automation"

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

uv run scripts/omarchy-automation setup --hypr --systemd
uv run scripts/omarchy-automation setup
uv run scripts/omarchy-automation setup --check --json
