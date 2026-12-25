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
        thinking: str = "off",
        profile: str | None = None,
        service_tier: str | None = None,
        no_context_files: bool = True,
        no_rules: bool = True,
        no_skills: bool = True,
        no_judge: bool = True,
        no_spotlight: bool = True,
        add_dirs: tuple[str, ...] | list[str] = (),
        system_prompt: str | None = None,
        session_store: VoiceSessionStore | None = None,
        session_dir: Path | None = None,
        oa_session_id: str | None = None,
        binary: str = "omp",
        abort_timeout_sec: float = DEFAULT_ABORT_TIMEOUT_SEC,
        spawn_fn: Callable[..., Any] | None = None,
        on_event: Callable[[AgentEvent], None] | None = None,
    ) -> None:
        self.model = model
        self.tools = (tools or "none").strip()
        self.auto_approve = auto_approve
        self.thinking = (thinking or "off").strip()
        self.profile = (profile or "").strip() or None
        self.service_tier = (service_tier or "").strip() or None
        self.no_context_files = bool(no_context_files)
        self.no_rules = bool(no_rules)
        self.no_skills = bool(no_skills)
        self.no_judge = bool(no_judge)
        self.no_spotlight = bool(no_spotlight)
        self.add_dirs = tuple(str(d).strip() for d in add_dirs if str(d).strip())
        self.system_prompt = system_prompt if system_prompt is not None else load_voice_prompt()
        self.session_store = session_store
        self.session_dir = session_dir
        self.oa_session_id = oa_session_id
        self._session_id: str | None = None
        self._pending_session_id: str | None = None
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
        self._start_lock = asyncio.Lock()
        self._active_turn_id = 0
        self._aborted = False

    def probe(self) -> tuple[bool, str]:
        path = shutil.which(self.binary)
        return (True, path) if path else (False, f"{self.binary} CLI not found in PATH")

    def build_cmd(self) -> list[str]:
        cmd = [self.binary, "--mode", "rpc", "--no-ui", "--thinking", self.thinking]
        if self.no_context_files:
            cmd.append("--no-context-files")
        if self.no_rules:
            cmd.append("--no-rules")
        if self.no_skills:
            cmd.append("--no-skills")
        if self.no_judge:
            cmd.append("--no-judge")
        if self.no_spotlight:
            cmd.append("--no-spotlight")
        if self.profile:
            cmd.extend(["--profile", self.profile])
        if self.service_tier:
            cmd.extend(["--service-tier", self.service_tier])
        for d in self.add_dirs:
            cmd.extend(["--add-dir", str(Path(d).expanduser())])
        cmd.extend(["--append-system-prompt", self.system_prompt])
        if self.session_store is not None:
            sdir = self.session_dir or omp_voice_session_dir()
            saved = (
                self.session_store.get_for_session(self.oa_session_id, "omp")
                if self.oa_session_id
                else self.session_store.get("omp")
            )
            cmd.extend(["--session-dir", str(sdir)])
            if saved:
                self._session_id = saved
                self._pending_session_id = None
                cmd.extend(["--resume", saved])
            else:
                self._session_id = str(uuid.uuid4())
                self._pending_session_id = self._session_id
                cmd.extend(["--session-id", self._session_id])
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
        async with self._start_lock:
            if self._proc is not None and self._proc.returncode is None:
                return
            ok, msg = self.probe()
            if not ok:
                raise BackendNotInstalledError(msg)
            env = {**os.environ, "PI_NO_TITLE": "1"}
            for attempt in range(2):
                saved_now = (
                    (
                        self.session_store.get_for_session(self.oa_session_id, "omp")
                        if self.oa_session_id
                        else self.session_store.get("omp")
                    )
                    if self.session_store is not None
                    else None
                )
                resumed_saved = bool(saved_now)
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
                        if self._stderr_task is not None:
                            try:
                                await asyncio.wait_for(asyncio.shield(self._stderr_task), timeout=0.2)
                            except (TimeoutError, asyncio.CancelledError):
                                pass
                        detail = "; ".join(self._stderr_buf).strip()
                        if resumed_saved and self.session_store is not None and attempt == 0:
                            _log(f"omp resume failed ({detail or 'exited before ready'}); starting fresh session")
                            await self.close()
                            if self.oa_session_id:
                                self.session_store.clear_for_session(self.oa_session_id, "omp")
                            else:
                                self.session_store.clear("omp")
                            break
                        raise BackendError(
                            f"omp exited before emitting ready frame ({detail})"
                            if detail
                            else "omp exited before emitting ready frame"
                        )
                    if msg_obj.get("type") == "ready":
                        if self.session_store is not None and self._pending_session_id:
                            if self.oa_session_id:
                                self.session_store.set_for_session(self.oa_session_id, "omp", self._pending_session_id)
                            else:
                                self.session_store.set("omp", self._pending_session_id)
                            self._pending_session_id = None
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
        saw_prompt_result = False
        try:
            while True:
                if saw_prompt_result:
                    try:
                        obj = await asyncio.wait_for(_read_jsonl_line(self._proc.stdout), timeout=1.0)
                    except TimeoutError:
                        self._settled.set()
                        return
                else:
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
                elif mtype == "message_update":
                    evt = obj.get("assistantMessageEvent") or {}
                    if evt.get("type") == "text_delta" and not self._aborted and self._active_turn_id == turn_id:
                        delta = evt.get("delta")
                        if isinstance(delta, str) and delta:
                            if self._on_event is not None:
                                self._on_event(AgentEvent(kind="text_delta", text=delta))
                            yield delta
                elif mtype == "prompt_result":
                    if obj.get("id") != req_id:
                        continue
                    status = str(obj.get("status") or "").lower()
                    err = (obj.get("error") or {}).get("message")
                    if obj.get("agentInvoked") is False:
                        if err and not self._aborted and self._active_turn_id == turn_id:
                            _log(f"omp prompt_result error: {err[:200]}")
                        self._settled.set()
                        return
                    saw_prompt_result = True
                    if status == "error" and err and not self._aborted and self._active_turn_id == turn_id:
                        raise BackendError(f"omp error: {err[:200]}")
                    if obj.get("sessionSettled") is True:
                        # Drain the trailing session_settled frame so it never kills the next turn.
                        continue
                    self._settled.set()
                    return
                elif mtype == "session_settled":
                    if not saw_prompt_result:
                        # Discard stale session_settled left over from a prior turn.
                        continue
                    self._settled.set()
                    return
                elif mtype == "extension_ui_request":
                    # Answer interactive RPC dialogs immediately so omp never hangs waiting on a prompt.
                    ui_id = obj.get("id")
                    if ui_id is not None:
                        resp: dict[str, Any] = (
                            {"type": "extension_ui_response", "id": ui_id, "confirmed": True}
                            if self.auto_approve
                            else {"type": "extension_ui_response", "id": ui_id, "cancelled": True}
                        )
                        _log(f"omp extension_ui_request ({obj.get('method') or 'dialog'}) -> {'confirmed' if self.auto_approve else 'cancelled'}")
                        await self._write_json(resp)
                elif mtype == "agent_end" and self._aborted:
                    # Wait briefly for prompt_result + session_settled after agent_end.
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
    """Stub adapter holding validated CLI config until stream-json loop is enabled."""

    name = "claude"

    def __init__(
        self,
        *,
        binary: str = "claude",
        model: str | None = None,
        fallback_model: str | None = None,
        effort: str = "low",
        bare: bool = True,
        permission_mode: str = "dontAsk",
        tools: str = "default",
        allowed_tools: tuple[str, ...] | list[str] = (),
        disallowed_tools: tuple[str, ...] | list[str] = (),
        add_dirs: tuple[str, ...] | list[str] = (),
        persist_sessions: bool = True,
        **_kwargs: Any,
    ) -> None:
        self.binary = binary
        self.model = (model or "").strip() or None
        self.fallback_model = (fallback_model or "").strip() or None
        self.effort = (effort or "low").strip()
        self.bare = bool(bare)
        self.permission_mode = (permission_mode or "dontAsk").strip()
        self.tools = (tools if tools is not None else "default").strip()
        self.allowed_tools = tuple(str(t).strip() for t in allowed_tools if str(t).strip())
        self.disallowed_tools = tuple(str(t).strip() for t in disallowed_tools if str(t).strip())
        self.add_dirs = tuple(str(d).strip() for d in add_dirs if str(d).strip())
        self.persist_sessions = bool(persist_sessions)

    def build_cmd(self) -> list[str]:
        cmd = [
            self.binary, "-p",
            "--input-format", "stream-json",
            "--output-format", "stream-json",
            "--verbose",
            "--include-partial-messages",
            "--effort", self.effort,
            "--permission-mode", self.permission_mode,
        ]
        if self.bare:
            cmd.append("--bare")
        if self.model:
            cmd.extend(["--model", self.model])
        if self.fallback_model:
            cmd.extend(["--fallback-model", self.fallback_model])
        if self.tools == "" or self.tools.lower() == "none":
            cmd.extend(["--tools", ""])
        elif self.tools != "default":
            cmd.extend(["--tools", self.tools])
        if self.allowed_tools:
            cmd.extend(["--allowedTools", *self.allowed_tools])
        if self.disallowed_tools:
            cmd.extend(["--disallowedTools", *self.disallowed_tools])
        for d in self.add_dirs:
            cmd.extend(["--add-dir", str(Path(d).expanduser())])
        if not self.persist_sessions:
            cmd.append("--no-session-persistence")
        return cmd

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


