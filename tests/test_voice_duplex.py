"""Unit and integration tests for full-duplex voice barge-in, fade-out, and heard-text tracking."""

from __future__ import annotations

import asyncio
import struct
from collections.abc import AsyncIterator
from typing import Any

from voice_bridge import VoiceBridge
from voice_duplex import (
    BargeInMonitor,
    BargeInPolicy,
    classify_barge_in_transcript,
    estimate_heard_text,
    fade_out_pcm,
    is_cancel_only_phrase,
    last_pcm_sample,
)


def test_classify_barge_in_transcript() -> None:
    assert classify_barge_in_transcript("") == "ignore"
    assert classify_barge_in_transcript("  ... ") == "ignore"
    assert classify_barge_in_transcript("yeah") == "backchannel"
    assert classify_barge_in_transcript("mm-hmm, okay right") == "backchannel"
    assert classify_barge_in_transcript("stop") == "interrupt"
    assert classify_barge_in_transcript("wait a second") == "interrupt"
    assert classify_barge_in_transcript("check workspace three") == "interrupt"
    assert is_cancel_only_phrase("stop") is True
    assert is_cancel_only_phrase("hold on please") is True
    assert is_cancel_only_phrase("wait check chrome") is False


def test_fade_out_pcm_linear_ramp_to_zero() -> None:
    assert last_pcm_sample(b"") == 0
    chunk = struct.pack("<2h", 100, 12000)
    assert last_pcm_sample(chunk) == 12000
    ramp = fade_out_pcm(12000, duration_ms=15, sample_rate=24000)
    assert len(ramp) == 360 * 2
    vals = struct.unpack("<360h", ramp)
    assert vals[0] < 12000 and vals[0] > 11900
    assert vals[-1] == 0
    assert all(vals[i] >= vals[i + 1] for i in range(len(vals) - 1))


def test_estimate_heard_text_accounts_for_sink_latency() -> None:
    # 0.06s latency = 2880 bytes at 24kHz s16le mono
    assert estimate_heard_text(["First sentence."], "Second sentence here now.", 1000) == "First sentence."
    # 2880 + 16000 bytes -> ~5 chars into "Second sentence here now." -> snaps cleanly to word
    heard = estimate_heard_text(["First."], "Second sentence here now.", 2880 + 22000)
    assert heard.startswith("First. Second")
    assert "now." not in heard
    full = estimate_heard_text(
        ["First."], "Done.", 48000, total_sentence_bytes=20000
    )
    assert full == "First. Done."


def test_barge_in_policy_and_monitor_speaker_vs_headset() -> None:
    spk = BargeInPolicy(headset=False)
    hs = BargeInPolicy(headset=True)
    # Faint residual echo fails speaker gate but passes headset threshold.
    assert spk.is_speaking_frame_speech(vad_prob=0.60, mic_rms=0.05, tts_rms=0.20) is False
    assert hs.is_speaking_frame_speech(vad_prob=0.60, mic_rms=0.05, tts_rms=0.20) is True

    mon = BargeInMonitor(policy=BargeInPolicy(headset=True), chunk_ms=16.0)
    silent_chunk = b"\x00" * 512
    actions = []
    for _ in range(12):  # 192ms >= 180ms duck_ms
        act, _pcm = mon.feed_chunk(silent_chunk, mode="speaking", vad_prob=0.80, mic_rms=0.10, tts_rms=0.05)
        if act:
            actions.append(act)
    assert actions == ["duck"]
    pcm_out = None
    for _ in range(20):  # push past 420ms confirm_ms
        act, pcm = mon.feed_chunk(silent_chunk, mode="speaking", vad_prob=0.80, mic_rms=0.10, tts_rms=0.05)
        if act == "confirm":
            pcm_out = pcm
            break
    assert pcm_out is not None and len(pcm_out) > 0


class _SlowBackend:
    name = "fake"

    def __init__(self, responses: dict[str, list[str]]) -> None:
        self._responses = responses
        self.calls: list[str] = []
        self.interrupted = 0

    def probe(self) -> tuple[bool, str]:
        return True, "fake"

    async def start(self) -> None:
        return None

    async def send_user(self, text: str, *, turn_id: int) -> AsyncIterator[str]:
        del turn_id
        self.calls.append(text)
        for chunk in self._responses.get(text, ["Default reply sentence."]):
            await asyncio.sleep(0.05)
            yield chunk

    async def interrupt(self) -> None:
        self.interrupted += 1

    async def close(self) -> None:
        return None


class _DuplexSpeaker:
    def __init__(self) -> None:
        self.spoken: list[str] = []
        self.duck_events: list[bool] = []
        self.aborted = 0
        self.bytes_written = 0
        self.current_raw_rms = 0.0

    def reset_turn_counters(self) -> None:
        self.bytes_written = 0
        self.current_raw_rms = 0.0

    async def set_ducked(self, ducked: bool) -> bool:
        self.duck_events.append(ducked)
        return True

    async def speak_sentence(self, text: str, *, on_first_chunk: Any = None, on_rms: Any = None) -> int:
        del on_rms
        if on_first_chunk is not None:
            on_first_chunk()
        self.spoken.append(text)
        self.current_raw_rms = 0.1
        self.bytes_written += 32000
        await asyncio.sleep(0.15)
        self.current_raw_rms = 0.0
        return 32000

    async def finish(self) -> None:
        return None

    async def abort(self) -> None:
        self.aborted += 1


