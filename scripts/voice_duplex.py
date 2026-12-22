"""Full-duplex voice helpers: PipeWire AEC3 lookup, stream ducking, fade-out, and barge-in policy."""

from __future__ import annotations

import asyncio
import collections
import json
import os
import re
import struct
import subprocess
from dataclasses import dataclass
from typing import Literal

DEFAULT_AEC_SOURCE = "oa_aec_source"
DEFAULT_TTS_NODE_NAME = "oa-voice-tts"
DEFAULT_DUCK_VOLUME = 0.08
DEFAULT_FADE_MS = 15
DEFAULT_SINK_LATENCY_SEC = 0.06
DEFAULT_PCM_RATE = 24000
AVG_TTS_BYTES_PER_CHAR = 3200.0  # ~15 chars/sec at 48,000 B/s (24 kHz s16le mono)

_PUNCT_RE = re.compile(r"[^a-z\s]+")
_HEADSET_TOKENS = ("headphone", "headset", "earbud", "earphone", "airpod", "bluez", "bluetooth", "buds")

BACKCHANNEL_WORDS = frozenset({
    "yeah", "yep", "yup", "yes", "uh", "huh", "mm", "hmm", "mhm",
    "ok", "okay", "right", "cool", "sure", "ah", "oh", "um", "er", "a", "the",
})
STOP_WORDS = frozenset({
    "stop", "wait", "hold", "cancel", "quiet", "shush", "enough", "abort", "pause",
})

BargeInVerdict = Literal["ignore", "backchannel", "interrupt"]


def classify_barge_in_transcript(text: str) -> BargeInVerdict:
    """Classify a barge-in transcript into ignore, backchannel (resume), or interrupt (cancel)."""
    tokens = _PUNCT_RE.sub(" ", text.lower().replace("'", "")).split()
    if not tokens:
        return "ignore"
    if any(tok in STOP_WORDS for tok in tokens):
        return "interrupt"
    if all(tok in BACKCHANNEL_WORDS for tok in tokens):
        return "backchannel"
    return "interrupt"


def fade_out_pcm(
    last_sample: int,
    *,
    duration_ms: int = DEFAULT_FADE_MS,
    sample_rate: int = DEFAULT_PCM_RATE,
) -> bytes:
    """Generate a linear fade-to-zero s16le mono PCM ramp to eliminate speaker pops on cancel."""
    n_samples = max(1, (sample_rate * max(1, duration_ms)) // 1000)
    clamped = max(-32768, min(32767, int(last_sample)))
    if clamped == 0:
        return b"\x00\x00" * n_samples
    samples = [
        round(clamped * (1.0 - (i + 1) / float(n_samples)))
        for i in range(n_samples)
    ]
    return struct.pack(f"<{n_samples}h", *samples)


def last_pcm_sample(chunk: bytes) -> int:
    """Return the final signed 16-bit LE sample from a PCM chunk."""
    usable = len(chunk) - (len(chunk) % 2)
    if usable < 2:
        return 0
    return int(struct.unpack_from("<h", chunk, usable - 2)[0])


def estimate_heard_text(
    completed_sentences: list[str],
    current_sentence: str,
    bytes_written: int,
    *,
    total_sentence_bytes: int | None = None,
    latency_sec: float = DEFAULT_SINK_LATENCY_SEC,
    sample_rate: int = DEFAULT_PCM_RATE,
) -> str:
    """Estimate spoken assistant text actually heard by the user up to cancellation."""
    parts = [s.strip() for s in completed_sentences if s.strip()]
    cur = current_sentence.strip()
    if cur and bytes_written > 0:
        bytes_per_sec = sample_rate * 2
        heard_bytes = max(0, bytes_written - int(latency_sec * bytes_per_sec))
        if heard_bytes > 0:
            if total_sentence_bytes and total_sentence_bytes > 0:
                ratio = min(1.0, heard_bytes / float(total_sentence_bytes))
                raw_chars = round(len(cur) * ratio)
            else:
                raw_chars = min(len(cur), round(heard_bytes / AVG_TTS_BYTES_PER_CHAR))
            if raw_chars >= len(cur):
                parts.append(cur)
            elif raw_chars > 0:
                # Snap backward to nearest word boundary so we never log a clipped word.
                cut = cur[:raw_chars]
                if " " in cut and (raw_chars < len(cur) and cur[raw_chars] != " "):
                    cut = cut.rsplit(" ", 1)[0]
                cut = cut.strip()
                if cut:
                    parts.append(cut)
    return " ".join(parts)


@dataclass(frozen=True)
class BargeInPolicy:
    """Dynamic barge-in gating tuned separately for headphones vs laptop speakers."""

    headset: bool = False

    @property
    def speaking_vad_prob(self) -> float:
        return 0.55 if self.headset else 0.72

    @property
    def speaking_tts_rms_ratio(self) -> float:
        return 0.10 if self.headset else 0.35

    @property
    def speaking_noise_mult(self) -> float:
        return 1.8 if self.headset else 2.5

    @property
    def speaking_duck_ms(self) -> float:
        return 180.0 if self.headset else 240.0

    @property
    def speaking_confirm_ms(self) -> float:
        return 420.0 if self.headset else 550.0

    @property
    def processing_confirm_ms(self) -> float:
        return 320.0

    def is_speaking_frame_speech(
        self,
        *,
        vad_prob: float | None,
        mic_rms: float,
        tts_rms: float,
        noise_floor: float = 0.005,
    ) -> bool:
        """Return True when a mic frame clears both VAD and TTS-relative energy gates."""
        energy_gate = max(noise_floor * self.speaking_noise_mult, tts_rms * self.speaking_tts_rms_ratio)
        if mic_rms < energy_gate:
            return False
        if vad_prob is None:
            return mic_rms >= max(0.025, energy_gate * 1.4)
        return vad_prob >= self.speaking_vad_prob


def duplex_enabled() -> bool:
    """Return True when full-duplex barge-in is enabled (default on)."""
    return os.environ.get("OA_VOICE_DUPLEX", "1").strip().lower() not in ("0", "false", "no", "off")


def detect_aec_source(target: str | None = None) -> str | None:
    """Return PipeWire AEC source name if present in the live graph, else None."""
    want = (target if target is not None else os.environ.get("OA_VOICE_AEC_SOURCE", DEFAULT_AEC_SOURCE)).strip()
    if not want or want.lower() in ("none", "off", "0"):
        return None
    try:
        res = subprocess.run(
            ["pw-dump"],
            capture_output=True, text=True, timeout=1.5, check=False,
        )
        if res.returncode != 0:
            return None
        nodes = json.loads(res.stdout)
        for obj in nodes:
            if obj.get("type") != "PipeWire:Interface:Node":
                continue
            props = ((obj.get("info") or {}).get("props") or {})
            if props.get("node.name") == want:
                return want
    except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError):
        return None
    return None


