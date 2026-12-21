"""On-demand 15-minute warm session lease daemon (oa-lease.service)."""

from __future__ import annotations

import asyncio
import json
import os
import signal
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from lease_client import lease_socket_path

TARGET_UNIT = "oa-session.target"
SLICE_UNIT = "oa-warm.slice"
COLD = "COLD"
STARTING = "STARTING"
WARM = "WARM"
STOPPING = "STOPPING"


def read_mem_available_mb(meminfo_path: Path = Path("/proc/meminfo")) -> float | None:
    """Read host MemAvailable in MiB from /proc/meminfo."""
    try:
        for line in meminfo_path.read_text(encoding="utf-8", errors="ignore").splitlines():
            if line.startswith("MemAvailable:"):
                return round(int(line.split()[1]) / 1024.0, 1)
    except (OSError, ValueError, IndexError):
        return None
    return None


def read_drm_resident_mb(cgroup_procs_path: Path | None = None) -> float:
    """Best-effort sum of i915 drm-resident-memory across PIDs in oa-warm.slice (MiB)."""
    procs_file = cgroup_procs_path or (
        Path(f"/sys/fs/cgroup/user.slice/user-{os.getuid()}.slice/user@{os.getuid()}.service/{SLICE_UNIT}/cgroup.procs")
    )
    if not procs_file.is_file():
        return 0.0
    total_kb = 0.0
    seen_clients: set[str] = set()
    try:
        pids = procs_file.read_text(encoding="utf-8", errors="ignore").split()
    except OSError:
        return 0.0
    for pid in pids:
        fdinfo_dir = Path(f"/proc/{pid}/fdinfo")
        if not fdinfo_dir.is_dir():
            continue
        try:
            entries = list(fdinfo_dir.iterdir())
        except OSError:
            continue
        for entry in entries:
            try:
                text = entry.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            if "drm-resident-memory" not in text:
                continue
            client_id = ""
            res_kb = 0.0
            for line in text.splitlines():
                if line.startswith("drm-client-id:"):
                    client_id = line.split(":", 1)[1].strip()
                elif line.startswith(("drm-resident-memory:", "drm-resident-system0:")):
                    parts = line.split(":", 1)[1].strip().split()
                    if parts:
                        val = float(parts[0])
                        unit = parts[1].lower() if len(parts) > 1 else "kib"
                        if unit.startswith("m"):
                            val *= 1024.0
                        elif unit.startswith("g"):
                            val *= 1024.0 * 1024.0
                        elif unit == "b":
                            val /= 1024.0
                        res_kb += val
            key = f"{pid}:{client_id}" if client_id else str(entry)
            if key not in seen_clients:
                seen_clients.add(key)
                total_kb += res_kb
    return round(total_kb / 1024.0, 1)