def test_bridge_backchannel_ducks_and_resumes_without_canceling() -> None:
    async def _run() -> None:
        async def _transcribe(_wav: object) -> tuple[int, str, str]:
            return 0, "yeah okay", ""

        async def _noop() -> bool:
            return True

        backend = _SlowBackend({"hi": ["First long sentence spoken here.", "Second sentence continues."]})
        speaker = _DuplexSpeaker()
        bridge = VoiceBridge(
            backend=backend, speaker=speaker, transcribe_fn=_transcribe, wake_fn=_noop, touch_fn=_noop
        )
        bridge.state = "SPEAKING"
        bridge.turn_id = 1
        bridge._completed_sentences = ["First long sentence spoken here."]
        bridge._duck_event.clear()
        await bridge._confirm_barge_in(b"\x00" * 1024, 1, from_speaking=True)
        assert backend.interrupted == 0
        assert speaker.aborted == 0
        assert bridge._duck_event.is_set()
        assert speaker.duck_events == [False]
        assert bridge.turn_id == 1

    asyncio.run(_run())


def test_bridge_barge_in_cancels_logs_heard_and_sends_new_prompt() -> None:
    async def _run() -> None:
        async def _transcribe(_wav: object) -> tuple[int, str, str]:
            return 0, "Wait check workspace three", ""

        async def _noop() -> bool:
            return True

        backend = _SlowBackend({"Wait check workspace three": ["Checking workspace three right now."]})
        speaker = _DuplexSpeaker()
        bridge = VoiceBridge(
            backend=backend, speaker=speaker, transcribe_fn=_transcribe, wake_fn=_noop, touch_fn=_noop
        )
        bridge.state = "SPEAKING"
        bridge.turn_id = 3
        bridge._completed_sentences = ["First sentence heard."]
        bridge._current_sentence = "Second sentence cut halfway through."
        bridge._sentence_start_bytes = 0
        speaker.bytes_written = 2880 + 20000
        bridge._duck_snapshot = (["First sentence heard."], "Second sentence cut halfway through.", 22880)

        await bridge._confirm_barge_in(b"\x00" * 2048, 3, from_speaking=True)
        await asyncio.sleep(0.35)
        assert bridge._interrupted_heard[3].startswith("First sentence heard. Second")
        assert "through." not in bridge._interrupted_heard[3]
        assert speaker.aborted >= 1
        assert backend.interrupted == 1
        assert backend.calls == ["Wait check workspace three"]
        assert bridge.turn_id == 4

    asyncio.run(_run())


def test_bridge_cancel_only_barge_in_returns_to_listening() -> None:
    async def _run() -> None:
        async def _transcribe(_wav: object) -> tuple[int, str, str]:
            return 0, "hold on", ""

        async def _noop() -> bool:
            return True

        backend = _SlowBackend({})
        speaker = _DuplexSpeaker()
        bridge = VoiceBridge(
            backend=backend, speaker=speaker, transcribe_fn=_transcribe, wake_fn=_noop, touch_fn=_noop
        )
        bridge.state = "SPEAKING"
        bridge.turn_id = 2
        await bridge._confirm_barge_in(b"\x00" * 1024, 2, from_speaking=True)
        assert speaker.aborted == 1
        assert backend.calls == []
        assert bridge.state == "LISTENING"
        assert bridge.turn_id == 3

    asyncio.run(_run())


def test_tts_skips_emoji_and_punctuation_only_chunks() -> None:
    from voice_tts import (
        SentenceChunker,
        is_speakable_text,
        stream_pcm_http,
        strip_markdown_for_tts,
    )

    assert strip_markdown_for_tts("👍") == ""
    assert is_speakable_text("—") is False
    assert is_speakable_text("...") is False
    assert is_speakable_text("Hi 👍") is True
    assert strip_markdown_for_tts("Done 👍") == "Done"

    c = SentenceChunker()
    assert c.feed("👍") + c.flush() == []

    async def _run() -> None:
        async def _noop_chunk(_b: bytes) -> None:
            raise AssertionError("should not be called")

        assert await stream_pcm_http("👍", _noop_chunk, host="127.0.0.1", port=1) == 0

    asyncio.run(_run())


def test_tts_http_400_is_nonfatal_and_error_recovery_keeps_mic_open() -> None:
    from voice_tts import stream_pcm_http

    async def _run() -> None:
        async def _handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            await reader.readuntil(b"\r\n\r\n")
            body = b'{"error":{"message":"nothing to synthesize"}}'
            writer.write(
                f"HTTP/1.1 400 Bad Request\r\nContent-Length: {len(body)}\r\n\r\n".encode() + body
            )
            await writer.drain()
            writer.close()
            await writer.wait_closed()

        srv = await asyncio.start_server(_handler, "127.0.0.1", 0)
        port = srv.sockets[0].getsockname()[1]

        async def _noop_chunk(_b: bytes) -> None:
            return None

        try:
            assert await stream_pcm_http("Hello", _noop_chunk, host="127.0.0.1", port=port) == 0
        finally:
            srv.close()
            await srv.wait_closed()

        # Verify transient error keeps mic open and returns to LISTENING instead of killing session.
        async def _noop() -> bool:
            return True

        bridge = VoiceBridge(
            backend=_SlowBackend({}),
            speaker=_DuplexSpeaker(),
            transcribe_fn=lambda _w: asyncio.sleep(0, result=(0, "", "")),
            wake_fn=_noop,
            touch_fn=_noop,
        )
        bridge._mic_open = True
        bridge.turn_id = 7
        await bridge._recover_from_error(7, "transient failure")
        assert bridge.state == "LISTENING"
        assert bridge._mic_open is True

    asyncio.run(_run())
