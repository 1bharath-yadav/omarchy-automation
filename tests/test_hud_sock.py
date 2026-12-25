"""Unit tests for hud.sock HudHub, HudClient narration suppression, and PCM RMS."""

from __future__ import annotations

import array
import asyncio
import json
from pathlib import Path
from typing import Any

from hud_client import HudClient
from hud_hub import HudHub, publish_hud_event
from voice_tts import pcm_rms_level


def test_hud_hub_fanout_and_commands(tmp_path: Path) -> None:
    async def _run() -> None:
        cmds: list[dict[str, Any]] = []

        async def _on_cmd(msg: dict[str, Any]) -> None:
            cmds.append(msg)

        hub = HudHub(on_command=_on_cmd)
        sock = tmp_path / "hud.sock"
        srv = await asyncio.start_unix_server(hub.handle_client, path=str(sock))
        try:
            r, w = await asyncio.open_unix_connection(str(sock))
            w.write(b'{"cmd":"subscribe"}\n')
            await w.drain()
            # Initial snapshot: state, health, config, audit
            init = [json.loads((await r.readline()).decode()) for _ in range(4)]
            assert init[0]["t"] == "state" and init[0]["session"] == "OFF"

            # Publisher pushes state, gate, capture_mask, audit
            hub.ingest_event({"t": "state", "session": "ACTING", "voice": "SPEAKING", "text": "Hi"})
            hub.ingest_event({"t": "gate", "kind": "p0_confirm", "id": "g1", "body": "rm -rf /tmp/x"})
            hub.ingest_event({"t": "capture_mask", "hide": True})
            hub.ingest_event({"t": "audit", "op": "click(10,20)", "ctx": "foot"})

            ev_state = json.loads((await r.readline()).decode())
            ev_gate = json.loads((await r.readline()).decode())
            ev_mask = json.loads((await r.readline()).decode())
            ev_audit = json.loads((await r.readline()).decode())
            assert ev_state["session"] == "ACTING" and ev_state["voice"] == "SPEAKING"
            assert ev_gate["id"] == "g1"
            assert ev_mask["hide"] is True
            assert ev_audit["items"][-1]["op"] == "click(10,20)"

            # Subscriber sends UI commands
            w.write(b'{"cmd":"gate_reply","id":"g1","value":"deny"}\n')
            w.write(b'{"cmd":"stop_session"}\n')
            await w.drain()
            await asyncio.sleep(0.05)
            assert any(c["cmd"] == "gate_reply" and c["value"] == "deny" for c in cmds)
            assert any(c["cmd"] == "stop_session" for c in cmds)

            w.close()
            await w.wait_closed()
        finally:
            await hub.close_all()
            srv.close()
            await srv.wait_closed()

    asyncio.run(_run())


def test_hud_hub_drops_slow_subscriber() -> None:
    hub = HudHub()

    class _SlowTransport:
        def get_write_buffer_size(self) -> int:
            return 1024 * 1024  # exceeds 128 KiB limit

    class _SlowWriter:
        transport = _SlowTransport()
        closed = False

        def is_closing(self) -> bool:
            return self.closed

        def write(self, _data: bytes) -> None:
            raise AssertionError("should not write to overloaded subscriber")

        def close(self) -> None:
            self.closed = True

    sw = _SlowWriter()
    hub._subscribers.add(sw)  # type: ignore[arg-type]
    sent = hub.broadcast({"t": "rms", "level": 0.5})
    assert sent == 0
    assert sw.closed is True
    assert not hub._subscribers


def test_hud_client_suppresses_observing_narration() -> None:
    sent: list[dict[str, Any]] = []
    client = HudClient(runner=sent.append)
    client.banner(state="observing", text="Observing window")
    client.banner(state="acting", text="click", step=2, total=5)
    client.audit("click(10,20)", ctx="foot")
    client.capture_mask(True)
    client.capture_mask(False)
    client.close()
    assert all(p.get("text") != "Observing window" for p in sent)
    assert any(p.get("t") == "state" and p.get("session") == "ACTING" and p.get("text") == "2/5" for p in sent)
    assert any(p.get("t") == "audit" and p.get("op") == "click(10,20)" for p in sent)
    assert [p["hide"] for p in sent if p.get("t") == "capture_mask"] == [True, False]


