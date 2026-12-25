"""Async full-duplex barge-in orchestration extracted from voice_bridge.py."""

from __future__ import annotations

import asyncio
import os
import time
import uuid
from pathlib import Path
from typing import Any

from voice_duplex import (
    classify_barge_in_transcript,
    drain_stale_task,
    estimate_heard_text,
    is_cancel_only_phrase,
    is_echo_of_assistant,
)
from voice_self_control import execute_self_command, parse_self_command
from voice_vad import pcm_raw_rms, write_wav_file


def handle_duplex_chunk(bridge: Any, chunk: bytes) -> bool:
    """Intercept mic frames during SPEAKING/PROCESSING for two-stage barge-in."""
    if bridge._gate_client.awaiting:
        # Reset shared VAD LSTM state when switching from duplex probe to gate confirmation.
        if getattr(bridge, "_duplex_probed_vad", False):
            bridge._duplex_probed_vad = False
            reset_fn = getattr(bridge._vad, "reset", None)
            if callable(reset_fn):
                reset_fn()
        return False
    if not bridge._duplex_enabled or bridge.state not in ("SPEAKING", "PROCESSING"):
        return False
    mode = "speaking" if bridge.state == "SPEAKING" else "processing"
    eng = getattr(bridge._vad, "_engine", None)
    prob: float | None = None
    if eng is not None:
        bridge._duplex_probed_vad = True
        try:
            prob, _ = eng.process_bytes(chunk)
        except (OSError, RuntimeError, ValueError):
            prob = None
    mic_rms = pcm_raw_rms(chunk)
    tts_rms = float(getattr(bridge.speaker, "current_raw_rms", 0.0)) if mode == "speaking" else 0.0
    action, pcm = bridge._duplex.feed_chunk(chunk, mode=mode, vad_prob=prob, mic_rms=mic_rms, tts_rms=tts_rms)
    if action == "duck":
        bridge.ducked = True
        if mode == "speaking":
            bridge._duck_snapshot = (
                list(bridge._completed_sentences),
                bridge._current_sentence,
                int(getattr(bridge.speaker, "bytes_written", 0)) - bridge._sentence_start_bytes,
            )
            bridge._duck_event.clear()
            if hasattr(bridge.speaker, "set_ducked"):
                bridge._spawn_bg(bridge.speaker.set_ducked(True))
        if hasattr(bridge, "_emit_current_state"):
            bridge._emit_current_state()
    elif action in ("confirm", "confirm_processing") and pcm:
        bridge._spawn_bg(confirm_barge_in(bridge, pcm, bridge.turn_id, from_speaking=(action == "confirm")))
    return True


async def restore_from_duck(bridge: Any) -> None:
    bridge._duplex.reset()
    bridge._duck_snapshot = None
    bridge.ducked = False
    bridge._duck_event.set()
    if hasattr(bridge.speaker, "set_ducked"):
        await bridge.speaker.set_ducked(False)
    if hasattr(bridge, "_emit_current_state") and bridge.state in ("PROCESSING", "SPEAKING"):
        bridge._emit_current_state()


async def confirm_barge_in(
    bridge: Any,
    pcm: bytes,
    target_turn: int,
    *,
    from_speaking: bool,
    followup_no_speech_ms: float | None = None,
) -> None:
    """Transcribe buffered barge-in audio; resume on backchannel or hard-cancel + redirect."""
    wav_path = Path(f"/dev/shm/oa-bi-{os.getpid()}-{target_turn}-{uuid.uuid4().hex[:8]}.wav")
    committed = False
    try:
        try:
            await asyncio.to_thread(write_wav_file, pcm, wav_path)
            t0 = time.monotonic()
            rc, text, _err = await bridge._transcribe_fn(wav_path)
            stt_ms = (time.monotonic() - t0) * 1000.0
        except (asyncio.CancelledError, OSError, TimeoutError):
            if bridge.turn_id == target_turn:
                await restore_from_duck(bridge)
            return
        finally:
            wav_path.unlink(missing_ok=True)
        # Abort if turn ended, moved on, or a guardrail opened while STT ran.
        if bridge.turn_id != target_turn or bridge.state not in ("SPEAKING", "PROCESSING") or bridge._gate_client.awaiting:
            if bridge.turn_id == target_turn:
                await restore_from_duck(bridge)
            return
        verdict = classify_barge_in_transcript(text) if rc == 0 else "ignore"
        recent_spoken = " ".join(list(bridge._completed_sentences[-2:]) + ([bridge._current_sentence] if bridge._current_sentence else []))
        if verdict == "interrupt" and from_speaking and is_echo_of_assistant(text, recent_spoken):
            await restore_from_duck(bridge)
            return
        if verdict != "interrupt":
            await restore_from_duck(bridge)
            return
        # While PROCESSING (agent thinking/running tools), never kill the active run on stray/follow-up speech.
        if not from_speaking and not is_cancel_only_phrase(text):
            self_cmd = parse_self_command(text)
            if self_cmd is not None:
                await restore_from_duck(bridge)
                bridge._spawn_bg(execute_self_command(bridge, self_cmd))
                return
            queue = getattr(bridge, "_pending_queue", None)
            clean = text.strip()
            if queue is not None and clean:
                queue.append(clean)
            await restore_from_duck(bridge)
            return
        committed = True
        pending_queue = getattr(bridge, "_pending_queue", None)
        if pending_queue is not None and is_cancel_only_phrase(text):
            pending_queue.clear()
        snap = bridge._duck_snapshot or (
            list(bridge._completed_sentences),
            bridge._current_sentence,
            int(getattr(bridge.speaker, "bytes_written", 0)) - bridge._sentence_start_bytes,
        )
        bridge._interrupted_heard[target_turn] = estimate_heard_text(*snap) if from_speaking else ""
        bridge._duplex.reset()
        bridge._duck_snapshot = None
        bridge.ducked = False
        bridge._duck_event.set()
        bridge.turn_id += 1
        new_turn = bridge.turn_id
        old_task = bridge._active_turn_task
        bridge._active_turn_task = None
        await bridge.speaker.abort()
        if is_cancel_only_phrase(text):
            if old_task is not None:
                bridge._spawn_bg(drain_stale_task(old_task))
            if bridge.backend is not None:
                bridge._spawn_bg(bridge.backend.interrupt())
            bridge._enter_listening(timeout_ms=followup_no_speech_ms)
            return
        # Drain old turn and interrupt backend before starting the redirected turn to prevent RPC races.
        if old_task is not None:
            await drain_stale_task(old_task)
        if bridge.backend is not None:
            try:
                await asyncio.wait_for(bridge.backend.interrupt(), timeout=0.5)
            except (TimeoutError, OSError):
                pass
        if bridge.turn_id != new_turn:
            return
        self_cmd = parse_self_command(text)
        if self_cmd is not None:
            bridge._spawn_bg(execute_self_command(bridge, self_cmd))
            return
        bridge._set_state("PROCESSING", text=text[:140])
        bridge._active_turn_task = asyncio.create_task(bridge._run_agent_and_tts(text, new_turn, stt_ms=stt_ms))
    finally:
        # Guarantee _duck_event never stays cleared if an unexpected error escapes.
        if not committed and bridge.turn_id == target_turn and not bridge._duck_event.is_set():
            await restore_from_duck(bridge)
