from __future__ import annotations

import subprocess
import threading

import pytest
from compositor import (
    WindowInfo,
    image_px_to_logical,
    logical_to_image_px,
    parse_monitors,
    parse_windows,
)
from input_exec import (
    InputExecutionError,
    InputExecutor,
    translate_wtype_chord,
    verify_window_bounds,
    ydotool_env,
)


def test_monitor_scale_conversion_for_fractional_hidpi():
    mons = parse_monitors([{"name": "eDP-1", "x": 0, "y": 0, "width": 1920, "height": 1080, "scale": 1.25, "focused": True}])
    wins = parse_windows(
        [{"address": "0xabc", "class": "kitty", "title": "zsh", "workspace": {"name": "1"}, "at": [100, 50], "size": [800, 600], "mapped": True}],
        mons,
        active_addr="0xabc",
    )
    assert len(wins) == 1
    win = wins[0]
    assert win.scale == 1.25
    assert win.focused is True

    # Captured grim image for 800x600 logical window at 1.25 scale is 1000x750 px.
    lx, ly = image_px_to_logical(500, 375, win, img_size=(1000, 750))
    assert (lx, ly) == (500, 350)
    assert logical_to_image_px(500, 350, win) == (500, 375)


def test_verify_window_bounds_tolerance_and_stale_error():
    win = WindowInfo("0x1", "kitty", "zsh", "1", True, 100, 100, 800, 600, 1.25)
    assert verify_window_bounds([win], "0x1", (102, 98, 800, 600), tolerance_px=4) == win
    with pytest.raises(InputExecutionError) as exc:
        verify_window_bounds([win], "0x1", (120, 100, 800, 600), tolerance_px=4)
    assert exc.value.code == "stale_window"
    with pytest.raises(InputExecutionError):
        verify_window_bounds([win], "0xmissing", None)


def test_translate_wtype_chord():
    assert translate_wtype_chord("Ctrl+Shift+C") == ["wtype", "-M", "ctrl", "-M", "shift", "-k", "c", "-m", "shift", "-m", "ctrl"]
    assert translate_wtype_chord("Super+Enter") == ["wtype", "-M", "win", "-k", "Return", "-m", "win"]
    assert translate_wtype_chord("Escape") == ["wtype", "-k", "Escape"]
    with pytest.raises(ValueError):
        translate_wtype_chord("Ctrl+Shift")


