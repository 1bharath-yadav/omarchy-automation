"""Deterministic ydotool / wtype input executor with window verification and button-release safety."""

from __future__ import annotations

import os
import subprocess
import threading
import time
from collections.abc import Callable
from typing import Any

from compositor import WindowInfo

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
        on_cursor_move: Callable[[tuple[int, int]], None] | None = None,
        move_cursor: Callable[[int, int], None] | None = None,
        on_synthetic_keys: Callable[[list[int], float], None] | None = None,
        is_overlay_active: Callable[[], bool] | None = None,
    ) -> None:
        self._run_cmd = run_cmd or self._default_run
        self._on_cursor_move = on_cursor_move
        self._move_cursor = move_cursor
        self._on_synthetic_keys = on_synthetic_keys
        self._is_overlay_active = is_overlay_active

    @staticmethod
    def _default_run(argv: list[str], env: dict[str, str] | None) -> subprocess.CompletedProcess[str]:
        return subprocess.run(argv, env=env, capture_output=True, text=True, check=False)

    def _exec(self, argv: list[str], env: dict[str, str]) -> None:
        proc = self._run_cmd(argv, env)
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout or "").strip()
            raise InputExecutionError("input_failed", f"{argv[0]} failed: {err or proc.returncode}")

    def _move_abs(self, x: int, y: int, env: dict[str, str]) -> None:
        if self._on_cursor_move:
            self._on_cursor_move((x, y))
        if self._move_cursor is not None:
            self._move_cursor(x, y)
            return
        self._exec(["ydotool", "mousemove", "--absolute", "--", str(x), str(y)], env)

    def _mark_synthetic(self, codes: list[int], ttl_sec: float = 0.45) -> None:
        if self._on_synthetic_keys is not None:
            self._on_synthetic_keys(codes, ttl_sec)

    def _click_btn(self, code_hex: str, env: dict[str, str], *, extra: list[str] | None = None, ttl_sec: float = 0.45) -> None:
        self._mark_synthetic([272], ttl_sec)
        cmd = ["ydotool", "click"]
        if extra:
            cmd.extend(extra)
        cmd.append(code_hex)
        self._exec(cmd, env)

    @staticmethod
    def _aborted(abort_event: threading.Event | None) -> bool:
        return bool(abort_event is not None and abort_event.is_set())

    def execute(
        self,
        action: str,
        *,
        target_xy: tuple[int, int] | None = None,
        from_xy: tuple[int, int] | None = None,
        to_xy: tuple[int, int] | None = None,
        direction: str = "down",
        steps: int = 3,
        text: str | None = None,
        key: str | None = None,
        abort_event: threading.Event | None = None,
    ) -> dict[str, Any]:
        env = ydotool_env()
        if self._aborted(abort_event):
            return {"status": "aborted_by_user"}

        if action in ("click", "dblclick"):
            if target_xy is None:
                raise InputExecutionError("invalid_args", f"{action} requires target coordinates")
            self._move_abs(target_xy[0], target_xy[1], env)
            time.sleep(0.015)
            if self._aborted(abort_event):
                return {"status": "aborted_by_user"}
            self._click_btn("0xC0", env, extra=None if action == "click" else ["-r", "2"])
            return {"status": "ok"}

        if action == "drag":
            if from_xy is None or to_xy is None:
                raise InputExecutionError("invalid_args", "drag requires from_xy and to_xy")
            self._move_abs(from_xy[0], from_xy[1], env)
            if self._aborted(abort_event):
                return {"status": "aborted_by_user"}
            button_held = False
            try:
                self._click_btn("0x40", env, ttl_sec=1.2)
                button_held = True
                segments = 8
                for step in range(1, segments + 1):
                    if self._aborted(abort_event):
                        return {"status": "aborted_by_user"}
                    nx = round(from_xy[0] + (to_xy[0] - from_xy[0]) * (step / segments))
                    ny = round(from_xy[1] + (to_xy[1] - from_xy[1]) * (step / segments))
                    self._move_abs(nx, ny, env)
                    time.sleep(0.01)
                self._click_btn("0x80", env)
                button_held = False
                return {"status": "ok"}
            finally:
                if button_held:
                    try:
                        self._click_btn("0x80", env)
                    except InputExecutionError:
                        pass

        if action == "scroll":
            if target_xy is not None:
                self._move_abs(target_xy[0], target_xy[1], env)
            if self._aborted(abort_event):
                return {"status": "aborted_by_user"}
            deltas = {
                "up": (0, steps),
                "down": (0, -steps),
                "left": (-steps, 0),
                "right": (steps, 0),
            }
            if direction not in deltas:
                raise InputExecutionError("invalid_args", f"unsupported scroll direction {direction!r}")
            dx, dy = deltas[direction]
            self._exec(["ydotool", "mousemove", "-w", "--", str(dx), str(dy)], env)
            return {"status": "ok"}

        if action == "type":
            if text is None:
                raise InputExecutionError("invalid_args", "type requires text")
            if target_xy is not None:
                self._move_abs(target_xy[0], target_xy[1], env)
                if self._aborted(abort_event):
                    return {"status": "aborted_by_user"}
                self._click_btn("0xC0", env)
            if self._aborted(abort_event):
                return {"status": "aborted_by_user"}
            self._exec(["wtype", "--", text], env)
            return {"status": "ok"}

        if action == "press":
            if not key:
                raise InputExecutionError("invalid_args", "press requires key")
            if target_xy is not None:
                self._move_abs(target_xy[0], target_xy[1], env)
                if self._aborted(abort_event):
                    return {"status": "aborted_by_user"}
                self._click_btn("0xC0", env)
            if self._aborted(abort_event):
                return {"status": "aborted_by_user"}
            self._exec(translate_wtype_chord(key), env)
            return {"status": "ok"}

        raise InputExecutionError("invalid_args", f"unknown action {action!r}")

    def annotate_wayscriber(
        self,
        shape: str,
        *,
        from_xy: tuple[int, int] | None = None,
        to_xy: tuple[int, int] | None = None,
        text: str | None = None,
        abort_event: threading.Event | None = None,
    ) -> dict[str, Any]:
        """Drive wayscriber light-passthrough overlay with grounded coordinates."""
        env = ydotool_env()
        if self._aborted(abort_event):
            return {"status": "aborted_by_user"}
        if shape == "hide":
            self._exec(["wayscriber", "--light-draw-off"], env)
            if self._is_overlay_active is None or self._is_overlay_active():
                self._exec(["wayscriber", "--daemon-toggle"], env)
            return {"status": "ok", "shape": "hide"}

        self._exec(["wayscriber", "--light-draw-on"], env)
        time.sleep(0.08)
        mod_codes: list[int] = []
        button_held = False
        try:
            if shape == "clear":
                self._exec(["wtype", "-k", "e"], env)
                return {"status": "ok", "shape": "clear"}

            if shape == "text":
                if from_xy is None or not text:
                    raise InputExecutionError("invalid_args", "annotate text requires target coordinates and --text")
                self._exec(["wtype", "-k", "t"], env)
                time.sleep(0.04)
                self._move_abs(from_xy[0], from_xy[1], env)
                time.sleep(0.015)
                self._click_btn("0xC0", env)
                time.sleep(0.04)
                self._exec(["wtype", "--", text], env)
                self._exec(["wtype", "-k", "Return"], env)
                return {"status": "ok", "shape": "text"}

            drag_mods = {"box": [29], "circle": [15], "line": [42], "arrow": [29, 42]}
            if shape not in drag_mods or from_xy is None or to_xy is None:
                raise InputExecutionError("invalid_args", f"unsupported or incomplete annotate shape {shape!r}")
            mod_codes = drag_mods[shape]
            self._mark_synthetic([272, *mod_codes], 1.5)
            self._exec(["ydotool", "key", *[f"{c}:1" for c in mod_codes]], env)
            time.sleep(0.02)
            self._move_abs(from_xy[0], from_xy[1], env)
            time.sleep(0.015)
            self._click_btn("0x40", env, ttl_sec=1.2)
            button_held = True
            for step in range(1, 7):
                if self._aborted(abort_event):
                    return {"status": "aborted_by_user"}
                nx = round(from_xy[0] + (to_xy[0] - from_xy[0]) * (step / 6))
                ny = round(from_xy[1] + (to_xy[1] - from_xy[1]) * (step / 6))
                self._move_abs(nx, ny, env)
                time.sleep(0.01)
            self._click_btn("0x80", env)
            button_held = False
            return {"status": "ok", "shape": shape}
        finally:
            if button_held:
                try:
                    self._click_btn("0x80", env)
                except InputExecutionError:
                    pass
            if mod_codes:
                try:
                    self._mark_synthetic(mod_codes, 0.45)
                    self._exec(["ydotool", "key", *[f"{c}:0" for c in reversed(mod_codes)]], env)
                except InputExecutionError:
                    pass
            try:
                self._exec(["wayscriber", "--light-draw-off"], env)
            except InputExecutionError:
                pass
