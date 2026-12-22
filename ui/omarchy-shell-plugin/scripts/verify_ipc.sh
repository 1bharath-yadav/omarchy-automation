#!/usr/bin/env bash
set -euo pipefail

[ "$(omarchy shell hud ping)" = "ok" ]

BEFORE_WIN="$(hyprctl activewindow -j | jq -r '.address // empty')"

omarchy-hud status --title "Pressing Search" --subtitle "search for Jev" --step 3 --total 5 >/dev/null
omarchy shell hud status | grep -q '"activeMode":"status"'

omarchy-hud checklist --title "Permissions needed" \
  --step-item "done:GPU: OpenVINO Iris Xe" \
  --step-item "pending:Display: Wayland capture" \
  --cta-label "Open Settings" >/dev/null
omarchy shell hud status | grep -q '"bannerText":"Permissions needed"'

SEL_REPLY="$(omarchy shell hud select '{"title":"Which Export?","options":[{"id":"top","label":"Top bar"},{"id":"side","label":"Sidebar"}]}')"
echo "$SEL_REPLY" | grep -q '"ok":true'
omarchy shell hud status | grep -q '"selectOpen":true'
[ "$(omarchy shell hud cancel "")" = "ok" ]

omarchy-hud task set --id site --source site --title "Island polish" --state ready --status-text "PR ready" >/dev/null
omarchy-hud task set --id api --source api --title "Rate-limit /chat" --state working >/dev/null
omarchy-hud hub open >/dev/null
omarchy shell hud status | grep -q '"hubOpen":true'
omarchy shell hud status | grep -q '"tasksCount":2'
omarchy-hud hub close >/dev/null
sleep 0.1

AFTER_WIN="$(hyprctl activewindow -j | jq -r '.address // empty')"
if [ -n "$BEFORE_WIN" ] && [ -n "$AFTER_WIN" ] && [ "$BEFORE_WIN" != "$AFTER_WIN" ]; then
  echo "focus mismatch: before=$BEFORE_WIN after=$AFTER_WIN" >&2
  exit 1
fi

PROMPT_REPLY="$(omarchy shell hud prompt '{"id":"verify_hud","subtitle":"verify","title":"Verify confirm?"}')"
echo "$PROMPT_REPLY" | grep -q '"ok":true'
[ "$(omarchy shell hud cancel verify_hud)" = "ok" ]

omarchy-hud task clear >/dev/null
omarchy-hud clear >/dev/null
omarchy shell hud status | grep -q '"activeMode":"hidden"'

echo "omarchy-hud IPC verified"
