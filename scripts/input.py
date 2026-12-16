"""Wayland/uinput pointer and keyboard input with evdev mapping and ydotool held-state recovery."""

from __future__ import annotations

import fcntl
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import threading
from typing import Optional

from _console import console
import hyprland


def _lock_dir() -> Path:
    xdg_runtime = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    if not Path(xdg_runtime).exists():
        xdg_runtime = f"/tmp/linux-automation-{os.getuid()}"
    d = Path(xdg_runtime) / "linux-automation" / "locks"
    d.mkdir(parents=True, exist_ok=True)
    os.chmod(d.parent, 0o700)
    os.chmod(d, 0o700)
    return d


_WTYPE_MODS = {
    "ctrl": "ctrl",
    "control": "ctrl",
    "shift": "shift",
    "alt": "alt",
    "super": "logo",
    "meta": "logo",
    "win": "logo",
    "logo": "logo",
    "cmd": "logo",
    "altgr": "altgr",
}

_HYPR_MODS = {
    "ctrl": "CTRL",
    "control": "CTRL",
    "shift": "SHIFT",
    "alt": "ALT",
    "super": "SUPER",
    "meta": "SUPER",
    "win": "SUPER",
    "logo": "SUPER",
    "cmd": "SUPER",
}

_KEY_ALIASES = {
    "enter": "Return",
    "return": "Return",
    "esc": "Escape",
    "escape": "Escape",
    "tab": "Tab",
    "space": "space",
    "backspace": "BackSpace",
    "delete": "Delete",
    "del": "Delete",
    "insert": "Insert",
    "ins": "Insert",
    "home": "Home",
    "end": "End",
    "pgup": "Page_Up",
    "pageup": "Page_Up",
    "pgdn": "Page_Down",
    "pagedown": "Page_Down",
    "up": "Up",
    "down": "Down",
    "left": "Left",
    "right": "Right",
    "capslock": "Caps_Lock",
}

# Verified against /usr/include/linux/input-event-codes.h on Arch Linux.
_EVDEV_KEYCODES: dict[str, int] = {
    "ctrl": 29,
    "rctrl": 97,
    "shift": 42,
    "rshift": 54,
    "alt": 56,
    "altgr": 100,
    "logo": 125,
    "rmeta": 126,
    "Escape": 1,
    "1": 2,
    "2": 3,
    "3": 4,
    "4": 5,
    "5": 6,
    "6": 7,
    "7": 8,
    "8": 9,
    "9": 10,
    "0": 11,
    "minus": 12,
    "-": 12,
    "equal": 13,
    "=": 13,
    "BackSpace": 14,
    "Tab": 15,
    "q": 16,
    "w": 17,
    "e": 18,
    "r": 19,
    "t": 20,
    "y": 21,
    "u": 22,
    "i": 23,
    "o": 24,
    "p": 25,
    "bracketleft": 26,
    "[": 26,
    "bracketright": 27,
    "]": 27,
    "Return": 28,
    "a": 30,
    "s": 31,
    "d": 32,
    "f": 33,
    "g": 34,
    "h": 35,
    "j": 36,
    "k": 37,
    "l": 38,
    "semicolon": 39,
    ";": 39,
    "apostrophe": 40,
    "'": 40,
    "grave": 41,
    "`": 41,
    "backslash": 43,
    "\\": 43,
    "z": 44,
    "x": 45,
    "c": 46,
    "v": 47,
    "b": 48,
    "n": 49,
    "m": 50,
    "comma": 51,
    ",": 51,
    "period": 52,
    ".": 52,
    "slash": 53,
    "/": 53,
    "space": 57,
    "Caps_Lock": 58,
    "F1": 59,
    "F2": 60,
    "F3": 61,
    "F4": 62,
    "F5": 63,
    "F6": 64,
    "F7": 65,
    "F8": 66,
    "F9": 67,
    "F10": 68,
    "F11": 87,
    "F12": 88,
    "Home": 102,
    "Up": 103,
    "Page_Up": 104,
    "Left": 105,
    "Right": 106,
    "End": 107,
    "Down": 108,
    "Page_Down": 109,
    "Insert": 110,
    "Delete": 111,
}

_HELD_LOCK = threading.Lock()
_HELD_YDOTOOL_KEYS: set[int] = set()
_HELD_YDOTOOL_BUTTONS: set[int] = set()


