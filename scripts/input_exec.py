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
    ) -> None:
        self._run_cmd = run_cmd or self._default_run
        self._on_cursor_move = on_cursor_move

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
        self._exec(["ydotool", "mousemove", "--absolute", "--", str(x), str(y)], env)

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
            cmd = ["ydotool", "click", "0xC0"] if action == "click" else ["ydotool", "click", "-r", "2", "0xC0"]
            self._exec(cmd, env)
            return {"status": "ok"}

        if action == "drag":
            if from_xy is None or to_xy is None:
                raise InputExecutionError("invalid_args", "drag requires from_xy and to_xy")
            self._move_abs(from_xy[0], from_xy[1], env)
            if self._aborted(abort_event):
                return {"status": "aborted_by_user"}
            button_held = False
            try:
                self._exec(["ydotool", "click", "0x40"], env)
                button_held = True
                segments = 8
                for step in range(1, segments + 1):
                    if self._aborted(abort_event):
                        return {"status": "aborted_by_user"}
                    nx = round(from_xy[0] + (to_xy[0] - from_xy[0]) * (step / segments))
                    ny = round(from_xy[1] + (to_xy[1] - from_xy[1]) * (step / segments))
                    self._move_abs(nx, ny, env)
                    time.sleep(0.01)
                self._exec(["ydotool", "click", "0x80"], env)
                button_held = False
                return {"status": "ok"}
            finally:
                if button_held:
                    try:
                        self._exec(["ydotool", "click", "0x80"], env)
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
                self._exec(["ydotool", "click", "0xC0"], env)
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
                self._exec(["ydotool", "click", "0xC0"], env)
            if self._aborted(abort_event):
                return {"status": "aborted_by_user"}
            self._exec(translate_wtype_chord(key), env)
            return {"status": "ok"}

        raise InputExecutionError("invalid_args", f"unknown action {action!r}")
