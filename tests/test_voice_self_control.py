"""Tests for scripts/voice_self_control.py (close/bye, idle, new session, switch, false positives)."""

from __future__ import annotations

import asyncio

from voice_self_control import SelfCommand, execute_self_command, parse_self_command


def test_parse_self_command_matches_clean_phrases() -> None:
    assert parse_self_command("bye") == SelfCommand("close_session")
    assert parse_self_command("Okay, goodbye!") == SelfCommand("close_session")
    assert parse_self_command("Close session please.") == SelfCommand("close_session")
    assert parse_self_command("bye bye") == SelfCommand("close_session")
    assert parse_self_command("stop listening") == SelfCommand("idle")
    assert parse_self_command("never mind") == SelfCommand("idle")
    assert parse_self_command("pause") == SelfCommand("idle")
    assert parse_self_command("new chat") == SelfCommand("new_session")
    assert parse_self_command("start over") == SelfCommand("new_session")
    assert parse_self_command("switch to open code") == SelfCommand("switch_backend", "opencode")
    assert parse_self_command("use omp") == SelfCommand("switch_backend", "omp")
    assert parse_self_command("Hey switch to codex") == SelfCommand("switch_backend", "codex")


def test_parse_self_command_rejects_normal_prompts_and_negations() -> None:
    assert parse_self_command("close the browser tab") is None
    assert parse_self_command("say bye to Sarah in email") is None
    assert parse_self_command("don't close") is None
    assert parse_self_command("do not exit") is None
    assert parse_self_command("can you switch to dark mode") is None
    assert parse_self_command("") is None
    assert parse_self_command("explain how to start over in git rebase") is None


def test_execute_self_command_closes_session_without_llm() -> None:
    calls: list[str] = []

    class _FakeBridge:
        def _set_state(self, state: str, *, text: str = "") -> None:
            calls.append(f"state:{state}:{text}")

        async def cmd_start(self) -> dict[str, object]:
            calls.append("start")
            return {"ok": True}

        async def cmd_interrupt(self) -> dict[str, object]:
            calls.append("interrupt")
            return {"ok": True}

        async def cmd_new_session(self) -> dict[str, object]:
            calls.append("new_session")
            return {"ok": True}

        async def cmd_switch_backend(self, target: str) -> dict[str, object]:
            calls.append(f"switch:{target}")
            return {"ok": True}

    def _stop() -> bool:
        calls.append("stop_lease")
        return True

    async def _run() -> None:
        b = _FakeBridge()
        await execute_self_command(b, SelfCommand("close_session"), stop_fn=_stop)
        assert calls == ["state:IDLE:Closing", "interrupt", "stop_lease"]
        calls.clear()
        await execute_self_command(b, SelfCommand("idle"), stop_fn=_stop)
        assert calls == ["interrupt"]
        calls.clear()
        await execute_self_command(b, SelfCommand("new_session"), stop_fn=_stop)
        assert calls == ["new_session", "start", "state:LISTENING:New session"]
        calls.clear()
        await execute_self_command(b, SelfCommand("switch_backend", "opencode"), stop_fn=_stop)
        assert calls == ["switch:opencode", "start", "state:LISTENING:Switched to opencode"]

    asyncio.run(_run())


def test_parse_self_command_codecs_alias() -> None:
    cmd = parse_self_command("Switch to codecs")
    assert cmd == SelfCommand("switch_backend", "codex")


def test_parse_session_panel_and_recall_commands() -> None:
    from voice_self_control import parse_pending_confirm

    assert parse_self_command("open sessions") == SelfCommand("open_panel")
    assert parse_self_command("open session panel") == SelfCommand("open_panel")
    assert parse_self_command("open the session panel") == SelfCommand("open_panel")
    assert parse_self_command("Can you open the session panel?") == SelfCommand("open_panel")
    assert parse_self_command("Please show me the session panel.") == SelfCommand("open_panel")
    assert parse_self_command("the session panel") == SelfCommand("open_panel")
    assert parse_self_command("List the sessions") == SelfCommand("open_panel")
    assert parse_self_command("No, I am asking about session panel") == SelfCommand("open_panel")
    assert parse_self_command("Open Omni panel") == SelfCommand("open_panel")
    assert parse_self_command("Open the OD panel") == SelfCommand("open_panel")
    assert parse_self_command("open season panel") == SelfCommand("open_panel")
    assert parse_self_command("session panel") == SelfCommand("open_panel")
    assert parse_self_command("session history") == SelfCommand("open_panel")
    assert parse_self_command("close panel") == SelfCommand("close_panel")
    assert parse_self_command("close the omni panel") == SelfCommand("close_panel")
    assert parse_self_command("Switch to OMD") == SelfCommand("switch_backend", "omp")
    assert parse_self_command("use oh my pie") == SelfCommand("switch_backend", "omp")
    assert parse_self_command("go back to previous session about playground sql") == SelfCommand(
        "find_session", "playground sql"
    )
    assert parse_self_command("open the session where I worked on whiteboard") == SelfCommand(
        "find_session", "whiteboard"
    )
    assert parse_pending_confirm("yes open it") is True
    assert parse_pending_confirm("open the panel") is True
    assert parse_pending_confirm("open chrome") is None
    assert parse_pending_confirm("no never mind") is False
    assert parse_pending_confirm("maybe check later") is None


def test_execute_self_command_does_not_force_listening_on_failed_start() -> None:
    calls: list[str] = []

    class _FailStartBridge:
        def _set_state(self, state: str, *, text: str = "") -> None:
            calls.append(f"state:{state}:{text}")

        async def cmd_start(self) -> dict[str, object]:
            return {"ok": False, "error": "boom"}

        async def cmd_new_session(self) -> dict[str, object]:
            return {"ok": True}

        async def cmd_switch_backend(self, target: str) -> dict[str, object]:
            return {"ok": True, "backend": target}

    async def _run() -> None:
        b = _FailStartBridge()
        await execute_self_command(b, SelfCommand("new_session"))
        await execute_self_command(b, SelfCommand("switch_backend", "omp"))
        assert calls == []

    asyncio.run(_run())
