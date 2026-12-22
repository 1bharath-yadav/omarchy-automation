"""Tests for scripts/voice_vad_ten.py (real libten_vad.so smoke, hysteresis, fallback)."""

from __future__ import annotations

from pathlib import Path

import pytest
from voice_vad import SpeechEndpointDetector
from voice_vad_ten import (
    HOP_BYTES,
    TenVadEndpointDetector,
    TenVadEngine,
    default_ten_vad_path,
    load_default_detector,
)


def test_ten_vad_warmup_hysteresis_blip_and_endpoint() -> None:
    class _FakeEngine:
        def process_bytes(self, _chunk: bytes) -> tuple[float, int]:
            return 0.0, 0

    det = TenVadEndpointDetector(
        engine=_FakeEngine(),
        warmup_frames=4,
        start_prob=0.65,
        end_prob=0.48,
        min_speech_ms=144.0,
        endpoint_silence_ms=320.0,
        min_utterance_ms=288.0,
    )
    # Warm-up frames ignored even with prob=1.0.
    for _ in range(4):
        assert det.feed_prob(1.0) == (False, False)

    # 30 frames of speech (480 ms) -> enters speaking cleanly.
    states = [det.feed_prob(0.85) for _ in range(30)]
    assert states[-1] == (True, False)

    # Brief dip to 0.50 (above end_prob=0.48, below start_prob=0.65) stays speaking.
    for _ in range(10):
        assert det.feed_prob(0.50) == (True, False)

    # Trailing silence >= 320 ms (20 frames) endpoints cleanly.
    fired = [det.feed_prob(0.20) for _ in range(22)]
    assert any(e for _s, e in fired)


def test_ten_vad_discards_short_blip_and_times_out_on_silence() -> None:
    class _FakeEngine:
        def process_bytes(self, _chunk: bytes) -> tuple[float, int]:
            return 0.0, 0

    det = TenVadEndpointDetector(
        engine=_FakeEngine(),
        warmup_frames=0,
        min_speech_ms=144.0,
        endpoint_silence_ms=160.0,
        min_utterance_ms=288.0,
    )
    # 9 frames = 144 ms -> enters speaking, then immediate silence -> discarded blip.
    for _ in range(9):
        det.feed_prob(0.9)
    assert det.speaking is True
    for _ in range(12):
        _s, end = det.feed_prob(0.1)
        assert end is False

    det.reset(max_initial_silence_ms=160.0)
    for _ in range(10):
        det.feed_prob(0.2)
    assert det.timed_out is True


def test_load_default_detector_falls_back_to_rms(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("OA_VOICE_VAD", "auto")
    det = load_default_detector(lib_path=tmp_path / "missing.so")
    assert isinstance(det, SpeechEndpointDetector)

    monkeypatch.setenv("OA_VOICE_VAD", "rms")
    det2 = load_default_detector()
    assert isinstance(det2, SpeechEndpointDetector)


@pytest.mark.skipif(not default_ten_vad_path().is_file(), reason="libten_vad.so not installed")
def test_ten_vad_real_library_silence() -> None:
    eng = TenVadEngine()
    try:
        zeros = b"\x00" * HOP_BYTES
        probs = [eng.process_bytes(zeros)[0] for _ in range(20)]
        assert probs[-1] < 0.45
    finally:
        eng.close()
