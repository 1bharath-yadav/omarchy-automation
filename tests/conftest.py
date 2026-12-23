"""Pytest session isolation so unit tests never mutate user ~/.local/state files."""

from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def _isolate_xdg_state_home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    # Keep unit tests fast and deterministic regardless of locally downloaded SigLIP 2 weights.
    monkeypatch.setenv("OMARCHY_AUTOMATION_ICON_CLS", "off")
