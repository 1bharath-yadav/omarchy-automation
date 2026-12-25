"""SentenceChunker, pure-asyncio HTTP/1.1 chunked PCM TTS streamer, pw-play pipe, and wpctl mute guard."""

from __future__ import annotations

import array
import asyncio
import json
import math
import re
import struct
import sys
import time
import unicodedata
from collections.abc import Awaitable, Callable

from voice_duplex import (
    DEFAULT_DUCK_VOLUME,
    DEFAULT_TTS_NODE_NAME,
    fade_out_pcm,
    last_pcm_sample,
    set_pid_volume,
)

DEFAULT_TTS_HOST = "127.0.0.1"
DEFAULT_TTS_PORT = 8880
DEFAULT_TTS_VOICE = "default"
PCM_RATE = 24000
PCM_CHANNELS = 1
PCM_FORMAT = "s16"
SILENCE_SENTENCE_BYTES = b"\x00\x00" * (PCM_RATE // 20)   # 50 ms breath between sentences
SILENCE_TURN_END_BYTES = b"\x00\x00" * (PCM_RATE * 22 // 100)  # 220 ms tail pad for pw-play EOF drain
MASK_CHAR = "\x00"

_ABBREV_RE = re.compile(
    r"\b(?:Mr|Mrs|Ms|Dr|Prof|Sr|Jr|St|vs|etc|e\.g|i\.e|cf|approx|vol|no|fig|inc|ltd|co)\.",
    re.IGNORECASE,
)
_FENCE_RE = re.compile(r"^\s*(`{3,}|~{3,})")
_TABLE_RE = re.compile(r"^\s*\|.*\|")
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]*\)")
_MD_INLINE_RE = re.compile(r"[`*~]+|(?<!\w)_+|_+(?!\w)")
_MD_HEADING_RE = re.compile(r"^\s{0,3}#{1,6}\s+")
_MD_BULLET_RE = re.compile(r"^\s*[-*+]\s+")
_NON_TERM_NUM_RE = re.compile(r"(\d)\.(\d)")
_NON_TERM_EXT_RE = re.compile(r"([A-Za-z0-9_])\.([A-Za-z0-9_])")
_ELLIPSIS_RE = re.compile(r"\.{2,}")
_SENT_SPLIT_RE = re.compile(r"(.*?[.!?])(?=\s+)")
_COMMA_SPLIT_RE = re.compile(r"(.*?[,;:])(?=\s+)")
_SINK_ID_RE = re.compile(r"^id\s+(\d+)\b", re.MULTILINE)


def _log(msg: str) -> None:
    print(f"[oa-voice] {msg}", file=sys.stderr, flush=True)


def pcm_rms_level(chunk: bytes) -> float:
    """Compute normalized [0.0, 1.0] RMS from s16le mono PCM using stdlib array (Py 3.13+)."""
    if len(chunk) < 2:
        return 0.0
    usable = len(chunk) - (len(chunk) % 2)
    samples = array.array("h")
    samples.frombytes(chunk[:usable])
    if not samples:
        return 0.0
    mean_sq = sum(s * s for s in samples) / len(samples)
    rms = math.sqrt(mean_sq) / 32768.0
    return min(1.0, round(rms * 3.2, 3))


_TTS_KEEP_PUNCT = frozenset("_.,!?;:'\"()-\u2013\u2014\u2018\u2019\u201c\u201d/%$@#&+|\u0964\u0965")


def strip_markdown_for_tts(text: str) -> str:
    """Strip inline markdown and emoji while preserving Unicode letters and combining marks (e.g. Indic matras)."""
    s = _MD_LINK_RE.sub(r"\1", text)
    s = _MD_HEADING_RE.sub("", s)
    s = _MD_BULLET_RE.sub("", s)
    s = _MD_INLINE_RE.sub("", s)
    chars: list[str] = []
    for ch in s:
        if ch.isspace() or ch in _TTS_KEEP_PUNCT:
            chars.append(ch)
            continue
        cat = unicodedata.category(ch)
        # Keep Unicode letters (L*), combining marks/matras (M*), and numbers (N*); drop emoji/symbols.
        if cat[0] in ("L", "M", "N"):
            chars.append(ch)
        else:
            chars.append(" ")
    return re.sub(r"\s+", " ", "".join(chars)).strip()


