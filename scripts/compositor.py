"""Internal Hyprland IPC, monitor scale mapping, and grim window capture."""

from __future__ import annotations

import json
import os
import socket
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from PIL import Image


class CompositorError(RuntimeError):
    """Raised when Hyprland IPC or grim capture fails."""


def parse_ppm_rgb(raw: bytes) -> Any:
    """Decode binary PPM (P6) bytes into a uint8 (H, W, 3) NumPy array without zlib cost."""
    import numpy as np

    if not raw.startswith(b"P6"):
        raise CompositorError("invalid PPM header from grim")
    pos = 0
    tokens: list[bytes] = []
    n = len(raw)
    while len(tokens) < 4 and pos < n:
        while pos < n and raw[pos] in (9, 10, 13, 32):
            pos += 1
        if pos < n and raw[pos] == 35:  # '#' comment
            while pos < n and raw[pos] != 10:
                pos += 1
            continue
        start = pos
        while pos < n and raw[pos] not in (9, 10, 13, 32, 35):
            pos += 1
        if pos > start:
            tokens.append(raw[start:pos])
    if len(tokens) < 4 or tokens[0] != b"P6" or pos >= n:
        raise CompositorError("incomplete PPM header from grim")
    pos += 1  # single whitespace byte after maxval
    w, h = int(tokens[1]), int(tokens[2])
    expected = h * w * 3
    if len(raw) - pos < expected:
        raise CompositorError(f"truncated PPM payload: got {len(raw) - pos} < {expected}")
    return np.frombuffer(raw, dtype=np.uint8, count=expected, offset=pos).reshape((h, w, 3)).copy()


@dataclass(frozen=True)
class MonitorInfo:
    name: str
    x: int
    y: int
    width: int
    height: int
    scale: float
    focused: bool


@dataclass(frozen=True)
class WindowInfo:
    address: str
    app: str
    title: str
    workspace: str
    focused: bool
    x: int
    y: int
    w: int
    h: int
    scale: float = 1.0
    floating: bool = False
    pinned: bool = False
    hidden: bool = False
    monitor_x: int = 0
    monitor_y: int = 0
    monitor_w: int = 0
    monitor_h: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "address": self.address,
            "app": self.app,
            "title": self.title,
            "workspace": self.workspace,
            "focused": self.focused,
            "x": self.x,
            "y": self.y,
            "w": self.w,
            "h": self.h,
            "scale": self.scale,
        }


def hypr_socket_path() -> Path:
    runtime = os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    sig = os.environ.get("HYPRLAND_INSTANCE_SIGNATURE", "")
    if not sig:
        hypr_dir = Path(runtime) / "hypr"
        if hypr_dir.is_dir():
            candidates = sorted(hypr_dir.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True)
            for cand in candidates:
                sock = cand / ".socket.sock"
                if sock.exists():
                    return sock
        raise CompositorError("HYPRLAND_INSTANCE_SIGNATURE is not set and no socket was found")
    return Path(runtime) / "hypr" / sig / ".socket.sock"


def query_hypr_json(command: str, sock_path: Path | None = None, timeout: float = 2.0) -> Any:
    """Send a single `j/<cmd>` IPC request to Hyprland's UNIX socket."""
    target = sock_path or hypr_socket_path()
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(timeout)
            client.connect(str(target))
            client.sendall(command.encode("utf-8"))
            chunks: list[bytes] = []
            while True:
                data = client.recv(65536)
                if not data:
                    break
                chunks.append(data)
    except OSError as exc:
        raise CompositorError(f"Hyprland socket error for {command}: {exc}") from exc

    raw = b"".join(chunks).decode("utf-8", errors="replace").strip()
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        raise CompositorError(f"invalid JSON from Hyprland for {command}") from exc


