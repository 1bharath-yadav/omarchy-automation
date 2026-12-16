"""Hyprland IPC event buffer (.socket2.sock) and fast command socket (.socket.sock) helpers."""

from __future__ import annotations

from collections import deque
import json
import os
from pathlib import Path
import socket
import threading
import time
from typing import Any, Callable, Optional

from _console import console
import hyprland

EPOCH_EVENTS = frozenset({
    "activewindowv2",
    "openwindow",
    "closewindow",
    "movewindow",
    "movewindowv2",
    "workspacev2",
    "focusedmon",
    "focusedmonv2",
    "fullscreen",
})

IGNORED_EPOCH_CLASSES = frozenset({
    "omarchy-passist-computer-overlay",
    "passist",
})


def _runtime_hypr_dir() -> Optional[Path]:
    xdg_runtime = os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    root = Path(xdg_runtime) / "hypr"
    return root if root.is_dir() else None


def resolve_hyprland_signature() -> Optional[str]:
    """Return active ``HYPRLAND_INSTANCE_SIGNATURE`` or rediscover newest socket dir."""
    his = os.environ.get("HYPRLAND_INSTANCE_SIGNATURE")
    xdg_runtime = os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    if his and Path(f"{xdg_runtime}/hypr/{his}/.socket2.sock").exists():
        return his
    root = _runtime_hypr_dir()
    if root is None:
        return None
    candidates = sorted(
        (d for d in root.iterdir() if (d / ".socket2.sock").exists()),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    if candidates:
        sig = candidates[0].name
        os.environ["HYPRLAND_INSTANCE_SIGNATURE"] = sig
        return sig
    return None


def get_event_socket_path() -> Optional[str]:
    """Return Hyprland ``.socket2.sock`` path if available."""
    sig = resolve_hyprland_signature()
    if not sig:
        return None
    xdg_runtime = os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    sock_path = f"{xdg_runtime}/hypr/{sig}/.socket2.sock"
    return sock_path if os.path.exists(sock_path) else None


def get_command_socket_path() -> Optional[str]:
    """Return Hyprland ``.socket.sock`` path if available."""
    sig = resolve_hyprland_signature()
    if not sig:
        return None
    xdg_runtime = os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    sock_path = f"{xdg_runtime}/hypr/{sig}/.socket.sock"
    return sock_path if os.path.exists(sock_path) else None


def send_command_socket(wire: str, timeout: float = 0.5) -> Optional[str]:
    """Send a raw command or ``[[BATCH]]`` payload directly to Hyprland ``.socket.sock``."""
    sock_path = get_command_socket_path()
    if not sock_path:
        return None
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(timeout)
            sock.connect(sock_path)
            sock.sendall(wire.encode("utf-8"))
            chunks: list[bytes] = []
            while True:
                data = sock.recv(65536)
                if not data:
                    break
                chunks.append(data)
        return b"".join(chunks).decode("utf-8", errors="replace").strip()
    except Exception:
        return None


def query_socket_json(cmd: str, timeout: float = 0.5) -> Any:
    """Query Hyprland ``.socket.sock`` directly (e.g. ``j/cursorpos`` or ``j/activewindow``)."""
    wire = cmd if cmd.startswith("j/") else f"j/{cmd}"
    raw = send_command_socket(wire, timeout=timeout)
    if raw is not None:
        try:
            return json.loads(raw) if raw else None
        except json.JSONDecodeError:
            pass
    return hyprland.get_json(wire[2:])


def query_cursorpos() -> Optional[tuple[int, int]]:
    """Return current global logical cursor coordinates ``(x, y)``."""
    data = query_socket_json("j/cursorpos")
    if isinstance(data, dict) and data.get("x") is not None and data.get("y") is not None:
        return int(data["x"]), int(data["y"])
    return None


def is_epoch_relevant(event_name: str, event_data: str) -> bool:
    """Filter out ``windowtitle`` spam and overlay windows from window-epoch bumps."""
    if event_name not in EPOCH_EVENTS:
        return False
    low = (event_data or "").lower()
    if any(ignored in low for ignored in IGNORED_EPOCH_CLASSES):
        return False
    return True


def normalize_addr(addr: str | None) -> str:
    """Normalize Hyprland window hex address to lowercase ``0x...`` without double prefix."""
    if not addr:
        return ""
    s = addr.strip().lower()
    if s.startswith("address:"):
        s = s[len("address:"):]
    while s.startswith("0x0x"):
        s = "0x" + s[4:]
    if s and not s.startswith("0x"):
        s = f"0x{s}"
    return s


class HyprlandEventListener:
    """Thread-safe `.socket2.sock` reader keeping a bounded 256-event ring buffer."""

    def __init__(self, max_events: int = 256):
        self.sock_path = get_event_socket_path()
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._ring: deque[dict[str, Any]] = deque(maxlen=max_events)
        self._seq = 0
        self.callbacks: list[Callable[[str, str, int], None]] = []

    def add_callback(self, callback: Callable[..., None]) -> None:
        self.callbacks.append(callback)

    def current_seq(self) -> int:
        with self._lock:
            return self._seq

    def recent_events(self, since_seq: int = 0) -> list[dict[str, Any]]:
        with self._lock:
            return [ev for ev in self._ring if ev["seq"] > since_seq]

    def wait_buffered(
        self, event_name: str, match: str | None = None, timeout: float = 10.0, since_seq: int = 0
    ) -> Optional[dict[str, Any]]:
        deadline = time.monotonic() + timeout
        needle = match.lower() if match else None
        with self._cond:
            while True:
                for ev in self._ring:
                    if ev["seq"] <= since_seq:
                        continue
                    if ev["event"] == event_name and (needle is None or needle in ev["data"].lower()):
                        return dict(ev)
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                self._cond.wait(timeout=min(remaining, 0.25))

    def start(self) -> bool:
        self.sock_path = get_event_socket_path()
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._listen_loop, daemon=True)
        self._thread.start()
        return self.sock_path is not None

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2.0)

    def _record_event(self, event_name: str, event_data: str) -> int:
        with self._cond:
            self._seq += 1
            seq = self._seq
            self._ring.append({
                "seq": seq,
                "ts": time.time(),
                "event": event_name,
                "data": event_data,
            })
            self._cond.notify_all()
        for cb in list(self.callbacks):
            try:
                try:
                    cb(event_name, event_data, seq)
                except TypeError:
                    cb(event_name, event_data)
            except Exception as e:
                console.print(f"Error in event callback: {e}")
        return seq

    def _listen_loop(self) -> None:
        while not self._stop_event.is_set():
            sock_path = get_event_socket_path()
            self.sock_path = sock_path
            if not sock_path:
                time.sleep(0.5)
                continue
            try:
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                    s.connect(sock_path)
                    s.settimeout(0.5)
                    buffer = ""
                    while not self._stop_event.is_set():
                        try:
                            data = s.recv(4096)
                            if not data:
                                break
                            buffer += data.decode("utf-8", errors="replace")
                            while "\n" in buffer:
                                line, buffer = buffer.split("\n", 1)
                                line = line.strip()
                                if not line or ">>" not in line:
                                    continue
                                event_name, event_data = line.split(">>", 1)
                                self._record_event(event_name, event_data)
                        except socket.timeout:
                            continue
            except Exception as e:
                if not self._stop_event.is_set():
                    console.print(f"Event listener reconnect: {e}")
                    time.sleep(0.3)