class MutexLock:
    def __init__(self, name: str):
        self.lock_file = _lock_dir() / f"{name}.lock"
        self.fd = None

    def acquire(self):
        self.fd = open(self.lock_file, "w")
        os.chmod(self.lock_file, 0o600)
        try:
            fcntl.flock(self.fd, fcntl.LOCK_EX)
        except IOError:
            console.print(f"Failed to acquire lock for {self.lock_file}")
            sys.exit(1)

    def release(self):
        if self.fd:
            fcntl.flock(self.fd, fcntl.LOCK_UN)
            self.fd.close()
            self.fd = None


def held_state_snapshot() -> dict[str, list[int]]:
    """Inspect active pressed ``ydotool`` keys/buttons (for tests and diagnostics)."""
    with _HELD_LOCK:
        return {
            "keys": sorted(_HELD_YDOTOOL_KEYS),
            "buttons": sorted(_HELD_YDOTOOL_BUTTONS),
        }


def release_all_held(runner=None) -> dict[str, int]:
    """
    Emit explicit key-up / mouse-up release events for any tracked held ``ydotool`` state.
    ``wtype`` executes single atomic invocations and never requires held tracking.
    """
    exec_run = runner or subprocess.run
    with _HELD_LOCK:
        keys = sorted(_HELD_YDOTOOL_KEYS)
        buttons = sorted(_HELD_YDOTOOL_BUTTONS)
        _HELD_YDOTOOL_KEYS.clear()
        _HELD_YDOTOOL_BUTTONS.clear()

    released_keys = 0
    released_buttons = 0
    if keys:
        seq = [f"{code}:0" for code in reversed(keys)]
        try:
            exec_run(["ydotool", "key", *seq], capture_output=True, text=True, check=False)
            released_keys = len(keys)
        except Exception as e:
            console.print(f"release_all_held key release failed: {e}")

    for btn in buttons:
        try:
            up_code = f"0x{0x80000 | btn:x}"
            exec_run(["ydotool", "click", up_code], capture_output=True, text=True, check=False)
            released_buttons += 1
        except Exception as e:
            console.print(f"release_all_held button release failed: {e}")

    return {"released_keys": released_keys, "released_buttons": released_buttons}


