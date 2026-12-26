"""oa-voice daemon & CLI: single-stream Silero VAD + Hex/Sarvam STT + warm agent pool + Phonon/Sarvam TTS."""

from __future__ import annotations

import asyncio
import collections
import os
import sys
import time
import uuid
from pathlib import Path
from typing import Any

from lease_client import touch_lease, wake_lease
from oa_config import agent_section, cfg_bool, cfg_int, cfg_str, load_config
from safety import evaluate_gate, load_policy
from voice_backends import AgentBackend, BackendError, create_backend
from voice_barge_in import confirm_barge_in, handle_duplex_chunk
from voice_duplex import (
    BargeInMonitor,
    BargeInPolicy,
    detect_output_is_headset,
    duplex_enabled,
    estimate_heard_text,
)
from voice_hud_gate import HudGateClient, transcribe_and_resolve_gate
from voice_ipc import cli_main, notify_voice_interrupt, voice_socket_path
from voice_panel_client import (
    HudEventWriter,
    build_sessions_panel_event,
    listen_panel_replies,
    open_panel_event,
)
from voice_sarvam import (
    DEFAULT_SARVAM_TTS_LANG,
    DEFAULT_SARVAM_TTS_MODEL,
    load_sarvam_api_key,
    run_sarvam_transcribe,
)
from voice_self_control import execute_self_command, parse_pending_confirm, parse_self_command
from voice_sessions import (
    VoiceSessionStore,
    append_session_turn,
    default_sessions_log_dir,
    match_best_session,
    rank_session_matches,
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
from voice_vad_silero import load_default_detector
from warm_pool import agent_allowed, load_warm_policy, warm_agents

__all__ = ["VoiceBridge", "main", "notify_voice_interrupt", "voice_socket_path"]

HEARTBEAT_INTERVAL_SEC = 60.0
# Keep the mic continuously listening while the session is open; lease TTL handles idle expiry.
INITIAL_NO_SPEECH_MS: float | None = None
FOLLOWUP_NO_SPEECH_MS: float | None = None
POST_TTS_COOLDOWN_SEC = 0.30
DEFAULT_TRANSCRIPT_WAIT_SEC = 3.0
PROCESSING_WATCHDOG_SEC = 45.0
TOOL_WATCHDOG_SEC = 90.0
ERROR_RECOVER_SEC = 1.5
PENDING_PANEL_TTL_SEC = 20.0
_STATE_DEFAULT_PHASE = {
    "IDLE": "idle",
    "LISTENING": "listening",
    "RECORDING": "recording",
    "PROCESSING": "thinking",
    "SPEAKING": "speaking",
    "ERROR": "error",
}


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
        transcript_wait_sec: float | None = None,
    ) -> None:
        cfg = load_config()
        self.backend = backend
        self.speaker = speaker or PcmSpeaker(
            host=cfg_str(cfg, "tts", "host", DEFAULT_TTS_HOST, env="OA_TTS_HOST"),
            port=cfg_int(cfg, "tts", "port", DEFAULT_TTS_PORT, env="OA_TTS_PORT"),
            voice=cfg_str(cfg, "tts", "voice", DEFAULT_TTS_VOICE, env="OA_TTS_VOICE"),
            provider=cfg_str(cfg, "tts", "provider", "phonon", env="OA_TTS_PROVIDER"),
            sarvam_model=cfg_str(cfg, "tts", "sarvam_model", DEFAULT_SARVAM_TTS_MODEL, env="SARVAM_TTS_MODEL"),
            sarvam_language_code=cfg_str(cfg, "tts", "sarvam_language_code", DEFAULT_SARVAM_TTS_LANG, env="SARVAM_TTS_LANGUAGE"),
            sarvam_speaker=cfg_str(cfg, "tts", "sarvam_speaker", "", env="SARVAM_TTS_SPEAKER"),
        )
        self.stt_provider = cfg_str(cfg, "voice", "stt_provider", "hex", env="OA_STT_PROVIDER").strip().lower()
        if transcribe_fn is not None:
            self._transcribe_fn = transcribe_fn
        elif self.stt_provider == "sarvam":
            async def _sarvam_with_fallback(wav_path: Path, timeout: float = 20.0) -> tuple[int, str, str]:
                if not load_sarvam_api_key():
                    _log("SARVAM_API_KEY missing; falling back to local Hex STT")
                    return await run_hex_transcribe(wav_path, timeout=timeout)
                rc, text, err = await run_sarvam_transcribe(wav_path, timeout=timeout)
                if rc not in (0, 4):
                    _log(f"Sarvam STT failed ({err[:100]}); falling back to local Hex STT")
                    return await run_hex_transcribe(wav_path, timeout=timeout)
                return rc, text, err

            self._transcribe_fn = _sarvam_with_fallback
        else:
            self._transcribe_fn = run_hex_transcribe
        self._wake_fn = wake_fn or (lambda: asyncio.to_thread(wake_lease))
        self._touch_fn = touch_fn or (lambda: asyncio.to_thread(touch_lease))
        self._hud_enabled = transcribe_fn is None
        self._hud_writer = HudEventWriter()
        self._earcon_enabled = cfg_bool(cfg, "voice", "earcon", False, env="OA_VOICE_EARCON")
        if transcript_wait_sec is None:
            raw_wait = os.environ.get("OA_TRANSCRIPT_WAIT_SEC")
            if raw_wait is None:
                voice_sec = cfg.get("voice") if isinstance(cfg, dict) else None
                raw_wait = voice_sec.get("transcript_wait_sec", DEFAULT_TRANSCRIPT_WAIT_SEC) if isinstance(voice_sec, dict) else DEFAULT_TRANSCRIPT_WAIT_SEC
            try:
                transcript_wait_sec = float(raw_wait)
            except (TypeError, ValueError):
                transcript_wait_sec = DEFAULT_TRANSCRIPT_WAIT_SEC
        self.transcript_wait_sec = max(0.0, min(15.0, float(transcript_wait_sec)))
        self._buffered_transcript_parts: list[str] = []
        self._buffered_stt_ms = 0.0
        self._transcript_flush_task: asyncio.Task[None] | None = None
        self.state = "IDLE"
        self.phase = "idle"
        self.ducked = False
        self.turn_id = 0
        self._hud_epoch = uuid.uuid4().hex[:8]
        self._hud_seq = 0
        self._tool_active = False
        self._interrupt_seq = 0
        self._duplex_probed_vad = False
        self._pending_panel_prompt: dict[str, Any] | None = None
        self._panel_listener_task: asyncio.Task[None] | None = None
        self._panel_running = True
        self.backend_name = cfg_str(cfg, "voice", "default_backend", "omp", env="OA_VOICE_BACKEND").lower()
        self._session_store = VoiceSessionStore()
        self.session_id = self._session_store.get_active_session_id() or uuid.uuid4().hex[:12]
        if self._hud_enabled:
            self._session_store.set_active_session_id(self.session_id)
        self._gate_client = HudGateClient(turn_id_fn=lambda: self.turn_id)
        self._active_watchdog: asyncio.Timeout | None = None
        self._handoff_note = ""
        self._warm_backends: dict[str, AgentBackend] = {}
        self._prewarm_lock = asyncio.Lock()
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
        self._last_response = ""
        self._pending_queue: collections.deque[str] = collections.deque(maxlen=3)
        self._duck_snapshot: tuple[list[str], str, int] | None = None
        self._interrupted_heard: dict[int, str] = {}
        self._mic_open = False
        self._mic_proc: asyncio.subprocess.Process | None = None
        self._mic_task: asyncio.Task[None] | None = None
        self._active_turn_task: asyncio.Task[None] | None = None
        self._bg_tasks: set[asyncio.Task[Any]] = set()
        self.last_metrics: dict[str, Any] = {}

    def _emit_hud(self, payload: dict[str, Any], *, coalesce: bool = False) -> None:
        if self._hud_enabled:
            self._hud_writer.emit(payload, coalesce=coalesce)

    def _emit_current_state(self, *, text: str | None = None, error: str | None = None, coalesce: bool = False) -> None:
        self._hud_seq += 1
        msg: dict[str, Any] = {
            "t": "state",
            "voice": self.state,
            "phase": self.phase,
            "ducked": self.ducked,
            "turn_id": self.turn_id,
            "queued_count": len(self._pending_queue),
            "epoch": self._hud_epoch,
            "seq": self._hud_seq,
        }
        if text is not None:
            msg["text"] = text
        if error is not None:
            msg["error"] = error
        if coalesce:
            try:
                self._emit_hud(msg, coalesce=True)
            except TypeError:
                self._emit_hud(msg)
        else:
            self._emit_hud(msg)

    def _set_state(
        self,
        new_state: str,
        *,
        phase: str | None = None,
        ducked: bool | None = None,
        text: str | None = None,
        error: str | None = None,
    ) -> None:
        self.state = new_state
        self.phase = phase if phase is not None else _STATE_DEFAULT_PHASE.get(new_state, "idle")
        if ducked is not None:
            self.ducked = bool(ducked)
        elif new_state in ("IDLE", "LISTENING", "RECORDING", "ERROR"):
            self.ducked = False
        self._emit_current_state(text=text, error=error)

    def _spawn_bg(self, coro: Any) -> None:
        task = asyncio.create_task(coro)
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)

    def _on_backend_event(self, event: AgentEvent) -> None:
        if event.kind == "tool_start":
            self._tool_active = True
            if self._active_watchdog is not None:
                self._active_watchdog.reschedule(asyncio.get_running_loop().time() + TOOL_WATCHDOG_SEC)
            if self.state == "PROCESSING" and self.phase != "tool_running":
                self.phase = "tool_running"
                self._emit_current_state()
        elif event.kind == "text_delta":
            self._tool_active = False
            if self._active_watchdog is not None:
                self._active_watchdog.reschedule(asyncio.get_running_loop().time() + PROCESSING_WATCHDOG_SEC)
            if self.state == "PROCESSING" and self.phase != "thinking":
                self.phase = "thinking"
                self._emit_current_state()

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

    def _build_backend(self, name: str) -> AgentBackend:
        cfg = load_config()
        acfg = agent_section(cfg, name)
        return create_backend(
            name,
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

    def _ensure_backend(self) -> AgentBackend:
        if self.backend is None:
            pooled = self._warm_backends.get(self.backend_name)
            if pooled is not None:
                self.backend = pooled
            else:
                self.backend = self._build_backend(self.backend_name)
        return self.backend

    async def prewarm_configured_agents(self) -> list[str]:
        """Start every agent marked 'warm' in [warm] and keep it loaded for instant turns."""
        async with self._prewarm_lock:
            policy = load_warm_policy()
            warmed: list[str] = []
            for name in warm_agents(policy):
                if name in self._warm_backends:
                    warmed.append(name)
                    continue
                be = self.backend if (self.backend is not None and self.backend.name == name) else self._build_backend(name)
                try:
                    await be.start()
                    self._warm_backends[name] = be
                    if self.backend is None and name == self.backend_name:
                        self.backend = be
                    warmed.append(name)
                    _log(f"warmed agent: {name}")
                except Exception as exc:  # noqa: BLE001
                    _log(f"prewarm failed ({name}): {exc}")
            return warmed

    async def _ensure_mic_open(self) -> None:
        if self._mic_open and self._mic_task is not None and not self._mic_task.done():
            return
        self._mic_open = True
        if not self._hud_enabled:
            return
        self._mic_task = asyncio.create_task(
            run_persistent_mic_vad(
                is_open=lambda: self._mic_open,
                is_capturing=lambda: (
                    self._gate_client.awaiting
                    or self.state == "LISTENING"
                    or (self.state == "RECORDING" and self.phase != "transcribing")
                ),
                detector=self._vad,
                on_speech_start=self._on_speech_start,
                on_speech_cancel=self._on_speech_cancel,
                on_rms=lambda lvl: self._emit_hud({"t": "rms", "level": lvl, "source": "mic"}),
                on_utterance=self._on_utterance,
                on_no_speech=self._on_no_speech,
                on_duplex_chunk=self._on_duplex_chunk if self._duplex_enabled else None,
                target_source=None,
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
        self._tool_active = False
        self._duck_event.set()
        self._vad.reset(max_initial_silence_ms=timeout_ms)
        self._set_state("LISTENING", phase="listening", ducked=False, text="")

    def _cancel_transcript_flush(self, *, clear_buffer: bool = False) -> None:
        task = self._transcript_flush_task
        self._transcript_flush_task = None
        if task is not None and not task.done():
            task.cancel()
        if clear_buffer:
            self._buffered_transcript_parts.clear()
            self._buffered_stt_ms = 0.0

    def _schedule_transcript_flush(self, my_turn: int) -> None:
        self._cancel_transcript_flush(clear_buffer=False)
        self._transcript_flush_task = asyncio.create_task(self._flush_buffered_transcript(my_turn))

    async def _flush_buffered_transcript(self, my_turn: int) -> None:
        try:
            await asyncio.sleep(self.transcript_wait_sec)
        except asyncio.CancelledError:
            return
        if self.turn_id != my_turn or not self._buffered_transcript_parts:
            return
        if self.state != "LISTENING":
            return
        combined = " ".join(p for p in self._buffered_transcript_parts if p).strip()
        stt_ms = self._buffered_stt_ms
        self._buffered_transcript_parts.clear()
        self._buffered_stt_ms = 0.0
        self._transcript_flush_task = None
        if not combined:
            return
        self._set_state("PROCESSING", phase="thinking", ducked=False, text=combined[:140])
        self._active_turn_task = asyncio.create_task(self._run_agent_and_tts(combined, my_turn, stt_ms=stt_ms))

    def _on_speech_start(self) -> None:
        if self.state == "LISTENING" and not self._gate_client.awaiting:
            # Pause the 3s transcript continuation timer if the user keeps speaking.
            self._cancel_transcript_flush(clear_buffer=False)
            self._set_state("RECORDING", phase="recording", ducked=False, text="")

    def _on_speech_cancel(self) -> None:
        # Return from RECORDING back to LISTENING when a short noise blip is discarded.
        if self.state == "RECORDING" and self.phase == "recording" and not self._gate_client.awaiting:
            if self._buffered_transcript_parts:
                preview = " ".join(self._buffered_transcript_parts)
                self._set_state("LISTENING", phase="listening", ducked=False, text=preview[:140])
                self._schedule_transcript_flush(self.turn_id)
            else:
                self._set_state("LISTENING", phase="listening", ducked=False, text="")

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
        # Stay in RECORDING/transcribing until hex confirms real speech (no comet flash on rc=4 blips).
        self._set_state("RECORDING", phase="transcribing", ducked=False)
        self._active_turn_task = asyncio.create_task(self._process_utterance(pcm, my_turn))

    async def _go_idle(self) -> None:
        async with self._cmd_lock:
            self.turn_id += 1
            self._cancel_transcript_flush(clear_buffer=True)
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
            _log(f"stt turn {my_turn}: empty (rc={rc}, {stt_ms:.0f}ms)")
            if self._buffered_transcript_parts:
                preview = " ".join(self._buffered_transcript_parts)
                self._set_state("LISTENING", phase="listening", ducked=False, text=preview[:140])
                self._schedule_transcript_flush(my_turn)
            else:
                self._enter_listening(timeout_ms=FOLLOWUP_NO_SPEECH_MS)
            return
        if rc != 0:
            _log(f"stt turn {my_turn}: error rc={rc} ({stt_ms:.0f}ms): {err[:120]}")
            await self._recover_from_error(my_turn, err or f"hex transcribe rc={rc}")
            return
        _log(f"stt turn {my_turn}: {stt_ms:.0f}ms {text[:120]!r}")
        if self._hud_enabled and self._earcon_enabled:
            self._spawn_bg(play_earcon())

        pending = self._pending_panel_prompt
        if pending is not None:
            if time.monotonic() <= float(pending.get("expires_at", 0.0)):
                ans = parse_pending_confirm(text)
                if ans is True:
                    self._pending_panel_prompt = None
                    self._active_turn_task = None
                    await self.open_sessions_panel(query=str(pending.get("query") or ""))
                    return
                if ans is False:
                    self._pending_panel_prompt = None
                    self._enter_listening(timeout_ms=FOLLOWUP_NO_SPEECH_MS)
                    return
            else:
                self._pending_panel_prompt = None

        self_cmd = parse_self_command(text)
        if self_cmd is not None:
            # Run detached so close_session/new_session calling cmd_interrupt cannot cancel itself.
            self._cancel_transcript_flush(clear_buffer=True)
            self._active_turn_task = None
            self._spawn_bg(execute_self_command(self, self_cmd))
            return
        if self.transcript_wait_sec > 0.0:
            # Wait briefly so the user can finish adding more words before dispatching to the agent.
            self._buffered_transcript_parts.append(text.strip())
            self._buffered_stt_ms += stt_ms
            combined_preview = " ".join(self._buffered_transcript_parts)
            self._vad.reset(max_initial_silence_ms=FOLLOWUP_NO_SPEECH_MS)
            self._set_state("LISTENING", phase="listening", ducked=False, text=combined_preview[:140])
            self._active_turn_task = None
            self._schedule_transcript_flush(my_turn)
            return
        # Show the fresh user transcript immediately as soon as STT finishes (text-only shine runs while working).
        self._set_state("PROCESSING", phase="thinking", ducked=False, text=text[:140])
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
                if self.state != "SPEAKING":
                    self._duplex.reset()
                    self._set_state("SPEAKING", text=sentence[:400])
                else:
                    self.phase = "speaking"
                    self._emit_current_state(text=sentence[:400])
                await self._touch_fn()

                def _on_first() -> None:
                    nonlocal first_tts_ms
                    if first_tts_ms is None:
                        first_tts_ms = (time.monotonic() - t0) * 1000.0

                try:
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
                    # Keep the user transcript shimmering steadily during PROCESSING (zero FBO thrash).
                    # _tts_consumer owns displayText once the first speakable sentence starts.
                    for sent in chunker.feed(delta):
                        await q.put(sent)
            self._active_watchdog = None
            if self.turn_id == my_turn:
                for sent in chunker.flush():
                    await q.put(sent)
            self._duck_event.set()
            await q.put(None)
            await tts_task
            self.last_metrics = {
                "turn_id": my_turn,
                "stt_ms": round(stt_ms, 1),
                "agent_ttft_ms": round(ttft_ms, 1) if ttft_ms is not None else None,
                "first_tts_ms": round(first_tts_ms, 1) if first_tts_ms is not None else None,
                "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 1),
            }
            _log(
                f"turn {my_turn} done: stt={self.last_metrics['stt_ms']}ms "
                f"ttft={self.last_metrics['agent_ttft_ms']}ms "
                f"first_tts={self.last_metrics['first_tts_ms']}ms "
                f"total={self.last_metrics['elapsed_ms']}ms"
            )
            # Keep metrics in self.last_metrics / logs; do not show stt/tts timings in the text pill.
            _ = format_meter(self.last_metrics)
            if reply_chunks:
                full_reply = "".join(reply_chunks).strip()
                if full_reply:
                    self._last_response = full_reply[-400:]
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
                if self._pending_queue:
                    queued_text = "\n".join(self._pending_queue)
                    self._pending_queue.clear()
                    self.turn_id += 1
                    next_turn = self.turn_id
                    self._set_state("PROCESSING", phase="thinking", ducked=False, text=queued_text[:140])
                    self._active_turn_task = asyncio.create_task(self._run_agent_and_tts(queued_text, next_turn))
                    return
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
            try:
                await tts_task
            except (asyncio.CancelledError, BrokenPipeError, ConnectionResetError, OSError):
                pass
            if self.backend is not None:
                try:
                    await asyncio.wait_for(self.backend.interrupt(), timeout=2.0)
                except TimeoutError:
                    # Backend stayed wedged past abort timeout — kill it so the next turn starts clean.
                    _log(f"turn {my_turn}: backend interrupt timed out; closing hung backend process")
                    try:
                        await self.backend.close()
                    except (BackendError, OSError, TimeoutError):
                        pass
                except (BackendError, OSError):
                    pass
            if self.turn_id == my_turn:
                await self._recover_from_error(my_turn, str(exc) or "agent stalled")
        finally:
            self._active_watchdog = None
            self._duck_event.set()
            hb.cancel()

    async def _reset_turn(self, *, next_state: str = "LISTENING", wait_backend: bool = False) -> None:
        """Soft reset: abort active turn/audio, unblock _duck_event, keep pw-record open."""
        self.turn_id += 1
        self._cancel_transcript_flush(clear_buffer=True)
        self._pending_panel_prompt = None
        self._pending_queue.clear()
        self._duplex.reset()
        self._duck_snapshot = None
        self.ducked = False
        self._tool_active = False
        self._duck_event.set()
        await self._cancel_active_turn(wait_backend=wait_backend)
        if next_state == "LISTENING":
            self._enter_listening(timeout_ms=FOLLOWUP_NO_SPEECH_MS)
        else:
            self._set_state(next_state, text="")

    async def cmd_start(self) -> dict[str, Any]:
        async with self._cmd_lock:
            start_int_seq = self._interrupt_seq
            self.turn_id += 1
            self._pending_panel_prompt = None
            self._duck_event.set()
            if self.state in ("PROCESSING", "SPEAKING"):
                await self._cancel_active_turn(wait_backend=True)
            if self._hud_enabled:
                self._hud_writer.start()
            self._spawn_bg(self._wake_fn())
            try:
                headset = await asyncio.to_thread(detect_output_is_headset)
                if self._interrupt_seq != start_int_seq:
                    return {"ok": False, "state": self.state, "error": "interrupted during startup"}
                self._duplex.policy = BargeInPolicy(headset=headset)
                backend = self._ensure_backend()
                self._spawn_bg(self.prewarm_configured_agents())
                await self._ensure_mic_open()
                if self._interrupt_seq != start_int_seq:
                    await self._close_mic()
                    return {"ok": False, "state": self.state, "error": "interrupted during startup"}
                self._ensure_panel_listener()
                self._emit_hud({"t": "config", "backend": backend.name})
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
        """Lock-free hard stop for Esc x2 / session close: stop audio, abort turn, close mic."""
        self._interrupt_seq += 1
        prev = self.state
        if prev == "IDLE" and not self._mic_open:
            return {"ok": True, "state": "IDLE", "noop": True}
        await self._reset_turn(next_state="IDLE", wait_backend=False)
        await self._close_mic()
        return {"ok": True, "state": "IDLE", "interrupted_from": prev}

    async def cmd_toggle(self) -> dict[str, Any]:
        if self.state == "IDLE":
            return await self.cmd_start()
        return await self.cmd_interrupt()

    def status(self) -> dict[str, Any]:
        return {
            "ok": True,
            "state": self.state,
            "phase": self.phase,
            "ducked": self.ducked,
            "turn_id": self.turn_id,
            "session_id": self.session_id,
            "mic_open": self._mic_open,
            "transcript_wait_sec": self.transcript_wait_sec,
            "buffered_transcript": " ".join(self._buffered_transcript_parts),
            "backend": self.backend.name if self.backend else self.backend_name,
            "warm_policy": load_warm_policy(),
            "warm_agents_loaded": sorted(self._warm_backends.keys()),
            "metrics": self.last_metrics,
        }

    def _ensure_panel_listener(self) -> None:
        if not self._hud_enabled:
            return
        if self._panel_listener_task is not None and not self._panel_listener_task.done():
            return
        self._panel_listener_task = asyncio.create_task(
            listen_panel_replies(self._on_panel_reply, is_running=lambda: self._panel_running)
        )

    async def _speak_brief(self, text: str) -> None:
        # Never hijack turn_id from an active user turn/STT; abort stale turn cleanly first.
        if self._active_turn_task is not None and not self._active_turn_task.done():
            return
        self.turn_id += 1
        my_turn = self.turn_id
        self._duplex.reset()
        self._duck_event.set()
        if hasattr(self.speaker, "reset_turn_counters"):
            self.speaker.reset_turn_counters()
        self._set_state("SPEAKING", phase="speaking", ducked=False, text=text[:140])
        try:
            try:
                await self.speaker.speak_sentence(
                    text,
                    on_rms=lambda lvl: self._emit_hud({"t": "rms", "level": lvl, "source": "tts"}),
                )
            except TypeError:
                await self.speaker.speak_sentence(text)
            if self.turn_id == my_turn:
                await self.speaker.finish()
        except (BackendError, OSError, BrokenPipeError, ConnectionResetError):
            pass
        if self.turn_id != my_turn:
            return
        if self._mic_open:
            self._enter_listening(timeout_ms=FOLLOWUP_NO_SPEECH_MS)
        else:
            self._set_state("IDLE", text="")

    async def open_sessions_panel(
        self,
        *,
        query: str = "",
        anchor: str = "pill",
        x: int | None = None,
        y: int | None = None,
    ) -> dict[str, Any]:
        items = [it for _, it in rank_session_matches(query, limit=12)]
        ev = build_sessions_panel_event(items, query=query, anchor=anchor, x=x, y=y)
        self._ensure_panel_listener()
        opened = open_panel_event(ev) if self._hud_enabled else True
        # Return to LISTENING after voice self-control, but never clobber an active IPC-concurrent turn.
        if self._mic_open and self._active_turn_task is None and self.state != "SPEAKING":
            self._enter_listening(timeout_ms=FOLLOWUP_NO_SPEECH_MS)
        return {"ok": opened, "panel_id": ev["id"], "count": len(items), "query": query}

    async def close_sessions_panel(self) -> dict[str, Any]:
        closed = open_panel_event({"t": "panel", "action": "close"}) if self._hud_enabled else True
        if self._mic_open and self._active_turn_task is None and self.state != "SPEAKING":
            self._enter_listening(timeout_ms=FOLLOWUP_NO_SPEECH_MS)
        return {"ok": closed}

    async def recall_session(self, query: str) -> dict[str, Any]:
        best, items, reason = match_best_session(query, limit=10)
        if best is not None:
            sid = str(best["session_id"])
            res = await self.cmd_resume_session(sid)
            if res.get("ok"):
                title = str(best.get("title") or sid)
                await self._speak_brief(f"Resumed {title}.")
                return {"ok": True, "action": "resumed", "session_id": sid, "reason": reason}
        self._pending_panel_prompt = {
            "kind": "open_sessions_panel",
            "query": query,
            "expires_at": time.monotonic() + PENDING_PANEL_TTL_SEC,
        }
        msg = (
            f"I found {len(items)} matching sessions. Should I open the panel so you can pick one?"
            if items and reason == "ambiguous"
            else "I couldn't find one clear match. Should I open the sessions panel?"
        )
        await self._speak_brief(msg)
        return {"ok": True, "action": "asked_panel", "count": len(items), "reason": reason}

    async def _on_panel_reply(self, msg: dict[str, Any]) -> None:
        if str(msg.get("mode") or "") != "sessions":
            return
        if str(msg.get("status") or "") != "selected":
            return
        sid = str(msg.get("value") or "").strip()
        if not sid:
            return
        res = await self.cmd_resume_session(sid)
        if res.get("ok"):
            await self._speak_brief(f"Resumed session {sid[:6]}.")

    async def _warm_backend_bg(self) -> None:
        try:
            await self._ensure_backend().start()
        except Exception as exc:  # noqa: BLE001
            _log(f"backend warm failed ({self.backend_name}): {exc}")

    async def _swap_backend_keep_mic(self, *, close_pooled: bool = True) -> bool:
        """Reset turn and swap current backend while keeping pw-record open (and optionally pooled warm agents)."""
        was_mic_open = self._mic_open
        await self._reset_turn(next_state=("LISTENING" if was_mic_open else "IDLE"), wait_backend=True)
        if self.backend is not None:
            if not close_pooled and self._warm_backends.get(self.backend.name) is self.backend:
                self.backend = None
            else:
                if self._warm_backends.get(self.backend.name) is self.backend:
                    self._warm_backends.pop(self.backend.name, None)
                await self.backend.close()
                self.backend = None
        return was_mic_open

    async def cmd_new_session(self) -> dict[str, Any]:
        async with self._cmd_lock:
            was_mic_open = await self._swap_backend_keep_mic()
            self._session_store.clear_for_session(self.session_id, self.backend_name)
            self.session_id = uuid.uuid4().hex[:12]
            if self._hud_enabled:
                self._session_store.set_active_session_id(self.session_id)
            self._handoff_note = ""
            if was_mic_open and self._hud_enabled:
                self._spawn_bg(self._warm_backend_bg())
            return {"ok": True, "session_id": self.session_id, "backend": self.backend_name}

    async def cmd_switch_backend(self, target: str) -> dict[str, Any]:
        choice = target.strip().lower()
        if choice not in ("codex", "omp", "opencode", "claude"):
            return {"ok": False, "error": f"unknown backend {target!r}; expected codex, omp, opencode, or claude"}
        if not agent_allowed(load_warm_policy(), choice):
            return {"ok": False, "error": f"backend {choice!r} is disabled in [warm] (set to 'warm' or 'lazy' in config.toml)"}
        async with self._cmd_lock:
            was_mic_open = await self._swap_backend_keep_mic(close_pooled=False)
            self._handoff_note = recent_session_summary(self.session_id)
            self.backend_name = choice
            self._emit_hud({"t": "config", "backend": choice})
            if was_mic_open and self._hud_enabled:
                self._spawn_bg(self._warm_backend_bg())
            return {"ok": True, "backend": choice, "session_id": self.session_id, "handoff": bool(self._handoff_note)}

    async def cmd_resume_session(self, session_id: str) -> dict[str, Any]:
        sid = session_id.strip()
        if not sid or any(ch in sid for ch in ("/", "\\", "..")):
            return {"ok": False, "error": f"invalid session_id {session_id!r}"}
        if not (default_sessions_log_dir() / f"{sid}.jsonl").is_file():
            return {"ok": False, "error": f"session not found: {sid}"}
        async with self._cmd_lock:
            was_mic_open = await self._swap_backend_keep_mic()
            self.session_id = sid
            if self._hud_enabled:
                self._session_store.set_active_session_id(sid)
            has_native = bool(self._session_store.get_for_session(sid, self.backend_name))
            self._handoff_note = "" if has_native else recent_session_summary(sid)
            if was_mic_open and self._hud_enabled:
                self._spawn_bg(self._warm_backend_bg())
            return {"ok": True, "session_id": sid, "backend": self.backend_name, "handoff": bool(self._handoff_note)}

    async def shutdown(self) -> None:
        self._panel_running = False
        if self._panel_listener_task is not None and not self._panel_listener_task.done():
            self._panel_listener_task.cancel()
        await self.cmd_interrupt()
        if self._hud_enabled:
            await self._hud_writer.stop()
        closed: set[int] = set()
        if self.backend is not None:
            closed.add(id(self.backend))
            await self.backend.close()
        for be in list(self._warm_backends.values()):
            if id(be) not in closed:
                closed.add(id(be))
                await be.close()
        self._warm_backends.clear()


def main(argv: list[str] | None = None) -> int:
    return cli_main(VoiceBridge, argv)


if __name__ == "__main__":
    raise SystemExit(main())
