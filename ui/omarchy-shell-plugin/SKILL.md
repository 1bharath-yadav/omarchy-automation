---
name: omarchy-hud
description: >-
  Multipurpose top-notch desktop HUD and AXI CLI (`omarchy-hud`) on Omarchy Hyprland.
  Use when any agent, service, or script needs desktop status/progress pills, step
  checklists, blocking Allow/Cancel confirmations, 1-4 keyboard option selection, or
  background task tiles.
---

# `omarchy-hud` CLI

Default stdout is Token-Oriented Object Notation (TOON); pass `--json` on any command for JSON.

```sh
omarchy-hud                                                           # inspect active mode & task tiles
omarchy-hud status --title "Working" --step 2 --total 5 --source app  # P3 status pill (default --ttl-ms 6000)
omarchy-hud status --title "Paused" --state paused --source app       # P3 paused takeover + Resume
omarchy-hud checklist --title "Preflight" --source app \
  --step-item "done:OpenVINO ready" \
  --step-item "active:Running checks" \
  --step-item "pending:Grant permission" \
  --cta-label "Open Settings" --wait-cta   # statuses: done|active|pending|error (default --ttl-ms 15000)
omarchy-hud confirm --subtitle "mail" --title "Send email?" --timeout-sec 30   # exit 0 allow, 1 cancel/timeout
omarchy-hud select --title "Pick target" --option "a:Save Draft" --option "b:Export PDF"  # exit 0 + choice
omarchy-hud task set --id build --source repo --title "Test run" --state working
omarchy-hud task done --id build         # removes task tile (separate from `clear --source`)
omarchy-hud task clear                   # removes all task tiles
omarchy-hud hub open | close | toggle
omarchy-hud clear --source app           # clears P3 status/checklist matching --source
```
