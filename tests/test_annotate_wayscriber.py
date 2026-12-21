from __future__ import annotations

import subprocess
import threading
from pathlib import Path

from annotate_wayscriber import WayscriberController
from input_exec import InputExecutionError
from PIL import Image


def _make_controller(calls: list[list[str]], *, overlay_active: bool = True, cfg: Path | None = None, clip_calls: list[tuple[list[str], bytes | None]] | None = None):
    moved: list[tuple[int, int]] = []
    visible = [overlay_active]

    def run_cmd(argv: list[str], _env: dict[str, str]) -> None:
        calls.append(argv)
        if argv == ["wayscriber", "--daemon-toggle"]:
            visible[0] = not visible[0]
        elif argv == ["wayscriber", "--light-draw-on"]:
            visible[0] = True

    def move_abs(x: int, y: int, _env: dict[str, str]) -> None:
        moved.append((x, y))

    def click_btn(code: str, _env: dict[str, str], **kwargs) -> None:
        calls.append(["ydotool", "click", code])

    def clip_runner(argv: list[str], **kwargs):
        if clip_calls is not None:
            clip_calls.append((argv, kwargs.get("input")))
        if argv == ["wl-paste", "--list-types"]:
            return subprocess.CompletedProcess(argv, 0, stdout=b"TARGETS\ntext/plain;charset=utf-8\n", stderr=b"")
        if argv[:2] == ["wl-paste", "--no-newline"]:
            return subprocess.CompletedProcess(argv, 0, stdout=b"saved clipboard text", stderr=b"")
        return subprocess.CompletedProcess(argv, 0, stdout=b"", stderr=b"")

    ctrl = WayscriberController(
        exec_cmd=run_cmd,
        move_abs=move_abs,
        click_btn=click_btn,
        mark_synthetic=lambda _codes, _ttl: None,
        env_fn=dict,
        error_cls=InputExecutionError,
        is_overlay_active=lambda: visible[0],
        sleep_fn=lambda _dt: None,
        config_path=cfg,
        clipboard_runner=clip_runner,
    )
    return ctrl, moved


def test_batch_transparent_session_svg_path_and_user_config(tmp_path: Path):
    cfg = tmp_path / "config.toml"
    cfg.write_text('[keybindings.tools]\nselect_spotlight_tool = ["Ctrl+Alt+S"]\n', encoding="utf-8")
    calls: list[list[str]] = []
    ctrl, moved = _make_controller(calls, cfg=cfg)

    res = ctrl.run_batch(
        ops=[
            {"op": "style", "color": "yellow", "thickness": 2},
            {"op": "path", "d": "M 100 100 L 200 100"},
            {"op": "laser", "points": [[120, 120], [180, 180]]},
            {"op": "spotlight", "from": [150, 150], "to": [250, 250]},
            {"op": "blur", "from": [100, 100], "to": [200, 200]},
        ]
    )
    assert res["status"] == "ok"
    # path(1) + laser(0) + spotlight(1) + blur(1) = 3 committed undos
    assert res["committed_undos"] == 3
    assert calls[0] == ["wayscriber", "--light-draw-on"]
    assert ["wtype", "-k", "y"] in calls
    assert calls.count(["wtype", "-k", "plus"]) == 2
    assert ["wtype", "-M", "ctrl", "-M", "alt", "-k", "s", "-m", "alt", "-m", "ctrl"] in calls
    assert ["wtype", "--", "Blur Tool"] in calls
    # Exits via light-toggle -> light-draw-off because blur opened full mode for Ctrl+K palette
    assert calls[-1] == ["wayscriber", "--light-draw-off"]
    assert len(moved) > 4


def test_batch_abort_runs_escape_and_exact_ctrl_z_rollback():
    calls: list[list[str]] = []
    abort = threading.Event()

    def run_cmd(argv: list[str], _env: dict[str, str]) -> None:
        calls.append(argv)

    def click_btn(code: str, _env: dict[str, str], **kwargs) -> None:
        calls.append(["ydotool", "click", code])
        # Abort mid-way through second stroke while mouse button is held down!
        if calls.count(["ydotool", "click", "0x40"]) == 2:
            abort.set()

    ctrl = WayscriberController(
        exec_cmd=run_cmd,
        move_abs=lambda _x, _y, _env: None,
        click_btn=click_btn,
        mark_synthetic=lambda _codes, _ttl: None,
        env_fn=dict,
        error_cls=InputExecutionError,
        is_overlay_active=lambda: True,
        sleep_fn=lambda _dt: None,
        config_path=Path("/nonexistent/config.toml"),
    )
    res = ctrl.run_batch(
        ops=[
            {"op": "polyline", "points": [[10, 10], [80, 10]]},
            {"op": "laser", "points": [[20, 20], [90, 20]]},
            {"op": "box", "from": [100, 100], "to": [200, 200]},
        ],
        abort_event=abort,
    )
    assert res == {"status": "aborted_by_user", "undone_steps": 1}
    # Second abort case: interrupt while box holds modifier 29:1 -> Escape + 0x80 + 29:0
    calls.clear()
    abort.clear()
    box_res = ctrl.run_batch(
        ops=[
            {"op": "polyline", "points": [[10, 10], [80, 10]]},
            {"op": "box", "from": [100, 100], "to": [200, 200]},
        ],
        abort_event=abort,
    )
    assert box_res == {"status": "aborted_by_user", "undone_steps": 1}
    assert ["wtype", "-k", "Escape"] in calls
    assert ["ydotool", "key", "29:0"] in calls
    assert calls.count(["wtype", "-M", "ctrl", "-k", "z", "-m", "ctrl"]) == 1
    assert calls[-1] == ["wayscriber", "--light-draw-off"]