def detect_output_is_headset() -> bool:
    """Best-effort check whether @DEFAULT_AUDIO_SINK@ is headphones/headset/Bluetooth."""
    override = os.environ.get("OA_VOICE_AUDIO_PROFILE", "").strip().lower()
    if override in ("headset", "headphones"):
        return True
    if override in ("speaker", "speakers"):
        return False
    try:
        res = subprocess.run(
            ["wpctl", "inspect", "@DEFAULT_AUDIO_SINK@"],
            capture_output=True, text=True, timeout=1.5, check=False,
        )
        if res.returncode != 0:
            return False
        haystack = res.stdout.lower()
        return any(tok in haystack for tok in _HEADSET_TOKENS)
    except (OSError, subprocess.TimeoutExpired):
        return False


async def find_stream_node_id(node_name: str = DEFAULT_TTS_NODE_NAME) -> str | None:
    """Locate the numeric PipeWire node ID for an active playback stream by node.name."""
    try:
        proc = await asyncio.create_subprocess_exec(
            "pw-dump",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=1.0)
        if proc.returncode != 0:
            return None
        nodes = json.loads(out.decode("utf-8", errors="replace"))
        for obj in nodes:
            if obj.get("type") != "PipeWire:Interface:Node":
                continue
            props = ((obj.get("info") or {}).get("props") or {})
            if props.get("node.name") == node_name and obj.get("id") is not None:
                return str(obj["id"])
    except (OSError, TimeoutError, json.JSONDecodeError):
        return None
    return None


