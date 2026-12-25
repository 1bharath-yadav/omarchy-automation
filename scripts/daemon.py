"""Local user daemon (omarchy-automationd) over $XDG_RUNTIME_DIR/omarchy-automation.sock."""

from __future__ import annotations

import ctypes
import gc
import json
import os
import signal
import socket
import socketserver
import subprocess
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from audit_macro import build_audit_step
from capture_client import create_capture_client
from compositor import CompositorError, HyprlandCompositor, WindowInfo, image_px_to_logical
from frame_stream import RingBuffer, StreamSampler, load_stream_config
from grounding_layout import DetectedElement, cell_bounds, save_crop
from hud_client import HudClient
from input_exec import InputExecutionError, InputExecutor, verify_window_bounds
from lease_client import touch_lease
from oa_config import cfg_bool, load_config
from observe_ops import _grab_fast, build_observe_response, capture_with_wait
from perception import PerceptionEngine, dirty_tiles, tile_hashes
from run_engine import _compact_elements, execute_run
from safety import (
    AbortWatcher,
    PrivacyVerdict,
    SafetyPolicy,
    apply_privacy_mask,
    check_point_privacy,
    check_workspace_privacy,
    confirm_desktop_action,
    evaluate_gate,
    load_policy,
    match_privacy_zone,
    normalize_action_speed,
    resolve_app_rule,
)
from steering import AuditLogger, SteeringInbox
from voice_bridge import notify_voice_interrupt
from wayscriber_keymap import clear_confirm_reticle, draw_confirm_reticle, execute_annotate_rpc

_LIBC: ctypes.CDLL | None = None


def _trim_rss() -> None:
    """Return freed Python/NumPy/ORT heap pages to Linux via glibc malloc_trim."""
    global _LIBC
    gc.collect()
    try:
        if _LIBC is None:
            _LIBC = ctypes.CDLL("libc.so.6")
        _LIBC.malloc_trim(0)
    except OSError:
        pass


