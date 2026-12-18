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

Use `omarchy --help` as the first discovery step for every Omarchy-related task or command. It lists the supported top-level groups and actions. Then inspect the relevant command's own help before using it:

```bash
omarchy --help
omarchy commands
omarchy commands --json
omarchy <group> --help
omarchy <group> <action> --help
```

Read the relevant user configuration before editing it. Prefer a supported Omarchy command when one directly provides the requested change. Use the narrowest applicable command or edit, then verify the resulting state.

## Avoiding duplicate automation

Omarchy's `omarchy hyprland` group already provides many window-manager, workspace, monitor, layout, and configuration operations. Inspect `omarchy --help` and `omarchy hyprland --help` before adding another script or CLI command for the same behavior.

When an existing automation project overlaps with a supported Omarchy command, prefer delegating to or wrapping that command instead of reimplementing its behavior. Keep one source of truth, preserve the existing interface and safety checks, and format the command's result into concise, structured agent-facing output. Remove a duplicate only after verifying that all of its callers and required behavior are covered; do not delete unrelated user tools.

## Configuration safety

- Make user customizations in `~/.config/` or another documented user-owned location.
- Never edit `/usr/share/omarchy/`; package updates overwrite it. Reading files there to understand defaults is fine.
- Before changing a config file, inspect the current contents. Preserve unrelated user settings.
- Validate Hyprland changes with `hyprctl reload` and `hyprctl configerrors` when safe. Verify shell, theme, and application changes with the relevant `omarchy` status or query command.
- Do not reset or reinstall configuration, remove user data, reboot, log out, or run other destructive actions without explicit user approval.
- Do not install packages or change system-wide settings unless the user asked for that change. Use Omarchy's curated installer where applicable; otherwise explain the package and command before running a privileged action.
- For privileged work in a visible terminal, use `sudo`. For GUI-only elevation, use `pkexec` with a concise reason immediately before the matching command. Never wrap commands that already elevate themselves.
- For diagnostics, run `omarchy-debug --no-sudo --print`.

## Common tasks

### Hyprland window manager

Configuration is split across files such as `~/.config/hypr/bindings.lua`, `rules.lua`, `monitors.lua`, `input.lua`, and `looknfeel.lua`. Inspect the actual files before choosing a change. Omarchy uses Lua helpers; follow their existing style rather than assuming a plain Hyprland configuration.

```bash
omarchy hyprland --help
omarchy hyprland monitor --help
hyprctl configerrors
```

For new keybindings, check for conflicts first. Use the existing `o.bind`, `o.rebind`, or `hl.bind` patterns as appropriate. Window rules belong in the user rules configuration and should be scoped to the intended window class or title.

### Shell, bar, dock, and plugins

The shell is configured through `~/.config/omarchy/shell.json` and user-owned plugin/config locations. Use the supported commands for built-in options, and inspect the installed format before editing custom settings.

```bash
omarchy bar --help
omarchy dock --help
omarchy plugin --help
omarchy restart shell
```

Clone a built-in plugin before customizing it. Never modify the packaged copy.

### Themes, fonts, and backgrounds

Use Omarchy's theme and font commands for available choices. Put custom theme overlays under `~/.config/omarchy/themes/<name>/`; do not modify stock theme files. Wallpapers should be user-selected files in a user-owned location.

```bash
omarchy theme --help
omarchy font --help
omarchy icons --help
```

### Apps, packages, and defaults

Check the command help and curated app choices before installing or changing defaults. Use `omarchy default` for supported default apps, `omarchy install` for curated software, and `omarchy pkg` only when the curated installer does not apply. State package/system changes and any required elevation clearly.

```bash
omarchy default --help
omarchy install --help
omarchy pkg --help
omarchy webapp --help
omarchy tui --help
```

### System settings and reminders

Use the supported command groups for language, power, idle behavior, night light, and other system settings. Put desktop-wide environment variables in `~/.config/uwsm/env.d/`; shell-only variables belong in the user's shell configuration.

```bash
omarchy toggle --help
omarchy language --help
omarchy powerprofiles --help
omarchy reminder show
```

A reminder can be set with `omarchy reminder <minutes> "<message>"`. Do not clear reminders unless requested.

### Captures and automation hooks

Use Omarchy's capture and hook commands where available. Before enabling a hook, inspect what it runs and when it triggers. Keep custom scripts in user-owned paths, and avoid putting secrets in hook contents or logs.

```bash
omarchy capture --help
omarchy hook --help
```

## Resetting and recovery

`omarchy refresh <area>` replaces settings with defaults (and may restart a component). Do not run it unless the user explicitly requests a reset. `omarchy reinstall configs` and `omarchy reinstall` have broad effects and require explicit confirmation. Before a requested reset, inspect the affected files and retain a backup when the tool does not already create one.

## Upstream development

This skill is for configuring an installed desktop. For Omarchy source changes, follow the project's contribution instructions instead; never treat packaged files as the development checkout.
