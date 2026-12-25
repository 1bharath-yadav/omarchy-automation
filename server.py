#!/usr/bin/env python3
"""Diagnostic wrapper server around VoiceBridge for inspecting failures, FSM bugs, and latency.

Usage:
  uv run python server.py --audit-only          # Print preflight + log/session audit and exit
  uv run python server.py --dry-run             # Serve dashboard/APIs without opening mic/backend
  uv run python server.py --port 8765           # Run live instrumented VoiceBridge wrapper

Endpoints:
  GET  /                    Minimal live dashboard (auto-refreshes every 1s)
  GET  /api/state           Live FSM snapshot, counters, metrics, and health summary
  GET  /api/events          Recent traced events (?limit=200)
  GET  /api/inconsistencies Detected state/transition violations and anomalies
  GET  /api/audit           Preflight checks + journalctl/session analysis + optimizations
  POST /api/cmd             {"cmd": "start|stop|interrupt|toggle|new_session|switch|say", "arg": "..."}
"""

from __future__ import annotations

import argparse
import asyncio
import collections
import json
import os
import re
import socket
import subprocess
import sys
import time
import wave
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

REPO_ROOT = Path(__file__).resolve().parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from oa_config import cfg_bool, cfg_float, cfg_int, cfg_str, load_config
from voice_bridge import VoiceBridge
from voice_sarvam import load_sarvam_api_key
from voice_tts import DEFAULT_TTS_HOST, DEFAULT_TTS_PORT, is_speakable_text
from voice_vad import pcm_raw_rms
from voice_vad_silero import default_silero_vad_path
from warm_pool import load_warm_policy

ALLOWED_TRANSITIONS: dict[str, set[str]] = {
    "IDLE": {"IDLE", "LISTENING", "ERROR"},
    "LISTENING": {"IDLE", "LISTENING", "RECORDING", "SPEAKING", "ERROR"},
    "RECORDING": {"IDLE", "LISTENING", "RECORDING", "PROCESSING", "SPEAKING", "ERROR"},
    "PROCESSING": {"IDLE", "LISTENING", "PROCESSING", "SPEAKING", "ERROR"},
    "SPEAKING": {"IDLE", "LISTENING", "PROCESSING", "SPEAKING", "ERROR"},
    "ERROR": {"IDLE", "LISTENING", "ERROR"},
}

_NON_LATIN_RE = re.compile(r"[^\x00-\x7F\u2000-\u206F]")
_LOG_STT_EMPTY_RE = re.compile(r"stt turn (\d+): empty \(rc=(\d+), (\d+)ms\)")
_LOG_STT_TEXT_RE = re.compile(r"stt turn (\d+): (\d+)ms '([^']*)'")
_LOG_TURN_DONE_RE = re.compile(
    r"turn (\d+) done: stt=([\d.]+)ms ttft=([\d.]+|None)ms first_tts=([\d.]+|None)ms total=([\d.]+)ms"
)
_LOG_ERROR_RE = re.compile(r"error turn (\d+): (.+)")


def has_non_latin(text: str) -> bool:
    """Return True if text contains scripts outside ASCII/common punctuation (e.g. Indic/CJK)."""
    return bool(_NON_LATIN_RE.search(text or ""))


def _run_cmd(cmd: list[str], timeout: float = 3.0) -> tuple[int, str]:
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
        return res.returncode, (res.stdout or res.stderr).strip()
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 1, str(exc)


def _tcp_open(host: str, port: int, timeout: float = 0.5) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _wav_stats(wav_path: Path) -> dict[str, Any]:
    try:
        with wave.open(str(wav_path), "rb") as wf:
            frames = wf.getnframes()
            rate = wf.getframerate() or 16000
            raw = wf.readframes(frames)
        return {
            "bytes": wav_path.stat().st_size,
            "duration_ms": round((frames / float(rate)) * 1000.0, 1),
            "rms": round(pcm_raw_rms(raw), 5),
        }
    except (OSError, wave.Error):
        return {}


