"""FIFO approval gate client over $XDG_RUNTIME_DIR/oa/hud.sock with voice confirm/cancel."""

from __future__ import annotations

import asyncio
import json
import re
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

from hud_hub import hud_socket_path

DEFAULT_GATE_TIMEOUT_SEC = 30.0

_APPROVE_WORDS = frozenset({"yes", "yeah", "yep", "confirm", "confirmed", "approve", "approved", "allow", "proceed", "ok", "okay"})
_DENY_WORDS = frozenset({"no", "nope", "cancel", "cancelled", "canceled", "deny", "denied", "reject", "stop", "abort", "dont", "don't", "never"})
_PUNCT_RE = re.compile(r"[^a-z'\s]+")


def parse_gate_voice_reply(text: str) -> bool | None:
    """Parse a short spoken confirmation phrase into True (approve), False (deny), or None (ambiguous)."""
    cleaned = _PUNCT_RE.sub(" ", text.lower())
    words = cleaned.split()
    if not words or len(words) > 5:
        return None
    has_yes = any(w in _APPROVE_WORDS for w in words) or "go ahead" in " ".join(words)
    has_no = any(w in _DENY_WORDS for w in words)
    if has_no and not has_yes:
        return False
    if has_yes and not has_no:
        return True
    return None


async def transcribe_and_resolve_gate(
    client: HudGateClient,
    pcm: bytes,
    *,
    turn_id: int,
    transcribe_fn: Callable[..., Any],
    write_wav_fn: Callable[..., Path],
) -> None:
    """Transcribe a spoken gate confirmation via /dev/shm WAV and resolve the pending gate if unambiguous."""
    import os

    wav_path = Path(f"/dev/shm/oa-gate-{os.getpid()}-{turn_id}.wav")
    try:
        await asyncio.to_thread(write_wav_fn, pcm, wav_path)
        rc, text, _err = await transcribe_fn(wav_path)
        if rc == 0 and client.awaiting:
            decision = parse_gate_voice_reply(text)
            if decision is not None:
                client.resolve_active(decision, turn_id=turn_id)
    except (asyncio.CancelledError, OSError, TimeoutError):
        pass
    finally:
        wav_path.unlink(missing_ok=True)


class HudGateClient:
    """Serializes approval prompts through hud.sock with timeout, fencing, voice resolve, and cleanup."""

    def __init__(
        self,
        *,
        sock_path: Path | None = None,
        timeout_sec: float = DEFAULT_GATE_TIMEOUT_SEC,
        turn_id_fn: Callable[[], int] | None = None,
    ) -> None:
        self._sock_path = sock_path or hud_socket_path()
        self._timeout_sec = timeout_sec
        self._turn_id_fn = turn_id_fn
        self._lock = asyncio.Lock()
        self._active_reply: asyncio.Future[bool] | None = None
        self._active_turn_id: int | None = None

    @property
    def awaiting(self) -> bool:
        return self._active_reply is not None and not self._active_reply.done()

    def resolve_active(self, allowed: bool, *, turn_id: int | None = None) -> bool:
        """Resolve the currently pending gate from voice confirmation; returns True if accepted."""
        fut = self._active_reply
        if fut is None or fut.done():
            return False
        if turn_id is not None and self._active_turn_id is not None and turn_id != self._active_turn_id:
            return False
        fut.set_result(allowed)
        return True

    async def _read_hud_reply(self, reader: asyncio.StreamReader, gate_id: str) -> bool | None:
        while True:
            raw = await reader.readline()
            if not raw:
                return False
            try:
                msg = json.loads(raw.decode("utf-8", errors="replace"))
            except json.JSONDecodeError:
                continue
            if not isinstance(msg, dict):
                continue
            if msg.get("t") == "gate_reply" and msg.get("id") == gate_id:
                return str(msg.get("value") or "").lower() in ("approve", "allow", "yes", "true")

    async def request_approval(self, req_id: str, command: str, *, turn_id: int | None = None) -> bool:
        """Show one P0 gate on the handover pill and wait for pill OR voice approve/deny; default False."""
        del req_id  # Keep Codex numeric/str req_id private; emit collision-free gate_id on hud.sock.
        async with self._lock:
            if turn_id is not None and self._turn_id_fn is not None and self._turn_id_fn() != turn_id:
                return False
            if not self._sock_path.exists():
                return False

            gate_id = f"{turn_id or 0}:{uuid.uuid4().hex[:8]}"
            writer: asyncio.StreamWriter | None = None
            read_task: asyncio.Task[bool | None] | None = None
            got_hud_reply = False
            loop = asyncio.get_running_loop()
            voice_fut: asyncio.Future[bool] = loop.create_future()
            self._active_reply = voice_fut
            self._active_turn_id = turn_id
            try:
                reader, writer = await asyncio.wait_for(
                    asyncio.open_unix_connection(str(self._sock_path)),
                    timeout=1.0,
                )
                writer.write(b'{"cmd":"subscribe"}\n')
                writer.write((json.dumps({
                    "t": "gate",
                    "kind": "p0_confirm",
                    "id": gate_id,
                    "title": "Approve",
                    "body": command[:240],
                }, separators=(",", ":")) + "\n").encode("utf-8"))
                await writer.drain()

                read_task = asyncio.create_task(self._read_hud_reply(reader, gate_id))
                async with asyncio.timeout(self._timeout_sec):
                    done, pending = await asyncio.wait(
                        {read_task, voice_fut},
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                    for t in pending:
                        t.cancel()
                    if turn_id is not None and self._turn_id_fn is not None and self._turn_id_fn() != turn_id:
                        return False
                    if read_task in done:
                        got_hud_reply = True
                        return bool(read_task.result())
                    return bool(voice_fut.result())
            except (asyncio.CancelledError, OSError, TimeoutError):
                return False
            finally:
                self._active_reply = None
                self._active_turn_id = None
                if read_task is not None and not read_task.done():
                    read_task.cancel()
                if writer is not None:
                    if not got_hud_reply and not writer.is_closing():
                        try:
                            writer.write(b'{"t":"gate","kind":"clear"}\n')
                            await writer.drain()
                        except OSError:
                            pass
                    writer.close()
                    try:
                        await writer.wait_closed()
                    except OSError:
                        pass