def test_ydotool_scroll_uses_mousemove_wheel_and_socket_env(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("YDOTOOL_SOCKET", raising=False)
    monkeypatch.setenv("XDG_RUNTIME_DIR", "/run/user/1000")
    assert ydotool_env()["YDOTOOL_SOCKET"] == "/run/user/1000/.ydotool_socket"

    calls: list[list[str]] = []

    def fake_run(argv, env):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    exec_ = InputExecutor(run_cmd=fake_run)
    res = exec_.execute("scroll", target_xy=(200, 300), direction="down", steps=5)
    assert res == {"status": "ok"}
    assert calls == [
        ["ydotool", "mousemove", "--absolute", "--", "200", "300"],
        ["ydotool", "mousemove", "-w", "--", "0", "-5"],
    ]


def test_drag_abort_always_releases_mouse_button():
    calls: list[list[str]] = []
    abort = threading.Event()

    def fake_run(argv, env):
        calls.append(argv)
        if argv == ["ydotool", "click", "0x40"]:
            abort.set()
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    exec_ = InputExecutor(run_cmd=fake_run)
    res = exec_.execute("drag", from_xy=(10, 10), to_xy=(200, 200), abort_event=abort)
    assert res == {"status": "aborted_by_user"}
    assert calls[-1] == ["ydotool", "click", "0x80"]


def test_drag_failure_still_attempts_button_release():
    calls: list[list[str]] = []

    def fake_run(argv, env):
        calls.append(argv)
        if len(calls) == 3:  # first mid-drag mousemove fails
            return subprocess.CompletedProcess(argv, 1, stdout="", stderr="boom")
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    exec_ = InputExecutor(run_cmd=fake_run)
    with pytest.raises(InputExecutionError):
        exec_.execute("drag", from_xy=(10, 10), to_xy=(200, 200))
    assert calls[-1] == ["ydotool", "click", "0x80"]


def test_annotate_wayscriber_releases_modifiers_and_passthrough():
    calls: list[list[str]] = []

    def fake_run(argv, env):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    exec_ = InputExecutor(run_cmd=fake_run)
    res = exec_.annotate_wayscriber("box", from_xy=(100, 100), to_xy=(220, 160))
    assert res == {"status": "ok", "shape": "box"}
    assert calls[0] == ["wayscriber", "--light-draw-on"]
    assert ["ydotool", "key", "29:1"] in calls
    assert calls[-2] == ["ydotool", "key", "29:0"]
    assert calls[-1] == ["wayscriber", "--light-draw-off"]

    calls.clear()
    assert exec_.annotate_wayscriber("text", from_xy=(150, 120), text="Look here") == {"status": "ok", "shape": "text"}
    assert ["wtype", "-k", "t"] in calls
    assert ["wtype", "--", "Look here"] in calls
    assert calls[-1] == ["wayscriber", "--light-draw-off"]

    calls.clear()
    hidden = InputExecutor(run_cmd=fake_run, is_overlay_active=lambda: False)
    assert hidden.annotate_wayscriber("hide") == {"status": "ok", "shape": "hide"}
    assert calls == [["wayscriber", "--light-draw-off"]]


def test_paste_and_formula_type_use_clipboard_and_restore():
    calls: list[list[str]] = []
    clip_calls: list[tuple[list[str], bytes | None]] = []

    def fake_run(argv, env):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    def fake_clip(argv, **kwargs):
        clip_calls.append((list(argv), kwargs.get("input")))
        if argv == ["wl-paste", "--list-types"]:
            return subprocess.CompletedProcess(argv, 0, stdout=b"text/plain\n", stderr=b"")
        if argv[:2] == ["wl-paste", "--no-newline"]:
            return subprocess.CompletedProcess(argv, 0, stdout=b"prev-clip", stderr=b"")
        return subprocess.CompletedProcess(argv, 0, stdout=b"", stderr=b"")

    exec_ = InputExecutor(run_cmd=fake_run, clipboard_runner=fake_clip)
    res = exec_.execute("paste", target_xy=(120, 80), text=" north ")
    assert res == {"status": "ok"}
    assert calls[0] == ["ydotool", "mousemove", "--absolute", "--", "120", "80"]
    assert calls[1] == ["ydotool", "click", "0xC0"]
    assert calls[2] == ["wtype", "-M", "ctrl", "-k", "v", "-m", "ctrl"]
    assert clip_calls[2] == (["wl-copy", "--type", "text/plain;charset=utf-8"], b" north ")
    assert clip_calls[-1] == (["wl-copy", "--type", "text/plain"], b"prev-clip")

    calls.clear()
    clip_calls.clear()
    assert exec_.execute("type", text="=IF(OR(ISBLANK(E2),E2<0),ROUND(D2*0.6,0),MAX(0,E2))") == {"status": "ok"}
    assert ["wtype", "-M", "ctrl", "-k", "v", "-m", "ctrl"] in calls
    assert any(args[:2] == ["wl-copy", "--type"] and b"=IF(" in (payload or b"") for args, payload in clip_calls)

    calls.clear()
    assert exec_.execute("type", text="plain") == {"status": "ok"}
    assert calls == [["wtype", "--", "plain"]]


def test_drag_interrupt_releases_button_and_marks_post_move_synthetic():
    calls: list[list[str]] = []
    events: list[tuple[str, object]] = []
    interrupt = threading.Event()

    def fake_run(argv, env):
        calls.append(argv)
        events.append(("cmd", list(argv)))
        if argv == ["ydotool", "click", "0x40"]:
            interrupt.set()
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    exec_ = InputExecutor(
        run_cmd=fake_run,
        on_cursor_move=lambda pos: events.append(("cursor", pos)),
        on_synthetic_keys=lambda codes, ttl: events.append(("synth", list(codes))),
    )
    res = exec_.execute("drag", from_xy=(10, 10), to_xy=(200, 200), interrupt_event=interrupt)
    assert res == {"status": "interrupted_by_user"}
    assert calls[-1] == ["ydotool", "click", "0x80"]
    # Expected cursor update recorded after mousemove completes
    mv_idx = next(i for i, e in enumerate(events) if e[0] == "cmd" and e[1][:2] == ["ydotool", "mousemove"])
    cur_idx = next(i for i, e in enumerate(events) if e[0] == "cursor")
    assert cur_idx > mv_idx

    events.clear()
    assert exec_.execute("press", key="Ctrl+n") == {"status": "ok"}
    assert any(e[0] == "synth" and 29 in e[1] and 49 in e[1] for e in events)
    assert any(e[0] == "cmd" and e[1] == ["ydotool", "key", "-d", "12", "29:1", "49:1", "49:0", "29:0"] for e in events)

    from input_exec import translate_ydotool_chord
    assert translate_ydotool_chord("ALT+A") == ["ydotool", "key", "-d", "12", "56:1", "30:1", "30:0", "56:0"]

    # Scoped synthetic codes for literal typing must NOT blanket-mask unrelated keys like 'k' (37)
    events.clear()
    assert exec_.execute("type", text="hi") == {"status": "ok"}
    synth_codes = [c for kind, payload in events if kind == "synth" for c in payload]
    assert 35 in synth_codes and 23 in synth_codes  # h=35, i=23
    assert 37 not in synth_codes  # 'k' stays unmasked


def test_action_speed_presets_and_mid_travel_interrupt():
    import pytest
    from input_exec import InputExecutionError

    moves: list[tuple[int, int]] = []
    cmds: list[list[str]] = []

    def fake_run(argv, _env):
        cmds.append(list(argv))
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    exec_ = InputExecutor(
        run_cmd=fake_run,
        move_cursor=lambda x, y: moves.append((x, y)),
        cursor_fn=lambda: (20, 20),
    )

    assert exec_.execute("click", target_xy=(400, 300), speed="fast") == {"status": "ok"}
    assert moves == [(400, 300)]

    moves.clear()
    assert exec_.execute("click", target_xy=(500, 320), speed="balanced") == {"status": "ok"}
    assert len(moves) >= 8
    assert moves[-1] == (500, 320)

    moves.clear()
    cmds.clear()
    assert exec_.execute("drag", from_xy=(100, 100), to_xy=(420, 220), speed="deliberate") == {"status": "ok"}
    assert len(moves) >= 20
    assert moves[-1] == (420, 220)
    assert ["ydotool", "click", "0x40"] in cmds and ["ydotool", "click", "0x80"] in cmds

    # Interrupt mid-drag must release mouse button cleanly
    interrupt_ev = threading.Event()
    cmds.clear()
    moves.clear()

    def abort_after_drag_steps(x: int, y: int) -> None:
        moves.append((x, y))
        if ["ydotool", "click", "0x40"] in cmds and len(moves) >= 4:
            interrupt_ev.set()

    exec_int = InputExecutor(
        run_cmd=fake_run,
        move_cursor=abort_after_drag_steps,
        cursor_fn=lambda: (100, 100),
    )
    res = exec_int.execute("drag", from_xy=(100, 100), to_xy=(420, 220), speed="deliberate", interrupt_event=interrupt_ev)
    assert res == {"status": "interrupted_by_user"}
    assert ["ydotool", "click", "0x40"] in cmds and ["ydotool", "click", "0x80"] in cmds

    with pytest.raises(InputExecutionError):
        exec_.execute("click", target_xy=(100, 100), speed="warp9")


def test_typing_cadence_passes_wtype_delay_and_scales_synthetic_ttl():
    cmds: list[list[str]] = []
    ttls: list[float] = []

    exec_ = InputExecutor(
        run_cmd=lambda argv, _e: cmds.append(list(argv)) or subprocess.CompletedProcess(argv, 0, "", ""),
        on_synthetic_keys=lambda _codes, ttl: ttls.append(ttl),
    )

    assert exec_.execute("type", text="hello", speed="fast") == {"status": "ok"}
    assert cmds[-1] == ["wtype", "--", "hello"]

    assert exec_.execute("type", text="hello", speed="balanced") == {"status": "ok"}
    assert cmds[-1] == ["wtype", "-d", "18", "--", "hello"]

    assert exec_.execute("type", text="hello world!", speed="deliberate") == {"status": "ok"}
    assert cmds[-1] == ["wtype", "-d", "42", "--", "hello world!"]
    assert ttls[-1] > 0.8
