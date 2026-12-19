"""Thread-safe daemon steering inbox (TTL-bounded) and rotating JSONL audit logger."""

from __future__ import annotations

import json
import os
import re
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

_SECRET_PATTERNS = (
    re.compile(r"\b(?:sk|pk)_[A-Za-z0-9_-]{12,}\b"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{12,}\b"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9_]{12,}\b"),
    re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{8,}"),
    re.compile(r"(?i)\b(password|passwd|secret|token|api[_-]?key)\s*([:=])\s*\S+"),
)


def scrub_secrets(value: Any) -> Any:
    """Redact credential/token substrings before persisting audit records."""
    if isinstance(value, str):
        out = value
        for pat in _SECRET_PATTERNS[:-1]:
            out = pat.sub("<redacted>", out)
        return _SECRET_PATTERNS[-1].sub(r"\1\2<redacted>", out)
    if isinstance(value, dict):
        return {k: scrub_secrets(v) for k, v in value.items()}
    if isinstance(value, list):
        return [scrub_secrets(v) for v in value]
    return value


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
                record[key] = scrub_secrets(value)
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
