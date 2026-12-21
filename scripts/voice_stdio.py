"""Shared stdio JSONL helpers, protocol, and errors for voice agent backends."""

from __future__ import annotations

import asyncio
import collections
import json
import sys
from collections.abc import AsyncIterator
from typing import Any, Protocol

MAX_LINE_BYTES = 4 * 1024 * 1024
STDERR_MAXLINES = 200
DEFAULT_ABORT_TIMEOUT_SEC = 1.5


class BackendError(RuntimeError):
    """Base error for voice agent backend failures."""


class BackendNotInstalledError(BackendError):
    """Raised when the selected agent CLI binary is not available on PATH."""


class AgentBackend(Protocol):
    name: str

    def probe(self) -> tuple[bool, str]: ...
    async def start(self) -> None: ...
    def send_user(self, text: str, *, turn_id: int) -> AsyncIterator[str]: ...
    async def interrupt(self) -> None: ...
    async def close(self) -> None: ...


def log_voice(msg: str) -> None:
    print(f"[oa-voice] {msg}", file=sys.stderr, flush=True)


async def drain_stderr(stream: asyncio.StreamReader | None, buf: collections.deque[str], tag: str) -> None:
    if stream is None:
        return
    try:
        while True:
            raw = await stream.readline()
            if not raw:
                break
            line = raw.decode("utf-8", errors="replace").rstrip()
            if line:
                buf.append(line)
                if "ERROR" in line or "error" in line.lower():
                    log_voice(f"{tag} stderr: {line[:240]}")
    except asyncio.CancelledError:
        pass
    except Exception as exc:  # noqa: BLE001
        log_voice(f"{tag} stderr drain stopped: {exc}")


async def read_jsonl_line(stream: asyncio.StreamReader) -> dict[str, Any] | None:
    """Read one JSON object line from a 4 MiB StreamReader, skipping overrun/non-JSON lines."""
    while True:
        try:
            raw = await stream.readline()
        except (asyncio.LimitOverrunError, ValueError) as exc:
            log_voice(f"skipping oversized stdio line: {exc}")
            try:
                await stream.readuntil(b"\n")
            except (asyncio.LimitOverrunError, asyncio.IncompleteReadError):
                return None
            continue
        if not raw:
            return None
        text = raw.decode("utf-8", errors="replace").strip()
        if not text:
            continue
        try:
            obj = json.loads(text)
        except json.JSONDecodeError:
            log_voice(f"skipping non-JSON stdout line: {text[:120]}")
            continue
        if isinstance(obj, dict):
            return obj


async def stop_proc(proc: asyncio.subprocess.Process | None, *, timeout: float = 1.0) -> None:
    if proc is None or proc.returncode is not None:
        return
    try:
        proc.terminate()
        await asyncio.wait_for(proc.wait(), timeout=timeout)
    except (ProcessLookupError, TimeoutError):
        try:
            proc.kill()
            await asyncio.wait_for(proc.wait(), timeout=1.0)
        except (ProcessLookupError, TimeoutError):
            pass
