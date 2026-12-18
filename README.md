# Omarchy Automation

Automate an Omarchy desktop: manage windows with Hyprland, and click, drag, or type with `ydotool` and `wtype`.

## Install

```sh
npx skills add 1bharath-yadav/omarchy-automation
```

The skill uses `scripts/omarchy-automation` as the primary AXI interface for Omarchy window/workspace commands. It discovers routes from Omarchy and prints compact TOON output; `ydotool` and `wtype` handle pointer and text input. Native `omarchy --help` is a fallback when the wrapper lacks a route.
