# Omarchy Automation

An agent skill for configuring an installed Omarchy desktop, plus a small AXI-style command browser that discovers and invokes Omarchy's native CLI instead of duplicating its behavior.

## Install the skill

```sh
npx skills add 1bharath-yadav/omarchy-automation
```

## Use the command browser

Requires Omarchy and Python 3. Run `scripts/omarchy-automation` from this checkout:

```sh
scripts/omarchy-automation                 # compact live command/group overview
scripts/omarchy-automation commands --group hyprland
scripts/omarchy-automation commands --fields route,summary,args
scripts/omarchy-automation run "omarchy hyprland window tile"
```

Use `omarchy --help` for all Omarchy-related command discovery. The browser reads `omarchy commands --json`; native commands remain the source of truth. `--json` selects JSON output; TOON is the default.

This project supports end-user customization of Omarchy. It does not replace Omarchy's native commands or cover Omarchy source development.
