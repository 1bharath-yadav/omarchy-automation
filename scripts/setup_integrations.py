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

# Omarchy Automation

Use native `omarchy` commands directly whenever a fast, deterministic route exists—this avoids extra parsing turns and code overhead:

- Focus or launch apps: `omarchy hyprland focus app <app>`, `omarchy launch or focus <pattern>`
- Manage windows & layouts: `omarchy hyprland window tile|minimize|pop|tiled fullscreen toggle`, `omarchy hyprland workspace layout toggle`
- Paste long text quickly: `omarchy clipboard paste text --universal "<text>"`
- Discover every native route: `omarchy-automation commands --group <group>`

Use `omarchy-automation` for non-AT-SPI GUI targeting, coordinate grounding, and safety-gated pointer/key input:

```sh
omarchy-automation windows
omarchy-automation observe --ascii
omarchy-automation observe --crop 14
omarchy-automation act click --target 14
omarchy-automation act drag --from id:14 --to cell:F4
omarchy-automation act scroll --dir down --steps 4 --target 14
omarchy-automation act type --target 15 --text "query"
omarchy-automation act press --key "Ctrl+Shift+C"
omarchy-automation act run --stdin <<'EOF'
{"steps":[{"action":"click","target":14},{"action":"wait","ms":150},{"action":"type","target":15,"text":"query"},{"action":"press","key":"Return"}]}
EOF
omarchy-automation annotate box --target 14
omarchy-automation annotate arrow --target 14
omarchy-automation annotate text --target 14 --text "Click here"
omarchy-automation annotate path --d "M 0 0 C 40 0 60 60 100 60" --target 14
omarchy-automation annotate paste --image /tmp/chart.png --cell D4
omarchy-automation annotate run --stdin <<'EOF'
{"coord_space":"norm","anchor":"cell:C3","ops":[{"op":"style","color":"yellow"},{"op":"poly","center":[0.5,0.5],"radius":0.35,"sides":6},{"op":"text","xy":[0.5,0.9],"text":"Label"}]}
EOF
omarchy-automation annotate clear
omarchy-automation annotate hide
```

## Grounding & Safety Rules

- Never guess raw `(x, y)` coordinates when `observe` can assign `[ID]` targets (`clickable_text`, `icon` with neighbor hints) or `A1..H8` cells; use `--crop <id|cell>` for a native `512x512` close-up on ambiguous icon clusters.
- Destructive or consequential actions (`delete`, `remove`, `send`, `submit`, `publish`, `purchase`, `sudo`) trigger a desktop confirmation prompt; treat `cancelled_by_user` as final and do not retry without user instruction.
- Pressing `Esc` twice (`<=400ms`) or moving/typing physically aborts an active `act` run (`aborted_by_user`); emergency CLI abort: `omarchy-automation daemon abort`.
"""


def check_skill_md(skill_path: Path | None = None) -> bool:
    target = skill_path or (repo_root() / "SKILL.md")
    return target.is_file() and target.read_text(encoding="utf-8") == render_skill_md()


def write_skill_md(skill_path: Path | None = None) -> Path:
    target = skill_path or (repo_root() / "SKILL.md")
    target.write_text(render_skill_md(), encoding="utf-8")
    return target


def _upsert_json_hook(path: Path, cmd: str) -> bool:
    path.parent.mkdir(parents=True, exist_ok=True)
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    hooks = data.setdefault("hooks", {})
    entries = hooks.setdefault("SessionStart", [])
    desired = {"hooks": [{"type": "command", "command": cmd}]}
    if any(
        isinstance(item, dict)
        and any(isinstance(h, dict) and "omarchy-automation" in str(h.get("command", "")) for h in item.get("hooks", []))
        for item in entries
    ):
        updated = False
        for item in entries:
            if not isinstance(item, dict):
                continue
            for hook in item.get("hooks", []):
                if isinstance(hook, dict) and "omarchy-automation" in str(hook.get("command", "")) and hook.get("command") != cmd:
                    hook["command"] = cmd
                    updated = True
        if updated:
            path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        return updated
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
        changed = _upsert_json_hook(root / ".claude" / "settings.json", cmd)
        results["claude"] = "updated" if changed else "unchanged"
    if codex:
        c1 = _upsert_json_hook(root / ".codex" / "hooks.json", cmd)
        c2 = _enable_codex_hooks_toml(root / ".codex" / "config.toml")
        results["codex"] = "updated" if (c1 or c2) else "unchanged"
    if opencode:
        cfg = (home / ".config") if home is not None else Path(os.environ.get("XDG_CONFIG_HOME", root / ".config"))
        changed = install_opencode_plugin(cfg / "opencode" / "plugins" / "omarchy-automation.js", cmd)
        results["opencode"] = "updated" if changed else "unchanged"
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

    src = repo_root() / "systemd" / "omarchy-automation.service"
    dest = unit_dir / "omarchy-automation.service"
    shutil.copy2(src, dest)
    subprocess.run(["systemctl", "--user", "daemon-reload"], capture_output=True, check=False)
    proc = subprocess.run(["systemctl", "--user", "enable", "--now", "omarchy-automation.service"], capture_output=True, text=True, check=False)
    return {
        "unit": str(dest),
        "legacy_removed": str(legacy_removed).lower(),
        "enabled": "true" if proc.returncode == 0 else "false",
    }
