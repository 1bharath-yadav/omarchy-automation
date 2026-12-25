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
            "phase": "idle",
            "ducked": False,
            "turn_id": 0,
            "queued_count": 0,
            "text": "",
            "since_ms": _now_ms(),
            "heartbeat_ms": _now_ms(),
            "ttl_sec": 0,
            "error": "",
        }
        self.gate: dict[str, Any] | None = None
        self.panel: dict[str, Any] | None = None
        self._epoch_seqs: dict[str, int] = {}
        self._voice_producer: asyncio.StreamWriter | None = None
        self._hub_seq = 0
        self.health: dict[str, str] = {"lease": "ok", "voice": "ok", "tts": "ok", "oa": "ok"}
        self.config: dict[str, Any] = {"backend": "omp", "model": "", "tools": "none", "auto_approve": "off"}
        self.swarm_workers: list[dict[str, Any]] = []
        self.capture_hidden = False
        self.hud_hidden = False

    def snapshot_events(self) -> list[dict[str, Any]]:
        events: list[dict[str, Any]] = [
            {"t": "state", **self.state},
            {"t": "health", **self.health},
            {"t": "config", **self.config},
            {"t": "audit", "items": list(self._audit)},
        ]
        if self.swarm_workers:
            events.append({"t": "swarm", "workers": list(self.swarm_workers)})
        if self.gate is not None:
            events.append({"t": "gate", **self.gate})
        if self.panel is not None:
            events.append({"t": "panel", **self.panel})
        if self.capture_hidden:
            events.append({"t": "capture_mask", "hide": True})
        if self.hud_hidden:
            events.append({"t": "hud_hidden", "hide": True})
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
        phase: str | None = None,
        ducked: bool | None = None,
        turn_id: int | None = None,
        epoch: str | None = None,
        seq: int | None = None,
        text: str | None = None,
        queued_count: int | None = None,
        ttl_sec: int | None = None,
        error: str | None = None,
        heartbeat: bool = True,
    ) -> None:
        del epoch, seq  # Deduplicated on ingress; never re-broadcast stale emitter seq to QML.
        changed_session = session is not None and session != self.state["session"]
        if session is not None:
            self.state["session"] = session
        if session == "OFF":
            self.state["voice"] = "IDLE"
            self.state["phase"] = "idle"
            self.state["ducked"] = False
            self.state["queued_count"] = 0
            self.state["text"] = ""
            self.panel = None
        else:
            if voice is not None:
                self.state["voice"] = voice
            if phase is not None:
                self.state["phase"] = phase
            if ducked is not None:
                self.state["ducked"] = bool(ducked)
            if queued_count is not None:
                self.state["queued_count"] = max(0, int(queued_count))
            if text is not None:
                self.state["text"] = text[:400]
        if turn_id is not None:
            self.state["turn_id"] = int(turn_id)
        if ttl_sec is not None:
            self.state["ttl_sec"] = max(0, int(ttl_sec))
        if error is not None:
            self.state["error"] = error[:200]
        now = _now_ms()
        if changed_session:
            self.state["since_ms"] = now
        if heartbeat:
            self.state["heartbeat_ms"] = now
        self._hub_seq += 1
        self.broadcast({"t": "state", "hub_seq": self._hub_seq, **self.state})

    def ingest_event(self, msg: dict[str, Any]) -> None:
        kind = str(msg.get("t") or "")
        if kind == "state":
            ev_epoch = str(msg["epoch"]) if "epoch" in msg and msg["epoch"] is not None else None
            ev_seq = int(msg["seq"]) if "seq" in msg and msg["seq"] is not None else None
            if ev_epoch is not None and ev_seq is not None:
                if ev_seq <= self._epoch_seqs.get(ev_epoch, 0):
                    return
                if ev_epoch not in self._epoch_seqs and len(self._epoch_seqs) >= 8:
                    self._epoch_seqs.pop(next(iter(self._epoch_seqs)))
                self._epoch_seqs[ev_epoch] = ev_seq
            ev_session = str(msg["session"]) if "session" in msg else None
            ev_voice = str(msg["voice"]) if "voice" in msg else None
            # Never let a late voice packet resurrect the tesseract while session is OFF.
            if self.state["session"] == "OFF" and ev_session is None and ev_voice is not None and ev_voice != "IDLE":
                return
            self.update_state(
                session=ev_session,
                voice=ev_voice,
                phase=str(msg["phase"]) if "phase" in msg else None,
                ducked=bool(msg["ducked"]) if "ducked" in msg else None,
                turn_id=int(msg["turn_id"]) if "turn_id" in msg else None,
                epoch=ev_epoch,
                seq=ev_seq,
                text=str(msg["text"]) if "text" in msg else None,
                queued_count=int(msg["queued_count"]) if "queued_count" in msg and msg["queued_count"] is not None else None,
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
        elif kind == "panel":
            action = str(msg.get("action") or "open")
            pid = str(msg.get("id") or "")
            if action == "close":
                if not pid or (self.panel is not None and str(self.panel.get("id") or "") == pid):
                    self.panel = None
                self.broadcast({"t": "panel", "action": "close", "id": pid})
            elif action == "update":
                if self.panel is not None and (not pid or str(self.panel.get("id") or "") == pid):
                    merged = {**self.panel, **{k: v for k, v in msg.items() if k not in ("t", "action")}}
                    self.panel = merged
                    self.broadcast({"t": "panel", "action": "update", **merged})
            else:
                payload = {k: v for k, v in msg.items() if k not in ("t", "action")}
                self.panel = payload
                self.broadcast({"t": "panel", "action": "open", **payload})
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
        elif kind == "hud_hidden":
            self.hud_hidden = not self.hud_hidden if msg.get("toggle") else bool(msg.get("hide"))
            self.broadcast({"t": "hud_hidden", "hide": self.hud_hidden})
        elif kind == "swarm":
            raw_workers = msg.get("workers")
            if isinstance(raw_workers, list):
                self.swarm_workers = [
                    {
                        "id": str(w.get("id") or ""),
                        "agent": str(w.get("agent") or ""),
                        "status": str(w.get("status") or "idle"),
                    }
                    for w in raw_workers[:8]
                    if isinstance(w, dict) and w.get("id")
                ]
            self.broadcast({"t": "swarm", "workers": list(self.swarm_workers)})
        elif kind == "swarm_link":
            src = str(msg.get("from") or "parent")
            dst = str(msg.get("to") or "parent")
            self.broadcast({"t": "swarm_link", "from": src, "to": dst})

    async def handle_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        is_sub = False
        is_voice_producer = False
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
                if cmd == "hello" and msg.get("role") == "voice":
                    is_voice_producer = True
                    self._voice_producer = writer
                elif cmd == "subscribe":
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
            if is_voice_producer and self._voice_producer is writer:
                self._voice_producer = None
                if self.state["voice"] != "IDLE":
                    self.update_state(voice="IDLE", phase="idle", ducked=False, text="")
            self._drop_subscriber(writer)

    async def close_all(self) -> None:
        for writer in list(self._subscribers):
            self._drop_subscriber(writer)
