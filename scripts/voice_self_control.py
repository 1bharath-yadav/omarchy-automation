"""Local zero-LLM voice self-control commands (close/bye, idle/pause, new session, switch agent)."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

from lease_client import stop_lease

SelfAction = Literal["close_session", "idle", "new_session", "switch_backend"]

_PUNCT_RE = re.compile(r"[^a-z\s]+")
_LEAD_FILLERS = frozenset({"hey", "ok", "okay", "please", "um", "uh"})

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
    "omp": "omp",
    "o m p": "omp",
    "omipi": "omp",
    "omi pi": "omp",
    "oh my pi": "omp",
    "opencode": "opencode",
    "open code": "opencode",
    "claude": "claude",
}

_SWITCH_PREFIXES = ("switch to ", "switch backend to ", "use ")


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
    return " ".join(words)


def parse_self_command(text: str) -> SelfCommand | None:
    """Match short, unambiguous spoken self-control phrases; return None for normal prompts."""
    norm = _normalize(text)
    if not norm or len(norm.split()) > 5:
        return None
    # Guard against negations like "don't close" or "do not exit".
    if norm.startswith(("dont ", "do not ", "not ", "never ")) and norm not in _IDLE_PHRASES:
        return None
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
        await bridge.cmd_start()
        bridge._set_state("LISTENING", text="New session")
        return
    if cmd.action == "switch_backend":
        await bridge.cmd_switch_backend(cmd.arg)
        await bridge.cmd_start()
        bridge._set_state("LISTENING", text=f"Switched to {cmd.arg}")
