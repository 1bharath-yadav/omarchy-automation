"""Omarchy shell IPC bridge and atomic prompt result watcher for omarchy-hud CLI."""

from __future__ import annotations

import contextlib
import json
import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any


class HudIpcError(RuntimeError):
    def __init__(self, message: str, *, code: str = "ipc_error", help_cmd: str | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.help_cmd = help_cmd


RunnerFn = Callable[[list[str]], subprocess.CompletedProcess[str]]


def default_runner(argv: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(argv, capture_output=True, text=True, check=False, timeout=5.0)


def call_hud(
    method: str,
    arg: str | dict[str, Any] | None = None,
    *,
    runner: RunnerFn = default_runner,
) -> str:
    argv = ["omarchy-shell", "hud", method]
    if isinstance(arg, dict):
        argv.append(json.dumps(arg, separators=(",", ":")))
    elif arg is not None:
        argv.append(str(arg))
    try:
        proc = runner(argv)
    except FileNotFoundError:
        raise HudIpcError(
            "omarchy-shell command was not found on PATH",
            code="shell_missing",
            help_cmd="Ensure Omarchy shell is installed",
        ) from None
    except subprocess.TimeoutExpired:
        raise HudIpcError(
            "omarchy-shell timed out calling HUD plugin",
            code="shell_timeout",
            help_cmd="Run `omarchy restart shell`",
        ) from None
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip() or f"exit {proc.returncode}"
        raise HudIpcError(
            f"omarchy-shell hud {method} failed: {detail}",
            code="shell_error",
            help_cmd="Run `omarchy restart shell`",
        )
    return proc.stdout.strip()


def call_hud_json(
    method: str,
    arg: str | dict[str, Any] | None = None,
    *,
    runner: RunnerFn = default_runner,
) -> dict[str, Any]:
    raw = call_hud(method, arg, runner=runner)
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise HudIpcError(f"HUD returned invalid JSON from {method}: {exc}", code="invalid_reply") from None
    if not isinstance(parsed, dict):
        raise HudIpcError(f"unexpected JSON reply from {method}", code="invalid_reply")
    return parsed


def wait_result_file(
    result_path: Path,
    *,
    request_id: str,
    timeout_sec: float,
    runner: RunnerFn = default_runner,
) -> dict[str, Any]:
    deadline = time.monotonic() + max(0.5, float(timeout_sec)) + 1.5
    try:
        while time.monotonic() < deadline:
            if result_path.is_file():
                try:
                    raw = result_path.read_text(encoding="utf-8")
                    data = json.loads(raw)
                    if isinstance(data, dict) and data.get("decision"):
                        result_path.unlink(missing_ok=True)
                        return data
                except (OSError, json.JSONDecodeError):
                    pass
            time.sleep(0.02)
    except KeyboardInterrupt:
        with contextlib.suppress(HudIpcError):
            call_hud("cancel", request_id, runner=runner)
        return {"id": request_id, "decision": "cancel"}

    with contextlib.suppress(HudIpcError):
        call_hud("cancel", request_id, runner=runner)
    return {"id": request_id, "decision": "timeout"}


def parse_step_spec(raw: str) -> dict[str, str]:
    if ":" not in raw:
        raise ValueError(f"invalid --step-item {raw!r}; expected status:Label (done|active|pending|error)")
    status, label = raw.split(":", 1)
    st = status.strip().lower()
    if st not in ("done", "active", "pending", "error"):
        raise ValueError(f"invalid step status {st!r}; expected done|active|pending|error")
    clean = " ".join(label.split())
    if not clean:
        raise ValueError("step label must not be empty")
    return {"status": st, "label": clean}


def parse_option_spec(raw: str) -> dict[str, str]:
    parts = raw.split(":", 2)
    if len(parts) == 1:
        label = " ".join(parts[0].split())
        if not label:
            raise ValueError("option label must not be empty")
        return {"label": label}
    oid = parts[0].strip()
    label = " ".join(parts[1].split())
    hint = " ".join(parts[2].split()) if len(parts) == 3 else ""
    if not label:
        raise ValueError(f"invalid --option {raw!r}; label cannot be empty")
    item: dict[str, str] = {"id": oid or label.lower().replace(" ", "_"), "label": label}
    if hint:
        item["hint"] = hint
    return item
