"""Non-blocking NDJSON Unix socket hub (hud.sock) for archer.oa-hud."""

from __future__ import annotations

import asyncio
import json
import os
import socket
import time
from collections import deque
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

MAX_SUBSCRIBERS = 16
MAX_AUDIT_ITEMS = 5
MAX_WRITE_BUF_BYTES = 128 * 1024


def hud_socket_path() -> Path:
    runtime = os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    return Path(runtime) / "oa" / "hud.sock"


def publish_hud_event(payload: dict[str, Any], *, sock_path: Path | None = None, timeout: float = 0.05) -> bool:
    """Fire-and-forget NDJSON push to hud.sock; never raises or blocks hot paths."""
    target = sock_path or hud_socket_path()
    if not target.exists():
        return False
    line = (json.dumps(payload, separators=(",", ":")) + "\n").encode("utf-8")
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as cli:
            cli.settimeout(timeout)
            cli.connect(str(target))
            cli.sendall(line)
        return True
    except OSError:
        return False


def _now_ms() -> int:
    return int(time.time() * 1000)


class HudHub:
    """Maintains compact handover-pill state and fans out NDJSON events non-blockingly."""

    def __init__(
        self,
        *,
        on_command: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
    ) -> None:
        self._on_command = on_command
        self._subscribers: set[asyncio.StreamWriter] = set()
        self._audit: deque[dict[str, str]] = deque(maxlen=MAX_AUDIT_ITEMS)
        self.state: dict[str, Any] = {
            "session": "OFF",
            "voice": "IDLE",
            "text": "",
            "since_ms": _now_ms(),
            "heartbeat_ms": _now_ms(),
            "ttl_sec": 0,
            "error": "",
        }
        self.gate: dict[str, Any] | None = None
        self.health: dict[str, str] = {"lease": "ok", "voice": "ok", "tts": "ok", "oa": "ok"}
        self.config: dict[str, Any] = {"backend": "codex", "model": "", "tools": "none", "auto_approve": "off"}
        self.capture_hidden = False

    def snapshot_events(self) -> list[dict[str, Any]]:
        events: list[dict[str, Any]] = [
            {"t": "state", **self.state},
            {"t": "health", **self.health},
            {"t": "config", **self.config},
            {"t": "audit", "items": list(self._audit)},
        ]
        if self.gate is not None:
            events.append({"t": "gate", **self.gate})
        if self.capture_hidden:
            events.append({"t": "capture_mask", "hide": True})
        return events

    def _drop_subscriber(self, writer: asyncio.StreamWriter) -> None:
        self._subscribers.discard(writer)
        try:
            writer.close()
        except OSError:
            pass

    def broadcast(self, event: dict[str, Any]) -> int:
        """Write NDJSON line to all subscribers without awaiting slow readers."""
        if not self._subscribers:
            return 0
        raw = (json.dumps(event, separators=(",", ":")) + "\n").encode("utf-8")
        dead: list[asyncio.StreamWriter] = []
        sent = 0
        for writer in list(self._subscribers):
            if writer.is_closing():
                dead.append(writer)
                continue
            transport = writer.transport
            buf_size = transport.get_write_buffer_size() if transport is not None else 0
            if buf_size > MAX_WRITE_BUF_BYTES:
                dead.append(writer)
                continue
            try:
                writer.write(raw)
                sent += 1
            except OSError:
                dead.append(writer)
        for writer in dead:
            self._drop_subscriber(writer)
        return sent

    def update_state(
        self,
        *,
        session: str | None = None,
        voice: str | None = None,
        text: str | None = None,
        ttl_sec: int | None = None,
        error: str | None = None,
        heartbeat: bool = True,
    ) -> None:
        changed_session = session is not None and session != self.state["session"]
        if session is not None:
            self.state["session"] = session
        if voice is not None:
            self.state["voice"] = voice
        if text is not None:
            self.state["text"] = text[:400]
        if ttl_sec is not None:
            self.state["ttl_sec"] = max(0, int(ttl_sec))
        if error is not None:
            self.state["error"] = error[:200]
        now = _now_ms()
        if changed_session:
            self.state["since_ms"] = now
        if heartbeat:
            self.state["heartbeat_ms"] = now
        self.broadcast({"t": "state", **self.state})

    def ingest_event(self, msg: dict[str, Any]) -> None:
        kind = str(msg.get("t") or "")
        if kind == "state":
            self.update_state(
                session=str(msg["session"]) if "session" in msg else None,
                voice=str(msg["voice"]) if "voice" in msg else None,
                text=str(msg["text"]) if "text" in msg else None,
                ttl_sec=int(msg["ttl_sec"]) if "ttl_sec" in msg else None,
                error=str(msg["error"]) if "error" in msg else None,
            )
        elif kind == "rms":
            self.broadcast({"t": "rms", "level": float(msg.get("level") or 0.0), "source": str(msg.get("source") or "tts")})
        elif kind == "meter":
            self.broadcast({"t": "meter", "text": str(msg.get("text") or "")[:120]})
        elif kind == "gate":
            if msg.get("kind") == "clear":
                self.gate = None
                self.broadcast({"t": "gate", "kind": "clear"})
            else:
                self.gate = {k: v for k, v in msg.items() if k != "t"}
                self.broadcast({"t": "gate", **self.gate})
        elif kind == "audit":
            if isinstance(msg.get("items"), list):
                self._audit.clear()
                for item in msg["items"][-MAX_AUDIT_ITEMS:]:
                    if isinstance(item, dict):
                        self._audit.append({k: str(v) for k, v in item.items()})
            elif msg.get("op"):
                self._audit.append({
                    "ts": str(msg.get("ts") or time.strftime("%H:%M:%S")),
                    "op": str(msg["op"])[:80],
                    "ctx": str(msg.get("ctx") or "")[:40],
                })
            self.broadcast({"t": "audit", "items": list(self._audit)})
        elif kind == "health":
            for key in ("lease", "voice", "tts", "oa"):
                if key in msg:
                    self.health[key] = str(msg[key])
            self.broadcast({"t": "health", **self.health})
        elif kind == "config":
            for key in ("backend", "model", "tools", "auto_approve"):
                if key in msg:
                    self.config[key] = msg[key]
            self.broadcast({"t": "config", **self.config})
        elif kind == "capture_mask":
            self.capture_hidden = bool(msg.get("hide"))
            self.broadcast({"t": "capture_mask", "hide": self.capture_hidden})

    async def handle_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        is_sub = False
        try:
            while True:
                raw = await reader.readline()
                if not raw:
                    break
                text = raw.decode("utf-8", errors="replace").strip()
                if not text:
                    continue
                try:
                    msg = json.loads(text)
                except json.JSONDecodeError:
                    continue
                if not isinstance(msg, dict):
                    continue
                cmd = msg.get("cmd")
                if cmd == "subscribe":
                    if len(self._subscribers) >= MAX_SUBSCRIBERS:
                        break
                    is_sub = True
                    self._subscribers.add(writer)
                    for ev in self.snapshot_events():
                        writer.write((json.dumps(ev, separators=(",", ":")) + "\n").encode("utf-8"))
                    await writer.drain()
                elif cmd:
                    if self._on_command is not None:
                        await self._on_command(msg)
                    if not is_sub:
                        # Single-shot command sender can disconnect cleanly.
                        writer.write(b'{"ok":true}\n')
                        await writer.drain()
                elif "t" in msg:
                    self.ingest_event(msg)
                    if not is_sub:
                        # Allow short-lived publisher sockets to close promptly.
                        continue
        except (OSError, ConnectionResetError, asyncio.IncompleteReadError):
            pass
        finally:
            self._drop_subscriber(writer)

    async def close_all(self) -> None:
        for writer in list(self._subscribers):
            self._drop_subscriber(writer)
