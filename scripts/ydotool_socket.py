"""Persistent pure-stdlib AF_UNIX SOCK_DGRAM client for ydotoold 1.0.4 (zero fork/exec overhead)."""

from __future__ import annotations

import os
import socket
import struct
import threading
import time
import warnings
from pathlib import Path

EV_SYN = 0x00
EV_KEY = 0x01
EV_REL = 0x02

SYN_REPORT = 0x00
REL_X = 0x00
REL_Y = 0x01
BTN_LEFT = 0x110  # 272
BTN_RIGHT = 0x111  # 273
BTN_MIDDLE = 0x112  # 274

_INPUT_EVENT_FMT = "qqHHi"  # Linux x86_64/arm64 struct input_event (24 bytes)
_BTN_HEX_MAP: dict[str, int] = {
    "0x00": BTN_LEFT,
    "0x01": BTN_RIGHT,
    "0x02": BTN_MIDDLE,
}


def default_ydotool_socket() -> Path:
    override = os.environ.get("YDOTOOL_SOCKET")
    if override:
        return Path(override)
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    if runtime:
        return Path(runtime) / ".ydotool_socket"
    return Path("/tmp/.ydotool_socket")


def pack_input_event(ev_type: int, ev_code: int, ev_value: int) -> bytes:
    """Pack a single 24-byte Linux `struct input_event` with zeroed timestamp for ydotoold."""
    return struct.pack(_INPUT_EVENT_FMT, 0, 0, int(ev_type), int(ev_code), int(ev_value))


class YdotooldClient:
    """Thread-safe persistent datagram socket client matching ydotoold 1.0.4 recv() loop."""

    def __init__(self, socket_path: Path | None = None) -> None:
        self.socket_path = Path(socket_path) if socket_path is not None else default_ydotool_socket()
        self._sock: socket.socket | None = None
        self._lock = threading.Lock()
        self._last_xy: tuple[int, int] | None = None
        self._warned_hypr_move_abs = False

    def available(self) -> bool:
        return self.socket_path.exists()

    def _ensure_socket(self) -> socket.socket:
        if self._sock is None:
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
            sock.setblocking(False)
            sock.connect(str(self.socket_path))
            self._sock = sock
        return self._sock

    def _send_raw(self, events: list[tuple[int, int, int]]) -> None:
        with self._lock:
            sock = self._ensure_socket()
            try:
                for ev_type, ev_code, ev_val in events:
                    sock.send(pack_input_event(ev_type, ev_code, ev_val))
            except OSError:
                self._close_unlocked()
                raise

    def _close_unlocked(self) -> None:
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None
        self._last_xy = None

    def close(self) -> None:
        with self._lock:
            self._close_unlocked()

    def move_rel(self, dx: int, dy: int) -> None:
        """Emit relative pointer motion (EV_REL) followed by SYN_REPORT."""
        if dx == 0 and dy == 0:
            return
        self._send_raw([
            (EV_REL, REL_X, int(dx)),
            (EV_REL, REL_Y, int(dy)),
            (EV_SYN, SYN_REPORT, 0),
        ])

    def move_abs(self, x: int, y: int, *, allow_uncalibrated: bool = False) -> None:
        """Uncalibrated EV_REL fallback; prefer HyprlandCompositor.move_cursor for exact 1:1 pixels."""
        if not allow_uncalibrated and not self._warned_hypr_move_abs and os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
            self._warned_hypr_move_abs = True
            warnings.warn(
                "YdotooldClient.move_abs uses relative EV_REL deltas affected by Hyprland pointer acceleration; "
                "use HyprlandCompositor.move_cursor(x, y) for exact 1:1 logical positioning.",
                RuntimeWarning,
                stacklevel=2,
            )
        tx, ty = int(x), int(y)
        if self._last_xy is None:
            # Mirror ydotool's EV_REL corner-reset convention without needing EV_ABS setup.
            self._send_raw([
                (EV_REL, REL_X, -100000),
                (EV_REL, REL_Y, -100000),
                (EV_SYN, SYN_REPORT, 0),
                (EV_REL, REL_X, tx),
                (EV_REL, REL_Y, ty),
                (EV_SYN, SYN_REPORT, 0),
            ])
        else:
            dx = tx - self._last_xy[0]
            dy = ty - self._last_xy[1]
            if dx != 0 or dy != 0:
                self.move_rel(dx, dy)
        self._last_xy = (tx, ty)

    def reset_cursor_cache(self) -> None:
        with self._lock:
            self._last_xy = None

    def mouse_down(self, code: int = BTN_LEFT) -> None:
        self._send_raw([(EV_KEY, code, 1), (EV_SYN, SYN_REPORT, 0)])

    def mouse_up(self, code: int = BTN_LEFT) -> None:
        self._send_raw([(EV_KEY, code, 0), (EV_SYN, SYN_REPORT, 0)])

    def click_hex(self, code_hex: str) -> bool:
        """Handle ydotool button hex codes (0x40 down, 0x80 up, 0xC0 click on BTN_LEFT)."""
        val = int(code_hex, 16)
        btn = _BTN_HEX_MAP.get(f"0x{val & 0x0F:02x}", BTN_LEFT)
        do_down = bool(val & 0x40)
        do_up = bool(val & 0x80)
        if not do_down and not do_up:
            return False
        if do_down:
            self.mouse_down(btn)
        if do_down and do_up:
            time.sleep(0.012)
        if do_up:
            self.mouse_up(btn)
        return True

    def key_chord(self, codes: list[int], *, hold_s: float = 0.012) -> None:
        """Press key codes in order, pause briefly, and release in reverse order."""
        if not codes:
            return
        down = [(EV_KEY, int(c), 1) for c in codes] + [(EV_SYN, SYN_REPORT, 0)]
        self._send_raw(down)
        if hold_s > 0:
            time.sleep(hold_s)
        up = [(EV_KEY, int(c), 0) for c in reversed(codes)] + [(EV_SYN, SYN_REPORT, 0)]
        self._send_raw(up)