def is_speakable_text(text: str) -> bool:
    """Return True when text contains at least one Unicode letter or number to synthesize."""
    return any(unicodedata.category(ch)[0] in ("L", "N") for ch in text)


def _mask_periods(text: str) -> str:
    """Replace non-terminal dots with NUL so sentence splitting avoids false breaks."""
    s = _ELLIPSIS_RE.sub(lambda m: MASK_CHAR * len(m.group(0)), text)
    s = _ABBREV_RE.sub(lambda m: m.group(0)[:-1] + MASK_CHAR, s)
    # Repeat to catch semver / IP chains like 19.8.2 or 127.0.0.1.
    for _ in range(3):
        s = _NON_TERM_NUM_RE.sub(rf"\1{MASK_CHAR}\2", s)
        s = _NON_TERM_EXT_RE.sub(rf"\1{MASK_CHAR}\2", s)
    return s


def _unmask_periods(text: str) -> str:
    return text.replace(MASK_CHAR, ".")


class SentenceChunker:
    """Incremental LLM delta -> spoken sentence chunker with fence/table suppression."""

    def __init__(self, *, first_min_words: int = 5, first_comma_words: int = 8, comma_words: int = 15) -> None:
        self.first_min_words = first_min_words
        self.first_comma_words = first_comma_words
        self.comma_words = comma_words
        self.reset()

    def reset(self) -> None:
        self._line_buf = ""
        self._prose_buf = ""
        self._pending_short = ""
        self._fence_char = ""
        self._fence_len = 0
        self._in_table = False
        self._emitted_count = 0

    def _finalize_chunk(self, raw: str, *, force: bool = False) -> list[str]:
        cleaned = strip_markdown_for_tts(_unmask_periods(raw))
        if not cleaned or not is_speakable_text(cleaned):
            return []
        if self._pending_short:
            cleaned = f"{self._pending_short} {cleaned}"
            self._pending_short = ""
        if self._emitted_count == 0 and not force and len(cleaned.split()) < self.first_min_words:
            self._pending_short = cleaned
            return []
        self._emitted_count += 1
        return [cleaned]

    def _process_complete_line(self, line: str) -> list[str]:
        out: list[str] = []
        fence = _FENCE_RE.match(line)
        if self._fence_char:
            if fence and fence.group(1)[0] == self._fence_char and len(fence.group(1)) >= self._fence_len:
                self._fence_char = ""
                self._fence_len = 0
            return out
        if fence:
            out.extend(self._flush_prose(force=False))
            marker = fence.group(1)
            self._fence_char = marker[0]
            self._fence_len = len(marker)
            out.extend(self._finalize_chunk("Check the screen for the code block.", force=True))
            return out
        if _TABLE_RE.match(line):
            if not self._in_table:
                out.extend(self._flush_prose(force=False))
                self._in_table = True
                out.extend(self._finalize_chunk("Check the screen for the table.", force=True))
            return out
        if self._in_table:
            self._in_table = False
        if not line.strip():
            out.extend(self._flush_prose(force=True))
            return out
        self._prose_buf += (" " if self._prose_buf else "") + strip_markdown_for_tts(line)
        out.extend(self._drain_prose())
        return out

    def _drain_prose(self) -> list[str]:
        out: list[str] = []
        masked = _mask_periods(self._prose_buf)
        while True:
            m = _SENT_SPLIT_RE.match(masked)
            if m:
                seg = m.group(1)
                masked = masked[len(seg):].lstrip()
                out.extend(self._finalize_chunk(seg, force=False))
                continue
            limit = self.first_comma_words if self._emitted_count == 0 else self.comma_words
            if len(masked.split()) >= limit:
                cm = _COMMA_SPLIT_RE.match(masked)
                if cm and len(cm.group(1).split()) >= (limit - 1):
                    seg = cm.group(1)
                    masked = masked[len(seg):].lstrip()
                    out.extend(self._finalize_chunk(seg, force=False))
                    continue
            break
        self._prose_buf = _unmask_periods(masked)
        return out

    def _flush_prose(self, *, force: bool) -> list[str]:
        out = self._drain_prose()
        if force and self._prose_buf.strip():
            seg = self._prose_buf
            self._prose_buf = ""
            out.extend(self._finalize_chunk(seg, force=True))
        return out

    def feed(self, delta: str) -> list[str]:
        if not delta:
            return []
        self._line_buf += delta
        out: list[str] = []
        while "\n" in self._line_buf:
            line, self._line_buf = self._line_buf.split("\n", 1)
            out.extend(self._process_complete_line(line))
        if not self._fence_char and not self._in_table:
            # Wait for whitespace before evaluating potential trailing dots/fences.
            partial = self._line_buf
            if partial and not partial.lstrip().startswith(("`", "~", "|")) and " " in partial:
                head, tail = partial.rsplit(" ", 1)
                self._line_buf = tail
                self._prose_buf += (" " if self._prose_buf else "") + head
                out.extend(self._drain_prose())
        return out

    def flush(self) -> list[str]:
        out: list[str] = []
        if self._line_buf:
            rem, self._line_buf = self._line_buf, ""
            out.extend(self._process_complete_line(rem))
        out.extend(self._flush_prose(force=True))
        if self._pending_short:
            rem_short, self._pending_short = self._pending_short, ""
            self._emitted_count += 1
            out.append(rem_short)
        self._in_table = False
        self._fence_char = ""
        self._fence_len = 0
        return out


