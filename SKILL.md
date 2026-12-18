---
name: omarchy-automation
description: >-
  Configure and automate an installed Omarchy desktop. Use for Omarchy, Hyprland,
  keybindings, window rules, workspaces, monitors, themes, fonts, wallpapers, bar,
  dock, plugins, default apps, packages, system settings, power, language, screenshots,
  screen recording, reminders, and user-facing omarchy commands.
---

# Omarchy Automation

Operate an installed Omarchy desktop using its supported CLI and user configuration. This skill is for end-user customization, not Omarchy source development.

## Command discovery

Use `omarchy --help` as the first discovery step for every Omarchy-related task or command. Then inspect the relevant command's own help before using it:

```bash
omarchy --help
omarchy commands
omarchy commands --json
omarchy <group> --help
omarchy <group> <action> --help
```

Read the relevant user configuration before editing it. Prefer a supported Omarchy command when one directly provides the requested change. Use the narrowest applicable command or edit, then verify the resulting state.

The optional `scripts/omarchy-automation` helper lists routes from `omarchy commands --json` in compact TOON by default, or JSON with `--json`. It is a thin command browser/dispatcher, not a parallel implementation of Omarchy behavior. Use `omarchy <route> --help` for authoritative argument and safety guidance.

## Configuration safety

- Make user customizations in `~/.config/` or another documented user-owned location.
- Never edit `/usr/share/omarchy/`; package updates overwrite it. Reading files there to understand defaults is fine.
- Before changing a config file, inspect the current contents. Preserve unrelated user settings.
- Validate Hyprland changes with `hyprctl reload` and `hyprctl configerrors` when safe. Verify shell, theme, and application changes with the relevant `omarchy` status or query command.
- Do not reset or reinstall configuration, remove user data, reboot, log out, or run other destructive actions without explicit user approval.
- Do not install packages or change system-wide settings unless the user asked for that change. Use Omarchy's curated installer where applicable.
- For diagnostics, run `omarchy-debug --no-sudo --print`.

## Common task areas

Use the native command groups and their help for Hyprland windows, workspaces, monitors, shell/bar/dock/plugins, themes/fonts/backgrounds, apps/packages/defaults, system settings, reminders, captures, and automation hooks. Do not add a wrapper script for a behavior Omarchy already provides.

```bash
omarchy hyprland --help
omarchy bar --help
omarchy dock --help
omarchy theme --help
omarchy default --help
omarchy install --help
omarchy hook --help
```

For changes not exposed by a native command, read the relevant user-owned configuration first and preserve unrelated settings. Follow the existing Omarchy Lua/config format rather than assuming generic Hyprland configuration.

## Resetting and recovery

`omarchy refresh <area>` replaces settings with defaults (and may restart a component). Do not run it unless the user explicitly requests a reset. `omarchy reinstall configs` and `omarchy reinstall` have broad effects and require explicit confirmation. Before a requested reset, inspect affected files and retain a backup when the command does not create one.

## Upstream development

This skill is for configuring an installed desktop. For Omarchy source changes, follow the project's contribution instructions instead; never treat packaged files as the development checkout.
