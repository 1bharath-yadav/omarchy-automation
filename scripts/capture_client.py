"""Capture backend seam: Phase 2 native/oa_capture (ext-image-copy-capture-v1 + memfd) with grim fallback."""

from __future__ import annotations

import array
import json
import mmap
import os
import shutil
import socket
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

import cv2
import numpy as np
from compositor import CompositorError, HyprlandCompositor, MonitorInfo, WindowInfo, parse_ppm_rgb

NATIVE_CAPTURE_EXIT_STOPPED = 42


@dataclass(frozen=True)
class CaptureFrame:
    rgb: Any  # numpy.ndarray (H, W, 3) uint8
    ts_ns: int
    w: int
    h: int
    damage_rects: tuple[tuple[int, int, int, int], ...] = ()
    unchanged: bool = False


class CaptureClient(Protocol):
    def capture_window(self, win: WindowInfo) -> CaptureFrame: ...
    def capture_monitor(self, mon: MonitorInfo) -> CaptureFrame: ...
    def close(self) -> None: ...


def native_capture_binary() -> Path | None:
    """Return compiled Phase 2 `native/oa_capture` binary path if present on disk."""
    cand = Path(__file__).resolve().parents[1] / "native" / "oa_capture"
    return cand if cand.is_file() else None


class GrimCaptureClient:
    """Zero-build Phase 1 capture client using uncompressed `grim -t ppm -`."""

    def __init__(self, compositor: HyprlandCompositor | None = None) -> None:
        self.compositor = compositor or HyprlandCompositor()

    @staticmethod
    def _grab_ppm(geom: str) -> CaptureFrame:
        if shutil.which("grim") is None:
            raise CompositorError("grim binary not found in PATH")
        proc = subprocess.run(["grim", "-t", "ppm", "-g", geom, "-"], capture_output=True, check=False)
        if proc.returncode != 0 or not proc.stdout:
            msg = proc.stderr.decode("utf-8", errors="replace").strip()
            raise CompositorError(f"grim capture failed: {msg or proc.returncode}")
        rgb = parse_ppm_rgb(proc.stdout)
        h, w = int(rgb.shape[0]), int(rgb.shape[1])
        return CaptureFrame(rgb=rgb, ts_ns=time.monotonic_ns(), w=w, h=h)

    def capture_window(self, win: WindowInfo) -> CaptureFrame:
        if win.w <= 0 or win.h <= 0:
            raise CompositorError(f"window {win.address!r} has non-positive size {win.w}x{win.h}")
        return self._grab_ppm(f"{win.x},{win.y} {win.w}x{win.h}")

    def capture_monitor(self, mon: MonitorInfo) -> CaptureFrame:
        scale = max(0.1, float(mon.scale or 1.0))
        lw = round(mon.width / scale)
        lh = round(mon.height / scale)
        return self._grab_ppm(f"{mon.x},{mon.y} {lw}x{lh}")

    def close(self) -> None:
        return None


def _recv_ready_and_fds(sock: socket.socket) -> tuple[dict[str, Any], list[int]]:
    chunks: list[bytes] = []
    fds: list[int] = []
    cmsg_len = socket.CMSG_SPACE(array.array("i", [0, 0]).buffer_info()[1] * 4)
    while True:
        data, ancdata, _flags, _addr = sock.recvmsg(4096, cmsg_len)
        if not data:
            raise CompositorError("oa_capture exited before sending ready handshake")
        for level, ctype, cdata in ancdata:
            if level == socket.SOL_SOCKET and ctype == socket.SCM_RIGHTS:
                ints = array.array("i")
                ints.frombytes(cdata[: len(cdata) - (len(cdata) % ints.itemsize)])
                fds.extend(ints)
        chunks.append(data)
        if b"\n" in data:
            break
    line = b"".join(chunks).split(b"\n", 1)[0].decode("utf-8")
    return json.loads(line), fds


def _recv_line(sock: socket.socket) -> dict[str, Any]:
    buf = bytearray()
    while True:
        ch = sock.recv(1)
        if not ch:
            raise CompositorError("oa_capture closed socket")
        if ch == b"\n":
            break
        buf.extend(ch)
    return json.loads(buf.decode("utf-8"))


def _shm_to_rgb(raw_bgra: np.ndarray, fmt: str) -> np.ndarray:
    if fmt in ("BGRX", "BGRA"):
        return cv2.cvtColor(raw_bgra, cv2.COLOR_BGRA2RGB)
    return cv2.cvtColor(raw_bgra, cv2.COLOR_RGBA2RGB)