async def terminate_proc(proc: asyncio.subprocess.Process | None, *, grace_sec: float = 0.03) -> None:
    """Send SIGTERM, wait briefly (30 ms default) to avoid HDA pops, then SIGKILL."""
    if proc is None or proc.returncode is not None:
        return
    try:
        proc.terminate()
    except ProcessLookupError:
        return
    try:
        await asyncio.wait_for(proc.wait(), timeout=grace_sec)
    except TimeoutError:
        try:
            proc.kill()
            await asyncio.wait_for(proc.wait(), timeout=0.5)
        except (ProcessLookupError, TimeoutError):
            pass


async def stream_pcm_http(
    text: str,
    on_chunk: Callable[[bytes], Awaitable[None]],
    *,
    host: str = DEFAULT_TTS_HOST,
    port: int = DEFAULT_TTS_PORT,
    voice: str = DEFAULT_TTS_VOICE,
    timeout: float = 30.0,
) -> int:
    """POST /v1/audio/speech (response_format=pcm) over pure asyncio HTTP/1.1 chunked transfer."""
    cleaned = strip_markdown_for_tts(text.strip())
    if not cleaned or not is_speakable_text(cleaned):
        return 0
    payload = json.dumps({
        "model": "default",
        "input": cleaned,
        "voice": voice,
        "response_format": "pcm",
    }).encode("utf-8")
    req = (
        f"POST /v1/audio/speech HTTP/1.1\r\n"
        f"Host: {host}:{port}\r\n"
        f"Content-Type: application/json\r\n"
        f"Content-Length: {len(payload)}\r\n"
        f"Connection: close\r\n\r\n"
    ).encode("ascii") + payload

    last_exc: Exception | None = None
    for attempt in range(2):
        writer: asyncio.StreamWriter | None = None
        total = 0
        try:
            reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout=timeout)
            writer.write(req)
            await writer.drain()
            status_line = await asyncio.wait_for(reader.readline(), timeout=timeout)
            if not status_line or b" 200" not in status_line:
                msg = status_line.decode("utf-8", errors="replace").strip()
                if b" 400 " in status_line:
                    _log(f"skipping non-synthesizable TTS chunk ({msg}): {cleaned[:60]!r}")
                    return 0
                raise RuntimeError(f"TTS HTTP error: {msg!r}")
            headers: dict[str, str] = {}
            while True:
                hline = await asyncio.wait_for(reader.readline(), timeout=timeout)
                if hline in (b"\r\n", b"\n", b""):
                    break
                if b":" in hline:
                    k, v = hline.decode("latin1").split(":", 1)
                    headers[k.strip().lower()] = v.strip().lower()
            if "chunked" in headers.get("transfer-encoding", ""):
                while True:
                    size_raw = await asyncio.wait_for(reader.readline(), timeout=timeout)
                    size_tok = size_raw.strip().split(b";", 1)[0]
                    if not size_tok:
                        break
                    chunk_len = int(size_tok, 16)
                    if chunk_len == 0:
                        await reader.readline()
                        break
                    data = await asyncio.wait_for(reader.readexactly(chunk_len), timeout=timeout)
                    await reader.readline()
                    total += len(data)
                    await on_chunk(data)
            elif "content-length" in headers:
                rem = int(headers["content-length"])
                while rem > 0:
                    data = await asyncio.wait_for(reader.read(min(3840, rem)), timeout=timeout)
                    if not data:
                        break
                    rem -= len(data)
                    total += len(data)
                    await on_chunk(data)
            else:
                while True:
                    data = await asyncio.wait_for(reader.read(3840), timeout=timeout)
                    if not data:
                        break
                    total += len(data)
                    await on_chunk(data)
            return total
        except asyncio.CancelledError:
            raise
        except (OSError, asyncio.IncompleteReadError, RuntimeError, ValueError) as exc:
            last_exc = exc
            if total > 0 or attempt == 1:
                raise
            await asyncio.sleep(0.05)
        finally:
            if writer is not None:
                writer.close()
                try:
                    await asyncio.wait_for(writer.wait_closed(), timeout=0.5)
                except (OSError, TimeoutError):
                    pass
    if last_exc:
        raise last_exc
    return 0


