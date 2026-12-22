"""Wayscriber batch/single controller: human-paced strokes, tools, paste, and rollback."""

from __future__ import annotations

import subprocess
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from annotate_geom import (
    chaikin_smooth,
    elliptical_arc,
    fit_subpaths_to_box,
    flatten_cubic,
    flatten_quad,
    map_points,
    parse_svg_path,
    regular_polygon,
    sample_minimum_jerk,
)
from annotate_handwrite import layout_handwriting
from annotate_math import MissingMathDependencyError, layout_math
from PIL import Image
from wayscriber_keymap import (
    BOARD_CHORDS,
    COLOR_KEYS,
    DRAG_MOD_CODES,
    PALETTE_LABELS,
    TOOL_CONFIG_KEYS,
    TOOL_DEFAULT_CHORDS,
    VIEW_CHORDS,
    chord_to_wtype,
    load_wayscriber_keybindings,
    restore_clipboard,
    snapshot_clipboard,
)


class WayscriberController:
    """Executes single and multi-op Wayscriber drawings, tools, paste, and abort rollback."""

    def __init__(
        self,
        *,
        exec_cmd: Callable[[list[str], dict[str, str]], None],
        move_abs: Callable[[int, int, dict[str, str]], None],
        click_btn: Callable[..., None],
        mark_synthetic: Callable[[list[int], float], None],
        env_fn: Callable[[], dict[str, str]],
        error_cls: type[Exception],
        is_overlay_active: Callable[[], bool] | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
        config_path: Path | None = None,
        clipboard_runner: Callable[..., subprocess.CompletedProcess[bytes]] | None = None,
        fast_socket: bool = False,
    ) -> None:
        self._exec = exec_cmd
        self._move_abs = move_abs
        self._click_btn = click_btn
        self._mark_synthetic = mark_synthetic
        self._env_fn = env_fn
        self._err_cls = error_cls
        self._is_overlay_active = is_overlay_active
        self._sleep = sleep_fn
        self._config_path = config_path
        self._clipboard_runner = clipboard_runner
        self._fast_socket = fast_socket

    @staticmethod
    def _aborted(abort_event: threading.Event | None) -> bool:
        return bool(abort_event is not None and abort_event.is_set())

    def _overlay_visible(self) -> bool:
        return bool(self._is_overlay_active and self._is_overlay_active())

    def _ensure_mode(self, state: dict[str, Any], desired: str, env: dict[str, str]) -> None:
        cur = state["mode"]
        if cur == desired:
            return
        if desired == "light_draw":
            self._exec(["wayscriber", "--light-draw-on"], env)
            self._sleep(0.08)
            state["mode"] = "light_draw"
            return
        if desired == "full":
            if cur == "hidden" and not self._overlay_visible():
                self._exec(["wayscriber", "--daemon-toggle"], env)
                self._sleep(0.28)
            else:
                if cur != "light_draw":
                    # Normalize unknown visible overlay state (even if F9 hid toolbar) to light before toggling full.
                    self._exec(["wayscriber", "--light-draw-on"], env)
                    self._sleep(0.05)
                self._exec(["wayscriber", "--light-draw-off"], env)
                self._exec(["wayscriber", "--light-toggle"], env)
                self._sleep(0.15)
            if self._is_overlay_active is not None and not self._overlay_visible():
                raise self._err_cls("overlay_focus_failed", "wayscriber overlay failed to open")
            state["mode"] = "full"

    def _send_palette(self, state: dict[str, Any], label: str, env: dict[str, str]) -> None:
        self._ensure_mode(state, "full", env)
        state["text_editor_open"] = True
        self._exec(["wtype", "-M", "ctrl", "-k", "k", "-m", "ctrl"], env)
        self._sleep(0.15)
        self._exec(["wtype", "--", label], env)
        self._sleep(0.08)
        self._exec(["wtype", "-k", "Return"], env)
        state["text_editor_open"] = False
        self._sleep(0.08)

    def _select_tool(self, state: dict[str, Any], tool: str, bindings: dict[str, list[str]], env: dict[str, str]) -> None:
        name = tool.strip().lower()
        cfg_key = TOOL_CONFIG_KEYS.get(name)
        if cfg_key and bindings.get(cfg_key):
            self._exec(chord_to_wtype(bindings[cfg_key][0]), env)
            state["active_tool"] = name
            return
        if name in TOOL_DEFAULT_CHORDS:
            self._exec(["wtype", "-k", TOOL_DEFAULT_CHORDS[name]], env)
            state["active_tool"] = name
            return
        if name in PALETTE_LABELS:
            self._send_palette(state, PALETTE_LABELS[name], env)
            state["active_tool"] = name
            return
        raise self._err_cls("invalid_args", f"unsupported wayscriber tool {tool!r}")

    def _apply_style(self, state: dict[str, Any], op: dict[str, Any], bindings: dict[str, list[str]], env: dict[str, str]) -> None:
        if op.get("color"):
            c = str(op["color"]).strip().lower()
            if c not in COLOR_KEYS:
                raise self._err_cls("invalid_args", f"unknown wayscriber color {op['color']!r}")
            self._exec(["wtype", "-k", COLOR_KEYS[c]], env)
        if op.get("preset") is not None:
            p = int(op["preset"])
            if p < 1 or p > 5:
                raise self._err_cls("invalid_args", "preset must be 1..5")
            self._exec(["wtype", "-k", str(p)], env)
        for key_name, pos_argv, neg_argv in (
            ("thickness", ["wtype", "-k", "plus"], ["wtype", "-k", "minus"]),
            ("font_size", ["wtype", "-M", "ctrl", "-M", "shift", "-k", "plus", "-m", "shift", "-m", "ctrl"], ["wtype", "-M", "ctrl", "-M", "shift", "-k", "minus", "-m", "shift", "-m", "ctrl"]),
            ("marker_opacity", ["wtype", "-M", "ctrl", "-M", "alt", "-k", "Up", "-m", "alt", "-m", "ctrl"], ["wtype", "-M", "ctrl", "-M", "alt", "-k", "Down", "-m", "alt", "-m", "ctrl"]),
        ):
            delta = op.get(key_name)
            if delta is not None:
                n = max(-10, min(10, int(delta)))
                argv = pos_argv if n >= 0 else neg_argv
                for _ in range(abs(n)):
                    self._exec(argv, env)
        if op.get("arrow_style"):
            self._select_tool(state, "arrow_style", bindings, env)
        if op.get("blur_style"):
            self._select_tool(state, "blur_style", bindings, env)

    def _stream_stroke(
        self,
        state: dict[str, Any],
        points: list[tuple[float, float]],
        *,
        speed: str,
        duration_ms: float | None,
        jitter_px: float,
        mod_codes: list[int],
        env: dict[str, str],
        abort_event: threading.Event | None,
    ) -> bool:
        if not points:
            return True
        down_settle = 0.008 if self._fast_socket else 0.014
        up_settle = 0.010 if self._fast_socket else 0.016
        dot_hold = 0.016 if self._fast_socket else 0.022
        if len(points) == 1:
            # Single-point dot (e.g. i, j, period): hold briefly so Wayscriber registers it.
            px, py = round(points[0][0]), round(points[0][1])
            self._move_abs(px, py, env)
            self._sleep(0.012)
            if self._aborted(abort_event):
                return False
            self._click_btn("0x40", env, ttl_sec=0.5)
            state["drag_held"] = True
            self._sleep(dot_hold)
            self._click_btn("0x80", env)
            state["drag_held"] = False
            return True
        sampled = sample_minimum_jerk(points, speed=speed, duration_ms=duration_ms, jitter_px=jitter_px)
        if len(sampled) < 2:
            return True
        if mod_codes:
            self._mark_synthetic([272, *mod_codes], 2.5)
            self._exec(["ydotool", "key", *[f"{c}:1" for c in mod_codes]], env)
            state["held_mods"] = list(mod_codes)
            self._sleep(0.02)
        self._move_abs(sampled[0].x, sampled[0].y, env)
        self._sleep(0.012)
        if self._aborted(abort_event):
            return False
        self._click_btn("0x40", env, ttl_sec=max(1.5, sum(p.dt for p in sampled) + 0.8))
        state["drag_held"] = True
        self._sleep(down_settle)
        for pt in sampled[1:]:
            if self._aborted(abort_event):
                return False
            if pt.dt > 0:
                self._sleep(pt.dt)
            if self._aborted(abort_event):
                return False
            self._move_abs(pt.x, pt.y, env)
        self._sleep(up_settle)
        self._click_btn("0x80", env)
        state["drag_held"] = False
        # Wait briefly after pen-up so Hyprland cursor IPC never races ahead of uinput button release.
        self._sleep(0.012)
        if mod_codes:
            self._mark_synthetic(mod_codes, 0.45)
            self._exec(["ydotool", "key", *[f"{c}:0" for c in reversed(mod_codes)]], env)
            state["held_mods"] = []
        return True

    def _build_subpaths(
        self,
        kind: str,
        op: dict[str, Any],
        anchor_box: tuple[int, int, int, int],
        win: Any,
        img_size: tuple[int, int] | None,
        coord_space: str,
    ) -> list[list[tuple[float, float]]]:
        if kind == "path":
            raw = parse_svg_path(str(op.get("d") or ""))
            if op.get("fit_box"):
                sps = fit_subpaths_to_box(raw, tuple(int(v) for v in op["fit_box"]))  # type: ignore[arg-type]
            else:
                sps = [map_points(sp, coord_space=coord_space, anchor_box=anchor_box, win=win, img_size=img_size) for sp in raw]
            iters = int(op.get("smooth_iters") or 0)
            return [chaikin_smooth(sp, iters) if iters > 0 else sp for sp in sps]
        if kind in ("pen", "polyline", "marker", "eraser", "laser"):
            pts = map_points([(float(p[0]), float(p[1])) for p in op.get("points") or []], coord_space=coord_space, anchor_box=anchor_box, win=win, img_size=img_size)
            iters = int(op.get("smooth_iters") or (2 if kind in ("pen", "marker") else 0))
            return [chaikin_smooth(pts, iters) if iters > 0 else pts]
        if kind in ("poly", "polygon"):
            if op.get("vertices") or op.get("points"):
                raw_v = [(float(p[0]), float(p[1])) for p in (op.get("vertices") or op.get("points") or [])]
                pts = map_points(raw_v, coord_space=coord_space, anchor_box=anchor_box, win=win, img_size=img_size)
                if op.get("closed", True) and len(pts) >= 2 and pts[0] != pts[-1]:
                    pts.append(pts[0])
                return [pts]
            if not isinstance(op.get("center"), (list, tuple)) or len(op["center"]) != 2 or op.get("radius") is None:
                raise self._err_cls("invalid_args", "poly requires 'points'/'vertices' or 'center' [x, y] and 'radius'")
            cx, cy = map_points([(float(op["center"][0]), float(op["center"][1]))], coord_space=coord_space, anchor_box=anchor_box, win=win, img_size=img_size)[0]
            return [regular_polygon(cx, cy, float(op["radius"]), int(op.get("sides") or 5), float(op.get("rotation_deg") or -90.0))]
        if kind == "bezier":
            pts = map_points([(float(p[0]), float(p[1])) for p in op.get("points") or []], coord_space=coord_space, anchor_box=anchor_box, win=win, img_size=img_size)
            if len(pts) == 3:
                return [[pts[0], *flatten_quad(pts[0], pts[1], pts[2])]]
            if len(pts) == 4:
                return [[pts[0], *flatten_cubic(pts[0], pts[1], pts[2], pts[3])]]
            raise self._err_cls("invalid_args", "bezier requires 3 (quadratic) or 4 (cubic) points")
        if kind == "arc":
            if not isinstance(op.get("center"), (list, tuple)) or len(op["center"]) != 2 or op.get("rx") is None:
                raise self._err_cls("invalid_args", "arc requires 'center' [x, y] and 'rx'")
            cx, cy = map_points([(float(op["center"][0]), float(op["center"][1]))], coord_space=coord_space, anchor_box=anchor_box, win=win, img_size=img_size)[0]
            return [elliptical_arc(cx, cy, float(op["rx"]), float(op.get("ry") or op["rx"]), float(op.get("start_deg") or 0.0), float(op.get("end_deg") or 90.0))]
        raise self._err_cls("invalid_args", f"unsupported path op {kind!r}")

    def _rollback(self, state: dict[str, Any], env: dict[str, str]) -> int:
        if state["drag_held"] or state["text_editor_open"]:
            try:
                self._exec(["wtype", "-k", "Escape"], env)
            except self._err_cls:
                pass
            state["text_editor_open"] = False
        if state["drag_held"]:
            try:
                self._click_btn("0x80", env)
            except self._err_cls:
                pass
            state["drag_held"] = False
        if state["held_mods"]:
            try:
                self._mark_synthetic(state["held_mods"], 0.45)
                self._exec(["ydotool", "key", *[f"{c}:0" for c in reversed(state["held_mods"])]], env)
            except self._err_cls:
                pass
            state["held_mods"] = []
        undone = 0
        count = int(state["committed_undos"])
        if count > 15 and state.get("clean_canvas"):
            try:
                self._exec(VIEW_CHORDS["clear"], env)
                undone = count
            except self._err_cls:
                pass
        else:
            for _ in range(count):
                try:
                    self._exec(VIEW_CHORDS["undo"], env)
                    self._sleep(0.03)
                    undone += 1
                except self._err_cls:
                    break
        if state["mode"] != "hidden":
            try:
                self._exec(["wayscriber", "--light-draw-off"], env)
                if state["mode"] == "full" and state["board"] == "transparent" and not state["frozen"]:
                    self._exec(["wayscriber", "--light-toggle"], env)
            except self._err_cls:
                pass
        return undone

    def _paste_image(self, state: dict[str, Any], op: dict[str, Any], cx: float, cy: float, env: dict[str, str]) -> None:
        img_path = Path(str(op.get("image") or ""))
        if not img_path.is_file():
            raise self._err_cls("invalid_args", f"image file not found: {img_path}")
        with Image.open(img_path) as im:
            fmt = (im.format or "").upper()
        mime = "image/jpeg" if fmt in ("JPEG", "JPG") else "image/png"
        snap = snapshot_clipboard(self._clipboard_runner)
        try:
            img_bytes = img_path.read_bytes()
            if self._clipboard_runner is not None:
                self._clipboard_runner(["wl-copy", "--type", mime], input=img_bytes, timeout=0.8)
            else:
                subprocess.run(["wl-copy", "--type", mime], input=img_bytes, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False, timeout=0.8)
            self._move_abs(round(cx), round(cy), env)
            self._ensure_mode(state, "full", env)
            self._move_abs(round(cx), round(cy), env)
            self._sleep(0.06)
            self._send_palette(state, PALETTE_LABELS["paste"], env)
            self._sleep(0.25)
            state["committed_undos"] += 1
        finally:
            restore_clipboard(snap, self._clipboard_runner)

    def run_batch(
        self,
        *,
        ops: list[dict[str, Any]],
        anchor_box: tuple[int, int, int, int] = (0, 0, 1536, 864),
        win: Any = None,
        img_size: tuple[int, int] | None = None,
        coord_space: str = "screen_logical",
        speed: str = "fast",
        jitter_px: float = 0.6,
        board: str = "transparent",
        abort_event: threading.Event | None = None,
    ) -> dict[str, Any]:
        env = self._env_fn()
        if self._aborted(abort_event):
            return {"status": "aborted_by_user", "undone_steps": 0}
        bindings = load_wayscriber_keybindings(self._config_path)
        state: dict[str, Any] = {
            "mode": "light" if self._overlay_visible() else "hidden",
            "board": "transparent",
            "frozen": False,
            "active_tool": "pen",
            "drag_held": False,
            "held_mods": [],
            "text_editor_open": False,
            "committed_undos": 0,
            "stroke_count": 0,
            "clean_canvas": board == "transparent" and not self._overlay_visible(),
        }
        try:
            first_op = str((ops[0] if ops else {}).get("op") or "").lower()
            needs_full = any(
                str(o.get("op") or "").strip().lower()
                in ("style", "text", "sticky", "tool", "clear", "undo", "redo", "zoom", "page", "blur", "spotlight", "step_marker")
                for o in ops
            )
            if board and board != "transparent":
                self._ensure_mode(state, "full", env)
                if board not in BOARD_CHORDS:
                    raise self._err_cls("invalid_args", f"unknown board {board!r}")
                self._exec(BOARD_CHORDS[board], env)
                state["board"] = board
            elif needs_full and first_op not in ("hide", "paste", "board", "freeze"):
                self._ensure_mode(state, "full", env)
            elif first_op not in ("hide", "paste", "board", "freeze"):
                self._ensure_mode(state, "light_draw", env)

            for raw_op in ops:
                if self._aborted(abort_event):
                    return {"status": "aborted_by_user", "undone_steps": self._rollback(state, env)}
                kind = str(raw_op.get("op") or "").strip().lower()
                if not kind:
                    raise self._err_cls("invalid_args", "batch op missing 'op' field")
                op_space = str(raw_op.get("coord_space") or coord_space)
                op_speed = str(raw_op.get("speed") or speed)
                op_dur = float(raw_op["duration_ms"]) if raw_op.get("duration_ms") is not None else None
                op_jitter = float(raw_op["jitter_px"]) if raw_op.get("jitter_px") is not None else jitter_px

                if kind == "hide":
                    self._exec(["wayscriber", "--light-draw-off"], env)
                    if self._is_overlay_active is None or self._overlay_visible():
                        self._exec(["wayscriber", "--daemon-toggle"], env)
                    state["mode"] = "hidden"
                elif kind == "wait":
                    self._sleep(max(0.0, float(raw_op.get("ms") or 100) / 1000.0))
                elif kind == "tool":
                    self._select_tool(state, str(raw_op.get("tool") or ""), bindings, env)
                elif kind == "style":
                    self._apply_style(state, raw_op, bindings, env)
                elif kind == "board":
                    bname = str(raw_op.get("board") or "transparent").lower()
                    if bname not in BOARD_CHORDS:
                        raise self._err_cls("invalid_args", f"unknown board {bname!r}")
                    self._ensure_mode(state, "full", env)
                    self._exec(BOARD_CHORDS[bname], env)
                    state["board"] = bname
                elif kind == "freeze":
                    self._ensure_mode(state, "full", env)
                    self._exec(VIEW_CHORDS["freeze"], env)
                    state["frozen"] = not state["frozen"]
                elif kind in ("undo", "redo"):
                    for _ in range(max(1, int(raw_op.get("steps") or 1))):
                        self._exec(VIEW_CHORDS[kind], env)
                        self._sleep(0.03)
                elif kind == "zoom":
                    zact = f"zoom_{str(raw_op.get('action') or 'reset').lower()}"
                    if zact not in VIEW_CHORDS:
                        raise self._err_cls("invalid_args", f"unknown zoom action {raw_op.get('action')!r}")
                    self._exec(VIEW_CHORDS[zact], env)
                elif kind == "page":
                    pact = f"page_{str(raw_op.get('action') or 'next').lower()}"
                    if pact not in VIEW_CHORDS:
                        raise self._err_cls("invalid_args", f"unknown page action {raw_op.get('action')!r}")
                    self._exec(VIEW_CHORDS[pact], env)
                elif kind in ("clear", "reset_step_markers", "reset_arrow_labels"):
                    self._exec(VIEW_CHORDS["clear"], env) if kind == "clear" else self._select_tool(state, kind, bindings, env)
                elif kind == "paste":
                    default_xy = ((anchor_box[0] + anchor_box[2]) / 2, (anchor_box[1] + anchor_box[3]) / 2)
                    cx, cy = map_points([tuple(float(v) for v in (raw_op.get("xy") or default_xy))], coord_space=op_space, anchor_box=anchor_box, win=win, img_size=img_size)[0]
                    self._paste_image(state, raw_op, cx, cy, env)
                elif kind in ("text", "sticky"):
                    txt = str(raw_op.get("text") or "")
                    if not txt:
                        raise self._err_cls("invalid_args", f"{kind} op requires text")
                    self._ensure_mode(state, "full", env)
                    pt_raw = raw_op.get("xy") if raw_op.get("xy") is not None else (raw_op.get("at") if raw_op.get("at") is not None else raw_op.get("from"))
                    if not isinstance(pt_raw, (list, tuple)) or len(pt_raw) != 2:
                        raise self._err_cls("invalid_args", f"{kind} op requires 'xy' [x, y]")
                    tx, ty = map_points([(float(pt_raw[0]), float(pt_raw[1]))], coord_space=op_space, anchor_box=anchor_box, win=win, img_size=img_size)[0]
                    self._exec(["wtype", "-k", "n" if kind == "sticky" else "t"], env)
                    state["text_editor_open"] = True
                    self._sleep(0.04)
                    self._move_abs(round(tx), round(ty), env)
                    self._sleep(0.015)
                    self._click_btn("0xC0", env)
                    self._sleep(0.04)
                    if self._aborted(abort_event):
                        return {"status": "aborted_by_user", "undone_steps": self._rollback(state, env)}
                    self._exec(["wtype", "--", txt], env)
                    self._exec(["wtype", "-k", "Return"], env)
                    state["text_editor_open"] = False
                    state["committed_undos"] += 1
                elif kind in DRAG_MOD_CODES or kind in ("blur", "spotlight", "step_marker"):
                    if kind in ("blur", "spotlight", "step_marker"):
                        self._select_tool(state, kind, bindings, env)
                    rect = raw_op.get("rect") or raw_op.get("box")
                    raw_from = raw_op.get("from") or (rect[:2] if isinstance(rect, (list, tuple)) and len(rect) == 4 else None)
                    raw_to = raw_op.get("to") or (rect[2:4] if isinstance(rect, (list, tuple)) and len(rect) == 4 else raw_from)
                    if not isinstance(raw_from, (list, tuple)) or len(raw_from) != 2 or not isinstance(raw_to, (list, tuple)) or len(raw_to) != 2:
                        raise self._err_cls("invalid_args", f"{kind} op requires 'from' [x, y] and 'to' [x, y]")
                    fx, fy = map_points([(float(raw_from[0]), float(raw_from[1]))], coord_space=op_space, anchor_box=anchor_box, win=win, img_size=img_size)[0]
                    tx, ty = map_points([(float(raw_to[0]), float(raw_to[1]))], coord_space=op_space, anchor_box=anchor_box, win=win, img_size=img_size)[0]
                    if kind == "step_marker":
                        self._move_abs(round(fx), round(fy), env)
                        self._sleep(0.015)
                        self._click_btn("0xC0", env)
                        state["committed_undos"] += 1
                    elif kind == "circle":
                        # Draw circles as deterministic elliptical-arc strokes (avoids flaky Tab modifier drag).
                        if state["active_tool"] != "pen":
                            self._select_tool(state, "pen", bindings, env)
                        pts = elliptical_arc((fx + tx) * 0.5, (fy + ty) * 0.5, max(1.0, abs(tx - fx) * 0.5), max(1.0, abs(ty - fy) * 0.5), 0.0, 360.0)
                        ok = self._stream_stroke(state, pts, speed=op_speed, duration_ms=op_dur, jitter_px=0.0, mod_codes=[], env=env, abort_event=abort_event)
                        if not ok:
                            return {"status": "aborted_by_user", "undone_steps": self._rollback(state, env), "stroke_count": state["stroke_count"]}
                        state["committed_undos"] += 1
                        state["stroke_count"] += 1
                    else:
                        ok = self._stream_stroke(state, [(fx, fy), (tx, ty)], speed=op_speed, duration_ms=op_dur, jitter_px=0.0, mod_codes=DRAG_MOD_CODES.get(kind, []), env=env, abort_event=abort_event)
                        if not ok:
                            return {"status": "aborted_by_user", "undone_steps": self._rollback(state, env)}
                        state["committed_undos"] += 1
                        state["stroke_count"] += 1
                elif kind == "handwrite":
                    txt = str(raw_op.get("text") or "")
                    if not txt.strip():
                        raise self._err_cls("invalid_args", "handwrite op requires 'text'")
                    box_raw = raw_op.get("box")
                    if isinstance(box_raw, (list, tuple)) and len(box_raw) == 4:
                        bx, by, bw, bh = (float(v) for v in box_raw)
                        p0, p1 = map_points([(bx, by), (bx + bw, by + bh)], coord_space=op_space, anchor_box=anchor_box, win=win, img_size=img_size)
                        fit_xywh = (p0[0], p0[1], max(1.0, p1[0] - p0[0]), max(1.0, p1[1] - p0[1]))
                    else:
                        ax1, ay1, ax2, ay2 = anchor_box
                        fit_xywh = (float(ax1), float(ay1), max(1.0, float(ax2 - ax1)), max(1.0, float(ay2 - ay1)))
                    max_strokes = int(raw_op.get("max_strokes") or 400)
                    subpaths = layout_handwriting(
                        txt,
                        fit_xywh,
                        style=str(raw_op.get("style") or "neat"),
                        align=str(raw_op.get("align") or "left"),
                        seed=int(raw_op["seed"]) if raw_op.get("seed") is not None else None,
                    )
                    if len(subpaths) > max_strokes:
                        raise self._err_cls("invalid_args", f"handwrite generated {len(subpaths)} strokes (> max_strokes={max_strokes}); use shorter text or op='text'")
                    if state["active_tool"] != "pen":
                        self._select_tool(state, "pen", bindings, env)
                    if raw_op.get("color"):
                        self._apply_style(state, {"color": raw_op["color"]}, bindings, env)
                    for sp in subpaths:
                        if self._aborted(abort_event):
                            return {"status": "aborted_by_user", "undone_steps": self._rollback(state, env), "stroke_count": state["stroke_count"]}
                        ok = self._stream_stroke(state, sp, speed=op_speed, duration_ms=op_dur, jitter_px=0.0, mod_codes=[], env=env, abort_event=abort_event)
                        if not ok:
                            return {"status": "aborted_by_user", "undone_steps": self._rollback(state, env), "stroke_count": state["stroke_count"]}
                        state["committed_undos"] += 1
                        state["stroke_count"] += 1
                elif kind == "math":
                    latex = str(raw_op.get("latex") or raw_op.get("text") or "")
                    if not latex.strip():
                        raise self._err_cls("invalid_args", "math op requires 'latex'")
                    box_raw = raw_op.get("box")
                    if isinstance(box_raw, (list, tuple)) and len(box_raw) == 4:
                        bx, by, bw, bh = (float(v) for v in box_raw)
                        p0, p1 = map_points([(bx, by), (bx + bw, by + bh)], coord_space=op_space, anchor_box=anchor_box, win=win, img_size=img_size)
                        fit_xywh = (p0[0], p0[1], max(1.0, p1[0] - p0[0]), max(1.0, p1[1] - p0[1]))
                    else:
                        ax1, ay1, ax2, ay2 = anchor_box
                        fit_xywh = (float(ax1), float(ay1), max(1.0, float(ax2 - ax1)), max(1.0, float(ay2 - ay1)))
                    max_strokes = int(raw_op.get("max_strokes") or 400)
                    try:
                        subpaths = layout_math(
                            latex,
                            fit_xywh,
                            style=str(raw_op.get("style") or "tech"),
                            align=str(raw_op.get("align") or "center"),
                        )
                    except MissingMathDependencyError as exc:
                        raise self._err_cls("missing_optional_dependency", str(exc)) from exc
                    if len(subpaths) > max_strokes:
                        raise self._err_cls("invalid_args", f"math generated {len(subpaths)} strokes (> max_strokes={max_strokes})")
                    if state["active_tool"] != "pen":
                        self._select_tool(state, "pen", bindings, env)
                    if raw_op.get("color"):
                        self._apply_style(state, {"color": raw_op["color"]}, bindings, env)
                    for sp in subpaths:
                        if self._aborted(abort_event):
                            return {"status": "aborted_by_user", "undone_steps": self._rollback(state, env), "stroke_count": state["stroke_count"]}
                        ok = self._stream_stroke(state, sp, speed=op_speed, duration_ms=op_dur, jitter_px=0.0, mod_codes=[], env=env, abort_event=abort_event)
                        if not ok:
                            return {"status": "aborted_by_user", "undone_steps": self._rollback(state, env), "stroke_count": state["stroke_count"]}
                        state["committed_undos"] += 1
                        state["stroke_count"] += 1
                else:
                    if kind in ("marker", "eraser", "laser", "pen") and state["active_tool"] != kind:
                        self._select_tool(state, kind, bindings, env)
                    subpaths = self._build_subpaths(kind, raw_op, anchor_box, win, img_size, op_space)
                    stroke_jitter = 0.0 if kind in ("poly", "polygon") else op_jitter
                    for sp in subpaths:
                        if self._aborted(abort_event):
                            return {"status": "aborted_by_user", "undone_steps": self._rollback(state, env)}
                        ok = self._stream_stroke(state, sp, speed=op_speed, duration_ms=op_dur, jitter_px=stroke_jitter, mod_codes=[], env=env, abort_event=abort_event)
                        if not ok:
                            return {"status": "aborted_by_user", "undone_steps": self._rollback(state, env)}
                        if kind != "laser":
                            state["committed_undos"] += 1
                            state["stroke_count"] += 1

            return {
                "status": "ok",
                "ops_executed": len(ops),
                "committed_undos": state["committed_undos"],
                "stroke_count": state["stroke_count"],
                "board": state["board"],
            }
        finally:
            if state["mode"] != "hidden":
                if state["drag_held"] or state["held_mods"]:
                    self._rollback(state, env)
                elif state["board"] == "transparent" and not state["frozen"]:
                    try:
                        if state["mode"] == "full":
                            self._exec(["wayscriber", "--light-toggle"], env)
                            self._sleep(0.05)
                        self._exec(["wayscriber", "--light-draw-off"], env)
                    except self._err_cls:
                        pass
