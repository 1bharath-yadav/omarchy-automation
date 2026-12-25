"""SessionStart hook installers, SKILL.md generator/checker, and systemd setup."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any


def repo_root() -> Path:
    return Path(__file__).resolve().parents[1]


def portable_command(fallback_bin: Path | None = None) -> str:
    target = (fallback_bin or (repo_root() / "scripts" / "omarchy-automation")).resolve()
    on_path = shutil.which("omarchy-automation")
    if on_path:
        resolved = Path(on_path).resolve()
        if resolved == target:
            return "omarchy-automation"
        try:
            if target.name in resolved.read_text(encoding="utf-8", errors="ignore"):
                return "omarchy-automation"
        except OSError:
            pass
    return str(target)


def render_skill_md() -> str:
    return """---
name: omarchy-automation
description: >-
  Control the live Omarchy Hyprland desktop through `oa` (`omarchy-automation`)
  and native `omarchy` routes. Use to observe screens (OCR, ASCII map, crops),
  click, drag, scroll, type, paste, press keys, batch GUI steps, manage windows
  and workspaces, draw screen overlays, or steer and abort active runs.
---

# Omarchy Automation (`oa`)

Use `oa` (`omarchy-automation`) and native `omarchy` routes for desktop control.
Notation: `{a|b}` = required choice, `[a|b]` = optional, `<x>` = value.

## Core Loop

1. **Focus/launch fast:** Focus running windows with `omarchy hyprland focus app <app>`. To open any app, command, or plugin, press `Super+x` (Spotlight), type + `Enter`.
2. **Ground:** Run `oa observe --ascii` (or `--find <q>`) to read element `<id>`s and `A1..H8` grid cells; add `--crop <id|cell> [--crop-only]` for a 512x512 close-up. If toolbar icons lack labels, run `oa observe --learn-icons` once to learn their tooltips into `icons.db`.
3. **Act & batch:** Pass `--observe` (or `--expect-change`) to verify in one call. For multi-step flows, send one JSON script via `oa act run --stdin` or `oa annotate run --stdin` synchronized with `wait_text`, `--until-stable`, or `--wait-change`.

## Core Commands

```bash
# Windows, workspaces & fast native routes
oa windows
oa workspace <n|name>
oa window {focus|move|close} [--window <addr>] [--workspace <n>] [--follow]
omarchy hyprland focus app <app>
oa act press --key Super+x # open Spotlight (apps/commands/plugins)
omarchy launch or focus <pattern>
omarchy hyprland window {tile|minimize|pop|tiled fullscreen toggle}
omarchy hyprland workspace layout toggle
omarchy clipboard paste text --universal "<s>"
oa commands [--group <g>]

# Screen grounding
oa observe [--window <addr>] [--ascii] [--find <q>] [--region A1:C4]
oa observe [--image|--som] [--img-format webp|png]   # opt-in privacy-masked visual fallback (<=1280x720)
oa observe {--wait-text <t>|--wait-change|--until-stable} [--timeout-ms <ms>]
oa observe --crop <id|cell> [--crop-only] [--with-overlays]
oa observe [--window <addr>] --learn-icons   # hover unlabeled icons -> cache tooltips

# Gated actions (click/dblclick also accept bare <id>; common flags: --observe --expect-change --restore-focus --speed fast|balanced|deliberate)
oa act {click|dblclick} {--target <id>|--cell <A1>|--xy <x,y>}
oa act drag --from {id:<n>|cell:<A1>|xy:<x,y>} --to {id:<n>|cell:<A1>|xy:<x,y>}
oa act scroll --dir {up|down|left|right} [--steps <n>] [--target <id>]
oa act {type|paste} {--text <s>|--stdin} [--target <id>]   # type: --raw | --guard [--select word|all] [--submit]; paste: --key <paste-chord>
oa act press --key <chord> [--target <id>]
oa act draw --shape circle|ellipse|rect|box|line|arrow|poly|polyline|pen|bezier|arc|path [--box <x,y,w,h>|--center <x,y> --radius <r>|--sides <n>|--points <json>|--from <loc> --to <loc>|--start <deg> --end <deg>|--d <svg>] [--speed fast|balanced|deliberate]   # direct canvas shapes (no Wayscriber)
oa act handwrite --text <s> [--box <x,y,w,h>] [--style tech|neat|script] [--align left|center|right] [--seed <n>] [--speed fast|balanced|deliberate]   # direct canvas strokes (no Wayscriber)
oa act math --latex <s> [--box <x,y,w,h>] [--style tech|neat|script] [--align left|center|right] [--speed fast|balanced|deliberate]
oa act run {--stdin|--file <p>} [--observe] [--restore-focus] [--speed fast|balanced|deliberate]

# Overlays (annotate run op keys: box|circle|line|arrow=from/to, text|sticky=xy/text, path=d, poly=center/radius/sides, paste=image, style=color)
oa annotate {box|circle|line|arrow} {--target <id>|--cell <A1>|--from <loc> --to <loc>}
oa annotate {text|sticky} {--target <id>|--cell <A1>} --text <s>
oa annotate run {--stdin|--file <p>}
oa annotate {clear|hide|freeze|undo|redo}

# Multi-agent swarm (herdr/tmux + isolated worktrees, visible on HUD)
oa swarm spawn --agent omp|codex --name <id> --task "<s>" [--worktree auto|git|treehouse|none] [--backend herdr|tmux]
oa swarm {ls|peek <id>|send <id> --text "<s>" [--wait]|keys <id> <k...>|wait [<id>] [--hud]|stop <id>|view set|clear|server start|status|link --from <a> --to <b>}

# Daemon & safety
oa daemon {status|start|stop|abort|interrupt|steer [--text <s>]}
oa safety {status|rules}
```

