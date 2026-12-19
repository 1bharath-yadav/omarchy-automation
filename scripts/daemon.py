"""Local user daemon (omarchy-automationd) over $XDG_RUNTIME_DIR/omarchy-automation.sock."""

from __future__ import annotations

import json
import os
import signal
import socketserver
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from audit_macro import build_audit_step
from compositor import CompositorError, HyprlandCompositor, WindowInfo, image_px_to_logical
from grounding_layout import DetectedElement, cell_bounds
from hud_client import HudClient
from input_exec import InputExecutionError, InputExecutor, verify_window_bounds
from observe_ops import _grab_fast, build_observe_response, capture_with_wait
from perception import PerceptionEngine, dirty_tiles, tile_hashes
from run_engine import _compact_elements, execute_run
from safety import (
    AbortWatcher,
    SafetyPolicy,
    confirm_desktop_action,
    load_policy,
    match_destructive_pattern,
    match_privacy_zone,
    normalize_action_speed,
    resolve_app_rule,
)
from steering import AuditLogger, SteeringInbox
from wayscriber_keymap import clear_confirm_reticle, draw_confirm_reticle, execute_annotate_rpc


def default_socket_path() -> Path:
    runtime = os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    return Path(runtime) / "omarchy-automation.sock"


@dataclass
class FrameSnapshot:
    frame_id: str
    window: WindowInfo
    img_size: tuple[int, int]
    elements: list[DetectedElement]


