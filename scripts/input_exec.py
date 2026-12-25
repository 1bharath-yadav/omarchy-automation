"""Deterministic ydotool / wtype input executor with window verification and button-release safety."""

from __future__ import annotations

import os
import subprocess
import threading
import time
from collections.abc import Callable
from typing import Any

from act_draw import build_draw_subpaths
from annotate_geom import sample_minimum_jerk
from annotate_handwrite import layout_handwriting
from annotate_math import MissingMathDependencyError, layout_math
from annotate_wayscriber import WayscriberController
from compositor import WindowInfo
from wayscriber_keymap import restore_clipboard, snapshot_clipboard
from ydotool_socket import YdotooldClient

MODIFIER_ALIASES = {
    "ctrl": "ctrl",
    "control": "ctrl",
    "shift": "shift",
    "alt": "alt",
    "altgr": "altgr",
    "super": "win",
    "meta": "win",
    "win": "win",
    "logo": "win",
}

_WTYPE_DELAY_MS = {"fast": 0, "balanced": 18, "deliberate": 42}

KEY_ALIASES = {
    "enter": "Return",
    "return": "Return",
    "esc": "Escape",
    "escape": "Escape",
    "space": "space",
    "tab": "Tab",
    "backspace": "BackSpace",
    "delete": "Delete",
    "del": "Delete",
    "up": "Up",
    "down": "Down",
    "left": "Left",
    "right": "Right",
    "home": "Home",
    "end": "End",
    "pageup": "Prior",
    "pagedown": "Next",
}

_MOD_EVDEV = {"ctrl": (29, 97), "shift": (42, 54), "alt": (56, 100), "altgr": (100,), "win": (125,)}
_CHAR_EVDEV = {
    **dict(zip("1234567890-=", [2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13])),
    **dict(zip("!@#$%^&*()_+", [2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13])),
    **dict(zip("qwertyuiop[]", [16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26, 27])),
    **dict(zip("asdfghjkl;'`", [30, 31, 32, 33, 34, 35, 36, 37, 38, 39, 40, 41])),
    **dict(zip("zxcvbnm,./", [44, 45, 46, 47, 48, 49, 50, 51, 52, 53])),
    "{": 26, "}": 27, "\\": 43, "|": 43, ":": 39, '"': 40, "~": 41, "<": 51, ">": 52, "?": 53, " ": 57, "\n": 28, "\t": 15,
}
_KEY_EVDEV = {
    "escape": 1, "esc": 1, "return": 28, "enter": 28, "tab": 15, "backspace": 14, "space": 57, "delete": 111, "del": 111,
    "up": 103, "left": 105, "right": 106, "down": 108, "home": 102, "end": 107, "prior": 104, "next": 109,
    "pageup": 104, "pagedown": 109,
    **{f"f{n}": 58 + n for n in range(1, 11)},
    "f11": 87, "f12": 88,
    **{k: v for k, v in _CHAR_EVDEV.items() if k.isalnum()},
}


def synthetic_codes_for_chord(chord: str) -> list[int]:
    codes: list[int] = []
    for part in chord.split("+"):
        low = part.strip().lower()
        mod_key = MODIFIER_ALIASES.get(low)
        if mod_key and mod_key in _MOD_EVDEV:
            codes.extend(_MOD_EVDEV[mod_key])
        elif low in _KEY_EVDEV:
            codes.append(_KEY_EVDEV[low])
    return sorted(set(codes)) or [28]


def synthetic_codes_for_text(text: str) -> list[int]:
    codes: set[int] = set()
    for ch in text:
        if ch.isupper() or ch in '!@#$%^&*()_+{}|:"<>?~':
            codes.update((42, 54))
        code = _CHAR_EVDEV.get(ch.lower())
        if code is not None:
            codes.add(code)
    return sorted(codes) or [57]


def needs_clipboard_paste(text: str) -> bool:
    """Use clipboard paste for whitespace edges, multiline text, or Excel formulas."""
    if not text:
        return False
    if text != text.strip() or any(ch in text for ch in ("\n", "\r", "\t")):
        return True
    return text.startswith("=") and any(ch in text for ch in ('(', ')', '"', ',', ';'))


class InputExecutionError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def ydotool_env(base_env: dict[str, str] | None = None) -> dict[str, str]:
    env = dict(os.environ if base_env is None else base_env)
    if not env.get("YDOTOOL_SOCKET"):
        runtime = env.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
        env["YDOTOOL_SOCKET"] = str(os.path.join(runtime, ".ydotool_socket"))
    return env


