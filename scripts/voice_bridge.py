"""oa-voice daemon & CLI: single-stream VAD + headless `hex transcribe` + warm agent + Phonon TTS."""

from __future__ import annotations

import asyncio
import os
import sys
import time
import uuid
from pathlib import Path
from typing import Any

from hud_hub import publish_hud_event
from lease_client import touch_lease, wake_lease
from oa_config import agent_section, cfg_bool, cfg_int, cfg_str, load_config
from safety import evaluate_gate, load_policy
from voice_backends import AgentBackend, BackendError, create_backend
from voice_barge_in import confirm_barge_in, handle_duplex_chunk
from voice_duplex import (
    BargeInMonitor,
    BargeInPolicy,
    detect_aec_source,
    detect_output_is_headset,
    duplex_enabled,
    estimate_heard_text,
)
from voice_hud_gate import HudGateClient, transcribe_and_resolve_gate
from voice_ipc import cli_main, notify_voice_interrupt, voice_socket_path
from voice_self_control import execute_self_command, parse_self_command
from voice_sessions import (
    VoiceSessionStore,
    append_session_turn,
    default_sessions_log_dir,
    recent_session_summary,
)
from voice_stdio import AgentEvent, format_meter
from voice_tts import (
    DEFAULT_TTS_HOST,
    DEFAULT_TTS_PORT,
    DEFAULT_TTS_VOICE,
    PcmSpeaker,
    SentenceChunker,
    play_earcon,
    terminate_proc,
)
from voice_vad import run_hex_transcribe, run_persistent_mic_vad, write_wav_file
from voice_vad_ten import load_default_detector

__all__ = ["VoiceBridge", "main", "notify_voice_interrupt", "voice_socket_path"]

HEARTBEAT_INTERVAL_SEC = 60.0
# Keep the mic continuously listening while the session is open; lease TTL handles idle expiry.
INITIAL_NO_SPEECH_MS: float | None = None
FOLLOWUP_NO_SPEECH_MS: float | None = None
POST_TTS_COOLDOWN_SEC = 0.30
PROCESSING_WATCHDOG_SEC = 30.0
ERROR_RECOVER_SEC = 1.5


