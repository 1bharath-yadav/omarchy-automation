"""AT-SPI accessibility client supporting ``@ref`` handles and ``--expected-epoch`` verification."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import time
from typing import Any, Optional

WORKER = str(Path(__file__).resolve().parent / "_atspi_worker.py")
SYSTEM_PYTHON = os.environ.get("LINUX_AUTOMATION_SYSTEM_PYTHON", "/usr/bin/python3")


class AtspiError(RuntimeError):
    """Raised when the AT-SPI worker fails or times out."""


def _call_worker(action: str, **kwargs) -> Any:
    payload = json.dumps(kwargs) if kwargs else "{}"
    try:
        proc = subprocess.run(
            [SYSTEM_PYTHON, WORKER, action, payload],
            capture_output=True,
            text=True,
            timeout=10,
        )
    except FileNotFoundError:
        raise AtspiError(f"system python not found at {SYSTEM_PYTHON}")
    except subprocess.TimeoutExpired:
        raise AtspiError(f"worker timed out on action {action!r}")

    if proc.returncode != 0:
        raise AtspiError(f"worker exited {proc.returncode} on {action!r}: {proc.stderr.strip()}")
    out = proc.stdout.strip()
    if not out:
        raise AtspiError(f"worker returned no output for {action!r}")
    try:
        return json.loads(out.splitlines()[-1])
    except json.JSONDecodeError as e:
        raise AtspiError(f"worker returned non-JSON for {action!r}: {e}")


def parse_ref(ref: str) -> dict[str, Any]:
    """Parse ``a:<boot_nonce>:<window_epoch>:<node_seq>`` ref tokens."""
    parts = ref.strip().split(":")
    if len(parts) != 4 or parts[0] != "a":
        raise ValueError(f"invalid AT-SPI @ref format {ref!r}; expected a:<nonce>:<w_epoch>:<seq>")
    return {
        "ref": ref.strip(),
        "boot_nonce": parts[1],
        "window_epoch": int(parts[2]),
        "seq": int(parts[3]),
    }


def check_available() -> dict[str, Any]:
    try:
        return _call_worker("check")
    except AtspiError as e:
        return {
            "gi_repository_atspi": False,
            "import_error": str(e),
            "toolkit_accessibility_enabled": None,
            "session_a11y_switch": None,
            "desktop_app_count": None,
            "notes": [f"worker unreachable: {e}"],
        }


def session_switch(state: str = "status") -> dict[str, Any]:
    return _call_worker("switch", state=state)


def list_applications() -> list[dict[str, Any]]:
    return _call_worker("apps")


def get_tree(app_name: Optional[str] = None, max_depth: int = 6) -> list[dict[str, Any]]:
    return _call_worker("tree", app=app_name, max_depth=max_depth)


def find(
    app_name: Optional[str] = None,
    role: Optional[str] = None,
    name_contains: Optional[str] = None,
    max_depth: int = 16,
) -> list[dict[str, Any]]:
    return _call_worker("find", app=app_name, role=role, name=name_contains, max_depth=max_depth)


def act_worker(
    op: str = "click",
    *,
    path: list[int] | None = None,
    app: str | None = None,
    role: str | None = None,
    name: str | None = None,
    text: str | None = None,
    expected: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return _call_worker("act", op=op, path=path, app=app, role=role, name=name, text=text, expected=expected)


def read_worker(
    *,
    path: list[int] | None = None,
    app: str | None = None,
    role: str | None = None,
    name: str | None = None,
    expected: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return _call_worker("get_text", path=path, app=app, role=role, name=name, expected=expected)


def wait_for(
    app_name: Optional[str] = None,
    role: Optional[str] = None,
    name_contains: Optional[str] = None,
    timeout: float = 10.0,
    poll_interval: float = 0.3,
) -> Optional[dict]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            matches = find(app_name=app_name, role=role, name_contains=name_contains)
        except AtspiError:
            matches = []
        if matches:
            return matches[0]
        time.sleep(poll_interval)
    return None
