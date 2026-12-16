"""Privacy-filtered Wayland clipboard operations."""

from __future__ import annotations

import subprocess

import hyprland
import privacy


def run_cmd(cmd_args: list[str], input_data=None) -> str:
    result = subprocess.run(cmd_args, input=input_data, capture_output=True, text=True)
    return result.stdout.strip() if result.returncode == 0 else ""


def copy_text(text: str) -> None:
    """Set Wayland clipboard without hanging on ``wl-copy`` background ownership."""
    proc = subprocess.Popen(
        ["wl-copy"],
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        proc.communicate(input=text.encode(), timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()


def paste_text_checked() -> dict:
    """Read clipboard while enforcing focused-window and secret privacy rules."""
    focused = hyprland.get_json("activewindow")
    text = run_cmd(["wl-paste"])
    blocked, reason = privacy.is_clipboard_sensitive(text, focused_client=focused)
    if blocked:
        return {"ok": False, "code": "privacy_blocked", "reason": reason, "text": ""}
    return {"ok": True, "text": text}


def paste_text() -> str:
    res = paste_text_checked()
    return res["text"] if res["ok"] else ""


def history_checked() -> dict:
    """Return cliphist entries with secret lines redacted."""
    focused = hyprland.get_json("activewindow")
    if focused and privacy.is_client_sensitive(focused):
        return {"ok": False, "code": "privacy_blocked", "reason": "focused window is privacy-blocked", "entries": []}
    raw = run_cmd(["cliphist", "list"])
    if not raw:
        return {"ok": True, "entries": []}
    entries: list[str] = []
    for line in raw.splitlines():
        blocked, _reason = privacy.is_clipboard_sensitive(line)
        entries.append("[withheld: secret]" if blocked else line)
    return {"ok": True, "entries": entries}


def clear_clipboard() -> None:
    run_cmd(["wl-copy", "-c"])
    run_cmd(["cliphist", "wipe"])
