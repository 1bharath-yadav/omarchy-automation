"""Non-blocking single-slot coalescing client for the omarchy-hud Quickshell plugin."""

from __future__ import annotations

import json
import subprocess
import threading
from typing import Any


class HudClient:
    """Coalesces banner updates on a single worker thread so hot paths never block."""

    def __init__(self, runner: Any = None, *, enabled: bool = True, source: str = "automation") -> None:
        self._runner = runner or subprocess.run
        self._enabled = enabled
        self._source = source
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._pending: tuple[str, dict[str, Any] | None] | None = None
        self._task_queue: list[tuple[str, Any]] = []
        self._stopped = False
        self._thread: threading.Thread | None = None

    def _ensure_worker(self) -> None:
        if self._thread is not None or not self._enabled:
            return
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def banner(self, *, state: str, text: str, step: int = 0, total: int = 0, ttl_ms: int = 4500) -> None:
        if not self._enabled:
            return
        payload: dict[str, Any] = {
            "source": self._source,
            "state": state,
            "text": text,
            "step": step,
            "total": total,
            "ttlMs": ttl_ms,
        }
        if total > 0:
            payload["progress"] = round(min(1.0, max(0.0, step / total)), 3)
        with self._cond:
            if not self._stopped:
                self._ensure_worker()
                self._pending = ("banner", payload)
                self._cond.notify()

    def task_set(
        self,
        task_id: str,
        *,
        title: str,
        state: str = "working",
        status_text: str = "",
        ttl_ms: int = 120000,
    ) -> None:
        if not self._enabled:
            return
        payload = {
            "id": task_id,
            "source": self._source,
            "title": title,
            "state": state,
            "statusText": status_text or state,
            "ttlMs": ttl_ms,
        }
        with self._cond:
            if not self._stopped:
                self._ensure_worker()
                self._task_queue.append(("taskUpsert", payload))
                self._cond.notify()

    def task_done(self, task_id: str) -> None:
        if not self._enabled:
            return
        with self._cond:
            if not self._stopped:
                self._ensure_worker()
                self._task_queue.append(("taskRemove", task_id))
                self._cond.notify()

    def clear(self) -> None:
        if not self._enabled:
            return
        with self._cond:
            if not self._stopped:
                self._ensure_worker()
                self._pending = ("clear", None)
                self._cond.notify()

    def close(self) -> None:
        with self._cond:
            self._stopped = True
            self._cond.notify_all()
        if self._thread is not None:
            self._thread.join(timeout=0.5)

    def _send(self, kind: str, payload: Any) -> None:
        if kind == "clear":
            argv = ["omarchy", "shell", "hud", "clearBanner", self._source]
        elif kind == "taskRemove":
            argv = ["omarchy", "shell", "hud", "taskRemove", str(payload)]
        elif kind == "taskUpsert":
            argv = ["omarchy", "shell", "hud", "taskUpsert", json.dumps(payload or {}, separators=(",", ":"))]
        else:
            argv = ["omarchy", "shell", "hud", "banner", json.dumps(payload or {}, separators=(",", ":"))]
        try:
            self._runner(argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False, timeout=0.6)
        except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
            return

    def _loop(self) -> None:
        while True:
            with self._cond:
                while self._pending is None and not self._task_queue and not self._stopped:
                    self._cond.wait(timeout=0.5)
                if self._stopped and self._pending is None and not self._task_queue:
                    return
                tasks = list(self._task_queue)
                self._task_queue.clear()
                item = self._pending
                self._pending = None
            for kind, payload in tasks:
                self._send(kind, payload)
            if item is not None:
                self._send(item[0], item[1])
