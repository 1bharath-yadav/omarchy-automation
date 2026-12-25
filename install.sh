#!/usr/bin/env bash
# Idempotent installer for Omarchy Automation configs, systemd units, and symlinks.
# Config manifest: see docs/INSTALL.md.
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SYSTEMD_DST="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
BIN_DIR="$HOME/.local/bin"
SYNC_PLUGIN=0
ENABLE_UNITS=0

for arg in "$@"; do
  case "$arg" in
    --sync-plugin)      SYNC_PLUGIN=1 ;;
    --enable-units)     ENABLE_UNITS=1 ;;
    -h|--help)
      echo "Usage: ./install.sh [--sync-plugin] [--enable-units]"
      echo "Installs systemd user units, CLI/skill symlinks, and optional plugin sync."
      exit 0
      ;;
    *)
      echo "error: unknown flag: $arg" >&2
      exit 2
      ;;
  esac
done

echo "[1/5] Installing systemd user units -> ${SYSTEMD_DST}"
mkdir -p "${SYSTEMD_DST}"
for unit in "${REPO_DIR}"/systemd/*; do
  install -m 0644 "${unit}" "${SYSTEMD_DST}/$(basename "${unit}")"
done
systemctl --user daemon-reload || true
if [[ "${ENABLE_UNITS}" -eq 1 ]]; then
  systemctl --user enable oa-lease.service oa-voice.service omarchy-automation.service ptts-server.service || true
fi

echo "[2/5] Installing skill symlinks"
mkdir -p "$HOME/.agents/skills" "$HOME/.claude/skills"
ln -sfn "${REPO_DIR}" "$HOME/.agents/skills/omarchy-automation"
ln -sfn "${REPO_DIR}" "$HOME/.claude/skills/omarchy-automation"

echo "[3/5] Checking oa CLI symlink -> ${BIN_DIR}/oa"
mkdir -p "${BIN_DIR}"
if [[ -e "${BIN_DIR}/omarchy-automation" ]]; then
  ln -sfn "${BIN_DIR}/omarchy-automation" "${BIN_DIR}/oa"
else
  echo "  note: ${BIN_DIR}/omarchy-automation not found yet; run 'uv run python scripts/cli.py setup' or install wrapper first."
fi

echo "[4/5] Wayscriber clean-overlay config"
WS_CFG_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/wayscriber"
WS_RUNTIME_UI="${XDG_DATA_HOME:-$HOME/.local/share}/wayscriber/runtime-ui.toml"
mkdir -p "${WS_CFG_DIR}"
if [[ -f "${WS_CFG_DIR}/config.toml" ]]; then
  echo "  kept existing ${WS_CFG_DIR}/config.toml (compare with wayscriber/config.toml to hide hints/smoothing)"
else
  install -m 0644 "${REPO_DIR}/wayscriber/config.toml" "${WS_CFG_DIR}/config.toml"
  echo "  installed ${WS_CFG_DIR}/config.toml"
fi
if [[ -f "${WS_RUNTIME_UI}" ]]; then
  echo "  note: ${WS_RUNTIME_UI} exists and can override config.toml toolbar visibility (see docs/INSTALL.md)"
fi

echo "[5/5] Omarchy shell HUD plugin"
if [[ "${SYNC_PLUGIN}" -eq 1 ]]; then
  "${REPO_DIR}/ui/omarchy-shell-plugin/sync.sh"
else
  mkdir -p "${XDG_CONFIG_HOME:-$HOME/.config}/omarchy/plugins"
  ln -sfn "${REPO_DIR}/ui/omarchy-shell-plugin" "${XDG_CONFIG_HOME:-$HOME/.config}/omarchy/plugins/archer.oa-hud"
  echo "  linked archer.oa-hud (pass --sync-plugin to restart omarchy-shell)"
fi

echo ""
echo "Done. Optional manual step: add Hyprland layer rule from docs/INSTALL.md (omarchy-automation-plugin.lua)."
