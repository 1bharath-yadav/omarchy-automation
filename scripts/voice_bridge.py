"""oa-voice daemon & CLI: single-stream VAD + headless `hex transcribe` + warm agent + Phonon TTS."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import signal
import socket
import sys
import time
import uuid
from pathlib import Path
from typing import Any

from hud_hub import publish_hud_event
from lease_client import touch_lease, wake_lease
from voice_backends import AgentBackend, BackendError, create_backend
from voice_sessions import (
    VoiceSessionStore,
    append_session_turn,
    list_session_logs,
    recent_session_summary,
)
from voice_stdio import format_meter
from voice_tts import (
    DEFAULT_TTS_HOST,
    DEFAULT_TTS_PORT,
    DEFAULT_TTS_VOICE,
    PcmSpeaker,
    SentenceChunker,
    terminate_proc,
)
from voice_vad import SpeechEndpointDetector, run_persistent_mic_vad, write_wav_file

HEARTBEAT_INTERVAL_SEC = 60.0
INITIAL_NO_SPEECH_MS = 12_000.0
FOLLOWUP_NO_SPEECH_MS = 7_000.0
POST_TTS_COOLDOWN_SEC = 0.30
ERROR_RECOVER_SEC = 1.5


def voice_socket_path() -> Path:
    runtime = os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    return Path(runtime) / "oa" / "voice.sock"


def notify_voice_interrupt(*, sock_path: Path | None = None, timeout: float = 0.05) -> bool:
    """Fire-and-forget interrupt sent by AbortWatcher on Esc x2; never raises."""
    target = sock_path or voice_socket_path()
    if not target.exists():
        return False
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as cli:
            cli.settimeout(timeout)
            cli.connect(str(target))
            cli.sendall(b'{"cmd":"interrupt"}\n')
        return True
    except OSError:
        return False


def _log(msg: str) -> None:
    print(f"[oa-voice] {msg}", file=sys.stderr, flush=True)


async def _run_hex_transcribe(wav_path: Path, timeout: float = 20.0) -> tuple[int, str, str]:
    """Headless transcription using Hex's warm model (no UI pill, no History write)."""
    proc = await asyncio.create_subprocess_exec(
        "hex", "transcribe", str(wav_path),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    out, err = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    return (
        proc.returncode or 0,
        out.decode("utf-8", errors="replace").strip(),
        err.decode("utf-8", errors="replace").strip(),
    )


class VoiceBridge:
    """6-state single-source-of-truth FSM: IDLE / LISTENING / RECORDING / PROCESSING / SPEAKING / ERROR."""

    def __init__(
        self,
        *,
        backend: AgentBackend | None = None,
        speaker: PcmSpeaker | None = None,
        transcribe_fn: Any = None,
        wake_fn: Any = None,
        touch_fn: Any = None,
    ) -> None:
        self.backend = backend
        self.speaker = speaker or PcmSpeaker(
            host=os.environ.get("OA_TTS_HOST", DEFAULT_TTS_HOST),
            port=int(os.environ.get("OA_TTS_PORT", str(DEFAULT_TTS_PORT))),
            voice=os.environ.get("OA_TTS_VOICE", DEFAULT_TTS_VOICE),
        )
        self._transcribe_fn = transcribe_fn or _run_hex_transcribe
        self._wake_fn = wake_fn or (lambda: asyncio.to_thread(wake_lease))
        self._touch_fn = touch_fn or (lambda: asyncio.to_thread(touch_lease))
        self._hud_enabled = transcribe_fn is None
        self.state = "IDLE"
        self.turn_id = 0
        self.backend_name = os.environ.get("OA_VOICE_BACKEND", "codex").strip().lower()
        self.session_id = uuid.uuid4().hex[:12]
        self._session_store = VoiceSessionStore()
        self._handoff_note = ""
        self._cmd_lock = asyncio.Lock()
        self._vad = SpeechEndpointDetector(max_initial_silence_ms=INITIAL_NO_SPEECH_MS)
        self._mic_open = False
        self._mic_proc: asyncio.subprocess.Process | None = None
        self._mic_task: asyncio.Task[None] | None = None
        self._active_turn_task: asyncio.Task[None] | None = None
        self._bg_tasks: set[asyncio.Task[Any]] = set()
        self.last_metrics: dict[str, Any] = {}

    def _emit_hud(self, payload: dict[str, Any]) -> None:
        if self._hud_enabled:
            publish_hud_event(payload, timeout=0.03)

    def _set_state(self, new_state: str, *, text: str | None = None, error: str | None = None) -> None:
        self.state = new_state
        msg: dict[str, Any] = {"t": "state", "voice": new_state}
        if text is not None:
            msg["text"] = text
        if error is not None:
            msg["error"] = error
        self._emit_hud(msg)

    def _spawn_bg(self, coro: Any) -> None:
        task = asyncio.create_task(coro)
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)

    def _ensure_backend(self) -> AgentBackend:
        if self.backend is None:
            self.backend = create_backend(
                self.backend_name,
                model=os.environ.get("OA_VOICE_MODEL") or None,
                tools=os.environ.get("OA_VOICE_TOOLS", "none"),
                auto_approve=os.environ.get("OA_VOICE_AUTO_APPROVE", "0").lower() in ("1", "true", "yes"),
            )
        return self.backend

    async def _ensure_mic_open(self) -> None:
        if self._mic_open and self._mic_task is not None and not self._mic_task.done():
            return
        self._mic_open = True
        if not self._hud_enabled:
            return
        self._mic_task = asyncio.create_task(
            run_persistent_mic_vad(
                is_open=lambda: self._mic_open,
                is_capturing=lambda: self.state in ("LISTENING", "RECORDING"),
                detector=self._vad,
                on_speech_start=self._on_speech_start,
                on_rms=lambda lvl: self._emit_hud({"t": "rms", "level": lvl, "source": "mic"}),
                on_utterance=self._on_utterance,
                on_no_speech=self._on_no_speech,
                terminate_fn=terminate_proc,
                proc_holder=lambda p: setattr(self, "_mic_proc", p),
            )
        )

    async def _close_mic(self) -> None:
        self._mic_open = False
        proc = self._mic_proc
        task = self._mic_task
        self._mic_proc = None
        self._mic_task = None
        if proc is not None:
            await terminate_proc(proc, grace_sec=0.05)
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, OSError):
                pass
        self._emit_hud({"t": "rms", "level": 0.0, "source": "mic"})

    def _enter_listening(self, *, timeout_ms: float) -> None:
        self._vad.reset(max_initial_silence_ms=timeout_ms)
        self._set_state("LISTENING", text="")

    def _on_speech_start(self) -> None:
        if self.state == "LISTENING":
            self._set_state("RECORDING", text="")

    def _on_no_speech(self) -> None:
        if self.state == "LISTENING":
            self._spawn_bg(self._go_idle())

    def _on_utterance(self, pcm: bytes) -> None:
        if self.state not in ("LISTENING", "RECORDING"):
            return
        self.turn_id += 1
        my_turn = self.turn_id
        self._set_state("PROCESSING")
        self._active_turn_task = asyncio.create_task(self._process_utterance(pcm, my_turn))

    async def _go_idle(self) -> None:
        async with self._cmd_lock:
            self.turn_id += 1
            await self._cancel_active_turn(wait_backend=False)
            await self._close_mic()
            self._set_state("IDLE", text="")

    async def _recover_from_error(self, my_turn: int, msg: str) -> None:
        _log(f"error turn {my_turn}: {msg}")
        self._set_state("ERROR", text=msg[:120], error=msg[:120])
        await asyncio.sleep(ERROR_RECOVER_SEC)
        if self.turn_id == my_turn and self.state == "ERROR":
            await self._go_idle()

    async def _cancel_active_turn(self, *, wait_backend: bool) -> None:
        await self.speaker.abort()
        task = self._active_turn_task
        self._active_turn_task = None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, BrokenPipeError, OSError):
                pass
        if self.backend is not None:
            if wait_backend:
                await self.backend.interrupt()
            else:
                self._spawn_bg(self.backend.interrupt())

    async def _heartbeat(self, my_turn: int) -> None:
        try:
            while self.turn_id == my_turn and self.state in ("PROCESSING", "SPEAKING"):
                await asyncio.sleep(HEARTBEAT_INTERVAL_SEC)
                if self.turn_id == my_turn and self.state in ("PROCESSING", "SPEAKING"):
                    await self._touch_fn()
        except asyncio.CancelledError:
            pass

    async def _process_utterance(self, pcm: bytes, my_turn: int) -> None:
        wav_path = Path(f"/dev/shm/oa-utt-{os.getpid()}-{my_turn}.wav")
        try:
            await asyncio.to_thread(write_wav_file, pcm, wav_path)
            t0 = time.monotonic()
            rc, text, err = await self._transcribe_fn(wav_path)
            stt_ms = (time.monotonic() - t0) * 1000.0
        except asyncio.CancelledError:
            raise
        except (OSError, TimeoutError) as exc:
            if self.turn_id == my_turn:
                await self._recover_from_error(my_turn, f"STT failed: {exc}")
            return
        finally:
            wav_path.unlink(missing_ok=True)

        if self.turn_id != my_turn:
            return
        if rc == 4 or not text.strip():
            self._enter_listening(timeout_ms=FOLLOWUP_NO_SPEECH_MS)
            return
        if rc != 0:
            await self._recover_from_error(my_turn, err or f"hex transcribe rc={rc}")
            return

        # Keep user's transcript visible in the pill until the agent starts streaming text.
        self._set_state("PROCESSING", text=text[:140])
        await self._run_agent_and_tts(text, my_turn, stt_ms=stt_ms)

    async def _run_agent_and_tts(self, text: str, my_turn: int, *, stt_ms: float = 0.0) -> None:
        backend = self._ensure_backend()
        chunker = SentenceChunker()
        hb = asyncio.create_task(self._heartbeat(my_turn))
        t0 = time.monotonic()
        ttft_ms: float | None = None
        first_tts_ms: float | None = None
        q: asyncio.Queue[str | None] = asyncio.Queue()

        async def _tts_consumer() -> None:
            nonlocal first_tts_ms
            while True:
                sentence = await q.get()
                if sentence is None or self.turn_id != my_turn:
                    break
                if self.state == "PROCESSING":
                    self._set_state("SPEAKING", text=sentence[:140])
                await self._touch_fn()

                def _on_first() -> None:
                    nonlocal first_tts_ms
                    if first_tts_ms is None:
                        first_tts_ms = (time.monotonic() - t0) * 1000.0

                try:
                    self._emit_hud({"t": "state", "voice": "SPEAKING", "text": sentence[:140]})
                    await self.speaker.speak_sentence(
                        sentence,
                        on_first_chunk=_on_first,
                        on_rms=lambda lvl: self._emit_hud({"t": "rms", "level": lvl, "source": "tts"}),
                    )
                except TypeError:
                    await self.speaker.speak_sentence(sentence, on_first_chunk=_on_first)
                except (BrokenPipeError, ConnectionResetError):
                    break
            if self.turn_id == my_turn:
                await self.speaker.finish()

        tts_task = asyncio.create_task(_tts_consumer())
        streamed = ""
        reply_chunks: list[str] = []
        prompt_text = f"[Prior context: {self._handoff_note}]\n{text}" if self._handoff_note else text
        self._handoff_note = ""
        if self._hud_enabled:
            append_session_turn(self.session_id, role="user", text=text, backend=backend.name)
        try:
            await self._touch_fn()
            async for delta in backend.send_user(prompt_text, turn_id=my_turn):
                if self.turn_id != my_turn:
                    return
                if ttft_ms is None:
                    ttft_ms = (time.monotonic() - t0) * 1000.0
                reply_chunks.append(delta)
                streamed = (streamed + delta)[-140:]
                self._emit_hud({
                    "t": "state",
                    "voice": "SPEAKING" if self.state == "SPEAKING" else "PROCESSING",
                    "text": streamed,
                })
                for sent in chunker.feed(delta):
                    await q.put(sent)
            if self.turn_id == my_turn:
                for sent in chunker.flush():
                    await q.put(sent)
            await q.put(None)
            await tts_task
            self.last_metrics = {
                "turn_id": my_turn,
                "stt_ms": round(stt_ms, 1),
                "agent_ttft_ms": round(ttft_ms, 1) if ttft_ms is not None else None,
                "first_tts_ms": round(first_tts_ms, 1) if first_tts_ms is not None else None,
                "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 1),
            }
            meter_line = format_meter(self.last_metrics)
            if meter_line:
                self._emit_hud({"t": "meter", "text": meter_line, **self.last_metrics})
            if self._hud_enabled and reply_chunks:
                append_session_turn(
                    self.session_id,
                    role="assistant",
                    text="".join(reply_chunks).strip(),
                    backend=backend.name,
                    latency_ms=self.last_metrics["elapsed_ms"],
                )
            if self.turn_id == my_turn:
                await asyncio.sleep(POST_TTS_COOLDOWN_SEC)
                if self.turn_id == my_turn and self._mic_open:
                    self._enter_listening(timeout_ms=FOLLOWUP_NO_SPEECH_MS)
                elif self.turn_id == my_turn:
                    self._set_state("IDLE", text="")
        except asyncio.CancelledError:
            await self.speaker.abort()
            tts_task.cancel()
            raise
        except (BackendError, OSError, RuntimeError) as exc:
            await self.speaker.abort()
            tts_task.cancel()
            if self.turn_id == my_turn:
                await self._recover_from_error(my_turn, str(exc))
        finally:
            hb.cancel()

    async def cmd_start(self) -> dict[str, Any]:
        async with self._cmd_lock:
            self.turn_id += 1
            if self.state in ("PROCESSING", "SPEAKING"):
                await self._cancel_active_turn(wait_backend=True)
            self._spawn_bg(self._wake_fn())
            try:
                backend = self._ensure_backend()
                self._spawn_bg(backend.start())
                await self._ensure_mic_open()
                self._enter_listening(timeout_ms=INITIAL_NO_SPEECH_MS)
                return {"ok": True, "state": self.state, "turn_id": self.turn_id}
            except Exception as exc:  # noqa: BLE001
                await self._close_mic()
                self._set_state("IDLE", text="")
                return {"ok": False, "state": self.state, "error": str(exc)}

    async def cmd_stop(self) -> dict[str, Any]:
        # With automatic VAD endpointing, manual stop closes cleanly back to IDLE.
        await self._go_idle()
        return {"ok": True, "state": self.state}

    async def cmd_interrupt(self) -> dict[str, Any]:
        """Lock-free fast path for Esc x2 / session close: stop audio & abort turn immediately."""
        prev = self.state
        if prev == "IDLE" and not self._mic_open:
            return {"ok": True, "state": "IDLE", "noop": True}
        self.turn_id += 1
        await self._cancel_active_turn(wait_backend=False)
        await self._close_mic()
        self._set_state("IDLE", text="")
        return {"ok": True, "state": "IDLE", "interrupted_from": prev}

    async def cmd_toggle(self) -> dict[str, Any]:
        if self.state == "IDLE":
            return await self.cmd_start()
        return await self.cmd_interrupt()

    def status(self) -> dict[str, Any]:
        return {
            "ok": True,
            "state": self.state,
            "turn_id": self.turn_id,
            "session_id": self.session_id,
            "mic_open": self._mic_open,
            "backend": self.backend.name if self.backend else self.backend_name,
            "metrics": self.last_metrics,
        }

    async def cmd_new_session(self) -> dict[str, Any]:
        async with self._cmd_lock:
            await self.cmd_interrupt()
            if self.backend is not None:
                await self.backend.close()
                self.backend = None
            self._session_store.clear(self.backend_name)
            self.session_id = uuid.uuid4().hex[:12]
            self._handoff_note = ""
            return {"ok": True, "session_id": self.session_id, "backend": self.backend_name}

    async def cmd_switch_backend(self, target: str) -> dict[str, Any]:
        choice = target.strip().lower()
        if choice not in ("codex", "omp", "claude"):
            return {"ok": False, "error": f"unknown backend {target!r}; expected codex, omp, or claude"}
        async with self._cmd_lock:
            await self.cmd_interrupt()
            if self.backend is not None:
                await self.backend.close()
                self.backend = None
            self._handoff_note = recent_session_summary(self.session_id)
            self.backend_name = choice
            return {"ok": True, "backend": choice, "session_id": self.session_id, "handoff": bool(self._handoff_note)}

    async def handle_command(self, cmd: str, *, arg: str = "") -> dict[str, Any]:
        c = cmd.strip().lower()
        if c == "start":
            return await self.cmd_start()
        if c == "stop":
            return await self.cmd_stop()
        if c == "toggle":
            return await self.cmd_toggle()
        if c == "interrupt":
            return await self.cmd_interrupt()
        if c == "status":
            return self.status()
        if c == "new":
            return await self.cmd_new_session()
        if c == "switch":
            return await self.cmd_switch_backend(arg)
        if c == "sessions":
            return {"ok": True, "sessions": list_session_logs()}
        return {"ok": False, "error": f"unknown command: {cmd!r}"}

    async def shutdown(self) -> None:
        await self.cmd_interrupt()
        if self.backend is not None:
            await self.backend.close()


