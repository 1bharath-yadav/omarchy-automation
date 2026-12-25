"""Zero-dependency adaptive hysteresis VAD + single-stream PipeWire capture for oa-voice."""

from __future__ import annotations

import array
import asyncio
import collections
import json
import math
import sys
import wave
from collections.abc import Callable
from pathlib import Path
from typing import Any

SAMPLE_RATE = 16000
CHUNK_SAMPLES = 512  # 32 ms @ 16 kHz mono s16le (exact even byte count: 1024 B)
CHUNK_BYTES = CHUNK_SAMPLES * 2
CHUNK_MS = (CHUNK_SAMPLES * 1000) / SAMPLE_RATE
PREROLL_CHUNKS = 10  # ~320 ms pre-roll ring buffer so initial syllables are never clipped


def pcm_raw_rms(chunk: bytes) -> float:
    """Compute unscaled [0.0, 1.0] RMS from little-endian s16le mono PCM."""
    usable = len(chunk) - (len(chunk) % 2)
    if usable < 2:
        return 0.0
    samples = array.array("h")
    samples.frombytes(chunk[:usable])
    if not samples:
        return 0.0
    mean_sq = sum(s * s for s in samples) / len(samples)
    return math.sqrt(mean_sq) / 32768.0


def scaled_rms_level(raw_rms: float) -> float:
    """Map raw RMS [0.0, 1.0] to UI display level [0.0, 1.0]."""
    return min(1.0, round(raw_rms * 3.2, 3))


def write_wav_file(pcm: bytes, path: Path, *, sample_rate: int = SAMPLE_RATE) -> Path:
    """Write raw s16le mono PCM bytes to a WAV file (typically in /dev/shm)."""
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm)
    return path


async def run_hex_transcribe(wav_path: Path, timeout: float = 20.0, *, language: str | None = None) -> tuple[int, str, str]:
    """Headless transcription using Hex's warm model (use stt_language='auto' or '' to omit --language)."""
    if language is None:
        from oa_config import cfg_str, load_config

        language = cfg_str(load_config(), "voice", "stt_language", "auto", env="OA_STT_LANGUAGE").strip()
    cmd = ["hex", "transcribe"]
    if language and language.lower() != "auto":
        cmd.extend(["--language", language])
    cmd.append(str(wav_path))
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    out, err = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    return (
        proc.returncode or 0,
        out.decode("utf-8", errors="replace").strip(),
        err.decode("utf-8", errors="replace").strip(),
    )


class SpeechEndpointDetector:
    """Adaptive noise-floor + dual-threshold hysteresis detector for utterance endpointing."""

    chunk_bytes = CHUNK_BYTES
    preroll_chunks = PREROLL_CHUNKS

    def __init__(
        self,
        *,
        noise_floor: float = 0.005,
        min_start_rms: float = 0.022,
        min_end_rms: float = 0.012,
        start_mult: float = 4.5,
        end_mult: float = 2.6,
        min_speech_ms: float = 150.0,
        endpoint_silence_ms: float = 1000.0,
        min_utterance_ms: float = 300.0,
        max_utterance_ms: float = 45_000.0,
        max_initial_silence_ms: float | None = 12_000.0,
        chunk_ms: float = CHUNK_MS,
    ) -> None:
        self.noise_floor = noise_floor
        self.min_start_rms = min_start_rms
        self.min_end_rms = min_end_rms
        self.start_mult = start_mult
        self.end_mult = end_mult
        self.min_speech_ms = min_speech_ms
        self.endpoint_silence_ms = endpoint_silence_ms
        self.min_utterance_ms = min_utterance_ms
        self.max_utterance_ms = max_utterance_ms
        self.max_initial_silence_ms = max_initial_silence_ms
        self.chunk_ms = chunk_ms
        self.reset()

    def reset(self, *, max_initial_silence_ms: float | None = None) -> None:
        if max_initial_silence_ms is not None:
            self.max_initial_silence_ms = max_initial_silence_ms
        self.speaking = False
        self.speech_confirmed = False
        self._speech_accum_ms = 0.0
        self.utterance_ms = 0.0
        self.silence_ms = 0.0
        self.initial_silence_ms = 0.0
        self.timed_out = False
        self.discarded_blip = False

    @property
    def start_threshold(self) -> float:
        return max(self.min_start_rms, self.noise_floor * self.start_mult)

    @property
    def end_threshold(self) -> float:
        return max(self.min_end_rms, self.noise_floor * self.end_mult)

    def feed_rms(self, raw_rms: float) -> tuple[bool, bool]:
        """Feed one chunk's raw RMS; return (is_speaking, should_endpoint)."""
        self.discarded_blip = False
        start_th = self.start_threshold
        end_th = self.end_threshold

        # Slowly track steady ambient/fan noise while silent (never track active speech).
        if not self.speaking and raw_rms < start_th * 0.9:
            alpha = 0.04 if raw_rms > self.noise_floor else 0.12
            self.noise_floor = min(0.03, max(0.002, (1.0 - alpha) * self.noise_floor + alpha * raw_rms))

        if not self.speaking:
            if raw_rms >= start_th:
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

        if raw_rms >= end_th:
            self.silence_ms = 0.0
            return True, False

        self.silence_ms += self.chunk_ms
        if self.silence_ms >= self.endpoint_silence_ms:
            self.speaking = False
            if self.utterance_ms - self.silence_ms < self.min_utterance_ms:
                # Too short (cough/keystroke blip) -> discard and stay in LISTENING.
                self.discarded_blip = True
                self.speech_confirmed = False
                self._speech_accum_ms = 0.0
                self.utterance_ms = 0.0
                self.silence_ms = 0.0
                return False, False
            return False, True
        return True, False

    def feed_pcm(self, chunk: bytes) -> tuple[bool, bool, float]:
        raw = pcm_raw_rms(chunk)
        is_spk, should_end = self.feed_rms(raw)
        return is_spk, should_end, raw


