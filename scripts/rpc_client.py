"""Lightweight stdlib UNIX socket client and daemon lifecycle helpers for cli.py."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import uuid
from pathlib import Path
from typing import Any

from lease_client import stop_lease, wake_lease


def daemon_socket_path() -> Path:
    runtime = os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    return Path(runtime) / "omarchy-automation.sock"


class DaemonUnavailableError(RuntimeError):
    """Raised when the local daemon socket is missing or unreachable."""


class RpcCallError(RuntimeError):
    def __init__(self, code: str, message: str, help_cmd: str | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.help_cmd = help_cmd


def rpc_call(method: str, params: dict[str, Any] | None = None, *, timeout: float = 15.0, sock_path: Path | None = None) -> dict[str, Any]:
    target = sock_path or daemon_socket_path()
    if not target.exists():
        raise DaemonUnavailableError("daemon not running")
    req = {"id": uuid.uuid4().hex[:8], "method": method, "params": params or {}}
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(timeout)
            client.connect(str(target))
            client.sendall((json.dumps(req, separators=(",", ":")) + "\n").encode("utf-8"))
            line = client.makefile("r", encoding="utf-8").readline()
    except OSError as exc:
        raise DaemonUnavailableError(f"daemon socket error: {exc}") from exc

    if not line:
        raise RpcCallError("empty_reply", "daemon closed connection without replying")
    resp = json.loads(line)
    if not resp.get("ok"):
        err = resp.get("error") or {}
        raise RpcCallError(str(err.get("code") or "error"), str(err.get("message") or "RPC failed"), err.get("help"))
    return dict(resp.get("result") or {})


def start_daemon_background(sock_path: Path | None = None) -> int:
    try:
        wake_lease()
        return 0
    except (FileNotFoundError, RuntimeError, OSError):
        target = sock_path or daemon_socket_path()
        if target.exists():
            try:
                rpc_call("safety_status", timeout=1.0, sock_path=target)
                return 0
            except (DaemonUnavailableError, RpcCallError):
                pass
        proc = subprocess.run(["systemctl", "--user", "start", "oa-session.target"], capture_output=True, text=True, check=False)
        if proc.returncode != 0:
            raise DaemonUnavailableError((proc.stderr or proc.stdout).strip() or "failed to start oa-session.target") from None
        return 0


def stop_daemon() -> bool:
    if stop_lease():
        return True
    proc = subprocess.run(["systemctl", "--user", "stop", "oa-session.target"], capture_output=True, text=True, check=False)
    return proc.returncode == 0
