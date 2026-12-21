"""Lightweight stdlib client for the oa-lease.service rolling 15-minute session socket."""

from __future__ import annotations

import json
import os
import socket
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
