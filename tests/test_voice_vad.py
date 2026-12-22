"""Tests for scripts/voice_vad.py (adaptive RMS, debounce, blip discard, WAV writer)."""

from __future__ import annotations

import array
import wave
from pathlib import Path

from voice_vad import CHUNK_MS, SpeechEndpointDetector, pcm_raw_rms, write_wav_file


def test_pcm_raw_rms_silence_tone_and_odd_bytes() -> None:
    assert pcm_raw_rms(b"") == 0.0
    assert pcm_raw_rms(b"\x00" * 1024) == 0.0
    tone = array.array("h", [16384, -16384] * 256).tobytes()
    assert 0.49 < pcm_raw_rms(tone) < 0.51
    assert 0.49 < pcm_raw_rms(tone + b"\xff") < 0.51


def test_write_wav_file_roundtrip(tmp_path: Path) -> None:
    pcm = array.array("h", [100, -100] * 160).tobytes()
    wav_path = write_wav_file(pcm, tmp_path / "utt.wav")
    with wave.open(str(wav_path), "rb") as wf:
        assert wf.getnchannels() == 1
        assert wf.getsampwidth() == 2
        assert wf.getframerate() == 16000
        assert wf.readframes(320) == pcm


def test_ambient_noise_never_triggers_speaking_or_endpoint() -> None:
    vad = SpeechEndpointDetector(max_initial_silence_ms=None)
    for _ in range(100):
        spk, end = vad.feed_rms(0.004)
        assert not spk
        assert not end


def test_short_click_and_sub_300ms_blip_are_discarded() -> None:
    vad = SpeechEndpointDetector(min_speech_ms=150.0, endpoint_silence_ms=1000.0, min_utterance_ms=300.0)
    # 2 chunks (64ms) click -> never starts speaking.
    for _ in range(2):
        assert vad.feed_rms(0.15) == (False, False)

    # Exactly 160ms of speech (5 chunks) followed by silence -> discarded blip, never endpoints.
    vad.reset()
    for _ in range(5):
        vad.feed_rms(0.12)
    assert vad.speaking is True
    for _ in range(40):
        _s, end = vad.feed_rms(0.003)
        assert end is False


def test_speech_pause_resets_and_trailing_silence_auto_submits_once() -> None:
    vad = SpeechEndpointDetector(min_speech_ms=150.0, endpoint_silence_ms=1000.0, min_utterance_ms=300.0)
    # 20 chunks = 640 ms of speech.
    states = [vad.feed_rms(0.08) for _ in range(20)]
    assert states[-1] == (True, False)

    # Mid-sentence 480 ms pause must NOT endpoint.
    for _ in range(15):
        assert vad.feed_rms(0.003) == (True, False)

    # Resume speaking -> resets silence timer.
    assert vad.feed_rms(0.06) == (True, False)

    # Trailing silence >= 1000 ms endpoints cleanly.
    fired = [vad.feed_rms(0.003) for _ in range(int(1000.0 / CHUNK_MS) + 4)]
    assert any(e for _s, e in fired)


def test_max_initial_silence_timeout_only_before_speech() -> None:
    vad = SpeechEndpointDetector(max_initial_silence_ms=320.0)
    for _ in range(9):
        vad.feed_rms(0.003)
        assert not vad.timed_out
    vad.feed_rms(0.003)
    assert vad.timed_out is True

    vad2 = SpeechEndpointDetector(min_speech_ms=150.0, max_initial_silence_ms=320.0)
    for _ in range(6):
        vad2.feed_rms(0.08)
    for _ in range(15):
        vad2.feed_rms(0.003)
    assert vad2.timed_out is False
