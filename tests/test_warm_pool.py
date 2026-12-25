from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from voice_bridge import VoiceBridge
from warm_pool import (
    agent_allowed,
    load_warm_policy,
    service_units_for_policy,
    warm_agents,
)


def test_load_warm_policy_defaults_and_phonon_override(monkeypatch) -> None:
    monkeypatch.delenv("OA_WARM_OMP", raising=False)
    monkeypatch.delenv("OA_WARM_PTTS", raising=False)
    monkeypatch.delenv("OA_TTS_PROVIDER", raising=False)

    p_sarvam = load_warm_policy({"tts": {"provider": "sarvam"}})
    assert p_sarvam["omp"] == "warm"
    assert p_sarvam["codex"] == "lazy"
    assert p_sarvam["opencode"] == "off"
    assert p_sarvam["claude"] == "off"
    assert p_sarvam["ptts"] == "lazy"
    assert p_sarvam["perception"] == "warm"
    assert service_units_for_policy(p_sarvam) == ["oa-voice.service", "omarchy-automation.service"]

    p_phonon = load_warm_policy({"tts": {"provider": "phonon"}})
    assert p_phonon["ptts"] == "warm"
    assert service_units_for_policy(p_phonon) == [
        "oa-voice.service",
        "omarchy-automation.service",
        "ptts-server.service",
    ]


def test_warm_policy_env_override_and_invalid_fallback(monkeypatch) -> None:
    monkeypatch.setenv("OA_WARM_CODEX", "warm")
    monkeypatch.setenv("OA_WARM_OMP", "invalid-mode")
    pol = load_warm_policy({"warm": {"claude": "lazy", "perception": "off"}})
    assert pol["codex"] == "warm"
    assert pol["omp"] == "warm"  # invalid falls back to default
    assert pol["claude"] == "lazy"
    assert pol["perception"] == "off"
    assert warm_agents(pol) == ["omp", "codex"]
    assert agent_allowed(pol, "opencode") is False
    assert agent_allowed(pol, "claude") is True


def test_voice_bridge_respects_warm_off_on_switch(monkeypatch) -> None:
    async def _noop() -> bool:
        return True

    monkeypatch.setenv("OA_WARM_CLAUDE", "off")
    bridge = VoiceBridge(
        transcribe_fn=lambda _w: asyncio.sleep(0, result=(0, "", "")),
        wake_fn=_noop,
        touch_fn=_noop,
    )
    res = asyncio.run(bridge.cmd_switch_backend("claude"))
    assert res["ok"] is False
    assert "disabled" in res["error"]


def test_voice_bridge_prewarms_and_closes_warm_backends(monkeypatch) -> None:
    started: list[str] = []
    closed: list[str] = []

    class _FakeBackend:
        def __init__(self, name: str) -> None:
            self.name = name

        async def start(self) -> None:
            started.append(self.name)

        async def interrupt(self) -> None:
            pass

        async def close(self) -> None:
            closed.append(self.name)

    def _fake_create(name: str, **_kw: Any) -> _FakeBackend:
        return _FakeBackend(name)

    async def _noop() -> bool:
        return True

    import voice_bridge

    monkeypatch.setattr(voice_bridge, "create_backend", _fake_create)
    monkeypatch.setenv("OA_WARM_OMP", "warm")
    monkeypatch.setenv("OA_WARM_CODEX", "warm")
    monkeypatch.setenv("OA_WARM_OPENCODE", "off")
    monkeypatch.setenv("OA_WARM_CLAUDE", "off")

    async def _run() -> None:
        bridge = VoiceBridge(
            transcribe_fn=lambda _w: asyncio.sleep(0, result=(0, "", "")),
            wake_fn=_noop,
            touch_fn=_noop,
        )
        warmed = await bridge.prewarm_configured_agents()
        assert set(warmed) == {"omp", "codex"}
        assert set(started) == {"omp", "codex"}
        assert bridge.status()["warm_agents_loaded"] == sorted(warmed) or set(bridge.status()["warm_agents_loaded"]) == {"omp", "codex"}
        await bridge.shutdown()
        assert set(closed) == {"omp", "codex"}

    asyncio.run(_run())