## Canonical Examples

```bash
oa workspace 9
oa act run --stdin <<< '{"steps":[{"action":"press","key":"Super+x"},{"action":"type","text":"GenOffice"},{"action":"press","key":"Enter"}]}'
oa observe --ascii --find "Submit"
oa act click --target 14 --observe --speed balanced
oa act run --observe --stdin <<< '{"steps":[{"action":"click","target":14},{"action":"wait_text","text":"Ready","timeout_ms":1500},{"action":"paste","target":15,"text":"=SUM(A1:A5)"},{"action":"press","key":"Enter"}]}'
oa annotate run --stdin <<< '{"coord_space":"norm","anchor":"cell:C3","ops":[{"op":"style","color":"yellow"},{"op":"box","from":[0.05,0.05],"to":[0.95,0.95]},{"op":"arrow","from":[0.1,0.9],"to":[0.6,0.5]},{"op":"text","xy":[0.5,0.9],"text":"Label"}]}'
```

## Safety & Pacing

- For visible/demo steps, use `--speed balanced` or `--speed deliberate` and type short inputs incrementally.
- Destructive actions prompt via visual reticle (`cancelled_by_user` is final); privacy rules live in `oa safety rules`, focus drift returns `focus_drift`, and 3 zero-change steps trip `circuit_breaker`.
- `Esc`x2 (`<=400ms`), `SUPER+SHIFT+ESCAPE`, or `oa daemon abort` aborts (`aborted_by_user`); physical input, `oa daemon interrupt`, or `oa daemon steer --text "..."` pauses with `interrupted_by_user`.

## References (Load on Demand)

