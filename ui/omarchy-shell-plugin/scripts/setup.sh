#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BIN_DIR="${HOME}/.local/bin"
PLUGIN_DIR="${XDG_CONFIG_HOME:-${HOME}/.config}/omarchy/plugins"
SHELL_JSON="${XDG_CONFIG_HOME:-${HOME}/.config}/omarchy/shell.json"
SKILLS_DIR="${HOME}/.agents/skills"

chmod +x "${REPO_DIR}/cli/omarchy-hud" "${REPO_DIR}/scripts/verify_ipc.sh" "${REPO_DIR}/scripts/setup.sh"
mkdir -p "${BIN_DIR}" "${PLUGIN_DIR}" "${SKILLS_DIR}"

[[ "$(readlink "${BIN_DIR}/omarchy-hud" 2>/dev/null || true)" == "${REPO_DIR}/cli/omarchy-hud" ]] || \
  ln -sfn "${REPO_DIR}/cli/omarchy-hud" "${BIN_DIR}/omarchy-hud"
if [[ "$(readlink "${PLUGIN_DIR}/archer.hud" 2>/dev/null || true)" != "${REPO_DIR}" ]]; then
  ln -sfn "${REPO_DIR}" "${PLUGIN_DIR}/archer.hud"
  sleep 0.5
fi
[[ "$(readlink "${SKILLS_DIR}/omarchy-hud" 2>/dev/null || true)" == "${REPO_DIR}" ]] || \
  ln -sfn "${REPO_DIR}" "${SKILLS_DIR}/omarchy-hud"

if [[ -f "${SHELL_JSON}" ]]; then
  python3 - "${SHELL_JSON}" <<'PY'
import json, sys
from pathlib import Path
p = Path(sys.argv[1])
data = json.loads(p.read_text(encoding="utf-8"))
plugins = [x for x in data.get("plugins", []) if not (isinstance(x, dict) and x.get("id") == "archer.safety-prompt")]
if not any(isinstance(x, dict) and x.get("id") == "archer.hud" for x in plugins):
    plugins.append({"id": "archer.hud"})
    changed = True
else:
    changed = len(plugins) != len(data.get("plugins", []))
if changed:
    data["plugins"] = plugins
    p.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    print("shell.json: updated")
else:
    print("shell.json: unchanged")
PY
fi

if command -v omarchy >/dev/null 2>&1; then
  ready=0
  for _ in $(seq 1 15); do
    if [[ "$(omarchy shell hud ping 2>/dev/null || true)" == "ok" ]]; then
      ready=1
      break
    fi
    sleep 0.2
  done
  if [[ "${ready}" -eq 0 ]]; then
    omarchy restart shell >/dev/null
    for _ in $(seq 1 30); do
      if [[ "$(omarchy shell hud ping 2>/dev/null || true)" == "ok" ]]; then
        ready=1
        break
      fi
      sleep 0.2
    done
  fi
  if [[ "${ready}" -ne 1 ]]; then
    echo "omarchy-hud: shell HUD IPC did not become ready" >&2
    exit 1
  fi
  "${REPO_DIR}/scripts/verify_ipc.sh"
fi
