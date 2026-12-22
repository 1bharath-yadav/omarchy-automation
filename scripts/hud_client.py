"""Non-blocking single-slot coalescing client publishing compact events to hud.sock."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

from hud_hub import publish_hud_event


class HudClient:
    """Coalesces HUD events on one worker thread so hot automation paths never block."""

    def __init__(
        self,
        runner: Any = None,
        *,
        enabled: bool = True,
        source: str = "automation",
        sock_path: Path | None = None,
    ) -> None:
        self._runner = runner
        self._enabled = enabled
        self._source = source
        self._sock_path = sock_path
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._queue: list[dict[str, Any]] = []
        self._stopped = False
        self._thread: threading.Thread | None = None

    def _ensure_worker(self) -> None:
        if self._thread is not None or not self._enabled:
            return
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def _enqueue(self, payload: dict[str, Any]) -> None:
        if not self._enabled:
            return
        with self._cond:
            if self._stopped:
                return
            self._ensure_worker()
            self._queue.append(payload)
            if len(self._queue) > 32:
                self._queue = self._queue[-16:]
            self._cond.notify()

    def publish(self, payload: dict[str, Any]) -> None:
        self._enqueue(payload)

    def banner(self, *, state: str, text: str, step: int = 0, total: int = 0, ttl_ms: int = 4500) -> None:
        del ttl_ms
        # Map verbose automation states into compact handover pill state without narration spam.
        low = state.lower()
        if low in ("observing",):
            return
        if low in ("interrupted", "paused"):
            session = "YIELDED"
            label = ""
        elif low in ("error", "aborted"):
            session = "ERROR"
            label = text[:80]
        elif low in ("acting", "running"):
            session = "ACTING"
            label = f"{step}/{total}" if total > 0 else ""
        else:
            session = "STANDBY"
            label = ""
        self._enqueue({"t": "state", "session": session, "text": label})

    def audit(self, op: str, *, ctx: str = "") -> None:
        self._enqueue({"t": "audit", "ts": time.strftime("%H:%M:%S"), "op": op[:80], "ctx": ctx[:40]})

    def capture_mask(self, hidden: bool) -> None:
        # Send synchronously on hot capture path (<=50 ms timeout) so grim sees hidden pill.
        if not self._enabled:
            return
        self._emit({"t": "capture_mask", "hide": bool(hidden)})

    def task_set(
        self,
        task_id: str,
        *,
        title: str,
        state: str = "working",
        status_text: str = "",
        ttl_ms: int = 120000,
    ) -> None:
        del task_id, status_text, ttl_ms
        if state == "working":
            self._enqueue({"t": "state", "session": "ACTING", "text": title[:60]})

    def task_done(self, task_id: str) -> None:
        del task_id
        self._enqueue({"t": "state", "session": "STANDBY", "text": ""})

    def clear(self) -> None:
        self._enqueue({"t": "state", "session": "STANDBY", "text": ""})

    def close(self) -> None:
        with self._cond:
            self._stopped = True
            self._cond.notify_all()
        if self._thread is not None:
            self._thread.join(timeout=0.5)

    def _emit(self, payload: dict[str, Any]) -> None:
        if self._runner is not None:
            try:
                self._runner(payload)
            except Exception:  # noqa: BLE001
                return
            return
        publish_hud_event(payload, sock_path=self._sock_path, timeout=0.05)

    def _loop(self) -> None:
        while True:
            with self._cond:
                while not self._queue and not self._stopped:
                    self._cond.wait(timeout=0.5)
                if self._stopped and not self._queue:
                    return
                batch = list(self._queue)
                self._queue.clear()
            for item in batch:
                self._emit(item)
