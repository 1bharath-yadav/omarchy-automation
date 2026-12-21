from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest
from compositor import HyprlandCompositor
from models import ModelError, install_from_dir
from setup_integrations import (
    check_skill_md,
    install_hooks,
    portable_command,
    render_skill_md,
)


def test_compositor_hyprland_clients_parsing(tmp_path: Path):
    # Verify list_windows integrates monitors + activewindow + clients cleanly
    comp = HyprlandCompositor()
    mons = [{"name": "eDP-1", "x": 0, "y": 0, "width": 1920, "height": 1080, "scale": 1.25, "focused": True}]
    clients = [{"address": "0x2", "class": "firefox", "title": "Docs", "workspace": {"name": "2"}, "at": [0, 30], "size": [1536, 834], "mapped": True}]
    with patch("compositor.query_hypr_json", side_effect=[mons, {"address": "0x2"}, clients]):
        wins = comp.list_windows()
    assert len(wins) == 1
    assert wins[0].app == "firefox"
    assert wins[0].focused is True
    assert wins[0].scale == 1.25

    sp_mons = [{"name": "eDP-1", "specialWorkspace": {"name": "special:scratchpad"}}]
    sp_clients = [{"address": "0x2", "workspace": {"name": "1"}}]
    with (
        patch("compositor.query_hypr_json", side_effect=[sp_mons, sp_clients]),
        patch("compositor.send_hypr_dispatch", return_value="ok") as disp,
    ):
        comp.focus_window("0x2")
    assert disp.call_args_list[0].args[0] == 'hl.dsp.workspace.toggle_special("scratchpad")'
    assert disp.call_args_list[1].args[0] == 'hl.dsp.focus({window=hl.get_window("address:0x2")})'

    with patch("compositor.query_hypr_json", return_value={"eDP-1": {"levels": {"2": [{"namespace": "wayscriber"}]}}}):
        assert comp.has_layer("wayscriber") is True
        assert comp.has_layer("other") is False

    with patch("compositor.send_hypr_dispatch", return_value="ok") as disp:
        comp.switch_workspace(9)
        comp.move_window_workspace(9, address="0x2", follow=False)
        comp.close_window("0x2")
    assert disp.call_args_list[0].args[0] == "hl.dsp.focus({workspace=9})"
    assert disp.call_args_list[1].args[0] == 'hl.dsp.window.move({workspace=9, follow=false, window=hl.get_window("address:0x2")})'
    assert disp.call_args_list[2].args[0] == 'hl.dsp.window.close({window=hl.get_window("address:0x2")})'


def test_models_rejects_missing_dir(tmp_path: Path):
    with pytest.raises(ModelError):
        install_from_dir(tmp_path / "does-not-exist", tmp_path / "dest")


def test_setup_hooks_are_idempotent(tmp_path: Path):
    claude_settings = tmp_path / ".claude" / "settings.json"
    claude_settings.parent.mkdir(parents=True, exist_ok=True)
    claude_settings.write_text(json.dumps({"hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": "~/projects/linux-automation/scripts/linux-automation --autostart"}]}]}}), encoding="utf-8")
    legacy_plugin = tmp_path / ".config" / "opencode" / "plugins" / "linux-automation.js"
    legacy_plugin.parent.mkdir(parents=True, exist_ok=True)
    legacy_plugin.write_text("// legacy\n", encoding="utf-8")

    res1 = install_hooks(claude=True, codex=True, opencode=True, home=tmp_path)
    assert res1 == {"claude": "updated", "codex": "updated", "opencode": "updated"}

    res2 = install_hooks(claude=True, codex=True, opencode=True, home=tmp_path)
    assert res2 == {"claude": "unchanged", "codex": "unchanged", "opencode": "unchanged"}

    claude_cfg = json.loads(claude_settings.read_text(encoding="utf-8"))
    assert len(claude_cfg["hooks"]["SessionStart"]) == 1
    assert claude_cfg["hooks"]["SessionStart"][0]["matcher"] == "startup|resume|compact"
    assert "Hooks" not in claude_cfg
    assert "hooks = true" in (tmp_path / ".codex" / "config.toml").read_text(encoding="utf-8")
    assert not legacy_plugin.exists()
    assert (tmp_path / ".config" / "opencode" / "plugins" / "omarchy-automation.js").is_file()


def test_skill_md_sync_check(tmp_path: Path):
    skill = tmp_path / "SKILL.md"
    skill.write_text(render_skill_md(), encoding="utf-8")
    assert check_skill_md(skill) is True
    skill.write_text("stale", encoding="utf-8")
    assert check_skill_md(skill) is False
    assert portable_command()
