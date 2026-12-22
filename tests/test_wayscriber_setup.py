"""Unit tests for Slice 3 Wayscriber clean-overlay config checker and safe TOML merger."""

from __future__ import annotations

import tomllib
from pathlib import Path

from wayscriber_setup import apply_wayscriber_config, check_wayscriber_config


def test_setup_wayscriber_missing_then_apply_and_idempotent(tmp_path: Path) -> None:
    cfg = tmp_path / "wayscriber" / "config.toml"
    rt = tmp_path / "runtime-ui.toml"
    rt.write_text("version = 1\n", encoding="utf-8")

    st = check_wayscriber_config(config_path=cfg, runtime_ui_path=rt)
    assert st["status"] == "missing"
    assert st["in_sync"] is False
    assert st["runtime_ui_exists"] is True

    res = apply_wayscriber_config(config_path=cfg, runtime_ui_path=rt)
    assert res["changed"] is True
    assert res["in_sync"] is True
    assert res["backup_path"] is None

    res2 = apply_wayscriber_config(config_path=cfg, runtime_ui_path=rt)
    assert res2["changed"] is False
    assert res2["in_sync"] is True


def test_setup_wayscriber_backup_and_preserves_custom_keys(tmp_path: Path) -> None:
    cfg = tmp_path / "config.toml"
    rt = tmp_path / "missing-rt.toml"
    cfg.write_text(
        "# custom user config\n"
        "[keybindings]\n"
        'toggle_pen = ["F"]\n\n'
        "[drawing]\n"
        "pen_smoothing = 4 # keep comment\n"
        "default_thickness = 3.0\n\n"
        "[presenter_mode]\n"
        'tool_behavior = "force-highlight"\n',
        encoding="utf-8",
    )

    st = check_wayscriber_config(config_path=cfg, runtime_ui_path=rt)
    assert st["status"] == "drift"
    assert st["runtime_ui_exists"] is False
    assert any("drawing.pen_smoothing" in m for m in st["mismatched"])
    assert any("presenter_mode.tool_behavior" in m for m in st["mismatched"])

    res = apply_wayscriber_config(config_path=cfg, runtime_ui_path=rt)
    assert res["changed"] is True
    assert res["in_sync"] is True
    assert res["backup_path"] is not None and Path(res["backup_path"]).is_file()

    parsed = tomllib.loads(cfg.read_text(encoding="utf-8"))
    assert parsed["keybindings"]["toggle_pen"] == ["F"]
    assert parsed["drawing"]["default_thickness"] == 3.0
    assert parsed["drawing"]["pen_smoothing"] == 0
    assert parsed["presenter_mode"]["tool_behavior"] == "keep"
    assert parsed["ui"]["show_onboarding_hints"] is False
    assert parsed["ui.toolbar" if "ui.toolbar" in parsed else "ui"]["toolbar" if "ui.toolbar" not in parsed else "show_tool_preview"]
