"""AXI §7 ambient session hook installer/repairer and SKILL.md sync validator."""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
from typing import Any

import axi_format

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_BIN = REPO_ROOT / "scripts" / "linux-automation"
SKILL_MD = REPO_ROOT / "SKILL.md"

EXPECTED_CLI_SUBCOMMANDS = (
    "doctor",
    "a11y",
    "browser",
    "window",
    "workspace",
    "monitor",
    "rule",
    "screenshot",
    "ocr",
    "clipboard",
    "mouse",
    "keyboard",
    "wait_for",
    "notify",
    "launch",
    "learn",
    "setup",
)


def resolve_portable_command(bin_path: Path | None = None) -> str:
    """Return ``linux-automation`` if PATH resolves to the current binary, else collapsed path."""
    target = (bin_path or DEFAULT_BIN).resolve()
    on_path = shutil.which("linux-automation")
    if on_path:
        try:
            if Path(on_path).resolve() == target:
                return "linux-automation"
        except OSError:
            pass
    return axi_format.collapse_home(target)


def _hook_shell_command(cmd_bin: str) -> str:
    return f"{cmd_bin} --autostart"


def _install_claude(base_dir: Path, hook_cmd: str) -> dict[str, Any]:
    settings_path = base_dir / "settings.json"
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    data: dict[str, Any] = {}
    if settings_path.exists():
        try:
            loaded = json.loads(settings_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data = loaded
        except json.JSONDecodeError:
            data = {}

    hooks = data.setdefault("hooks", {})
    session_start = hooks.setdefault("SessionStart", [])
    status = "unchanged"
    found_idx: int | None = None

    for idx, entry in enumerate(session_start):
        if not isinstance(entry, dict):
            continue
        inner = entry.get("hooks")
        if isinstance(inner, list):
            for h in inner:
                if isinstance(h, dict) and "linux-automation" in str(h.get("command", "")):
                    found_idx = idx
                    if h.get("command") != hook_cmd:
                        h["command"] = hook_cmd
                        status = "repaired"
                    break
        elif "linux-automation" in str(entry.get("command", "")):
            found_idx = idx
            if entry.get("command") != hook_cmd:
                entry["command"] = hook_cmd
                status = "repaired"
        if found_idx is not None:
            break

    if found_idx is None:
        session_start.append({"hooks": [{"type": "command", "command": hook_cmd}]})
        status = "installed"

    if status != "unchanged" or not settings_path.exists():
        settings_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return {"agent": "claude", "status": status, "path": axi_format.collapse_home(settings_path)}


def _install_codex(base_dir: Path, hook_cmd: str) -> dict[str, Any]:
    base_dir.mkdir(parents=True, exist_ok=True)
    hooks_path = base_dir / "hooks.json"
    config_path = base_dir / "config.toml"

    data: dict[str, Any] = {}
    if hooks_path.exists():
        try:
            loaded = json.loads(hooks_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data = loaded
        except json.JSONDecodeError:
            data = {}

    hooks = data.setdefault("hooks", {})
    session_start = hooks.setdefault("SessionStart", [])
    status = "unchanged"
    found = False

    for entry in session_start:
        if not isinstance(entry, dict):
            continue
        inner = entry.get("hooks")
        if isinstance(inner, list):
            for h in inner:
                if isinstance(h, dict) and "linux-automation" in str(h.get("command", "")):
                    found = True
                    if h.get("command") != hook_cmd:
                        h["command"] = hook_cmd
                        status = "repaired"
                    break
        elif "linux-automation" in str(entry.get("command", "")):
            found = True
            if entry.get("command") != hook_cmd:
                entry["command"] = hook_cmd
                status = "repaired"
        if found:
            break

    if not found:
        session_start.append({"hooks": [{"type": "command", "command": hook_cmd}]})
        status = "installed"

    if status != "unchanged" or not hooks_path.exists():
        hooks_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")

    # Ensure [features].hooks = true in config.toml
    toml_text = config_path.read_text(encoding="utf-8") if config_path.exists() else ""
    if "[features]" not in toml_text:
        prefix = (toml_text.rstrip() + "\n\n") if toml_text.strip() else ""
        config_path.write_text(prefix + "[features]\nhooks = true\n", encoding="utf-8")
        if status == "unchanged":
            status = "repaired"
    elif "hooks = true" not in toml_text:
        lines = toml_text.splitlines()
        out_lines: list[str] = []
        inserted = False
        for line in lines:
            out_lines.append(line)
            if line.strip() == "[features]" and not inserted:
                out_lines.append("hooks = true")
                inserted = True
        config_path.write_text("\n".join(out_lines) + "\n", encoding="utf-8")
        if status == "unchanged":
            status = "repaired"

    return {"agent": "codex", "status": status, "path": axi_format.collapse_home(hooks_path)}


def _install_opencode(base_dir: Path, hook_cmd: str) -> dict[str, Any]:
    plugin_dir = base_dir / "plugins"
    plugin_dir.mkdir(parents=True, exist_ok=True)
    plugin_path = plugin_dir / "linux-automation.js"
    escaped_cmd = hook_cmd.replace("\\", "\\\\").replace('"', '\\"')
    content = (
        "// Managed by `linux-automation setup` (AXI §7 ambient context plugin)\n"
        "import { execSync } from 'node:child_process';\n\n"
        "export const LinuxAutomationPlugin = async () => ({\n"
        "  'experimental.chat.system.transform': async (_input, output) => {\n"
        "    try {\n"
        f'      const state = execSync("{escaped_cmd}", {{ encoding: "utf8", timeout: 1500 }}).trim();\n'
        "      if (state) {\n"
        "        output.system.push(`<linux-automation-context>\n${state}\n</linux-automation-context>`);\n"
        "      }\n"
        "    } catch {}\n"
        "  },\n"
        "});\n"
    )
    if plugin_path.exists():
        existing = plugin_path.read_text(encoding="utf-8")
        if existing == content:
            status = "unchanged"
        else:
            plugin_path.write_text(content, encoding="utf-8")
            status = "repaired"
    else:
        plugin_path.write_text(content, encoding="utf-8")
        status = "installed"
    return {"agent": "opencode", "status": status, "path": axi_format.collapse_home(plugin_path)}


def install_hooks(
    target: str = "all",
    scope: str = "user",
    *,
    home_dir: Path | None = None,
    project_dir: Path | None = None,
    bin_path: Path | None = None,
) -> list[dict[str, Any]]:
    """Install or repair AXI §7 SessionStart hooks across supported agent harnesses."""
    home = Path(home_dir) if home_dir else Path(os.path.expanduser("~"))
    proj = Path(project_dir) if project_dir else Path.cwd()
    cmd_bin = resolve_portable_command(bin_path)
    hook_cmd = _hook_shell_command(cmd_bin)

    targets = ["claude", "codex", "opencode"] if target == "all" else [target]
    results: list[dict[str, Any]] = []
    for t in targets:
        if t == "claude":
            base = (home / ".claude") if scope == "user" else (proj / ".claude")
            results.append(_install_claude(base, hook_cmd))
        elif t == "codex":
            base = (home / ".codex") if scope == "user" else (proj / ".codex")
            results.append(_install_codex(base, hook_cmd))
        elif t == "opencode":
            base = (home / ".config" / "opencode") if scope == "user" else (proj / ".opencode")
            results.append(_install_opencode(base, hook_cmd))
    return results


def check_skill_sync(skill_path: Path | None = None) -> dict[str, Any]:
    """Verify SKILL.md documents all primary CLI subcommands without drift."""
    path = skill_path or SKILL_MD
    if not path.exists():
        return {"ok": False, "code": "skill_missing", "reason": f"{path} not found"}
    text = path.read_text(encoding="utf-8")
    missing = [sub for sub in EXPECTED_CLI_SUBCOMMANDS if f"linux-automation {sub}" not in text]
    if missing:
        return {
            "ok": False,
            "code": "skill_drift",
            "reason": f"SKILL.md is missing CLI documentation for: {', '.join(missing)}",
            "missing": missing,
        }
    return {"ok": True, "skill": axi_format.collapse_home(path), "subcommands_verified": len(EXPECTED_CLI_SUBCOMMANDS)}
