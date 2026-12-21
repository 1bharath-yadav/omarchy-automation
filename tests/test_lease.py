"""Unit tests for oa-lease.service state machine, watchdog, client, and TTL disable."""

from __future__ import annotations

import asyncio
from pathlib import Path

from daemon import AutomationService
from lease_client import touch_lease
from lease_daemon import COLD, STARTING, STOPPING, WARM, LeaseManager, read_mem_available_mb


def test_lease_manager_wake_coalesce_and_idle_expiry() -> None:
    now = [100.0]
    starts = 0
    stops = 0
    start_gate = asyncio.Event()

    async def fake_start() -> tuple[int, str]:
        nonlocal starts
        starts += 1
        await start_gate.wait()
        return 0, ""

    async def fake_stop() -> tuple[int, str]:
        nonlocal stops
        stops += 1
        return 0, ""

    mgr = LeaseManager(
        ttl_sec=900.0,
        start_fn=fake_start,
        stop_fn=fake_stop,
        mem_available_fn=lambda: 8192.0,
        drm_mem_fn=lambda: 0.0,
        clock_fn=lambda: now[0],
    )

    async def run() -> None:
        t1 = asyncio.create_task(mgr.wake())
        t2 = asyncio.create_task(mgr.wake())
        await asyncio.sleep(0)
        assert mgr.state == STARTING
        start_gate.set()
        r1, r2 = await asyncio.gather(t1, t2)
        assert r1 == (True, "OK") and r2 == (True, "OK")
        assert starts == 1
        assert mgr.state == WARM

        now[0] += 500.0
        assert await mgr.tick() is None
        mgr.touch()
        now[0] += 800.0
        assert await mgr.tick() is None
        assert stops == 0

        now[0] += 100.0
        assert await mgr.tick() == "idle"
        assert stops == 1
        assert mgr.state == COLD

    asyncio.run(run())


def test_lease_manager_pending_rewake_during_stopping() -> None:
    starts = 0
    stops = 0
    stop_gate = asyncio.Event()

    async def fake_start() -> tuple[int, str]:
        nonlocal starts
        starts += 1
        return 0, ""

    async def fake_stop() -> tuple[int, str]:
        nonlocal stops
        stops += 1
        await stop_gate.wait()
        return 0, ""

    mgr = LeaseManager(
        ttl_sec=900.0,
        start_fn=fake_start,
        stop_fn=fake_stop,
        is_active_fn=lambda: _const(True),
        mem_available_fn=lambda: 8192.0,
        drm_mem_fn=lambda: 0.0,
    )

    async def run() -> None:
        await mgr.recover_state()
        assert mgr.state == WARM  # crash recovery

        stop_task = asyncio.create_task(mgr.stop(reason="idle"))
        await asyncio.sleep(0)
        assert mgr.state == STOPPING
        mgr.touch()  # heartbeat arrives mid-stop
        assert mgr.pending_rewake is True
        stop_gate.set()
        await stop_task
        await asyncio.sleep(0.02)
        assert stops == 1
        assert starts == 1
        assert mgr.state == WARM

    asyncio.run(run())


def test_lease_manager_low_mem_watchdog_stops_session() -> None:
    stops = 0

    async def fake_stop() -> tuple[int, str]:
        nonlocal stops
        stops += 1
        return 0, ""

    mgr = LeaseManager(
        ttl_sec=900.0,
        min_mem_available_mb=2048.0,
        stop_fn=fake_stop,
        is_active_fn=lambda: _const(True),
        mem_available_fn=lambda: 1500.0,
        drm_mem_fn=lambda: 0.0,
    )

    async def run() -> None:
        await mgr.recover_state()
        assert await mgr.tick() == "low_mem"
        assert stops == 1
        assert mgr.state == COLD

    asyncio.run(run())


def test_read_mem_available_and_missing_socket_touch(tmp_path: Path) -> None:
    meminfo = tmp_path / "meminfo"
    meminfo.write_text("MemTotal:       16000000 kB\nMemAvailable:    4096000 kB\n", encoding="utf-8")
    assert read_mem_available_mb(meminfo) == 4000.0
    assert touch_lease(sock_path=tmp_path / "missing.sock") is False


def test_daemon_model_ttl_zero_disables_internal_unload() -> None:
    svc = AutomationService(model_ttl_sec=0.0)
    svc._last_observe_ts = 1.0
    assert svc.maybe_unload_models(now=99999.0) is False


async def _const(val: bool) -> bool:
    return val