class NativeCaptureClient:
    """Zero-copy double-buffered memfd client for `native/oa_capture` (auto-respawns on exit 42)."""

    def __init__(self, *, binary: Path | None = None, output_name: str = "") -> None:
        self.binary = binary or native_capture_binary()
        self.output_name = output_name
        self._proc: subprocess.Popen[bytes] | None = None
        self._sock: socket.socket | None = None
        self._mmaps: list[mmap.mmap] = []
        self._fds: list[int] = []
        self._w = 0
        self._h = 0
        self._stride = 0
        self._fmt = "BGRX"
        self._last_frame: CaptureFrame | None = None
        self._grim = GrimCaptureClient()

    def _start(self) -> None:
        if self._proc is not None and self._proc.poll() is None and self._sock is not None:
            return
        self.close()
        if self.binary is None or not self.binary.is_file():
            raise CompositorError("native/oa_capture binary is not built")
        parent_sock, child_sock = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        child_fd = child_sock.fileno()
        os.set_inheritable(child_fd, True)
        cmd = [str(self.binary), "--fd", str(child_fd)]
        if self.output_name:
            cmd.extend(["--output", self.output_name])
        try:
            proc = subprocess.Popen(cmd, pass_fds=(child_fd,), close_fds=True)
        finally:
            child_sock.close()
        parent_sock.settimeout(5.0)
        try:
            ready, fds = _recv_ready_and_fds(parent_sock)
        except Exception:
            proc.terminate()
            proc.wait(timeout=2)
            parent_sock.close()
            raise
        if ready.get("type") != "ready" or len(fds) < 2:
            for fd in fds:
                os.close(fd)
            proc.terminate()
            proc.wait(timeout=2)
            parent_sock.close()
            raise CompositorError(f"invalid oa_capture ready payload: {ready!r}")
        self._w = int(ready["w"])
        self._h = int(ready["h"])
        self._stride = int(ready["stride"])
        self._fmt = str(ready.get("fmt") or "BGRX")
        buf_size = self._stride * self._h
        self._fds = fds[:2]
        self._mmaps = [mmap.mmap(fd, buf_size, mmap.MAP_SHARED, mmap.PROT_READ) for fd in self._fds]
        self._proc = proc
        self._sock = parent_sock

    def _grab_once(self) -> CaptureFrame:
        self._start()
        assert self._sock is not None
        self._sock.sendall(b"grab\n")
        msg = _recv_line(self._sock)
        mtype = msg.get("type")
        if mtype == "unchanged":
            if self._last_frame is not None:
                return CaptureFrame(
                    rgb=self._last_frame.rgb,
                    ts_ns=int(msg.get("ts_ns") or time.monotonic_ns()),
                    w=self._w,
                    h=self._h,
                    damage_rects=(),
                    unchanged=True,
                )
            return CaptureFrame(rgb=np.zeros((self._h, self._w, 3), dtype=np.uint8), ts_ns=int(msg.get("ts_ns") or time.monotonic_ns()), w=self._w, h=self._h, unchanged=True)
        idx = int(msg["buf"])
        raw = np.frombuffer(self._mmaps[idx], dtype=np.uint8).reshape((self._h, self._stride // 4, 4))
        rgb = _shm_to_rgb(raw[:, : self._w, :], self._fmt)
        dmg = tuple((int(r[0]), int(r[1]), int(r[2]), int(r[3])) for r in (msg.get("damage") or ()))
        frame = CaptureFrame(rgb=rgb, ts_ns=int(msg.get("ts_ns") or time.monotonic_ns()), w=self._w, h=self._h, damage_rects=dmg)
        self._last_frame = frame
        return frame

    def capture_monitor(self, mon: MonitorInfo) -> CaptureFrame:
        if mon.name and not self.output_name:
            self.output_name = mon.name
        for attempt in range(2):
            try:
                return self._grab_once()
            except (CompositorError, OSError, ValueError):
                rc = self._proc.poll() if self._proc is not None else None
                self.close()
                if attempt == 0 and (rc == NATIVE_CAPTURE_EXIT_STOPPED or rc is None):
                    continue
                raise
        raise CompositorError("oa_capture failed after respawn")

    def capture_window(self, win: WindowInfo) -> CaptureFrame:
        # Sub-region crop from full output frame stays zero-fork when already warm.
        return self._grim.capture_window(win)

    def close(self) -> None:
        if self._sock is not None:
            try:
                self._sock.sendall(b"quit\n")
            except OSError:
                pass
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None
        for mm in self._mmaps:
            try:
                mm.close()
            except OSError:
                pass
        self._mmaps = []
        for fd in self._fds:
            try:
                os.close(fd)
            except OSError:
                pass
        self._fds = []
        if self._proc is not None:
            if self._proc.poll() is None:
                self._proc.terminate()
                try:
                    self._proc.wait(timeout=1.5)
                except subprocess.TimeoutExpired:
                    self._proc.kill()
                    self._proc.wait(timeout=1.0)
            self._proc = None


def create_capture_client(compositor: HyprlandCompositor | None = None, *, output_name: str = "") -> CaptureClient:
    """Use compiled Phase 2 `native/oa_capture` when available, else fall back to `grim -t ppm -`."""
    if native_capture_binary() is not None:
        return NativeCaptureClient(output_name=output_name)
    return GrimCaptureClient(compositor)