def run_ydotool(cmd_args: list[str], *, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(["ydotool", *cmd_args], capture_output=True, text=True, check=check)


def move_pointer(x: int, y: int) -> None:
    """Move cursor in global logical coordinates (preserves ``x=0`` / ``y=0``)."""
    if shutil.which("hyprctl") and os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
        res = subprocess.run(["hyprctl", "dispatch", "movecursor", str(int(x)), str(int(y))], capture_output=True, text=True)
        if res.returncode == 0:
            return
    run_ydotool(["mousemove", "-a", "--", str(int(x)), str(int(y))])


def parse_hotkey(combo: str) -> tuple[list[str], str | None]:
    """Parse ``'ctrl+shift+t'`` or ``'ctrl shift t'`` into ``(['ctrl', 'shift'], 't')``."""
    raw_parts = [p.strip() for p in re.split(r"[+\s]+", combo.strip()) if p.strip()]
    if not raw_parts:
        raise ValueError("empty key combo")
    mods: list[str] = []
    key: str | None = None
    for i, part in enumerate(raw_parts):
        low = part.lower()
        is_last = i == len(raw_parts) - 1
        if low in _WTYPE_MODS:
            mods.append(_WTYPE_MODS[low])
            if is_last:
                key = None
        elif not is_last:
            raise ValueError(f"unknown modifier {part!r} in {combo!r}")
        elif low in _KEY_ALIASES:
            key = _KEY_ALIASES[low]
        elif len(part) == 1:
            key = part
        elif low.startswith("f") and low[1:].isdigit():
            key = part.upper()
        else:
            key = part
    return mods, key


def combo_to_wtype_args(combo: str) -> list[str]:
    mods, key = parse_hotkey(combo)
    args: list[str] = []
    for mod in mods:
        args.extend(["-M", mod])
    if key:
        args.extend(["-k", key])
    for mod in reversed(mods):
        args.extend(["-m", mod])
    return args


def lookup_evdev_code(token: str) -> Optional[int]:
    """Resolve modifier or key name into Linux evdev keycode."""
    if token in _EVDEV_KEYCODES:
        return _EVDEV_KEYCODES[token]
    low = token.lower()
    if low in _EVDEV_KEYCODES:
        return _EVDEV_KEYCODES[low]
    return _EVDEV_KEYCODES.get(token.upper())


def type_text(text: str) -> str:
    """Type text via ``wtype`` on Wayland when available, else ``ydotool``."""
    if shutil.which("wtype") and os.environ.get("WAYLAND_DISPLAY"):
        res = subprocess.run(["wtype", "--", text], capture_output=True, text=True)
        if res.returncode == 0:
            return "wtype"
    run_ydotool(["type", "--", text])
    return "ydotool"


def hotkey(keys: str, window_address: str | None = None) -> str:
    """Press key combo cleanly via Hyprland ``sendshortcut``, ``wtype``, or ``ydotool``."""
    mods, key = parse_hotkey(keys)
    if window_address and shutil.which("hyprctl") and os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
        hypr_mods = " ".join(_HYPR_MODS.get(m, m.upper()) for m in mods)
        if hyprland.send_shortcut(hypr_mods, key or "", window_address=window_address):
            return "sendshortcut"

    if shutil.which("wtype") and os.environ.get("WAYLAND_DISPLAY"):
        args = combo_to_wtype_args(keys)
        res = subprocess.run(["wtype", *args], capture_output=True, text=True)
        if res.returncode == 0:
            return "wtype"

    mod_codes: list[int] = []
    for m in mods:
        c = lookup_evdev_code(m)
        if c is None:
            raise ValueError(f"unsupported evdev modifier {m!r}")
        mod_codes.append(c)

    key_code: Optional[int] = None
    if key:
        key_code = lookup_evdev_code(key)
        if key_code is None:
            raise ValueError(f"unsupported evdev key {key!r}")

    with _HELD_LOCK:
        _HELD_YDOTOOL_KEYS.update(mod_codes)
        if key_code is not None:
            _HELD_YDOTOOL_KEYS.add(key_code)

    try:
        seq = [f"{c}:1" for c in mod_codes]
        if key_code is not None:
            seq.extend([f"{key_code}:1", f"{key_code}:0"])
        seq.extend(f"{c}:0" for c in reversed(mod_codes))
        run_ydotool(["key", *seq])
    except Exception:
        release_all_held()
        raise
    else:
        with _HELD_LOCK:
            for c in mod_codes:
                _HELD_YDOTOOL_KEYS.discard(c)
            if key_code is not None:
                _HELD_YDOTOOL_KEYS.discard(key_code)
    return "ydotool"


def mouse_action(
    action: str,
    x: Optional[int] = None,
    y: Optional[int] = None,
    *,
    to_x: Optional[int] = None,
    to_y: Optional[int] = None,
    dx: int = 0,
    dy: int = 0,
) -> dict:
    """Execute physical pointer action preserving exact ``0`` coordinates via ``is not None``."""
    lock = MutexLock("input")
    lock.acquire()
    try:
        if action == "move":
            if x is None or y is None:
                raise ValueError("move requires x and y coordinates")
            move_pointer(x, y)
            return {"action": "move", "x": x, "y": y}

        if action in ("click", "rightclick", "doubleclick"):
            if x is not None and y is not None:
                move_pointer(x, y)
            btn = "0x111" if action == "rightclick" else "0x110"
            run_ydotool(["click", btn])
            if action == "doubleclick":
                run_ydotool(["click", btn])
            return {"action": action, "x": x, "y": y}

        if action == "drag":
            if x is None or y is None or to_x is None or to_y is None:
                raise ValueError("drag requires x, y, --to-x, and --to-y")
            btn = 0x110
            move_pointer(x, y)
            with _HELD_LOCK:
                _HELD_YDOTOOL_BUTTONS.add(btn)
            try:
                run_ydotool(["click", f"0x{0x40000 | btn:x}"])
                move_pointer(to_x, to_y)
                run_ydotool(["click", f"0x{0x80000 | btn:x}"])
            except Exception:
                release_all_held()
                raise
            else:
                with _HELD_LOCK:
                    _HELD_YDOTOOL_BUTTONS.discard(btn)
            return {"action": "drag", "x": x, "y": y, "to_x": to_x, "to_y": to_y}

        if action == "scroll":
            if x is not None and y is not None:
                move_pointer(x, y)
            if dy:
                run_ydotool(["mousemove", "-w", "--", "0", str(int(dy))])
            if dx:
                run_ydotool(["mousemove", "-w", "--", str(int(dx)), "0"])
            return {"action": "scroll", "x": x, "y": y, "dx": dx, "dy": dy}

        raise ValueError(f"unknown mouse action {action!r}")
    finally:
        lock.release()