def send_hypr_dispatch(command: str, sock_path: Path | None = None, timeout: float = 2.0) -> str:
    """Send a `dispatch ...` command directly to Hyprland's UNIX socket."""
    target = sock_path or hypr_socket_path()
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(timeout)
            client.connect(str(target))
            client.sendall(f"dispatch {command}".encode())
            return client.recv(4096).decode("utf-8", errors="replace").strip()
    except OSError as exc:
        raise CompositorError(f"Hyprland dispatch error for {command}: {exc}") from exc


def parse_monitors(raw_monitors: list[dict[str, Any]]) -> list[MonitorInfo]:
    monitors: list[MonitorInfo] = []
    for item in raw_monitors:
        if item.get("disabled"):
            continue
        monitors.append(
            MonitorInfo(
                name=str(item.get("name", "")),
                x=int(item.get("x", 0)),
                y=int(item.get("y", 0)),
                width=int(item.get("width", 0)),
                height=int(item.get("height", 0)),
                scale=float(item.get("scale", 1.0) or 1.0),
                focused=bool(item.get("focused", False)),
            )
        )
    return monitors


def _monitor_for_rect(x: int, y: int, w: int, h: int, monitors: list[MonitorInfo]) -> MonitorInfo | None:
    if not monitors:
        return None
    cx = x + w / 2.0
    cy = y + h / 2.0
    for mon in monitors:
        lw = mon.width / max(0.1, mon.scale)
        lh = mon.height / max(0.1, mon.scale)
        if mon.x <= cx <= mon.x + lw and mon.y <= cy <= mon.y + lh:
            return mon
    return next((m for m in monitors if m.focused), monitors[0])


def parse_windows(
    raw_clients: list[dict[str, Any]],
    monitors: list[MonitorInfo],
    active_addr: str = "",
) -> list[WindowInfo]:
    windows: list[WindowInfo] = []
    for item in raw_clients:
        if not item.get("mapped", True) or item.get("hidden", False):
            continue
        at = item.get("at") or [0, 0]
        size = item.get("size") or [0, 0]
        wx, wy = int(at[0]), int(at[1])
        ww, wh = int(size[0]), int(size[1])
        addr = str(item.get("address", ""))
        ws = item.get("workspace") or {}
        ws_name = str(ws.get("name") or ws.get("id") or "")
        mon = _monitor_for_rect(wx, wy, ww, wh, monitors)
        windows.append(
            WindowInfo(
                address=addr,
                app=str(item.get("class") or item.get("initialClass") or ""),
                title=str(item.get("title") or ""),
                workspace=ws_name,
                focused=bool(active_addr and addr == active_addr),
                x=wx,
                y=wy,
                w=ww,
                h=wh,
                scale=mon.scale if mon else 1.0,
                floating=bool(item.get("floating", False)),
                pinned=bool(item.get("pinned", False)),
                hidden=bool(item.get("hidden", False)),
                monitor_x=mon.x if mon else 0,
                monitor_y=mon.y if mon else 0,
                monitor_w=mon.width if mon else 0,
                monitor_h=mon.height if mon else 0,
            )
        )
    return windows


def logical_to_image_px(lx: float, ly: float, win: WindowInfo) -> tuple[int, int]:
    return (round((lx - win.x) * win.scale), round((ly - win.y) * win.scale))


def image_px_to_logical(px: float, py: float, win: WindowInfo, img_size: tuple[int, int] | None = None) -> tuple[int, int]:
    if img_size and img_size[0] > 0 and img_size[1] > 0:
        lx = win.x + (px / img_size[0]) * win.w
        ly = win.y + (py / img_size[1]) * win.h
    else:
        lx = win.x + px / max(0.1, win.scale)
        ly = win.y + py / max(0.1, win.scale)
    return (round(lx), round(ly))


