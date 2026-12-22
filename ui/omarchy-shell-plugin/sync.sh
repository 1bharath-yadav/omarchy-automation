#!/usr/bin/env bash
set -euo pipefail

PLUGIN_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PLUGIN_DEST="${HOME}/.config/omarchy/plugins/archer.oa-hud"

mkdir -p "$(dirname "${PLUGIN_DEST}")"
if [[ -d "${PLUGIN_DEST}" && ! -L "${PLUGIN_DEST}" ]]; then
  rm -rf "${PLUGIN_DEST}"
fi
ln -sfn "${PLUGIN_DIR}" "${PLUGIN_DEST}"

omarchy-restart-shell
for _ in $(seq 1 10); do
  if omarchy-shell shell ping >/dev/null 2>&1; then
    echo "synced: ${PLUGIN_DEST} -> ${PLUGIN_DIR}"
    exit 0
  fi
  sleep 0.5
done

echo "error: omarchy-shell did not respond after restart" >&2
exit 1
