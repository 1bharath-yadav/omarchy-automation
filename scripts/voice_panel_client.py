"""Lightweight hud.sock panel publisher and panel_reply listener for OmniPanel."""

from __future__ import annotations

import asyncio
import json
import sys
import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from hud_hub import hud_socket_path, publish_hud_event

FLUSH_INTERVAL_SEC = 0.055


class HudEventWriter:
    """Single ordered async Unix writer to hud.sock with coalescing for high-rate rms/delta events."""

    def __init__(self, *, sock_path: Path | None = None, flush_interval: float = FLUSH_INTERVAL_SEC) -> None:
        self._sock_path = sock_path or hud_socket_path()
        self._flush_interval = flush_interval
        self._ctrl_q: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue(maxsize=256)
        self._pending_rms: dict[str, Any] | None = None
        self._pending_delta: dict[str, Any] | None = None
        self._last_state: dict[str, Any] | None = None
        self._task: asyncio.Task[None] | None = None
        self._running = False
        self._wake = asyncio.Event()

    def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        self._running = True
        self._task = asyncio.create_task(self._run())

    def emit(self, payload: dict[str, Any], *, coalesce: bool = False) -> None:
        """Non-blocking enqueue; control events keep strict FIFO order, rms/delta overwrite slots."""
        kind = payload.get("t")
        if kind == "state":
            self._last_state = payload
            if coalesce:
                self._pending_delta = payload
                self._wake.set()
                return
            self._pending_delta = None
        elif kind == "rms":
            self._pending_rms = payload
            self._wake.set()
            return
        if not self._running:
            publish_hud_event(payload, sock_path=self._sock_path, timeout=0.03)
            return
        if self._ctrl_q.full():
            try:
                self._ctrl_q.get_nowait()
            except asyncio.QueueEmpty:
                pass
        try:
            self._ctrl_q.put_nowait(payload)
            self._wake.set()
        except asyncio.QueueFull:
            pass

    async def stop(self) -> None:
        self._running = False
        self._wake.set()
        task = self._task
        self._task = None
        if task is not None and not task.done():
            try:
                self._ctrl_q.put_nowait(None)
            except asyncio.QueueFull:
                pass
            try:
                await asyncio.wait_for(task, timeout=0.5)
            except (TimeoutError, asyncio.CancelledError):
                task.cancel()

    async def _send_raw(self, writer: asyncio.StreamWriter, payload: dict[str, Any]) -> None:
        writer.write((json.dumps(payload, separators=(",", ":")) + "\n").encode("utf-8"))
        await writer.drain()

    async def _run(self) -> None:
        backoff = 0.2
        while self._running:
            writer: asyncio.StreamWriter | None = None
            try:
                if not self._sock_path.exists():
                    await asyncio.sleep(min(backoff, 1.0))
                    backoff = min(1.0, backoff * 1.5)
                    continue
                _r, writer = await asyncio.wait_for(asyncio.open_unix_connection(str(self._sock_path)), timeout=1.0)
                backoff = 0.2
                await self._send_raw(writer, {"cmd": "hello", "role": "voice"})
                if self._last_state is not None:
                    await self._send_raw(writer, self._last_state)
                while self._running:
                    flushed = False
                    while True:
                        try:
                            item = self._ctrl_q.get_nowait()
                        except asyncio.QueueEmpty:
                            break
                        if item is None:
                            return
                        await self._send_raw(writer, item)
                        flushed = True
                    if self._pending_delta is not None:
                        delta = self._pending_delta
                        self._pending_delta = None
                        await self._send_raw(writer, delta)
                        flushed = True
                    if self._pending_rms is not None:
                        rms = self._pending_rms
                        self._pending_rms = None
                        await self._send_raw(writer, rms)
                        flushed = True
                    if flushed:
                        await asyncio.sleep(self._flush_interval)
                        continue
                    self._wake.clear()
                    await self._wake.wait()
            except asyncio.CancelledError:
                raise
            except (OSError, TimeoutError):
                self._pending_rms = None
                self._pending_delta = None
                await asyncio.sleep(backoff)
                backoff = min(1.0, backoff * 1.5)
            finally:
                if writer is not None:
                    writer.close()
                    try:
                        await asyncio.wait_for(writer.wait_closed(), timeout=0.3)
                    except (OSError, TimeoutError):
                        pass


def build_sessions_panel_event(
    items: list[dict[str, Any]],
    *,
    query: str = "",
    anchor: str = "pill",
    x: int | None = None,
    y: int | None = None,
    width: int = 440,
    panel_id: str | None = None,
) -> dict[str, Any]:
    """Build an NDJSON `panel` open payload for `mode='sessions'`."""
    return {
        "t": "panel",
        "action": "open",
        "id": panel_id or f"p-{uuid.uuid4().hex[:8]}",
        "mode": "sessions",
        "title": "Sessions",
        "query": query,
        "placeholder": "Search sessions...",
        "anchor": anchor,
        "x": x,
        "y": y,
        "width": int(width),
        "items": [
            {
                "id": str(it.get("session_id") or it.get("id") or ""),
                "title": str(it.get("title") or it.get("session_id") or "Session"),
                "subtitle": str(it.get("subtitle") or ""),
                "snippet": str(it.get("snippet") or ""),
                "meta": {"backend": str(it.get("backend") or "")},
            }
            for it in items
        ],
    }


def open_panel_event(event: dict[str, Any], *, sock_path: Path | None = None) -> bool:
    """Publish an OmniPanel open/update/close event to hud.sock without blocking."""
    return publish_hud_event(event, sock_path=sock_path, timeout=0.05)


async def listen_panel_replies(
    on_reply: Callable[[dict[str, Any]], Awaitable[None]],
    *,
    is_running: Callable[[], bool],
    sock_path: Path | None = None,
) -> None:
    """Maintain a resilient hud.sock subscription forwarding `panel_reply` events."""
    target = sock_path or hud_socket_path()
    while is_running():
        writer: asyncio.StreamWriter | None = None
        try:
            if not target.exists():
                await asyncio.sleep(1.0)
                continue
            reader, writer = await asyncio.wait_for(asyncio.open_unix_connection(str(target)), timeout=1.0)
            writer.write(b'{"cmd":"subscribe"}\n')
            await writer.drain()
            while is_running():
                raw = await reader.readline()
                if not raw:
                    break
                try:
                    msg = json.loads(raw.decode("utf-8", errors="replace"))
                except json.JSONDecodeError:
                    continue
                if isinstance(msg, dict) and msg.get("t") == "panel_reply":
                    try:
                        await on_reply(msg)
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:  # noqa: BLE001
                        print(f"[oa-voice] panel_reply handler failed: {exc}", file=sys.stderr, flush=True)
        except asyncio.CancelledError:
            raise
        except (OSError, TimeoutError, asyncio.IncompleteReadError):
            await asyncio.sleep(1.0)
        finally:
            if writer is not None:
                writer.close()
                try:
                    await asyncio.wait_for(writer.wait_closed(), timeout=0.5)
                except (OSError, TimeoutError):
                    pass
