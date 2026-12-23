"""Thin stdlib asyncio ACP (Agent Client Protocol v1) adapter for native-ACP CLIs like `opencode acp`."""

from __future__ import annotations

import asyncio
import collections
import json
import os
import shutil
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

from voice_sessions import VoiceSessionStore, load_voice_prompt
from voice_stdio import (
    DEFAULT_ABORT_TIMEOUT_SEC,
    MAX_LINE_BYTES,
    STDERR_MAXLINES,
    AgentEvent,
    BackendError,
    BackendNotInstalledError,
)
from voice_stdio import drain_stderr as _drain_stderr
from voice_stdio import log_voice as _log
from voice_stdio import read_jsonl_line as _read_jsonl_line
from voice_stdio import stop_proc as _stop_proc


class AcpAdapter:
    """Stdio JSON-RPC 2.0 client speaking ACP v1 (verified against `opencode acp` 2.6.4)."""

    def __init__(
        self,
        *,
        name: str = "opencode",
        command: tuple[str, ...] = ("opencode", "acp"),
        cwd: Path | None = None,
        model: str | None = None,
        effort: str | None = None,
        mode: str | None = None,
        system_prompt: str | None = None,
        auto_approve: bool = False,
        session_store: VoiceSessionStore | None = None,
        oa_session_id: str | None = None,
        abort_timeout_sec: float = DEFAULT_ABORT_TIMEOUT_SEC,
        spawn_fn: Callable[..., Any] | None = None,
        on_event: Callable[[AgentEvent], None] | None = None,
        on_approval: Callable[[str, str], Any] | None = None,
    ) -> None:
        self.name = name
        self.command = command
        self.cwd = str((cwd or Path.cwd()).resolve())
        self.model = (model or "").strip() or None
        self.effort = (effort or "").strip() or None
        self.mode = (mode or "").strip() or None
        self.system_prompt = system_prompt if system_prompt is not None else load_voice_prompt()
        self.auto_approve = auto_approve
        self.session_store = session_store
        self.oa_session_id = oa_session_id
        self.abort_timeout_sec = abort_timeout_sec
        self._spawn_fn = spawn_fn or asyncio.create_subprocess_exec
        self._on_event = on_event
        self._on_approval = on_approval
        self._proc: asyncio.subprocess.Process | None = None
        self._stderr_buf: collections.deque[str] = collections.deque(maxlen=STDERR_MAXLINES)
        self._stderr_task: asyncio.Task[None] | None = None
        self._req_id = 0
        self._session_id: str | None = None
        self._needs_prompt_prefix = True
        self._active_turn_num = 0
        self._aborted = False
        self._start_lock = asyncio.Lock()
        self._settled = asyncio.Event()
        self._settled.set()

    def probe(self) -> tuple[bool, str]:
        binary = self.command[0]
        path = shutil.which(binary)
        return (True, path) if path else (False, f"{binary} CLI not found in PATH")

    def _next_id(self) -> int:
        self._req_id += 1
        return self._req_id

    async def _write_json(self, obj: dict[str, Any]) -> None:
        if self._proc is None or self._proc.stdin is None or self._proc.returncode is not None:
            raise BackendError(f"{self.name} process is not running")
        self._proc.stdin.write((json.dumps(obj, separators=(",", ":")) + "\n").encode("utf-8"))
        await self._proc.stdin.drain()

    async def _rpc_call(self, method: str, params: dict[str, Any], *, timeout: float = 15.0) -> dict[str, Any]:
        assert self._proc is not None and self._proc.stdout is not None
        rid = self._next_id()
        await self._write_json({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
        deadline = asyncio.get_running_loop().time() + timeout
        while True:
            rem = deadline - asyncio.get_running_loop().time()
            if rem <= 0:
                raise BackendError(f"{self.name} {method} timed out")
            obj = await asyncio.wait_for(_read_jsonl_line(self._proc.stdout), timeout=rem)
            if obj is None:
                raise BackendError(f"{self.name} exited during {method}")
            if obj.get("id") == rid:
                if "error" in obj:
                    raise BackendError(f"{self.name} {method} error: {obj['error']}")
                return obj.get("result") or {}

    def _saved_sid(self) -> str | None:
        if self.session_store is None:
            return None
        if self.oa_session_id:
            return self.session_store.get_for_session(self.oa_session_id, self.name)
        return self.session_store.get(self.name)

    def _save_sid(self, sid: str) -> None:
        if self.session_store is None:
            return
        if self.oa_session_id:
            self.session_store.set_for_session(self.oa_session_id, self.name, sid)
        else:
            self.session_store.set(self.name, sid)

    def _clear_sid(self) -> None:
        if self.session_store is None:
            return
        if self.oa_session_id:
            self.session_store.clear_for_session(self.oa_session_id, self.name)
        else:
            self.session_store.clear(self.name)

    async def start(self) -> None:
        async with self._start_lock:
            if self._proc is not None and self._proc.returncode is None and self._session_id:
                return
            ok, msg = self.probe()
            if not ok:
                raise BackendNotInstalledError(msg)
            self._proc = await self._spawn_fn(
                *self.command,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                limit=MAX_LINE_BYTES,
                env=dict(os.environ),
            )
            self._stderr_buf.clear()
            self._stderr_task = asyncio.create_task(_drain_stderr(self._proc.stderr, self._stderr_buf, self.name))
            init_res = await self._rpc_call("initialize", {
                "protocolVersion": 1,
                "clientCapabilities": {},
                "clientInfo": {"name": "oa-voice", "version": "1.0.0"},
            })
            can_load = bool((init_res.get("agentCapabilities") or {}).get("loadSession"))
            saved = self._saved_sid()
            sid: str | None = None
            if saved and can_load:
                try:
                    res = await self._rpc_call("session/load", {"sessionId": saved, "cwd": self.cwd, "mcpServers": []})
                    sid = str(res.get("sessionId") or saved)
                    self._needs_prompt_prefix = False
                except BackendError as exc:
                    _log(f"{self.name} session/load failed ({exc}); creating new session")
                    self._clear_sid()
            if not sid:
                res = await self._rpc_call("session/new", {"cwd": self.cwd, "mcpServers": []})
                sid = str(res.get("sessionId") or "")
                self._needs_prompt_prefix = True
            if not sid:
                raise BackendError(f"{self.name} session/new returned no sessionId")
            self._session_id = sid
            self._save_sid(sid)
            await self._apply_session_options(sid, res)
            self._settled.set()
            self._aborted = False

    async def _apply_session_options(self, sid: str, session_res: dict[str, Any]) -> None:
        if self.mode:
            try:
                await self._rpc_call("session/set_mode", {"sessionId": sid, "modeId": self.mode})
            except BackendError as exc:
                _log(f"{self.name} session/set_mode({self.mode!r}) skipped: {exc}")
        advertised = {
            str(opt.get("id") or opt.get("configId") or "")
            for opt in (session_res.get("configOptions") or [])
            if isinstance(opt, dict)
        }
        for config_id, value in (("model", self.model), ("effort", self.effort)):
            if not value:
                continue
            if config_id == "effort" and advertised and "effort" not in advertised:
                continue
            try:
                await self._rpc_call("session/set_config_option", {"sessionId": sid, "configId": config_id, "value": value})
            except BackendError as exc:
                _log(f"{self.name} session/set_config_option({config_id}={value!r}) skipped: {exc}")

    async def _handle_permission(self, obj: dict[str, Any]) -> None:
        req_id = obj.get("id")
        params = obj.get("params") or {}
        tool_call = params.get("toolCall") or {}
        title = str(tool_call.get("title") or tool_call.get("rawInput") or "tool permission")
        options = params.get("options") or []
        if self._on_event is not None:
            self._on_event(AgentEvent(kind="approval_request", text=title, meta={"id": str(req_id)}))
        if self._aborted:
            await self._write_json({"jsonrpc": "2.0", "id": req_id, "result": {"outcome": {"outcome": "cancelled"}}})
            return
        allowed = self.auto_approve
        if not allowed and self._on_approval is not None:
            allowed = bool(await self._on_approval(str(req_id), title))
        want = ("allow_once", "allow_always") if allowed else ("reject_once", "reject_always")
        opt_id = next((str(o.get("optionId")) for o in options if o.get("kind") in want and o.get("optionId")), None)
        outcome: dict[str, Any] = {"outcome": "selected", "optionId": opt_id} if opt_id else {"outcome": "cancelled"}
        await self._write_json({"jsonrpc": "2.0", "id": req_id, "result": {"outcome": outcome}})

    async def send_user(self, text: str, *, turn_id: int) -> AsyncIterator[str]:
        await self.start()
        assert self._proc is not None and self._proc.stdout is not None and self._session_id
        self._active_turn_num = turn_id
        self._aborted = False
        self._settled.clear()
        prompt_text = f"[Instructions: {self.system_prompt}]\n\n{text}" if self._needs_prompt_prefix and self.system_prompt else text
        self._needs_prompt_prefix = False
        rid = self._next_id()
        await self._write_json({
            "jsonrpc": "2.0",
            "id": rid,
            "method": "session/prompt",
            "params": {"sessionId": self._session_id, "prompt": [{"type": "text", "text": prompt_text}]},
        })
        try:
            while True:
                obj = await _read_jsonl_line(self._proc.stdout)
                if obj is None:
                    raise BackendError(f"{self.name} closed stdout mid-turn")
                if obj.get("id") == rid:
                    if "error" in obj:
                        raise BackendError(f"{self.name} prompt error: {obj['error']}")
                    self._settled.set()
                    return
                method = obj.get("method")
                if method == "session/request_permission":
                    await self._handle_permission(obj)
                elif method == "session/update":
                    upd = (obj.get("params") or {}).get("update") or {}
                    utype = upd.get("sessionUpdate")
                    if utype == "agent_message_chunk":
                        content = upd.get("content") or {}
                        delta = content.get("text")
                        if isinstance(delta, str) and delta and not self._aborted and self._active_turn_num == turn_id:
                            yield delta
                    elif utype == "tool_call" and self._on_event is not None:
                        self._on_event(AgentEvent(kind="tool_start", text=str(upd.get("title") or "")))
        finally:
            if self._active_turn_num == turn_id:
                self._settled.set()

    async def interrupt(self) -> None:
        self._aborted = True
        if self._proc is None or self._proc.returncode is not None:
            self._settled.set()
            return
        if self._session_id:
            try:
                await self._write_json({"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": self._session_id}})
            except (BackendError, OSError):
                await self.close()
                self._settled.set()
                return
        if not self._settled.is_set():
            try:
                await asyncio.wait_for(self._settled.wait(), timeout=self.abort_timeout_sec)
            except TimeoutError:
                _log(f"{self.name} cancel timed out; killing subprocess")
                await self.close()
        self._settled.set()

    async def close(self) -> None:
        if self._stderr_task is not None:
            self._stderr_task.cancel()
            self._stderr_task = None
        proc = self._proc
        self._proc = None
        self._session_id = None
        await _stop_proc(proc)
        self._settled.set()
