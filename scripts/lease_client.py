"""Lightweight stdlib client for the oa-lease.service rolling 15-minute session socket."""

from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import time
from pathlib import Path
from typing import Any


def lease_socket_path() -> Path:
    runtime = os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    return Path(runtime) / "oa" / "lease.sock"


def _send_command(cmd: str, *, sock_path: Path | None = None, timeout: float = 1.0) -> str:
    target = sock_path or lease_socket_path()
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(timeout)
        client.connect(str(target))
        client.sendall((cmd.rstrip("\n") + "\n").encode("utf-8"))
        return client.makefile("r", encoding="utf-8").readline().strip()


def touch_lease(*, sock_path: Path | None = None, timeout: float = 0.05) -> bool:
    """Send a short-timeout PING to reset the 15-minute warm session lease; never raises."""
    target = sock_path or lease_socket_path()
    if not target.exists():
        return False
    try:
        return _send_command("PING", sock_path=target, timeout=timeout) == "OK"
    except OSError:
        return False


def wake_lease(*, sock_path: Path | None = None, timeout: float = 35.0) -> str:
    """Block until oa-lease.service brings oa-session.target to READY."""
    target = sock_path or lease_socket_path()
    if not target.exists():
        raise FileNotFoundError(f"lease socket missing: {target}")
    reply = _send_command("WAKE", sock_path=target, timeout=timeout)
    if not reply or reply.startswith("ERR"):
        raise RuntimeError(reply or "lease daemon closed connection without replying")
    return reply


def stop_lease(*, sock_path: Path | None = None, timeout: float = 20.0) -> bool:
    """Ask oa-lease.service to stop oa-session.target and transition state to COLD."""
    target = sock_path or lease_socket_path()
    if not target.exists():
        return False
    try:
        return _send_command("STOP", sock_path=target, timeout=timeout) == "OK"
    except OSError:
        return False


def lease_status(*, sock_path: Path | None = None, timeout: float = 1.0) -> dict[str, Any] | None:
    """Return compact lease status dict, or None when oa-lease.service is unreachable."""
    target = sock_path or lease_socket_path()
    if not target.exists():
        return None
    try:
        raw = _send_command("STATUS", sock_path=target, timeout=timeout)
        data = json.loads(raw) if raw else None
        return data if isinstance(data, dict) else None
    except (OSError, json.JSONDecodeError):
        return None


def _send_voice_cmd(cmd: str, *, sock_path: Path | None = None, timeout: float = 2.5) -> str | None:
    """Return 'ok', 'err', or None when voice.sock is missing or not yet accepting."""
    runtime = os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    target = sock_path or (Path(runtime) / "oa" / "voice.sock")
    if not target.exists():
        return None
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(timeout)
            client.connect(str(target))
            client.sendall((json.dumps({"cmd": cmd}) + "\n").encode("utf-8"))
            raw = client.makefile("r", encoding="utf-8").readline().strip()
        if not raw:
            return None
        return "ok" if ('"ok":true' in raw or '"ok": true' in raw) else "err"
    except OSError:
        return None


def _cancel_hex_capture(timeout: float = 1.5) -> None:
    """Run hex dictation cancel outside oa-voice's cgroup so systemd stop cannot kill it."""
    try:
        subprocess.run(
            ["hex", "dictation", "cancel"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        pass


def toggle_session(
    *,
    lease_sock: Path | None = None,
    voice_sock: Path | None = None,
    wait_voice_sec: float = 4.0,
) -> str:
    """Toggle warm session: COLD -> wake + start listening; WARM -> interrupt voice + stop."""
    st = (lease_status(sock_path=lease_sock) or {}).get("state")
    if st in ("WARM", "STARTING"):
        _send_voice_cmd("interrupt", sock_path=voice_sock, timeout=2.0)
        stop_lease(sock_path=lease_sock)
        return "stopped"
    wake_lease(sock_path=lease_sock)
    deadline = time.monotonic() + wait_voice_sec
    while time.monotonic() < deadline:
        res = _send_voice_cmd("start", sock_path=voice_sock, timeout=3.0)
        if res == "ok":
            return "listening"
        if res == "err":
            return "warm"
        time.sleep(0.05)
    return "warm"


def toggle_hud_hidden() -> bool:
    """Toggle global HUD visibility (SUPER+SHIFT+H) over hud.sock."""
    from hud_hub import publish_hud_event

    return publish_hud_event({"t": "hud_hidden", "toggle": True}, timeout=0.2)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="lease_client")
    parser.add_argument("action", choices=("toggle", "wake", "stop", "status", "toggle-hud"))
    args = parser.parse_args(argv)
    if args.action == "toggle-hud":
        print("toggled" if toggle_hud_hidden() else "offline")
        return 0
    if args.action == "toggle":
        print(toggle_session())
        return 0
    if args.action == "wake":
        print(wake_lease())
        return 0
    if args.action == "stop":
        return 0 if stop_lease() else 1
    print(json.dumps(lease_status() or {}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