async def _run_systemctl(*args: str, timeout: float = 30.0) -> tuple[int, str]:
    proc = await asyncio.create_subprocess_exec(
        "systemctl",
        "--user",
        *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except TimeoutError:
        proc.kill()
        await proc.wait()
        return 124, f"systemctl {' '.join(args)} timed out after {timeout:.0f}s"
    msg = (err or out).decode("utf-8", errors="replace").strip()
    return proc.returncode or 0, msg


class LeaseManager:
    """4-state rolling idle lease manager coordinating oa-session.target."""

    def __init__(
        self,
        *,
        ttl_sec: float = 900.0,
        min_mem_available_mb: float = 2048.0,
        start_fn: Callable[[], Awaitable[tuple[int, str]]] | None = None,
        stop_fn: Callable[[], Awaitable[tuple[int, str]]] | None = None,
        is_active_fn: Callable[[], Awaitable[bool]] | None = None,
        mem_available_fn: Callable[[], float | None] = read_mem_available_mb,
        drm_mem_fn: Callable[[], float] = read_drm_resident_mb,
        clock_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        self.ttl_sec = max(1.0, float(ttl_sec))
        self.min_mem_available_mb = float(min_mem_available_mb)
        self._start_fn = start_fn or (lambda: _run_systemctl("start", TARGET_UNIT, timeout=30.0))
        self._stop_fn = stop_fn or (lambda: _run_systemctl("stop", TARGET_UNIT, timeout=15.0))
        self._is_active_fn = is_active_fn or self._default_is_active
        self._mem_available_fn = mem_available_fn
        self._drm_mem_fn = drm_mem_fn
        self._clock = clock_fn

        self.state = COLD
        self.last_activity = self._clock()
        self.pending_rewake = False
        self.last_error = ""
        self._transition_event: asyncio.Event | None = None
        self._bg_task: asyncio.Task[None] | None = None

    @staticmethod
    async def _default_is_active() -> bool:
        code, _ = await _run_systemctl("is-active", "--quiet", TARGET_UNIT, timeout=5.0)
        return code == 0

    async def recover_state(self) -> None:
        """Adopt an already-active oa-session.target after a lease daemon restart."""
        if await self._is_active_fn():
            self.state = WARM
            self.last_activity = self._clock()
        else:
            self.state = COLD

    def touch(self) -> str:
        """Record activity; set pending_rewake if a stop transition is in flight."""
        self.last_activity = self._clock()
        if self.state == STOPPING:
            self.pending_rewake = True
        return "OK"

    async def wake(self) -> tuple[bool, str]:
        """Start oa-session.target if cold/stopping, coalescing concurrent callers."""
        self.last_activity = self._clock()
        while True:
            if self.state == WARM:
                return True, "OK"
            if self.state == STARTING and self._transition_event is not None:
                await self._transition_event.wait()
                if self.state == WARM:
                    return True, "OK"
                if self.state == COLD:
                    return False, f"ERR {self.last_error or 'start failed'}"
                continue
            if self.state == STOPPING and self._transition_event is not None:
                self.pending_rewake = True
                await self._transition_event.wait()
                continue
            # COLD -> STARTING
            self.state = STARTING
            self.pending_rewake = False
            self.last_error = ""
            ev = asyncio.Event()
            self._transition_event = ev
            try:
                code, msg = await self._start_fn()
                if code == 0:
                    self.state = WARM
                    self.last_activity = self._clock()
                    return True, "OK"
                self.last_error = msg or f"exit {code}"
                self.state = COLD
                return False, f"ERR {self.last_error}"
            finally:
                self._transition_event = None
                ev.set()

    async def stop(self, *, reason: str = "idle") -> None:
        """Stop oa-session.target and honor any pending_rewake received during STOPPING."""
        if self.state != WARM:
            return
        self.state = STOPPING
        self.pending_rewake = False
        ev = asyncio.Event()
        self._transition_event = ev
        try:
            code, msg = await self._stop_fn()
            if code != 0:
                self.last_error = f"{reason}: {msg or code}"
            self.state = COLD
        finally:
            self._transition_event = None
            ev.set()
        if self.pending_rewake:
            self.pending_rewake = False
            self._bg_task = asyncio.create_task(self._bg_rewake())

    async def _bg_rewake(self) -> None:
        await self.wake()

    async def tick(self) -> str | None:
        """Periodic check for idle expiry and host MemAvailable guardrail."""
        if self.state != WARM:
            return None
        mem_mb = self._mem_available_fn()
        if mem_mb is not None and mem_mb < self.min_mem_available_mb:
            await self.stop(reason=f"low_mem:{mem_mb}MB")
            return "low_mem"
        if (self._clock() - self.last_activity) >= self.ttl_sec:
            await self.stop(reason="idle")
            return "idle"
        return None

    def status(self) -> dict[str, Any]:
        idle = max(0.0, self._clock() - self.last_activity) if self.state == WARM else 0.0
        return {
            "state": self.state,
            "target": TARGET_UNIT,
            "ttl_sec": round(self.ttl_sec, 1),
            "idle_sec": round(idle, 1),
            "mem_available_mb": self._mem_available_fn(),
            "drm_resident_mb": self._drm_mem_fn(),
            "last_error": self.last_error,
        }


async def serve_forever(sock_path: Path | None = None) -> None:
    target = sock_path or lease_socket_path()
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if target.exists():
        target.unlink()

    ttl_sec = float(os.environ.get("OA_LEASE_TTL_SEC", "900"))
    min_mem_mb = float(os.environ.get("OA_LEASE_MIN_MEM_MB", "2048"))
    manager = LeaseManager(ttl_sec=ttl_sec, min_mem_available_mb=min_mem_mb)
    await manager.recover_state()

    async def _handle_client(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            raw = await asyncio.wait_for(reader.readline(), timeout=2.0)
            cmd = raw.decode("utf-8", errors="replace").strip().upper()
            if cmd == "PING":
                reply = manager.touch()
            elif cmd == "WAKE":
                _ok, reply = await manager.wake()
            elif cmd == "STOP":
                await manager.stop(reason="manual")
                reply = "OK"
            elif cmd == "STATUS":
                reply = json.dumps(manager.status(), separators=(",", ":"))
            else:
                reply = "ERR unknown_command"
            writer.write((reply + "\n").encode("utf-8"))
            await writer.drain()
        except (OSError, TimeoutError):
            pass
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except OSError:
                pass

    server = await asyncio.start_unix_server(_handle_client, path=str(target))
    os.chmod(target, 0o600)
    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop_event.set)

    async def _watchdog() -> None:
        while not stop_event.is_set():
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=5.0)
            except TimeoutError:
                await manager.tick()

    wd_task = asyncio.create_task(_watchdog())
    try:
        await stop_event.wait()
    finally:
        wd_task.cancel()
        server.close()
        await server.wait_closed()
        if target.exists():
            target.unlink()


if __name__ == "__main__":
    asyncio.run(serve_forever())