class HyprlandCompositor:
    """Adapter around Hyprland IPC socket and grim capture."""

    def __init__(self, sock_path: Path | None = None) -> None:
        self.sock_path = sock_path

    def monitors(self) -> list[MonitorInfo]:
        return parse_monitors(query_hypr_json("j/monitors", self.sock_path))

    def active_window_address(self) -> str:
        payload = query_hypr_json("j/activewindow", self.sock_path)
        return str(payload.get("address", "")) if isinstance(payload, dict) else ""

    def active_workspace_name(self) -> str:
        payload = query_hypr_json("j/activeworkspace", self.sock_path)
        if not isinstance(payload, dict):
            return ""
        name = str(payload.get("name") or "").strip()
        if name:
            return name
        wid = payload.get("id")
        return str(wid) if wid is not None else ""

    def focus_window(self, address: str) -> bool:
        mons = query_hypr_json("j/monitors", self.sock_path)
        clients = query_hypr_json("j/clients", self.sock_path)
        target_ws = ""
        if isinstance(clients, list):
            for c in clients:
                if str(c.get("address", "")) == address:
                    target_ws = str((c.get("workspace") or {}).get("name") or "")
                    break
        toggled_special = False
        if isinstance(mons, list) and not target_ws.startswith("special:"):
            for mon in mons:
                sp = str((mon.get("specialWorkspace") or {}).get("name") or "")
                if sp.startswith("special:"):
                    sp_name = json.dumps(sp.removeprefix("special:"))
                    reply_sp = send_hypr_dispatch(f"hl.dsp.workspace.toggle_special({sp_name})", self.sock_path)
                    if reply_sp and reply_sp != "ok":
                        raise CompositorError(f"toggle_special failed for {sp!r}: {reply_sp}")
                    toggled_special = True
        target = json.dumps(f"address:{address}")
        reply = send_hypr_dispatch(f"hl.dsp.focus({{window=hl.get_window({target})}})", self.sock_path)
        if reply and reply != "ok":
            raise CompositorError(f"focuswindow failed for {address!r}: {reply}")
        return toggled_special

    @staticmethod
    def _workspace_expr(workspace: str | int) -> str:
        raw = str(workspace).strip()
        if not raw:
            raise CompositorError("workspace must not be empty")
        if raw.lstrip("-").isdigit():
            return str(int(raw))
        return f"hl.get_workspace({json.dumps(raw if ':' in raw else f'name:{raw}')})"

    def switch_workspace(self, workspace: str | int) -> None:
        if str(workspace).strip().lower() in ("current", "active"):
            return
        expr = self._workspace_expr(workspace)
        reply = send_hypr_dispatch(f"hl.dsp.focus({{workspace={expr}}})", self.sock_path)
        if reply and reply != "ok":
            raise CompositorError(f"workspace switch failed for {workspace!r}: {reply}")

    def move_window_workspace(self, workspace: str | int, *, address: str | None = None, follow: bool = False) -> None:
        expr = self._workspace_expr(workspace)
        fields = [f"workspace={expr}", f"follow={'true' if follow else 'false'}"]
        if address:
            fields.append(f"window=hl.get_window({json.dumps(f'address:{address}')})")
        reply = send_hypr_dispatch(f"hl.dsp.window.move({{{', '.join(fields)}}})", self.sock_path)
        if reply and reply != "ok":
            raise CompositorError(f"window move failed for {workspace!r}: {reply}")

    def close_window(self, address: str | None = None) -> None:
        arg = f"window=hl.get_window({json.dumps(f'address:{address}')})" if address else ""
        reply = send_hypr_dispatch(f"hl.dsp.window.close({{{arg}}})", self.sock_path)
        if reply and reply != "ok":
            raise CompositorError(f"window close failed for {address or 'active'!r}: {reply}")

    def has_active_special(self) -> bool:
        mons = query_hypr_json("j/monitors", self.sock_path)
        if not isinstance(mons, list):
            return False
        return any(str((m.get("specialWorkspace") or {}).get("name") or "").startswith("special:") for m in mons if isinstance(m, dict))

    def move_cursor(self, x: int, y: int) -> None:
        reply = send_hypr_dispatch(f"hl.dsp.cursor.move({{x={int(x)}, y={int(y)}}})", self.sock_path)
        if reply and reply != "ok":
            raise CompositorError(f"cursor.move failed for ({x}, {y}): {reply}")

    def has_layer(self, namespace: str) -> bool:
        payload = query_hypr_json("j/layers", self.sock_path)
        if not isinstance(payload, dict):
            return False
        for mon in payload.values():
            levels = mon.get("levels", {}) if isinstance(mon, dict) else {}
            for entries in levels.values():
                if isinstance(entries, list) and any(str(item.get("namespace", "")) == namespace for item in entries if isinstance(item, dict)):
                    return True
        return False

    def list_windows(self) -> list[WindowInfo]:
        mons = self.monitors()
        active = self.active_window_address()
        clients = query_hypr_json("j/clients", self.sock_path)
        return parse_windows(clients, mons, active_addr=active)

    def list_workspace_windows(self, workspace: str | None = None) -> list[WindowInfo]:
        ws = workspace if workspace is not None else self.active_workspace_name()
        all_wins = self.list_windows()
        if not ws:
            return all_wins
        return [w for w in all_wins if w.workspace == ws or w.pinned]

    def list_mapped_layers(self) -> list[str]:
        payload = query_hypr_json("j/layers", self.sock_path)
        if not isinstance(payload, dict):
            return []
        names: list[str] = []
        for mon in payload.values():
            levels = mon.get("levels", {}) if isinstance(mon, dict) else {}
            for entries in levels.values():
                if not isinstance(entries, list):
                    continue
                for item in entries:
                    if isinstance(item, dict) and (ns := str(item.get("namespace", "")).strip()):
                        names.append(ns)
        return names

    def active_monitor_window(self) -> WindowInfo:
        """Return a logical-bounds WindowInfo covering the focused monitor (for empty workspaces/overlays)."""
        mons = self.monitors()
        if not mons:
            raise CompositorError("no active monitors found")
        mon = next((m for m in mons if m.focused), mons[0])
        scale = max(0.1, mon.scale)
        ws = self.active_workspace_name() or ""
        return WindowInfo(
            address="",
            app="desktop",
            title=f"workspace:{ws}" if ws else mon.name,
            workspace=ws,
            focused=False,
            x=mon.x,
            y=mon.y,
            w=round(mon.width / scale),
            h=round(mon.height / scale),
            scale=scale,
            monitor_x=mon.x,
            monitor_y=mon.y,
            monitor_w=mon.width,
            monitor_h=mon.height,
        )

    def resolve_window(self, address: str | None = None) -> WindowInfo:
        windows = self.list_windows()
        if address:
            for win in windows:
                if win.address == address:
                    return win
            raise CompositorError(f"window {address!r} not found")
        for win in windows:
            if win.focused:
                return win
        if windows:
            return windows[0]
        raise CompositorError("no mapped windows found")

    def cursor_pos(self) -> tuple[int, int]:
        payload = query_hypr_json("j/cursorpos", self.sock_path)
        return (int(payload.get("x", 0)), int(payload.get("y", 0)))

    def capture_window_rgb(self, win: WindowInfo) -> Any:
        """Capture window using uncompressed `grim -t ppm` into a NumPy RGB array."""

        if win.w <= 0 or win.h <= 0:
            raise CompositorError(f"window {win.address!r} has non-positive size {win.w}x{win.h}")
        geom = f"{win.x},{win.y} {win.w}x{win.h}"
        proc = subprocess.run(["grim", "-t", "ppm", "-g", geom, "-"], capture_output=True, check=False)
        if proc.returncode != 0 or not proc.stdout:
            msg = proc.stderr.decode("utf-8", errors="replace").strip()
            raise CompositorError(f"grim capture failed: {msg or proc.returncode}")
        return parse_ppm_rgb(proc.stdout)

    def capture_window(self, win: WindowInfo) -> Image.Image:
        from PIL import Image

        return Image.fromarray(self.capture_window_rgb(win), mode="RGB")