def _log(msg: str) -> None:
    print(f"[oa-voice] {msg}", file=sys.stderr, flush=True)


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
        cfg = load_config()
        self.backend = backend
        self.speaker = speaker or PcmSpeaker(
            host=cfg_str(cfg, "tts", "host", DEFAULT_TTS_HOST, env="OA_TTS_HOST"),
            port=cfg_int(cfg, "tts", "port", DEFAULT_TTS_PORT, env="OA_TTS_PORT"),
            voice=cfg_str(cfg, "tts", "voice", DEFAULT_TTS_VOICE, env="OA_TTS_VOICE"),
        )
        self._transcribe_fn = transcribe_fn or run_hex_transcribe
        self._wake_fn = wake_fn or (lambda: asyncio.to_thread(wake_lease))
        self._touch_fn = touch_fn or (lambda: asyncio.to_thread(touch_lease))
        self._hud_enabled = transcribe_fn is None
        self._earcon_enabled = cfg_bool(cfg, "voice", "earcon", True, env="OA_VOICE_EARCON")
        self.state = "IDLE"
        self.turn_id = 0
        self.backend_name = cfg_str(cfg, "voice", "default_backend", "codex", env="OA_VOICE_BACKEND").lower()
        self._session_store = VoiceSessionStore()
        self.session_id = self._session_store.get_active_session_id() or uuid.uuid4().hex[:12]
        if self._hud_enabled:
            self._session_store.set_active_session_id(self.session_id)
        self._gate_client = HudGateClient(turn_id_fn=lambda: self.turn_id)
        self._active_watchdog: asyncio.Timeout | None = None
        self._handoff_note = ""
        self._cmd_lock = asyncio.Lock()
        self._vad = load_default_detector(max_initial_silence_ms=INITIAL_NO_SPEECH_MS)
        self._duplex = BargeInMonitor(
            chunk_ms=float(getattr(self._vad, "chunk_ms", 16.0)),
            preroll_chunks=int(getattr(self._vad, "preroll_chunks", 20)),
        )
        self._duplex_enabled = duplex_enabled()
        self._duck_event = asyncio.Event()
        self._duck_event.set()
        self._completed_sentences: list[str] = []
        self._current_sentence = ""
        self._sentence_start_bytes = 0
        self._duck_snapshot: tuple[list[str], str, int] | None = None
        self._interrupted_heard: dict[int, str] = {}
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

    def _on_backend_event(self, event: AgentEvent) -> None:
        if self._active_watchdog is not None and event.kind in ("tool_start", "text_delta"):
            self._active_watchdog.reschedule(asyncio.get_running_loop().time() + PROCESSING_WATCHDOG_SEC)

    async def _on_backend_approval(self, req_id: str, cmd_str: str) -> bool:
        decision = evaluate_gate(load_policy(), command=cmd_str, text=cmd_str)
        if decision.action == "deny":
            _log(f"gate denied ({decision.reason}): {cmd_str[:120]!r}")
            return False
        if decision.action == "allow":
            return True
        wd = self._active_watchdog
        if wd is not None:
            wd.reschedule(None)  # Pause watchdog while waiting on human decision.
        try:
            return await self._gate_client.request_approval(req_id, cmd_str, turn_id=self.turn_id)
        finally:
            if wd is not None and not wd.expired():
                wd.reschedule(asyncio.get_running_loop().time() + PROCESSING_WATCHDOG_SEC)

    def _ensure_backend(self) -> AgentBackend:
        if self.backend is None:
            cfg = load_config()
            acfg = agent_section(cfg, self.backend_name)
            self.backend = create_backend(
                self.backend_name,
                model=cfg_str(cfg, "voice", "model", "", env="OA_VOICE_MODEL") or None,
                tools=cfg_str(cfg, "voice", "tools", "none", env="OA_VOICE_TOOLS"),
                sandbox=cfg_str(cfg, "voice", "sandbox", "auto", env="OA_VOICE_SANDBOX"),
                auto_approve=cfg_bool(cfg, "voice", "auto_approve", False, env="OA_VOICE_AUTO_APPROVE"),
                fallback=cfg_str(cfg, "voice", "fallback_backend", "omp", env="OA_VOICE_FALLBACK_BACKEND").lower(),
                agent_cfg=acfg,
                oa_session_id=self.session_id,
                on_event=self._on_backend_event,
                on_approval=self._on_backend_approval,
            )
        return self.backend

    async def _ensure_mic_open(self) -> None:
        if self._mic_open and self._mic_task is not None and not self._mic_task.done():
            return
        self._mic_open = True
        if not self._hud_enabled:
            return
        aec_src = detect_aec_source()
        if aec_src:
            _log(f"mic target: {aec_src} (WebRTC AEC3)")
        self._mic_task = asyncio.create_task(
            run_persistent_mic_vad(
                is_open=lambda: self._mic_open,
                is_capturing=lambda: self.state in ("LISTENING", "RECORDING") or self._gate_client.awaiting,
                detector=self._vad,
                on_speech_start=self._on_speech_start,
                on_rms=lambda lvl: self._emit_hud({"t": "rms", "level": lvl, "source": "mic"}),
                on_utterance=self._on_utterance,
                on_no_speech=self._on_no_speech,
                on_duplex_chunk=self._on_duplex_chunk if self._duplex_enabled else None,
                target_source=aec_src,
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

    def _on_duplex_chunk(self, chunk: bytes) -> bool:
        return handle_duplex_chunk(self, chunk)

    async def _confirm_barge_in(self, pcm: bytes, target_turn: int, *, from_speaking: bool) -> None:
        await confirm_barge_in(
            self, pcm, target_turn, from_speaking=from_speaking, followup_no_speech_ms=FOLLOWUP_NO_SPEECH_MS
        )

    def _enter_listening(self, *, timeout_ms: float | None) -> None:
        self._duplex.reset()
        self._duck_snapshot = None
        self._duck_event.set()
        self._vad.reset(max_initial_silence_ms=timeout_ms)
        self._set_state("LISTENING", text="")

    def _on_speech_start(self) -> None:
        if self.state == "LISTENING" and not self._gate_client.awaiting:
            self._set_state("RECORDING", text="")

    def _on_no_speech(self) -> None:
        if self.state == "LISTENING" and not self._gate_client.awaiting:
            self._spawn_bg(self._go_idle())

    def _on_utterance(self, pcm: bytes) -> None:
        if self._gate_client.awaiting:
            self._spawn_bg(transcribe_and_resolve_gate(
                self._gate_client, pcm, turn_id=self.turn_id,
                transcribe_fn=self._transcribe_fn, write_wav_fn=write_wav_file,
            ))
            return
        if self.state not in ("LISTENING", "RECORDING"):
            return
        self.turn_id += 1
        my_turn = self.turn_id
        self._set_state("PROCESSING")
        if self._hud_enabled and self._earcon_enabled:
            self._spawn_bg(play_earcon())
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
            if self._mic_open:
                # Keep the active voice session alive on transient turn errors.
                self._enter_listening(timeout_ms=FOLLOWUP_NO_SPEECH_MS)
            else:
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

        self_cmd = parse_self_command(text)
        if self_cmd is not None:
            # Run detached so close_session/new_session calling cmd_interrupt cannot cancel itself.
            self._active_turn_task = None
            self._spawn_bg(execute_self_command(self, self_cmd))
            return
        # Keep user's transcript visible in the pill until the agent starts streaming text.
        self._set_state("PROCESSING", text=text[:140])
        await self._run_agent_and_tts(text, my_turn, stt_ms=stt_ms)

    async def _run_agent_and_tts(self, text: str, my_turn: int, *, stt_ms: float = 0.0) -> None:
        self._completed_sentences = []
        self._current_sentence = ""
        self._sentence_start_bytes = 0
        self._duck_event.set()
        if hasattr(self.speaker, "reset_turn_counters"):
            self.speaker.reset_turn_counters()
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
                await self._duck_event.wait()
                sentence = await q.get()
                if sentence is None or self.turn_id != my_turn:
                    break
                await self._duck_event.wait()
                if self.turn_id != my_turn:
                    break
                self._current_sentence = sentence
                self._sentence_start_bytes = int(getattr(self.speaker, "bytes_written", 0))
                if self.state == "PROCESSING":
                    self._duplex.reset()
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
                    self._completed_sentences.append(sentence)
                    self._current_sentence = ""
            if self.turn_id == my_turn:
                await self.speaker.finish()

        tts_task = asyncio.create_task(_tts_consumer())
        streamed = ""
        reply_chunks: list[str] = []
        turn_logged = False
        prompt_text = f"[Prior context: {self._handoff_note}]\n{text}" if self._handoff_note else text
        self._handoff_note = ""
        if self._hud_enabled:
            append_session_turn(self.session_id, role="user", text=text, backend=backend.name)
        try:
            await self._touch_fn()
            loop = asyncio.get_running_loop()
            async with asyncio.timeout(PROCESSING_WATCHDOG_SEC) as watchdog:
                self._active_watchdog = watchdog
                async for delta in backend.send_user(prompt_text, turn_id=my_turn):
                    if self.turn_id != my_turn:
                        return
                    watchdog.reschedule(loop.time() + PROCESSING_WATCHDOG_SEC)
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
            self._active_watchdog = None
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
            if self._hud_enabled and reply_chunks and not turn_logged:
                turn_logged = True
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
            heard = self._interrupted_heard.pop(my_turn, None)
            if heard is None:
                heard = estimate_heard_text(
                    self._completed_sentences,
                    self._current_sentence,
                    int(getattr(self.speaker, "bytes_written", 0)) - self._sentence_start_bytes,
                )
            if self._hud_enabled and heard and not turn_logged:
                turn_logged = True
                append_session_turn(
                    self.session_id,
                    role="assistant",
                    text=f"{heard} [interrupted by user]",
                    backend=backend.name,
                    interrupted=True,
                )
            await self.speaker.abort()
            tts_task.cancel()
            raise
        except (BackendError, OSError, RuntimeError, TimeoutError) as exc:
            await self.speaker.abort()
            tts_task.cancel()
            if self.turn_id == my_turn:
                await self._recover_from_error(my_turn, str(exc) or "agent stalled")
        finally:
            self._active_watchdog = None
            hb.cancel()

    async def cmd_start(self) -> dict[str, Any]:
        async with self._cmd_lock:
            self.turn_id += 1
            if self.state in ("PROCESSING", "SPEAKING"):
                await self._cancel_active_turn(wait_backend=True)
            self._spawn_bg(self._wake_fn())
            try:
                headset = await asyncio.to_thread(detect_output_is_headset)
                self._duplex.policy = BargeInPolicy(headset=headset)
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
            if self._hud_enabled:
                self._session_store.set_active_session_id(self.session_id)
            self._handoff_note = ""
            return {"ok": True, "session_id": self.session_id, "backend": self.backend_name}

    async def cmd_switch_backend(self, target: str) -> dict[str, Any]:
        choice = target.strip().lower()
        if choice not in ("codex", "omp", "opencode", "claude"):
            return {"ok": False, "error": f"unknown backend {target!r}; expected codex, omp, opencode, or claude"}
        async with self._cmd_lock:
            await self.cmd_interrupt()
            if self.backend is not None:
                await self.backend.close()
                self.backend = None
            self._handoff_note = recent_session_summary(self.session_id)
            self.backend_name = choice
            return {"ok": True, "backend": choice, "session_id": self.session_id, "handoff": bool(self._handoff_note)}

    async def cmd_resume_session(self, session_id: str) -> dict[str, Any]:
        sid = session_id.strip()
        if not sid or any(ch in sid for ch in ("/", "\\", "..")):
            return {"ok": False, "error": f"invalid session_id {session_id!r}"}
        if not (default_sessions_log_dir() / f"{sid}.jsonl").is_file():
            return {"ok": False, "error": f"session not found: {sid}"}
        async with self._cmd_lock:
            await self.cmd_interrupt()
            if self.backend is not None:
                await self.backend.close()
                self.backend = None
            self.session_id = sid
            if self._hud_enabled:
                self._session_store.set_active_session_id(sid)
            has_native = bool(self._session_store.get_for_session(sid, self.backend_name))
            self._handoff_note = "" if has_native else recent_session_summary(sid)
            return {"ok": True, "session_id": sid, "backend": self.backend_name, "handoff": bool(self._handoff_note)}

    async def shutdown(self) -> None:
        await self.cmd_interrupt()
        if self.backend is not None:
            await self.backend.close()


def main(argv: list[str] | None = None) -> int:
    return cli_main(VoiceBridge, argv)


if __name__ == "__main__":
    raise SystemExit(main())
