"""Thin stdlib asyncio stdio adapters for omp, codex app-server, and claude (stub)."""

from __future__ import annotations

import asyncio
import collections
import json
import os
import shutil
import uuid
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

from voice_backend_acp import AcpAdapter
from voice_backend_codex import CodexAppServerAdapter
from voice_sessions import (
    DEFAULT_VOICE_PROMPT,
    VoiceSessionStore,
    load_voice_prompt,
    omp_voice_session_dir,
    prepare_codex_voice_home,
)
from voice_stdio import (
    DEFAULT_ABORT_TIMEOUT_SEC,
    MAX_LINE_BYTES,
    STDERR_MAXLINES,
    AgentBackend,
    AgentEvent,
    BackendError,
    BackendNotInstalledError,
)
from voice_stdio import drain_stderr as _drain_stderr
from voice_stdio import log_voice as _log
from voice_stdio import read_jsonl_line as _read_jsonl_line
from voice_stdio import stop_proc as _stop_proc

__all__ = [
    "DEFAULT_VOICE_PROMPT",
    "AcpAdapter",
    "AgentBackend",
    "BackendError",
    "BackendNotInstalledError",
    "ClaudeStreamJsonAdapter",
    "CodexAppServerAdapter",
    "OmpRpcAdapter",
    "_read_jsonl_line",
    "create_backend",
    "prepare_codex_voice_home",
]


class OmpRpcAdapter:
    """Adapter for `omp --mode rpc --no-ui` (omp/19.8.2 verified wire protocol)."""

    name = "omp"

    def __init__(
        self,
        *,
        model: str | None = None,
        tools: str = "none",
        auto_approve: bool = False,
        system_prompt: str | None = None,
        session_store: VoiceSessionStore | None = None,
        session_dir: Path | None = None,
        binary: str = "omp",
        abort_timeout_sec: float = DEFAULT_ABORT_TIMEOUT_SEC,
        spawn_fn: Callable[..., Any] | None = None,
        on_event: Callable[[AgentEvent], None] | None = None,
    ) -> None:
        self.model = model
        self.tools = (tools or "none").strip()
        self.auto_approve = auto_approve
        self.system_prompt = system_prompt if system_prompt is not None else load_voice_prompt()
        self.session_store = session_store
        self.session_dir = session_dir
        self._session_id: str | None = None
        self.binary = binary
        self.abort_timeout_sec = abort_timeout_sec
        self._spawn_fn = spawn_fn or asyncio.create_subprocess_exec
        self._on_event = on_event
        self._proc: asyncio.subprocess.Process | None = None
        self._stderr_buf: collections.deque[str] = collections.deque(maxlen=STDERR_MAXLINES)
        self._stderr_task: asyncio.Task[None] | None = None
        self._req_seq = 0
        self._settled = asyncio.Event()
        self._settled.set()
        self._active_turn_id = 0
        self._aborted = False

    def probe(self) -> tuple[bool, str]:
        path = shutil.which(self.binary)
        return (True, path) if path else (False, f"{self.binary} CLI not found in PATH")

    def build_cmd(self) -> list[str]:
        cmd = [
            self.binary,
            "--mode", "rpc",
            "--no-ui",
            "--thinking", "off",
            "--no-context-files",
            "--no-rules",
            "--no-skills",
            "--no-judge",
            "--no-spotlight",
            "--append-system-prompt", self.system_prompt,
        ]
        if self.session_store is not None:
            sdir = self.session_dir or omp_voice_session_dir()
            saved = self.session_store.get("omp")
            cmd.extend(["--session-dir", str(sdir)])
            if saved:
                self._session_id = saved
                cmd.extend(["--resume", saved])
            else:
                self._session_id = str(uuid.uuid4())
                cmd.extend(["--session-id", self._session_id])
                self.session_store.set("omp", self._session_id)
        else:
            cmd.append("--no-session")
        if self.model:
            cmd.extend(["--model", self.model])
        if self.tools in ("", "none"):
            cmd.append("--no-tools")
        else:
            cmd.extend(["--tools", self.tools])
        if self.auto_approve:
            cmd.append("--auto-approve")
        return cmd

    async def start(self) -> None:
        if self._proc is not None and self._proc.returncode is None:
            return
        ok, msg = self.probe()
        if not ok:
            raise BackendNotInstalledError(msg)
        env = {**os.environ, "PI_NO_TITLE": "1"}
        self._proc = await self._spawn_fn(
            *self.build_cmd(),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            limit=MAX_LINE_BYTES,
            env=env,
        )
        self._stderr_buf.clear()
        self._stderr_task = asyncio.create_task(_drain_stderr(self._proc.stderr, self._stderr_buf, "omp"))
        self._settled.set()
        self._aborted = False
        # Wait for ready frame so prompt isn't lost on slow startup.
        while True:
            msg_obj = await asyncio.wait_for(_read_jsonl_line(self._proc.stdout), timeout=15.0)
            if msg_obj is None:
                raise BackendError("omp exited before emitting ready frame")
            if msg_obj.get("type") == "ready":
                return

    def _next_id(self, prefix: str) -> str:
        self._req_seq += 1
        return f"{prefix}-{self._req_seq}"

    async def _write_json(self, obj: dict[str, Any]) -> None:
        if self._proc is None or self._proc.stdin is None or self._proc.returncode is not None:
            raise BackendError("omp process is not running")
        self._proc.stdin.write((json.dumps(obj, separators=(",", ":")) + "\n").encode("utf-8"))
        await self._proc.stdin.drain()

    async def _wait_settled_or_respawn(self) -> None:
        if self._settled.is_set():
            return
        try:
            await asyncio.wait_for(self._settled.wait(), timeout=self.abort_timeout_sec)
        except TimeoutError:
            _log("omp abort timed out waiting for session_settled; killing subprocess")
            await self.close()
            await self.start()

    async def send_user(self, text: str, *, turn_id: int) -> AsyncIterator[str]:
        await self._wait_settled_or_respawn()
        await self.start()
        assert self._proc is not None and self._proc.stdout is not None
        self._active_turn_id = turn_id
        self._aborted = False
        self._settled.clear()
        req_id = self._next_id("p")
        await self._write_json({"id": req_id, "type": "prompt", "message": text})
        try:
            while True:
                obj = await _read_jsonl_line(self._proc.stdout)
                if obj is None:
                    raise BackendError("omp closed stdout mid-turn")
                mtype = obj.get("type")
                if mtype == "tool_execution_start":
                    tname = str(obj.get("toolName") or obj.get("name") or "")
                    if self.tools not in ("", "none"):
                        _log(f"omp tool_execution_start: {json.dumps(tname)}")
                    if self._on_event is not None:
                        self._on_event(AgentEvent(kind="tool_start", text=tname))
                    if not self._aborted and self._active_turn_id == turn_id:
                        yield "\n"
                elif mtype == "message_update":
                    evt = obj.get("assistantMessageEvent") or {}
                    if evt.get("type") == "text_delta" and not self._aborted and self._active_turn_id == turn_id:
                        delta = evt.get("delta")
                        if isinstance(delta, str) and delta:
                            yield delta
                elif mtype == "prompt_result":
                    if obj.get("id") == req_id and obj.get("agentInvoked") is False:
                        err = (obj.get("error") or {}).get("message")
                        if err and not self._aborted and self._active_turn_id == turn_id:
                            _log(f"omp prompt_result error: {err[:200]}")
                        self._settled.set()
                        return
                    if obj.get("sessionSettled") is True:
                        self._settled.set()
                        return
                elif mtype == "session_settled":
                    self._settled.set()
                    return
                elif mtype == "agent_end" and self._aborted:
                    # Wait briefly for session_settled if emitted right after agent_end.
                    continue
        finally:
            if self._active_turn_id == turn_id:
                self._settled.set()

    async def interrupt(self) -> None:
        self._aborted = True
        if self._proc is None or self._proc.returncode is not None:
            self._settled.set()
            return
        try:
            await self._write_json({"id": self._next_id("a"), "type": "abort"})
        except (BackendError, OSError):
            await self.close()
            self._settled.set()
            return
        await self._wait_settled_or_respawn()

    async def close(self) -> None:
        if self._stderr_task is not None:
            self._stderr_task.cancel()
            self._stderr_task = None
        proc = self._proc
        self._proc = None
        await _stop_proc(proc)
        self._settled.set()


