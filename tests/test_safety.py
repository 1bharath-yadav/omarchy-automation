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


def test_default_privacy_denylist_blocks_sensitive_without_dev_false_positives():
    from safety import match_privacy_zone

    pol = load_policy(Path("/nonexistent/config.toml"))
    # Sensitive apps and OS prompts
    assert match_privacy_zone(pol, app="hyprpolkitagent", title="") is not None
    assert match_privacy_zone(pol, app="proton-pass", title="Vault") is not None
    assert match_privacy_zone(pol, app="electrum", title="wallet") is not None
    assert match_privacy_zone(pol, app="kitty", title="Enter passphrase for key") is not None
    # Browser-only sign-in, MFA, checkout, banking, and private browsing
    assert match_privacy_zone(pol, app="google-chrome", title="Sign in - Google Accounts") is not None
    assert match_privacy_zone(pol, app="firefox", title="Two-factor authentication") is not None
    assert match_privacy_zone(pol, app="chromium", title="Stripe Checkout") is not None
    assert match_privacy_zone(pol, app="google-chrome", title="NetBanking - Example Bank") is not None
    assert match_privacy_zone(pol, app="google-chrome", title="Docs - Incognito") is not None
    # Must NOT false-positive on editors, terminals, or developer documentation
    assert match_privacy_zone(pol, app="kitty", title="nvim auth.py") is None
    assert match_privacy_zone(pol, app="dev.zed.Zed", title="Checkout - payment_service.py") is None
    assert match_privacy_zone(pol, app="google-chrome", title="Stripe Billing Docs") is None
    assert match_privacy_zone(pol, app="google-chrome", title="Fix OAuth token refresh · PR #42") is None
    assert match_privacy_zone(pol, app="google-chrome", title="How to build a login form") is None


def test_workspace_privacy_3tier_mask_and_fractional_scale():
    import numpy as np
    from compositor import WindowInfo
    from safety import (
        apply_privacy_mask,
        check_point_privacy,
        check_workspace_privacy,
        logical_rect_to_px_rect,
    )

    pol = load_policy(Path("/nonexistent/config.toml"))
    # Fractional scale 1.25 on secondary monitor offset (100, 50)
    px = logical_rect_to_px_rect((200, 150, 400, 300), (100, 50), 1.25, (1920, 1080), pad_px=6)
    assert px == (119, 119, 631, 506)

    term = WindowInfo("0x1", "kitty", "zsh", "1", True, 768, 0, 768, 864, scale=1.25, monitor_x=0, monitor_y=0, monitor_w=1920, monitor_h=1080)
    secret_split = WindowInfo("0x2", "keepassxc", "vault.kdbx", "1", False, 0, 0, 768, 864, scale=1.25, monitor_x=0, monitor_y=0, monitor_w=1920, monitor_h=1080)
    # Full-monitor observe masks the unfocused denied split
    v_full = check_workspace_privacy(pol, windows=[term, secret_split], full_monitor=True)
    assert v_full.action == "mask"
    assert len(v_full.mask_rects) == 1
    assert any("keepassxc" in r for r in v_full.redacted_windows)

    frame = np.full((1080, 1920, 3), 200, dtype=np.uint8)
    masked = apply_privacy_mask(frame, v_full.mask_rects)
    assert int(masked[100, 100].sum()) == 0
    assert int(masked[100, 1500].sum()) == 600

    # Window-scoped observe on term ignores non-overlapping background tiled split
    assert check_workspace_privacy(pol, windows=[term, secret_split], target_window=term, full_monitor=False).action == "allow"

    # Floating denied window covering <=50% masks intersection; >50% hard-refuses
    small_float = WindowInfo("0x3", "google-chrome", "Sign in - Example", "1", False, 800, 100, 200, 200, scale=1.25, floating=True)
    v_small = check_workspace_privacy(pol, windows=[term, small_float], target_window=term, full_monitor=False)
    assert v_small.action == "mask"
    huge_float = WindowInfo("0x4", "1password", "1Password", "1", False, 768, 0, 700, 800, scale=1.25, floating=True)
    v_huge = check_workspace_privacy(pol, windows=[term, huge_float], target_window=term, full_monitor=False)
    assert v_huge.action == "deny"

    # Mapped auth layer-shell modal denies everywhere
    assert check_workspace_privacy(pol, windows=[term], layers=["hyprpolkitagent"], full_monitor=False).action == "deny"

    # Click inside denied rect blocked; click outside allowed
    assert check_point_privacy(pol, 200, 200, [term, secret_split]) is not None
    assert check_point_privacy(pol, 1200, 200, [term, secret_split]) is None


def test_false_positive_regression_matrix():
    from safety import match_privacy_zone

    pol = load_policy(Path("/nonexistent/config.toml"))
    safe_cases = [
        ("kitty", "nvim oauth_client.py"),
        ("kitty", "git diff billing/stripe.py"),
        ("dev.zed.Zed", "login_handler.ts — project"),
        ("google-chrome", "Stripe Billing Documentation"),
        ("google-chrome", "OAuth 2.0 RFC 6749 - Google Chrome"),
        ("google-chrome", "GitHub PR: Fix auth middleware"),
        ("google-chrome", "Pricing - Acme SaaS"),
        ("google-chrome", "Tax filing checklist article"),
        ("google-chrome", "Medical clinic appointment FAQ"),
        ("google-chrome", "localhost:3000 - dashboard"),
    ]
    for app, title in safe_cases:
        assert match_privacy_zone(pol, app=app, title=title) is None, f"false positive for ({app!r}, {title!r})"


def test_match_destructive_pattern_splits_camel_case_ocr():
    from safety import match_destructive_pattern

    pol = load_policy(Path("/nonexistent/rules.toml"))
    assert match_destructive_pattern(pol, label="DeleteRule") == "delete"
    assert match_destructive_pattern(pol, label="Rotate/DeleteAPlKey") == "delete"
    assert match_destructive_pattern(pol, label="SubmitIssue") == "submit"
    assert match_destructive_pattern(pol, label="SaveConfig") is None
