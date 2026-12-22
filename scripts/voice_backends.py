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

from voice_sessions import (
    DEFAULT_VOICE_PROMPT,
    VoiceSessionStore,
    load_voice_prompt,
    omp_voice_session_dir,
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


def _default_codex_voice_home() -> Path:
    data = os.environ.get("XDG_DATA_HOME")
    base = Path(data) if data else (Path.home() / ".local" / "share")
    return base / "omarchy-automation" / "codex-voice-home"


def prepare_codex_voice_home(target: Path | None = None) -> Path:
    """Create a 0700 isolated CODEX_HOME outside /tmp with only auth.json symlinked."""
    home = target or _default_codex_voice_home()
    home.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(home, 0o700)
    src_auth = Path.home() / ".codex" / "auth.json"
    dst_auth = home / "auth.json"
    if src_auth.is_file() and not dst_auth.exists() and not dst_auth.is_symlink():
        dst_auth.symlink_to(src_auth)
    return home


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


class CodexAppServerAdapter:
    """Adapter for `codex app-server --listen stdio://` (codex-cli 0.179.0 verified schema)."""

    name = "codex"

    def __init__(
        self,
        *,
        model: str | None = None,
        tools: str = "none",
        auto_approve: bool = False,
        effort: str = "low",
        system_prompt: str | None = None,
        session_store: VoiceSessionStore | None = None,
        binary: str = "codex",
        codex_home: Path | None = None,
        abort_timeout_sec: float = DEFAULT_ABORT_TIMEOUT_SEC,
        spawn_fn: Callable[..., Any] | None = None,
        on_event: Callable[[AgentEvent], None] | None = None,
        on_approval: Callable[[str, str], Any] | None = None,
    ) -> None:
        self.model = model
        self.tools = (tools or "none").strip()
        self.auto_approve = auto_approve
        self.effort = effort
        self.system_prompt = system_prompt if system_prompt is not None else load_voice_prompt()
        self.session_store = session_store
        self.binary = binary
        self.codex_home = codex_home
        self.abort_timeout_sec = abort_timeout_sec
        self._spawn_fn = spawn_fn or asyncio.create_subprocess_exec
        self._on_event = on_event
        self._on_approval = on_approval
        self._proc: asyncio.subprocess.Process | None = None
        self._stderr_buf: collections.deque[str] = collections.deque(maxlen=STDERR_MAXLINES)
        self._stderr_task: asyncio.Task[None] | None = None
        self._req_id = 0
        self._thread_id: str | None = None
        self._active_turn_id_str: str | None = None
        self._active_turn_num = 0
        self._aborted = False
        self._start_lock = asyncio.Lock()
        self._settled = asyncio.Event()
        self._settled.set()

    def probe(self) -> tuple[bool, str]:
        path = shutil.which(self.binary)
        return (True, path) if path else (False, f"{self.binary} CLI not found in PATH")

    def _next_id(self) -> int:
        self._req_id += 1
        return self._req_id

    async def _write_json(self, obj: dict[str, Any]) -> None:
        if self._proc is None or self._proc.stdin is None or self._proc.returncode is not None:
            raise BackendError("codex process is not running")
        self._proc.stdin.write((json.dumps(obj, separators=(",", ":")) + "\n").encode("utf-8"))
        await self._proc.stdin.drain()

    async def _rpc_call(self, method: str, params: dict[str, Any], *, timeout: float = 15.0) -> dict[str, Any]:
        assert self._proc is not None and self._proc.stdout is not None
        rid = self._next_id()
        await self._write_json({"id": rid, "method": method, "params": params})
        deadline = asyncio.get_running_loop().time() + timeout
        while True:
            rem = deadline - asyncio.get_running_loop().time()
            if rem <= 0:
                raise BackendError(f"codex {method} timed out")
            obj = await asyncio.wait_for(_read_jsonl_line(self._proc.stdout), timeout=rem)
            if obj is None:
                raise BackendError(f"codex exited during {method}")
            if obj.get("id") == rid:
                if "error" in obj:
                    raise BackendError(f"codex {method} error: {obj['error']}")
                return obj.get("result") or {}

    async def start(self) -> None:
        async with self._start_lock:
            if self._proc is not None and self._proc.returncode is None and self._thread_id:
                return
            ok, msg = self.probe()
            if not ok:
                raise BackendNotInstalledError(msg)
            home = prepare_codex_voice_home(self.codex_home)
            env = {**os.environ, "CODEX_HOME": str(home)}
            self._proc = await self._spawn_fn(
                self.binary, "app-server", "--listen", "stdio://",
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                limit=MAX_LINE_BYTES,
                env=env,
            )
            self._stderr_buf.clear()
            self._stderr_task = asyncio.create_task(_drain_stderr(self._proc.stderr, self._stderr_buf, "codex"))
            await self._rpc_call("initialize", {"clientInfo": {"name": "oa-voice", "version": "1.0.0"}})
            sandbox = "read-only" if self.tools in ("", "none") else "workspace-write"
            approval = "never" if self.auto_approve else "on-request"
            common_params: dict[str, Any] = {
                "approvalPolicy": approval,
                "sandbox": sandbox,
                "developerInstructions": self.system_prompt,
            }
            if self.model:
                common_params["model"] = self.model

            res: dict[str, Any] | None = None
            saved_tid = self.session_store.get("codex") if self.session_store is not None else None
            if saved_tid:
                try:
                    res = await self._rpc_call("thread/resume", {"threadId": saved_tid, **common_params})
                except BackendError as exc:
                    _log(f"codex thread/resume failed ({exc}); starting fresh thread")
                    if self.session_store is not None:
                        self.session_store.clear("codex")
            if res is None:
                res = await self._rpc_call("thread/start", {"ephemeral": False, **common_params})
            self._thread_id = str((res.get("thread") or {}).get("id") or "")
            if not self._thread_id:
                raise BackendError("codex thread/start returned no thread id")
            if self.session_store is not None:
                self.session_store.set("codex", self._thread_id)
            self._settled.set()
            self._aborted = False

    async def _handle_approval(self, obj: dict[str, Any]) -> None:
        req_id = obj.get("id")
        params = obj.get("params") or {}
        cmd_str = str(params.get("command") or obj.get("method") or "")
        if self._on_event is not None:
            self._on_event(AgentEvent(kind="approval_request", text=cmd_str, meta={"id": str(req_id)}))
        if self.auto_approve:
            decision = "accept"
        elif self._on_approval is not None:
            allowed = await self._on_approval(str(req_id), cmd_str)
            decision = "accept" if allowed else "decline"
        else:
            decision = "decline"
        _log(f"codex approval {obj.get('method')} cmd={cmd_str!r} decision={decision}")
        await self._write_json({"id": req_id, "result": {"decision": decision}})

    async def send_user(self, text: str, *, turn_id: int) -> AsyncIterator[str]:
        if not self._settled.is_set():
            try:
                await asyncio.wait_for(self._settled.wait(), timeout=self.abort_timeout_sec)
            except TimeoutError:
                await self.close()
        await self.start()
        assert self._proc is not None and self._proc.stdout is not None and self._thread_id
        self._active_turn_num = turn_id
        self._aborted = False
        self._settled.clear()
        rid = self._next_id()
        params: dict[str, Any] = {
            "threadId": self._thread_id,
            "input": [{"type": "text", "text": text}],
            "effort": self.effort,
        }
        await self._write_json({"id": rid, "method": "turn/start", "params": params})
        try:
            while True:
                obj = await _read_jsonl_line(self._proc.stdout)
                if obj is None:
                    raise BackendError("codex closed stdout mid-turn")
                if obj.get("id") == rid and "result" in obj:
                    self._active_turn_id_str = str(((obj["result"]).get("turn") or {}).get("id") or "")
                    continue
                method = obj.get("method")
                if method == "item/commandExecution/requestApproval" or method == "item/fileChange/requestApproval":
                    await self._handle_approval(obj)
                elif method == "item/agentMessage/delta":
                    delta = (obj.get("params") or {}).get("delta")
                    if isinstance(delta, str) and delta and not self._aborted and self._active_turn_num == turn_id:
                        yield delta
                elif method == "turn/completed":
                    self._active_turn_id_str = None
                    self._settled.set()
                    return
                elif method == "error":
                    err_p = obj.get("params") or {}
                    _log(f"codex turn error: {err_p.get('error')}")
                    if not err_p.get("willRetry"):
                        self._active_turn_id_str = None
                        self._settled.set()
                        return
        finally:
            if self._active_turn_num == turn_id:
                self._settled.set()

    async def interrupt(self) -> None:
        self._aborted = True
        if self._proc is None or self._proc.returncode is not None:
            self._settled.set()
            return
        if self._thread_id and self._active_turn_id_str:
            try:
                await self._write_json({
                    "id": self._next_id(),
                    "method": "turn/interrupt",
                    "params": {"threadId": self._thread_id, "turnId": self._active_turn_id_str},
                })
            except (BackendError, OSError):
                await self.close()
                self._settled.set()
                return
        if not self._settled.is_set():
            try:
                await asyncio.wait_for(self._settled.wait(), timeout=self.abort_timeout_sec)
            except TimeoutError:
                _log("codex interrupt timed out; killing subprocess")
                await self.close()
        self._settled.set()

    async def close(self) -> None:
        if self._stderr_task is not None:
            self._stderr_task.cancel()
            self._stderr_task = None
        proc = self._proc
        self._proc = None
        self._thread_id = None
        self._active_turn_id_str = None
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
    auto_approve: bool = False,
    fallback: str = "omp",
) -> AgentBackend:
    """Instantiate configured backend after probing PATH availability."""
    session_store = VoiceSessionStore()
    registry: dict[str, Callable[[], AgentBackend]] = {
        "omp": lambda: OmpRpcAdapter(model=model, tools=tools, auto_approve=auto_approve, session_store=session_store),
        "codex": lambda: CodexAppServerAdapter(model=model, tools=tools, auto_approve=auto_approve, session_store=session_store),
        "claude": ClaudeStreamJsonAdapter,
    }
    choice = (backend or "codex").strip().lower()
    if choice not in registry:
        raise ValueError(f"unknown voice backend {choice!r}; expected omp, codex, or claude")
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
