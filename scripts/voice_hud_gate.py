"""FIFO approval gate client over $XDG_RUNTIME_DIR/oa/hud.sock for oa-voice."""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import Callable
from pathlib import Path

from hud_hub import hud_socket_path

DEFAULT_GATE_TIMEOUT_SEC = 30.0


class HudGateClient:
    """Serializes approval prompts through hud.sock with timeout, fencing, and stale-gate cleanup."""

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

    async def request_approval(self, req_id: str, command: str, *, turn_id: int | None = None) -> bool:
        """Show one P0 gate on the handover pill and wait for approve/deny; default False."""
        del req_id  # Keep Codex numeric/str req_id private; emit collision-free gate_id on hud.sock.
        async with self._lock:
            if turn_id is not None and self._turn_id_fn is not None and self._turn_id_fn() != turn_id:
                return False
            if not self._sock_path.exists():
                return False

            gate_id = f"{turn_id or 0}:{uuid.uuid4().hex[:8]}"
            writer: asyncio.StreamWriter | None = None
            got_reply = False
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

                async with asyncio.timeout(self._timeout_sec):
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
                            got_reply = True
                            if turn_id is not None and self._turn_id_fn is not None and self._turn_id_fn() != turn_id:
                                return False
                            return str(msg.get("value") or "").lower() in ("approve", "allow", "yes", "true")
            except (asyncio.CancelledError, OSError, TimeoutError):
                return False
            finally:
                if writer is not None:
                    if not got_reply and not writer.is_closing():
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
