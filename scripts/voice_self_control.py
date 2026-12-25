"""Local zero-LLM voice self-control commands (close/bye, idle/pause, new session, switch agent)."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

from lease_client import stop_lease

SelfAction = Literal["close_session", "idle", "new_session", "switch_backend", "open_panel", "close_panel", "find_session"]

_PUNCT_RE = re.compile(r"[^a-z\s]+")
_LEAD_FILLERS = frozenset({"hey", "ok", "okay", "please", "um", "uh"})
_POLITE_PREFIX_RE = re.compile(
    r"^(?:(?:can|could|would|will)\s+you\s+(?:please\s+)?|please\s+|i\s+mean\s+|i\s+am\s+asking\s+(?:about|for)\s+|no\s+i\s+am\s+asking\s+(?:about|for)\s+)"
)

_CLOSE_PHRASES = frozenset({
    "close",
    "close session",
    "close yourself",
    "bye",
    "bye bye",
    "goodbye",
    "good bye",
    "exit",
    "quit",
    "see you",
    "shut down",
    "shutdown",
    "stop session",
})

_IDLE_PHRASES = frozenset({
    "pause",
    "standby",
    "stand by",
    "sleep",
    "go to sleep",
    "go idle",
    "stop listening",
    "never mind",
    "nevermind",
})

_NEW_SESSION_PHRASES = frozenset({
    "new session",
    "new chat",
    "reset session",
    "reset chat",
    "start over",
    "clear chat",
})

_BACKEND_ALIASES: dict[str, str] = {
    "codex": "codex",
    "code x": "codex",
    "code ex": "codex",
    "codec": "codex",
    "codecs": "codex",
    "omp": "omp",
    "o m p": "omp",
    "omd": "omp",
    "o m d": "omp",
    "omipi": "omp",
    "omi pi": "omp",
    "oh my pi": "omp",
    "oh my pie": "omp",
    "opencode": "opencode",
    "open code": "opencode",
    "claude": "claude",
}

_SWITCH_PREFIXES = ("switch to ", "switch backend to ", "use ")

_OPEN_PANEL_RE = re.compile(
    r"^(?:(?:open|show|list)(?:\s+me)?\s+)?(?:the\s+|my\s+|your\s+)?"
    r"(?:session|sessions|season|thread|threads|omni|obni|od|omnipanel)\s+(?:panel|panels|list|picker|history)$"
    r"|^(?:open|show|list)(?:\s+me)?\s+(?:the\s+|my\s+|your\s+)?"
    r"(?:session|sessions|season|thread|threads|panel|panels|omni|obni|omnipanel)(?:\s+history)?$"
    r"|^(?:the\s+|my\s+)?(?:session|sessions|season|omni|obni|omnipanel)\s*(?:panel|panels|history)$"
    r"|^history\s+of\s+(?:the\s+|my\s+|your\s+)?(?:session|sessions)$"
)

_CLOSE_PANEL_PHRASES = frozenset({
    "close panel",
    "close the panel",
    "close omni panel",
    "close the omni panel",
    "close omnipanel",
    "close session panel",
    "close sessions panel",
    "close sessions",
    "hide panel",
    "hide omni panel",
    "dismiss panel",
})

_SESSION_RECALL_RE = re.compile(
    r"^(?:go (?:back )?to|open|resume|switch to|back to|find)"
    r"\s+(?:the\s+|my\s+)?(?:previous|last|earlier|old)?\s*(?:session|sessions|season|thread|chat)"
    r"(?:\s+(?:about|on|for|with|where i worked on|where we worked on|where i talked about))?\s+(.+)$"
)

_CONFIRM_YES = frozenset({
    "yes", "yeah", "yep", "sure", "ok", "okay", "open it", "open panel", "open the panel",
    "open sessions", "open session panel", "open the session panel", "show me", "please", "go ahead", "do it",
})
_CONFIRM_NO = frozenset({"no", "nope", "cancel", "never mind", "nevermind", "skip", "not now", "dont", "do not"})


def parse_pending_confirm(text: str) -> bool | None:
    """Parse a short yes/no reply for a pending OmniPanel confirmation prompt."""
    norm = _normalize(text)
    if not norm or len(norm.split()) > 5:
        return None
    if norm in _CONFIRM_YES or norm.startswith(("yes ", "yeah ", "yep ")):
        return True
    if norm in _CONFIRM_NO or norm.startswith(("no ", "nope ", "dont ", "do not ")):
        return False
    return None


@dataclass(frozen=True)
class SelfCommand:
    action: SelfAction
    arg: str = ""


def _normalize(text: str) -> str:
    cleaned = text.lower().replace("'", "")
    words = _PUNCT_RE.sub(" ", cleaned).split()
    while words and words[0] in _LEAD_FILLERS and len(words) > 1:
        words.pop(0)
    if words and words[-1] == "please" and len(words) > 1:
        words.pop()
    norm = " ".join(words)
    stripped = _POLITE_PREFIX_RE.sub("", norm).strip()
    return stripped or norm


def parse_self_command(text: str) -> SelfCommand | None:
    """Match short, unambiguous spoken self-control phrases; return None for normal prompts."""
    norm = _normalize(text)
    if not norm:
        return None
    # Guard against negations like "don't close" or "do not exit".
    if norm.startswith(("dont ", "do not ", "not ", "never ")) and norm not in _IDLE_PHRASES:
        return None
    if len(norm.split()) <= 12:
        m = _SESSION_RECALL_RE.match(norm)
        if m:
            topic = m.group(1).strip()
            if topic and topic not in ("panel", "picker", "menu", "list"):
                return SelfCommand("find_session", topic)
    if len(norm.split()) > 7:
        return None
    if norm in _CLOSE_PANEL_PHRASES:
        return SelfCommand("close_panel")
    if _OPEN_PANEL_RE.match(norm):
        return SelfCommand("open_panel")
    if norm in _CLOSE_PHRASES:
        return SelfCommand("close_session")
    if norm in _IDLE_PHRASES:
        return SelfCommand("idle")
    if norm in _NEW_SESSION_PHRASES:
        return SelfCommand("new_session")
    for prefix in _SWITCH_PREFIXES:
        if norm.startswith(prefix):
            rest = norm[len(prefix):].strip()
            target = _BACKEND_ALIASES.get(rest)
            if target is not None:
                return SelfCommand("switch_backend", target)
    return None


async def execute_self_command(
    bridge: Any,
    cmd: SelfCommand,
    *,
    stop_fn: Callable[[], bool] = stop_lease,
) -> None:
    """Execute a local self-control command directly without calling the agent backend."""
    if cmd.action == "close_session":
        bridge._set_state("IDLE", text="Closing")
        await bridge.cmd_interrupt()
        await asyncio.to_thread(stop_fn)
        return
    if cmd.action == "idle":
        await bridge.cmd_interrupt()
        return
    if cmd.action == "new_session":
        await bridge.cmd_new_session()
        res = await bridge.cmd_start()
        if res.get("ok"):
            bridge._set_state("LISTENING", text="New session")
        return
    if cmd.action == "switch_backend":
        sw = await bridge.cmd_switch_backend(cmd.arg)
        res = await bridge.cmd_start()
        if sw.get("ok") and res.get("ok"):
            bridge._set_state("LISTENING", text=f"Switched to {cmd.arg}")
        return
    if cmd.action == "open_panel":
        await bridge.open_sessions_panel(query=cmd.arg)
        return
    if cmd.action == "close_panel":
        await bridge.close_sessions_panel()
        return
    if cmd.action == "find_session":
        await bridge.recall_session(cmd.arg)
