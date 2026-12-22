"""Tests for scripts/gate_policy.py (3-tier mode, deny/ask/allow precedence, shell-chain traps)."""

from __future__ import annotations

from pathlib import Path

import pytest
from gate_policy import GateDecision, evaluate_gate, strip_ansi
from safety import SafetyPolicy, load_policy


def test_strip_ansi_sequences() -> None:
    assert strip_ansi("\x1b[31mrm -rf /\x1b[0m") == "rm -rf /"


def test_load_policy_reads_mode_and_command_lists(tmp_path: Path) -> None:
    cfg = tmp_path / "rules.toml"
    cfg.write_text(
        '[gate]\nmode = "autonomous"\nallow_commands = ["ls", "git status"]\n'
        'ask_commands = ["git push"]\ndeny_commands = ["rm -rf /", "mkfs"]\n',
        encoding="utf-8",
    )
    pol = load_policy(cfg)
    assert pol.mode == "autonomous"
    assert pol.allow_commands == ("ls", "git status")
    assert pol.ask_commands == ("git push",)
    assert pol.deny_commands == ("rm -rf /", "mkfs")

    bad = tmp_path / "bad.toml"
    bad.write_text('[gate]\nmode = "yolo"\n', encoding="utf-8")
    with pytest.raises(ValueError):
        load_policy(bad)


def test_deny_is_non_overridable_even_in_autonomous_mode() -> None:
    pol = SafetyPolicy(
        mode="autonomous",
        allow_apps=("keepassxc",),
        allow_commands=("rm", "echo"),
        deny_apps=("keepassxc",),
        deny_commands=("rm -rf /", "mkfs"),
    )
    # Privacy zone beats autonomous + allow_apps.
    assert evaluate_gate(pol, app="KeePassXC", command="echo ok").action == "deny"
    # deny_commands beats autonomous + allow_commands, even wrapped in ANSI escapes.
    d = evaluate_gate(pol, command="\x1b[31mrm -rf /\x1b[0m")
    assert d.action == "deny" and "deny_command" in d.reason
    assert evaluate_gate(pol, command="ls && mkfs.ext4 /dev/sda1").action == "deny"


def test_ask_commands_override_autonomous_and_allow_commands() -> None:
    pol = SafetyPolicy(
        mode="autonomous",
        allow_commands=("git",),
        ask_commands=("git push",),
    )
    assert evaluate_gate(pol, command="git status") == GateDecision("allow", "allow_command:git")
    d = evaluate_gate(pol, command="git push origin main")
    assert d.action == "ask" and d.reason == "ask_command:git push"


def test_allow_commands_blocks_chaining_subshells_wrappers_and_redirs() -> None:
    pol = SafetyPolicy(mode="manual", allow_commands=("ls", "echo"))
    assert evaluate_gate(pol, command="ls -la").action == "allow"
    assert evaluate_gate(pol, command="ls && echo done").action == "allow"
    # Unlisted second segment falls through to manual -> ask.
    assert evaluate_gate(pol, command="ls && curl https://x").action == "ask"
    # Subshell, backticks, redirection, and shell wrapper cannot bypass via allow_commands.
    assert evaluate_gate(pol, command="echo $(whoami)").action == "ask"
    assert evaluate_gate(pol, command="echo `id`").action == "ask"
    assert evaluate_gate(pol, command="echo hi > /tmp/x").action == "ask"
    assert evaluate_gate(pol, command="sh -c 'ls'").action == "ask"
    assert evaluate_gate(pol, command="sudo ls").action == "ask"


def test_smart_manual_and_autonomous_modes() -> None:
    smart = SafetyPolicy(mode="smart")
    assert evaluate_gate(smart, app="kitty", label="Settings").action == "allow"
    assert evaluate_gate(smart, app="kitty", label="DeleteRule").action == "ask"
    assert evaluate_gate(smart, command="sudo pacman -Syu").action == "ask"

    manual = SafetyPolicy(mode="manual")
    assert evaluate_gate(manual, app="kitty", label="Settings").action == "ask"

    auto = SafetyPolicy(mode="autonomous")
    assert evaluate_gate(auto, app="kitty", label="DeleteRule").action == "allow"


def test_daemon_execute_step_uses_evaluate_gate(tmp_path: Path) -> None:
    from unittest.mock import MagicMock

    from compositor import WindowInfo
    from daemon import AutomationService
    from steering import AuditLogger

    win = WindowInfo(address="0x1", app="kitty", title="shell", x=0, y=0, w=800, h=600, workspace=1, focused=True)
    comp = MagicMock()
    comp.resolve_window.return_value = win
    comp.list_windows.return_value = [win]
    exe = MagicMock()
    exe.press.return_value = None
    policy = SafetyPolicy(mode="smart", deny_commands=("rm -rf /",))
    svc = AutomationService(
        compositor=comp,
        executor=exe,
        perception=MagicMock(),
        policy=policy,
        audit=AuditLogger(tmp_path / "audit.jsonl"),
        hud=MagicMock(),
        confirm_fn=lambda **_kw: False,
    )
    res = svc.execute_step({"action": "type", "text": "rm -rf /"}, manage_watcher=False)
    assert res["status"] == "denied_by_policy"
    assert "deny_command" in res["matched_rule"]
    exe.type_text.assert_not_called()

    svc.policy = SafetyPolicy(mode="manual")
    res2 = svc.execute_step({"action": "type", "text": "hello"}, manage_watcher=False)
    assert res2["status"] == "cancelled_by_user"
    assert res2["matched_rule"] == "manual"
