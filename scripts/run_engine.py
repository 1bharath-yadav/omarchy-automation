"""Cross-window batch step engine with HUD telemetry and stateless continuation."""

from __future__ import annotations

import time
from typing import Any

from compositor import CompositorError
from input_exec import InputExecutionError

COMPACT_FIELDS = ("id", "kind", "label", "cell", "neighbor")


def _compact_elements(elements: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{k: el[k] for k in COMPACT_FIELDS if k in el} for el in elements]


def _interrupt_sleep(ms: float, watcher: Any) -> str | None:
    deadline = time.monotonic() + max(0.0, ms / 1000.0)
    while True:
        if watcher.abort_event.is_set():
            return "aborted_by_user"
        if watcher.interrupt_event.is_set():
            return "interrupted_by_user"
        rem = deadline - time.monotonic()
        if rem <= 0:
            return None
        time.sleep(min(0.02, rem))


def _banner_label(step: dict[str, Any], action: str) -> str:
    if action == "wait_text":
        return f"wait_text: {str(step.get('text') or '')[:32]}"
    if action == "paste":
        return "paste"
    target = step.get("target") or step.get("cell") or step.get("key") or ""
    return f"{action} {target}".strip()[:40]


def execute_run(service: Any, params: dict[str, Any]) -> dict[str, Any]:
    steps = list(params.get("steps") or [])
    if not steps:
        raise InputExecutionError("invalid_args", "act run requires non-empty 'steps'")

    cur_win_addr = str(params.get("window") or "")
    cur_frame_id = str(params.get("frame_id") or "")
    default_speed = params.get("speed")
    queued_note = service.steering.consume()
    total_steps = len(steps)
    executed = 0
    total_changed = 0

    def _finish_interrupt(idx: int, win_addr: str) -> dict[str, Any]:
        service.hud.banner(state="interrupted", text="Interrupted by user — inspect to continue", ttl_ms=3000)
        out: dict[str, Any] = {
            "status": "interrupted_by_user",
            "steps_executed": idx,
            "remaining_steps": steps[idx:],
            "changed_tiles": total_changed,
            "window": win_addr,
        }
        note = service.steering.peek() or queued_note
        if note:
            out["steering_note"] = note
        try:
            obs = service.observe_snapshot(
                {"window": win_addr or None, "limit": int(params.get("limit") or 180)},
                consume_steering=False,
            )
            out.update({"frame_id": obs["frame_id"], "count": obs["count"], "total": obs["total"], "elements": _compact_elements(obs["elements"])})
        except (CompositorError, InputExecutionError, OSError):
            pass
        service.audit.log("act_run", action="run", status="interrupted_by_user", steps_executed=idx, window=win_addr)
        return out

    no_change_streak = 0
    if callable(getattr(service.hud, "task_set", None)):
        service.hud.task_set("act-run", title=f"Run ({total_steps} steps)", state="working", status_text=f"Step 1/{total_steps}")
    service.watcher.begin_run()
    try:
        for idx, step in enumerate(steps):
            if service.watcher.abort_event.is_set():
                return service.apply_strict({"status": "aborted_by_user", "steps_executed": executed, "changed_tiles": total_changed, "window": cur_win_addr})
            if service.watcher.interrupt_event.is_set():
                return _finish_interrupt(idx, cur_win_addr)

            step_win = str(step.get("window") or "")
            if step_win and step_win != cur_win_addr and "frame_id" not in step:
                # Cross-window transition: drop previous window's frame_id so stale bounds are not inherited.
                cur_frame_id = ""
            eff_win = step_win or cur_win_addr
            eff_fid = str(step.get("frame_id") or cur_frame_id)
            action = str(step.get("action") or "")

            service.hud.banner(state="acting", text=_banner_label(step, action), step=idx + 1, total=total_steps)

            if action == "wait":
                stop = _interrupt_sleep(float(step.get("ms") or 100), service.watcher)
                if stop == "aborted_by_user":
                    return service.apply_strict({"status": "aborted_by_user", "steps_executed": executed, "changed_tiles": total_changed, "window": eff_win})
                if stop == "interrupted_by_user":
                    return _finish_interrupt(idx, eff_win)
                executed += 1
                continue

            if action in ("observe", "wait_text"):
                obs_req: dict[str, Any] = {
                    "window": eff_win or None,
                    "find": step.get("find"),
                    "region": step.get("region"),
                    "until_stable": bool(step.get("until_stable", False)),
                    "stable_ms": int(step.get("stable_ms") or 300),
                    "blink_tiles": int(step.get("blink_tiles") or 1),
                    "timeout_ms": int(step.get("timeout_ms") or 2500),
                    "limit": int(step.get("limit") or 180),
                }
                if action == "wait_text":
                    txt = str(step.get("text") or "")
                    if not txt:
                        raise InputExecutionError("invalid_args", "wait_text step requires 'text'")
                    obs_req["wait_text"] = txt
                obs = service.observe_snapshot(
                    obs_req,
                    abort_event=service.watcher.abort_event,
                    interrupt_event=service.watcher.interrupt_event,
                    consume_steering=False,
                )
                if service.watcher.abort_event.is_set():
                    return service.apply_strict({"status": "aborted_by_user", "steps_executed": executed, "changed_tiles": total_changed, "window": eff_win})
                if service.watcher.interrupt_event.is_set():
                    return _finish_interrupt(idx, eff_win)
                cur_win_addr = str((obs.get("window") or {}).get("address") or eff_win)
                cur_frame_id = str(obs.get("frame_id") or cur_frame_id)
                total_changed += int(obs.get("changed_tiles") or 0)
                if action == "wait_text" and obs.get("timed_out"):
                    return {
                        "status": "assertion_timeout",
                        "steps_executed": executed,
                        "remaining_steps": steps[idx:],
                        "changed_tiles": total_changed,
                        "window": cur_win_addr,
                        "frame_id": cur_frame_id,
                    }
                executed += 1
                continue

            merged = {
                **({"window": eff_win} if eff_win else {}),
                **({"frame_id": eff_fid} if eff_fid else {}),
                **({"speed": default_speed} if default_speed is not None else {}),
                **step,
            }
            res = service.execute_step(merged, clear_hud=False, manage_watcher=False)
            cur_win_addr = str(res.get("window") or eff_win)
            total_changed += int(res.get("changed_tiles") or 0)
            st = res.get("status")
            if st == "aborted_by_user":
                return service.apply_strict({"status": "aborted_by_user", "steps_executed": executed, "changed_tiles": total_changed, "window": cur_win_addr})
            if st == "interrupted_by_user":
                return _finish_interrupt(idx, cur_win_addr)
            if st != "ok":
                res["steps_executed"] = executed
                res["remaining_steps"] = steps[idx:]
                res["changed_tiles"] = total_changed
                return res
            executed += 1
            if action in ("click", "dblclick", "drag", "scroll", "type", "paste", "press"):
                delta = res.get("changed_tiles")
                if delta == 0:
                    no_change_streak += 1
                elif delta is not None:
                    no_change_streak = 0
                if no_change_streak >= 3:
                    service.hud.banner(state="paused", text="No UI change (3x) — inspect or steer", ttl_ms=4000)
                    service.audit.log("circuit_breaker", action="run", steps_executed=executed, window=cur_win_addr)
                    out: dict[str, Any] = {
                        "status": "circuit_breaker",
                        "reason": "no_change_3x",
                        "steps_executed": executed,
                        "remaining_steps": steps[idx + 1 :],
                        "changed_tiles": total_changed,
                        "window": cur_win_addr,
                    }
                    if note := (service.steering.consume() or queued_note):
                        out["steering_note"] = note
                    try:
                        obs = service.observe_snapshot({"window": cur_win_addr or None, "limit": int(params.get("limit") or 180)}, consume_steering=False)
                        out.update({"frame_id": obs["frame_id"], "count": obs["count"], "total": obs["total"], "elements": _compact_elements(obs["elements"])})
                    except (CompositorError, InputExecutionError, OSError):
                        pass
                    return out

        out = service.attach_post_observe(
            {"status": "ok", "steps_executed": executed, "changed_tiles": total_changed, "window": cur_win_addr, "frame_id": cur_frame_id or None},
            params,
            consume_steering=False,
        )
        note = service.steering.consume() or queued_note
        if note:
            out["steering_note"] = note
        service.audit.log("act_run", action="run", status=out.get("status"), steps_executed=executed, window=cur_win_addr)
        return out
    finally:
        service.watcher.end_run()
        if callable(getattr(service.hud, "task_done", None)):
            service.hud.task_done("act-run")
        if not service.watcher.interrupt_event.is_set():
            service.hud.clear()
