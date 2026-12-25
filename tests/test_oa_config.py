"""Unit tests for unified scripts/oa_config.py loader and module wiring."""

from __future__ import annotations

import asyncio
import tomllib
from pathlib import Path
from unittest.mock import patch

import oa_config
import pytest
from safety import load_policy
from voice_backend_acp import AcpAdapter
from voice_backends import (
    ClaudeStreamJsonAdapter,
    CodexAppServerAdapter,
    OmpRpcAdapter,
    create_backend,
)
from voice_bridge import VoiceBridge
from voice_duplex import duplex_enabled
from voice_sessions import default_voice_prompt_path
from voice_vad_silero import load_default_detector


def test_resolve_prefers_config_toml_over_legacy_rules(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    cfg_dir = tmp_path / "omarchy-automation"
    cfg_dir.mkdir()
    assert oa_config.resolve_config_path() == cfg_dir / "config.toml"

    rules = cfg_dir / "rules.toml"
    rules.write_text('[execution]\naction_speed = "deliberate"\n', encoding="utf-8")
    assert oa_config.resolve_config_path() == rules

    primary = cfg_dir / "config.toml"
    primary.write_text('[execution]\naction_speed = "balanced"\n', encoding="utf-8")
    assert oa_config.resolve_config_path() == primary
    assert load_policy().action_speed == "balanced"


def test_env_overrides_toml_and_blank_env_falls_through(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = {
        "voice": {"default_backend": "omp", "duplex": False, "vad_start_prob": 0.72},
        "tts": {"port": 9999},
    }
    monkeypatch.delenv("OA_VOICE_BACKEND", raising=False)
    assert oa_config.cfg_str(cfg, "voice", "default_backend", "codex", env="OA_VOICE_BACKEND") == "omp"

    monkeypatch.setenv("OA_VOICE_BACKEND", "   ")
    assert oa_config.cfg_str(cfg, "voice", "default_backend", "codex", env="OA_VOICE_BACKEND") == "omp"

    monkeypatch.setenv("OA_VOICE_BACKEND", "opencode")
    assert oa_config.cfg_str(cfg, "voice", "default_backend", "codex", env="OA_VOICE_BACKEND") == "opencode"

    monkeypatch.delenv("OA_VOICE_DUPLEX", raising=False)
    assert oa_config.cfg_bool(cfg, "voice", "duplex", True, env="OA_VOICE_DUPLEX") is False
    monkeypatch.setenv("OA_VOICE_DUPLEX", "true")
    assert oa_config.cfg_bool(cfg, "voice", "duplex", False, env="OA_VOICE_DUPLEX") is True
    monkeypatch.setenv("OA_VOICE_DUPLEX", "maybe")
    with pytest.raises(ValueError, match="invalid boolean"):
        oa_config.cfg_bool(cfg, "voice", "duplex", True, env="OA_VOICE_DUPLEX")

    monkeypatch.delenv("OA_TTS_PORT", raising=False)
    assert oa_config.cfg_int(cfg, "tts", "port", 8880, env="OA_TTS_PORT") == 9999
    monkeypatch.setenv("OA_TTS_PORT", "7777")
    assert oa_config.cfg_int(cfg, "tts", "port", 8880, env="OA_TTS_PORT") == 7777

    monkeypatch.delenv("OA_VAD_START_PROB", raising=False)
    assert oa_config.cfg_float(cfg, "voice", "vad_start_prob", 0.65, env="OA_VAD_START_PROB") == pytest.approx(0.72)


def test_load_raw_config_raises_on_invalid_toml(tmp_path: Path) -> None:
    bad = tmp_path / "config.toml"
    bad.write_text("[gate\nbroken = true\n", encoding="utf-8")
    with pytest.raises(tomllib.TOMLDecodeError):
        oa_config.load_raw_config(bad)


def test_voice_modules_read_from_config_toml(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    for var in (
        "OA_VOICE_BACKEND",
        "OA_VOICE_FALLBACK_BACKEND",
        "OA_VOICE_MODEL",
        "OA_VOICE_TOOLS",
        "OA_VOICE_SANDBOX",
        "OA_VOICE_AUTO_APPROVE",
        "OA_VOICE_DUPLEX",
        "OA_VOICE_VAD",
        "OA_TTS_HOST",
        "OA_TTS_PORT",
        "OA_TTS_VOICE",
    ):
        monkeypatch.delenv(var, raising=False)

    cfg_dir = tmp_path / "omarchy-automation"
    cfg_dir.mkdir()
    prompt = tmp_path / "custom_prompt.txt"
    prompt.write_text("hi", encoding="utf-8")
    (cfg_dir / "config.toml").write_text(
        f"""
[voice]
default_backend = "omp"
fallback_backend = "opencode"
model = "test-model"
tools = "bash"
sandbox = "false"
auto_approve = true
duplex = false
vad = "rms"
prompt_file = "{prompt}"

[tts]
host = "127.0.0.2"
port = 9123
voice = "calm"
""",
        encoding="utf-8",
    )

    assert duplex_enabled() is False
    assert default_voice_prompt_path() == prompt
    assert load_default_detector().__class__.__name__ == "SpeechEndpointDetector"

    bridge = VoiceBridge(transcribe_fn=lambda _p: (0, "", ""))
    assert bridge.backend_name == "omp"
    assert bridge.speaker.host == "127.0.0.2"
    assert bridge.speaker.port == 9123
    assert bridge.speaker.voice == "calm"

    with patch("voice_bridge.create_backend") as mock_create:
        mock_create.return_value = object()
        bridge._ensure_backend()
        kwargs = mock_create.call_args.kwargs
        assert mock_create.call_args.args[0] == "omp"
        assert kwargs["fallback"] == "opencode"
        assert kwargs["model"] == "test-model"
        assert kwargs["tools"] == "bash"
        assert kwargs["sandbox"] == "false"
        assert kwargs["auto_approve"] is True

    monkeypatch.setenv("OA_VOICE_BACKEND", "codex")
    bridge_override = VoiceBridge(transcribe_fn=lambda _p: (0, "", ""))
    assert bridge_override.backend_name == "codex"


def test_per_agent_config_builds_expected_cmds_and_precedence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for var in ("OA_VOICE_MODEL", "OA_VOICE_TOOLS", "OA_VOICE_SANDBOX", "OA_VOICE_AUTO_APPROVE"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr("shutil.which", lambda name: f"/usr/bin/{name}")

    omp = create_backend(
        "omp",
        model="shared-model",
        tools="none",
        agent_cfg={
            "model": "omp-model",
            "thinking": "minimal",
            "profile": "voice",
            "service_tier": "fast",
            "tools": "bash",
            "no_context_files": False,
            "no_rules": False,
            "no_skills": True,
            "no_judge": False,
            "no_spotlight": True,
            "add_dirs": [str(tmp_path)],
        },
    )
    assert isinstance(omp, OmpRpcAdapter)
    cmd = omp.build_cmd()
    assert ["--thinking", "minimal"] == cmd[cmd.index("--thinking") : cmd.index("--thinking") + 2]
    assert "--no-context-files" not in cmd
    assert "--no-rules" not in cmd
    assert "--no-skills" in cmd
    assert "--no-judge" not in cmd
    assert "--no-spotlight" in cmd
    assert ["--profile", "voice"] == cmd[cmd.index("--profile") : cmd.index("--profile") + 2]
    assert ["--service-tier", "fast"] == cmd[cmd.index("--service-tier") : cmd.index("--service-tier") + 2]
    assert ["--add-dir", str(tmp_path)] == cmd[cmd.index("--add-dir") : cmd.index("--add-dir") + 2]
    assert ["--model", "omp-model"] == cmd[cmd.index("--model") : cmd.index("--model") + 2]
    assert ["--tools", "bash"] == cmd[cmd.index("--tools") : cmd.index("--tools") + 2]

    # Env var overrides [agents.codex]
    monkeypatch.setenv("OA_VOICE_MODEL", "env-model")
    codex = create_backend(
        "codex",
        sandbox="read-only",
        agent_cfg={
            "model": "toml-model",
            "effort": "medium",
            "service_tier": "flex",
            "approval_policy": "never",
            "sandbox": "false",
            "ephemeral": True,
            "extra_args": ["-c", "mcp_optional_startup_grace_ms=0"],
        },
    )
    assert isinstance(codex, CodexAppServerAdapter)
    assert codex.model == "env-model"
    assert codex.effort == "medium"
    assert codex.service_tier == "flex"
    assert codex.approval_policy == "never"
    assert codex.sandbox == "false"
    assert codex.ephemeral is True
    assert codex.extra_args == ("-c", "mcp_optional_startup_grace_ms=0")

    monkeypatch.delenv("OA_VOICE_MODEL", raising=False)
    opencode = create_backend(
        "opencode",
        agent_cfg={
            "model": "anthropic/claude-sonnet",
            "effort": "low",
            "mode": "voice",
            "cwd": str(tmp_path),
            "log_level": "warn",
            "extra_args": ["--print-logs"],
        },
    )
    assert isinstance(opencode, AcpAdapter)
    assert opencode.command == ("opencode", "acp", "--log-level", "warn", "--print-logs")
    assert opencode.cwd == str(tmp_path.resolve())
    assert opencode.model == "anthropic/claude-sonnet"
    assert opencode.effort == "low"
    assert opencode.mode == "voice"

    claude = create_backend(
        "claude",
        agent_cfg={
            "model": "sonnet",
            "fallback_model": "haiku",
            "effort": "low",
            "bare": True,
            "permission_mode": "dontAsk",
            "tools": "none",
            "allowed_tools": ["Bash(oa *)"],
            "disallowed_tools": ["WebSearch"],
            "add_dirs": [str(tmp_path)],
            "persist_sessions": False,
        },
    )
    assert isinstance(claude, ClaudeStreamJsonAdapter)
    cc = claude.build_cmd()
    assert "--verbose" in cc and "--include-partial-messages" in cc and "--bare" in cc
    assert "--no-session-persistence" in cc
    assert ["--fallback-model", "haiku"] == cc[cc.index("--fallback-model") : cc.index("--fallback-model") + 2]
    assert ["--allowedTools", "Bash(oa *)"] == cc[cc.index("--allowedTools") : cc.index("--allowedTools") + 2]
    assert ["--disallowedTools", "WebSearch"] == cc[cc.index("--disallowedTools") : cc.index("--disallowedTools") + 2]
    assert ["--tools", ""] == cc[cc.index("--tools") : cc.index("--tools") + 2]


def test_acp_apply_session_options_skips_unadvertised_effort() -> None:
    calls: list[tuple[str, dict[str, object]]] = []

    async def _run() -> None:
        adapter = AcpAdapter(model="p/m", effort="low", mode="voice")

        async def _fake_rpc(method: str, params: dict[str, object], *, timeout: float = 15.0) -> dict[str, object]:
            del timeout
            calls.append((method, params))
            return {}

        adapter._rpc_call = _fake_rpc  # type: ignore[method-assign]
        await adapter._apply_session_options("sid-1", {"configOptions": [{"id": "model"}]})

    asyncio.run(_run())
    assert calls == [
        ("session/set_mode", {"sessionId": "sid-1", "modeId": "voice"}),
        ("session/set_config_option", {"sessionId": "sid-1", "configId": "model", "value": "p/m"}),
    ]


def test_earcon_pcm_shape_and_config_toggle(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import struct

    from voice_tts import build_earcon_pcm

    pcm = build_earcon_pcm()
    assert len(pcm) == 2400  # 50 ms @ 24 kHz s16le mono
    vals = struct.unpack(f"<{len(pcm) // 2}h", pcm)
    assert vals[0] == 0 and vals[-1] == 0
    assert 0 < max(abs(v) for v in vals) <= 3277

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.delenv("OA_VOICE_EARCON", raising=False)
    cfg_dir = tmp_path / "omarchy-automation"
    cfg_dir.mkdir()
    (cfg_dir / "config.toml").write_text("[voice]\nearcon = false\n", encoding="utf-8")
    b1 = VoiceBridge(transcribe_fn=lambda _p: (0, "", ""))
    assert b1._earcon_enabled is False

    monkeypatch.setenv("OA_VOICE_EARCON", "1")
    b2 = VoiceBridge(transcribe_fn=lambda _p: (0, "", ""))
    assert b2._earcon_enabled is True