async def run_persistent_mic_vad(
    *,
    is_open: Callable[[], bool],
    is_capturing: Callable[[], bool],
    detector: Any,
    on_speech_start: Callable[[], None],
    on_rms: Callable[[float], None],
    on_utterance: Callable[[bytes], None],
    on_no_speech: Callable[[], None],
    on_speech_cancel: Callable[[], None] | None = None,
    on_duplex_chunk: Callable[[bytes], bool] | None = None,
    target_source: str | None = None,
    terminate_fn: Callable[..., object] | None = None,
    proc_holder: Callable[[asyncio.subprocess.Process | None], None] | None = None,
) -> None:
    """Keep one PipeWire `pw-record --raw` stream open across turns; drop frames when not capturing."""
    chunk_bytes = int(getattr(detector, "chunk_bytes", CHUNK_BYTES))
    preroll_max = int(getattr(detector, "preroll_chunks", PREROLL_CHUNKS))
    proc: asyncio.subprocess.Process | None = None
    preroll: collections.deque[bytes] = collections.deque(maxlen=preroll_max)
    utterance_buf: list[bytes] = []
    was_speaking = False
    was_capturing = False
    last_emit = 0.0
    cmd = [
        "pw-record",
        "--raw",
        "--rate", str(SAMPLE_RATE),
        "--channels", "1",
        "--format", "s16",
        "--latency", "16ms",
    ]
    props: dict[str, Any] = {
        "node.name": "oa-voice-mic",
        "node.dont-reconnect": True,
        "state.restore-props": False,
    }
    if target_source:
        props["target.object"] = target_source
        cmd.extend(["--target", target_source])
    cmd.extend(["-P", json.dumps(props), "-"])
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        if proc_holder is not None:
            proc_holder(proc)
        if target_source:
            asyncio.create_task(_verify_mic_link(target_source))
        assert proc.stdout is not None
        loop = asyncio.get_running_loop()
        while is_open():
            chunk = await proc.stdout.readexactly(chunk_bytes)
            if on_duplex_chunk is not None and on_duplex_chunk(chunk):
                if was_capturing:
                    preroll.clear()
                    utterance_buf.clear()
                    was_speaking = False
                was_capturing = False
                continue
            capturing = is_capturing()
            if not capturing:
                if was_capturing:
                    preroll.clear()
                    utterance_buf.clear()
                    was_speaking = False
                was_capturing = False
                continue
            was_capturing = True

            is_spk, should_end, raw = detector.feed_pcm(chunk)
            now = loop.time()

            if is_spk and not was_speaking:
                utterance_buf = list(preroll)
                utterance_buf.append(chunk)
                on_speech_start()
                on_rms(scaled_rms_level(raw))
                last_emit = now
            elif is_spk:
                utterance_buf.append(chunk)
                if now - last_emit >= 0.05:
                    on_rms(scaled_rms_level(raw))
                    last_emit = now
            elif detector.discarded_blip:
                utterance_buf.clear()
                preroll.clear()
                on_rms(0.0)
                if on_speech_cancel is not None:
                    on_speech_cancel()
            elif was_speaking and not is_spk and not should_end and not detector.timed_out:
                # Detector was reset externally mid-utterance (e.g., turn reset / session swap).
                utterance_buf.clear()
                preroll.clear()
                on_rms(0.0)
                if on_speech_cancel is not None:
                    on_speech_cancel()
            elif should_end:
                utterance_buf.append(chunk)
                pcm = b"".join(utterance_buf)
                utterance_buf.clear()
                preroll.clear()
                on_rms(0.0)
                on_utterance(pcm)
            elif detector.timed_out:
                utterance_buf.clear()
                preroll.clear()
                on_rms(0.0)
                on_no_speech()
            else:
                preroll.append(chunk)

            was_speaking = is_spk
    except (asyncio.CancelledError, asyncio.IncompleteReadError, FileNotFoundError, OSError):
        pass
    finally:
        if proc is not None and terminate_fn is not None:
            res = terminate_fn(proc, grace_sec=0.05)
            if asyncio.iscoroutine(res):
                await res
        if proc_holder is not None:
            proc_holder(None)


async def _verify_mic_link(target_source: str) -> None:
    """Confirm oa-voice-mic actually linked to target_source (catch WirePlumber hijacks early)."""
    await asyncio.sleep(0.5)
    try:
        proc = await asyncio.create_subprocess_exec(
            "pw-link", "-l",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=2.0)
        text = out.decode("utf-8", errors="replace")
        marker = f"<- {target_source}:capture_"
        in_mic = False
        for line in text.splitlines():
            if line.startswith("oa-voice-mic:"):
                in_mic = True
            elif line and not line.startswith((" ", "\t", "|")):
                in_mic = False
            elif in_mic and marker in line:
                return
        print(f"[oa-voice] WARNING: oa-voice-mic is NOT linked to {target_source}; echo cancellation bypassed!", file=sys.stderr, flush=True)
    except (OSError, TimeoutError, asyncio.CancelledError):
        pass