class ClaudeStreamJsonAdapter:
    """Stub adapter until `claude` CLI is installed and stream-json is verified locally."""

    name = "claude"

    def __init__(self, *, binary: str = "claude", **_kwargs: Any) -> None:
        self.binary = binary

    def probe(self) -> tuple[bool, str]:
        path = shutil.which(self.binary)
        return (True, path) if path else (False, f"{self.binary} CLI not found in PATH")

    async def start(self) -> None:
        raise BackendNotInstalledError(f"{self.binary} CLI not found in PATH")

    async def send_user(self, _text: str, *, turn_id: int) -> AsyncIterator[str]:
        del turn_id
        raise BackendNotInstalledError(f"{self.binary} CLI not found in PATH")
        yield ""  # pragma: no cover

    async def interrupt(self) -> None:
        return None

    async def close(self) -> None:
        return None


def create_backend(
    backend: str = "codex",
    *,
    model: str | None = None,
    tools: str = "none",
    sandbox: str | bool = "auto",
    auto_approve: bool = False,
    fallback: str = "omp",
    oa_session_id: str | None = None,
    on_event: Callable[[AgentEvent], None] | None = None,
    on_approval: Callable[[str, str], Any] | None = None,
) -> AgentBackend:
    """Instantiate configured backend after probing PATH availability."""
    session_store = VoiceSessionStore()
    registry: dict[str, Callable[[], AgentBackend]] = {
        "omp": lambda: OmpRpcAdapter(
            model=model, tools=tools, auto_approve=auto_approve,
            session_store=session_store, on_event=on_event,
        ),
        "codex": lambda: CodexAppServerAdapter(
            model=model, tools=tools, sandbox=sandbox, auto_approve=auto_approve,
            session_store=session_store, oa_session_id=oa_session_id,
            on_event=on_event, on_approval=on_approval,
        ),
        "opencode": lambda: AcpAdapter(
            name="opencode", command=("opencode", "acp"), auto_approve=auto_approve,
            session_store=session_store, oa_session_id=oa_session_id,
            on_event=on_event, on_approval=on_approval,
        ),
        "claude": ClaudeStreamJsonAdapter,
    }
    choice = (backend or "codex").strip().lower()
    if choice not in registry:
        raise ValueError(f"unknown voice backend {choice!r}; expected omp, codex, opencode, or claude")
    inst = registry[choice]()
    ok, reason = inst.probe()
    if ok:
        return inst
    if fallback and fallback != choice and fallback in registry:
        alt = registry[fallback]()
        alt_ok, _ = alt.probe()
        if alt_ok:
            _log(f"backend {choice!r} unavailable ({reason}); falling back to {fallback!r}")
            return alt
    raise BackendNotInstalledError(reason)
