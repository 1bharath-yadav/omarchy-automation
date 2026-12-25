"""Unit tests for Slice 1 Cursor Intelligence: SVG fonts, handwrite, adaptive Beziers, socket, rollback."""

from __future__ import annotations

import socket
import struct
import threading
from pathlib import Path
from typing import Any

import pytest
from annotate_geom import flatten_cubic_adaptive, flatten_quad_adaptive, parse_svg_path
from annotate_handwrite import get_style_font, layout_handwriting
from annotate_wayscriber import WayscriberController
from ydotool_socket import BTN_LEFT, EV_KEY, EV_REL, EV_SYN, REL_X, REL_Y, YdotooldClient


def test_relief_font_missing_horiz_adv_x_falls_back_to_default() -> None:
    font = get_style_font("tech")
    for ch in ("I", "|"):
        g = font.glyphs[ch]
        assert g.advance == pytest.approx(font.default_advance)
        assert g.advance > 0
        assert g.subpaths


def test_all_three_bundled_fonts_cover_ascii_and_flip_y() -> None:
    for style in ("tech", "neat", "script"):
        f = get_style_font(style)
        for ch in "ABab09.,!?()[]{}+-*/=_<>:;\"'\\|~@#$%^&":
            assert ch in f.glyphs, f"{style} missing {ch!r}"
        # Simple stroke box [100, 100, 400, 80] must land strictly in screen coords.
        sps = layout_handwriting("Hi!", (100, 100, 400, 80), style=style, seed=7)
        assert len(sps) >= 3
        for sp in sps:
            for x, y in sp:
                assert 80.0 <= x <= 520.0
                assert 75.0 <= y <= 205.0


def test_handwrite_tech_deterministic_vs_neat_script_variation() -> None:
    s1 = layout_handwriting("Merge step", (100, 100, 420, 80), style="tech", seed=1)
    s2 = layout_handwriting("Merge step", (100, 100, 420, 80), style="tech", seed=99)
    assert s1 == s2

    n1 = layout_handwriting("Merge step", (100, 100, 420, 80), style="neat", seed=1)
    n2 = layout_handwriting("Merge step", (100, 100, 420, 80), style="neat", seed=99)
    assert n1 != n2

    # Multi-line wrap fits vertically inside requested box height.
    wrapped = layout_handwriting("alpha beta gamma delta epsilon zeta", (50, 50, 260, 120), style="neat", align="center")
    assert len(wrapped) >= 15
    ys = [pt[1] for sp in wrapped for pt in sp]
    assert min(ys) >= 40.0 and max(ys) <= 180.0


def test_adaptive_bezier_flattening() -> None:
    # Straight line collapses to just endpoint (1 segment).
    pts_line = flatten_cubic_adaptive((0, 0), (33, 0), (66, 0), (100, 0), flatness_px=0.35)
    assert pts_line == [(100, 0)]
    # Curved cubic subdivides into multiple points ending at p3.
    pts_curve = flatten_cubic_adaptive((0, 0), (0, 100), (100, 100), (100, 0), flatness_px=0.35)
    assert len(pts_curve) >= 8 and pts_curve[-1] == (100, 0)
    pts_quad = flatten_quad_adaptive((0, 0), (50, 80), (100, 0), flatness_px=0.35)
    assert len(pts_quad) >= 4 and pts_quad[-1] == (100, 0)
    sps = parse_svg_path("M 0 0 C 0 50 50 50 50 0 Z", adaptive=True, flatness_px=0.5)
    assert len(sps) == 1 and sps[0][-1] == (0.0, 0.0)


def test_ydotoold_socket_binary_framing(tmp_path: Path) -> None:
    sock_path = tmp_path / "yd.sock"
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    srv.bind(str(sock_path))
    srv.settimeout(1.0)
    received: list[tuple[int, int, int]] = []

    def _drain() -> None:
        while len(received) < 13:
            try:
                data = srv.recv(64)
            except OSError:
                break
            if len(data) == 24:
                _s, _u, t, c, v = struct.unpack("qqHHi", data)
                received.append((t, c, v))

    th = threading.Thread(target=_drain, daemon=True)
    th.start()
    try:
        cli = YdotooldClient(sock_path)
        cli.move_abs(100, 200)
        cli.move_abs(120, 210)
        cli.click_hex("0x40")
        cli.click_hex("0x80")
        th.join(timeout=1.0)
        cli.close()
    finally:
        srv.close()

    assert (EV_REL, REL_X, 20) in received
    assert (EV_REL, REL_Y, 10) in received
    assert (EV_KEY, BTN_LEFT, 1) in received
    assert (EV_KEY, BTN_LEFT, 0) in received
    assert (EV_SYN, 0, 0) in received


