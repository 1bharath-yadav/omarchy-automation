"""Silero VAD v5 ONNX wrapper (CPU, single-thread) with dual-threshold hysteresis and adaptive RMS gating."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

from oa_config import cfg_float, cfg_str, load_config
from voice_vad import SpeechEndpointDetector, pcm_raw_rms

SAMPLE_RATE = 16000
HOP_SAMPLES = 512  # 32 ms @ 16 kHz mono s16le (native Silero v5 hop size)
HOP_BYTES = HOP_SAMPLES * 2
HOP_MS = (HOP_SAMPLES * 1000) / float(SAMPLE_RATE)
CONTEXT_SAMPLES = 64  # Official Silero v5 streaming carry context
PREROLL_HOPS = 10  # 320 ms pre-roll ring buffer so initial syllables are never clipped


def default_silero_vad_path() -> Path:
    data = os.environ.get("XDG_DATA_HOME")
    base = Path(data) if data else (Path.home() / ".local" / "share")
    return base / "omarchy-automation" / "models" / "silero_vad" / "silero_vad.onnx"


class SileroVadEngine:
    """Thin CPU-only onnxruntime wrapper around silero_vad.onnx (v5 streaming API)."""

    def __init__(self, model_path: Path | None = None, *, hop_size: int = HOP_SAMPLES, threshold: float = 0.5) -> None:
        path = model_path or default_silero_vad_path()
        if not path.is_file():
            raise FileNotFoundError(f"silero_vad.onnx missing at {path}")
        import numpy as np
        import onnxruntime as ort

        self._np = np
        self.hop_size = hop_size
        self.threshold = threshold
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = 1
        opts.inter_op_num_threads = 1
        self._sess = ort.InferenceSession(str(path), opts, providers=["CPUExecutionProvider"])
        self._sr = np.array(SAMPLE_RATE, dtype=np.int64)
        self.reset_state()

    def reset_state(self) -> None:
        np = self._np
        self._state = np.zeros((2, 1, 128), dtype=np.float32)
        self._ctx = np.zeros((1, CONTEXT_SAMPLES), dtype=np.float32)

    def process_bytes(self, chunk: bytes) -> tuple[float, int]:
        expected = self.hop_size * 2
        if len(chunk) != expected:
            raise ValueError(f"expected {expected} PCM bytes for hop_size={self.hop_size}, got {len(chunk)}")
        np = self._np
        samples = (np.frombuffer(chunk, dtype=np.int16).astype(np.float32) / 32768.0).reshape(1, self.hop_size)
        inp = np.concatenate([self._ctx, samples], axis=1)
        out, self._state = self._sess.run(None, {"input": inp, "state": self._state, "sr": self._sr})
        self._ctx = inp[:, -CONTEXT_SAMPLES:]
        prob = float(out[0, 0])
        return prob, int(prob >= self.threshold)

    def close(self) -> None:
        self._sess = None


class SileroVadEndpointDetector:
    """Dual-threshold probability hysteresis detector backed by Silero VAD v5 (32 ms hops)."""

    chunk_bytes = HOP_BYTES
    preroll_chunks = PREROLL_HOPS

    def __init__(
        self,
        *,
        engine: Any | None = None,
        model_path: Path | None = None,
        start_prob: float | None = None,
        end_prob: float | None = None,
        warmup_frames: int = 3,
        min_speech_ms: float = 224.0,
        endpoint_silence_ms: float = 750.0,
        min_utterance_ms: float = 352.0,
        max_utterance_ms: float = 45_000.0,
        max_initial_silence_ms: float | None = 12_000.0,
        min_rms_floor: float = 0.012,
        snr_mult: float = 1.8,
        chunk_ms: float = HOP_MS,
    ) -> None:
        self._engine = engine if engine is not None else SileroVadEngine(model_path=model_path)
        cfg = load_config() if (start_prob is None or end_prob is None) else {}
        self.start_prob = start_prob if start_prob is not None else cfg_float(cfg, "voice", "vad_start_prob", 0.62, env="OA_VAD_START_PROB")
        self.end_prob = end_prob if end_prob is not None else cfg_float(cfg, "voice", "vad_end_prob", 0.35, env="OA_VAD_END_PROB")
        self.warmup_frames = warmup_frames
        self.min_speech_ms = min_speech_ms
        self.endpoint_silence_ms = endpoint_silence_ms
        self.min_utterance_ms = min_utterance_ms
        self.max_utterance_ms = max_utterance_ms
        self.max_initial_silence_ms = max_initial_silence_ms
        self.min_rms_floor = min_rms_floor
        self.snr_mult = snr_mult
        self.chunk_ms = chunk_ms
        self.last_prob = 0.0
        self._noise_floor = 0.003
        self.reset()

    def reset(self, *, max_initial_silence_ms: float | None = None) -> None:
        if max_initial_silence_ms is not None:
            self.max_initial_silence_ms = max_initial_silence_ms
        reset_eng = getattr(self._engine, "reset_state", None)
        if callable(reset_eng):
            reset_eng()
        self.speaking = False
        self.speech_confirmed = False
        self._frames_seen = 0
        self._speech_accum_ms = 0.0
        self.utterance_ms = 0.0
        self.silence_ms = 0.0
        self.initial_silence_ms = 0.0
        self.timed_out = False
        self.discarded_blip = False
        self.last_prob = 0.0
        self._noise_floor = 0.003

    def feed_prob(self, prob: float, *, raw_rms: float | None = None) -> tuple[bool, bool]:
        """Feed one hop's speech probability [0, 1] (and optional raw RMS); return (is_speaking, should_endpoint)."""
        self.last_prob = prob
        self.discarded_blip = False
        self._frames_seen += 1
        if self._frames_seen <= self.warmup_frames:
            if raw_rms is not None and raw_rms < 0.02:
                self._noise_floor = min(0.015, max(0.001, 0.85 * self._noise_floor + 0.15 * raw_rms))
            return False, False

        # Adaptive ambient RMS floor capped so steady room noise never deafens soft speech.
        start_rms_ok = True
        hold_rms_ok = True
        if raw_rms is not None:
            start_gate = max(self.min_rms_floor, min(0.018, self._noise_floor * self.snr_mult))
            hold_gate = max(self.min_rms_floor * 0.6, min(0.012, self._noise_floor * 1.2))
            start_rms_ok = raw_rms >= start_gate
            hold_rms_ok = raw_rms >= hold_gate
            if not self.speaking and prob < self.end_prob:
                self._noise_floor = min(0.015, max(0.001, 0.96 * self._noise_floor + 0.04 * raw_rms))

        if not self.speaking:
            if prob >= self.start_prob and start_rms_ok:
                self._speech_accum_ms += self.chunk_ms
                if self._speech_accum_ms >= self.min_speech_ms:
                    self.speaking = True
                    self.speech_confirmed = True
                    self.utterance_ms = self._speech_accum_ms
                    self.silence_ms = 0.0
            else:
                self._speech_accum_ms = max(0.0, self._speech_accum_ms - self.chunk_ms * 0.5)
                if self.max_initial_silence_ms is not None:
                    self.initial_silence_ms += self.chunk_ms
                    if self.initial_silence_ms >= self.max_initial_silence_ms:
                        self.timed_out = True
            return self.speaking, False

        self.utterance_ms += self.chunk_ms
        if self.utterance_ms >= self.max_utterance_ms:
            self.speaking = False
            return False, True

        if prob >= self.end_prob and hold_rms_ok:
            self.silence_ms = 0.0
            return True, False

        self.silence_ms += self.chunk_ms
        if self.silence_ms >= self.endpoint_silence_ms:
            self.speaking = False
            if self.utterance_ms - self.silence_ms < self.min_utterance_ms:
                self.discarded_blip = True
                self.speech_confirmed = False
                self._speech_accum_ms = 0.0
                self.utterance_ms = 0.0
                self.silence_ms = 0.0
                return False, False
            return False, True
        return True, False

    def feed_pcm(self, chunk: bytes) -> tuple[bool, bool, float]:
        """Run Silero VAD on one 32 ms PCM chunk; return (is_speaking, should_endpoint, raw_rms)."""
        prob, _flag = self._engine.process_bytes(chunk)
        raw = pcm_raw_rms(chunk)
        is_spk, should_end = self.feed_prob(prob, raw_rms=raw)
        return is_spk, should_end, (raw if is_spk else 0.0)


def load_default_detector(
    *,
    max_initial_silence_ms: float | None = 12_000.0,
    model_path: Path | None = None,
) -> SileroVadEndpointDetector | SpeechEndpointDetector:
    """Use Silero VAD v5 ONNX when available (OA_VOICE_VAD != 'rms'), else fall back to adaptive RMS."""
    mode = cfg_str(load_config(), "voice", "vad", "auto", env="OA_VOICE_VAD").lower()
    if mode != "rms":
        try:
            det = SileroVadEndpointDetector(model_path=model_path, max_initial_silence_ms=max_initial_silence_ms)
            print("[oa-voice] VAD backend: Silero v5 ONNX (32 ms hops)", file=sys.stderr, flush=True)
            return det
        except (ImportError, FileNotFoundError, OSError, RuntimeError) as exc:
            print(f"[oa-voice] Silero VAD unavailable ({exc}); falling back to RMS", file=sys.stderr, flush=True)
    return SpeechEndpointDetector(max_initial_silence_ms=max_initial_silence_ms)