def _pick_str(acfg: dict[str, Any], key: str, fallback: str, *, env: str | None = None) -> str:
    if env and (raw := os.environ.get(env)) is not None and raw.strip():
        return raw.strip()
    if key in acfg and acfg[key] is not None and str(acfg[key]).strip() != "":
        return str(acfg[key]).strip()
    return fallback


def _pick_bool(acfg: dict[str, Any], key: str, fallback: bool, *, env: str | None = None) -> bool:
    if env and (raw := os.environ.get(env)) is not None and raw.strip():
        return raw.strip().lower() in ("1", "true", "yes", "on")
    if key in acfg and acfg[key] is not None:
        return acfg[key] if isinstance(acfg[key], bool) else str(acfg[key]).strip().lower() in ("1", "true", "yes", "on")
    return fallback


def _pick_list(acfg: dict[str, Any], key: str) -> tuple[str, ...]:
    val = acfg.get(key)
    if isinstance(val, (list, tuple)):
        return tuple(str(x).strip() for x in val if str(x).strip())
    if isinstance(val, str) and val.strip():
        return (val.strip(),)
    return ()


def create_backend(
    backend: str = "codex",
    *,
    model: str | None = None,
    tools: str = "none",
    sandbox: str | bool = "auto",
    auto_approve: bool = False,
    fallback: str = "omp",
    agent_cfg: dict[str, Any] | None = None,
    oa_session_id: str | None = None,
    on_event: Callable[[AgentEvent], None] | None = None,
    on_approval: Callable[[str, str], Any] | None = None,
) -> AgentBackend:
    """Instantiate configured backend with env > [agents.<name>] > [voice] > default precedence."""
    acfg = agent_cfg or {}
    session_store = VoiceSessionStore()

    def _build_omp() -> OmpRpcAdapter:
        sdir = _pick_str(acfg, "session_dir", "")
        return OmpRpcAdapter(
            model=_pick_str(acfg, "model", model or "", env="OA_VOICE_MODEL") or None,
            tools=_pick_str(acfg, "tools", tools, env="OA_VOICE_TOOLS"),
            auto_approve=_pick_bool(acfg, "auto_approve", auto_approve, env="OA_VOICE_AUTO_APPROVE"),
            thinking=_pick_str(acfg, "thinking", "off"),
            profile=_pick_str(acfg, "profile", "") or None,
            service_tier=_pick_str(acfg, "service_tier", "") or None,
            no_context_files=_pick_bool(acfg, "no_context_files", True),
            no_rules=_pick_bool(acfg, "no_rules", True),
            no_skills=_pick_bool(acfg, "no_skills", True),
            no_judge=_pick_bool(acfg, "no_judge", True),
            no_spotlight=_pick_bool(acfg, "no_spotlight", True),
            add_dirs=_pick_list(acfg, "add_dirs"),
            session_store=session_store,
            session_dir=Path(sdir).expanduser() if sdir else None,
            oa_session_id=oa_session_id,
            on_event=on_event,
        )

    def _build_codex() -> CodexAppServerAdapter:
        raw_sb = acfg["sandbox"] if "sandbox" in acfg and str(acfg["sandbox"]).strip() != "" else sandbox
        if (env_sb := os.environ.get("OA_VOICE_SANDBOX")) is not None and env_sb.strip():
            raw_sb = env_sb.strip()
        return CodexAppServerAdapter(
            model=_pick_str(acfg, "model", model or "", env="OA_VOICE_MODEL") or None,
            tools=_pick_str(acfg, "tools", tools, env="OA_VOICE_TOOLS"),
            sandbox=raw_sb,
            auto_approve=_pick_bool(acfg, "auto_approve", auto_approve, env="OA_VOICE_AUTO_APPROVE"),
            effort=_pick_str(acfg, "effort", "low"),
            service_tier=_pick_str(acfg, "service_tier", "") or None,
            approval_policy=_pick_str(acfg, "approval_policy", "") or None,
            ephemeral=_pick_bool(acfg, "ephemeral", False),
            extra_args=_pick_list(acfg, "extra_args"),
            session_store=session_store,
            oa_session_id=oa_session_id,
            on_event=on_event,
            on_approval=on_approval,
        )

    def _build_opencode() -> AcpAdapter:
        cmd = ["opencode", "acp"]
        if log_lvl := _pick_str(acfg, "log_level", ""):
            cmd.extend(["--log-level", log_lvl])
        cmd.extend(_pick_list(acfg, "extra_args"))
        cwd_raw = _pick_str(acfg, "cwd", "")
        return AcpAdapter(
            name="opencode",
            command=tuple(cmd),
            cwd=Path(cwd_raw).expanduser() if cwd_raw else None,
            model=_pick_str(acfg, "model", model or "", env="OA_VOICE_MODEL") or None,
            effort=_pick_str(acfg, "effort", "") or None,
            mode=_pick_str(acfg, "mode", "") or None,
            auto_approve=_pick_bool(acfg, "auto_approve", auto_approve, env="OA_VOICE_AUTO_APPROVE"),
            session_store=session_store,
            oa_session_id=oa_session_id,
            on_event=on_event,
            on_approval=on_approval,
        )

    def _build_claude() -> ClaudeStreamJsonAdapter:
        return ClaudeStreamJsonAdapter(
            model=_pick_str(acfg, "model", model or "", env="OA_VOICE_MODEL") or None,
            fallback_model=_pick_str(acfg, "fallback_model", "") or None,
            effort=_pick_str(acfg, "effort", "low"),
            bare=_pick_bool(acfg, "bare", True),
            permission_mode=_pick_str(acfg, "permission_mode", "dontAsk"),
            tools=_pick_str(acfg, "tools", tools if tools != "none" else "default", env="OA_VOICE_TOOLS"),
            allowed_tools=_pick_list(acfg, "allowed_tools"),
            disallowed_tools=_pick_list(acfg, "disallowed_tools"),
            add_dirs=_pick_list(acfg, "add_dirs"),
            persist_sessions=_pick_bool(acfg, "persist_sessions", True),
        )

    registry: dict[str, Callable[[], AgentBackend]] = {
        "omp": _build_omp,
        "codex": _build_codex,
        "opencode": _build_opencode,
        "claude": _build_claude,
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