def translate_wtype_chord(chord: str) -> list[str]:
    """Convert 'Ctrl+Shift+C' or 'Escape' into `wtype` argv tokens."""
    parts = [part.strip() for part in chord.split("+") if part.strip()]
    if not parts:
        raise ValueError("key chord cannot be empty")
    mods: list[str] = []
    keys: list[str] = []
    for part in parts:
        low = part.lower()
        if low in MODIFIER_ALIASES:
            mod = MODIFIER_ALIASES[low]
            if mod not in mods:
                mods.append(mod)
        else:
            mapped = KEY_ALIASES.get(low, part if len(part) > 1 else low)
            keys.append(mapped)
    if not keys:
        raise ValueError(f"chord {chord!r} has no non-modifier key")

    argv = ["wtype"]
    for mod in mods:
        argv.extend(["-M", mod])
    for key in keys:
        argv.extend(["-k", key])
    for mod in reversed(mods):
        argv.extend(["-m", mod])
    return argv


def translate_ydotool_chord(chord: str) -> list[str] | None:
    """Convert a chord like 'Alt+a' or 'Ctrl+Shift+C' to `ydotool key` evdev codes.

    Hyprland ignores virtual-keyboard (`wtype`) events for global `bind` rules,
    whereas `ydotool` injects through `/dev/uinput` so global binds fire even
    on empty workspaces. Returns None for keysyms outside `_KEY_EVDEV`.
    """
    parts = [part.strip() for part in chord.split("+") if part.strip()]
    if not parts:
        raise ValueError("key chord cannot be empty")
    mod_codes: list[int] = []
    key_codes: list[int] = []
    for part in parts:
        low = part.lower()
        mod_key = MODIFIER_ALIASES.get(low)
        if mod_key and mod_key in _MOD_EVDEV:
            code = _MOD_EVDEV[mod_key][0]
            if code not in mod_codes:
                mod_codes.append(code)
        elif low in _KEY_EVDEV:
            key_codes.append(_KEY_EVDEV[low])
        else:
            return None
    if not key_codes:
        raise ValueError(f"chord {chord!r} has no non-modifier key")
    events = [f"{c}:1" for c in mod_codes]
    for kc in key_codes:
        events.extend([f"{kc}:1", f"{kc}:0"])
    events.extend(f"{c}:0" for c in reversed(mod_codes))
    return ["ydotool", "key", "-d", "12", *events]


def verify_window_bounds(
    windows: list[WindowInfo],
    expected_addr: str,
    expected_bounds: tuple[int, int, int, int] | None,
    *,
    tolerance_px: int = 4,
) -> WindowInfo:
    win = next((item for item in windows if item.address == expected_addr), None)
    if win is None:
        raise InputExecutionError("stale_window", f"target window {expected_addr!r} no longer exists")
    if expected_bounds is not None:
        ex, ey, ew, eh = expected_bounds
        if (
            abs(win.x - ex) > tolerance_px
            or abs(win.y - ey) > tolerance_px
            or abs(win.w - ew) > tolerance_px
            or abs(win.h - eh) > tolerance_px
        ):
            raise InputExecutionError("stale_window", f"window {expected_addr!r} moved/resized beyond {tolerance_px}px")
    return win


