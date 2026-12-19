"""Thread-safe daemon steering inbox (TTL-bounded) and rotating JSONL audit logger."""

from __future__ import annotations

import json
import os
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


def default_audit_path() -> Path:
    state_home = Path(os.environ.get("XDG_STATE_HOME", "~/.local/state")).expanduser()
    return state_home / "omarchy-automation" / "audit.jsonl"


@dataclass
class SteeringNote:
    text: str
    created_at: float
    expires_at: float
    seq: int


class SteeringInbox:
    """Single-slot latest-wins steering note inbox with monotonic TTL expiry."""

    def __init__(self, ttl_sec: float = 30.0) -> None:
        self._default_ttl = max(1.0, float(ttl_sec))
        self._lock = threading.Lock()
        self._note: SteeringNote | None = None
        self._seq = 0

    def push(self, text: str, *, ttl_sec: float | None = None) -> dict[str, Any]:
        cleaned = " ".join((text or "").split()).strip()
        if not cleaned:
            raise ValueError("steering text must not be empty")
        ttl = max(1.0, float(ttl_sec)) if ttl_sec is not None else self._default_ttl
        now = time.monotonic()
        with self._lock:
            self._seq += 1
            self._note = SteeringNote(
                text=cleaned,
                created_at=now,
                expires_at=now + ttl,
                seq=self._seq,
            )
            return {
                "seq": self._note.seq,
                "text": self._note.text,
                "ttl_sec": ttl,
            }

    def peek(self) -> str | None:
        now = time.monotonic()
        with self._lock:
            if self._note is None:
                return None
            if now >= self._note.expires_at:
                self._note = None
                return None
            return self._note.text

    def consume(self) -> str | None:
        now = time.monotonic()
        with self._lock:
            note = self._note
            self._note = None
            if note is None or now >= note.expires_at:
                return None
            return note.text

    def clear(self) -> None:
        with self._lock:
            self._note = None


class AuditLogger:
    """Append-only NDJSON safety & execution audit logger with single-backup rotation."""

    def __init__(self, path: Path | None = None, *, max_bytes: int = 512 * 1024) -> None:
        self._path = Path(path).expanduser() if path is not None else default_audit_path()
        self._max_bytes = max(1024, int(max_bytes))
        self._lock = threading.Lock()

    @property
    def path(self) -> Path:
        return self._path

    def log(self, event: str, **fields: Any) -> None:
        record: dict[str, Any] = {
            "ts": datetime.now(UTC).isoformat(timespec="seconds"),
            "event": event,
        }
        for key, value in fields.items():
            if value is not None:
                record[key] = value
        line = json.dumps(record, separators=(",", ":"), default=str) + "\n"
        encoded = line.encode("utf-8")

        with self._lock:
            try:
                self._path.parent.mkdir(parents=True, exist_ok=True)
                if self._path.exists() and self._path.stat().st_size + len(encoded) > self._max_bytes:
                    rotated = self._path.with_name(f"{self._path.name}.1")
                    os.replace(self._path, rotated)
                with self._path.open("a", encoding="utf-8") as fh:
                    fh.write(line)
            except OSError:
                # Audit logging must never interrupt live GUI safety or execution.
                return
