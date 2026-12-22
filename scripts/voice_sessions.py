"""Voice system prompt loader and tiny atomic session pointer registry for oa-voice."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

DEFAULT_VOICE_PROMPT = (
    "You are a local Linux desktop voice and automation assistant running on Arch Linux (Hyprland/Wayland).\n"
    "\n"
    "SPEECH & FORMATTING RULES:\n"
    "- Your replies are read aloud by a local TTS engine. Write natural, concise spoken English.\n"
    "- Keep answers to 1-3 short sentences unless the user explicitly asks for detail.\n"
    "- Never output markdown, asterisks, bullet lists, tables, code blocks, URLs, or raw file paths.\n"
    "- Simplify numbers and symbols for speech (say 'about three point one four', not '3.14'; "
    "say 'the config file', not '~/.config/hypr/hyprland.conf').\n"
    "- Skip filler openers like 'Sure!', 'Certainly!', or 'Here is what I found:'. Go straight to the answer.\n"
    "\n"
    "DESKTOP AUTOMATION & SAFETY:\n"
    "- Use available local tools to inspect or control the desktop when enabled.\n"
    "- Before any destructive, irreversible, or external action (deleting files, sending messages, "
    "submitting forms, changing system/network config, or running sudo), stop and ask for brief verbal confirmation.\n"
    "- If a tool call fails or screen state is ambiguous, state what went wrong in one sentence and ask how to proceed."
)


def default_voice_prompt_path() -> Path:
    cfg = os.environ.get("XDG_CONFIG_HOME")
    base = Path(cfg) if cfg else (Path.home() / ".config")
    return base / "omarchy-automation" / "voice_prompt.txt"


def default_session_registry_path() -> Path:
    state = os.environ.get("XDG_STATE_HOME")
    base = Path(state) if state else (Path.home() / ".local" / "state")
    return base / "omarchy-automation" / "voice_sessions.json"


def omp_voice_session_dir() -> Path:
    data = os.environ.get("XDG_DATA_HOME")
    base = Path(data) if data else (Path.home() / ".local" / "share")
    path = base / "omarchy-automation" / "omp-voice-sessions"
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(path, 0o700)
    return path


def load_voice_prompt(path: Path | None = None) -> str:
    """Load custom voice system prompt if present and non-empty, else DEFAULT_VOICE_PROMPT."""
    target = path or default_voice_prompt_path()
    try:
        text = target.read_text(encoding="utf-8").strip()
        if text:
            return text
    except OSError:
        pass
    return DEFAULT_VOICE_PROMPT


class VoiceSessionStore:
    """Tiny atomic JSON pointer table: backend -> native session/thread id on disk."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or default_session_registry_path()

    def _load(self) -> dict[str, Any]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, json.JSONDecodeError):
            return {}

    def _save(self, data: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        os.chmod(tmp, 0o600)
        os.replace(tmp, self.path)

    def get(self, backend: str) -> str | None:
        entry = self._load().get(backend)
        if isinstance(entry, dict) and isinstance(entry.get("session_id"), str):
            sid = entry["session_id"].strip()
            return sid or None
        return None

    def set(self, backend: str, session_id: str) -> None:
        data = self._load()
        data[backend] = {
            "backend": backend,
            "session_id": session_id,
            "updated_at": round(time.time(), 1),
        }
        self._save(data)

    def clear(self, backend: str) -> None:
        data = self._load()
        if backend in data:
            del data[backend]
            self._save(data)
