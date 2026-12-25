"""Thin stdlib asyncio adapter for `codex app-server --listen stdio://`."""

from __future__ import annotations

import asyncio
import collections
import hashlib
import json
import os
import shutil
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

from voice_sessions import VoiceSessionStore, load_voice_prompt, prepare_codex_voice_home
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


def normalize_codex_sandbox(value: str | bool | None, *, tools: str = "none") -> str:
    """Map OA_VOICE_SANDBOX values (false/off/none/read-only/workspace-write/auto) to Codex SandboxMode."""
    if value is False:
        return "danger-full-access"
    raw = str(value or "auto").strip().lower()
    if raw in ("false", "0", "off", "none", "disabled", "no", "full-access", "danger-full-access"):
        return "danger-full-access"
    if raw in ("workspace-write", "read-only"):
        return raw
    if raw in ("auto", "true", "1", "on", "default"):
        return "read-only" if (tools or "none").strip() in ("", "none") else "workspace-write"
    raise ValueError(f"unknown sandbox mode {value!r}; expected false, read-only, workspace-write, danger-full-access, or auto")


class CodexAppServerAdapter:
    """Adapter for `codex app-server --listen stdio://` (codex-cli 0.179.0 verified schema)."""

    name = "codex"

    def __init__(
        self,
        *,
        model: str | None = None,
        tools: str = "none",
        sandbox: str | bool = "auto",
        auto_approve: bool = False,
        effort: str = "low",
        service_tier: str | None = None,
        approval_policy: str | None = None,
        ephemeral: bool = False,
        extra_args: tuple[str, ...] | list[str] = (),
        system_prompt: str | None = None,
        session_store: VoiceSessionStore | None = None,
        oa_session_id: str | None = None,
        binary: str = "codex",
        codex_home: Path | None = None,
        abort_timeout_sec: float = DEFAULT_ABORT_TIMEOUT_SEC,
        spawn_fn: Callable[..., Any] | None = None,
        on_event: Callable[[AgentEvent], None] | None = None,
        on_approval: Callable[[str, str], Any] | None = None,
    ) -> None:
        self.model = model
        self.tools = (tools or "none").strip()
        self.sandbox = sandbox
        self.auto_approve = auto_approve
        self.effort = (effort or "low").strip()
        self.service_tier = (service_tier or "").strip() or None
        self.approval_policy = (approval_policy or "").strip() or None
        self.ephemeral = bool(ephemeral)
        self.extra_args = tuple(str(a) for a in extra_args if str(a).strip())
        self.system_prompt = system_prompt if system_prompt is not None else load_voice_prompt()
        self.session_store = session_store
        self.oa_session_id = oa_session_id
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
                self.binary, "app-server", "--listen", "stdio://", *self.extra_args,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                limit=MAX_LINE_BYTES,
                env=env,
            )
            self._stderr_buf.clear()
            self._stderr_task = asyncio.create_task(_drain_stderr(self._proc.stderr, self._stderr_buf, "codex"))
            await self._rpc_call("initialize", {"clientInfo": {"name": "oa-voice", "version": "1.0.0"}})
            sandbox = normalize_codex_sandbox(self.sandbox, tools=self.tools)
            approval = self.approval_policy or ("never" if self.auto_approve else "on-request")
            common_params: dict[str, Any] = {
                "approvalPolicy": approval,
                "sandbox": sandbox,
                "developerInstructions": self.system_prompt,
            }
            if self.model:
                common_params["model"] = self.model
            if self.service_tier:
                common_params["serviceTier"] = self.service_tier

            res: dict[str, Any] | None = None
            store = self.session_store
            # Hash sandbox mode alongside prompt so changing tools also starts a fresh thread
            # (thread/resume keeps old developerInstructions and sandbox network_access).
            prompt_hash = hashlib.sha256(f"{sandbox}\0{self.system_prompt}".encode()).hexdigest()[:16]
            saved_tid = (
                (store.get_for_session(self.oa_session_id, "codex") if self.oa_session_id else store.get("codex"))
                if store is not None else None
            )
            # Key hashes by thread_id so a standalone run cannot poison another session's pointer.
            same_prompt = bool(saved_tid) and store is not None and store.get_prompt_hash(saved_tid) == prompt_hash
            if saved_tid and same_prompt:
                try:
                    res = await self._rpc_call("thread/resume", {"threadId": saved_tid, **common_params})
                except BackendError as exc:
                    _log(f"codex thread/resume failed ({exc}); starting fresh thread")
                    if store is not None:
                        if self.oa_session_id:
                            store.clear_for_session(self.oa_session_id, "codex")
                        else:
                            store.clear("codex")
            elif saved_tid and not same_prompt:
                _log("codex thread prompt/sandbox changed; starting fresh thread to apply new config")
            if res is None:
                res = await self._rpc_call("thread/start", {"ephemeral": self.ephemeral, **common_params})
            self._thread_id = str((res.get("thread") or {}).get("id") or "")
            if not self._thread_id:
                raise BackendError("codex thread/start returned no thread id")
            if store is not None:
                if self.oa_session_id:
                    store.set_for_session(self.oa_session_id, "codex", self._thread_id)
                else:
                    store.set("codex", self._thread_id)
                store.set_prompt_hash(self._thread_id, prompt_hash)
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
        if self.service_tier:
            params["serviceTier"] = self.service_tier
        await self._write_json({"id": rid, "method": "turn/start", "params": params})
        try:
            while True:
                obj = await _read_jsonl_line(self._proc.stdout)
                if obj is None:
                    raise BackendError("codex closed stdout mid-turn")
                if obj.get("id") == rid:
                    if "error" in obj:
                        self._active_turn_id_str = None
                        self._settled.set()
                        raise BackendError(f"codex turn/start error: {obj['error']}")
                    if "result" in obj:
                        self._active_turn_id_str = str(((obj["result"]).get("turn") or {}).get("id") or "")
                        continue
                method = obj.get("method")
                params_obj = obj.get("params") or {}
                if method == "item/commandExecution/requestApproval" or method == "item/fileChange/requestApproval":
                    await self._handle_approval(obj)
                elif method in ("item/started", "item/commandExecution/outputDelta", "item/fileChange/outputDelta"):
                    item = params_obj.get("item") if isinstance(params_obj, dict) else None
                    item_type = str((item or {}).get("type") or "")
                    if (
                        (method != "item/started" or item_type not in ("agentMessage", "userMessage", ""))
                        and self._on_event is not None
                        and self._active_turn_num == turn_id
                    ):
                        self._on_event(AgentEvent(kind="tool_start", text=item_type or method))
                elif method == "item/agentMessage/delta":
                    delta = params_obj.get("delta") if isinstance(params_obj, dict) else None
                    if isinstance(delta, str) and delta and not self._aborted and self._active_turn_num == turn_id:
                        if self._on_event is not None:
                            self._on_event(AgentEvent(kind="text_delta", text=delta))
                        yield delta
                elif method == "turn/completed":
                    turn_obj = (params_obj.get("turn") or {}) if isinstance(params_obj, dict) else {}
                    ev_turn = str(turn_obj.get("id") or (params_obj.get("turnId") if isinstance(params_obj, dict) else "") or "")
                    if self._active_turn_id_str and ev_turn and ev_turn != self._active_turn_id_str:
                        continue
                    turn_status = str(turn_obj.get("status") or "").lower()
                    turn_err = turn_obj.get("error")
                    self._active_turn_id_str = None
                    self._settled.set()
                    if turn_status == "failed" and turn_err:
                        raise BackendError(f"codex turn failed: {turn_err}")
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
