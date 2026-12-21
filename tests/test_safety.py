from __future__ import annotations

import subprocess
from pathlib import Path
from unittest.mock import patch

from safety import (
    BUS_VIRTUAL,
    ESC_CODE,
    AbortWatcher,
    SafetyPolicy,
    confirm_desktop_action,
    is_virtual_input_device,
    load_policy,
    match_destructive_pattern,
)


def test_rules_toml_loading_and_pattern_matching(tmp_path: Path):
    cfg = tmp_path / "rules.toml"
    cfg.write_text(
        '[gate]\npatterns = ["delete", "send", "nuke"]\nallow_apps = ["safe_app"]\nstrict_exit = true\nprompt_timeout_sec = 12\n\n[execution]\naction_speed = "balanced"\n',
        encoding="utf-8",
    )
    policy = load_policy(cfg)
    assert policy.strict_exit is True
    assert policy.prompt_timeout_sec == 12
    assert policy.action_speed == "balanced"
    assert match_destructive_pattern(policy, app="thunderbird", label="Send Now") == "send"
    assert match_destructive_pattern(policy, app="kitty", neighbor='left of "Delete"') == "delete"
    assert match_destructive_pattern(policy, app="safe_app", label="Delete All") is None
    assert match_destructive_pattern(SafetyPolicy(), app="kitty", label="Settings") is None

    import pytest

    bad_cfg = tmp_path / "bad_rules.toml"
    bad_cfg.write_text('[execution]\naction_speed = "ludicrous"\n', encoding="utf-8")
    with pytest.raises(ValueError):
        load_policy(bad_cfg)


def test_confirm_desktop_action_uses_shell_plugin_and_fallbacks(tmp_path: Path):
    res_file = tmp_path / "prompt_1.json"
    res_file.write_text('{"id":"1","decision":"allow"}\n', encoding="utf-8")
    plugin_ok = subprocess.CompletedProcess([], 0, stdout=f'{{"ok":true,"id":"1","resultFile":"{res_file}"}}\n', stderr="")
    with patch("safety.subprocess.run", return_value=plugin_ok):
        assert confirm_desktop_action(app="mail", action="click", target_desc="Send", timeout_sec=2) is True
    assert not res_file.exists()

    # Plugin absent -> falls back to menu select / zenity
    ok = subprocess.CompletedProcess([], 0, stdout="Approve\n", stderr="")
    cancel = subprocess.CompletedProcess([], 0, stdout="Cancel\n", stderr="")
    with patch("safety.subprocess.run", side_effect=[FileNotFoundError(), ok]):
        assert confirm_desktop_action(app="mail", action="click", target_desc="Send") is True
    with patch("safety.subprocess.run", side_effect=[FileNotFoundError(), cancel]):
        assert confirm_desktop_action(app="mail", action="click", target_desc="Send") is False
    with patch("safety.subprocess.run", side_effect=[FileNotFoundError(), FileNotFoundError(), subprocess.CompletedProcess([], 0)]):
        assert confirm_desktop_action(app="mail", action="click", target_desc="Send") is True


def test_virtual_device_filter_blocks_ydotool_uinput():
    assert is_virtual_input_device("ydotool virtual device") is True
    assert is_virtual_input_device("py-evdev-uinput", bustype=BUS_VIRTUAL) is True
    assert is_virtual_input_device("AT Translated Set 2 keyboard", bustype=0x11, phys="isa0060/serio0/input0") is False
    assert is_virtual_input_device("Logitech USB Receiver Mouse", bustype=0x03) is False


def test_esc_twice_timing_window_and_physical_input_abort():
    watcher = AbortWatcher(esc_window_sec=0.40)

    # Two Esc presses 0.5s apart -> do NOT abort outside active run
    assert watcher.process_evdev_event(1, ESC_CODE, 1, 10.0) is False
    assert watcher.process_evdev_event(1, ESC_CODE, 1, 10.5) is False
    assert watcher.abort_event.is_set() is False

    # Two Esc presses 0.2s apart -> hard abort!
    assert watcher.process_evdev_event(1, ESC_CODE, 1, 10.7) is True
    assert watcher.abort_event.is_set() is True

    # First Esc during active run must NOT trigger interrupt_event so Escx2 stays reachable
    watcher.begin_run()
    assert watcher.process_evdev_event(1, ESC_CODE, 1, 10.75) is False
    assert watcher.interrupt_event.is_set() is False
    assert watcher.abort_event.is_set() is False
    assert watcher.process_evdev_event(1, ESC_CODE, 1, 10.95) is True
    assert watcher.abort_event.is_set() is True

    # kanata EV_REL and expected synthetic codes ignored; unexpected kanata & physical keys trigger interrupt_event
    watcher.begin_run()
    watcher.expect_synthetic_keys([272, 29], ttl_sec=0.4, now=10.8)
    assert watcher.process_evdev_event(2, 0, 10, 10.9, device_name="kanata") is False
    assert watcher.process_evdev_event(1, 272, 1, 11.0, device_name="kanata") is False
    assert watcher.process_evdev_event(1, 272, 1, 11.05, device_name="RAPOO Wireless") is True
    assert watcher.interrupt_event.is_set() is True
    watcher.begin_run()
    assert watcher.process_evdev_event(1, 30, 0, 11.0, device_name="kanata") is False
    assert watcher.process_evdev_event(1, 30, 1, 11.1, device_name="kanata") is True
    assert watcher.interrupt_event.is_set() is True
    watcher.end_run()


def test_cursor_delta_fallback_threshold():
    watcher = AbortWatcher(cursor_delta_px=12)
    watcher.begin_run(expected_cursor=(500, 500))
    assert watcher.check_cursor_delta((508, 504)) is False
    assert watcher.interrupt_event.is_set() is False
    assert watcher.check_cursor_delta((520, 500)) is True
    assert watcher.interrupt_event.is_set() is True
    watcher.end_run()


def test_privacy_zones_and_per_app_rules(tmp_path: Path):
    from safety import match_privacy_zone, resolve_app_rule

    cfg = tmp_path / "rules.toml"
    cfg.write_text(
        '[gate]\ndeny_apps = ["keepassxc", "1password"]\ndeny_titles = ["Unlock Keyring", "Bank Login"]\n'
        '[apps.genoffice]\naction_speed = "deliberate"\ninstructions = "Use F2 for cell edits"\n',
        encoding="utf-8",
    )
    pol = load_policy(cfg)
    assert match_privacy_zone(pol, app="KeePassXC", title="vault.kdbx") == "app:keepassxc"
    assert match_privacy_zone(pol, app="chromium", title="ACME Bank Login") == "title:Bank Login"
    assert match_privacy_zone(pol, app="genoffice", title="Sheet1") is None
    rule = resolve_app_rule(pol, "genoffice")
    assert rule is not None and rule.speed == "deliberate"
    assert rule.instructions == "Use F2 for cell edits"


def test_match_destructive_pattern_splits_camel_case_ocr():
    from safety import match_destructive_pattern

    pol = load_policy(Path("/nonexistent/rules.toml"))
    assert match_destructive_pattern(pol, label="DeleteRule") == "delete"
    assert match_destructive_pattern(pol, label="Rotate/DeleteAPlKey") == "delete"
    assert match_destructive_pattern(pol, label="SubmitIssue") == "submit"
    assert match_destructive_pattern(pol, label="SaveConfig") is None