def test_wayscriber_settle_dot_and_clear_rollback() -> None:
    events: list[tuple[str, Any]] = []
    sleeps: list[float] = []
    abort = threading.Event()
    strokes_seen = 0

    def _exec(argv: list[str], _env: dict[str, str]) -> None:
        events.append(("exec", list(argv)))

    def _move(x: int, y: int, _env: dict[str, str]) -> None:
        events.append(("move", (x, y)))

    def _click(code_hex: str, _env: dict[str, str], **_kw: Any) -> None:
        nonlocal strokes_seen
        events.append(("click", code_hex))
        if code_hex == "0x80":
            strokes_seen += 1
            if strokes_seen == 17:
                abort.set()

    ctrl = WayscriberController(
        exec_cmd=_exec,
        move_abs=_move,
        click_btn=_click,
        mark_synthetic=lambda *_a, **_k: None,
        env_fn=dict,
        error_cls=RuntimeError,
        sleep_fn=lambda s: sleeps.append(s),
        fast_socket=True,
    )

    # Normal single-point dot holds 16ms on fast socket.
    events.clear()
    sleeps.clear()
    ctrl._stream_stroke({"drag_held": False, "held_mods": []}, [(50.0, 60.0)], speed="fast", duration_ms=None, jitter_px=0.0, mod_codes=[], env={}, abort_event=None)
    assert ("click", "0x40") in events and ("click", "0x80") in events
    assert 0.016 in sleeps

    # Normal multi-stroke pen batch reports stroke_count == committed_undos.
    events.clear()
    three_strokes = [{"op": "pen", "points": [[100 + i * 30, 100], [120 + i * 30, 140]]} for i in range(3)]
    res = ctrl.run_batch(ops=three_strokes, board="transparent")
    assert res["status"] == "ok"
    assert res["stroke_count"] == res["committed_undos"] == 3

    # Abort after >15 strokes on clean canvas issues single atomic Clear instead of 17 Ctrl+Zs.
    events.clear()
    strokes_seen = 0
    abort.clear()
    many_strokes = [{"op": "pen", "points": [[100 + i * 20, 100], [110 + i * 20, 140]]} for i in range(20)]
    res_ab = ctrl.run_batch(
        ops=many_strokes,
        board="transparent",
        abort_event=abort,
    )
    assert res_ab["status"] == "aborted_by_user"
    execs = [payload for kind, payload in events if kind == "exec"]
    assert ["wtype", "-k", "e"] in execs
    assert sum(1 for cmd in execs if "z" in cmd) == 0


def test_circle_op_draws_closed_arc_without_tab_modifier() -> None:
    events: list[tuple[str, Any]] = []
    moves: list[tuple[int, int]] = []

    ctrl = WayscriberController(
        exec_cmd=lambda argv, _env: events.append(("exec", list(argv))),
        move_abs=lambda x, y, _env: moves.append((x, y)),
        click_btn=lambda code_hex, _env, **_k: events.append(("click", code_hex)),
        mark_synthetic=lambda *_a, **_k: None,
        env_fn=dict,
        error_cls=RuntimeError,
        sleep_fn=lambda _s: None,
        fast_socket=True,
    )
    res = ctrl.run_batch(ops=[{"op": "circle", "from": [100, 100], "to": [140, 140]}], board="transparent")
    assert res["status"] == "ok"
    assert res["stroke_count"] == 1
    assert not any("15:1" in cmd for kind, cmd in events if kind == "exec")
    assert len(moves) >= 12
    assert moves[0] == moves[-1]
    assert min(x for x, _ in moves) == pytest.approx(100, abs=2)
    assert max(x for x, _ in moves) == pytest.approx(140, abs=2)