class AutomationService:
    """Stateful handler for daemon RPC methods, frame snapshots, TTL unload, and safety."""

    def __init__(
        self,
        *,
        compositor: HyprlandCompositor | None = None,
        perception: PerceptionEngine | None = None,
        executor: InputExecutor | None = None,
        policy: SafetyPolicy | None = None,
        watcher: AbortWatcher | None = None,
        hud: HudClient | None = None,
        steering: SteeringInbox | None = None,
        audit: AuditLogger | None = None,
        confirm_fn=confirm_desktop_action,
        model_ttl_sec: float | None = None,
    ) -> None:
        self.compositor = compositor or HyprlandCompositor()
        self.perception = perception or PerceptionEngine()
        self.policy = policy or load_policy()
        self.watcher = watcher or AbortWatcher(cursor_fn=self.compositor.cursor_pos)
        has_layer_fn = getattr(self.compositor, "has_layer", None)
        self.executor = executor or InputExecutor(
            on_cursor_move=self.watcher.set_expected_cursor,
            move_cursor=getattr(self.compositor, "move_cursor", None),
            cursor_fn=self.compositor.cursor_pos,
            on_synthetic_keys=self.watcher.expect_synthetic_keys,
            is_overlay_active=(lambda: has_layer_fn("wayscriber")) if callable(has_layer_fn) else None,
        )
        self.hud = hud or HudClient()
        self.steering = steering or SteeringInbox()
        self.audit = audit or AuditLogger()
        self.confirm_fn = confirm_fn
        self.model_ttl_sec = float(os.environ.get("OMARCHY_AUTOMATION_MODEL_TTL", "300")) if model_ttl_sec is None else model_ttl_sec
        self._act_lock = threading.Lock()
        self._obs_lock = threading.Lock()
        self._active_observes = 0
        self._frames: dict[str, FrameSnapshot] = {}
        self._last_frame_id: str | None = None
        self._last_observe_ts = 0.0

    def maybe_unload_models(self, now: float | None = None) -> bool:
        cur = time.monotonic() if now is None else now
        with self._obs_lock:
            if self._active_observes > 0:
                return False
            if self._last_observe_ts and (cur - self._last_observe_ts) >= self.model_ttl_sec:
                self.perception.unload()
                self._last_observe_ts = 0.0
                return True
            return False

    def apply_strict(self, res: dict[str, Any]) -> dict[str, Any]:
        if self.policy.strict_exit and res.get("status") in ("cancelled_by_user", "aborted_by_user"):
            res["strict_exit"] = True
        return res

    def handle(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "windows":
            wins = [w.to_dict() for w in self.compositor.list_windows()]
            return {"count": len(wins), "total": len(wins), "windows": wins}
        if method == "observe":
            return self.observe_snapshot(params)
        if method == "act":
            return self._handle_act(params)
        if method == "annotate":
            return self._handle_annotate(params)
        if method == "safety_status":
            return {
                "evdev_active": self.watcher.evdev_active,
                "fallback_mode": self.watcher.fallback_mode,
                "rules_path": str(self.policy.rules_path),
                "pattern_count": len(self.policy.patterns),
                "strict_exit": self.policy.strict_exit,
                "action_speed": self.policy.action_speed,
                "audit_path": str(self.audit.path),
            }
        if method == "abort":
            was_busy = self._act_lock.locked()
            self.watcher.trigger_abort()
            self.hud.clear()
            self.audit.log("abort", had_active_run=was_busy)
            return {"aborted": True, "had_active_run": was_busy}
        if method == "interrupt":
            was_busy = self._act_lock.locked()
            self.watcher.trigger_interrupt()
            self.hud.banner(state="interrupted", text="Interrupted by user", ttl_ms=2500)
            self.audit.log("interrupt", had_active_run=was_busy)
            return {"interrupted": True, "had_active_run": was_busy}
        if method == "steer":
            was_busy = self._act_lock.locked()
            interrupt = bool(params.get("interrupt", True))
            ttl = params.get("ttl_sec")
            pushed = self.steering.push(str(params.get("text") or ""), ttl_sec=float(ttl) if ttl is not None else None)
            if interrupt:
                self.watcher.trigger_interrupt()
            self.hud.banner(
                state="interrupted" if interrupt else "acting",
                text="Steering queued",
                ttl_ms=2500,
            )
            self.audit.log(
                "steer",
                status="interrupted" if (interrupt and was_busy) else "queued",
                target=pushed["text"][:120],
            )
            return {"steered": True, "interrupted": bool(interrupt and was_busy), **pushed}
        raise InputExecutionError("unknown_method", f"unknown RPC method {method!r}")

    def _ensure_visible_focus(self, win: WindowInfo) -> bool:
        has_special = getattr(self.compositor, "has_active_special", None)
        if not win.focused or (callable(has_special) and has_special()):
            switched = self.compositor.focus_window(win.address)
            time.sleep(0.25 if switched else 0.08)
            return True
        return False

    def observe_snapshot(
        self,
        params: dict[str, Any],
        *,
        abort_event: Any = None,
        interrupt_event: Any = None,
        consume_steering: bool = True,
    ) -> dict[str, Any]:
        with self._obs_lock:
            self._active_observes += 1
        self.hud.banner(state="observing", text="Observing window", ttl_ms=3000)
        try:
            req_win = params.get("window")
            win = self.compositor.resolve_window(req_win)
            if deny_rule := match_privacy_zone(self.policy, app=win.app, title=win.title):
                self.audit.log("privacy_block", app=win.app, action="observe", rule=deny_rule, window=win.address)
                raise InputExecutionError("denied_privacy_zone", f"blocked by privacy rule {deny_rule!r}")
            if (req_win or not win.focused) and self._ensure_visible_focus(win):
                win = self.compositor.resolve_window(win.address)
            wait_change = bool(params.get("wait_change", False))
            wait_text = params.get("wait_text")
            until_stable = bool(params.get("until_stable", False))
            img, parsed, timed_out = capture_with_wait(
                self.compositor, self.perception, win,
                wait_change=wait_change, wait_text=wait_text, until_stable=until_stable,
                stable_ms=int(params.get("stable_ms") or 300), blink_tiles=int(params.get("blink_tiles") or 1),
                timeout_ms=int(params.get("timeout_ms") or 2500), poll_ms=int(params.get("poll_ms") or 80),
                include_ascii=bool(params.get("ascii", False)), crop_spec=params.get("crop"),
                abort_event=abort_event, interrupt_event=interrupt_event,
            )
            img_size = (int(img.shape[1]), int(img.shape[0])) if hasattr(img, "shape") else img.size
            frame_id = uuid.uuid4().hex[:12]
            self._frames[frame_id] = FrameSnapshot(frame_id=frame_id, window=win, img_size=img_size, elements=parsed.elements)
            self._last_frame_id = frame_id
            while len(self._frames) > 12:
                self._frames.pop(next(iter(self._frames)), None)

            out = build_observe_response(win, frame_id, parsed, params)
            if (app_rule := resolve_app_rule(self.policy, win.app)) and app_rule.instructions:
                out["app_instructions"] = app_rule.instructions
            if wait_change or wait_text or until_stable:
                out["timed_out"] = timed_out
            if consume_steering and (note := self.steering.consume()):
                out["steering_note"] = note
            return out
        finally:
            with self._obs_lock:
                self._active_observes = max(0, self._active_observes - 1)
                self._last_observe_ts = time.monotonic()
            self.hud.clear()

    def _resolve_spec(
        self,
        *,
        snap: FrameSnapshot | None,
        target: int | None = None,
        cell: str | None = None,
        xy: list[int] | tuple[int, int] | None = None,
        spec: str | None = None,
    ) -> tuple[tuple[int, int] | None, DetectedElement | None]:
        if spec:
            if spec.startswith("id:"):
                target = int(spec[3:])
            elif spec.startswith("cell:"):
                cell = spec[5:]
            elif spec.startswith("xy:"):
                parts = spec[3:].split(",")
                xy = (int(parts[0]), int(parts[1]))
            else:
                raise InputExecutionError("invalid_args", f"invalid coordinate spec {spec!r}")
        if xy is not None:
            return (int(xy[0]), int(xy[1])), None
        if target is not None:
            if snap is None:
                raise InputExecutionError("unknown_target", "no observe frame available; run observe first")
            el = next((item for item in snap.elements if item.id == int(target)), None)
            if el is None:
                raise InputExecutionError("unknown_target", f"target {target} not found in frame {snap.frame_id}")
            cx, cy = (el.box[0] + el.box[2]) / 2.0, (el.box[1] + el.box[3]) / 2.0
            return image_px_to_logical(cx, cy, snap.window, snap.img_size), el
        if cell is not None:
            if snap is None:
                raise InputExecutionError("unknown_target", "no observe frame available; run observe first")
            bx1, by1, bx2, by2 = cell_bounds(cell, *snap.img_size)
            return image_px_to_logical((bx1 + bx2) / 2.0, (by1 + by2) / 2.0, snap.window, snap.img_size), None
        return None, None

    def execute_step(self, params: dict[str, Any], *, clear_hud: bool = True, manage_watcher: bool = True) -> dict[str, Any]:
        action = str(params.get("action") or "")
        if action == "wait":
            time.sleep(max(0.0, float(params.get("ms") or 100) / 1000.0))
            return {"status": "ok", "changed_tiles": 0}

        explicit_fid = params.get("frame_id")
        req_win = params.get("window")
        fid = explicit_fid if explicit_fid is not None else self._last_frame_id
        snap = self._frames.get(str(fid)) if fid else None
        if snap is not None and req_win and snap.window.address != req_win:
            if explicit_fid:
                raise InputExecutionError("stale_frame", f"frame {fid} belongs to window {snap.window.address}, not {req_win}")
            snap = None
        win_addr = req_win or (snap.window.address if snap else None)

        target_xy, target_el = self._resolve_spec(snap=snap, target=params.get("target"), cell=params.get("cell"), xy=params.get("xy"))
        from_xy, _ = self._resolve_spec(snap=snap, spec=params.get("from"))
        to_xy, _ = self._resolve_spec(snap=snap, spec=params.get("to"))

        cur_win: WindowInfo | None = None
        if win_addr:
            expected_bounds = (snap.window.x, snap.window.y, snap.window.w, snap.window.h) if (snap is not None and win_addr == snap.window.address) else None
            cur_win = verify_window_bounds(self.compositor.list_windows(), str(win_addr), expected_bounds)
            self._ensure_visible_focus(cur_win)

        if cur_win is not None and (deny_rule := match_privacy_zone(self.policy, app=cur_win.app, title=cur_win.title)):
            self.audit.log("privacy_block", app=cur_win.app, action=action, rule=deny_rule, window=win_addr or "")
            return self.apply_strict({"status": "denied_privacy_zone", "window": win_addr or "", "matched_rule": deny_rule})

        app_name = cur_win.app if cur_win else (snap.window.app if snap else "")
        label = target_el.label if target_el else ""
        neighbor = target_el.neighbor if target_el else ""
        key_val = str(params.get("key") or "")
        if action == "press" and not target_el and key_val.strip().lower() in ("return", "enter") and cur_win:
            neighbor = f"{neighbor} {cur_win.title}".strip()
        matched = match_destructive_pattern(self.policy, app=app_name, label=label, neighbor=neighbor, text=str(params.get("text") or ""), key=key_val)
        if matched:
            self.hud.banner(state="waiting_confirm", text=f"Confirm: {matched}", ttl_ms=max(2000, self.policy.prompt_timeout_sec * 1000))
            target_desc = label or neighbor or str(params.get("text") or key_val or matched)
            drew_reticle = draw_confirm_reticle(
                self.executor, self.compositor, snap=snap, target_el=target_el, target_xy=target_xy,
                from_xy=from_xy, to_xy=to_xy, image_px_to_logical=image_px_to_logical, error_cls=InputExecutionError,
            )
            try:
                approved = self.confirm_fn(app=app_name, action=action, target_desc=target_desc, timeout_sec=self.policy.prompt_timeout_sec)
            finally:
                if drew_reticle:
                    clear_confirm_reticle(self.executor, InputExecutionError)
                    time.sleep(0.04)
            self.audit.log(
                "confirm_allow" if approved else "confirm_cancel",
                app=app_name, action=action, target=target_desc[:120], rule=matched, window=win_addr or "",
            )
            if not approved:
                if clear_hud:
                    self.hud.clear()
                return self.apply_strict({"status": "cancelled_by_user", "window": win_addr or "", "matched_rule": matched})

        if cur_win is not None and (drift := self._check_focus_drift(cur_win)):
            self.audit.log("focus_drift", app=cur_win.app, action=action, window=win_addr or "", actual_window=drift["focused_window"])
            return self.apply_strict({"status": "focus_drift", "window": win_addr or "", **drift})

        raw_speed = params.get("speed")
        app_rule = resolve_app_rule(self.policy, app_name)
        default_speed = app_rule.speed if app_rule and app_rule.speed else self.policy.action_speed
        speed = normalize_action_speed(raw_speed) if raw_speed is not None else default_speed

        pre_hashes: list[str] | None = None
        if cur_win is not None:
            try:
                pre_hashes = tile_hashes(_grab_fast(self.compositor, cur_win))
            except (CompositorError, OSError):
                pre_hashes = None

        if manage_watcher:
            self.watcher.begin_run(expected_cursor=target_xy or from_xy)
        elif target_xy or from_xy:
            self.watcher.set_expected_cursor(target_xy or from_xy)  # type: ignore[arg-type]
        try:
            res = self.executor.execute(
                action, target_xy=target_xy, from_xy=from_xy, to_xy=to_xy,
                direction=str(params.get("dir") or "down"), steps=int(params.get("steps") or 3),
                text=params.get("text"), key=params.get("key"),
                raw=bool(params.get("raw", False)), speed=speed,
                abort_event=self.watcher.abort_event, interrupt_event=self.watcher.interrupt_event,
            )
        finally:
            if manage_watcher:
                self.watcher.end_run()
            if clear_hud:
                self.hud.clear()

        if res.get("status") == "ok" and cur_win is not None and pre_hashes is not None:
            time.sleep(0.05)
            try:
                changed = len(dirty_tiles(pre_hashes, tile_hashes(_grab_fast(self.compositor, cur_win))))
                if changed == 0 and params.get("expect_change"):
                    time.sleep(0.08)
                    changed = len(dirty_tiles(pre_hashes, tile_hashes(_grab_fast(self.compositor, cur_win))))
                res["changed_tiles"] = changed
                if changed == 0 and params.get("expect_change"):
                    res["status"] = "no_change"
            except (CompositorError, OSError):
                pass
        res["window"] = win_addr or ""
        step_spec = (
            build_audit_step(action=action, params=params, target_xy=target_xy, from_xy=from_xy, to_xy=to_xy, key_val=key_val, speed=speed)
            if res.get("status") == "ok" else None
        )
        self.audit.log(
            "act", app=app_name, action=action, status=res.get("status"), speed=speed, window=win_addr or "",
            target=(label or key_val or params.get("cell") or (str(target_xy) if target_xy else None)), step=step_spec,
        )
        return self.apply_strict(res)

    def _check_focus_drift(self, expected: WindowInfo) -> dict[str, str] | None:
        focused = next((w for w in self.compositor.list_windows() if w.focused), None)
        if focused is not None and focused.address != expected.address:
            return {"focused_window": focused.address, "focused_app": focused.app}
        return None

    def attach_post_observe(self, res: dict[str, Any], params: dict[str, Any], *, consume_steering: bool = True) -> dict[str, Any]:
        if not params.get("observe") or res.get("status") != "ok":
            return res
        obs = self.observe_snapshot(
            {"window": res.get("window") or params.get("window"), "ascii": bool(params.get("ascii", False)), "limit": int(params.get("limit") or 180)},
            consume_steering=consume_steering,
        )
        out = {**res, "frame_id": obs["frame_id"], "count": obs["count"], "total": obs["total"], "elements": _compact_elements(obs["elements"])}
        return {**out, "ascii_map": obs["ascii_map"]} if "ascii_map" in obs else out

    def _handle_act(self, params: dict[str, Any]) -> dict[str, Any]:
        if not self._act_lock.acquire(blocking=False):
            raise InputExecutionError("daemon_busy", "another act call is already running")
        restore_addr = ""
        if params.get("restore_focus") and callable(getattr(self.compositor, "active_window_address", None)):
            try:
                restore_addr = str(self.compositor.active_window_address() or "")
            except (CompositorError, OSError):
                restore_addr = ""
        out: dict[str, Any] = {}
        try:
            if str(params.get("action") or "") == "run":
                out = execute_run(self, params)
                return out
            pre_note = self.steering.consume()
            self.hud.banner(state="acting", text=str(params.get("action") or "act"), ttl_ms=2500)
            res = self.execute_step(params, clear_hud=True, manage_watcher=True)
            out = self.attach_post_observe(res, params, consume_steering=False)
            note = self.steering.consume() or pre_note
            if note:
                out["steering_note"] = note
            return out
        finally:
            if restore_addr and out.get("window") and restore_addr != out.get("window"):
                try:
                    self.compositor.focus_window(restore_addr)
                    out["restored_focus"] = restore_addr
                except (CompositorError, OSError):
                    pass
            self._act_lock.release()

    def _handle_annotate(self, params: dict[str, Any]) -> dict[str, Any]:
        if not self._act_lock.acquire(blocking=False):
            raise InputExecutionError("daemon_busy", "another act or annotate call is already running")
        try:
            return execute_annotate_rpc(
                self,
                params,
                verify_window_bounds=verify_window_bounds,
                image_px_to_logical=image_px_to_logical,
                cell_bounds=cell_bounds,
                error_cls=InputExecutionError,
            )
        finally:
            self._act_lock.release()


class _UnixRpcServer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True

    def __init__(self, sock_path: Path, service: AutomationService) -> None:
        self.service = service
        super().__init__(str(sock_path), _RpcHandler)


class _RpcHandler(socketserver.StreamRequestHandler):
    def handle(self) -> None:
        while True:
            raw = self.rfile.readline()
            if not raw:
                break
            req_id = ""
            try:
                req = json.loads(raw.decode("utf-8"))
                req_id = str(req.get("id") or "")
                result = self.server.service.handle(str(req.get("method") or ""), req.get("params") or {})  # type: ignore[attr-defined]
                resp = {"id": req_id, "ok": True, "result": result}
            except (CompositorError, InputExecutionError, ValueError, json.JSONDecodeError) as exc:
                resp = {"id": req_id, "ok": False, "error": {"code": getattr(exc, "code", "error"), "message": str(exc)}}
            self.wfile.write((json.dumps(resp, separators=(",", ":")) + "\n").encode("utf-8"))
            self.wfile.flush()


def serve_forever(sock_path: Path | None = None, service: AutomationService | None = None) -> None:
    target = sock_path or default_socket_path()
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if target.exists():
        target.unlink()
    svc = service or AutomationService()
    svc.watcher.start()
    server = _UnixRpcServer(target, svc)
    os.chmod(target, 0o600)
    stop_event = threading.Event()
    threading.Thread(target=lambda: [svc.maybe_unload_models() for _ in iter(lambda: stop_event.wait(15.0), True)], daemon=True).start()

    def _shutdown(_signum: int, _frame: Any) -> None:
        stop_event.set()
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _shutdown)
    signal.signal(signal.SIGINT, _shutdown)
    try:
        server.serve_forever(poll_interval=0.25)
    finally:
        stop_event.set()
        svc.hud.close()
        svc.watcher.stop()
        server.server_close()
        if target.exists():
            target.unlink()


if __name__ == "__main__":
    serve_forever()
