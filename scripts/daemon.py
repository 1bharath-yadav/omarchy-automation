"""Local user daemon (omarchy-automationd) over $XDG_RUNTIME_DIR/omarchy-automation.sock."""

from __future__ import annotations

import json
import os
import signal
import socket
import socketserver
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from compositor import CompositorError, HyprlandCompositor, WindowInfo, image_px_to_logical
from grounding_layout import DetectedElement, cell_bounds
from input_exec import InputExecutionError, InputExecutor, verify_window_bounds
from perception import PerceptionEngine
from safety import (
    AbortWatcher,
    SafetyPolicy,
    confirm_desktop_action,
    load_policy,
    match_destructive_pattern,
)


def default_socket_path() -> Path:
    runtime = os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    return Path(runtime) / "omarchy-automation.sock"


def default_omaviz_socket_path() -> Path:
    runtime = os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    return Path(runtime) / "omaviz.sock"


@dataclass
class FrameSnapshot:
    frame_id: str
    window: WindowInfo
    img_size: tuple[int, int]
    elements: list[DetectedElement]


def emit_omaviz_event(event: dict[str, Any], sock_path: Path | None = None) -> None:
    """Best-effort non-blocking overlay event emission to omaviz.sock."""
    target = sock_path or default_omaviz_socket_path()
    if not target.exists():
        return
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(0.1)
            client.connect(str(target))
            client.sendall((json.dumps(event, separators=(",", ":")) + "\n").encode("utf-8"))
    except OSError:
        return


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
        omaviz_sock: Path | None = None,
        confirm_fn=confirm_desktop_action,
        model_ttl_sec: float | None = None,
    ) -> None:
        self.compositor = compositor or HyprlandCompositor()
        self.perception = perception or PerceptionEngine()
        self.policy = policy or load_policy()
        self.watcher = watcher or AbortWatcher(cursor_fn=self.compositor.cursor_pos)
        has_layer_fn = getattr(self.compositor, "has_layer", None)
        mode_fn = (lambda: "hidden" if not has_layer_fn("wayscriber") else ("full" if has_layer_fn("wayscriber-toolbar-top") else "light")) if callable(has_layer_fn) else None
        self.executor = executor or InputExecutor(
            on_cursor_move=self.watcher.set_expected_cursor,
            move_cursor=getattr(self.compositor, "move_cursor", None),
            on_synthetic_keys=self.watcher.expect_synthetic_keys,
            is_overlay_active=(lambda: has_layer_fn("wayscriber")) if callable(has_layer_fn) else None,
            overlay_mode_fn=mode_fn,
        )
        self.omaviz_sock = omaviz_sock
        self.confirm_fn = confirm_fn
        self.model_ttl_sec = (
            float(os.environ.get("OMARCHY_AUTOMATION_MODEL_TTL", "300"))
            if model_ttl_sec is None
            else model_ttl_sec
        )
        self._act_lock = threading.Lock()
        self._frames: dict[str, FrameSnapshot] = {}
        self._last_frame_id: str | None = None
        self._last_observe_ts = 0.0

    def maybe_unload_models(self, now: float | None = None) -> bool:
        cur = time.monotonic() if now is None else now
        if self._last_observe_ts and (cur - self._last_observe_ts) >= self.model_ttl_sec:
            self.perception.unload()
            self._last_observe_ts = 0.0
            return True
        return False

    def handle(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "windows":
            return self._handle_windows()
        if method == "observe":
            return self._handle_observe(params)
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
            }
        if method == "abort":
            was_busy = self._act_lock.locked()
            self.watcher.trigger_abort()
            emit_omaviz_event({"event": "clear"}, self.omaviz_sock)
            return {"aborted": True, "had_active_run": was_busy}
        raise InputExecutionError("unknown_method", f"unknown RPC method {method!r}")

    def _ensure_visible_focus(self, win: WindowInfo) -> bool:
        has_special = getattr(self.compositor, "has_active_special", None)
        if not win.focused or (callable(has_special) and has_special()):
            switched = self.compositor.focus_window(win.address)
            time.sleep(0.25 if switched else 0.08)
            return True
        return False

    def _handle_windows(self) -> dict[str, Any]:
        wins = [w.to_dict() for w in self.compositor.list_windows()]
        return {"count": len(wins), "total": len(wins), "windows": wins}

    def _handle_observe(self, params: dict[str, Any]) -> dict[str, Any]:
        emit_omaviz_event({"event": "status", "state": "observing", "text": "observing"}, self.omaviz_sock)
        req_win = params.get("window")
        win = self.compositor.resolve_window(req_win)
        if req_win and self._ensure_visible_focus(win):
            win = self.compositor.resolve_window(win.address)
        img = self.compositor.capture_window(win)
        parsed = self.perception.parse(
            img,
            window_key=win.address,
            app_class=win.app,
            include_ascii=bool(params.get("ascii", False)),
            crop_spec=params.get("crop"),
        )
        self._last_observe_ts = time.monotonic()
        frame_id = uuid.uuid4().hex[:12]
        self._frames[frame_id] = FrameSnapshot(frame_id=frame_id, window=win, img_size=img.size, elements=parsed.elements)
        self._last_frame_id = frame_id
        if len(self._frames) > 8:
            oldest = next(iter(self._frames))
            self._frames.pop(oldest, None)

        limit = int(params.get("limit") or len(parsed.elements) or 100)
        rows = [el.to_dict() for el in parsed.elements[:limit]]
        out: dict[str, Any] = {
            "window": win.to_dict(),
            "frame_id": frame_id,
            "count": len(rows),
            "total": len(parsed.elements),
            "changed_tiles": parsed.changed_tiles,
            "cache_hit": parsed.cache_hit,
            "elements": rows,
        }
        if parsed.ascii_map is not None:
            out["ascii_map"] = parsed.ascii_map
        if parsed.crop_path is not None:
            out["crop_path"] = parsed.crop_path
        emit_omaviz_event({"event": "status", "state": "idle", "text": f"{len(parsed.elements)} targets"}, self.omaviz_sock)
        return out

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
            cx = (el.box[0] + el.box[2]) / 2.0
            cy = (el.box[1] + el.box[3]) / 2.0
            return image_px_to_logical(cx, cy, snap.window, snap.img_size), el
        if cell is not None:
            if snap is None:
                raise InputExecutionError("unknown_target", "no observe frame available; run observe first")
            bx1, by1, bx2, by2 = cell_bounds(cell, *snap.img_size)
            return image_px_to_logical((bx1 + bx2) / 2.0, (by1 + by2) / 2.0, snap.window, snap.img_size), None
        return None, None

    def _handle_act(self, params: dict[str, Any]) -> dict[str, Any]:
        if not self._act_lock.acquire(blocking=False):
            raise InputExecutionError("daemon_busy", "another act call is already running")
        try:
            action = str(params.get("action") or "")
            fid = params.get("frame_id") or self._last_frame_id
            snap = self._frames.get(str(fid)) if fid else None
            win_addr = params.get("window") or (snap.window.address if snap else None)

            target_xy, target_el = self._resolve_spec(
                snap=snap,
                target=params.get("target"),
                cell=params.get("cell"),
                xy=params.get("xy"),
            )
            from_xy, _ = self._resolve_spec(snap=snap, spec=params.get("from"))
            to_xy, _ = self._resolve_spec(snap=snap, spec=params.get("to"))

            if win_addr:
                expected_bounds = (
                    (snap.window.x, snap.window.y, snap.window.w, snap.window.h)
                    if (snap is not None and win_addr == snap.window.address)
                    else None
                )
                cur_win = verify_window_bounds(self.compositor.list_windows(), str(win_addr), expected_bounds)
                self._ensure_visible_focus(cur_win)

            app_name = snap.window.app if snap else ""
            label = target_el.label if target_el else ""
            neighbor = target_el.neighbor if target_el else ""
            matched = match_destructive_pattern(
                self.policy,
                app=app_name,
                label=label,
                neighbor=neighbor,
                text=str(params.get("text") or ""),
                key=str(params.get("key") or ""),
            )
            if matched:
                emit_omaviz_event({"event": "status", "state": "waiting_confirm", "text": matched}, self.omaviz_sock)
                target_desc = label or neighbor or str(params.get("text") or params.get("key") or matched)
                approved = self.confirm_fn(
                    app=app_name,
                    action=action,
                    target_desc=target_desc,
                    timeout_sec=self.policy.prompt_timeout_sec,
                )
                if not approved:
                    emit_omaviz_event({"event": "clear"}, self.omaviz_sock)
                    return {"status": "cancelled_by_user", "window": win_addr or "", "matched_rule": matched}

            if target_el is not None and snap is not None:
                lx, ly = image_px_to_logical(target_el.box[0], target_el.box[1], snap.window, snap.img_size)
                rx, ry = image_px_to_logical(target_el.box[2], target_el.box[3], snap.window, snap.img_size)
                emit_omaviz_event(
                    {"event": "highlight", "x": lx, "y": ly, "w": max(1, rx - lx), "h": max(1, ry - ly), "label": label or neighbor, "action": action},
                    self.omaviz_sock,
                )

            self.watcher.begin_run(expected_cursor=target_xy or from_xy)
            try:
                res = self.executor.execute(
                    action,
                    target_xy=target_xy,
                    from_xy=from_xy,
                    to_xy=to_xy,
                    direction=str(params.get("dir") or "down"),
                    steps=int(params.get("steps") or 3),
                    text=params.get("text"),
                    key=params.get("key"),
                    abort_event=self.watcher.abort_event,
                )
            finally:
                self.watcher.end_run()
                emit_omaviz_event({"event": "clear"}, self.omaviz_sock)

            res["window"] = win_addr or ""
            return res
        finally:
            self._act_lock.release()

    def _resolve_box_logical(
        self,
        *,
        snap: FrameSnapshot | None,
        target: int | None = None,
        cell: str | None = None,
    ) -> tuple[int, int, int, int] | None:
        if target is None and cell is None:
            return None
        if snap is None:
            raise InputExecutionError("unknown_target", "no observe frame available; run observe first")
        if target is not None:
            el = next((item for item in snap.elements if item.id == int(target)), None)
            if el is None:
                raise InputExecutionError("unknown_target", f"target {target} not found in frame {snap.frame_id}")
            bx1, by1, bx2, by2 = el.box
        else:
            bx1, by1, bx2, by2 = cell_bounds(str(cell), *snap.img_size)
        lx1, ly1 = image_px_to_logical(bx1, by1, snap.window, snap.img_size)
        lx2, ly2 = image_px_to_logical(bx2, by2, snap.window, snap.img_size)
        return (lx1, ly1, lx2, ly2)

    def _default_screen_box(self) -> tuple[int, int, int, int]:
        mons_fn = getattr(self.compositor, "monitors", None)
        if callable(mons_fn):
            mons = mons_fn()
            if mons:
                m = next((item for item in mons if item.focused), mons[0])
                return (m.x, m.y, m.x + round(m.width / max(0.1, m.scale)), m.y + round(m.height / max(0.1, m.scale)))
        return (0, 0, 1536, 864)

    def _build_single_annotate_ops(self, shape: str, params: dict[str, Any], lbox: tuple[int, int, int, int] | None, xy_point: tuple[int, int] | None) -> list[dict[str, Any]]:
        ops: list[dict[str, Any]] = []
        if params.get("color"):
            ops.append({"op": "style", "color": params["color"]})
        if shape == "sticky":
            pt = xy_point or ((lbox[0], max(0, lbox[1] - 28)) if lbox else None)
            if pt is None:
                raise InputExecutionError("invalid_args", "sticky requires --target, --cell, or --xy")
            ops.append({"op": "sticky", "xy": [pt[0], pt[1]], "text": params.get("text")})
        elif shape == "paste":
            pt = xy_point or (((lbox[0] + lbox[2]) // 2, (lbox[1] + lbox[3]) // 2) if lbox else None)
            op: dict[str, Any] = {"op": "paste", "image": params.get("image")}
            if pt is not None:
                op["xy"] = [pt[0], pt[1]]
            ops.append(op)
        elif shape == "style":
            ops.append({"op": "style", **{k: params[k] for k in ("color", "thickness", "font_size", "preset") if k in params}})
        elif shape == "board":
            ops.append({"op": "board", "board": params.get("board", "transparent")})
        elif shape in ("freeze", "undo", "redo"):
            ops.append({"op": shape, **({"steps": params["steps"]} if "steps" in params else {})})
        elif shape in ("path", "poly", "pen", "marker", "laser", "eraser"):
            op = {"op": shape, **{k: v for k, v in params.items() if k in ("d", "fit_box", "smooth_iters", "points", "center", "sides", "radius", "coord_space", "speed")}}
            if shape == "path" and lbox is not None and "fit_box" not in op and params.get("coord_space", "screen_logical") == "screen_logical":
                op["fit_box"] = list(lbox)
            ops.append(op)
        else:
            raise InputExecutionError("invalid_args", f"unsupported annotate shape {shape!r}")
        return ops

    def _handle_annotate(self, params: dict[str, Any]) -> dict[str, Any]:
        if not self._act_lock.acquire(blocking=False):
            raise InputExecutionError("daemon_busy", "another act or annotate call is already running")
        try:
            shape = str(params.get("shape") or "")
            if shape in ("clear", "hide") and "ops" not in params:
                self.watcher.begin_run()
                try:
                    return self.executor.annotate_wayscriber(shape, abort_event=self.watcher.abort_event)
                finally:
                    self.watcher.end_run()

            fid = params.get("frame_id") or self._last_frame_id
            snap = self._frames.get(str(fid)) if fid else None
            win_addr = params.get("window") or (snap.window.address if snap else None)
            cur_win = snap.window if snap else None
            if win_addr:
                cur_win = verify_window_bounds(self.compositor.list_windows(), str(win_addr), None)
                self._ensure_visible_focus(cur_win)

            from_xy, _ = self._resolve_spec(snap=snap, spec=params.get("from"))
            to_xy, _ = self._resolve_spec(snap=snap, spec=params.get("to"))
            xy_point, _ = self._resolve_spec(snap=snap, xy=params.get("xy"))
            anchor_spec = params.get("anchor")
            anchor_target = int(anchor_spec[3:]) if isinstance(anchor_spec, str) and anchor_spec.startswith("id:") else params.get("target")
            anchor_cell = anchor_spec[5:] if isinstance(anchor_spec, str) and anchor_spec.startswith("cell:") else params.get("cell")
            lbox = self._resolve_box_logical(snap=snap, target=anchor_target, cell=anchor_cell)

            if shape in ("box", "circle", "line", "arrow", "text") and "ops" not in params:
                if shape in ("box", "circle", "line") and from_xy is None and lbox is not None:
                    pad = 6 if shape != "line" else 0
                    from_xy = (max(0, lbox[0] - pad), max(0, lbox[1] - pad))
                    to_xy = (lbox[2] + pad, lbox[3] + pad)
                elif shape == "arrow" and (from_xy is None or to_xy is None) and lbox is not None:
                    to_xy = to_xy or (lbox[0], lbox[1])
                    from_xy = from_xy or (max(0, to_xy[0] - 70), max(0, to_xy[1] - 45))
                elif shape == "text" and from_xy is None:
                    from_xy = xy_point or ((lbox[0], max(0, lbox[1] - 28)) if lbox is not None else None)
                self.watcher.begin_run(expected_cursor=from_xy)
                try:
                    return self.executor.annotate_wayscriber(
                        shape, from_xy=from_xy, to_xy=to_xy, text=params.get("text"), abort_event=self.watcher.abort_event
                    )
                finally:
                    self.watcher.end_run()

            anchor_box = lbox or ((cur_win.x, cur_win.y, cur_win.x + cur_win.w, cur_win.y + cur_win.h) if cur_win else self._default_screen_box())
            ops = list(params["ops"]) if "ops" in params else self._build_single_annotate_ops(shape, params, lbox, xy_point)
            self.watcher.begin_run()
            try:
                j_raw = params.get("jitter_px")
                return self.executor.annotate_batch(
                    ops=ops, anchor_box=anchor_box, win=snap.window if snap else cur_win,
                    img_size=snap.img_size if snap else None,
                    coord_space=str(params.get("coord_space") or "screen_logical"),
                    speed=str(params.get("speed") or "fast"),
                    jitter_px=float(j_raw if j_raw is not None else 0.6),
                    board=str(params.get("board") or "transparent"),
                    abort_event=self.watcher.abort_event,
                )
            finally:
                self.watcher.end_run()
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
                method = str(req.get("method") or "")
                params = req.get("params") or {}
                result = self.server.service.handle(method, params)  # type: ignore[attr-defined]
                resp = {"id": req_id, "ok": True, "result": result}
            except (CompositorError, InputExecutionError, ValueError, json.JSONDecodeError) as exc:
                code = getattr(exc, "code", "error")
                resp = {"id": req_id, "ok": False, "error": {"code": code, "message": str(exc)}}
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

    def _ttl_loop() -> None:
        while not stop_event.wait(15.0):
            svc.maybe_unload_models()

    ttl_thread = threading.Thread(target=_ttl_loop, daemon=True)
    ttl_thread.start()

    def _shutdown(_signum: int, _frame: Any) -> None:
        stop_event.set()
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _shutdown)
    signal.signal(signal.SIGINT, _shutdown)
    try:
        server.serve_forever(poll_interval=0.25)
    finally:
        stop_event.set()
        svc.watcher.stop()
        server.server_close()
        if target.exists():
            target.unlink()


if __name__ == "__main__":
    serve_forever()
