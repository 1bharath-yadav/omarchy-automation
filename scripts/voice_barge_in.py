"""Async full-duplex barge-in orchestration extracted from voice_bridge.py."""

from __future__ import annotations

import asyncio
import os
import time
from pathlib import Path
from typing import Any

from voice_duplex import (
    classify_barge_in_transcript,
    drain_stale_task,
    estimate_heard_text,
    is_cancel_only_phrase,
)
from voice_self_control import execute_self_command, parse_self_command
from voice_vad import pcm_raw_rms, write_wav_file


def handle_duplex_chunk(bridge: Any, chunk: bytes) -> bool:
    """Intercept mic frames during SPEAKING/PROCESSING for two-stage barge-in."""
    if not bridge._duplex_enabled or bridge._gate_client.awaiting or bridge.state not in ("SPEAKING", "PROCESSING"):
        return False
    mode = "speaking" if bridge.state == "SPEAKING" else "processing"
    eng = getattr(bridge._vad, "_engine", None)
    prob: float | None = None
    if eng is not None:
        try:
            prob, _ = eng.process_bytes(chunk)
        except (OSError, RuntimeError, ValueError):
            prob = None
    mic_rms = pcm_raw_rms(chunk)
    tts_rms = float(getattr(bridge.speaker, "current_raw_rms", 0.0)) if mode == "speaking" else 0.0
    action, pcm = bridge._duplex.feed_chunk(chunk, mode=mode, vad_prob=prob, mic_rms=mic_rms, tts_rms=tts_rms)
    if action == "duck":
        bridge._duck_snapshot = (
            list(bridge._completed_sentences),
            bridge._current_sentence,
            int(getattr(bridge.speaker, "bytes_written", 0)) - bridge._sentence_start_bytes,
        )
        bridge._duck_event.clear()
        if hasattr(bridge.speaker, "set_ducked"):
            bridge._spawn_bg(bridge.speaker.set_ducked(True))
    elif action in ("confirm", "confirm_processing") and pcm:
        bridge._spawn_bg(confirm_barge_in(bridge, pcm, bridge.turn_id, from_speaking=(action == "confirm")))
    return True


async def restore_from_duck(bridge: Any) -> None:
    bridge._duplex.reset()
    bridge._duck_snapshot = None
    if hasattr(bridge.speaker, "set_ducked"):
        await bridge.speaker.set_ducked(False)
    bridge._duck_event.set()


async def confirm_barge_in(
    bridge: Any,
    pcm: bytes,
    target_turn: int,
    *,
    from_speaking: bool,
    followup_no_speech_ms: float | None = None,
) -> None:
    """Transcribe buffered barge-in audio; resume on backchannel or hard-cancel + redirect."""
    wav_path = Path(f"/dev/shm/oa-bi-{os.getpid()}-{target_turn}.wav")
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
    if bridge.turn_id != target_turn:
        return
    verdict = classify_barge_in_transcript(text) if rc == 0 else "ignore"
    if verdict != "interrupt":
        if from_speaking:
            await restore_from_duck(bridge)
        else:
            bridge._duplex.reset()
        return
    snap = bridge._duck_snapshot or (
        list(bridge._completed_sentences),
        bridge._current_sentence,
        int(getattr(bridge.speaker, "bytes_written", 0)) - bridge._sentence_start_bytes,
    )
    bridge._interrupted_heard[target_turn] = estimate_heard_text(*snap) if from_speaking else ""
    bridge._duplex.reset()
    bridge._duck_snapshot = None
    bridge._duck_event.set()
    bridge.turn_id += 1
    new_turn = bridge.turn_id
    old_task = bridge._active_turn_task
    bridge._active_turn_task = None
    await bridge.speaker.abort()
    if old_task is not None:
        bridge._spawn_bg(drain_stale_task(old_task))
    if bridge.backend is not None:
        bridge._spawn_bg(bridge.backend.interrupt())
    if is_cancel_only_phrase(text):
        bridge._enter_listening(timeout_ms=followup_no_speech_ms)
        return
    self_cmd = parse_self_command(text)
    if self_cmd is not None:
        bridge._spawn_bg(execute_self_command(bridge, self_cmd))
        return
    bridge._set_state("PROCESSING", text=text[:140])
    bridge._active_turn_task = asyncio.create_task(bridge._run_agent_and_tts(text, new_turn, stt_ms=stt_ms))