def test_paste_restores_clipboard_and_whiteboard_keeps_focus(tmp_path: Path):
    img_path = tmp_path / "fig.png"
    Image.new("RGB", (60, 40), (10, 20, 30)).save(img_path)
    calls: list[list[str]] = []
    clip_calls: list[tuple[list[str], bytes | None]] = []
    ctrl, _ = _make_controller(calls, overlay_active=False, clip_calls=clip_calls)

    res = ctrl.run_batch(
        board="whiteboard",
        ops=[{"op": "paste", "image": str(img_path), "xy": [400, 300]}],
    )
    assert res["status"] == "ok"
    assert res["board"] == "whiteboard"
    assert ["wtype", "--", "Paste"] in calls
    # Solid whiteboard keeps overlay focused on completion (no --light-draw-off)
    assert ["wayscriber", "--light-draw-off"] not in calls
    # Clipboard backed up, replaced with image/png bytes, then restored cleanly
    assert clip_calls[2][0] == ["wl-copy", "--type", "image/png"]
    assert clip_calls[3] == (["wl-copy", "--type", "text/plain;charset=utf-8"], b"saved clipboard text")


def test_paste_from_existing_visible_overlay_normalizes_before_toggle(tmp_path: Path):
    img_path = tmp_path / "fig.png"
    Image.new("RGB", (60, 40), (10, 20, 30)).save(img_path)
    calls: list[list[str]] = []

    ctrl = WayscriberController(
        exec_cmd=lambda argv, _env: calls.append(argv),
        move_abs=lambda _x, _y, _env: None,
        click_btn=lambda *_a, **_kw: None,
        mark_synthetic=lambda _codes, _ttl: None,
        env_fn=dict,
        error_cls=InputExecutionError,
        is_overlay_active=lambda: True,
        sleep_fn=lambda _dt: None,
        clipboard_runner=lambda argv, **_kw: subprocess.CompletedProcess(argv, 1, stdout=b"", stderr=b""),
    )
    res = ctrl.run_batch(ops=[{"op": "paste", "image": str(img_path), "xy": [300, 300]}])
    assert res["status"] == "ok"
    assert calls[:3] == [["wayscriber", "--light-draw-on"], ["wayscriber", "--light-draw-off"], ["wayscriber", "--light-toggle"]]
    assert ["wtype", "--", "Paste"] in calls
    assert calls[-1] == ["wayscriber", "--light-draw-off"]


def test_style_and_text_ops_use_full_wayscriber_mode():
    calls: list[list[str]] = []
    ctrl, _ = _make_controller(calls, overlay_active=False)

    res = ctrl.run_batch(
        ops=[
            {"op": "style", "color": "yellow"},
            {"op": "text", "xy": [200, 200], "text": "RPC flow"},
        ],
    )
    assert res["status"] == "ok"
    assert calls[0] == ["wayscriber", "--daemon-toggle"]
    assert ["wtype", "-k", "y"] in calls
    assert ["wtype", "-k", "t"] in calls
    assert ["wtype", "--", "RPC flow"] in calls


def test_batch_validates_missing_coords_and_accepts_rect_and_at_aliases():
    import pytest

    calls: list[list[str]] = []
    ctrl, _ = _make_controller(calls, overlay_active=False)

    with pytest.raises(InputExecutionError, match="requires 'from'"):
        ctrl.run_batch(ops=[{"op": "box"}])

    res = ctrl.run_batch(
        ops=[
            {"op": "box", "rect": [100, 100, 200, 200]},
            {"op": "text", "at": [150, 90], "text": "Hi"},
        ],
    )
    assert res["status"] == "ok"
    assert res["ops_executed"] == 2