class PcmSpeaker:
    """Feeds sequential sentences into a single `pw-play --raw` process per turn."""

    def __init__(
        self,
        *,
        host: str = DEFAULT_TTS_HOST,
        port: int = DEFAULT_TTS_PORT,
        voice: str = DEFAULT_TTS_VOICE,
        provider: str = "phonon",
        sarvam_model: str = "bulbul:v4-flash",
        sarvam_language_code: str = "te-IN",
        sarvam_speaker: str = "",
        node_name: str = DEFAULT_TTS_NODE_NAME,
        spawn_fn: Callable[..., Awaitable[asyncio.subprocess.Process]] | None = None,
    ) -> None:
        self.host = host
        self.port = port
        self.voice = voice
        self.provider = (provider or "phonon").strip().lower()
        self.sarvam_model = sarvam_model
        self.sarvam_language_code = sarvam_language_code
        self.sarvam_speaker = sarvam_speaker
        self.node_name = node_name
        self._spawn_fn = spawn_fn or asyncio.create_subprocess_exec
        self._proc: asyncio.subprocess.Process | None = None
        self._ducked = False
        self.bytes_written = 0
        self.last_sample = 0
        self.current_raw_rms = 0.0
        self._pcm_carry = b""

    def reset_turn_counters(self) -> None:
        self.bytes_written = 0
        self.last_sample = 0
        self.current_raw_rms = 0.0
        self._pcm_carry = b""
        self._ducked = False

    async def _ensure_player(self) -> asyncio.subprocess.Process:
        if self._proc is None or self._proc.returncode is not None:
            self._ducked = False
            self._proc = await self._spawn_fn(
                "pw-play", "--raw",
                "--rate", str(PCM_RATE),
                "--format", PCM_FORMAT,
                "--channels", str(PCM_CHANNELS),
                "-P", f'{{ "node.name": "{self.node_name}", "application.name": "{self.node_name}", "state.restore-props": "false" }}',
                "-",
                stdin=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
        return self._proc

    async def set_ducked(self, ducked: bool, *, volume: float = DEFAULT_DUCK_VOLUME) -> bool:
        """Smoothly duck or restore live pw-play stream volume by PID without XRUNs."""
        if self._proc is None or self._proc.returncode is not None:
            return False
        target = volume if ducked else 1.0
        ok = await set_pid_volume(self._proc.pid, target)
        if ok:
            self._ducked = ducked
        return ok

    async def speak_sentence(
        self,
        text: str,
        *,
        on_first_chunk: Callable[[], None] | None = None,
        on_rms: Callable[[float], None] | None = None,
    ) -> int:
        proc = await self._ensure_player()
        first = True
        last_rms_ts = 0.0

        async def _write(raw_chunk: bytes) -> None:
            nonlocal first, last_rms_ts
            # Carry odd trailing byte across HTTP chunks so s16le samples stay aligned.
            chunk = self._pcm_carry + raw_chunk
            if len(chunk) & 1:
                self._pcm_carry, chunk = chunk[-1:], chunk[:-1]
            else:
                self._pcm_carry = b""
            if not chunk:
                return
            if first:
                first = False
                if on_first_chunk is not None:
                    on_first_chunk()
            lvl = pcm_rms_level(chunk)
            self.current_raw_rms = lvl / 3.2
            if on_rms is not None:
                now = time.monotonic()
                if (now - last_rms_ts) >= 0.05:
                    last_rms_ts = now
                    on_rms(lvl)
            if proc.stdin is None or proc.returncode is not None:
                raise BrokenPipeError("pw-play exited")
            proc.stdin.write(chunk)
            await proc.stdin.drain()
            self.bytes_written += len(chunk)
            self.last_sample = last_pcm_sample(chunk)

        if self.provider == "sarvam":
            from voice_sarvam import load_sarvam_api_key, stream_sarvam_tts_pcm

            key = load_sarvam_api_key()
            if key:
                try:
                    total = await stream_sarvam_tts_pcm(
                        text,
                        _write,
                        api_key=key,
                        model=self.sarvam_model,
                        language_code=self.sarvam_language_code,
                        speaker=self.sarvam_speaker,
                        sample_rate=PCM_RATE,
                    )
                except (OSError, RuntimeError, TimeoutError, asyncio.IncompleteReadError) as exc:
                    if not first:
                        raise
                    _log(f"Sarvam TTS failed before audio ({exc}); falling back to local Phonon")
                    total = await stream_pcm_http(text, _write, host=self.host, port=self.port, voice=self.voice)
            else:
                _log("SARVAM_API_KEY missing; falling back to local Phonon TTS")
                total = await stream_pcm_http(text, _write, host=self.host, port=self.port, voice=self.voice)
        else:
            total = await stream_pcm_http(text, _write, host=self.host, port=self.port, voice=self.voice)
        if total > 0 and proc.stdin is not None and not proc.stdin.is_closing() and proc.returncode is None:
            try:
                proc.stdin.write(SILENCE_SENTENCE_BYTES)
                await proc.stdin.drain()
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
        return total

    async def finish(self) -> None:
        proc = self._proc
        last_s = self.last_sample
        self._proc = None
        self.current_raw_rms = 0.0
        self._pcm_carry = b""
        self._ducked = False
        if proc is None:
            return
        try:
            if proc.stdin is not None and not proc.stdin.is_closing() and proc.returncode is None:
                # Drain tail silence before EOF so PipeWire plays final syllables without clipping.
                proc.stdin.write(fade_out_pcm(last_s, sample_rate=PCM_RATE) + SILENCE_TURN_END_BYTES)
                await proc.stdin.drain()
                if proc.stdin.can_write_eof():
                    proc.stdin.write_eof()
                proc.stdin.close()
            await asyncio.wait_for(proc.wait(), timeout=30.0)
        except (BrokenPipeError, ConnectionResetError, OSError, TimeoutError):
            await terminate_proc(proc)

    async def abort(self) -> None:
        proc = self._proc
        last_s = self.last_sample
        self._proc = None
        self.current_raw_rms = 0.0
        self.last_sample = 0
        self._ducked = False
        if proc is None:
            return
        if proc.returncode is None and proc.stdin is not None and not proc.stdin.is_closing():
            try:
                proc.stdin.write(fade_out_pcm(last_s, sample_rate=PCM_RATE))
                await proc.stdin.drain()
                proc.stdin.close()
                await asyncio.wait_for(proc.wait(), timeout=0.05)
                return
            except (BrokenPipeError, ConnectionResetError, OSError, TimeoutError):
                pass
        await terminate_proc(proc, grace_sec=0.03)


async def _run_capture(*args: str, timeout: float = 2.0) -> tuple[int, str]:
    try:
        proc = await asyncio.create_subprocess_exec(
            *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
        )
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        return proc.returncode or 0, out.decode("utf-8", errors="replace")
    except (OSError, TimeoutError):
        return 1, ""


async def query_default_sink_mute() -> tuple[str | None, bool]:
    """Return (numeric_sink_id, is_muted) for @DEFAULT_AUDIO_SINK@."""
    rc, insp = await _run_capture("wpctl", "inspect", "@DEFAULT_AUDIO_SINK@")
    if rc != 0:
        return None, False
    m = _SINK_ID_RE.search(insp)
    if not m:
        return None, False
    sink_id = m.group(1)
    rc2, vol = await _run_capture("wpctl", "get-volume", sink_id)
    if rc2 != 0:
        return sink_id, False
    return sink_id, "[MUTED]" in vol


async def set_sink_mute(sink_id: str, muted: bool) -> None:
    await _run_capture("wpctl", "set-mute", sink_id, "1" if muted else "0")


def build_earcon_pcm(
    *,
    freq_hz: float = 660.0,
    duration_ms: float = 50.0,
    amplitude: float = 0.10,
    sample_rate: int = PCM_RATE,
) -> bytes:
    """Synthesize a soft, click-free 50 ms s16le mono acknowledgment chime (zero audio files)."""
    n_samples = max(1, round(sample_rate * duration_ms / 1000.0))
    fade_in = max(1, round(sample_rate * 0.005))
    samples = array.array("h")
    peak = max(0.0, min(1.0, amplitude)) * 32767.0
    for i in range(n_samples):
        if i == 0 or i == n_samples - 1:
            env = 0.0
        elif i < fade_in:
            env = i / float(fade_in)
        else:
            frac = (i - fade_in) / float(max(1, n_samples - 1 - fade_in))
            env = 0.5 * (1.0 + math.cos(math.pi * frac))
        val = round(peak * env * math.sin(2.0 * math.pi * freq_hz * i / float(sample_rate)))
        samples.append(max(-32768, min(32767, val)))
    return struct.pack(f"<{len(samples)}h", *samples)


_EARCON_PCM = build_earcon_pcm()


async def play_earcon(pcm: bytes | None = None) -> bool:
    """Play the local acknowledgment earcon non-blockingly via pw-play; never raises."""
    payload = _EARCON_PCM if pcm is None else pcm
    try:
        proc = await asyncio.create_subprocess_exec(
            "pw-play",
            "--raw",
            "--rate", str(PCM_RATE),
            "--format", PCM_FORMAT,
            "--channels", str(PCM_CHANNELS),
            "--media-role", "Notification",
            "-P", '{ "node.name": "oa-voice-earcon", "application.name": "oa-voice-earcon", "state.restore-props": "false" }',
            "-",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        await asyncio.wait_for(proc.communicate(payload), timeout=0.6)
        return proc.returncode == 0
    except (OSError, TimeoutError):
        return False