def _sd_notify(message: str) -> None:
    """Send a systemd readiness notification over NOTIFY_SOCKET when present."""
    addr = os.environ.get("NOTIFY_SOCKET")
    if not addr:
        return
    if addr.startswith("@"):
        addr = "\0" + addr[1:]
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
            sock.sendto(message.encode("utf-8"), addr)
    except OSError:
        pass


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
        observe_full_screen: bool | None = None,
    ) -> None:
        self.compositor = compositor or HyprlandCompositor()
        self.perception = perception or PerceptionEngine()
        self.policy = policy or load_policy()
        self.observe_full_screen = (
            bool(observe_full_screen)
            if observe_full_screen is not None
            else cfg_bool(load_config(self.policy.rules_path), "observe", "full_screen", False, env="OA_OBSERVE_FULL_SCREEN")
        )
        self.watcher = watcher or AbortWatcher(cursor_fn=self.compositor.cursor_pos, on_abort=notify_voice_interrupt)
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
        self.stream_buffer = RingBuffer(load_stream_config())
        self.stream_sampler = StreamSampler(
            self.stream_buffer,
            capture_client_factory=lambda: create_capture_client(self.compositor),
            monitor_fn=lambda: next((m for m in self.compositor.monitors() if m.focused), self.compositor.monitors()[0]),
            privacy_fn=lambda: self._workspace_privacy(None, full_monitor=True),
        )

    def _workspace_privacy(self, target: WindowInfo | None, *, full_monitor: bool = False) -> PrivacyVerdict:
        ws_fn = getattr(self.compositor, "list_workspace_windows", None)
        layer_fn = getattr(self.compositor, "list_mapped_layers", None)
        if not callable(ws_fn):
            if target is not None and (rule := match_privacy_zone(self.policy, app=target.app, title=target.title)):
                return PrivacyVerdict(action="deny", reason=rule)
            return PrivacyVerdict(action="allow")
        try:
            ws_wins = ws_fn(target.workspace if target is not None and target.workspace else None)
            layers = layer_fn() if callable(layer_fn) else ()
        except CompositorError:
            if target is not None and (rule := match_privacy_zone(self.policy, app=target.app, title=target.title)):
                return PrivacyVerdict(action="deny", reason=rule)
            return PrivacyVerdict(action="allow")
        return check_workspace_privacy(
            self.policy,
            windows=ws_wins,
            layers=layers,
            target_window=target,
            full_monitor=full_monitor,
        )

    def _reuse_stream_frame(self, win: WindowInfo, *, max_age_ms: float = 750.0) -> tuple[Any, float] | None:
        if not self.stream_buffer.config.enabled:
            return None
        latest = self.stream_buffer.latest_if_fresh(max_age_ms=max_age_ms)
        if latest is None or abs(latest.scale - float(win.scale or 1.0)) > 1e-3:
            return None
        sc = float(win.scale or 1.0)
        age_ms = round(max(0.0, (time.monotonic() - latest.ts) * 1000.0), 1)
        if not win.address:
            exp_w = int(win.monitor_w or round(win.w * sc))
            exp_h = int(win.monitor_h or round(win.h * sc))
            if latest.w == exp_w and latest.h == exp_h:
                return latest.rgb, age_ms
            return None
        x1 = round((win.x - win.monitor_x) * sc)
        y1 = round((win.y - win.monitor_y) * sc)
        x2 = x1 + round(win.w * sc)
        y2 = y1 + round(win.h * sc)
        if 0 <= x1 < x2 <= latest.w and 0 <= y1 < y2 <= latest.h:
            return latest.rgb[y1:y2, x1:x2], age_ms
        return None

    def maybe_unload_models(self, now: float | None = None) -> bool:
        if self.model_ttl_sec <= 0:
            return False
        cur = time.monotonic() if now is None else now
        with self._obs_lock:
            if self._active_observes > 0:
                return False
            if self._last_observe_ts and (cur - self._last_observe_ts) >= self.model_ttl_sec:
                self.perception.unload()
                self._frames.clear()
                _trim_rss()
                self._last_observe_ts = 0.0
                return True
            return False

    def apply_strict(self, res: dict[str, Any]) -> dict[str, Any]:
        if self.policy.strict_exit and res.get("status") in ("cancelled_by_user", "aborted_by_user"):
            res["strict_exit"] = True
        return res

    def handle(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method in ("observe", "act", "annotate", "steer"):
            touch_lease()
            self.stream_sampler.touch()
        if method == "windows":
            wins = [w.to_dict() for w in self.compositor.list_windows()]
            out: dict[str, Any] = {"count": len(wins), "total": len(wins), "windows": wins}
            ws_fn = getattr(self.compositor, "active_workspace_name", None)
            if callable(ws_fn):
                ws_name = str(ws_fn() or "")
                if ws_name:
                    out["active_workspace"] = ws_name
            return out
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
        if method == "stream_status":
            self.stream_sampler.touch()
            return {**self.stream_buffer.status(), "sampling": self.stream_sampler.is_running()}
        if method == "stream_timeline":
            self.stream_sampler.touch()
            last_sec = float(params.get("last_sec") or 6.0)
            items = self.stream_buffer.timeline(last_sec=last_sec)
            return {"last_sec": last_sec, "count": len(items), "items": items}
        if method == "stream_strip":
            self.stream_sampler.touch()
            last_sec = float(params.get("last_sec") or 6.0)
            grid = str(params.get("grid") or "").strip() or None
            out_raw = params.get("out")
            out_path = Path(str(out_raw)).expanduser() if out_raw else None
            try:
                data, meta = self.stream_buffer.render_contact_sheet(last_sec=last_sec, grid=grid, out_path=out_path)
            except ValueError as exc:
                raise InputExecutionError("stream_empty", str(exc)) from exc
            return {
                "grid": grid or self.stream_buffer.config.strip_grid,
                "bytes": len(data),
                "out": str(out_path) if out_path else "",
                "tiles": meta,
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
        t_start = time.perf_counter_ns()
        crop_only = bool(params.get("crop_only"))
        with self._obs_lock:
            self._active_observes += 1
        hid_wayscriber = False
        try:
            req_win = params.get("window")
            req_screen = params.get("full_screen")
            if req_win and req_screen is True:
                raise InputExecutionError("invalid_args", "cannot combine --screen with --window")
            want_screen = self.observe_full_screen if req_screen is None else bool(req_screen)
            if req_win:
                win = self.compositor.resolve_window(req_win)
            elif want_screen and callable(getattr(self.compositor, "active_monitor_window", None)):
                win = self.compositor.active_monitor_window()
            else:
                focused = next((w for w in self.compositor.list_windows() if w.focused), None)
                if focused is not None:
                    win = focused
                elif callable(getattr(self.compositor, "active_monitor_window", None)):
                    # On an empty workspace (or layer overlay like Spotlight), observe the monitor directly
                    # instead of focusing windows[0] on another workspace.
                    win = self.compositor.active_monitor_window()
                else:
                    win = self.compositor.resolve_window(None)
            is_full_monitor = not bool(win.address)
            if not crop_only:
                self.hud.banner(state="observing", text="Observing screen" if is_full_monitor else "Observing window", ttl_ms=3000)
            verdict = self._workspace_privacy(win, full_monitor=is_full_monitor)
            if verdict.action == "deny":
                self.audit.log("privacy_block", app=win.app, action="observe", status="denied", target=win.title[:120], rule=verdict.reason, window=win.address)
                raise InputExecutionError("denied_privacy_zone", f"blocked by privacy rule {verdict.reason!r}")
            if req_win and self._ensure_visible_focus(win):
                win = self.compositor.resolve_window(win.address)
                verdict = self._workspace_privacy(win, full_monitor=not bool(win.address))
                if verdict.action == "deny":
                    self.audit.log("privacy_block", app=win.app, action="observe", status="denied", target=win.title[:120], rule=verdict.reason, window=win.address)
                    raise InputExecutionError("denied_privacy_zone", f"blocked by privacy rule {verdict.reason!r}")
            has_layer_fn = getattr(self.compositor, "has_layer", None)
            if not params.get("with_overlays") and callable(has_layer_fn) and has_layer_fn("wayscriber"):
                subprocess.run(["wayscriber", "--daemon-toggle"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False, timeout=0.6)
                hid_wayscriber = True
                time.sleep(0.025)
            if crop_only:
                crop_spec = str(params.get("crop") or "").strip()
                if not crop_spec:
                    raise InputExecutionError("invalid_args", "--crop-only requires --crop <id|cell>")
                from PIL import Image

                mask_fn = getattr(self.hud, "capture_mask", None)
                if callable(mask_fn):
                    mask_fn(True)
                try:
                    img = _grab_fast(self.compositor, win)
                finally:
                    if callable(mask_fn):
                        mask_fn(False)
                if verdict.mask_rects:
                    img = apply_privacy_mask(img, verdict.mask_rects)
                pil_img = img if isinstance(img, Image.Image) else Image.fromarray(img, mode="RGB")
                cached = next((f for f in reversed(list(self._frames.values())) if f.window.address == win.address), None)
                center = PerceptionEngine._resolve_crop_center(crop_spec, cached.elements if cached else [], *pil_img.size)
                crop_path = str(save_crop(pil_img, center))
                out = {
                    "window": win.to_dict(),
                    "frame_id": cached.frame_id if cached else "",
                    "count": 0,
                    "total": 0,
                    "changed_tiles": 0,
                    "cache_hit": False,
                    "elements": [],
                    "crop_only": True,
                    "crop_path": crop_path,
                    "latency_ms": round((time.perf_counter_ns() - t_start) / 1_000_000.0, 1),
                }
                if verdict.redacted_windows:
                    out["redacted_windows"] = list(verdict.redacted_windows)
                if consume_steering and (note := self.steering.consume()):
                    out["steering_note"] = note
                return out
            wait_change = bool(params.get("wait_change", False))
            wait_text = params.get("wait_text")
            until_stable = bool(params.get("until_stable", False))
            reused = (
                self._reuse_stream_frame(win)
                if not (wait_change or wait_text or until_stable or params.get("fresh") or params.get("with_overlays") or hid_wayscriber)
                else None
            )
            stream_age_ms: float | None = None
            if reused is not None:
                img, stream_age_ms = reused
                if verdict.mask_rects:
                    img = apply_privacy_mask(img, verdict.mask_rects)
                parsed = self.perception.parse(
                    img, window_key=win.address, app_class=win.app,
                    include_ascii=bool(params.get("ascii", False)), crop_spec=params.get("crop"),
                )
                timed_out = False
            else:
                img, parsed, timed_out = capture_with_wait(
                    self.compositor, self.perception, win,
                    wait_change=wait_change, wait_text=wait_text, until_stable=until_stable,
                    stable_ms=int(params.get("stable_ms") or 300), blink_tiles=int(params.get("blink_tiles") or 1),
                    timeout_ms=int(params.get("timeout_ms") or 2500), poll_ms=int(params.get("poll_ms") or 80),
                    include_ascii=bool(params.get("ascii", False)), crop_spec=params.get("crop"),
                    mask_rects=verdict.mask_rects,
                    abort_event=abort_event, interrupt_event=interrupt_event,
                )
            icons_learned = 0
            if params.get("learn_icons") and win.address:
                from grounding_layout import enrich_neighbors, render_ascii_map
                from icon_harvest import harvest_toolbar_icons
                from PIL import Image

                pil_base = img if isinstance(img, Image.Image) else Image.fromarray(img, mode="RGB")
                icons_learned = harvest_toolbar_icons(
                    compositor=self.compositor,
                    perception=self.perception,
                    win=win,
                    base_img=pil_base,
                    elements=parsed.elements,
                    abort_event=abort_event,
                    interrupt_event=interrupt_event,
                )
                if icons_learned:
                    enrich_neighbors(parsed.elements)
                    if params.get("ascii"):
                        parsed.ascii_map = render_ascii_map(parsed.elements, *pil_base.size)
            img_size = (int(img.shape[1]), int(img.shape[0])) if hasattr(img, "shape") else img.size
            if params.get("image") or params.get("som"):
                from som_render import build_fallback_artifacts

                frame_id = uuid.uuid4().hex[:12]
                artifacts = build_fallback_artifacts(
                    img,
                    parsed.elements,
                    frame_id=frame_id,
                    want_image=bool(params.get("image", False)),
                    want_som=bool(params.get("som", False)),
                    fmt=str(params.get("img_format") or "webp"),
                )
                parsed.image_path = artifacts.get("image_path")
                parsed.som_path = artifacts.get("som_path")
            else:
                frame_id = uuid.uuid4().hex[:12]
            del img
            self._frames[frame_id] = FrameSnapshot(frame_id=frame_id, window=win, img_size=img_size, elements=parsed.elements)
            self._last_frame_id = frame_id
            while len(self._frames) > 6:
                self._frames.pop(next(iter(self._frames)), None)

            out = build_observe_response(win, frame_id, parsed, params)
            if verdict.redacted_windows:
                out["redacted_windows"] = list(verdict.redacted_windows)
            if stream_age_ms is not None:
                out["stream_reused"] = True
                out["stream_age_ms"] = stream_age_ms
            if params.get("learn_icons"):
                out["icons_learned"] = icons_learned
            out["latency_ms"] = round((time.perf_counter_ns() - t_start) / 1_000_000.0, 1)
            if not parsed.cache_hit:
                _trim_rss()
            if (app_rule := resolve_app_rule(self.policy, win.app)) and app_rule.instructions:
                out["app_instructions"] = app_rule.instructions
            if wait_change or wait_text or until_stable:
                out["timed_out"] = timed_out
            if consume_steering and (note := self.steering.consume()):
                out["steering_note"] = note
            return out
        finally:
            if hid_wayscriber:
                subprocess.run(["wayscriber", "--daemon-toggle"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False, timeout=0.6)
            with self._obs_lock:
                self._active_observes = max(0, self._active_observes - 1)
                self._last_observe_ts = time.monotonic()
            if not crop_only:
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
        # Untargeted actions (press/type/paste/scroll) follow the active window/workspace
        # rather than snapping back to a stale window from an earlier observe.
        needs_frame = explicit_fid is not None or any(params.get(k) is not None for k in ("target", "cell", "xy", "from", "to"))
        fid = explicit_fid if explicit_fid is not None else (self._last_frame_id if needs_frame else None)
        snap = self._frames.get(str(fid)) if fid else None
        if snap is not None and req_win and snap.window.address != req_win:
            if explicit_fid:
                raise InputExecutionError("stale_frame", f"frame {fid} belongs to window {snap.window.address}, not {req_win}")
            snap = None
        win_addr = req_win or (snap.window.address if snap else None)

        cur_win: WindowInfo | None = None
        if win_addr:
            expected_bounds = (snap.window.x, snap.window.y, snap.window.w, snap.window.h) if (snap is not None and win_addr == snap.window.address) else None
            cur_win = verify_window_bounds(self.compositor.list_windows(), str(win_addr), expected_bounds)
        elif action not in ("wait",):
            try:
                # Never fall back to windows[0] on an empty workspace; stay on the active workspace.
                cur_win = next((w for w in self.compositor.list_windows() if w.focused), None)
                win_addr = cur_win.address if cur_win is not None else None
            except CompositorError:
                cur_win = None

        if cur_win is not None and (deny_rule := match_privacy_zone(self.policy, app=cur_win.app, title=cur_win.title)):
            self.audit.log("privacy_block", app=cur_win.app, action=action, status="denied", target=cur_win.title[:120], rule=deny_rule, window=win_addr or "")
            return self.apply_strict({"status": "denied_privacy_zone", "window": win_addr or "", "matched_rule": deny_rule})

        target_xy, target_el = self._resolve_spec(snap=snap, target=params.get("target"), cell=params.get("cell"), xy=params.get("xy"))
        from_xy, _ = self._resolve_spec(snap=snap, spec=params.get("from"))
        to_xy, _ = self._resolve_spec(snap=snap, spec=params.get("to"))
        stroke_box: tuple[float, float, float, float] | None = None
        draw_center: tuple[float, float] | None = None
        if action in ("handwrite", "math", "draw"):
            raw_box = params.get("box")
            raw_center = params.get("center")
            if isinstance(raw_center, (list, tuple)) and len(raw_center) == 2:
                draw_center = (float(raw_center[0]), float(raw_center[1]))
            if isinstance(raw_box, (list, tuple)) and len(raw_box) == 4:
                stroke_box = tuple(float(v) for v in raw_box)  # type: ignore[assignment]
            elif action == "draw" and cur_win is not None and draw_center is None:
                from act_draw import default_shape_box

                stroke_box = default_shape_box(cur_win)
            elif action in ("handwrite", "math") and cur_win is not None:
                pad_x = max(24, int(cur_win.w * 0.14))
                pad_y = max(72, int(cur_win.h * 0.24))
                stroke_box = (
                    float(cur_win.x + pad_x),
                    float(cur_win.y + pad_y),
                    float(max(120, cur_win.w - pad_x * 2)),
                    float(max(80, cur_win.h - pad_y * 2)),
                )
            elif action in ("handwrite", "math"):
                raise InputExecutionError("invalid_args", f"{action} requires --box X,Y,W,H or a focused window")

        ws_fn = getattr(self.compositor, "list_workspace_windows", None)
        if callable(ws_fn):
            try:
                ws_wins = ws_fn(cur_win.workspace if cur_win is not None and cur_win.workspace else None)
            except CompositorError:
                ws_wins = []
            check_pts: list[tuple[int, int] | None] = [target_xy, from_xy, to_xy]
            if stroke_box is not None:
                bx, by, bw, bh = stroke_box
                check_pts.append((round(bx + bw * 0.5), round(by + bh * 0.5)))
            for pt in check_pts:
                if pt is not None and (hit := check_point_privacy(self.policy, pt[0], pt[1], ws_wins)):
                    self.audit.log("privacy_block", app=cur_win.app if cur_win else "", action=action, status="denied", target=f"{pt[0]},{pt[1]}", rule=hit, window=win_addr or "")
                    return self.apply_strict({"status": "denied_privacy_zone", "window": win_addr or "", "matched_rule": hit})

        if cur_win is not None:
            self._ensure_visible_focus(cur_win)

        app_name = cur_win.app if cur_win else (snap.window.app if snap else "")
        label = target_el.label if target_el else ""
        neighbor = target_el.neighbor if target_el else ""
        key_val = str(params.get("key") or "")
        if action == "press" and not target_el and key_val.strip().lower() in ("return", "enter") and cur_win:
            neighbor = f"{neighbor} {cur_win.title}".strip()
        decision = evaluate_gate(
            self.policy,
            app=app_name,
            title=cur_win.title if cur_win else "",
            label=label,
            neighbor=neighbor,
            text=str(params.get("text") or ""),
            key=key_val,
        )
        if decision.action == "deny":
            status_code = "denied_privacy_zone" if decision.reason.startswith(("app:", "title:")) else "denied_by_policy"
            self.audit.log("privacy_block", app=app_name, action=action, status="denied", target=(cur_win.title if cur_win else label)[:120], rule=decision.reason, window=win_addr or "")
            return self.apply_strict({"status": status_code, "window": win_addr or "", "matched_rule": decision.reason})
        if decision.action == "ask":
            matched = decision.reason.split(":", 1)[-1]
            target_desc = label or neighbor or str(params.get("text") or key_val or matched)
            self.hud.banner(
                state="waiting_confirm",
                text=f"Confirm {matched}: {target_desc[:36]} ({app_name or 'desktop'})",
                ttl_ms=max(2000, self.policy.prompt_timeout_sec * 1000),
            )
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
                app=app_name, action=action, status="allowed" if approved else "cancelled",
                target=target_desc[:120], rule=matched, window=win_addr or "",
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
            reused_pre = self._reuse_stream_frame(cur_win)
            if reused_pre is not None:
                pre_hashes = tile_hashes(reused_pre[0])
            else:
                try:
                    pre_hashes = tile_hashes(_grab_fast(self.compositor, cur_win))
                except (CompositorError, OSError):
                    pre_hashes = None

        if manage_watcher:
            self.watcher.begin_run(expected_cursor=target_xy or from_xy)
        elif target_xy or from_xy:
            self.watcher.set_expected_cursor(target_xy or from_xy)  # type: ignore[arg-type]
        t_action = time.monotonic()
        try:
            if action == "type" and params.get("guard") and not params.get("raw"):
                if target_xy is None or cur_win is None:
                    raise InputExecutionError("invalid_args", "--guard requires a target (--target, --cell, or --xy) and window")
                from focus_guard import run_guarded_type

                guard_res = run_guarded_type(
                    compositor=self.compositor,
                    executor=self.executor,
                    ocr_backend=self.perception._get_ocr(),
                    win=cur_win,
                    target_xy=target_xy,
                    text=str(params.get("text") or ""),
                    select_mode=str(params.get("select_mode") or "all"),
                    submit=bool(params.get("submit", False)),
                    speed=speed,
                    abort_event=self.watcher.abort_event,
                    interrupt_event=self.watcher.interrupt_event,
                )
                res = guard_res.to_dict()
            else:
                res = self.executor.execute(
                    action, target_xy=target_xy, from_xy=from_xy, to_xy=to_xy,
                    box=stroke_box,
                    direction=str(params.get("dir") or "down"), steps=int(params.get("steps") or 3),
                    text=params.get("text"), latex=params.get("latex"),
                    shape=params.get("shape"),
                    center=draw_center,
                    radius=float(params["radius"]) if params.get("radius") is not None else None,
                    rx=float(params["rx"]) if params.get("rx") is not None else None,
                    ry=float(params["ry"]) if params.get("ry") is not None else None,
                    sides=int(params.get("sides") or 5),
                    rotation_deg=float(params["rotation_deg"]) if params.get("rotation_deg") is not None else -90.0,
                    start_deg=float(params["start_deg"]) if params.get("start_deg") is not None else 0.0,
                    end_deg=float(params["end_deg"]) if params.get("end_deg") is not None else 180.0,
                    points=params.get("points") or params.get("vertices"),
                    closed=bool(params.get("closed", True)),
                    svg_d=params.get("d") or params.get("svg_d"),
                    smooth_iters=int(params.get("smooth_iters") or 0),
                    style=params.get("style"), align=params.get("align"),
                    seed=int(params["seed"]) if params.get("seed") is not None else None,
                    max_strokes=int(params.get("max_strokes") or 400),
                    key=params.get("key"),
                    raw=bool(params.get("raw", False)), speed=speed,
                    abort_event=self.watcher.abort_event, interrupt_event=self.watcher.interrupt_event,
                )
        finally:
            if manage_watcher:
                self.watcher.end_run()
            if clear_hud:
                self.hud.clear()

        if res.get("status") == "ok" and cur_win is not None and pre_hashes is not None:
            time.sleep(0.12 if action == "scroll" else 0.05)
            try:
                changed = len(dirty_tiles(pre_hashes, tile_hashes(_grab_fast(self.compositor, cur_win))))
                if changed == 0 and (params.get("expect_change") or action == "scroll"):
                    time.sleep(0.10)
                    changed = len(dirty_tiles(pre_hashes, tile_hashes(_grab_fast(self.compositor, cur_win))))
                res["changed_tiles"] = changed
                if changed == 0 and params.get("expect_change"):
                    res["status"] = "no_change"
            except (CompositorError, OSError):
                pass
        res["window"] = win_addr or ""
        if self.stream_buffer.config.enabled:
            bracket = self.stream_buffer.pin_bracket(t_action)
            if any(bracket.get(k) is not None for k in ("t_before", "t_immediate", "t_settled")):
                res["stream_bracket"] = bracket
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
        target_win = res.get("window") or params.get("window") or None
        if target_win is None and not callable(getattr(self.compositor, "active_monitor_window", None)):
            focused = next((w for w in self.compositor.list_windows() if w.focused), None)
            if focused is None:
                return {**res, "observe_skipped": "no_focused_window"}
            target_win = focused.address
        obs = self.observe_snapshot(
            {"window": target_win, "ascii": bool(params.get("ascii", False)), "limit": int(params.get("limit") or 180)},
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
            action_name = str(params.get("action") or "act")
            self.hud.banner(state="acting", text=action_name, ttl_ms=2500)
            audit_fn = getattr(self.hud, "audit", None)
            if callable(audit_fn):
                audit_fn(action_name, ctx=str(params.get("target") or ""))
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
            except (CompositorError, InputExecutionError, ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
                resp = {"id": req_id, "ok": False, "error": {"code": getattr(exc, "code", "invalid_args"), "message": str(exc)}}
            except Exception as exc:  # noqa: BLE001
                resp = {"id": req_id, "ok": False, "error": {"code": "internal_error", "message": str(exc)}}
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
    _sd_notify("READY=1")
    try:
        server.serve_forever(poll_interval=0.25)
    finally:
        stop_event.set()
        svc.stream_sampler.stop()
        svc.hud.close()
        svc.watcher.stop()
        server.server_close()
        if target.exists():
            target.unlink()


if __name__ == "__main__":
    serve_forever()
