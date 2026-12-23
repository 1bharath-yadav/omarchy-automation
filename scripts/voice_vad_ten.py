"""Pure stdlib ctypes TEN-VAD wrapper with dual-threshold probability hysteresis (zero numpy/ORT)."""

from __future__ import annotations

import contextlib
import ctypes
import os
import sys
from pathlib import Path
from typing import Any

from oa_config import cfg_float, cfg_str, load_config
from voice_vad import SpeechEndpointDetector, pcm_raw_rms

HOP_SAMPLES = 256  # 16 ms @ 16 kHz mono s16le (exact native TEN-VAD hop size)
HOP_BYTES = HOP_SAMPLES * 2
HOP_MS = (HOP_SAMPLES * 1000) / 16000.0
PREROLL_HOPS = 20  # 320 ms pre-roll ring buffer so initial syllables are never clipped


def default_ten_vad_path() -> Path:
    data = os.environ.get("XDG_DATA_HOME")
    base = Path(data) if data else (Path.home() / ".local" / "share")
    return base / "omarchy-automation" / "models" / "ten_vad" / "libten_vad.so"


class TenVadEngine:
    """Thin ctypes binding around libten_vad.so (ten_vad_create / process / destroy)."""

    def __init__(self, lib_path: Path | None = None, *, hop_size: int = HOP_SAMPLES, threshold: float = 0.5) -> None:
        path = lib_path or default_ten_vad_path()
        if not path.is_file():
            raise FileNotFoundError(f"libten_vad.so missing at {path}")
        self.hop_size = hop_size
        self._lib = ctypes.CDLL(str(path))
        self._lib.ten_vad_create.argtypes = [ctypes.POINTER(ctypes.c_void_p), ctypes.c_size_t, ctypes.c_float]
        self._lib.ten_vad_create.restype = ctypes.c_int
        self._lib.ten_vad_process.argtypes = [
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_size_t,
            ctypes.POINTER(ctypes.c_float),
            ctypes.POINTER(ctypes.c_int32),
        ]
        self._lib.ten_vad_process.restype = ctypes.c_int
        self._lib.ten_vad_destroy.argtypes = [ctypes.POINTER(ctypes.c_void_p)]
        self._lib.ten_vad_destroy.restype = ctypes.c_int

        self._handle = ctypes.c_void_p(0)
        rc = self._lib.ten_vad_create(ctypes.byref(self._handle), hop_size, ctypes.c_float(threshold))
        if rc != 0 or not self._handle.value:
            raise RuntimeError(f"ten_vad_create failed rc={rc}")
        self._prob = ctypes.c_float()
        self._flag = ctypes.c_int32()

    def process_bytes(self, chunk: bytes) -> tuple[float, int]:
        expected = self.hop_size * 2
        if len(chunk) != expected:
            raise ValueError(f"expected {expected} PCM bytes for hop_size={self.hop_size}, got {len(chunk)}")
        rc = self._lib.ten_vad_process(
            self._handle, chunk, self.hop_size, ctypes.byref(self._prob), ctypes.byref(self._flag)
        )
        if rc != 0:
            raise RuntimeError(f"ten_vad_process failed rc={rc}")
        return float(self._prob.value), int(self._flag.value)

    def close(self) -> None:
        if getattr(self, "_handle", None) and self._handle.value:
            self._lib.ten_vad_destroy(ctypes.byref(self._handle))
            self._handle = ctypes.c_void_p(0)

    def __del__(self) -> None:
        with contextlib.suppress(OSError, AttributeError, RuntimeError):
            self.close()


class TenVadEndpointDetector:
    """Dual-threshold probability hysteresis detector backed by TEN-VAD (16 ms hops)."""

    chunk_bytes = HOP_BYTES
    preroll_chunks = PREROLL_HOPS

    def __init__(
        self,
        *,
        engine: Any | None = None,
        lib_path: Path | None = None,
        start_prob: float | None = None,
        end_prob: float | None = None,
        warmup_frames: int = 6,
        min_speech_ms: float = 144.0,
        endpoint_silence_ms: float = 1000.0,
        min_utterance_ms: float = 288.0,
        max_utterance_ms: float = 45_000.0,
        max_initial_silence_ms: float | None = 12_000.0,
        chunk_ms: float = HOP_MS,
    ) -> None:
        self._engine = engine if engine is not None else TenVadEngine(lib_path=lib_path)
        cfg = load_config() if (start_prob is None or end_prob is None) else {}
        self.start_prob = start_prob if start_prob is not None else cfg_float(cfg, "voice", "vad_start_prob", 0.65, env="OA_VAD_START_PROB")
        self.end_prob = end_prob if end_prob is not None else cfg_float(cfg, "voice", "vad_end_prob", 0.48, env="OA_VAD_END_PROB")
        self.warmup_frames = warmup_frames
        self.min_speech_ms = min_speech_ms
        self.endpoint_silence_ms = endpoint_silence_ms
        self.min_utterance_ms = min_utterance_ms
        self.max_utterance_ms = max_utterance_ms
        self.max_initial_silence_ms = max_initial_silence_ms
        self.chunk_ms = chunk_ms
        self.last_prob = 0.0
        self.reset()

    def reset(self, *, max_initial_silence_ms: float | None = None) -> None:
        if max_initial_silence_ms is not None:
            self.max_initial_silence_ms = max_initial_silence_ms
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

    def feed_prob(self, prob: float) -> tuple[bool, bool]:
        """Feed one hop's speech probability [0, 1]; return (is_speaking, should_endpoint)."""
        self.last_prob = prob
        self.discarded_blip = False
        self._frames_seen += 1
        if self._frames_seen <= self.warmup_frames:
            return False, False

        if not self.speaking:
            if prob >= self.start_prob:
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

        if prob >= self.end_prob:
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
        """Run TEN-VAD on one 16 ms PCM chunk; return (is_speaking, should_endpoint, raw_rms)."""
        prob, _flag = self._engine.process_bytes(chunk)
        is_spk, should_end = self.feed_prob(prob)
        return is_spk, should_end, (pcm_raw_rms(chunk) if is_spk else 0.0)


def load_default_detector(
    *,
    max_initial_silence_ms: float | None = 12_000.0,
    lib_path: Path | None = None,
) -> TenVadEndpointDetector | SpeechEndpointDetector:
    """Use TEN-VAD when available (OA_VOICE_VAD != 'rms'), else fall back to adaptive RMS."""
    mode = cfg_str(load_config(), "voice", "vad", "auto", env="OA_VOICE_VAD").lower()
    if mode != "rms":
        try:
            det = TenVadEndpointDetector(lib_path=lib_path, max_initial_silence_ms=max_initial_silence_ms)
            print("[oa-voice] VAD backend: TEN-VAD (16 ms hops)", file=sys.stderr, flush=True)
            return det
        except (FileNotFoundError, OSError, RuntimeError) as exc:
            print(f"[oa-voice] TEN-VAD unavailable ({exc}); falling back to RMS", file=sys.stderr, flush=True)
    return SpeechEndpointDetector(max_initial_silence_ms=max_initial_silence_ms)