def test_publish_hud_event_missing_sock_returns_false(tmp_path: Path) -> None:
    assert publish_hud_event({"t": "rms", "level": 0.1}, sock_path=tmp_path / "nope.sock") is False


def test_pcm_rms_level_silence_and_tone() -> None:
    assert pcm_rms_level(b"") == 0.0
    assert pcm_rms_level(b"\x00\x00" * 100) == 0.0
    tone = array.array("h", [8000, -8000] * 100).tobytes()
    lvl = pcm_rms_level(tone)
    assert 0.5 < lvl <= 1.0


def test_toggle_session_wakes_and_listens_then_interrupts_and_stops(monkeypatch: Any) -> None:
    import lease_client

    calls: list[str] = []
    state = {"lease": "COLD"}

    monkeypatch.setattr(lease_client, "lease_status", lambda **_kw: {"state": state["lease"]})
    monkeypatch.setattr(lease_client, "wake_lease", lambda **_kw: (calls.append("wake"), state.__setitem__("lease", "WARM"))[0] or "OK")
    monkeypatch.setattr(lease_client, "stop_lease", lambda **_kw: (calls.append("stop"), state.__setitem__("lease", "COLD"))[0] or True)
    monkeypatch.setattr(lease_client, "_send_voice_cmd", lambda cmd, **_kw: calls.append(f"voice:{cmd}") or "ok")
    monkeypatch.setattr(lease_client, "_cancel_hex_capture", lambda **_kw: calls.append("hex:cancel"))

    assert lease_client.toggle_session() == "listening"
    assert calls == ["wake", "voice:start"]
    calls.clear()
    assert lease_client.toggle_session() == "stopped"
    assert calls == ["voice:interrupt", "stop"]


def test_hud_hub_forwards_meter_event() -> None:
    hub = HudHub()
    seen: list[bytes] = []

    class _Transport:
        def get_write_buffer_size(self) -> int:
            return 0

    class _Writer:
        transport = _Transport()

        def is_closing(self) -> bool:
            return False

        def write(self, data: bytes) -> None:
            seen.append(data)

        def close(self) -> None:
            return None

    hub._subscribers.add(_Writer())  # type: ignore[arg-type]
    hub.ingest_event({"t": "meter", "text": "[stt:220ms | ttft:800ms | total:3.1s]"})
    assert len(seen) == 1
    assert b'"t":"meter"' in seen[0]
    assert b"stt:220ms" in seen[0]