def analyze_journal(since: str = "2 hours ago") -> dict[str, Any]:
    rc, out = _run_cmd(["journalctl", "--user", "-u", "oa-voice.service", "--since", since, "--no-pager"], timeout=4.0)
    if rc != 0:
        return {"ok": False, "error": out[:200]}
    empty_turns = 0
    text_turns = 0
    non_latin_turns = 0
    first_tts_none = 0
    errors = 0
    stt_ms: list[float] = []
    ttft_ms: list[float] = []
    first_tts_ms: list[float] = []
    total_ms: list[float] = []
    samples_non_latin: list[str] = []
    for line in out.splitlines():
        if m := _LOG_STT_EMPTY_RE.search(line):
            empty_turns += 1
            stt_ms.append(float(m.group(3)))
        elif m := _LOG_STT_TEXT_RE.search(line):
            text_turns += 1
            stt_ms.append(float(m.group(2)))
            if has_non_latin(m.group(3)):
                non_latin_turns += 1
                if len(samples_non_latin) < 8:
                    samples_non_latin.append(m.group(3)[:60])
        elif m := _LOG_TURN_DONE_RE.search(line):
            if m.group(3) != "None":
                ttft_ms.append(float(m.group(3)))
            if m.group(4) == "None":
                first_tts_none += 1
            else:
                first_tts_ms.append(float(m.group(4)))
            total_ms.append(float(m.group(5)))
        elif _LOG_ERROR_RE.search(line):
            errors += 1
    def avg(xs: list[float]) -> float | None:
        return round(sum(xs) / len(xs), 1) if xs else None
    total_stt = empty_turns + text_turns
    return {
        "ok": True,
        "window": since,
        "stt_total": total_stt,
        "stt_empty_rc4": empty_turns,
        "stt_empty_rate": round(empty_turns / total_stt, 3) if total_stt else 0.0,
        "stt_text_turns": text_turns,
        "stt_non_latin_turns": non_latin_turns,
        "stt_non_latin_samples": samples_non_latin,
        "turns_done": len(total_ms),
        "first_tts_none": first_tts_none,
        "errors": errors,
        "avg_stt_ms": avg(stt_ms),
        "avg_ttft_ms": avg(ttft_ms),
        "avg_first_tts_ms": avg(first_tts_ms),
        "avg_total_ms": avg(total_ms),
    }