async def set_stream_volume(node_id: str, volume: float) -> bool:
    """Adjust a PipeWire stream's linear volume via wpctl without pausing/XRUNs."""
    vol = max(0.0, min(1.5, float(volume)))
    try:
        proc = await asyncio.create_subprocess_exec(
            "wpctl", "set-volume", str(node_id), f"{vol:.2f}",
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        await asyncio.wait_for(proc.wait(), timeout=1.0)
        return proc.returncode == 0
    except (OSError, TimeoutError):
        return False


def is_cancel_only_phrase(text: str) -> bool:
    """Return True if the utterance only asks to stop/wait/cancel the current reply."""
    tokens = _PUNCT_RE.sub(" ", text.lower().replace("'", "")).split()
    if not tokens or len(tokens) > 4:
        return False
    allowed = STOP_WORDS | BACKCHANNEL_WORDS | {"on", "a", "sec", "second", "moment", "minute", "please", "it"}
    return any(tok in STOP_WORDS for tok in tokens) and all(tok in allowed for tok in tokens)


class BargeInMonitor:
    """Two-stage barge-in accumulator (soft-duck candidate -> transcribe confirm) for full duplex."""

    def __init__(
        self,
        *,
        policy: BargeInPolicy | None = None,
        chunk_ms: float = 16.0,
        preroll_chunks: int = 20,
    ) -> None:
        self.policy = policy or BargeInPolicy()
        self.chunk_ms = chunk_ms
        self._preroll: collections.deque[bytes] = collections.deque(maxlen=preroll_chunks)
        self._buf: list[bytes] = []
        self.speech_ms = 0.0
        self.silence_ms = 0.0
        self.ducked = False
        self.confirming = False
        self.noise_floor = 0.005

    def reset(self) -> None:
        self._preroll.clear()
        self._buf.clear()
        self.speech_ms = 0.0
        self.silence_ms = 0.0
        self.ducked = False
        self.confirming = False

    def feed_chunk(
        self,
        chunk: bytes,
        *,
        mode: Literal["speaking", "processing"],
        vad_prob: float | None,
        mic_rms: float,
        tts_rms: float = 0.0,
    ) -> tuple[Literal["duck", "confirm", "confirm_processing"] | None, bytes | None]:
        """Process one PCM chunk during SPEAKING or PROCESSING; return action + buffered PCM."""
        if self.confirming:
            return None, None
        if mode == "speaking":
            is_speech = self.policy.is_speaking_frame_speech(
                vad_prob=vad_prob, mic_rms=mic_rms, tts_rms=tts_rms, noise_floor=self.noise_floor
            )
            if not self.ducked and not is_speech and mic_rms < 0.02:
                self.noise_floor = min(0.03, max(0.002, 0.96 * self.noise_floor + 0.04 * mic_rms))
            if not self.ducked:
                self._preroll.append(chunk)
                if is_speech:
                    self.speech_ms += self.chunk_ms
                    self.silence_ms = 0.0
                    if self.speech_ms >= self.policy.speaking_duck_ms:
                        self.ducked = True
                        self._buf = list(self._preroll)
                        return "duck", None
                else:
                    self.speech_ms = max(0.0, self.speech_ms - self.chunk_ms * 0.5)
                return None, None
            self._buf.append(chunk)
            if is_speech:
                self.speech_ms += self.chunk_ms
                self.silence_ms = 0.0
            else:
                self.silence_ms += self.chunk_ms
            if self.silence_ms >= 320.0 or self.speech_ms >= self.policy.speaking_confirm_ms:
                self.confirming = True
                return "confirm", b"".join(self._buf)
            return None, None

        # PROCESSING mode (TTS silent): normal sensitivity so user can redirect mid-thought.
        is_speech = (vad_prob >= 0.55) if vad_prob is not None else (mic_rms >= 0.025)
        if not self._buf:
            self._preroll.append(chunk)
            if is_speech:
                self.speech_ms += self.chunk_ms
                self.silence_ms = 0.0
                if self.speech_ms >= 144.0:
                    self._buf = list(self._preroll)
            else:
                self.speech_ms = max(0.0, self.speech_ms - self.chunk_ms * 0.5)
            return None, None
        self._buf.append(chunk)
        if is_speech:
            self.speech_ms += self.chunk_ms
            self.silence_ms = 0.0
        else:
            self.silence_ms += self.chunk_ms
        if self.speech_ms >= self.policy.processing_confirm_ms and (self.silence_ms >= 280.0 or self.speech_ms >= 900.0):
            self.confirming = True
            return "confirm_processing", b"".join(self._buf)
        if self.silence_ms >= 400.0 and self.speech_ms < self.policy.processing_confirm_ms:
            self._buf.clear()
            self.speech_ms = 0.0
            self.silence_ms = 0.0
        return None, None


async def drain_stale_task(task: asyncio.Task[object] | None, *, timeout: float = 0.5) -> None:
    """Cancel and wait briefly for a stale turn task so pipes never deadlock or leak events."""
    if task is None or task.done():
        return
    task.cancel()
    try:
        await asyncio.wait_for(task, timeout=timeout)
    except (asyncio.CancelledError, TimeoutError, BrokenPipeError, OSError):
        pass
