from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from voice_bridge import VoiceBridge

import server


class _FakeSpeaker:
    def __init__(self) -> None:
        self.bytes_written = 0
        self.current_raw_rms = 0.0
        self.spoken: list[str] = []

    def reset_turn_counters(self) -> None:
        self.bytes_written = 0

    async def speak_sentence(self, text: str, *, on_first_chunk: Any = None, on_rms: Any = None) -> int:
        if on_first_chunk is not None:
            on_first_chunk()
        self.spoken.append(text)
        return 100

    async def finish(self) -> None:
        pass

    async def abort(self) -> None:
        pass


class _FakeBackend:
    name = "fake"

    async def start(self) -> None:
        pass

    async def send_user(self, text: str, *, turn_id: int):
        yield f"Reply to {text}."

    async def interrupt(self) -> None:
        pass

    async def close(self) -> None:
        pass


def _make_bridge() -> VoiceBridge:
    async def _noop_async() -> None:
        return None

    async def _fake_stt(_wav: Path) -> tuple[int, str, str]:
        return 0, "hello world", ""

    return VoiceBridge(
        backend=_FakeBackend(),
        speaker=_FakeSpeaker(),
        transcribe_fn=_fake_stt,
        wake_fn=_noop_async,
        touch_fn=_noop_async,
    )


def test_has_non_latin() -> None:
    assert server.has_non_latin("hello world!") is False
    assert server.has_non_latin("हेलो") is True
    assert server.has_non_latin("വലിയ ജോലി") is True


def test_analyze_sessions_counts_unspeakable(tmp_path: Path) -> None:
    sfile = tmp_path / "abc.jsonl"
    sfile.write_text(
        "\n".join([
            json.dumps({"role": "user", "text": "hello"}),
            json.dumps({"role": "user", "text": "हेलो"}),
            json.dumps({"role": "assistant", "text": "हेलो! कैसे मदद करूँ?"}),
            json.dumps({"role": "assistant", "text": "Hi!", "interrupted": True}),
        ]),
        encoding="utf-8",
    )
    res = server.analyze_sessions(tmp_path)
    assert res["ok"] is True
    assert res["consecutive_user_no_reply"] == 1
    assert res["assistant_non_latin"] == 1
    assert res["assistant_unspeakable_dropped"] == 0
    assert res["user_non_latin"] == 1
    assert res["assistant_interrupted"] == 1


def test_diagnostic_monitor_flags_anomalies() -> None:
    async def _run() -> None:
        bridge = _make_bridge()
        mon = server.DiagnosticMonitor(bridge)

        bridge._set_state("IDLE")
        bridge._set_state("PROCESSING")  # illegal jump IDLE -> PROCESSING
        assert any(it["code"] == "illegal_transition" for it in mon.inconsistencies)

        await bridge.speaker.speak_sentence("हेलो")
        assert not any(it["code"] == "tts_dropped_unspeakable" for it in mon.inconsistencies)
        await bridge.speaker.speak_sentence("👍")
        assert any(it["code"] == "tts_dropped_unspeakable" for it in mon.inconsistencies)

        bridge._duck_event.clear()
        snap = mon.snapshot()
        assert snap["internals"]["duck_event_is_set"] is False
        assert any(it["code"] == "duck_event_stuck" for it in mon.inconsistencies)
        bridge._duck_event.set()
        await bridge.shutdown()

    asyncio.run(_run())


def test_http_api_and_say_cmd() -> None:
    async def _run() -> None:
        bridge = _make_bridge()
        mon = server.DiagnosticMonitor(bridge)
        srv = await server.serve_http("127.0.0.1", 0, mon, audit_fn=lambda: {"ok": True, "findings": []})
        port = srv.sockets[0].getsockname()[1]

        async def _req(method: str, path: str, body: dict[str, Any] | None = None) -> tuple[int, dict[str, Any]]:
            r, w = await asyncio.open_connection("127.0.0.1", port)
            raw_body = json.dumps(body).encode("utf-8") if body is not None else b""
            hdr = f"{method} {path} HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Length: {len(raw_body)}\r\nConnection: close\r\n\r\n"
            w.write(hdr.encode("ascii") + raw_body)
            await w.drain()
            data = await r.read()
            w.close()
            await w.wait_closed()
            head, payload = data.split(b"\r\n\r\n", 1)
            code = int(head.splitlines()[0].split()[1])
            return code, json.loads(payload.decode("utf-8"))

        try:
            code, st = await _req("GET", "/api/state")
            assert code == 200 and st["bridge"]["state"] == "IDLE"

            code, au = await _req("GET", "/api/audit")
            assert code == 200 and au["ok"] is True

            code, cmd_res = await _req("POST", "/api/cmd", {"cmd": "say", "arg": "ping"})
            assert code == 200 and cmd_res["ok"] is True
            await asyncio.sleep(0.05)
            if bridge._active_turn_task is not None:
                await bridge._active_turn_task
            assert bridge.speaker.spoken == ["Reply to ping."]
        finally:
            srv.close()
            await srv.wait_closed()
            await bridge.shutdown()

    asyncio.run(_run())
