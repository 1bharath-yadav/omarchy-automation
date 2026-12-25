from __future__ import annotations

import asyncio
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import voice_sarvam
from voice_tts import PcmSpeaker


def test_load_sarvam_api_key_from_env_and_file(tmp_path: Path, monkeypatch) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text('# comment\nexport SARVAM_API_KEY="file-key-123"\n', encoding="utf-8")
    monkeypatch.delenv("SARVAM_API_KEY", raising=False)
    assert voice_sarvam.load_sarvam_api_key(env_file) == "file-key-123"
    monkeypatch.setenv("SARVAM_API_KEY", "env-key-456")
    assert voice_sarvam.load_sarvam_api_key(env_file) == "env-key-456"


def test_run_sarvam_transcribe_parses_transcript_and_empty(tmp_path: Path) -> None:
    responses = [
        {"transcript": "నమస్కారం hello"},
        {"transcript": "   "},
    ]
    seen_headers: list[str] = []

    class _Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            seen_headers.append(self.headers.get("api-subscription-key", ""))
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length)
            assert b"saaras:v4" in body
            assert b"codemix" in body
            payload = json.dumps(responses.pop(0)).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *_args) -> None:
            pass

    srv = HTTPServer(("127.0.0.1", 0), _Handler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    wav = tmp_path / "sample.wav"
    wav.write_bytes(b"RIFFfake")
    try:
        rc, text, err = asyncio.run(
            voice_sarvam.run_sarvam_transcribe(
                wav, api_key="test-key", url=f"http://127.0.0.1:{port}/speech-to-text", model="saaras:v4", mode="codemix"
            )
        )
        assert (rc, text, err) == (0, "నమస్కారం hello", "")
        rc2, text2, _ = asyncio.run(
            voice_sarvam.run_sarvam_transcribe(
                wav, api_key="test-key", url=f"http://127.0.0.1:{port}/speech-to-text", model="saaras:v4", mode="codemix"
            )
        )
        assert (rc2, text2) == (4, "")
        assert seen_headers == ["test-key", "test-key"]
    finally:
        srv.shutdown()
        srv.server_close()


def test_stream_sarvam_tts_pcm_chunked() -> None:
    async def _run() -> None:
        pcm_parts = [b"\x01\x00" * 100, b"\x02\x00" * 50]

        async def _handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            head = await reader.readuntil(b"\r\n\r\n")
            assert b"api-subscription-key: test-key" in head
            cl = 0
            for line in head.decode("latin1").splitlines():
                if line.lower().startswith("content-length:"):
                    cl = int(line.split(":", 1)[1].strip())
            body = json.loads((await reader.readexactly(cl)).decode("utf-8"))
            assert body["output_audio_codec"] == "linear16"
            assert body["language_code"] == "te-IN"
            assert body["speech_sample_rate"] == 24000
            writer.write(b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n")
            for p in pcm_parts:
                writer.write(f"{len(p):x}\r\n".encode("ascii") + p + b"\r\n")
            writer.write(b"0\r\n\r\n")
            await writer.drain()
            writer.close()

        srv = await asyncio.start_server(_handler, "127.0.0.1", 0)
        port = srv.sockets[0].getsockname()[1]
        got: list[bytes] = []

        async def _collect(chunk: bytes) -> None:
            got.append(chunk)

        try:
            total = await voice_sarvam.stream_sarvam_tts_pcm(
                "నమస్కారం",
                _collect,
                api_key="test-key",
                host="127.0.0.1",
                port=port,
                use_tls=False,
            )
            assert total == 300
            assert b"".join(got) == b"".join(pcm_parts)
        finally:
            srv.close()
            await srv.wait_closed()

    asyncio.run(_run())


def test_pcm_speaker_sarvam_falls_back_when_no_key(monkeypatch) -> None:
    calls: list[str] = []

    async def _fake_phonon(text: str, _on_chunk, **_kwargs) -> int:
        calls.append(text)
        return 0

    class _FakeStdin:
        def is_closing(self) -> bool:
            return False

        def write(self, _data: bytes) -> None:
            pass

        async def drain(self) -> None:
            pass

    class _FakeProc:
        returncode = None
        pid = 123
        stdin = _FakeStdin()

    async def _fake_spawn(*_args, **_kwargs) -> _FakeProc:
        return _FakeProc()

    import voice_tts

    monkeypatch.setattr(voice_sarvam, "load_sarvam_api_key", lambda: "")
    monkeypatch.setattr(voice_tts, "stream_pcm_http", _fake_phonon)
    sp = PcmSpeaker(provider="sarvam", spawn_fn=_fake_spawn)
    asyncio.run(sp.speak_sentence("Hello fallback"))
    assert calls == ["Hello fallback"]
