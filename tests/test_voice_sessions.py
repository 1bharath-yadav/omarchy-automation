"""Tests for scripts/voice_sessions.py and persistent session/prompt wiring in voice_backends.py."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from voice_backends import CodexAppServerAdapter, OmpRpcAdapter
from voice_sessions import DEFAULT_VOICE_PROMPT, VoiceSessionStore, load_voice_prompt


def test_load_voice_prompt_default_and_override(tmp_path: Path) -> None:
    missing = tmp_path / "missing.txt"
    assert load_voice_prompt(missing) == DEFAULT_VOICE_PROMPT
    custom = tmp_path / "voice_prompt.txt"
    custom.write_text("  Keep answers to one short sentence.  \n", encoding="utf-8")
    assert load_voice_prompt(custom) == "Keep answers to one short sentence."


def test_voice_session_store_roundtrip(tmp_path: Path) -> None:
    store = VoiceSessionStore(tmp_path / "voice_sessions.json")
    assert store.get("codex") is None
    store.set("codex", "thr-123")
    assert store.get("codex") == "thr-123"
    assert (store.path.stat().st_mode & 0o777) == 0o600
    store.clear("codex")
    assert store.get("codex") is None


def test_omp_build_cmd_uses_append_prompt_and_persistent_session(tmp_path: Path) -> None:
    store = VoiceSessionStore(tmp_path / "sessions.json")
    sdir = tmp_path / "omp-sessions"

    class _ReadyProc:
        def __init__(self) -> None:
            self.stdin = None
            self.stdout = asyncio.StreamReader()
            self.stdout.feed_data(b'{"type":"ready"}\n')
            self.stdout.feed_eof()
            self.stderr = asyncio.StreamReader()
            self.stderr.feed_eof()
            self.returncode = None

        def terminate(self) -> None:
            self.returncode = 0

        async def wait(self) -> int:
            return 0

    async def _spawn(*_cmd: str, **_kwargs: object) -> _ReadyProc:
        return _ReadyProc()

    adapter = OmpRpcAdapter(
        system_prompt="Speak briefly.",
        session_store=store,
        session_dir=sdir,
        oa_session_id="oa-42",
        spawn_fn=_spawn,
    )
    cmd1 = adapter.build_cmd()
    assert "--append-system-prompt" in cmd1
    assert "--system-prompt" not in cmd1
    assert "--no-session" not in cmd1
    assert "--session-dir" in cmd1 and str(sdir) in cmd1
    assert "--session-id" in cmd1
    # Must NOT persist pointer before ready frame.
    assert store.get_for_session("oa-42", "omp") is None

    asyncio.run(adapter.start())
    sid = store.get_for_session("oa-42", "omp")
    assert sid
    assert store.get_for_session("oa-99", "omp") is None
    cmd2 = adapter.build_cmd()
    assert "--resume" in cmd2 and sid in cmd2
    asyncio.run(adapter.close())


def test_omp_start_falls_back_to_fresh_session_on_stale_resume(tmp_path: Path) -> None:
    store = VoiceSessionStore(tmp_path / "sessions.json")
    store.set("omp", "stale-omp-session")
    cmds: list[tuple[str, ...]] = []

    class _FakeProc:
        def __init__(self, stdout_lines: list[bytes], stderr_lines: list[bytes], rc: int | None) -> None:
            self.stdin = None
            self.stdout = asyncio.StreamReader()
            self.stderr = asyncio.StreamReader()
            for ln in stdout_lines:
                self.stdout.feed_data(ln)
            self.stdout.feed_eof()
            for ln in stderr_lines:
                self.stderr.feed_data(ln)
            self.stderr.feed_eof()
            self.returncode = rc

        def terminate(self) -> None:
            self.returncode = 0

        def kill(self) -> None:
            self.returncode = -9

        async def wait(self) -> int:
            return 0 if self.returncode is None else self.returncode

    async def _spawn(*cmd: str, **_kwargs: object) -> _FakeProc:
        cmds.append(cmd)
        if len(cmds) == 1:
            return _FakeProc([], [b'Error: Session "stale-omp-session" not found.\n'], 1)
        return _FakeProc([b'{"type":"ready"}\n'], [], None)

    adapter = OmpRpcAdapter(
        system_prompt="Speak briefly.",
        session_store=store,
        session_dir=tmp_path / "omp-sessions",
        spawn_fn=_spawn,
    )
    asyncio.run(adapter.start())
    assert len(cmds) == 2
    assert "--resume" in cmds[0] and "stale-omp-session" in cmds[0]
    assert "--session-id" in cmds[1]
    assert store.get("omp") and store.get("omp") != "stale-omp-session"
    asyncio.run(adapter.close())


def test_match_best_session_clear_ambiguous_and_none(tmp_path: Path) -> None:
    from voice_sessions import append_session_turn, match_best_session

    ldir = tmp_path / "sessions"
    append_session_turn("sess-sql", role="user", text="Revise playground sql joins and group by", backend="codex", log_dir=ldir)
    append_session_turn("sess-wb1", role="user", text="Check whiteboard toolbar icons", backend="codex", log_dir=ldir)
    append_session_turn("sess-wb2", role="user", text="Check whiteboard shortcuts list", backend="omp", log_dir=ldir)

    best, items, reason = match_best_session("playground sql", log_dir=ldir)
    assert reason == "clear" and best is not None and best["session_id"] == "sess-sql"
    assert items[0]["title"].startswith("Revise playground")

    best2, items2, reason2 = match_best_session("whiteboard", log_dir=ldir)
    assert reason2 == "ambiguous" and best2 is None and len(items2) == 2

    best3, items3, reason3 = match_best_session("quantum topology", log_dir=ldir)
    assert reason3 == "none" and best3 is None and len(items3) == 3


def test_codex_start_persists_resumes_and_falls_back(tmp_path: Path) -> None:
    class _FakeStream:
        def __init__(self) -> None:
            self.q: asyncio.Queue[bytes] = asyncio.Queue()

        def write(self, data: bytes) -> None:
            obj = json.loads(data.decode("utf-8"))
            method = obj.get("method")
            rid = obj.get("id")
            if method == "initialize":
                self.q.put_nowait((json.dumps({"id": rid, "result": {}}) + "\n").encode("utf-8"))
            elif method == "thread/start":
                recorded.append(obj)
                self.q.put_nowait((json.dumps({"id": rid, "result": {"thread": {"id": "thr-new"}}}) + "\n").encode("utf-8"))
            elif method == "thread/resume":
                recorded.append(obj)
                if fail_resume["flag"]:
                    self.q.put_nowait((json.dumps({"id": rid, "error": {"message": "not found"}}) + "\n").encode("utf-8"))
                else:
                    self.q.put_nowait((json.dumps({"id": rid, "result": {"thread": {"id": obj["params"]["threadId"]}}}) + "\n").encode("utf-8"))

        async def drain(self) -> None:
            return None

        async def readline(self) -> bytes:
            return await self.q.get()

    class _FakeProc:
        def __init__(self) -> None:
            self.stdin = _FakeStream()
            self.stdout = self.stdin
            self.stderr = None
            self.returncode = None

        def terminate(self) -> None:
            self.returncode = 0

        def kill(self) -> None:
            self.returncode = -9

        async def wait(self) -> int:
            return 0

    recorded: list[dict[str, Any]] = []
    fail_resume = {"flag": False}

    async def _spawn(*_args: Any, **_kwargs: Any) -> _FakeProc:
        return _FakeProc()

    async def _run() -> None:
        store = VoiceSessionStore(tmp_path / "sessions.json")
        codex_home = tmp_path / "codex-home"
        a1 = CodexAppServerAdapter(system_prompt="Voice rules.", session_store=store, codex_home=codex_home, spawn_fn=_spawn)
        a1.probe = lambda: (True, "/usr/bin/codex")  # type: ignore[method-assign]
        await a1.start()
        assert recorded[0]["method"] == "thread/start"
        assert recorded[0]["params"]["ephemeral"] is False
        assert recorded[0]["params"]["developerInstructions"] == "Voice rules."
        assert store.get("codex") == "thr-new"
        await a1.close()

        # Second start resumes saved thread ID.
        a2 = CodexAppServerAdapter(system_prompt="Voice rules.", session_store=store, codex_home=codex_home, spawn_fn=_spawn)
        a2.probe = lambda: (True, "/usr/bin/codex")  # type: ignore[method-assign]
        await a2.start()
        assert recorded[1]["method"] == "thread/resume"
        assert recorded[1]["params"]["threadId"] == "thr-new"
        await a2.close()

        # If resume fails (e.g. deleted rollout), clears stale ID and falls back to thread/start.
        fail_resume["flag"] = True
        a3 = CodexAppServerAdapter(system_prompt="Voice rules.", session_store=store, codex_home=codex_home, spawn_fn=_spawn)
        a3.probe = lambda: (True, "/usr/bin/codex")  # type: ignore[method-assign]
        await a3.start()
        assert recorded[2]["method"] == "thread/resume"
        assert recorded[3]["method"] == "thread/start"
        assert store.get("codex") == "thr-new"
        await a3.close()

        # Changing system_prompt forces a fresh thread/start (Codex thread/resume ignores updates).
        fail_resume["flag"] = False
        a4 = CodexAppServerAdapter(system_prompt="Updated voice rules with oa observe.", session_store=store, codex_home=codex_home, spawn_fn=_spawn)
        a4.probe = lambda: (True, "/usr/bin/codex")  # type: ignore[method-assign]
        await a4.start()
        assert recorded[4]["method"] == "thread/start"
        assert recorded[4]["params"]["developerInstructions"] == "Updated voice rules with oa observe."
        await a4.close()

        # Changing tools (sandbox mode) also forces a fresh thread/start.
        a5 = CodexAppServerAdapter(tools="bash", system_prompt="Updated voice rules with oa observe.", session_store=store, codex_home=codex_home, spawn_fn=_spawn)
        a5.probe = lambda: (True, "/usr/bin/codex")  # type: ignore[method-assign]
        await a5.start()
        assert recorded[5]["method"] == "thread/start"
        assert recorded[5]["params"]["sandbox"] == "workspace-write"
        await a5.close()

        # A hash recorded for one thread (or legacy global "codex" key) must not validate a stale thread.
        store.set_for_session("sess-stale", "codex", "thr-stale")
        store.set_prompt_hash("codex", store.get_prompt_hash("thr-new") or "")
        a6 = CodexAppServerAdapter(
            tools="bash",
            system_prompt="Updated voice rules with oa observe.",
            session_store=store,
            oa_session_id="sess-stale",
            codex_home=codex_home,
            spawn_fn=_spawn,
        )
        a6.probe = lambda: (True, "/usr/bin/codex")  # type: ignore[method-assign]
        await a6.start()
        assert recorded[6]["method"] == "thread/start"
        assert store.get_for_session("sess-stale", "codex") == "thr-new"
        await a6.close()

        # Setting sandbox="false" disables bwrap (danger-full-access) and invalidates workspace-write thread.
        a7 = CodexAppServerAdapter(
            tools="bash",
            sandbox="false",
            system_prompt="Updated voice rules with oa observe.",
            session_store=store,
            oa_session_id="sess-stale",
            codex_home=codex_home,
            spawn_fn=_spawn,
        )
        a7.probe = lambda: (True, "/usr/bin/codex")  # type: ignore[method-assign]
        await a7.start()
        assert recorded[7]["method"] == "thread/start"
        assert recorded[7]["params"]["sandbox"] == "danger-full-access"
        await a7.close()

    asyncio.run(_run())


def test_agent_event_meter_and_approval_callback() -> None:
    from voice_stdio import AgentEvent, format_meter

    assert format_meter({"stt_ms": 250.4, "agent_ttft_ms": 810.0, "first_tts_ms": 1150.0, "elapsed_ms": 4200.0}) == (
        "[stt:250ms | ttft:810ms | tts:1150ms | total:4.2s]"
    )

    events: list[AgentEvent] = []
    sent: list[dict[str, Any]] = []

    async def _approve(req_id: str, cmd: str) -> bool:
        assert req_id == "r7" and "ls" in cmd
        return True

    async def _run() -> None:
        adapter = CodexAppServerAdapter(on_event=events.append, on_approval=_approve)

        async def _fake_write(obj: dict[str, Any]) -> None:
            sent.append(obj)

        adapter._write_json = _fake_write  # type: ignore[method-assign]
        await adapter._handle_approval({"id": "r7", "method": "item/commandExecution/requestApproval", "params": {"command": "ls -la"}})
        assert sent == [{"id": "r7", "result": {"decision": "accept"}}]
        assert events[0].kind == "approval_request"
        assert events[0].meta["id"] == "r7"

    asyncio.run(_run())


def test_canonical_session_log_list_and_summary(tmp_path: Path) -> None:
    from voice_sessions import append_session_turn, list_session_logs, recent_session_summary

    log_dir = tmp_path / "sessions"
    append_session_turn("abc123", role="user", text="Check disk space", backend="codex", log_dir=log_dir)
    append_session_turn("abc123", role="assistant", text="You have 42 GB free.", backend="codex", latency_ms=900.0, log_dir=log_dir)
    items = list_session_logs(log_dir)
    assert len(items) == 1
    assert items[0]["session_id"] == "abc123" and items[0]["turns"] == 2 and items[0]["backend"] == "codex"
    summary = recent_session_summary("abc123", log_dir=log_dir)
    assert "user: Check disk space" in summary
    assert "assistant: You have 42 GB free." in summary

    # Truncated JSONL tail line is tolerated cleanly.
    (log_dir / "abc123.jsonl").write_text(
        (log_dir / "abc123.jsonl").read_text(encoding="utf-8") + '{"ts":1,"role":"assista',
        encoding="utf-8",
    )
    assert list_session_logs(log_dir)[0]["turns"] == 2


def test_active_session_id_persists(tmp_path: Path) -> None:
    store = VoiceSessionStore(tmp_path / "sessions.json")
    assert store.get_active_session_id() is None
    store.set_active_session_id("sess-42")
    assert store.get_active_session_id() == "sess-42"


def test_hud_gate_client_approve_and_timeout_clear(tmp_path: Path) -> None:
    from voice_hud_gate import HudGateClient

    sock_path = tmp_path / "hud.sock"
    mode = {"reply": True}
    cleared: list[dict[str, Any]] = []

    async def _server(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        while True:
            raw = await reader.readline()
            if not raw:
                break
            msg = json.loads(raw.decode("utf-8"))
            if msg.get("t") == "gate":
                if msg.get("kind") == "clear":
                    cleared.append(msg)
                elif mode["reply"]:
                    writer.write((json.dumps({"t": "gate_reply", "id": msg["id"], "value": "approve"}) + "\n").encode("utf-8"))
                    await writer.drain()
        writer.close()

    async def _run() -> None:
        srv = await asyncio.start_unix_server(_server, path=str(sock_path))
        try:
            client = HudGateClient(sock_path=sock_path, timeout_sec=0.15, turn_id_fn=lambda: 1)
            assert await client.request_approval("42", "rm foo", turn_id=1) is True
            assert cleared == []

            # Timeout defaults to False and clears stale gate on HUD.
            mode["reply"] = False
            assert await client.request_approval("43", "rm bar", turn_id=1) is False
            await asyncio.sleep(0.05)
            assert len(cleared) == 1
        finally:
            srv.close()
            await srv.wait_closed()

    asyncio.run(_run())


def test_parse_gate_voice_reply() -> None:
    from voice_hud_gate import parse_gate_voice_reply

    assert parse_gate_voice_reply("Yes, confirm.") is True
    assert parse_gate_voice_reply("go ahead") is True
    assert parse_gate_voice_reply("Approve!") is True
    assert parse_gate_voice_reply("No cancel") is False
    assert parse_gate_voice_reply("don't") is False
    assert parse_gate_voice_reply("stop") is False
    assert parse_gate_voice_reply("no wait yes") is None
    assert parse_gate_voice_reply("let me think about this one for a second") is None
    assert parse_gate_voice_reply("") is None


def test_hud_gate_client_voice_resolve_clears_hud(tmp_path: Path) -> None:
    from voice_hud_gate import HudGateClient

    sock_path = tmp_path / "hud.sock"
    cleared: list[dict[str, Any]] = []

    async def _server(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        while True:
            raw = await reader.readline()
            if not raw:
                break
            msg = json.loads(raw.decode("utf-8"))
            if msg.get("t") == "gate" and msg.get("kind") == "clear":
                cleared.append(msg)
        writer.close()

    async def _run() -> None:
        srv = await asyncio.start_unix_server(_server, path=str(sock_path))
        try:
            client = HudGateClient(sock_path=sock_path, timeout_sec=2.0, turn_id_fn=lambda: 3)

            async def _speak() -> None:
                await asyncio.sleep(0.05)
                assert client.awaiting is True
                assert client.resolve_active(True, turn_id=3) is True

            t = asyncio.create_task(_speak())
            allowed = await client.request_approval("99", "sudo ls", turn_id=3)
            await t
            assert allowed is True
            await asyncio.sleep(0.05)
            assert len(cleared) == 1
        finally:
            srv.close()
            await srv.wait_closed()

    asyncio.run(_run())


def test_scoped_session_threads_and_search(tmp_path: Path) -> None:
    from voice_sessions import append_session_turn, search_session_logs

    store = VoiceSessionStore(tmp_path / "sessions.json")
    store.set_for_session("oa-1", "codex", "thr-1")
    store.set_for_session("oa-2", "codex", "thr-2")
    assert store.get_for_session("oa-1", "codex") == "thr-1"
    assert store.get_for_session("oa-2", "codex") == "thr-2"
    store.clear_for_session("oa-1", "codex")
    assert store.get_for_session("oa-1", "codex") is None
    assert store.get_for_session("oa-2", "codex") == "thr-2"

    log_dir = tmp_path / "sessions"
    append_session_turn("oa-1", role="user", text="Check battery health", backend="codex", log_dir=log_dir)
    append_session_turn("oa-2", role="assistant", text="Battery is 94 percent.", backend="opencode", log_dir=log_dir)
    hits = search_session_logs("battery", log_dir=log_dir)
    assert len(hits) == 2
    assert {h["session_id"] for h in hits} == {"oa-1", "oa-2"}
    assert search_session_logs("nonexistent-xyz", log_dir=log_dir) == []


def test_acp_adapter_session_stream_permission_and_resume(tmp_path: Path) -> None:
    from voice_backend_acp import AcpAdapter

    sent: list[dict[str, Any]] = []

    class _FakeStream:
        def __init__(self) -> None:
            self.q: asyncio.Queue[bytes] = asyncio.Queue()

        def write(self, data: bytes) -> None:
            obj = json.loads(data.decode("utf-8"))
            sent.append(obj)
            method = obj.get("method")
            rid = obj.get("id")
            if method == "initialize":
                self.q.put_nowait((json.dumps({"jsonrpc": "2.0", "id": rid, "result": {"agentCapabilities": {"loadSession": True}}}) + "\n").encode())
            elif method == "session/new":
                self.q.put_nowait((json.dumps({"jsonrpc": "2.0", "id": rid, "result": {"sessionId": "ses-abc"}}) + "\n").encode())
            elif method == "session/load":
                self.q.put_nowait((json.dumps({"jsonrpc": "2.0", "id": rid, "result": {"sessionId": obj["params"]["sessionId"]}}) + "\n").encode())
            elif method == "session/prompt":
                self.q.put_nowait((json.dumps({"jsonrpc": "2.0", "id": 77, "method": "session/request_permission", "params": {"toolCall": {"title": "run ls"}, "options": [{"optionId": "allow1", "kind": "allow_once"}, {"optionId": "rej1", "kind": "reject_once"}]}}) + "\n").encode())
                self.q.put_nowait((json.dumps({"jsonrpc": "2.0", "method": "session/update", "params": {"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "All good."}}}}) + "\n").encode())
                self.q.put_nowait((json.dumps({"jsonrpc": "2.0", "id": rid, "result": {"stopReason": "end_turn"}}) + "\n").encode())

        async def drain(self) -> None:
            return None

        async def readline(self) -> bytes:
            return await self.q.get()

    class _FakeProc:
        def __init__(self) -> None:
            self.stdin = _FakeStream()
            self.stdout = self.stdin
            self.stderr = None
            self.returncode = None

        def terminate(self) -> None:
            self.returncode = 0

        def kill(self) -> None:
            self.returncode = -9

        async def wait(self) -> int:
            return 0

    async def _spawn(*_args: Any, **_kwargs: Any) -> _FakeProc:
        return _FakeProc()

    async def _approve(_rid: str, title: str) -> bool:
        assert title == "run ls"
        return True

    async def _run() -> None:
        store = VoiceSessionStore(tmp_path / "sessions.json")
        a1 = AcpAdapter(
            session_store=store,
            oa_session_id="oa-99",
            system_prompt="Speak short.",
            spawn_fn=_spawn,
            on_approval=_approve,
        )
        a1.probe = lambda: (True, "/usr/bin/opencode")  # type: ignore[method-assign]
        chunks = [c async for c in a1.send_user("Status?", turn_id=1)]
        assert chunks == ["All good."]
        assert store.get_for_session("oa-99", "opencode") == "ses-abc"
        assert any(m.get("id") == 77 and m["result"]["outcome"] == {"outcome": "selected", "optionId": "allow1"} for m in sent)
        await a1.close()

        sent.clear()
        a2 = AcpAdapter(session_store=store, oa_session_id="oa-99", system_prompt="Speak short.", spawn_fn=_spawn)
        a2.probe = lambda: (True, "/usr/bin/opencode")  # type: ignore[method-assign]
        await a2.start()
        assert any(m.get("method") == "session/load" and m["params"]["sessionId"] == "ses-abc" for m in sent)
        await a2.close()

    asyncio.run(_run())
