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
        slash = [d async for d in adapter.send_user("/help", turn_id=2)]
        await adapter.close()
        assert "".join(got) == "Hi there."
        assert slash == []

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


def test_bridge_pre_muted_sink_and_hex_exit_codes() -> None:
    async def _run() -> None:
        mutes: list[tuple[str, bool]] = []
        hex_calls: list[tuple[str, ...]] = []

        async def _hex(*args: str) -> tuple[int, str, str]:
            hex_calls.append(args)
            if args == ("dictation", "start") and len([c for c in hex_calls if c == args]) == 1:
                return 3, "", "not running"
            if args == ("dictation", "stop", "--print"):
                return 4, "", ""
            return 0, "", ""

        async def _q() -> tuple[str | None, bool]:
            return "57", True  # already muted

        async def _m(sink_id: str, muted: bool) -> None:
            mutes.append((sink_id, muted))

        async def _noop() -> bool:
            return True

        bridge = VoiceBridge(
            backend=_FakeBackend(["Hello there friend."]),
            speaker=_FakeSpeaker(),
            hex_fn=_hex,
            sink_query_fn=_q,
            sink_mute_fn=_m,
            wake_fn=_noop,
            touch_fn=_noop,
        )
        r1 = await bridge.cmd_start()
        assert r1["ok"] and bridge.state == "LISTENING"
        assert ("start",) in hex_calls
        r2 = await bridge.cmd_stop()
        assert r2["empty"] is True and bridge.state == "IDLE"
        assert mutes == []  # pre-muted sink never touched

    asyncio.run(_run())


def test_bridge_turn_and_barge_in_mute_restore() -> None:
    async def _run() -> None:
        mutes: list[tuple[str, bool]] = []
        hex_calls: list[tuple[str, ...]] = []

        async def _hex(*args: str) -> tuple[int, str, str]:
            hex_calls.append(args)
            if args == ("dictation", "stop", "--print"):
                return 0, "Tell me a story", ""
            return 0, "", ""

        async def _q() -> tuple[str | None, bool]:
            return "57", False

        async def _m(sink_id: str, muted: bool) -> None:
            mutes.append((sink_id, muted))

        async def _noop() -> bool:
            return True

        speaker = _FakeSpeaker()
        backend = _FakeBackend(["Once upon a time there was a dog. ", "The end came quickly."])
        bridge = VoiceBridge(
            backend=backend, speaker=speaker, hex_fn=_hex,
            sink_query_fn=_q, sink_mute_fn=_m, wake_fn=_noop, touch_fn=_noop,
        )
        await bridge.cmd_start()
        assert mutes == [("57", True)]
        await bridge.cmd_stop()
        await asyncio.sleep(0.05)
        assert bridge.state == "IDLE"
        assert ("57", False) in mutes
        assert speaker.spoken == ["Once upon a time there was a dog.", "The end came quickly."]

        # Interrupt while LISTENING cancels hex and restores mute.
        await bridge.cmd_start()
        res = await bridge.cmd_interrupt()
        await asyncio.sleep(0.02)
        assert res["interrupted_from"] == "LISTENING"
        assert bridge.state == "IDLE"
        assert ("dictation", "cancel") in hex_calls
        assert mutes[-1] == ("57", False)

    asyncio.run(_run())


def test_abort_watcher_invokes_on_abort_and_notify_handles_missing_sock(tmp_path: Path) -> None:
    called: list[int] = []
    watcher = AbortWatcher(on_abort=lambda: called.append(1))
    assert not watcher.process_evdev_event(1, 1, 1, 1.0)
    assert watcher.process_evdev_event(1, 1, 1, 1.2)
    assert called == [1]
    assert notify_voice_interrupt(sock_path=tmp_path / "missing.sock") is False
