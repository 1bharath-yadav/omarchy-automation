"""Tests for scripts/voice_vad_silero.py (real silero_vad.onnx smoke, hysteresis, RMS gate, fallback)."""

from __future__ import annotations

from pathlib import Path

import pytest
from voice_vad import SpeechEndpointDetector
from voice_vad_silero import (
    HOP_BYTES,
    SileroVadEndpointDetector,
    SileroVadEngine,
    default_silero_vad_path,
    load_default_detector,
)


class _FakeEngine:
    def __init__(self) -> None:
        self.resets = 0

    def reset_state(self) -> None:
        self.resets += 1

    def process_bytes(self, _chunk: bytes) -> tuple[float, int]:
        return 0.0, 0


def test_silero_warmup_hysteresis_and_endpoint() -> None:
    eng = _FakeEngine()
    det = SileroVadEndpointDetector(
        engine=eng,
        warmup_frames=3,
        start_prob=0.50,
        end_prob=0.35,
        min_speech_ms=128.0,
        endpoint_silence_ms=320.0,
        min_utterance_ms=288.0,
    )
    assert eng.resets == 1
    for _ in range(3):
        assert det.feed_prob(1.0) == (False, False)

    states = [det.feed_prob(0.90) for _ in range(15)]
    assert states[-1] == (True, False)

    # Brief dip above end_prob stays speaking.
    for _ in range(6):
        assert det.feed_prob(0.40) == (True, False)

    # Trailing silence >= 320 ms (10 x 32 ms hops) endpoints cleanly.
    fired = [det.feed_prob(0.10) for _ in range(12)]
    assert any(e for _s, e in fired)


def test_silero_discards_short_blip_and_times_out_on_silence() -> None:
    eng = _FakeEngine()
    det = SileroVadEndpointDetector(
        engine=eng,
        warmup_frames=0,
        min_speech_ms=128.0,
        endpoint_silence_ms=160.0,
        min_utterance_ms=288.0,
    )
    for _ in range(4):
        det.feed_prob(0.95)
    assert det.speaking is True
    for _ in range(6):
        _s, end = det.feed_prob(0.05)
        assert end is False

    det.reset(max_initial_silence_ms=160.0)
    assert eng.resets >= 2
    for _ in range(6):
        det.feed_prob(0.05)
    assert det.timed_out is True


def test_silero_adaptive_rms_gate_blocks_quiet_artifacts_and_passes_speech() -> None:
    det = SileroVadEndpointDetector(
        engine=_FakeEngine(),
        warmup_frames=0,
        start_prob=0.50,
        end_prob=0.35,
        min_speech_ms=64.0,
        endpoint_silence_ms=160.0,
        min_utterance_ms=128.0,
        min_rms_floor=0.005,
        snr_mult=1.8,
    )
    for _ in range(15):
        assert det.feed_prob(0.75, raw_rms=0.002) == (False, False)

    states = [det.feed_prob(0.85, raw_rms=0.030) for _ in range(6)]
    assert states[-1] == (True, False)

    fired = [det.feed_prob(0.42, raw_rms=0.001) for _ in range(7)]
    assert any(e for _s, e in fired)


def test_load_default_detector_falls_back_to_rms(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("OA_VOICE_VAD", "auto")
    det = load_default_detector(model_path=tmp_path / "missing.onnx")
    assert isinstance(det, SpeechEndpointDetector)

    monkeypatch.setenv("OA_VOICE_VAD", "rms")
    det2 = load_default_detector()
    assert isinstance(det2, SpeechEndpointDetector)


@pytest.mark.skipif(not default_silero_vad_path().is_file(), reason="silero_vad.onnx not installed")
def test_silero_real_model_silence() -> None:
    eng = SileroVadEngine()
    try:
        zeros = b"\x00" * HOP_BYTES
        probs = [eng.process_bytes(zeros)[0] for _ in range(12)]
        assert probs[-1] < 0.20
    finally:
        eng.close()
