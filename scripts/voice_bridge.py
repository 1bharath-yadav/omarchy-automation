"""oa-voice daemon & CLI: Hex dictation + warm agent stdio + chunked Phonon PCM playback."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import signal
import socket
import sys
import time
from pathlib import Path
from typing import Any

from lease_client import touch_lease, wake_lease
from voice_backends import AgentBackend, BackendError, create_backend
from voice_tts import (
    DEFAULT_TTS_HOST,
    DEFAULT_TTS_PORT,
    DEFAULT_TTS_VOICE,
    PcmSpeaker,
    SentenceChunker,
    query_default_sink_mute,
    set_sink_mute,
    terminate_proc,
)

HEARTBEAT_INTERVAL_SEC = 60.0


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


async def _run_hex(*args: str, timeout: float = 10.0) -> tuple[int, str, str]:
    proc = await asyncio.create_subprocess_exec(
        "hex", *args,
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
    """State machine managing IDLE/LISTENING/ABORTING/TRANSCRIBING/THINKING/SPEAKING."""

    def __init__(
        self,
        *,
        backend: AgentBackend | None = None,
        speaker: PcmSpeaker | None = None,
        hex_fn: Any = None,
        sink_query_fn: Any = None,
        sink_mute_fn: Any = None,
        wake_fn: Any = None,
        touch_fn: Any = None,
    ) -> None:
        self.backend = backend
        self.speaker = speaker or PcmSpeaker(
            host=os.environ.get("OA_TTS_HOST", DEFAULT_TTS_HOST),
            port=int(os.environ.get("OA_TTS_PORT", str(DEFAULT_TTS_PORT))),
            voice=os.environ.get("OA_TTS_VOICE", DEFAULT_TTS_VOICE),
        )
        self._hex_fn = hex_fn or _run_hex
        self._sink_query_fn = sink_query_fn or query_default_sink_mute
        self._sink_mute_fn = sink_mute_fn or set_sink_mute
        self._wake_fn = wake_fn or (lambda: asyncio.to_thread(wake_lease))
        self._touch_fn = touch_fn or (lambda: asyncio.to_thread(touch_lease))

        self.state = "IDLE"
        self.turn_id = 0
        self._cmd_lock = asyncio.Lock()
        self._we_muted = False
        self._muted_sink_id: str | None = None
        self._active_turn_task: asyncio.Task[None] | None = None
        self._active_stt_proc: asyncio.subprocess.Process | None = None
        self._bg_tasks: set[asyncio.Task[Any]] = set()
        self.last_metrics: dict[str, Any] = {}

    def _spawn_bg(self, coro: Any) -> None:
        task = asyncio.create_task(coro)
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)

    def _ensure_backend(self) -> AgentBackend:
        if self.backend is None:
            self.backend = create_backend(
                os.environ.get("OA_VOICE_BACKEND", "codex"),
                model=os.environ.get("OA_VOICE_MODEL") or None,
                tools=os.environ.get("OA_VOICE_TOOLS", "none"),
                auto_approve=os.environ.get("OA_VOICE_AUTO_APPROVE", "0").lower() in ("1", "true", "yes"),
            )
        return self.backend

    async def _mute_for_mic(self) -> None:
        if self._we_muted:
            return
        sink_id, already_muted = await self._sink_query_fn()
        if sink_id and not already_muted:
            await self._sink_mute_fn(sink_id, True)
            self._muted_sink_id = sink_id
            self._we_muted = True

    async def _restore_mute(self) -> None:
        if not self._we_muted or not self._muted_sink_id:
            return
        sink_id = self._muted_sink_id
        self._we_muted = False
        self._muted_sink_id = None
        await self._sink_mute_fn(sink_id, False)

    async def _cancel_active_turn(self, *, wait_backend: bool) -> None:
        await self.speaker.abort()
        if self._active_turn_task is not None and not self._active_turn_task.done():
            self._active_turn_task.cancel()
            try:
                await self._active_turn_task
            except (asyncio.CancelledError, BrokenPipeError, OSError):
                pass
        self._active_turn_task = None
        if self.backend is not None:
            if wait_backend:
                await self.backend.interrupt()
            else:
                self._spawn_bg(self.backend.interrupt())

    async def _start_hex(self) -> None:
        rc, _out, err = await self._hex_fn("dictation", "start")
        if rc == 3:
            _log("hex daemon not running (exit 3); starting hex")
            await self._hex_fn("start")
            await asyncio.sleep(0.35)
            rc, _out, err = await self._hex_fn("dictation", "start")
        if rc != 0:
            raise RuntimeError(f"hex dictation start failed (rc={rc}): {err}")

    async def _run_hex_stop(self) -> tuple[int, str]:
        if self._hex_fn is not _run_hex:
            rc, out, _err = await self._hex_fn("dictation", "stop", "--print")
            return rc, out
        proc = await asyncio.create_subprocess_exec(
            "hex", "dictation", "stop", "--print",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        self._active_stt_proc = proc
        try:
            out_b, _err_b = await asyncio.wait_for(proc.communicate(), timeout=20.0)
            return proc.returncode or 0, out_b.decode("utf-8", errors="replace").strip()
        finally:
            if self._active_stt_proc is proc:
                self._active_stt_proc = None

    async def _heartbeat(self, my_turn: int) -> None:
        try:
            while self.turn_id == my_turn and self.state in ("THINKING", "SPEAKING"):
                await asyncio.sleep(HEARTBEAT_INTERVAL_SEC)
                if self.turn_id == my_turn and self.state in ("THINKING", "SPEAKING"):
                    await self._touch_fn()
        except asyncio.CancelledError:
            pass

    async def _run_turn(self, text: str, my_turn: int) -> None:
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
                if self.state == "THINKING":
                    self.state = "SPEAKING"
                await self._touch_fn()

                def _on_first() -> None:
                    nonlocal first_tts_ms
                    if first_tts_ms is None:
                        first_tts_ms = (time.monotonic() - t0) * 1000.0
                    self._spawn_bg(self._restore_mute())

                try:
                    await self.speaker.speak_sentence(sentence, on_first_chunk=_on_first)
                except (BrokenPipeError, ConnectionResetError):
                    break
            if self.turn_id == my_turn:
                await self.speaker.finish()

        tts_task = asyncio.create_task(_tts_consumer())
        try:
            await self._touch_fn()
            async for delta in backend.send_user(text, turn_id=my_turn):
                if self.turn_id != my_turn:
                    return
                if ttft_ms is None:
                    ttft_ms = (time.monotonic() - t0) * 1000.0
                for sent in chunker.feed(delta):
                    await q.put(sent)
            if self.turn_id == my_turn:
                for sent in chunker.flush():
                    await q.put(sent)
            await q.put(None)
            await tts_task
            self.last_metrics = {
                "turn_id": my_turn,
                "agent_ttft_ms": round(ttft_ms, 1) if ttft_ms is not None else None,
                "first_tts_ms": round(first_tts_ms, 1) if first_tts_ms is not None else None,
            }
        except asyncio.CancelledError:
            await self.speaker.abort()
            tts_task.cancel()
            raise
        except (BackendError, OSError, RuntimeError) as exc:
            _log(f"turn {my_turn} error: {exc}")
            await self.speaker.abort()
            tts_task.cancel()
        finally:
            hb.cancel()
            if self.turn_id == my_turn:
                self.state = "IDLE"
                await self._restore_mute()

    async def cmd_start(self) -> dict[str, Any]:
        async with self._cmd_lock:
            if self.state in ("ABORTING", "TRANSCRIBING"):
                return {"ok": True, "state": self.state, "noop": True}
            self.turn_id += 1
            if self.state in ("THINKING", "SPEAKING"):
                self.state = "ABORTING"
                await self._cancel_active_turn(wait_backend=True)
            # Wake warm session and lazy-start backend while user speaks.
            self._spawn_bg(self._wake_fn())
            try:
                backend = self._ensure_backend()
                self._spawn_bg(backend.start())
                await self._mute_for_mic()
                await self._start_hex()
                self.state = "LISTENING"
                return {"ok": True, "state": self.state, "turn_id": self.turn_id}
            except Exception as exc:  # noqa: BLE001
                self.state = "IDLE"
                await self._restore_mute()
                return {"ok": False, "state": self.state, "error": str(exc)}

    async def cmd_stop(self) -> dict[str, Any]:
        async with self._cmd_lock:
            if self.state != "LISTENING":
                return {"ok": True, "state": self.state, "noop": True}
            my_turn = self.turn_id
            self.state = "TRANSCRIBING"
            try:
                rc, text = await self._run_hex_stop()
            except (OSError, TimeoutError) as exc:
                if my_turn == self.turn_id:
                    self.state = "IDLE"
                    await self._restore_mute()
                return {"ok": False, "state": self.state, "error": str(exc)}
            if my_turn != self.turn_id:
                await self._restore_mute()
                return {"ok": True, "state": self.state, "cancelled": True}
            if rc == 4 or not text.strip():
                self.state = "IDLE"
                await self._restore_mute()
                return {"ok": True, "state": self.state, "empty": True}
            if rc != 0:
                self.state = "IDLE"
                await self._restore_mute()
                return {"ok": False, "state": self.state, "error": f"hex stop failed rc={rc}"}
            self.state = "THINKING"
            await self._restore_mute()
            self._active_turn_task = asyncio.create_task(self._run_turn(text, my_turn))
            return {"ok": True, "state": self.state, "turn_id": my_turn, "chars": len(text)}

    async def cmd_interrupt(self) -> dict[str, Any]:
        """Lock-free fast path for Esc x2: silence/cancel immediately, abort backend async."""
        prev = self.state
        if prev == "IDLE":
            return {"ok": True, "state": "IDLE", "noop": True}
        self.turn_id += 1
        self.state = "IDLE"
        if prev in ("LISTENING", "TRANSCRIBING"):
            await terminate_proc(self._active_stt_proc, grace_sec=0.03)
            self._spawn_bg(self._hex_fn("dictation", "cancel"))
        await self._cancel_active_turn(wait_backend=False)
        await self._restore_mute()
        return {"ok": True, "state": "IDLE", "interrupted_from": prev}

    async def cmd_toggle(self) -> dict[str, Any]:
        if self.state == "LISTENING":
            return await self.cmd_stop()
        if self.state in ("IDLE", "THINKING", "SPEAKING"):
            return await self.cmd_start()
        return {"ok": True, "state": self.state, "noop": True}

    def status(self) -> dict[str, Any]:
        return {
            "ok": True,
            "state": self.state,
            "turn_id": self.turn_id,
            "backend": self.backend.name if self.backend else os.environ.get("OA_VOICE_BACKEND", "codex"),
            "muted_by_bridge": self._we_muted,
            "metrics": self.last_metrics,
        }

    async def handle_command(self, cmd: str) -> dict[str, Any]:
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
        return {"ok": False, "error": f"unknown command: {cmd!r}"}

    async def shutdown(self) -> None:
        await self.cmd_interrupt()
        if self.backend is not None:
            await self.backend.close()
        await self._restore_mute()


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
            resp = await bridge.handle_command(str(req.get("cmd") or ""))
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


def _send_cli_cmd(cmd: str, sock_path: Path) -> int:
    if not sock_path.exists():
        print(json.dumps({"ok": False, "error": f"voice socket missing: {sock_path}"}))
        return 1
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as cli:
        cli.settimeout(25.0)
        cli.connect(str(sock_path))
        cli.sendall((json.dumps({"cmd": cmd}) + "\n").encode("utf-8"))
        resp = cli.makefile("r", encoding="utf-8").readline().strip()
        print(resp)
        return 0 if '"ok":true' in resp or '"ok": true' in resp else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="voice_bridge")
    parser.add_argument("action", choices=("serve", "start", "stop", "toggle", "interrupt", "status"))
    parser.add_argument("--socket", type=Path, default=voice_socket_path())
    args = parser.parse_args(argv)
    if args.action == "serve":
        asyncio.run(_serve_async(args.socket))
        return 0
    return _send_cli_cmd(args.action, args.socket)


if __name__ == "__main__":
    raise SystemExit(main())