def wait_for_event(
    event_name: str,
    match: str | None = None,
    timeout: float = 10.0,
) -> dict | None:
    """Wait on ``.socket2.sock`` until ``event_name`` fires (optionally matching ``match``)."""
    sock_path = get_event_socket_path()
    if not sock_path:
        return None
    deadline = time.monotonic() + timeout
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.connect(sock_path)
        buffer = ""
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            s.settimeout(min(remaining, 0.5))
            try:
                chunk = s.recv(4096)
                if not chunk:
                    return None
                buffer += chunk.decode("utf-8", errors="replace")
                while "\n" in buffer:
                    line, buffer = buffer.split("\n", 1)
                    line = line.strip()
                    if ">>" not in line:
                        continue
                    ev, payload = line.split(">>", 1)
                    if ev == event_name and (match is None or match.lower() in payload.lower()):
                        return {"event": ev, "data": payload}
            except socket.timeout:
                continue


def auto_route_window_rule(class_substring: str, target_workspace: str, duration: float = 10.0):
    listener = HyprlandEventListener()
    routed = []

    def _on_event(event_name: str, event_data: str, _seq: int = 0):
        if event_name == "openwindow":
            parts = event_data.split(",")
            if len(parts) >= 3:
                addr, _ws, win_class = parts[0], parts[1], parts[2]
                if class_substring.lower() in win_class.lower():
                    hyprland.dispatch_lua(
                        f'hl.dsp.window.move({{ window = "address:0x{addr}", workspace = "{target_workspace}" }})'
                    )
                    routed.append(addr)

    listener.add_callback(_on_event)
    if listener.start():
        time.sleep(duration)
        listener.stop()
    return routed