def test_hud_hub_seq_fencing_and_panel_snapshot() -> None:
    hub = HudHub()
    seen: list[dict[str, Any]] = []

    class _Transport:
        def get_write_buffer_size(self) -> int:
            return 0

    class _Writer:
        transport = _Transport()

        def is_closing(self) -> bool:
            return False

        def write(self, data: bytes) -> None:
            seen.append(json.loads(data.decode("utf-8")))

        def close(self) -> None:
            return None

    hub._subscribers.add(_Writer())  # type: ignore[arg-type]
    hub.ingest_event({"t": "state", "session": "STANDBY", "voice": "PROCESSING", "phase": "thinking", "epoch": "e1", "seq": 5, "turn_id": 2})
    assert hub.state["phase"] == "thinking" and seen[-1]["hub_seq"] == 1
    assert "epoch" not in seen[-1] and "seq" not in seen[-1]

    # Older seq in same epoch must be dropped.
    hub.ingest_event({"t": "state", "voice": "LISTENING", "phase": "listening", "epoch": "e1", "seq": 4, "turn_id": 1})
    assert hub.state["voice"] == "PROCESSING" and hub.state["phase"] == "thinking"

    # Lease OFF must advance hub_seq and reset voice/phase/panel so QML closes tesseract cleanly.
    hub.ingest_event({"t": "panel", "action": "open", "id": "p1", "mode": "sessions", "title": "Sessions", "items": [{"id": "s1", "title": "One"}]})
    hub.update_state(session="OFF", heartbeat=False)
    assert seen[-1]["session"] == "OFF" and seen[-1]["voice"] == "IDLE" and seen[-1]["phase"] == "idle"
    assert seen[-1]["hub_seq"] == 2
    assert hub.panel is None

    # Stale voice-only packet while session is OFF must NOT resurrect the tesseract.
    hub.ingest_event({"t": "state", "voice": "LISTENING", "phase": "listening", "epoch": "e2", "seq": 1, "turn_id": 0})
    assert hub.state["session"] == "OFF" and hub.state["voice"] == "IDLE"

    # Explicit session wake + new epoch advances hub_seq and tracks epochs independently.
    hub.ingest_event({"t": "state", "session": "STANDBY", "voice": "LISTENING", "phase": "listening", "epoch": "e2", "seq": 2, "turn_id": 0})
    assert hub.state["voice"] == "LISTENING" and seen[-1]["hub_seq"] == 3

    # Late packet from old epoch e1 (seq 4 <= 5) must still be dropped after e2 arrived (no A/B epoch flip).
    hub.ingest_event({"t": "state", "voice": "PROCESSING", "phase": "thinking", "epoch": "e1", "seq": 4, "turn_id": 1})
    assert hub.state["voice"] == "LISTENING" and seen[-1]["hub_seq"] == 3

    hub.ingest_event({"t": "panel", "action": "open", "id": "p1", "mode": "sessions", "title": "Sessions", "items": [{"id": "s1", "title": "One"}]})
    assert any(ev.get("t") == "panel" and ev.get("id") == "p1" for ev in hub.snapshot_events())

    hub.ingest_event({"t": "panel", "action": "update", "id": "p1", "items": [{"id": "s2", "title": "Two"}]})
    assert hub.panel is not None and hub.panel["items"][0]["id"] == "s2"

    hub.ingest_event({"t": "panel", "action": "close", "id": "p1"})
    assert hub.panel is None


def test_hud_hub_voice_producer_eof_resets_voice_idle(tmp_path: Path) -> None:
    async def _run() -> None:
        hub = HudHub()
        sock = tmp_path / "hud.sock"
        srv = await asyncio.start_unix_server(hub.handle_client, path=str(sock))
        try:
            _r, w = await asyncio.open_unix_connection(str(sock))
            w.write(b'{"cmd":"hello","role":"voice"}\n')
            w.write(b'{"t":"state","session":"STANDBY","voice":"SPEAKING","phase":"speaking"}\n')
            await w.drain()
            await asyncio.sleep(0.03)
            assert hub.state["voice"] == "SPEAKING"
            w.close()
            await w.wait_closed()
            await asyncio.sleep(0.03)
            assert hub.state["voice"] == "IDLE" and hub.state["phase"] == "idle"
        finally:
            await hub.close_all()
            srv.close()
            await srv.wait_closed()

    asyncio.run(_run())


def test_hud_event_writer_coalesces_deltas_and_preserves_order(tmp_path: Path) -> None:
    from voice_panel_client import HudEventWriter

    async def _run() -> None:
        hub = HudHub()
        sock = tmp_path / "hud.sock"
        srv = await asyncio.start_unix_server(hub.handle_client, path=str(sock))
        writer = HudEventWriter(sock_path=sock, flush_interval=0.02)
        try:
            writer.start()
            writer.emit({"t": "state", "session": "STANDBY", "voice": "PROCESSING", "phase": "thinking", "text": "start"})
            for i in range(10):
                writer.emit({"t": "state", "voice": "PROCESSING", "phase": "thinking", "text": f"d{i}"}, coalesce=True)
                writer.emit({"t": "rms", "level": i / 10.0, "source": "tts"})
            await asyncio.sleep(0.1)
            assert hub.state["voice"] == "PROCESSING"
            assert hub.state["text"] == "d9"
            writer.emit({"t": "state", "voice": "SPEAKING", "phase": "speaking", "text": "Final sentence."})
            await asyncio.sleep(0.1)
            assert hub.state["voice"] == "SPEAKING"
            assert hub.state["text"] == "Final sentence."
        finally:
            await writer.stop()
            await hub.close_all()
            srv.close()
            await srv.wait_closed()

    asyncio.run(_run())
