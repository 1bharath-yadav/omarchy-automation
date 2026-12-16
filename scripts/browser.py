"""Optional CDP browser CLI helper (deferred v1 surface)."""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import time

from _console import console


def _fallback_bins() -> tuple[str, ...]:
    home = Path.home()
    return (
        str(home / ".local/share/mise/shims/agent-browser"),
        str(home / ".openagents/nodejs/bin/agent-browser"),
    )


def resolve_agent_browser() -> str | None:
    found = shutil.which("agent-browser")
    if found:
        return found
    for candidate in _fallback_bins():
        if os.path.exists(candidate):
            return candidate
    return None


def run_agent_browser(args: list[str]) -> str:
    bin_path = resolve_agent_browser()
    if not bin_path:
        console.print("agent-browser binary not found!")
        return ""
    try:
        res = subprocess.run([bin_path, "--auto-connect", *args], capture_output=True, text=True, timeout=15)
        if res.returncode != 0:
            res = subprocess.run([bin_path, *args], capture_output=True, text=True, timeout=15)
        return res.stdout.strip()
    except subprocess.CalledProcessError as e:
        console.print(f"agent-browser error: {e.stderr}")
        return ""
    except Exception as e:
        console.print(f"agent-browser exception: {e}")
        return ""


def handle_cli(args) -> dict:
    if args.action == "status":
        return {"ok": True, "output": run_agent_browser(["snapshot"])}
    if args.action == "open":
        if not args.url:
            return {"ok": False, "code": "usage_error", "reason": "URL required (--url)"}
        return {"ok": True, "output": run_agent_browser(["open", args.url])}
    if args.action == "click":
        if not args.selector:
            return {"ok": False, "code": "usage_error", "reason": "--selector is required"}
        return {"ok": True, "output": run_agent_browser(["click", args.selector])}
    if args.action == "type":
        if not args.selector or args.text is None:
            return {"ok": False, "code": "usage_error", "reason": "--selector and --text are required"}
        return {"ok": True, "output": run_agent_browser(["fill", args.selector, args.text])}
    if args.action == "scroll":
        direction = getattr(args, "direction", None) or "down"
        px = str(getattr(args, "amount", None) or 500)
        return {"ok": True, "output": run_agent_browser(["scroll", direction, px])}
    if args.action == "extract":
        cmd = ["get", "text", args.selector] if args.selector else ["snapshot"]
        return {"ok": True, "output": run_agent_browser(cmd)}
    if args.action == "screenshot":
        out_path = getattr(args, "output", None)
        cmd = ["screenshot", out_path] if out_path else ["screenshot"]
        return {"ok": True, "output": run_agent_browser(cmd)}
    if args.action == "pdf":
        out_path = getattr(args, "output", None) or f"page_{int(time.time())}.pdf"
        return {"ok": True, "output": run_agent_browser(["pdf", out_path])}
    return {"ok": False, "code": "usage_error", "reason": f"unknown browser action {args.action}"}