class InputExecutor:
    """Executes pointer and keyboard primitives via ydotool and wtype."""

    def __init__(
        self,
        *,
        run_cmd: Callable[[list[str], dict[str, str] | None], subprocess.CompletedProcess[str]] | None = None,
        clipboard_runner: Callable[..., subprocess.CompletedProcess[bytes]] | None = None,
        on_cursor_move: Callable[[tuple[int, int]], None] | None = None,
        move_cursor: Callable[[int, int], None] | None = None,
        cursor_fn: Callable[[], tuple[int, int]] | None = None,
        on_synthetic_keys: Callable[[list[int], float], None] | None = None,
        is_overlay_active: Callable[[], bool] | None = None,
    ) -> None:
        self._run_cmd = run_cmd or self._default_run
        self._clipboard_runner = clipboard_runner
        self._on_cursor_move = on_cursor_move
        self._move_cursor = move_cursor
        self._cursor_fn = cursor_fn
        self._last_xy: tuple[int, int] | None = None
        self._on_synthetic_keys = on_synthetic_keys
        self._is_overlay_active = is_overlay_active
        self._yd_sock: YdotooldClient | None = YdotooldClient() if run_cmd is None else None
        self._wayscriber = WayscriberController(
            exec_cmd=self._exec,
            move_abs=lambda x, y, env: self._move_abs(x, y, env),
            click_btn=self._click_btn,
            mark_synthetic=self._mark_synthetic,
            env_fn=ydotool_env,
            error_cls=InputExecutionError,
            is_overlay_active=self._is_overlay_active,
            fast_socket=bool(self._yd_sock is not None and self._yd_sock.available()),
        )

    def _paste_text(
        self,
        text: str,
        key: str,
        env: dict[str, str],
        abort_event: threading.Event | None,
        interrupt_event: threading.Event | None = None,
    ) -> dict[str, Any]:
        snap = snapshot_clipboard(self._clipboard_runner)
        try:
            argv = ["wl-copy", "--type", "text/plain;charset=utf-8"]
            payload = text.encode("utf-8")
            if self._clipboard_runner is not None:
                proc = self._clipboard_runner(argv, input=payload, timeout=0.8)
            else:
                proc = subprocess.run(argv, input=payload, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False, timeout=0.8)
            if proc.returncode != 0:
                raise InputExecutionError("input_failed", f"wl-copy failed with code {proc.returncode}")
            time.sleep(0.04)
            if stop := self._stop_status(abort_event, interrupt_event):
                return {"status": stop}
            chord = key or "Ctrl+v"
            self._mark_synthetic(synthetic_codes_for_chord(chord), 0.35)
            self._exec(translate_wtype_chord(chord), env)
            time.sleep(0.14)
            return {"status": "ok"}
        finally:
            restore_clipboard(snap, self._clipboard_runner)

    @staticmethod
    def _default_run(argv: list[str], env: dict[str, str] | None) -> subprocess.CompletedProcess[str]:
        return subprocess.run(argv, env=env, capture_output=True, text=True, check=False)

    def _exec(self, argv: list[str], env: dict[str, str]) -> None:
        proc = self._run_cmd(argv, env)
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout or "").strip()
            raise InputExecutionError("input_failed", f"{argv[0]} failed: {err or proc.returncode}")

    def _move_abs(self, x: int, y: int, env: dict[str, str]) -> None:
        if self._move_cursor is not None:
            self._move_cursor(x, y)
        elif self._yd_sock is not None and self._yd_sock.available():
            try:
                self._yd_sock.move_abs(x, y)
            except OSError:
                self._exec(["ydotool", "mousemove", "--absolute", "--", str(x), str(y)], env)
        else:
            self._exec(["ydotool", "mousemove", "--absolute", "--", str(x), str(y)], env)
        self._last_xy = (x, y)
        if self._on_cursor_move:
            self._on_cursor_move((x, y))

    def _travel_to(
        self,
        tx: int,
        ty: int,
        env: dict[str, str],
        *,
        speed: str = "fast",
        abort_event: threading.Event | None = None,
        interrupt_event: threading.Event | None = None,
    ) -> str | None:
        if speed == "fast":
            self._move_abs(tx, ty, env)
            return None
        start = self._cursor_fn() if self._cursor_fn is not None else self._last_xy
        if start is None or abs(tx - start[0]) + abs(ty - start[1]) < 8:
            self._move_abs(tx, ty, env)
            return None
        geom_speed, hz, jitter = ("normal", 90, 0.5) if speed == "balanced" else ("slow", 90, 0.8)
        pts = sample_minimum_jerk([start, (tx, ty)], speed=geom_speed, hz=hz, jitter_px=jitter)
        for pt in pts:
            if stop := self._stop_status(abort_event, interrupt_event):
                return stop
            if pt.dt > 0:
                time.sleep(min(0.05, pt.dt))
            self._move_abs(pt.x, pt.y, env)
        if (tx, ty) != self._last_xy:
            self._move_abs(tx, ty, env)
        return None

    def _build_env(self) -> dict[str, str]:
        return ydotool_env()

    def click_multi(self, x: int, y: int, count: int, env: dict[str, str], *, gap_s: float = 0.03) -> None:
        """Emit double/triple left click at logical (x, y) without risking whole-page Ctrl+a."""
        self._move_abs(x, y, env)
        time.sleep(0.02)
        for i in range(max(1, int(count))):
            self._click_btn("0xC0", env)
            if i + 1 < count and gap_s > 0:
                time.sleep(gap_s)

    def _mark_synthetic(self, codes: list[int], ttl_sec: float = 0.45) -> None:
        if self._on_synthetic_keys is not None:
            self._on_synthetic_keys(codes, ttl_sec)

    def _click_btn(self, code_hex: str, env: dict[str, str], *, extra: list[str] | None = None, ttl_sec: float = 0.45) -> None:
        self._mark_synthetic([272], ttl_sec)
        if not extra and self._yd_sock is not None and self._yd_sock.available():
            try:
                if self._yd_sock.click_hex(code_hex):
                    return
            except OSError:
                pass
        cmd = ["ydotool", "click"]
        if extra:
            cmd.extend(extra)
        cmd.append(code_hex)
        self._exec(cmd, env)

    @staticmethod
    def _stop_status(abort_event: threading.Event | None, interrupt_event: threading.Event | None = None) -> str | None:
        if abort_event is not None and abort_event.is_set():
            return "aborted_by_user"
        if interrupt_event is not None and interrupt_event.is_set():
            return "interrupted_by_user"
        return None

    def _execute_strokes(
        self,
        subpaths: list[list[tuple[float, float]]],
        env: dict[str, str],
        *,
        speed: str,
        abort_event: threading.Event | None,
        interrupt_event: threading.Event | None,
    ) -> dict[str, Any]:
        geom_speed = "fast" if speed == "fast" else ("normal" if speed == "balanced" else "slow")
        fast_sock = self._yd_sock is not None and self._yd_sock.available()
        down_settle = 0.008 if fast_sock else 0.014
        up_settle = 0.010 if fast_sock else 0.016
        dot_hold = 0.016 if fast_sock else 0.022
        drawn = 0
        for sp in subpaths:
            if not sp:
                continue
            if stop := self._stop_status(abort_event, interrupt_event):
                return {"status": stop, "stroke_count": drawn}
            button_held = False
            try:
                if len(sp) == 1:
                    self._move_abs(round(sp[0][0]), round(sp[0][1]), env)
                    time.sleep(0.012)
                    if stop := self._stop_status(abort_event, interrupt_event):
                        return {"status": stop, "stroke_count": drawn}
                    self._click_btn("0x40", env, ttl_sec=0.5)
                    button_held = True
                    time.sleep(dot_hold)
                    self._click_btn("0x80", env)
                    button_held = False
                    drawn += 1
                    continue
                sampled = sample_minimum_jerk(sp, speed=geom_speed, jitter_px=0.0)
                if len(sampled) < 2:
                    continue
                self._move_abs(sampled[0].x, sampled[0].y, env)
                time.sleep(0.012)
                if stop := self._stop_status(abort_event, interrupt_event):
                    return {"status": stop, "stroke_count": drawn}
                self._click_btn("0x40", env, ttl_sec=max(1.5, sum(p.dt for p in sampled) + 0.8))
                button_held = True
                time.sleep(down_settle)
                for pt in sampled[1:]:
                    if stop := self._stop_status(abort_event, interrupt_event):
                        return {"status": stop, "stroke_count": drawn}
                    if pt.dt > 0:
                        time.sleep(min(0.05, pt.dt))
                    self._move_abs(pt.x, pt.y, env)
                time.sleep(up_settle)
                self._click_btn("0x80", env)
                button_held = False
                time.sleep(0.012)
                drawn += 1
            finally:
                if button_held:
                    try:
                        self._click_btn("0x80", env)
                    except InputExecutionError:
                        pass
        return {"status": "ok", "stroke_count": drawn}

    def execute(
        self,
        action: str,
        *,
        target_xy: tuple[int, int] | None = None,
        from_xy: tuple[int, int] | None = None,
        to_xy: tuple[int, int] | None = None,
        box: tuple[float, float, float, float] | None = None,
        direction: str = "down",
        steps: int = 3,
        text: str | None = None,
        latex: str | None = None,
        shape: str | None = None,
        center: tuple[float, float] | None = None,
        radius: float | None = None,
        rx: float | None = None,
        ry: float | None = None,
        sides: int = 5,
        rotation_deg: float = -90.0,
        start_deg: float = 0.0,
        end_deg: float = 180.0,
        points: list[tuple[float, float]] | list[list[float]] | None = None,
        closed: bool = True,
        svg_d: str | None = None,
        smooth_iters: int = 0,
        style: str | None = None,
        align: str | None = None,
        seed: int | None = None,
        max_strokes: int = 400,
        key: str | None = None,
        raw: bool = False,
        speed: str = "fast",
        abort_event: threading.Event | None = None,
        interrupt_event: threading.Event | None = None,
    ) -> dict[str, Any]:
        if speed not in ("fast", "balanced", "deliberate"):
            raise InputExecutionError("invalid_args", f"unsupported speed {speed!r}; expected fast|balanced|deliberate")
        env = ydotool_env()
        if stop := self._stop_status(abort_event, interrupt_event):
            return {"status": stop}

        if action in ("click", "dblclick"):
            if target_xy is None:
                raise InputExecutionError("invalid_args", f"{action} requires target coordinates")
            if stop := self._travel_to(target_xy[0], target_xy[1], env, speed=speed, abort_event=abort_event, interrupt_event=interrupt_event):
                return {"status": stop}
            time.sleep(0.015)
            if stop := self._stop_status(abort_event, interrupt_event):
                return {"status": stop}
            self._click_btn("0xC0", env, extra=None if action == "click" else ["-r", "2"])
            return {"status": "ok"}

        if action == "drag":
            if from_xy is None or to_xy is None:
                raise InputExecutionError("invalid_args", "drag requires from_xy and to_xy")
            if stop := self._travel_to(from_xy[0], from_xy[1], env, speed=speed, abort_event=abort_event, interrupt_event=interrupt_event):
                return {"status": stop}
            if stop := self._stop_status(abort_event, interrupt_event):
                return {"status": stop}
            button_held = False
            try:
                self._click_btn("0x40", env, ttl_sec=2.0)
                button_held = True
                if speed == "fast":
                    segments = 8
                    for step in range(1, segments + 1):
                        if stop := self._stop_status(abort_event, interrupt_event):
                            return {"status": stop}
                        nx = round(from_xy[0] + (to_xy[0] - from_xy[0]) * (step / segments))
                        ny = round(from_xy[1] + (to_xy[1] - from_xy[1]) * (step / segments))
                        self._move_abs(nx, ny, env)
                        time.sleep(0.01)
                else:
                    geom_speed, hz = ("normal", 130) if speed == "balanced" else ("slow", 160)
                    for pt in sample_minimum_jerk([from_xy, to_xy], speed=geom_speed, hz=hz, jitter_px=0.5)[1:]:
                        if stop := self._stop_status(abort_event, interrupt_event):
                            return {"status": stop}
                        if pt.dt > 0:
                            time.sleep(min(0.05, pt.dt))
                        self._move_abs(pt.x, pt.y, env)
                    self._move_abs(to_xy[0], to_xy[1], env)
                self._click_btn("0x80", env)
                button_held = False
                return {"status": "ok"}
            finally:
                if button_held:
                    try:
                        self._click_btn("0x80", env)
                    except InputExecutionError:
                        pass

        if action in ("handwrite", "math"):
            if box is None or box[2] <= 0 or box[3] <= 0:
                raise InputExecutionError("invalid_args", f"{action} requires positive box (x, y, w, h)")
            if action == "handwrite":
                payload = str(text or "")
                if not payload.strip():
                    raise InputExecutionError("invalid_args", "handwrite requires non-empty text")
                try:
                    subpaths = layout_handwriting(payload, box, style=style or "neat", align=align or "left", seed=seed)
                except ValueError as exc:
                    raise InputExecutionError("invalid_args", str(exc)) from exc
            else:
                payload = str(latex or text or "")
                if not payload.strip():
                    raise InputExecutionError("invalid_args", "math requires non-empty latex")
                try:
                    subpaths = layout_math(payload, box, style=style or "tech", align=align or "center")
                except MissingMathDependencyError as exc:
                    raise InputExecutionError("missing_optional_dependency", str(exc)) from exc
                except ValueError as exc:
                    raise InputExecutionError("invalid_args", str(exc)) from exc
            if len(subpaths) > max_strokes:
                raise InputExecutionError("invalid_args", f"{action} generated {len(subpaths)} strokes (> max_strokes={max_strokes})")
            return self._execute_strokes(subpaths, env, speed=speed, abort_event=abort_event, interrupt_event=interrupt_event)

        if action == "draw":
            try:
                subpaths = build_draw_subpaths(
                    str(shape or ""),
                    box=box,
                    center=center,
                    radius=radius,
                    rx=rx,
                    ry=ry,
                    sides=sides,
                    rotation_deg=rotation_deg,
                    start_deg=start_deg,
                    end_deg=end_deg,
                    from_xy=from_xy,
                    to_xy=to_xy,
                    points=points,
                    closed=closed,
                    svg_d=svg_d,
                    smooth_iters=smooth_iters,
                )
            except ValueError as exc:
                raise InputExecutionError("invalid_args", str(exc)) from exc
            if len(subpaths) > max_strokes:
                raise InputExecutionError("invalid_args", f"draw generated {len(subpaths)} strokes (> max_strokes={max_strokes})")
            return self._execute_strokes(subpaths, env, speed=speed, abort_event=abort_event, interrupt_event=interrupt_event)

        if action == "scroll":
            if target_xy is not None and (
                stop := self._travel_to(target_xy[0], target_xy[1], env, speed=speed, abort_event=abort_event, interrupt_event=interrupt_event)
            ):
                return {"status": stop}
            if stop := self._stop_status(abort_event, interrupt_event):
                return {"status": stop}
            deltas = {"up": (0, steps), "down": (0, -steps), "left": (-steps, 0), "right": (steps, 0)}
            if direction not in deltas:
                raise InputExecutionError("invalid_args", f"unsupported scroll direction {direction!r}")
            dx, dy = deltas[direction]
            self._exec(["ydotool", "mousemove", "-w", "--", str(dx), str(dy)], env)
            return {"status": "ok"}

        if action in ("type", "paste"):
            if text is None:
                raise InputExecutionError("invalid_args", f"{action} requires text")
            if target_xy is not None:
                if stop := self._travel_to(target_xy[0], target_xy[1], env, speed=speed, abort_event=abort_event, interrupt_event=interrupt_event):
                    return {"status": stop}
                if stop := self._stop_status(abort_event, interrupt_event):
                    return {"status": stop}
                self._click_btn("0xC0", env)
            if stop := self._stop_status(abort_event, interrupt_event):
                return {"status": stop}
            if action == "paste" or (not raw and needs_clipboard_paste(text)):
                return self._paste_text(text, key or "Ctrl+v", env, abort_event, interrupt_event)
            delay_ms = _WTYPE_DELAY_MS.get(speed, 0)
            synth_ttl = max(0.35, (len(text) * delay_ms) / 1000.0 + 0.35)
            self._mark_synthetic(synthetic_codes_for_text(text), synth_ttl)
            argv = ["wtype", "-d", str(delay_ms), "--", text] if delay_ms > 0 else ["wtype", "--", text]
            self._exec(argv, env)
            return {"status": "ok"}

        if action == "press":
            if not key:
                raise InputExecutionError("invalid_args", "press requires key")
            if target_xy is not None:
                if stop := self._travel_to(target_xy[0], target_xy[1], env, speed=speed, abort_event=abort_event, interrupt_event=interrupt_event):
                    return {"status": stop}
                if stop := self._stop_status(abort_event, interrupt_event):
                    return {"status": stop}
                self._click_btn("0xC0", env)
            if stop := self._stop_status(abort_event, interrupt_event):
                return {"status": stop}
            self._mark_synthetic(synthetic_codes_for_chord(key), 0.35)
            self._exec(translate_ydotool_chord(key) or translate_wtype_chord(key), env)
            return {"status": "ok"}

        raise InputExecutionError("invalid_args", f"unknown action {action!r}")

    def annotate_batch(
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
        return self._wayscriber.run_batch(
            ops=ops,
            anchor_box=anchor_box,
            win=win,
            img_size=img_size,
            coord_space=coord_space,
            speed=speed,
            jitter_px=jitter_px,
            board=board,
            abort_event=abort_event,
        )

    def annotate_wayscriber(
        self,
        shape: str,
        *,
        from_xy: tuple[int, int] | None = None,
        to_xy: tuple[int, int] | None = None,
        text: str | None = None,
        abort_event: threading.Event | None = None,
    ) -> dict[str, Any]:
        """Drive wayscriber overlay for single-shape or control commands."""
        op: dict[str, Any] = {"op": shape}
        if shape == "text":
            if from_xy is None or not text:
                raise InputExecutionError("invalid_args", "annotate text requires target coordinates and --text")
            op["xy"] = [from_xy[0], from_xy[1]]
            op["text"] = text
        elif shape in ("box", "circle", "line", "arrow"):
            if from_xy is None or to_xy is None:
                raise InputExecutionError("invalid_args", f"unsupported or incomplete annotate shape {shape!r}")
            op["from"] = [from_xy[0], from_xy[1]]
            op["to"] = [to_xy[0], to_xy[1]]
        elif shape not in ("clear", "hide"):
            raise InputExecutionError("invalid_args", f"unsupported annotate shape {shape!r}")
        res = self._wayscriber.run_batch(ops=[op], abort_event=abort_event)
        if res.get("status") == "ok":
            return {"status": "ok", "shape": shape}
        return res
