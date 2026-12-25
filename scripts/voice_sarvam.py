"""Zero-dependency Sarvam AI STT (saaras:v4) and streaming PCM TTS (bulbul:v4-flash) helpers."""

from __future__ import annotations

import asyncio
import json
import os
import ssl
import sys
import urllib.error
import urllib.request
import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path

SARVAM_HOST = "api.sarvam.ai"
SARVAM_PORT = 443
SARVAM_STT_URL = f"https://{SARVAM_HOST}/speech-to-text"
SARVAM_TTS_STREAM_PATH = "/text-to-speech/stream"
DEFAULT_SARVAM_STT_MODEL = "saaras:v4"
DEFAULT_SARVAM_STT_MODE = "codemix"
DEFAULT_SARVAM_STT_LANG = "unknown"
DEFAULT_SARVAM_TTS_MODEL = "bulbul:v4-flash"
DEFAULT_SARVAM_TTS_LANG = "te-IN"


def _log(msg: str) -> None:
    print(f"[oa-voice] {msg}", file=sys.stderr, flush=True)


def load_sarvam_api_key(env_path: Path | None = None) -> str:
    """Return SARVAM_API_KEY from environment or ~/.env without ever logging the value."""
    val = os.environ.get("SARVAM_API_KEY", "").strip()
    if val:
        return val
    target = env_path or (Path.home() / ".env")
    if not target.is_file():
        return ""
    try:
        for raw in target.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("export "):
                line = line[7:].strip()
            if line.startswith("SARVAM_API_KEY="):
                return line.split("=", 1)[1].strip().strip('"').strip("'")
    except OSError:
        return ""
    return ""


def _build_multipart(fields: dict[str, str], file_field: str, filename: str, file_bytes: bytes) -> tuple[bytes, str]:
    boundary = f"----oa-{uuid.uuid4().hex}"
    parts: list[bytes] = []
    for k, v in fields.items():
        if not v:
            continue
        parts.append(
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="{k}"\r\n\r\n'
            f"{v}\r\n".encode()
        )
    parts.append(
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="{file_field}"; filename="{filename}"\r\n'
        f"Content-Type: audio/wav\r\n\r\n".encode()
        + file_bytes
        + b"\r\n"
    )
    parts.append(f"--{boundary}--\r\n".encode())
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


def _sarvam_stt_sync(
    wav_path: Path,
    *,
    api_key: str,
    url: str,
    model: str,
    language_code: str,
    mode: str,
    timeout: float,
) -> tuple[int, str, str]:
    wav_bytes = wav_path.read_bytes()
    fields = {
        "model": model,
        "language_code": language_code or "unknown",
        "mode": mode or "codemix",
    }
    body, content_type = _build_multipart(fields, "file", wav_path.name or "input.wav", wav_bytes)
    req = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={
            "api-subscription-key": api_key,
            "Content-Type": content_type,
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace")[:200]
        return 1, "", f"sarvam STT HTTP {exc.code}: {err_body}"
    except (OSError, TimeoutError, urllib.error.URLError) as exc:
        return 1, "", f"sarvam STT error: {exc}"
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        return 1, "", f"sarvam STT invalid JSON: {exc}"
    transcript = str(data.get("transcript") or "").strip()
    if not transcript:
        return 4, "", ""
    return 0, transcript, ""


async def run_sarvam_transcribe(
    wav_path: Path,
    timeout: float = 20.0,
    *,
    api_key: str | None = None,
    url: str = SARVAM_STT_URL,
    model: str | None = None,
    language_code: str | None = None,
    mode: str | None = None,
) -> tuple[int, str, str]:
    """Transcribe a WAV clip using Sarvam AI REST STT (returns rc=4 on empty transcript like Hex)."""
    from oa_config import cfg_str, load_config

    cfg = load_config()
    key = api_key if api_key is not None else load_sarvam_api_key()
    if not key:
        return 1, "", "SARVAM_API_KEY not set in environment or ~/.env"
    eff_model = model or cfg_str(cfg, "voice", "sarvam_stt_model", DEFAULT_SARVAM_STT_MODEL, env="SARVAM_STT_MODEL")
    eff_lang = language_code or cfg_str(cfg, "voice", "sarvam_stt_language_code", DEFAULT_SARVAM_STT_LANG, env="SARVAM_STT_LANGUAGE")
    eff_mode = mode or cfg_str(cfg, "voice", "sarvam_stt_mode", DEFAULT_SARVAM_STT_MODE, env="SARVAM_STT_MODE")
    try:
        return await asyncio.to_thread(
            _sarvam_stt_sync,
            wav_path,
            api_key=key,
            url=url,
            model=eff_model,
            language_code=eff_lang,
            mode=eff_mode,
            timeout=timeout,
        )
    except OSError as exc:
        return 1, "", f"sarvam STT read error: {exc}"


async def stream_sarvam_tts_pcm(
    text: str,
    on_chunk: Callable[[bytes], Awaitable[None]],
    *,
    api_key: str | None = None,
    host: str = SARVAM_HOST,
    port: int = SARVAM_PORT,
    path: str = SARVAM_TTS_STREAM_PATH,
    use_tls: bool = True,
    model: str = DEFAULT_SARVAM_TTS_MODEL,
    language_code: str = DEFAULT_SARVAM_TTS_LANG,
    speaker: str = "",
    sample_rate: int = 24000,
    timeout: float = 30.0,
) -> int:
    """POST Sarvam /text-to-speech/stream with linear16 PCM and yield raw s16le chunks."""
    key = api_key if api_key is not None else load_sarvam_api_key()
    if not key:
        raise RuntimeError("SARVAM_API_KEY not set in environment or ~/.env")
    body_obj: dict[str, object] = {
        "text": text,
        "language_code": language_code or DEFAULT_SARVAM_TTS_LANG,
        "model": model or DEFAULT_SARVAM_TTS_MODEL,
        "output_audio_codec": "linear16",
        "speech_sample_rate": int(sample_rate),
    }
    if speaker.strip():
        body_obj["speaker"] = speaker.strip()
    body = json.dumps(body_obj, ensure_ascii=False).encode("utf-8")
    req = (
        f"POST {path} HTTP/1.1\r\n"
        f"Host: {host}\r\n"
        f"api-subscription-key: {key}\r\n"
        f"Content-Type: application/json\r\n"
        f"Content-Length: {len(body)}\r\n"
        f"Connection: close\r\n\r\n"
    ).encode("ascii") + body

    ssl_ctx = ssl.create_default_context() if use_tls else None
    writer: asyncio.StreamWriter | None = None
    total = 0
    try:
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(host, port, ssl=ssl_ctx),
            timeout=min(timeout, 10.0),
        )
        writer.write(req)
        await asyncio.wait_for(writer.drain(), timeout=min(timeout, 10.0))
        status_line = await asyncio.wait_for(reader.readline(), timeout=timeout)
        if not status_line or b" 200" not in status_line:
            msg = status_line.decode("utf-8", errors="replace").strip()
            if b" 400 " in status_line:
                _log(f"skipping non-synthesizable Sarvam TTS chunk ({msg}): {text[:60]!r}")
                return 0
            raise RuntimeError(f"Sarvam TTS HTTP error: {msg!r}")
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
    finally:
        if writer is not None:
            writer.close()
            try:
                await asyncio.wait_for(writer.wait_closed(), timeout=0.5)
            except (OSError, TimeoutError):
                pass