def analyze_sessions(sessions_dir: Path | None = None) -> dict[str, Any]:
    sdir = sessions_dir or (Path.home() / ".local" / "state" / "omarchy-automation" / "sessions")
    if not sdir.is_dir():
        return {"ok": False, "error": f"missing {sdir}"}
    files = sorted(sdir.glob("*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)
    user_turns = 0
    assistant_turns = 0
    unanswered_user = 0
    unspeakable_assistant = 0
    non_latin_assistant = 0
    interrupted = 0
    non_latin_user = 0
    prev_role = ""
    for fp in files[:5]:
        try:
            lines = fp.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for raw in lines:
            try:
                obj = json.loads(raw)
            except json.JSONDecodeError:
                continue
            role = obj.get("role", "")
            text = str(obj.get("text") or "")
            if role == "user":
                user_turns += 1
                if prev_role == "user":
                    unanswered_user += 1
                if has_non_latin(text):
                    non_latin_user += 1
            elif role == "assistant":
                assistant_turns += 1
                if obj.get("interrupted"):
                    interrupted += 1
                if text and has_non_latin(text):
                    non_latin_assistant += 1
                if text and not is_speakable_text(text):
                    unspeakable_assistant += 1
            prev_role = role
    return {
        "ok": True,
        "session_files": len(files),
        "user_turns": user_turns,
        "assistant_turns": assistant_turns,
        "consecutive_user_no_reply": unanswered_user,
        "assistant_non_latin": non_latin_assistant,
        "assistant_unspeakable_dropped": unspeakable_assistant,
        "assistant_interrupted": interrupted,
        "user_non_latin": non_latin_user,
    }


def run_audit() -> dict[str, Any]:
    """Run live preflight + journal + session diagnostics and list actionable findings."""
    cfg = load_config()
    tts_host = cfg_str(cfg, "tts", "host", DEFAULT_TTS_HOST, env="OA_TTS_HOST")
    tts_port = cfg_int(cfg, "tts", "port", DEFAULT_TTS_PORT, env="OA_TTS_PORT")
    runtime = Path(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")) / "oa"
    _, hex_status = _run_cmd(["hex", "status"])
    _, _hex_models = _run_cmd(["hex", "model", "list"])
    _, lease_state = _run_cmd(["systemctl", "--user", "is-active", "oa-lease.service"])
    _, voice_state = _run_cmd(["systemctl", "--user", "is-active", "oa-voice.service"])
    _, tts_svc = _run_cmd(["systemctl", "--user", "is-active", "ptts-server.service"])
    _, tts_unit = _run_cmd(["systemctl", "--user", "cat", "ptts-server.service"])
    tts_lang_m = re.search(r"--lang\s+(\S+)", tts_unit)
    tts_lang = tts_lang_m.group(1) if tts_lang_m else "unknown"
    stt_cfg_lang = cfg_str(cfg, "voice", "stt_language", "auto", env="OA_STT_LANGUAGE")
    silero_ok = default_silero_vad_path().is_file()
    tts_up = _tcp_open(tts_host, tts_port)
    journal = analyze_journal()
    sessions = analyze_sessions()

    findings: list[dict[str, str]] = []
    if "SraVaani" in hex_status and tts_lang == "en":
        findings.append({
            "severity": "major",
            "area": "multilingual_tts_mismatch",
            "issue": "Hex uses multilingual SraVaani 1.5 while ptts-server runs with --lang en (Phonon supports en/fr/de/es/pt/ar/hi/ko/pl/sv/fi/no/it/nl/ja, not te/ta/ml/bn).",
            "fix": "For dual English + multilingual: set stt_language='auto' for SraVaani (or 'en' for parakeet_unified_en); for Hindi TTS use --lang hi, or reply in Latin/English script when --lang en is active.",
        })
    if "SraVaani" in hex_status and stt_cfg_lang.lower() == "en":
        findings.append({
            "severity": "minor",
            "area": "stt_language",
            "issue": "SraVaani 1.5 is active but config.toml sets stt_language='en'.",
            "fix": "Set stt_language='auto' (or '') in ~/.config/omarchy-automation/config.toml when using multilingual STT.",
        })
    if not tts_up:
        findings.append({
            "severity": "blocker",
            "area": "tts",
            "issue": f"TTS server offline at {tts_host}:{tts_port} (ptts-server.service={tts_svc}).",
            "fix": "Add Wants=ptts-server.service to oa-voice.service and start ptts-server.service.",
        })
    if journal.get("ok") and journal["stt_empty_rate"] > 0.3:
        findings.append({
            "severity": "major",
            "area": "vad_stt",
            "issue": f"{journal['stt_empty_rc4']}/{journal['stt_total']} ({journal['stt_empty_rate']*100:.0f}%) STT turns returned empty rc=4.",
            "fix": "Fix STT model + tune vad_start_prob/min_rms_floor + suppress capture during RECORDING/transcribing.",
        })
    if journal.get("ok") and journal["first_tts_none"] > 0:
        findings.append({
            "severity": "major",
            "area": "tts_filter",
            "issue": f"{journal['first_tts_none']}/{journal['turns_done']} completed turns had first_tts=None (silent reply).",
            "fix": "Keep ptts-server running and align active TTS --lang (or reply script) with the spoken language.",
        })
    if sessions.get("ok") and sessions["assistant_unspeakable_dropped"] > 0:
        findings.append({
            "severity": "info",
            "area": "tts_history",
            "issue": f"{sessions['assistant_unspeakable_dropped']} historical non-Latin assistant replies were dropped by the old ASCII-only TTS filter (now fixed to preserve Unicode).",
            "fix": "Note: Phonon TTS --lang en still only synthesizes languages supported by the running server checkpoint.",
        })
    if not silero_ok:
        findings.append({
            "severity": "minor",
            "area": "vad",
            "issue": "silero_vad.onnx missing; falling back to RMS detector.",
            "fix": "Download/place silero_vad.onnx at default path.",
        })

    return {
        "ts": time.time(),
        "config": {
            "backend": cfg_str(cfg, "voice", "default_backend", "omp", env="OA_VOICE_BACKEND"),
            "stt_provider": cfg_str(cfg, "voice", "stt_provider", "hex", env="OA_STT_PROVIDER"),
            "stt_language": cfg_str(cfg, "voice", "stt_language", "auto", env="OA_STT_LANGUAGE"),
            "tts_provider": cfg_str(cfg, "tts", "provider", "phonon", env="OA_TTS_PROVIDER"),
            "sarvam_api_key_set": bool(load_sarvam_api_key()),
            "vad": cfg_str(cfg, "voice", "vad", "auto", env="OA_VOICE_VAD"),
            "vad_start_prob": cfg_float(cfg, "voice", "vad_start_prob", 0.62, env="OA_VAD_START_PROB"),
            "vad_end_prob": cfg_float(cfg, "voice", "vad_end_prob", 0.35, env="OA_VAD_END_PROB"),
            "duplex": cfg_bool(cfg, "voice", "duplex", True, env="OA_VOICE_DUPLEX"),
            "tts": f"{tts_host}:{tts_port}",
            "warm_policy": load_warm_policy(cfg),
        },
        "services": {
            "oa_lease": lease_state,
            "oa_voice": voice_state,
            "ptts_server": tts_svc,
            "ptts_lang": tts_lang,
            "tts_tcp_open": tts_up,
            "voice_sock": (runtime / "voice.sock").exists(),
            "hud_sock": (runtime / "hud.sock").exists(),
            "silero_model": silero_ok,
        },
        "hex_status": hex_status,
        "journal": journal,
        "sessions": sessions,
        "findings": findings,
    }


class DiagnosticMonitor:
    """Wraps a VoiceBridge instance in-place to record events, latency, and FSM violations."""

    def __init__(self, bridge: VoiceBridge, *, max_events: int = 400) -> None:
        self.bridge = bridge
        self.events: collections.deque[dict[str, Any]] = collections.deque(maxlen=max_events)
        self.inconsistencies: collections.deque[dict[str, Any]] = collections.deque(maxlen=200)
        self.counters: dict[str, int] = collections.Counter()
        self.started_at = time.monotonic()
        self.last_state_ts = self.started_at
        self.last_state = bridge.state
        self.last_phase = bridge.phase
        self._last_hud_seq = 0
        self._in_transcribe_count = 0
        self._install_hooks()

    def record(self, kind: str, **data: Any) -> None:
        self.counters[kind] += 1
        self.events.append({
            "t": round(time.monotonic() - self.started_at, 3),
            "kind": kind,
            "state": self.bridge.state,
            "phase": self.bridge.phase,
            "turn_id": self.bridge.turn_id,
            **data,
        })

    def flag(self, code: str, detail: str, **data: Any) -> None:
        self.counters[f"anomaly:{code}"] += 1
        item = {
            "t": round(time.monotonic() - self.started_at, 3),
            "code": code,
            "detail": detail,
            "state": self.bridge.state,
            "phase": self.bridge.phase,
            "turn_id": self.bridge.turn_id,
            **data,
        }
        self.inconsistencies.append(item)
        self.record("anomaly", code=code, detail=detail, **data)

    def _install_hooks(self) -> None:
        b = self.bridge
        orig_set_state = b._set_state
        orig_on_utterance = b._on_utterance
        orig_emit_hud = b._emit_hud
        orig_transcribe = b._transcribe_fn
        orig_recover = b._recover_from_error
        orig_speak = b.speaker.speak_sentence

        def wrapped_set_state(new_state: str, *, phase: str | None = None, ducked: bool | None = None, text: str | None = None, error: str | None = None) -> None:
            now = time.monotonic()
            old_state, old_phase = b.state, b.phase
            dt_ms = round((now - self.last_state_ts) * 1000.0, 1)
            allowed = ALLOWED_TRANSITIONS.get(old_state, set())
            if new_state not in allowed:
                self.flag("illegal_transition", f"{old_state} -> {new_state}", dt_ms=dt_ms)
            orig_set_state(new_state, phase=phase, ducked=ducked, text=text, error=error)
            if old_state == b.state and old_phase == b.phase and error is None and text is None:
                self.counters["redundant_state_emit"] += 1
            self.last_state, self.last_state_ts, self.last_phase = b.state, now, b.phase
            self.record("state", prev=f"{old_state}/{old_phase}", next=f"{b.state}/{b.phase}", dt_ms=dt_ms, ducked=b.ducked, text=(text or "")[:100], error=(error or "")[:100])

        def wrapped_on_utterance(pcm: bytes) -> None:
            if b.state == "RECORDING" and b.phase == "transcribing":
                self.flag("utterance_while_transcribing", "New utterance arrived while previous STT is still running; old turn will be clobbered.")
            if b._active_turn_task is not None and not b._active_turn_task.done():
                self.flag("active_turn_overlap", "Starting new utterance while _active_turn_task is still running.")
            self.record("utterance", pcm_bytes=len(pcm), rms=round(pcm_raw_rms(pcm), 5), duration_ms=round((len(pcm) / 32.0), 1))
            orig_on_utterance(pcm)

        def wrapped_emit_hud(payload: dict[str, Any], *, coalesce: bool = False) -> None:
            if payload.get("t") == "state":
                seq = int(payload.get("seq") or 0)
                if seq and seq <= self._last_hud_seq:
                    self.flag("hud_seq_regression", f"seq={seq} <= last={self._last_hud_seq}")
                if seq:
                    self._last_hud_seq = seq
            orig_emit_hud(payload, coalesce=coalesce)

        async def wrapped_transcribe(wav_path: Path, *args: Any, **kwargs: Any) -> tuple[int, str, str]:
            stats = _wav_stats(wav_path)
            self._in_transcribe_count += 1
            if self._in_transcribe_count > 1:
                self.flag("concurrent_stt", f"{self._in_transcribe_count} overlapping hex transcribe calls.")
            t0 = time.monotonic()
            try:
                rc, text, err = await orig_transcribe(wav_path, *args, **kwargs)
            finally:
                self._in_transcribe_count -= 1
            stt_ms = round((time.monotonic() - t0) * 1000.0, 1)
            empty = rc == 4 or not (text or "").strip()
            non_lat = has_non_latin(text)
            if empty:
                self.counters["stt_empty"] += 1
            if non_lat:
                self.flag("stt_non_latin", f"Non-Latin transcript returned: {text[:60]!r}", stt_ms=stt_ms)
            self.record("stt", rc=rc, empty=empty, non_latin=non_lat, stt_ms=stt_ms, text=(text or "")[:100], err=(err or "")[:80], **stats)
            return rc, text, err

        async def wrapped_recover(my_turn: int, msg: str) -> None:
            self.flag("error_recovery", f"turn {my_turn}: {msg[:120]}")
            await orig_recover(my_turn, msg)

        async def wrapped_speak(text: str, *args: Any, **kwargs: Any) -> int:
            speakable = is_speakable_text(text)
            if not speakable:
                self.flag("tts_dropped_unspeakable", f"TTS skipped non-Latin/empty chunk: {text[:80]!r}")
            t0 = time.monotonic()
            try:
                total = await orig_speak(text, *args, **kwargs)
            except Exception as exc:
                self.flag("tts_error", str(exc)[:140], text=text[:80])
                raise
            ms = round((time.monotonic() - t0) * 1000.0, 1)
            self.record("tts", speakable=speakable, bytes=total, ms=ms, text=text[:100])
            return total

        b._set_state = wrapped_set_state  # type: ignore[method-assign]
        b._on_utterance = wrapped_on_utterance  # type: ignore[method-assign]
        b._emit_hud = wrapped_emit_hud  # type: ignore[method-assign]
        b._transcribe_fn = wrapped_transcribe
        b._recover_from_error = wrapped_recover  # type: ignore[method-assign]
        b.speaker.speak_sentence = wrapped_speak  # type: ignore[method-assign]

    def snapshot(self) -> dict[str, Any]:
        b = self.bridge
        task_alive = b._active_turn_task is not None and not b._active_turn_task.done()
        if not b._duck_event.is_set() and b.state != "SPEAKING":
            self.flag("duck_event_stuck", f"_duck_event cleared while state={b.state}")
        return {
            "uptime_sec": round(time.monotonic() - self.started_at, 1),
            "bridge": b.status(),
            "internals": {
                "active_turn_task_alive": task_alive,
                "duck_event_is_set": b._duck_event.is_set(),
                "pending_queue": list(b._pending_queue),
                "pending_panel_prompt": bool(b._pending_panel_prompt),
                "tool_active": b._tool_active,
                "in_transcribe_count": self._in_transcribe_count,
                "bg_tasks": len(b._bg_tasks),
            },
            "counters": dict(self.counters),
            "inconsistency_count": len(self.inconsistencies),
        }


DASHBOARD_HTML = """<!doctype html><html><head><meta charset="utf-8">
<title>oa-voice Diagnostic Wrapper</title>
<style>
body{font:13px/1.4 ui-monospace,SFMono-Regular,monospace;background:#0f1117;color:#e5e7eb;margin:0;padding:16px}
h1,h2{margin:8px 0;font-size:15px} h1{font-size:18px}
.row{display:grid;grid-template-columns:1fr 1fr;gap:12px;margin-bottom:12px}
.card{background:#181b24;border:1px solid #2a2f3d;border-radius:8px;padding:12px;overflow:auto;max-height:360px}
pre{margin:0;white-space:pre-wrap;word-break:break-word;font-size:12px}
button{background:#2563eb;color:#fff;border:0;border-radius:6px;padding:6px 10px;margin-right:6px;cursor:pointer}
button.warn{background:#b91c1c}
input{background:#0f1117;color:#e5e7eb;border:1px solid #374151;border-radius:6px;padding:6px;width:240px}
.bad{color:#f87171}.ok{color:#4ade80}
</style></head><body>
<h1>oa-voice Diagnostic Wrapper</h1>
<div style="margin-bottom:12px">
  <button onclick="cmd('start')">Start</button>
  <button onclick="cmd('stop')">Stop</button>
  <button class="warn" onclick="cmd('interrupt')">Interrupt</button>
  <button onclick="cmd('new_session')">New Session</button>
  <input id="say" placeholder="Inject prompt (bypass STT)...">
  <button onclick="cmd('say',document.getElementById('say').value)">Say</button>
</div>
<div class="row">
  <div class="card"><h2>Live State &amp; Internals</h2><pre id="state">loading...</pre></div>
  <div class="card"><h2>Detected Inconsistencies</h2><pre id="inc">loading...</pre></div>
</div>
<div class="row">
  <div class="card"><h2>Preflight &amp; History Audit</h2><pre id="audit">loading...</pre></div>
  <div class="card"><h2>Recent Events</h2><pre id="events">loading...</pre></div>
</div>
<script>
async function cmd(c,arg=''){await fetch('/api/cmd',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({cmd:c,arg})});refresh();}
async function refresh(){
  const [s,i,e]=await Promise.all([fetch('/api/state').then(r=>r.json()),fetch('/api/inconsistencies').then(r=>r.json()),fetch('/api/events?limit=80').then(r=>r.json())]);
  document.getElementById('state').textContent=JSON.stringify(s,null,2);
  document.getElementById('inc').textContent=JSON.stringify(i,null,2);
  document.getElementById('events').textContent=JSON.stringify(e.events.slice().reverse(),null,2);
}
async function loadAudit(){document.getElementById('audit').textContent=JSON.stringify(await fetch('/api/audit').then(r=>r.json()),null,2);}
loadAudit();refresh();setInterval(refresh,1000);setInterval(loadAudit,10000);
</script></body></html>
"""


async def handle_cmd(monitor: DiagnosticMonitor, body: dict[str, Any], *, dry_run: bool) -> dict[str, Any]:
    cmd = str(body.get("cmd") or "").strip().lower()
    arg = str(body.get("arg") or "").strip()
    b = monitor.bridge
    monitor.record("cmd", cmd=cmd, arg=arg[:80], dry_run=dry_run)
    if dry_run and cmd in ("start", "say", "toggle"):
        return {"ok": False, "error": "server started with --dry-run (mic/agent disabled)"}
    if cmd == "start":
        return await b.cmd_start()
    if cmd == "stop":
        return await b.cmd_stop()
    if cmd == "interrupt":
        return await b.cmd_interrupt()
    if cmd == "toggle":
        return await b.cmd_toggle()
    if cmd == "new_session":
        return await b.cmd_new_session()
    if cmd == "switch":
        return await b.cmd_switch_backend(arg)
    if cmd == "say":
        if not arg:
            return {"ok": False, "error": "arg is required for cmd='say'"}
        b.turn_id += 1
        turn = b.turn_id
        b._set_state("PROCESSING", phase="thinking", ducked=False, text=arg[:140])
        b._active_turn_task = asyncio.create_task(b._run_agent_and_tts(arg, turn))
        return {"ok": True, "turn_id": turn, "injected": arg}
    return {"ok": False, "error": f"unknown cmd: {cmd!r}"}


async def _send_http(writer: asyncio.StreamWriter, status: int, content_type: str, body: bytes) -> None:
    reason = {200: "OK", 400: "Bad Request", 404: "Not Found"}.get(status, "Error")
    hdr = (
        f"HTTP/1.1 {status} {reason}\r\n"
        f"Content-Type: {content_type}\r\n"
        f"Content-Length: {len(body)}\r\n"
        "Connection: close\r\n\r\n"
    ).encode("ascii")
    writer.write(hdr + body)
    await writer.drain()


async def serve_http(
    host: str,
    port: int,
    monitor: DiagnosticMonitor,
    *,
    dry_run: bool = False,
    audit_fn: Any = run_audit,
) -> asyncio.Server:
    async def _client(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            req_line = await asyncio.wait_for(reader.readline(), timeout=5.0)
            if not req_line:
                return
            parts = req_line.decode("latin1").strip().split()
            if len(parts) < 2:
                return
            method, target = parts[0], parts[1]
            headers: dict[str, str] = {}
            while True:
                line = await asyncio.wait_for(reader.readline(), timeout=5.0)
                if line in (b"\r\n", b"\n", b""):
                    break
                if b":" in line:
                    k, v = line.decode("latin1").split(":", 1)
                    headers[k.strip().lower()] = v.strip()
            parsed = urlparse(target)
            path = parsed.path
            qs = parse_qs(parsed.query)
            if method == "GET" and path == "/":
                await _send_http(writer, 200, "text/html; charset=utf-8", DASHBOARD_HTML.encode("utf-8"))
                return
            if method == "GET" and path == "/api/state":
                payload = monitor.snapshot()
            elif method == "GET" and path == "/api/events":
                limit = max(1, min(400, int((qs.get("limit") or ["200"])[0])))
                payload = {"events": list(monitor.events)[-limit:], "total": len(monitor.events)}
            elif method == "GET" and path == "/api/inconsistencies":
                payload = {"inconsistencies": list(monitor.inconsistencies)}
            elif method == "GET" and path == "/api/audit":
                payload = await asyncio.to_thread(audit_fn)
            elif method == "POST" and path == "/api/cmd":
                length = int(headers.get("content-length") or 0)
                raw = await asyncio.wait_for(reader.readexactly(length), timeout=5.0) if length else b"{}"
                try:
                    body = json.loads(raw.decode("utf-8"))
                except json.JSONDecodeError:
                    await _send_http(writer, 400, "application/json", b'{"ok":false,"error":"invalid json"}')
                    return
                payload = await handle_cmd(monitor, body, dry_run=dry_run)
            else:
                await _send_http(writer, 404, "application/json", b'{"ok":false,"error":"not found"}')
                return
            await _send_http(writer, 200, "application/json", json.dumps(payload, ensure_ascii=False).encode("utf-8"))
        except (OSError, TimeoutError, asyncio.IncompleteReadError, ValueError):
            pass
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except OSError:
                pass

    return await asyncio.start_server(_client, host, port)


async def _async_main(args: argparse.Namespace) -> int:
    if args.audit_only:
        report = run_audit()
        print(json.dumps(report, indent=2, ensure_ascii=False))
        return 1 if any(f["severity"] == "blocker" for f in report["findings"]) else 0

    bridge = VoiceBridge()
    if args.no_hud:
        bridge._hud_enabled = False
    monitor = DiagnosticMonitor(bridge)
    server = await serve_http(args.host, args.port, monitor, dry_run=args.dry_run)
    print(f"[server.py] listening on http://{args.host}:{args.port} (dry_run={args.dry_run})", flush=True)
    if args.autostart and not args.dry_run:
        res = await bridge.cmd_start()
        print(f"[server.py] autostart: {res}", flush=True)
    try:
        async with server:
            await server.serve_forever()
    except (KeyboardInterrupt, asyncio.CancelledError):
        pass
    finally:
        await bridge.shutdown()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Diagnostic wrapper server around oa-voice (VoiceBridge)")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--audit-only", action="store_true", help="Run preflight/log/session audit and exit")
    parser.add_argument("--dry-run", action="store_true", help="Serve APIs/dashboard without starting mic/agent")
    parser.add_argument("--autostart", action="store_true", help="Call bridge.cmd_start() on server boot")
    parser.add_argument("--no-hud", action="store_true", help="Disable HUD socket publishing")
    return asyncio.run(_async_main(parser.parse_args(argv)))


if __name__ == "__main__":
    raise SystemExit(main())
