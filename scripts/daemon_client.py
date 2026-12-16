"""Unix socket NDJSON client for ``linux-automationd``."""

from __future__ import annotations

import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
from typing import Any, Optional


def socket_path() -> Path:
    """Return ``$XDG_RUNTIME_DIR/linux-automation.sock``."""
    xdg_runtime = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    return Path(xdg_runtime) / "linux-automation.sock"


class DaemonUnavailableError(RuntimeError):
    """Raised when ``linux-automation.sock`` is absent or unreachable."""


def call(
    op: str,
    params: dict[str, Any] | None = None,
    *,
    expected_epoch: str | None = None,
    lease_id: str | None = None,
    timeout: float = 8.0,
    autostart: bool = False,
) -> dict[str, Any]:
    """Send a synchronous NDJSON RPC request to ``linux-automation.sock``."""
    sock_file = socket_path()
    if not sock_file.exists() and autostart:
        ensure_running(timeout=2.5)
    if not sock_file.exists():
        raise DaemonUnavailableError(
            "linux-automationd is not running (run: systemctl --user start linux-automation.service)"
        )

    req_id = f"cli_{int(time.time() * 1000)}_{os.getpid()}"
    req: dict[str, Any] = {
        "id": req_id,
        "op": op,
        "params": params or {},
    }
    if expected_epoch is not None:
        req["expected_epoch"] = expected_epoch
    if lease_id is not None:
        req["lease_id"] = lease_id

    wire = (json.dumps(req, ensure_ascii=False) + "\n").encode("utf-8")
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(timeout)
            s.connect(str(sock_file))
            s.sendall(wire)
            buf = b""
            while True:
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    if not line.strip():
                        continue
                    msg = json.loads(line.decode("utf-8"))
                    if "event" in msg and "id" not in msg:
                        continue
                    if msg.get("id") == req_id or "ok" in msg:
                        return msg
                chunk = s.recv(65536)
                if not chunk:
                    break
                buf += chunk
    except DaemonUnavailableError:
        raise
    except (OSError, json.JSONDecodeError) as e:
        raise DaemonUnavailableError(
            f"linux-automationd socket unreachable ({e}; run: systemctl --user start linux-automation.service)"
        )
    raise DaemonUnavailableError("linux-automationd closed connection without responding")


def daemon_alive(timeout: float = 0.6) -> Optional[dict[str, Any]]:
    """Return ``health`` payload if ``linux-automationd`` answers, else ``None``."""
    try:
        resp = call("health", timeout=timeout)
        return resp.get("data") if resp.get("ok") else None
    except DaemonUnavailableError:
        return None


def ensure_running(timeout: float = 2.5) -> bool:
    """Try systemd user unit first, then spawn detached ``daemon.py``, waiting for health."""
    if daemon_alive(timeout=0.4) is not None:
        return True
    subprocess.run(
        ["systemctl", "--user", "start", "linux-automation.service"],
        capture_output=True, text=True, check=False,
    )
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if daemon_alive(timeout=0.3) is not None:
            return True
        time.sleep(0.1)

    daemon_py = Path(__file__).resolve().parent / "daemon.py"
    sys_py = os.environ.get("LINUX_AUTOMATION_SYSTEM_PYTHON", "/usr/bin/python3")
    py_bin = sys_py if Path(sys_py).exists() else sys.executable
    subprocess.Popen(
        [py_bin, str(daemon_py)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if daemon_alive(timeout=0.3) is not None:
            return True
        time.sleep(0.1)
    return False
