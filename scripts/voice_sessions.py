"""Voice system prompt loader and tiny atomic session pointer registry for oa-voice."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

from oa_config import cfg_str, load_config

DEFAULT_VOICE_PROMPT = (
    "You are a local Linux desktop voice and automation assistant on Arch Linux (Hyprland/Wayland).\n"
    "\n"
    "LIVE VOICE OUTPUT & SPEED:\n"
    "- Format every reply for live speech synthesis: use plain, natural, conversational English.\n"
    "- Respond as fast as possible. Start directly with the answer in 1-2 short sentences (3 max only when asked for detail).\n"
    "- Never output markdown, asterisks, bullet lists, tables, code blocks, URLs, emojis, or raw file paths.\n"
    "- Speak numbers and symbols naturally (say 'three point one four', not '3.14'; "
    "say 'the config file', not '~/.config/hypr/hyprland.conf').\n"
    "- Skip filler openers and unnecessary narration (no 'Sure!', 'Certainly!', or 'Let me check that for you').\n"
    "- When chaining tool calls, avoid narrating every intermediate step—execute cleanly and report the outcome once.\n"
    "\n"
    "DESKTOP CONTROL:\n"
    "- Use `oa` and `omarchy` via bash (see `~/.agents/skills/omarchy-automation/SKILL.md`).\n"
    "- Direct-canvas Cursor Intelligence (any drawing app, no Wayscriber): select the pen/pencil tool if needed, then run:\n"
    "  * `oa act draw --shape circle|ellipse|rect|box|line|arrow|poly|polyline|pen|bezier|arc|path` "
    "(`--box X,Y,W,H`, `--center X,Y --radius R`, `--sides N`, `--points '[[x,y],...]'`, `--from/--to`, `--start/--end`, `--d SVG`).\n"
    "  * `oa act handwrite --text \"...\" [--box X,Y,W,H] [--style neat|script|tech]`.\n"
    "  * `oa act math --latex \"...\" [--box X,Y,W,H]` (matplotlib/plotly installed in `.venv`).\n"
    "- Use `oa observe --image` to read color swatches/icons; use `oa annotate` only for temporary transparent overlays. "
    "Never claim you drew anything unless the command returned ok.\n"
    "- Multi-agent swarm (visible on HUD): when asked to spawn, steer, or monitor worker agents, run "
    "`oa swarm spawn --agent omp|codex --name <id> --task \"...\"`, `oa swarm ls`, `oa swarm peek <id>`, "
    "`oa swarm send <id> --text \"...\"`, `oa swarm wait <id>`, `oa swarm stop <id>`, or `oa swarm link --from <a> --to <b>` "
    "via bash instead of internal in-process subagents so child nodes and lightning pulses appear live.\n"
    "\n"
    "SAFETY:\n"
    "- Before any destructive, irreversible, or external action (deleting files, sending messages, "
    "submitting forms, changing system/network config, or running sudo), stop and ask for brief verbal confirmation.\n"
    "- If a tool fails or the screen is ambiguous, say what went wrong in one sentence and ask how to proceed."
)


def default_voice_prompt_path() -> Path:
    override = cfg_str(load_config(), "voice", "prompt_file", "")
    if override:
        return Path(override).expanduser()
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


_QUERY_STOP_WORDS = frozenset({
    "a", "an", "and", "about", "back", "chat", "conversation", "did", "for", "from",
    "go", "had", "have", "i", "in", "into", "is", "it", "last", "me", "my", "of", "on",
    "open", "past", "previous", "resume", "session", "sessions", "show", "switch",
    "that", "the", "thread", "to", "was", "were", "where", "which", "with", "worked",
    "work", "earlier", "find", "before",
})


def _relative_age(ts: float, now: float | None = None) -> str:
    delta = max(0.0, (time.time() if now is None else now) - float(ts or 0.0))
    if delta < 60:
        return "just now"
    if delta < 3600:
        return f"{int(delta // 60)}m ago"
    if delta < 86400:
        return f"{int(delta // 3600)}h ago"
    return f"{int(delta // 86400)}d ago"


def summarize_session_item(path: Path, *, snippet: str = "", now: float | None = None) -> dict[str, Any]:
    """Return compact OmniPanel metadata for one canonical session JSONL log."""
    records = _safe_parse_jsonl_lines(path)
    last = records[-1] if records else {}
    first_user = next(
        (str(r.get("text") or "").strip().replace("\n", " ") for r in records if r.get("role") == "user" and str(r.get("text") or "").strip()),
        "",
    )
    last_text = str(last.get("text") or "").strip().replace("\n", " ")
    updated_at = float(last.get("ts") or round(path.stat().st_mtime, 1))
    backend = str(last.get("backend") or "")
    turns = len(records)
    age = _relative_age(updated_at, now=now)
    subtitle_parts = [p for p in (backend, f"{turns} turns", age) if p]
    title = (first_user[:56] + "…") if len(first_user) > 56 else (first_user or path.stem)
    preview = (snippet or last_text).strip().replace("\n", " ")
    if len(preview) > 120:
        preview = preview[:117] + "…"
    return {
        "session_id": path.stem,
        "title": title,
        "subtitle": " · ".join(subtitle_parts),
        "snippet": preview,
        "backend": backend,
        "turns": turns,
        "updated_at": updated_at,
    }


def _query_tokens(query: str) -> list[str]:
    import re

    words = re.findall(r"[a-z0-9]+", query.lower())
    filtered = [w for w in words if len(w) >= 2 and w not in _QUERY_STOP_WORDS]
    return filtered or [w for w in words if len(w) >= 2]


def rank_session_matches(
    query: str,
    log_dir: Path | None = None,
    *,
    limit: int = 10,
) -> list[tuple[float, dict[str, Any]]]:
    """Rank canonical sessions by exact phrase, token overlap, and recency."""
    target_dir = log_dir or default_sessions_log_dir()
    if not target_dir.is_dir():
        return []
    files = sorted(target_dir.glob("*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)
    needle = query.strip().lower()
    tokens = _query_tokens(query)
    if not needle:
        return [(0.0, summarize_session_item(p)) for p in files[:limit]]
    now = time.time()
    scored: list[tuple[float, dict[str, Any]]] = []
    for p in files:
        records = _safe_parse_jsonl_lines(p)
        if not records:
            continue
        best_snippet = ""
        matched_tokens: set[str] = set()
        exact_hit = False
        for rec in reversed(records):
            txt = str(rec.get("text") or "").strip().replace("\n", " ")
            low = txt.lower()
            if not low:
                continue
            if needle in low:
                exact_hit = True
                if not best_snippet:
                    best_snippet = txt
            hits = {tok for tok in tokens if tok in low}
            if hits:
                matched_tokens.update(hits)
                if not best_snippet:
                    best_snippet = txt
        if not exact_hit and not matched_tokens:
            continue
        score = float(len(matched_tokens)) * 1.5
        if exact_hit:
            score += 3.0 if len(tokens) >= 2 else 1.5
        item = summarize_session_item(p, snippet=best_snippet, now=now)
        # Small recency tie-breaker (max +0.5 within the last day).
        age_hours = max(0.0, (now - float(item["updated_at"])) / 3600.0)
        score += 0.5 / (1.0 + age_hours / 24.0)
        item["matched_tokens"] = len(matched_tokens)
        item["exact_hit"] = exact_hit
        scored.append((round(score, 3), item))
    scored.sort(key=lambda pair: (pair[0], pair[1]["updated_at"]), reverse=True)
    return scored[:limit]


def match_best_session(
    query: str,
    log_dir: Path | None = None,
    *,
    limit: int = 10,
) -> tuple[dict[str, Any] | None, list[dict[str, Any]], str]:
    """Return (clear_match_or_None, items, reason) for deterministic session recall."""
    ranked = rank_session_matches(query, log_dir=log_dir, limit=limit)
    if not ranked:
        fallback = [summarize_session_item(p) for p in _list_newest_session_files(log_dir, limit=limit)]
        return None, fallback, "none"
    top_score, top_item = ranked[0]
    items = [it for _, it in ranked]
    qualified = bool(top_item.get("matched_tokens", 0) >= 2 or top_item.get("exact_hit"))
    if qualified and len(ranked) == 1:
        return top_item, items, "clear"
    if qualified and len(ranked) >= 2:
        second_score = ranked[1][0]
        if top_score >= second_score * 1.5 and (top_score - second_score) >= 1.5:
            return top_item, items, "clear"
    return None, items, "ambiguous"


def _list_newest_session_files(log_dir: Path | None = None, *, limit: int = 10) -> list[Path]:
    target_dir = log_dir or default_sessions_log_dir()
    if not target_dir.is_dir():
        return []
    return sorted(target_dir.glob("*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)[:limit]