- **Bootstrap, memory (`mem-recall`/`mem-log`), `rules.toml`, & hardware:** [references/bootstrap-and-memory.md](references/bootstrap-and-memory.md)
- **Omarchy OS routes & config:** `~/.agents/skills/omarchy/SKILL.md`
- **2D/3D explainers & TTS:** `~/.agents/skills/omaviz/SKILL.md` (`omaviz-build`) · `tts-say "<s>"`
- **More flags/subcommands:** `oa <cmd> --help` (`audit`, `run`, `setup`, `annotate path|paste|pen|marker|laser|eraser|board|setup-wayscriber`)
"""


def check_skill_md(skill_path: Path | None = None) -> bool:
    target = skill_path or (repo_root() / "SKILL.md")
    return target.is_file() and target.read_text(encoding="utf-8") == render_skill_md()


def write_skill_md(skill_path: Path | None = None) -> Path:
    target = skill_path or (repo_root() / "SKILL.md")
    target.write_text(render_skill_md(), encoding="utf-8")
    return target


def _upsert_json_hook(path: Path, cmd: str, *, matcher: str | None = None) -> bool:
    path.parent.mkdir(parents=True, exist_ok=True)
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    hooks = data.setdefault("hooks", {})
    raw_entries = hooks.setdefault("SessionStart", [])
    cleaned = [
        item
        for item in raw_entries
        if not (isinstance(item, dict) and any(isinstance(h, dict) and "linux-automation" in str(h.get("command", "")) for h in item.get("hooks", [])))
    ]
    changed = len(cleaned) != len(raw_entries)
    entries = hooks["SessionStart"] = cleaned
    desired: dict[str, Any] = {"hooks": [{"type": "command", "command": cmd}]}
    if matcher:
        desired["matcher"] = matcher
    if any(
        isinstance(item, dict)
        and any(isinstance(h, dict) and "omarchy-automation" in str(h.get("command", "")) for h in item.get("hooks", []))
        for item in entries
    ):
        for item in entries:
            if not isinstance(item, dict):
                continue
            if any(isinstance(h, dict) and "omarchy-automation" in str(h.get("command", "")) for h in item.get("hooks", [])):
                if matcher and item.get("matcher") != matcher:
                    item["matcher"] = matcher
                    changed = True
                for hook in item.get("hooks", []):
                    if isinstance(hook, dict) and "omarchy-automation" in str(hook.get("command", "")) and hook.get("command") != cmd:
                        hook["command"] = cmd
                        changed = True
        if changed:
            path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        return changed
    entries.append(desired)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return True


def _enable_codex_hooks_toml(config_toml: Path) -> bool:
    config_toml.parent.mkdir(parents=True, exist_ok=True)
    raw = config_toml.read_text(encoding="utf-8") if config_toml.is_file() else ""
    if "[features]" in raw:
        if "hooks = true" in raw:
            return False
        if "hooks = false" in raw:
            config_toml.write_text(raw.replace("hooks = false", "hooks = true"), encoding="utf-8")
            return True
        config_toml.write_text(raw.replace("[features]", "[features]\nhooks = true", 1), encoding="utf-8")
        return True
    suffix = "" if not raw or raw.endswith("\n") else "\n"
    config_toml.write_text(raw + suffix + "\n[features]\nhooks = true\n", encoding="utf-8")
    return True


def install_opencode_plugin(plugin_path: Path, cmd: str) -> bool:
    plugin_path.parent.mkdir(parents=True, exist_ok=True)
    content = (
        'import { execFileSync } from "node:child_process";\n'
        "export const OmarchyAutomationPlugin = async () => ({\n"
        '  "experimental.chat.system.transform": async (_input, output) => {\n'
        f'    try {{ output.system.push(execFileSync({json.dumps(cmd)}, [], {{ encoding: "utf8", timeout: 1500 }})); }} catch {{}}\n'
        "  },\n"
        "});\n"
    )
    if plugin_path.is_file() and plugin_path.read_text(encoding="utf-8") == content:
        return False
    plugin_path.write_text(content, encoding="utf-8")
    return True


def install_hooks(
    *,
    claude: bool = False,
    codex: bool = False,
    opencode: bool = False,
    home: Path | None = None,
) -> dict[str, str]:
    root = home or Path.home()
    if not (claude or codex or opencode):
        claude = codex = opencode = True
    cmd = portable_command()
    results: dict[str, str] = {}
    if claude:
        changed = _upsert_json_hook(root / ".claude" / "settings.json", cmd, matcher="startup|resume|compact")
        results["claude"] = "updated" if changed else "unchanged"
    if codex:
        c1 = _upsert_json_hook(root / ".codex" / "hooks.json", cmd)
        c2 = _enable_codex_hooks_toml(root / ".codex" / "config.toml")
        results["codex"] = "updated" if (c1 or c2) else "unchanged"
    if opencode:
        cfg = (home / ".config") if home is not None else Path(os.environ.get("XDG_CONFIG_HOME", root / ".config"))
        legacy_js = cfg / "opencode" / "plugins" / "linux-automation.js"
        legacy_removed = legacy_js.is_file() or legacy_js.is_symlink()
        if legacy_removed:
            legacy_js.unlink(missing_ok=True)
        changed = install_opencode_plugin(cfg / "opencode" / "plugins" / "omarchy-automation.js", cmd)
        results["opencode"] = "updated" if (changed or legacy_removed) else "unchanged"
    return results


def install_systemd(home: Path | None = None) -> dict[str, str]:
    root = home or Path.home()
    cfg = (home / ".config") if home is not None else Path(os.environ.get("XDG_CONFIG_HOME", root / ".config"))
    unit_dir = cfg / "systemd" / "user"
    unit_dir.mkdir(parents=True, exist_ok=True)
    legacy = unit_dir / "linux-automation.service"
    legacy_removed = False
    if legacy.exists() or legacy.is_symlink():
        subprocess.run(["systemctl", "--user", "disable", "--now", "linux-automation.service"], capture_output=True, check=False)
        legacy.unlink(missing_ok=True)
        legacy_removed = True

    for proxy_unit in ("ptts-proxy.socket", "ptts-proxy.service"):
        p_path = unit_dir / proxy_unit
        if p_path.exists() or p_path.is_symlink():
            subprocess.run(["systemctl", "--user", "disable", "--now", proxy_unit], capture_output=True, check=False)
            p_path.unlink(missing_ok=True)

    installed: list[str] = []
    for name in ("oa-warm.slice", "oa-session.target", "oa-lease.service", "oa-voice.service", "omarchy-automation.service", "ptts-server.service"):
        src = repo_root() / "systemd" / name
        if src.is_file():
            dest = unit_dir / name
            shutil.copy2(src, dest)
            installed.append(str(dest))

    subprocess.run(["systemctl", "--user", "disable", "omarchy-automation.service"], capture_output=True, check=False)
    subprocess.run(["systemctl", "--user", "daemon-reload"], capture_output=True, check=False)
    proc = subprocess.run(["systemctl", "--user", "enable", "--now", "oa-lease.service"], capture_output=True, text=True, check=False)
    return {
        "unit": str(unit_dir / "oa-lease.service"),
        "installed_count": str(len(installed)),
        "legacy_removed": str(legacy_removed).lower(),
        "enabled": "true" if proc.returncode == 0 else "false",
    }


def install_oa_hud_plugin(home: Path | None = None) -> dict[str, str]:
    """Symlink ui/omarchy-shell-plugin into ~/.config/omarchy/plugins/archer.oa-hud."""
    root = home or Path.home()
    cfg = (home / ".config") if home is not None else Path(os.environ.get("XDG_CONFIG_HOME", root / ".config"))
    plugins_dir = cfg / "omarchy" / "plugins"
    plugins_dir.mkdir(parents=True, exist_ok=True)
    src = (repo_root() / "ui" / "omarchy-shell-plugin").resolve()
    dest = plugins_dir / "archer.oa-hud"
    if dest.is_symlink() and dest.resolve() == src:
        return {"plugin": str(dest), "status": "unchanged"}
    if dest.is_symlink() or dest.is_file():
        dest.unlink()
    elif dest.is_dir():
        shutil.rmtree(dest)
    dest.symlink_to(src)
    return {"plugin": str(dest), "status": "linked"}


def install_hypr_rule(home: Path | None = None) -> dict[str, str]:
    root = home or Path.home()
    cfg = (home / ".config") if home is not None else Path(os.environ.get("XDG_CONFIG_HOME", root / ".config"))
    hypr_dir = cfg / "hypr"
    hypr_dir.mkdir(parents=True, exist_ok=True)
    rule_file = hypr_dir / "omarchy-hud.lua"
    content = (
        "-- Omarchy Agent HUD Quickshell overlay isolation rule.\n"
        "hl.layer_rule({\n"
        '    name = "omarchy-hud-overlay",\n'
        '    match = { namespace = "^omarchy-hud$" },\n'
        "    no_screen_share = true,\n"
        "    no_anim = true,\n"
        "    blur = false,\n"
        "})\n"
    )
    changed = not rule_file.is_file() or rule_file.read_text(encoding="utf-8") != content
    if changed:
        rule_file.write_text(content, encoding="utf-8")
    return {"rule_file": str(rule_file), "status": "updated" if changed else "unchanged"}
