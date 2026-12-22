#!/usr/bin/env bash
# Idempotent installer for Omarchy Automation configs, systemd units, PipeWire AEC3, and symlinks.
# Config manifest: see docs/INSTALL.md.
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SYSTEMD_DST="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
PW_DST="${XDG_CONFIG_HOME:-$HOME/.config}/pipewire/pipewire.conf.d"
BIN_DIR="$HOME/.local/bin"
RESTART_PIPEWIRE=0
SYNC_PLUGIN=0
ENABLE_UNITS=0

for arg in "$@"; do
  case "$arg" in
    --restart-pipewire) RESTART_PIPEWIRE=1 ;;
    --sync-plugin)      SYNC_PLUGIN=1 ;;
    --enable-units)     ENABLE_UNITS=1 ;;
    -h|--help)
      echo "Usage: ./install.sh [--restart-pipewire] [--sync-plugin] [--enable-units]"
      echo "Installs systemd user units, PipeWire WebRTC AEC3 config, CLI/skill symlinks, and optional plugin sync."
      exit 0
      ;;
    *)
      echo "error: unknown flag: $arg" >&2
      exit 2
      ;;
  esac
done

echo "[1/6] Installing systemd user units -> ${SYSTEMD_DST}"
mkdir -p "${SYSTEMD_DST}"
for unit in "${REPO_DIR}"/systemd/*; do
  install -m 0644 "${unit}" "${SYSTEMD_DST}/$(basename "${unit}")"
done
systemctl --user daemon-reload || true
if [[ "${ENABLE_UNITS}" -eq 1 ]]; then
  systemctl --user enable oa-lease.service oa-voice.service omarchy-automation.service ptts-server.service || true
fi

echo "[2/6] Installing PipeWire WebRTC AEC3 config -> ${PW_DST}/60-oa-echo-cancel.conf"
mkdir -p "${PW_DST}"
install -m 0644 "${REPO_DIR}/pipewire/60-oa-echo-cancel.conf" "${PW_DST}/60-oa-echo-cancel.conf"
if [[ "${RESTART_PIPEWIRE}" -eq 1 ]]; then
  systemctl --user restart pipewire pipewire-pulse wireplumber || true
fi

echo "[3/6] Installing skill symlinks"
mkdir -p "$HOME/.agents/skills" "$HOME/.claude/skills"
ln -sfn "${REPO_DIR}" "$HOME/.agents/skills/omarchy-automation"
ln -sfn "${REPO_DIR}" "$HOME/.claude/skills/omarchy-automation"

echo "[4/6] Checking oa CLI symlink -> ${BIN_DIR}/oa"
mkdir -p "${BIN_DIR}"
if [[ -e "${BIN_DIR}/omarchy-automation" ]]; then
  ln -sfn "${BIN_DIR}/omarchy-automation" "${BIN_DIR}/oa"
else
  echo "  note: ${BIN_DIR}/omarchy-automation not found yet; run 'uv run python scripts/cli.py setup' or install wrapper first."
fi

echo "[5/6] Wayscriber clean-overlay config"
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

echo "[6/6] Omarchy shell HUD plugin"
if [[ "${SYNC_PLUGIN}" -eq 1 ]]; then
  "${REPO_DIR}/ui/omarchy-shell-plugin/sync.sh"
else
  mkdir -p "${XDG_CONFIG_HOME:-$HOME/.config}/omarchy/plugins"
  ln -sfn "${REPO_DIR}/ui/omarchy-shell-plugin" "${XDG_CONFIG_HOME:-$HOME/.config}/omarchy/plugins/archer.oa-hud"
  echo "  linked archer.oa-hud (pass --sync-plugin to restart omarchy-shell)"
fi

echo ""
echo "Done. Optional manual step: add Hyprland layer rule from docs/INSTALL.md (omarchy-automation-plugin.lua)."
if [[ "${RESTART_PIPEWIRE}" -eq 0 ]]; then
  echo "To activate full-duplex echo cancellation now: systemctl --user restart pipewire pipewire-pulse wireplumber"
fi
