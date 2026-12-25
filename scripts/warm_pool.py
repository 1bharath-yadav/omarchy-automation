"""Configurable [warm] policy: warm (preload on Super+H) | lazy (on first use) | off."""

from __future__ import annotations

from typing import Any

from oa_config import cfg_str, load_config

VALID_WARM_MODES = ("warm", "lazy", "off")
AGENT_KEYS = ("omp", "codex", "opencode", "claude")

DEFAULT_WARM_POLICY: dict[str, str] = {
    "omp": "warm",
    "codex": "lazy",
    "opencode": "off",
    "claude": "off",
    "ptts": "lazy",
    "perception": "warm",
}


def _normalize_mode(raw: str, default: str) -> str:
    val = (raw or "").strip().lower()
    if val in VALID_WARM_MODES:
        return val
    return default


def load_warm_policy(cfg: dict[str, Any] | None = None) -> dict[str, str]:
    """Read [warm] modes from config.toml (with OA_WARM_<NAME> env overrides)."""
    data = cfg if cfg is not None else load_config()
    tts_provider = cfg_str(data, "tts", "provider", "phonon", env="OA_TTS_PROVIDER").strip().lower()
    defaults = dict(DEFAULT_WARM_POLICY)
    # Keep local Phonon warm by default only when Phonon is the active TTS provider.
    defaults["ptts"] = "warm" if tts_provider == "phonon" else "lazy"
    policy: dict[str, str] = {}
    for key, default_mode in defaults.items():
        raw = cfg_str(data, "warm", key, default_mode, env=f"OA_WARM_{key.upper()}")
        policy[key] = _normalize_mode(raw, default_mode)
    return policy


def warm_agents(policy: dict[str, str]) -> list[str]:
    """Return agent names configured to stay pre-warmed on wake."""
    return [name for name in AGENT_KEYS if policy.get(name) == "warm"]


def agent_allowed(policy: dict[str, str], name: str) -> bool:
    """Return False when an agent is explicitly disabled ('off') in [warm]."""
    return policy.get(name.strip().lower(), "lazy") != "off"


def service_units_for_policy(policy: dict[str, str]) -> list[str]:
    """Return systemd --user units to start when SUPER+H wakes the session."""
    units = ["oa-voice.service"]
    if policy.get("perception") == "warm":
        units.append("omarchy-automation.service")
    if policy.get("ptts") == "warm":
        units.append("ptts-server.service")
    return units


def all_managed_units() -> list[str]:
    """All warm-pool systemd --user units stopped cleanly when the lease expires."""
    return ["oa-voice.service", "omarchy-automation.service", "ptts-server.service", "oa-session.target"]
