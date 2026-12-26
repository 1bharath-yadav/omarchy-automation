"""Unit tests for voice_backends, voice_tts, and voice_bridge."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from safety import AbortWatcher
from voice_backends import (
    BackendNotInstalledError,
    ClaudeStreamJsonAdapter,
    CodexAppServerAdapter,
    OmpRpcAdapter,
    _read_jsonl_line,
    create_backend,
    prepare_codex_voice_home,
)
from voice_bridge import VoiceBridge, notify_voice_interrupt
from voice_tts import SentenceChunker, stream_pcm_http, strip_markdown_for_tts


def test_chunker_short_preamble_and_masking() -> None:
    c = SentenceChunker()
    chunks: list[str] = []
    for tok in ["Sure. ", "Dr. ", "Smith ", "uses ", "v1.", "2 ", "and ", "voice_tts.", "py. ", "Done."]:
        chunks.extend(c.feed(tok))
    chunks.extend(c.flush())
    assert chunks[0] == "Sure. Dr. Smith uses v1.2 and voice_tts.py."
    assert chunks[1] == "Done."


def test_chunker_code_fence_and_table_suppression() -> None:
    c = SentenceChunker()
    text = (
        "Here is an example for you today.\n"
        "```py\n"
        "x = 1\n"
        "```\n"
        "Wait a minute before running that.\n"
        "| col1 | col2 |\n"
        "| --- | --- |\n"
        "| a | b |\n"
        "That is all we need.\n"
    )
    chunks: list[str] = []
    for line in text.splitlines(keepends=True):
        chunks.extend(c.feed(line))
    chunks.extend(c.flush())
    assert chunks.count("Check the screen for the code block.") == 1
    assert chunks.count("Check the screen for the table.") == 1
    assert all("x = 1" not in ch for ch in chunks)


def test_chunker_pipe_in_shell_not_table() -> None:
    c = SentenceChunker()
    chunks = c.feed("Run ls | grep foo and check output.\n") + c.flush()
    assert chunks == ["Run ls | grep foo and check output."]


def test_chunker_split_fence_and_nested_fence() -> None:
    c = SentenceChunker()
    chunks: list[str] = []
    for tok in ["````md\n", "```\n", "inner\n", "```\n", "````\n", "After block finished now.\n"]:
        chunks.extend(c.feed(tok))
    chunks.extend(c.flush())
    assert chunks == ["Check the screen for the code block.", "After block finished now."]


def test_strip_markdown_for_tts() -> None:
    assert strip_markdown_for_tts("## Hello **world** see [docs](https://x.io) and `cmd`") == "Hello world see docs and cmd"


def test_stream_pcm_http_chunked_and_retry() -> None:
    async def _run() -> None:
        calls = 0

        async def _handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            nonlocal calls
            calls += 1
            await reader.readuntil(b"\r\n\r\n")
            if calls == 1:
                writer.close()
                await writer.wait_closed()
                return
            frame1 = b"\x01\x02" * 10
            frame2 = b"\x03\x04" * 5
            body = (
                f"{len(frame1):x}\r\n".encode() + frame1 + b"\r\n"
                + f"{len(frame2):x}\r\n".encode() + frame2 + b"\r\n"
                + b"0\r\n\r\n"
            )
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: audio/pcm\r\nTransfer-Encoding: chunked\r\n\r\n" + body)
            await writer.drain()
            writer.close()
            await writer.wait_closed()

        srv = await asyncio.start_server(_handler, "127.0.0.1", 0)
        port = srv.sockets[0].getsockname()[1]
        got = bytearray()

        async def _on_chunk(chunk: bytes) -> None:
            got.extend(chunk)

        try:
            n = await stream_pcm_http("Hello", _on_chunk, host="127.0.0.1", port=port)
        finally:
            srv.close()
            await srv.wait_closed()
        assert calls == 2
        assert n == 30
        assert bytes(got) == b"\x01\x02" * 10 + b"\x03\x04" * 5

    asyncio.run(_run())


def test_read_jsonl_line_skips_oversized_and_bad_json() -> None:
    async def _run() -> None:
        reader = asyncio.StreamReader(limit=64)
        reader.feed_data(b"x" * 200 + b"\nnot-json\n{\"ok\":true}\n")
        reader.feed_eof()
        obj = await _read_jsonl_line(reader)
        assert obj == {"ok": True}

    asyncio.run(_run())


def test_claude_stub_and_factory_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    stub = ClaudeStreamJsonAdapter()
    monkeypatch.setattr("shutil.which", lambda name: "/usr/bin/omp" if name == "omp" else None)
    ok, _ = stub.probe()
    assert not ok
    with pytest.raises(BackendNotInstalledError):
        asyncio.run(stub.start())
    chosen = create_backend("claude", fallback="omp")
    assert chosen.name == "omp"


def test_prepare_codex_voice_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_home = tmp_path / "home"
    (fake_home / ".codex").mkdir(parents=True)
    (fake_home / ".codex" / "auth.json").write_text('{"tok":"x"}', encoding="utf-8")
    monkeypatch.setattr(Path, "home", staticmethod(lambda: fake_home))
    target = tmp_path / "isolated"
    out = prepare_codex_voice_home(target)
    assert out == target
    assert (target / "auth.json").is_symlink()
    assert (target.stat().st_mode & 0o777) == 0o700


class _FakeStdin:
    def __init__(self, on_write: Any) -> None:
        self._on_write = on_write
        self.written: list[dict[str, Any]] = []

    def write(self, data: bytes) -> None:
        obj = json.loads(data.decode("utf-8"))
        self.written.append(obj)
        self._on_write(obj)

    async def drain(self) -> None:
        return None


class _FakeProc:
    def __init__(self, on_write: Any) -> None:
        self.stdout = asyncio.StreamReader(limit=4 * 1024 * 1024)
        self.stderr = asyncio.StreamReader()
        self.stderr.feed_eof()
        self.stdin = _FakeStdin(on_write)
        self.returncode: int | None = None

    def push(self, obj: dict[str, Any]) -> None:
        self.stdout.feed_data((json.dumps(obj) + "\n").encode("utf-8"))

    def terminate(self) -> None:
        self.returncode = -15
        self.stdout.feed_eof()

    def kill(self) -> None:
        self.returncode = -9
        self.stdout.feed_eof()

    async def wait(self) -> int:
        self.returncode = self.returncode if self.returncode is not None else 0
        return self.returncode


def test_omp_adapter_deltas_and_slash_agent_invoked_false(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("shutil.which", lambda _n: "/usr/bin/omp")

    async def _run() -> None:
        proc_holder: dict[str, _FakeProc] = {}

        def _on_write(obj: dict[str, Any]) -> None:
            p = proc_holder["p"]
            if obj.get("type") == "prompt" and obj.get("message") == "/help":
                p.push({"type": "prompt_result", "id": obj["id"], "agentInvoked": False, "sessionSettled": True})
            elif obj.get("type") == "prompt":
                p.push({"type": "message_update", "assistantMessageEvent": {"type": "text_delta", "delta": "Hi "}})
                p.push({"type": "message_update", "assistantMessageEvent": {"type": "text_delta", "delta": "there."}})
                p.push({"type": "agent_end"})
                p.push({"type": "prompt_result", "id": obj["id"], "agentInvoked": True, "sessionSettled": True})
                p.push({"type": "session_settled"})

        async def _spawn(*_args: Any, **_kwargs: Any) -> _FakeProc:
            p = _FakeProc(_on_write)
            p.push({"type": "ready", "protocolVersion": 1})
            proc_holder["p"] = p
            return p

        adapter = OmpRpcAdapter(spawn_fn=_spawn)
        got = [d async for d in adapter.send_user("hello", turn_id=1)]
        got2 = [d async for d in adapter.send_user("again", turn_id=2)]
        slash = [d async for d in adapter.send_user("/help", turn_id=3)]
        await adapter.close()
        assert "".join(got) == "Hi there."
        assert "".join(got2) == "Hi there."
        assert slash == []

    asyncio.run(_run())


def test_omp_adapter_ignores_stale_settled_preserves_tool_phase_and_surfaces_error(monkeypatch: pytest.MonkeyPatch) -> None:
    from voice_stdio import AgentEvent, BackendError

    monkeypatch.setattr("shutil.which", lambda _n: "/usr/bin/omp")

    async def _run() -> None:
        proc_holder: dict[str, _FakeProc] = {}
        events: list[AgentEvent] = []

        def _on_write(obj: dict[str, Any]) -> None:
            p = proc_holder["p"]
            if obj.get("message") == "tool":
                # Inject stale session_settled from a prior turn plus unmatched prompt_result.
                p.push({"type": "session_settled"})
                p.push({"type": "prompt_result", "id": "p-stale", "agentInvoked": True, "sessionSettled": True})
                p.push({"type": "tool_execution_start", "toolName": "bash"})
                p.push({"type": "message_update", "assistantMessageEvent": {"type": "text_delta", "delta": "Done."}})
                p.push({"type": "prompt_result", "id": obj["id"], "agentInvoked": True, "sessionSettled": True})
                p.push({"type": "session_settled"})
            elif obj.get("message") == "boom":
                p.push({
                    "type": "prompt_result",
                    "id": obj["id"],
                    "agentInvoked": True,
                    "status": "error",
                    "sessionSettled": True,
                    "error": {"message": "model exploded"},
                })
                p.push({"type": "session_settled"})

        async def _spawn(*_args: Any, **_kwargs: Any) -> _FakeProc:
            p = _FakeProc(_on_write)
            p.push({"type": "ready", "protocolVersion": 1})
            proc_holder["p"] = p
            return p

        adapter = OmpRpcAdapter(tools="bash", spawn_fn=_spawn, on_event=events.append)
        got = [d async for d in adapter.send_user("tool", turn_id=1)]
        assert got == ["Done."]
        assert [e.kind for e in events] == ["tool_start", "text_delta"]

        try:
            async for _ in adapter.send_user("boom", turn_id=2):
                pass
            raise AssertionError("expected BackendError")
        except BackendError as exc:
            assert "model exploded" in str(exc)
        await adapter.close()

    asyncio.run(_run())


def test_codex_adapter_roundtrip_and_approval(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr("shutil.which", lambda _n: "/usr/bin/codex")

    async def _run() -> None:
        proc_holder: dict[str, _FakeProc] = {}
        approvals: list[dict[str, Any]] = []

        def _on_write(obj: dict[str, Any]) -> None:
            p = proc_holder["p"]
            m = obj.get("method")
            if m == "initialize":
                p.push({"id": obj["id"], "result": {"userAgent": "oa-voice/0.179.0"}})
            elif m == "thread/start":
                p.push({"id": obj["id"], "result": {"thread": {"id": "thr-1"}}})
            elif m == "turn/start":
                p.push({"id": obj["id"], "result": {"turn": {"id": "turn-1", "status": "inProgress"}}})
                p.push({"id": 99, "method": "item/commandExecution/requestApproval", "params": {"command": "ls"}})
                p.push({"method": "item/agentMessage/delta", "params": {"delta": "Hello world."}})
                p.push({"method": "turn/completed", "params": {"threadId": "thr-1", "turn": {"id": "turn-1", "status": "completed"}}})
            elif obj.get("id") == 99:
                approvals.append(obj)

        async def _spawn(*_args: Any, **_kwargs: Any) -> _FakeProc:
            p = _FakeProc(_on_write)
            proc_holder["p"] = p
            return p

        adapter = CodexAppServerAdapter(codex_home=tmp_path / "c", auto_approve=False, spawn_fn=_spawn)
        got = [d async for d in adapter.send_user("hi", turn_id=1)]
        await adapter.close()
        assert "".join(got) == "Hello world."
        assert approvals == [{"id": 99, "result": {"decision": "decline"}}]

    asyncio.run(_run())


class _FakeBackend:
    name = "fake"

    def __init__(self, deltas: list[str], delay: float = 0.0) -> None:
        self._deltas = deltas
        self._delay = delay
        self.interrupted = 0

    def probe(self) -> tuple[bool, str]:
        return True, "fake"

    async def start(self) -> None:
        return None

    async def send_user(self, _text: str, *, turn_id: int) -> AsyncIterator[str]:
        del turn_id
        for d in self._deltas:
            if self._delay:
                await asyncio.sleep(self._delay)
            yield d

    async def interrupt(self) -> None:
        self.interrupted += 1

    async def close(self) -> None:
        return None


class _FakeSpeaker:
    def __init__(self) -> None:
        self.spoken: list[str] = []
        self.aborted = 0

    async def speak_sentence(self, text: str, *, on_first_chunk: Any = None) -> int:
        if on_first_chunk is not None:
            on_first_chunk()
        self.spoken.append(text)
        return len(text)

    async def finish(self) -> None:
        return None

    async def abort(self) -> None:
        self.aborted += 1


def test_bridge_waits_and_merges_continuation_transcripts() -> None:
    async def _run() -> None:
        parts = iter(["open the browser", "and go to github"])

        async def _transcribe(_wav: object) -> tuple[int, str, str]:
            return 0, next(parts), ""

        async def _noop() -> bool:
            return True

        class _RecordingBackend(_FakeBackend):
            def __init__(self) -> None:
                super().__init__(["Done."])
                self.prompts: list[str] = []

            async def send_user(self, text: str, *, turn_id: int) -> AsyncIterator[str]:
                self.prompts.append(text)
                async for tok in super().send_user(text, turn_id=turn_id):
                    yield tok

        backend = _RecordingBackend()
        bridge = VoiceBridge(
            backend=backend, speaker=_FakeSpeaker(), transcribe_fn=_transcribe,
            wake_fn=_noop, touch_fn=_noop, transcript_wait_sec=0.15,
        )
        await bridge.cmd_start()
        bridge._on_utterance(b"\x00" * 1024)
        await asyncio.sleep(0.05)
        assert backend.prompts == []  # still waiting for continuation
        bridge._on_speech_start()  # cancels first timer mid-continuation
        bridge._on_utterance(b"\x00" * 1024)
        await asyncio.sleep(0.05)
        assert backend.prompts == []  # timer restarted for second part
        await asyncio.sleep(0.25)
        assert backend.prompts == ["open the browser and go to github"]
        await bridge.cmd_interrupt()

    asyncio.run(_run())


def test_bridge_empty_transcript_returns_to_listening() -> None:
    async def _run() -> None:
        async def _transcribe(_wav: object) -> tuple[int, str, str]:
            return 4, "", ""

        async def _noop() -> bool:
            return True

        bridge = VoiceBridge(
            backend=_FakeBackend(["Hello there friend."]),
            speaker=_FakeSpeaker(),
            transcribe_fn=_transcribe,
            wake_fn=_noop,
            touch_fn=_noop,
        )
        r1 = await bridge.cmd_start()
        assert r1["ok"] and bridge.state == "LISTENING"
        assert bridge._vad.max_initial_silence_ms is None
        bridge._on_utterance(b"\x00" * 1024)
        await asyncio.sleep(0.05)
        assert bridge.state == "LISTENING"
        assert bridge._vad.max_initial_silence_ms is None
        res = await bridge.cmd_interrupt()
        assert res["interrupted_from"] == "LISTENING"
        assert bridge.state == "IDLE"

    asyncio.run(_run())


def test_bridge_turn_and_barge_in_returns_to_listening() -> None:
    async def _run() -> None:
        seen_wavs: list[object] = []

        async def _transcribe(wav: object) -> tuple[int, str, str]:
            seen_wavs.append(wav)
            return 0, "Tell me a story", ""

        async def _noop() -> bool:
            return True

        speaker = _FakeSpeaker()
        backend = _FakeBackend(["Once upon a time there was a dog. ", "The end came quickly."])
        bridge = VoiceBridge(
            backend=backend, speaker=speaker, transcribe_fn=_transcribe,
            wake_fn=_noop, touch_fn=_noop, transcript_wait_sec=0.0,
        )
        await bridge.cmd_start()
        assert bridge.state == "LISTENING"
        bridge._on_speech_start()
        assert bridge.state == "RECORDING"
        bridge._on_utterance(b"\x00" * 2048)
        await asyncio.sleep(0.42)  # wait past 0.30s post-TTS cooldown
        assert len(seen_wavs) == 1
        assert speaker.spoken == ["Once upon a time there was a dog.", "The end came quickly."]
        assert bridge.state == "LISTENING"  # stays open for follow-up conversation

        res = await bridge.cmd_interrupt()
        assert res["interrupted_from"] == "LISTENING"
        assert bridge.state == "IDLE"

    asyncio.run(_run())


def test_abort_watcher_invokes_on_abort_and_notify_handles_missing_sock(tmp_path: Path) -> None:
    called: list[int] = []
    watcher = AbortWatcher(on_abort=lambda: called.append(1))
    assert not watcher.process_evdev_event(1, 1, 1, 1.0)
    assert watcher.process_evdev_event(1, 1, 1, 1.2)
    assert called == [1]
    assert notify_voice_interrupt(sock_path=tmp_path / "missing.sock") is False


def test_voice_bridge_epoch_seq_and_tool_phase() -> None:
    from voice_stdio import AgentEvent

    bridge = VoiceBridge(
        backend=_FakeBackend([]),
        speaker=_FakeSpeaker(),
        transcribe_fn=lambda _w: asyncio.sleep(0, result=(0, "", "")),
        wake_fn=lambda: asyncio.sleep(0, result=True),
        touch_fn=lambda: asyncio.sleep(0, result=True),
    )
    events: list[dict[str, object]] = []
    bridge._emit_hud = events.append  # type: ignore[method-assign]
    bridge._set_state("PROCESSING", phase="thinking", text="working")
    bridge._on_backend_event(AgentEvent(kind="tool_start", text="commandExecution"))
    assert bridge.phase == "tool_running"
    bridge._on_backend_event(AgentEvent(kind="text_delta", text="Done."))
    assert bridge.phase == "thinking"
    assert [e["seq"] for e in events] == [1, 2, 3]
    assert all(e["epoch"] == bridge._hud_epoch for e in events)
    assert [e["phase"] for e in events] == ["thinking", "tool_running", "thinking"]


def test_codex_ignores_stale_turn_completed(tmp_path: Path) -> None:
    from voice_backend_codex import CodexAppServerAdapter
    from voice_stdio import AgentEvent

    seen_events: list[AgentEvent] = []

    class _FakeProc:
        def __init__(self) -> None:
            self.returncode = None
            self.stdout = asyncio.StreamReader()
            self.stderr = asyncio.StreamReader()
            self.stdin = _DummyWriter(self.stdout)
            self.stderr.feed_eof()

    class _DummyWriter:
        def __init__(self, stdout: asyncio.StreamReader) -> None:
            self._stdout = stdout

        def write(self, data: bytes) -> None:
            import json

            req = json.loads(data.decode("utf-8"))
            rid = req.get("id")
            self._stdout.feed_data((json.dumps({"id": rid, "result": {"turn": {"id": "turn-new"}}}) + "\n").encode())
            self._stdout.feed_data(b'{"method":"turn/completed","params":{"turn":{"id":"turn-old"}}}\n')
            self._stdout.feed_data(b'{"method":"item/started","params":{"item":{"type":"commandExecution"}}}\n')
            self._stdout.feed_data(b'{"method":"item/agentMessage/delta","params":{"delta":"Fresh reply."}}\n')
            self._stdout.feed_data(b'{"method":"turn/completed","params":{"turn":{"id":"turn-new"}}}\n')
            self._stdout.feed_eof()

        async def drain(self) -> None:
            return None

        def is_closing(self) -> bool:
            return False

        def close(self) -> None:
            return None

    async def _run() -> list[str]:
        adapter = CodexAppServerAdapter(codex_home=tmp_path, on_event=seen_events.append)
        adapter._proc = _FakeProc()  # type: ignore[assignment]
        adapter._thread_id = "thr-1"
        out: list[str] = []
        async for d in adapter.send_user("hi", turn_id=2):
            out.append(d)
        return out

    deltas = asyncio.run(_run())
    assert deltas == ["Fresh reply."]
    assert [e.kind for e in seen_events] == ["tool_start", "text_delta"]


def test_codex_turn_start_error_raises_immediately(tmp_path: Path) -> None:
    from voice_backend_codex import CodexAppServerAdapter
    from voice_stdio import BackendError

    class _ErrWriter:
        def __init__(self, stdout: asyncio.StreamReader) -> None:
            self._stdout = stdout

        def write(self, data: bytes) -> None:
            import json

            rid = json.loads(data.decode("utf-8")).get("id")
            self._stdout.feed_data((json.dumps({"id": rid, "error": {"message": "bad request"}}) + "\n").encode())
            self._stdout.feed_eof()

        async def drain(self) -> None:
            return None

        def is_closing(self) -> bool:
            return False

        def close(self) -> None:
            return None

    class _Proc:
        def __init__(self) -> None:
            self.returncode = None
            self.stdout = asyncio.StreamReader()
            self.stderr = asyncio.StreamReader()
            self.stdin = _ErrWriter(self.stdout)
            self.stderr.feed_eof()

    async def _run() -> None:
        adapter = CodexAppServerAdapter(codex_home=tmp_path)
        adapter._proc = _Proc()  # type: ignore[assignment]
        adapter._thread_id = "thr-1"
        try:
            async for _ in adapter.send_user("hi", turn_id=1):
                pass
            raise AssertionError("expected BackendError")
        except BackendError as exc:
            assert "bad request" in str(exc)

    asyncio.run(_run())


def test_resume_session_keeps_mic_open_and_brief_respects_turn_id(tmp_path: Path, monkeypatch: Any) -> None:
    from voice_sessions import append_session_turn

    append_session_turn("sess-keep", role="user", text="hello", backend="codex", log_dir=tmp_path)
    monkeypatch.setattr("voice_bridge.default_sessions_log_dir", lambda: tmp_path)

    class _InterruptingSpeaker(_FakeSpeaker):
        def __init__(self, bridge_ref: list[VoiceBridge]) -> None:
            super().__init__()
            self._bridge_ref = bridge_ref

        async def speak_sentence(self, text: str, *, on_first_chunk: Any = None, on_rms: Any = None) -> int:
            del on_rms
            if on_first_chunk is not None:
                on_first_chunk()
            self.spoken.append(text)
            # Simulate barge-in advancing turn_id mid-announcement.
            self._bridge_ref[0].turn_id += 1
            self._bridge_ref[0].state = "PROCESSING"
            return len(text)

    async def _noop() -> bool:
        return True

    async def _run() -> None:
        ref: list[VoiceBridge] = []
        spk = _InterruptingSpeaker(ref)
        bridge = VoiceBridge(
            backend=_FakeBackend([]),
            speaker=spk,
            transcribe_fn=lambda _w: asyncio.sleep(0, result=(0, "", "")),
            wake_fn=_noop,
            touch_fn=_noop,
        )
        ref.append(bridge)
        bridge._mic_open = True
        bridge.state = "LISTENING"
        await bridge._on_panel_reply({"mode": "sessions", "status": "selected", "value": "sess-keep"})
        assert bridge._mic_open is True
        # Because turn_id bumped mid-_speak_brief, _speak_brief must NOT overwrite PROCESSING back to LISTENING.
        assert bridge.state == "PROCESSING"

    asyncio.run(_run())


def test_open_sessions_panel_does_not_clobber_speaking_state() -> None:
    async def _noop() -> bool:
        return True

    async def _run() -> None:
        bridge = VoiceBridge(
            backend=_FakeBackend([]),
            speaker=_FakeSpeaker(),
            transcribe_fn=lambda _w: asyncio.sleep(0, result=(0, "", "")),
            wake_fn=_noop,
            touch_fn=_noop,
        )
        bridge._mic_open = True
        bridge.state = "SPEAKING"
        bridge.phase = "speaking"
        res = await bridge.open_sessions_panel()
        assert res["ok"] is True
        assert bridge.state == "SPEAKING"
        assert bridge.phase == "speaking"

    asyncio.run(_run())


def test_pending_panel_confirm_returns_to_listening() -> None:
    async def _noop() -> bool:
        return True

    async def _yes(_wav: Path) -> tuple[int, str, str]:
        return 0, "yes", ""

    async def _run() -> None:
        import time

        bridge = VoiceBridge(
            backend=_FakeBackend([]),
            speaker=_FakeSpeaker(),
            transcribe_fn=_yes,
            wake_fn=_noop,
            touch_fn=_noop,
        )
        bridge._mic_open = True
        bridge.state = "RECORDING"
        bridge.phase = "transcribing"
        bridge._pending_panel_prompt = {"kind": "open_sessions_panel", "query": "", "expires_at": time.monotonic() + 10.0}
        bridge._active_turn_task = asyncio.create_task(bridge._process_utterance(b"\x00" * 1024, bridge.turn_id))
        await asyncio.sleep(0.05)
        assert bridge.state == "LISTENING"
        assert bridge.phase == "listening"
        assert bridge._active_turn_task is None

    asyncio.run(_run())


def test_cmd_interrupt_aborts_inflight_cmd_start(monkeypatch: pytest.MonkeyPatch) -> None:
    import voice_bridge

    async def _noop() -> bool:
        return True

    async def _run() -> None:
        entered = asyncio.Event()
        release = asyncio.Event()

        def _slow_headset() -> bool:
            entered.set()
            import time

            time.sleep(0.05)
            return False

        monkeypatch.setattr(voice_bridge, "detect_output_is_headset", _slow_headset)
        bridge = VoiceBridge(
            backend=_FakeBackend([]),
            speaker=_FakeSpeaker(),
            transcribe_fn=lambda _w: asyncio.sleep(0, result=(0, "", "")),
            wake_fn=_noop,
            touch_fn=_noop,
        )
        start_task = asyncio.create_task(bridge.cmd_start())
        await asyncio.sleep(0.01)
        await bridge.cmd_interrupt()
        res = await start_task
        assert res["ok"] is False
        assert bridge.state == "IDLE"
        del release

    asyncio.run(_run())


def test_run_hex_transcribe_auto_omits_language(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    import voice_vad

    captured: list[list[str]] = []

    class _FakeProc:
        returncode = 0

        async def communicate(self) -> tuple[bytes, bytes]:
            return b"ok", b""

    async def _fake_exec(*cmd: str, **kwargs: Any) -> _FakeProc:
        captured.append(list(cmd))
        return _FakeProc()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", _fake_exec)
    wav = tmp_path / "a.wav"
    wav.write_bytes(b"RIFF")

    asyncio.run(voice_vad.run_hex_transcribe(wav, language="auto"))
    asyncio.run(voice_vad.run_hex_transcribe(wav, language="en"))
    assert "--language" not in captured[0]
    assert "--language" in captured[1] and "en" in captured[1]


def test_speech_cancel_exits_stuck_recording_only_when_recording_phase() -> None:
    async def _noop() -> bool:
        return True

    bridge = VoiceBridge(
        backend=_FakeBackend([]),
        speaker=_FakeSpeaker(),
        transcribe_fn=lambda _w: asyncio.sleep(0, result=(0, "", "")),
        wake_fn=_noop,
        touch_fn=_noop,
    )
    bridge.state = "RECORDING"
    bridge.phase = "recording"
    bridge._on_speech_cancel()
    assert bridge.state == "LISTENING"
    assert bridge.phase == "listening"

    # Must not interrupt active STT transcription.
    bridge.state = "RECORDING"
    bridge.phase = "transcribing"
    bridge._on_speech_cancel()
    assert bridge.state == "RECORDING"
    assert bridge.phase == "transcribing"


def test_omp_handles_extension_ui_request() -> None:
    async def _run() -> None:
        frames = [
            {"type": "ready"},
            {"type": "extension_ui_request", "id": "ui-1", "method": "confirm"},
            {"type": "message_update", "assistantMessageEvent": {"type": "text_delta", "delta": "ok"}},
            {"type": "prompt_result", "id": "p-1", "status": "ok", "sessionSettled": True},
            {"type": "session_settled"},
        ]
        sent: list[dict[str, Any]] = []

        class _FakeStdin:
            def write(self, data: bytes) -> None:
                sent.append(json.loads(data.decode("utf-8")))

            async def drain(self) -> None:
                pass

        class _FakeStdout:
            def __init__(self, items: list[dict[str, Any]]) -> None:
                self._items = [json.dumps(x).encode("utf-8") + b"\n" for x in items]

            async def readline(self) -> bytes:
                return self._items.pop(0) if self._items else b""

        class _FakeProc:
            returncode = None
            stdin = _FakeStdin()
            stdout = _FakeStdout(frames)
            stderr = _FakeStdout([])

            def terminate(self) -> None:
                self.returncode = 0

            async def wait(self) -> int:
                return 0

        async def _spawn(*_a: Any, **_k: Any) -> _FakeProc:
            return _FakeProc()

        adapter = OmpRpcAdapter(spawn_fn=_spawn, auto_approve=False)
        chunks = [c async for c in adapter.send_user("hi", turn_id=1)]
        assert chunks == ["ok"]
        ui_replies = [m for m in sent if m.get("type") == "extension_ui_response"]
        assert ui_replies == [{"type": "extension_ui_response", "id": "ui-1", "cancelled": True}]

    asyncio.run(_run())