async def _serve_async(sock_path: Path) -> None:
    sock_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    sock_path.unlink(missing_ok=True)
    bridge = VoiceBridge()
    stop_event = asyncio.Event()

    async def _client(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            raw = await asyncio.wait_for(reader.readline(), timeout=5.0)
            if not raw:
                return
            req = json.loads(raw.decode("utf-8"))
            resp = await bridge.handle_command(str(req.get("cmd") or ""), arg=str(req.get("arg") or ""))
            writer.write((json.dumps(resp, separators=(",", ":")) + "\n").encode("utf-8"))
            await writer.drain()
        except (OSError, TimeoutError, json.JSONDecodeError, ValueError) as exc:
            try:
                writer.write((json.dumps({"ok": False, "error": str(exc)}) + "\n").encode("utf-8"))
                await writer.drain()
            except OSError:
                pass
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except OSError:
                pass

    server = await asyncio.start_unix_server(_client, path=str(sock_path))
    os.chmod(sock_path, 0o600)
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop_event.set)
    try:
        await stop_event.wait()
    finally:
        server.close()
        await server.wait_closed()
        await bridge.shutdown()
        sock_path.unlink(missing_ok=True)


def _send_cli_cmd(cmd: str, sock_path: Path, *, arg: str = "") -> int:
    if not sock_path.exists():
        print(json.dumps({"ok": False, "error": f"voice socket missing: {sock_path}"}))
        return 1
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as cli:
        cli.settimeout(25.0)
        cli.connect(str(sock_path))
        payload: dict[str, str] = {"cmd": cmd}
        if arg:
            payload["arg"] = arg
        cli.sendall((json.dumps(payload) + "\n").encode("utf-8"))
        resp = cli.makefile("r", encoding="utf-8").readline().strip()
        print(resp)
        return 0 if '"ok":true' in resp or '"ok": true' in resp else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="voice_bridge")
    parser.add_argument("action", choices=("serve", "start", "stop", "toggle", "interrupt", "status", "new", "sessions", "switch"))
    parser.add_argument("arg", nargs="?", default="")
    parser.add_argument("--socket", type=Path, default=voice_socket_path())
    args = parser.parse_args(argv)
    if args.action == "serve":
        asyncio.run(_serve_async(args.socket))
        return 0
    return _send_cli_cmd(args.action, args.socket, arg=args.arg)


if __name__ == "__main__":
    raise SystemExit(main())
