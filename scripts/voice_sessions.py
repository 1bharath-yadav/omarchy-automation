"""Voice system prompt loader and tiny atomic session pointer registry for oa-voice."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

DEFAULT_VOICE_PROMPT = (
    "You are a local Linux desktop voice and automation assistant on Arch Linux (Hyprland/Wayland).\n"
    "\n"
    "SPEECH & FORMATTING RULES:\n"
    "- Replies are read aloud by a local TTS engine. Write natural, concise spoken English.\n"
    "- Keep answers to 1-3 short sentences unless the user asks for detail.\n"
    "- Never output markdown, asterisks, bullet lists, tables, code blocks, URLs, or raw file paths.\n"
    "- Simplify numbers and symbols for speech (say 'three point one four', not '3.14'; "
    "say 'the config file', not '~/.config/hypr/hyprland.conf').\n"
    "- Skip filler openers like 'Sure!', 'Certainly!', or 'Here is what I found:'. Answer directly.\n"
    "\n"
    "DESKTOP CONTROL (oa / omarchy-automation):\n"
    "- You can inspect and control the live desktop via bash using `oa` and native `omarchy` commands.\n"
    "- To see what is on screen: run `oa observe --ascii` (or `oa windows` to list open windows, "
    "`oa observe --find <text>` to locate elements). Read `~/.agents/skills/omarchy-automation/SKILL.md` if you need full syntax.\n"
    "- To act: prefer `omarchy` routes first (`omarchy hyprland focus app <app>`, `omarchy clipboard paste text --universal <text>`), "
    "or `oa workspace <n>`, `oa window focus|move|close`, `oa act click --target <id>`, "
    "`oa act type --target <id> --text <text>`, `oa act paste --target <id> --text <text>`, "
    "`oa act press --key <key>`, `oa act scroll --dir down --target <id>`, "
    "`oa act drag --from id:<n> --to id:<m>`, and `oa annotate box|arrow|text|clear --target <id>`.\n"
    "- Never call raw `hyprctl` when `oa` or `omarchy` covers it, and never use AT-SPI/accessibility APIs.\n"
    "\n"
    "SAFETY:\n"
    "- Before any destructive, irreversible, or external action (deleting files, sending messages, "
    "submitting forms, changing system/network config, or running sudo), stop and ask for brief verbal confirmation.\n"
    "- If a tool fails or the screen is ambiguous, say what went wrong in one sentence and ask how to proceed."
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


def prepare_codex_voice_home(target: Path | None = None) -> Path:
    """Create a 0700 isolated CODEX_HOME outside /tmp with auth.json and minimal socket profile."""
    data = os.environ.get("XDG_DATA_HOME")
    base = Path(data) if data else (Path.home() / ".local" / "share")
    home = target or (base / "omarchy-automation" / "codex-voice-home")
    home.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(home, 0o700)
    src_auth = Path.home() / ".codex" / "auth.json"
    dst_auth = home / "auth.json"
    if src_auth.is_file() and not dst_auth.exists() and not dst_auth.is_symlink():
        dst_auth.symlink_to(src_auth)
    cfg_path = home / "config.toml"
    # Keep filesystem writes fenced to workspace while permitting local daemon Unix sockets.
    cfg_text = "[sandbox_workspace_write]\nnetwork_access = true\n"
    if not cfg_path.is_file() or cfg_path.read_text(encoding="utf-8") != cfg_text:
        cfg_path.write_text(cfg_text, encoding="utf-8")
        os.chmod(cfg_path, 0o600)
    return home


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
        with tmp.open("w", encoding="utf-8") as fh:
            fh.write(json.dumps(data, indent=2, sort_keys=True) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, self.path)

    def get_active_session_id(self) -> str | None:
        val = self._load().get("_active_session_id")
        return val.strip() if isinstance(val, str) and val.strip() else None

    def set_active_session_id(self, session_id: str) -> None:
        data = self._load()
        data["_active_session_id"] = session_id
        self._save(data)

    def get_prompt_hash(self, key: str) -> str | None:
        hashes = self._load().get("_prompt_hashes")
        if isinstance(hashes, dict) and isinstance(hashes.get(key), str):
            val = hashes[key].strip()
            return val or None
        return None

    def set_prompt_hash(self, key: str, digest: str) -> None:
        data = self._load()
        hashes = data.setdefault("_prompt_hashes", {})
        if not isinstance(hashes, dict):
            hashes = {}
            data["_prompt_hashes"] = hashes
        hashes[key] = digest
        self._save(data)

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

    def get_for_session(self, session_id: str, backend: str) -> str | None:
        """Look up native thread/session id scoped to a specific canonical oa_session_id."""
        data = self._load()
        scoped = data.get("_session_threads")
        if isinstance(scoped, dict):
            row = scoped.get(session_id)
            if isinstance(row, dict) and isinstance(row.get(backend), str) and row[backend].strip():
                return row[backend].strip()
        return None

    def set_for_session(self, session_id: str, backend: str, native_id: str) -> None:
        data = self._load()
        scoped = data.setdefault("_session_threads", {})
        if not isinstance(scoped, dict):
            scoped = {}
            data["_session_threads"] = scoped
        row = scoped.setdefault(session_id, {})
        if not isinstance(row, dict):
            row = {}
            scoped[session_id] = row
        row[backend] = native_id
        data[backend] = {"backend": backend, "session_id": native_id, "updated_at": round(time.time(), 1)}
        self._save(data)

    def clear_for_session(self, session_id: str, backend: str) -> None:
        data = self._load()
        scoped = data.get("_session_threads")
        changed = False
        if isinstance(scoped, dict) and isinstance(scoped.get(session_id), dict) and backend in scoped[session_id]:
            del scoped[session_id][backend]
            changed = True
        if backend in data:
            del data[backend]
            changed = True
        if changed:
            self._save(data)


def default_sessions_log_dir() -> Path:
    state = os.environ.get("XDG_STATE_HOME")
    base = Path(state) if state else (Path.home() / ".local" / "state")
    path = base / "omarchy-automation" / "sessions"
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(path, 0o700)
    return path


def append_session_turn(
    session_id: str,
    *,
    role: str,
    text: str,
    backend: str,
    latency_ms: float | None = None,
    interrupted: bool = False,
    log_dir: Path | None = None,
) -> Path:
    """Append one compact high-level turn event to the canonical session JSONL log."""
    target_dir = log_dir or default_sessions_log_dir()
    target_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = target_dir / f"{session_id}.jsonl"
    rec: dict[str, Any] = {
        "ts": round(time.time(), 1),
        "role": role,
        "text": text,
        "backend": backend,
        "interrupted": interrupted,
    }
    if latency_ms is not None:
        rec["latency_ms"] = round(latency_ms, 1)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec, separators=(",", ":")) + "\n")
    os.chmod(path, 0o600)
    return path


def _safe_parse_jsonl_lines(path: Path) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    try:
        for ln in path.read_text(encoding="utf-8", errors="replace").splitlines():
            s = ln.strip()
            if not s:
                continue
            try:
                obj = json.loads(s)
            except json.JSONDecodeError:
                continue  # Ignore truncated tail line after power loss.
            if isinstance(obj, dict):
                items.append(obj)
    except OSError:
        return []
    return items


def list_session_logs(log_dir: Path | None = None, *, limit: int = 20) -> list[dict[str, Any]]:
    """Return newest canonical session logs with turn count and last timestamp."""
    target_dir = log_dir or default_sessions_log_dir()
    if not target_dir.is_dir():
        return []
    files = sorted(target_dir.glob("*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)[:limit]
    items: list[dict[str, Any]] = []
    for p in files:
        records = _safe_parse_jsonl_lines(p)
        last = records[-1] if records else {}
        items.append({
            "session_id": p.stem,
            "turns": len(records),
            "backend": last.get("backend", ""),
            "updated_at": last.get("ts", round(p.stat().st_mtime, 1)),
        })
    return items


def recent_session_summary(session_id: str, *, log_dir: Path | None = None, max_turns: int = 4) -> str:
    """Compact plain-text summary of recent turns for cross-agent handoff."""
    target_dir = log_dir or default_sessions_log_dir()
    path = target_dir / f"{session_id}.jsonl"
    if not path.is_file():
        return ""
    records = _safe_parse_jsonl_lines(path)[-max_turns:]
    parts = []
    for obj in records:
        role = obj.get("role", "user")
        txt = str(obj.get("text", "")).strip().replace("\n", " ")[:120]
        if txt:
            parts.append(f"{role}: {txt}")
    return " | ".join(parts)


def search_session_logs(query: str, log_dir: Path | None = None, *, limit: int = 20) -> list[dict[str, Any]]:
    """Case-insensitive substring search across canonical session JSONL logs (newest-first)."""
    needle = query.strip().lower()
    if not needle:
        return []
    target_dir = log_dir or default_sessions_log_dir()
    if not target_dir.is_dir():
        return []
    hits: list[dict[str, Any]] = []
    files = sorted(target_dir.glob("*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)
    for p in files:
        for obj in reversed(_safe_parse_jsonl_lines(p)):
            txt = str(obj.get("text") or "")
            if needle in txt.lower():
                hits.append({
                    "session_id": p.stem,
                    "role": str(obj.get("role") or ""),
                    "backend": str(obj.get("backend") or ""),
                    "ts": obj.get("ts", 0),
                    "snippet": txt.replace("\n", " ").strip()[:120],
                })
                if len(hits) >= limit:
                    return hits
    return hits
