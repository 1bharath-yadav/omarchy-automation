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
  Control the live Omarchy Hyprland desktop deterministically via Omarchy CLI routes
  and non-AT-SPI visual screen grounding (`observe` / `act` with safety gates and
  `Esc`x2 abort). Use for focusing or tiling windows, clicking UI targets by ID or
  grid cell, typing or pasting text, and running Hyprland desktop workflows.
---

# Omarchy Automation (`oa`)

**STRICT RULE:** Always use `oa` (symlinked to `omarchy-automation`) or native `omarchy` commands instead of raw `hyprctl`, and NEVER use AT-SPI/accessibility APIs.

## Session Preflight (Read First on Fresh Agents)

If your harness only loaded `SKILL.md` (without global agent instructions):
- **Recall user preferences & app quirks:** Run `~/.agents/scripts/mem-recall "<app or task>"` (if present) or read `~/.agents/memories/preferences.md`, `~/.agents/memories/mistakes.md`, `~/.agents/memories/workflows.md`, and `~/.agents/AGENTS.md`.
- **Inspect runtime rules & readiness:** Run `oa safety rules` (`~/.config/omarchy-automation/rules.toml` for `deny_apps`, `patterns`, `action_speed`, `[apps.<name>]`) and `oa setup --check` (cold-start bootstrap & full env details: [references/bootstrap-and-memory.md](references/bootstrap-and-memory.md)).
- **Persist newly verified preferences/quirks:** Run `~/.agents/scripts/mem-log --cat <pref|app|mistake|workflow> --scope <global|repo> --rule "..." --evidence "..."`.

Use native `omarchy` commands directly whenever a fast, deterministic route exists:

- Focus or launch apps: `omarchy hyprland focus app <app>`, `omarchy launch or focus <pattern>` (Chrome binary is `google-chrome-stable`)
- Spotlight quick-launcher (`Alt+a`): `oa act press --key "Alt+a"` (or `omarchy-shell shell toggle io.github.maajix.spotlight '{}'`) opens Omarchy Spotlight (Raycast-style search for apps, Omarchy commands, actions, and plugins)—type query + `Return` instead of hunting menus
- Manage layouts: `omarchy hyprland window tile|minimize|pop|tiled fullscreen toggle`, `omarchy hyprland workspace layout toggle`
- Paste long text quickly: `omarchy clipboard paste text --universal "<text>"`
- Discover every native route: `oa commands --group <group>`

**Batching rule (critical for fluid execution):** After an initial `oa observe`, write **one longer deterministic script** (`oa act run --stdin`, `oa annotate run --stdin`, or a Python/bash script combining `oa`, `omarchy`, and concurrent background `tts-say` + `oa annotate run` drawing steps) instead of issuing one CLI turn per click. Synchronize steps with `wait_text`, `--until-stable`, or `--wait-change` so multi-step desktop workflows execute continuously without inter-turn LLM delays.

Use `oa` (`omarchy-automation`) for workspace/window control, non-AT-SPI GUI targeting, and safety-gated pointer/key input:

```sh
oa windows
oa workspace 9
oa window move --workspace 9 --window 0x...
oa window focus --window 0x...
oa window close --window 0x...
oa observe --ascii
oa observe --find "Chart" --region C2:H8
oa observe --wait-change --timeout-ms 2000
oa observe --until-stable --stable-ms 300 --blink-tiles 1
oa observe --crop 14
oa observe --crop F2 --crop-only        # ~160-240ms 512x512 PNG crop without OCR/YOLO
oa observe --crop F2 --crop-only --with-overlays  # keep Wayscriber overlay visible in proof crop
oa act click --target 14 --observe
oa act click --target 14 --speed balanced --expect-change
oa act drag --from id:14 --to cell:F4 --speed deliberate
oa act scroll --dir down --steps 4 --target 14
oa act type --target 15 --text "query"   # auto-pastes formulas/edge-spaces
oa act paste --target 15 --text "=SUM(A1:A5)"
oa act press --key "Ctrl+Shift+C"
oa act run --observe --stdin <<'EOF'
{"steps":[{"action":"click","target":14},{"action":"wait_text","text":"Ready","timeout_ms":1500},{"action":"paste","target":15,"text":"=SUM(A1:A5)"},{"action":"press","key":"Return"}]}
EOF
oa act click --target 14 --restore-focus
oa daemon steer --text "pick the second column instead"
oa audit tail -n 20
oa audit compile --app genoffice --since-min 15 --out /tmp/macro.json
oa annotate box --target 14
oa annotate arrow --target 14
oa annotate text --target 14 --text "Click here"
oa annotate path --d "M 0 0 C 40 0 60 60 100 60" --target 14
oa annotate paste --image /tmp/chart.png --cell D4
oa annotate run --stdin <<'EOF'
{"coord_space":"norm","anchor":"cell:C3","ops":[{"op":"style","color":"yellow"},{"op":"box","from":[0.05,0.05],"to":[0.95,0.95]},{"op":"arrow","from":[0.1,0.9],"to":[0.6,0.5]},{"op":"text","xy":[0.5,0.9],"text":"Label"}]}
EOF
oa annotate clear
oa annotate hide
```

`annotate run` op keys: `box|circle|line|arrow` use `from`/`to`; `text|sticky` use `xy`/`text`; `poly` uses `center`/`radius`/`sides` (or `points`); `path` uses `d`; `paste` uses `image` (+ `xy`); `style` uses `color`.

## Grounding & Safety Rules

- Never guess raw `(x, y)` coordinates when `observe` can assign `[ID]` targets (`clickable_text`, `icon` with neighbor hints) or `A1..H8` cells; use `--crop <id|cell>` for a native `512x512` close-up on ambiguous icon clusters.
- Destructive actions trigger a visual Wayscriber reticle + `omarchy-hud` confirmation (`cancelled_by_user` is final); `[gate] deny_apps`/`deny_titles` block privacy zones, active focus drift returns `focus_drift`, and 3 consecutive `0`-change actions trip `circuit_breaker`.
- Pressing `Esc` twice (`<=400ms`), `SUPER+SHIFT+ESCAPE`, or `omarchy-automation daemon abort` aborts (`aborted_by_user`); physical input, HUD **Stop**, `omarchy-automation daemon interrupt`, or `daemon steer` interrupts (`interrupted_by_user` + `steering_note`).

## Companion Stack & References (Load on Demand)

- **Bootstrap, Memory, Hardware (`Iris Xe` OpenVINO, `uv` 3.12/3.13) & `rules.toml`:** [references/bootstrap-and-memory.md](references/bootstrap-and-memory.md)
- **Desktop HUD (`status`, `checklist`, `confirm`, `select`, `task`):** `~/.agents/skills/omarchy-hud/SKILL.md` (`omarchy-hud`)
- **Omarchy OS / Hyprland Routes & Customization:** `~/.agents/skills/omarchy/SKILL.md` (`omarchy`)
- **2D/3D Visual Explainers & Local Phonon TTS:** `~/.agents/skills/omaviz/SKILL.md` (`omaviz-build`) & `tts-say "<text>"` (WAV playback via `:8880`; never `--stream`)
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
