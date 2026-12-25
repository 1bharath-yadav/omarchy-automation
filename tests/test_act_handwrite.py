"""Tests for direct-canvas Cursor Intelligence via `oa act handwrite|math` (no Wayscriber overlay)."""

from __future__ import annotations

import argparse
import threading
from unittest.mock import patch

import act_cli
import pytest
from input_exec import InputExecutionError, InputExecutor


def test_input_executor_handwrite_emits_direct_strokes_and_releases_button() -> None:
    calls: list[list[str]] = []
    moves: list[tuple[int, int]] = []

    def _run(argv: list[str], _env: dict[str, str] | None) -> argparse.Namespace:
        calls.append(argv)
        return argparse.Namespace(returncode=0, stdout="", stderr="")

    ex = InputExecutor(run_cmd=_run, move_cursor=lambda x, y: moves.append((x, y)))
    with patch("input_exec.time.sleep"):
        res = ex.execute("handwrite", text="Hi!", box=(100, 120, 320, 90), style="neat", speed="fast")

    assert res["status"] == "ok"
    assert res["stroke_count"] >= 3
    downs = sum(1 for c in calls if "0x40" in c)
    ups = sum(1 for c in calls if "0x80" in c)
    assert downs == res["stroke_count"]
    assert ups == res["stroke_count"]
    assert all(100 <= x <= 420 and 120 <= y <= 210 for x, y in moves)


def test_input_executor_handwrite_abort_releases_button_and_validates_args() -> None:
    calls: list[list[str]] = []
    abort = threading.Event()
    move_count = 0

    def _move(x: int, y: int) -> None:
        nonlocal move_count
        move_count += 1
        if move_count == 3:
            abort.set()

    def _run(argv: list[str], _env: dict[str, str] | None) -> argparse.Namespace:
        calls.append(argv)
        return argparse.Namespace(returncode=0, stdout="", stderr="")

    ex = InputExecutor(run_cmd=_run, move_cursor=_move)
    with patch("input_exec.time.sleep"):
        res = ex.execute("handwrite", text="ABCD", box=(50, 50, 260, 80), abort_event=abort)

    assert res["status"] == "aborted_by_user"
    downs = sum(1 for c in calls if "0x40" in c)
    ups = sum(1 for c in calls if "0x80" in c)
    assert downs == ups

    with pytest.raises(InputExecutionError, match="positive box"):
        ex.execute("handwrite", text="AB", box=(0, 0, 0, 50))
    with pytest.raises(InputExecutionError, match="non-empty text"):
        ex.execute("handwrite", text="   ", box=(0, 0, 100, 50))


def test_act_cli_parses_handwrite_and_math_without_box() -> None:
    captured: list[tuple[str, dict[str, object]]] = []

    def _rpc(method: str, params: dict[str, object], timeout: float = 60.0) -> dict[str, object]:
        captured.append((method, params))
        return {"status": "ok", "stroke_count": 4}

    def _build() -> argparse.ArgumentParser:
        p = argparse.ArgumentParser()
        p.add_argument("--json", action="store_true")
        sub = p.add_subparsers(dest="cmd")

        def _add_target(sp: argparse.ArgumentParser, for_act: bool = False) -> None:
            for flg in ("--target", "--cell", "--xy", "--window", "--frame", "--speed"):
                sp.add_argument(flg)
            for flg in ("--observe", "--expect-change", "--restore-focus"):
                sp.add_argument(flg, action="store_true")
            sp.add_argument("--json", action="store_true", default=argparse.SUPPRESS)

        act_cli.register_act_parser(sub, argparse.ArgumentParser, _add_target)
        return p

    parser = _build()
    args = parser.parse_args(["act", "handwrite", "--text", "ABCD", "--style", "script"])
    rc = act_cli.handle_act(
        args,
        rpc_call_fn=_rpc,
        emit_error_fn=lambda msg, **_: (_ for _ in ()).throw(AssertionError(msg)),
        emit_result_fn=lambda *_a, **_kw: None,
        daemon_err_cls=RuntimeError,
        rpc_err_cls=RuntimeError,
    )
    assert rc == 0
    assert captured[0] == ("act", {"action": "handwrite", "window": None, "frame_id": None, "text": "ABCD", "style": "script", "align": "left"})

    args2 = parser.parse_args(["act", "math", "--latex", "x^2 + 1", "--box", "100,200,300,90"])
    rc2 = act_cli.handle_act(
        args2,
        rpc_call_fn=_rpc,
        emit_error_fn=lambda msg, **_: (_ for _ in ()).throw(AssertionError(msg)),
        emit_result_fn=lambda *_a, **_kw: None,
        daemon_err_cls=RuntimeError,
        rpc_err_cls=RuntimeError,
    )
    assert rc2 == 0
    assert captured[1][1]["action"] == "math"
    assert captured[1][1]["latex"] == "x^2 + 1"
    assert captured[1][1]["box"] == [100.0, 200.0, 300.0, 90.0]

def test_input_executor_draw_shapes_and_svg_path() -> None:
    calls: list[list[str]] = []
    moves: list[tuple[int, int]] = []

    def _run(argv: list[str], _env: dict[str, str] | None) -> argparse.Namespace:
        calls.append(argv)
        return argparse.Namespace(returncode=0, stdout="", stderr="")

    ex = InputExecutor(run_cmd=_run, move_cursor=lambda x, y: moves.append((x, y)))
    with patch("input_exec.time.sleep"):
        r_circle = ex.execute("draw", shape="circle", center=(300, 300), radius=80, speed="fast")
        r_poly = ex.execute("draw", shape="poly", box=(100, 100, 160, 160), sides=6, speed="fast")
        r_path = ex.execute("draw", shape="path", svg_d="M 0 0 L 50 50 M 10 40 Q 25 10 40 40", box=(200, 200, 120, 80), speed="fast")

    assert r_circle == {"status": "ok", "stroke_count": 1}
    assert r_poly == {"status": "ok", "stroke_count": 1}
    assert r_path == {"status": "ok", "stroke_count": 2}
    assert sum(1 for c in calls if "0x40" in c) == sum(1 for c in calls if "0x80" in c) == 4

    with pytest.raises(InputExecutionError, match="unknown draw shape"):
        ex.execute("draw", shape="tesseract", center=(100, 100), radius=50)


def test_act_cli_parses_draw_circle_and_path() -> None:
    captured: list[tuple[str, dict[str, object]]] = []

    def _rpc(method: str, params: dict[str, object], timeout: float = 60.0) -> dict[str, object]:
        captured.append((method, params))
        return {"status": "ok", "stroke_count": 1}

    p = argparse.ArgumentParser()
    p.add_argument("--json", action="store_true")
    sub = p.add_subparsers(dest="cmd")

    def _add_target(sp: argparse.ArgumentParser, for_act: bool = False) -> None:
        for flg in ("--target", "--cell", "--xy", "--window", "--frame", "--speed"):
            sp.add_argument(flg)
        for flg in ("--observe", "--expect-change", "--restore-focus"):
            sp.add_argument(flg, action="store_true")
        sp.add_argument("--json", action="store_true", default=argparse.SUPPRESS)

    act_cli.register_act_parser(sub, argparse.ArgumentParser, _add_target)
    args = p.parse_args(["act", "draw", "--shape", "circle", "--center", "500,400", "--radius", "90"])
    assert act_cli.handle_act(
        args,
        rpc_call_fn=_rpc,
        emit_error_fn=lambda msg, **_: (_ for _ in ()).throw(AssertionError(msg)),
        emit_result_fn=lambda *_a, **_kw: None,
        daemon_err_cls=RuntimeError,
        rpc_err_cls=RuntimeError,
    ) == 0
    assert captured[0][1]["shape"] == "circle"
    assert captured[0][1]["center"] == [500.0, 400.0]
    assert captured[0][1]["radius"] == 90.0

    args2 = p.parse_args(["act", "draw", "--shape", "path", "--d", "M 0 0 L 10 10", "--box", "100,120,200,150"])
    assert act_cli.handle_act(
        args2,
        rpc_call_fn=_rpc,
        emit_error_fn=lambda msg, **_: (_ for _ in ()).throw(AssertionError(msg)),
        emit_result_fn=lambda *_a, **_kw: None,
        daemon_err_cls=RuntimeError,
        rpc_err_cls=RuntimeError,
    ) == 0
    assert captured[1][1]["shape"] == "path"
    assert captured[1][1]["d"] == "M 0 0 L 10 10"
    assert captured[1][1]["box"] == [100.0, 120.0, 200.0, 150.0]

def test_input_executor_draw_full_parity_and_math() -> None:
    calls: list[list[str]] = []

    def _run(argv: list[str], _env: dict[str, str] | None) -> argparse.Namespace:
        calls.append(argv)
        return argparse.Namespace(returncode=0, stdout="", stderr="")

    ex = InputExecutor(run_cmd=_run, move_cursor=lambda _x, _y: None)
    with patch("input_exec.time.sleep"):
        assert ex.execute("draw", shape="arrow", from_xy=(100, 100), to_xy=(260, 180), speed="fast") == {"status": "ok", "stroke_count": 2}
        assert ex.execute("draw", shape="box", box=(80, 80, 120, 90), speed="fast") == {"status": "ok", "stroke_count": 1}
        assert ex.execute("draw", shape="bezier", points=[[0, 0], [50, 80], [100, 0]], speed="fast") == {"status": "ok", "stroke_count": 1}
        assert ex.execute("draw", shape="bezier", points=[[0, 0], [30, 80], [70, -40], [100, 0]], speed="fast") == {"status": "ok", "stroke_count": 1}
        assert ex.execute("draw", shape="pen", points=[[10, 10], [40, 25], [80, 15]], speed="fast") == {"status": "ok", "stroke_count": 1}
        assert ex.execute("draw", shape="poly", points=[[10, 10], [50, 10], [30, 50]], closed=True, speed="fast") == {"status": "ok", "stroke_count": 1}
        r_math = ex.execute("math", latex=r"x^2 + y^2 = r^2", box=(100, 100, 320, 90), speed="fast")
        assert r_math["status"] == "ok" and r_math["stroke_count"] >= 5

    assert sum(1 for c in calls if "0x40" in c) == sum(1 for c in calls if "0x80" in c)


def test_act_cli_parses_draw_points_and_open() -> None:
    captured: list[tuple[str, dict[str, object]]] = []

    def _rpc(method: str, params: dict[str, object], timeout: float = 60.0) -> dict[str, object]:
        captured.append((method, params))
        return {"status": "ok", "stroke_count": 1}

    p = argparse.ArgumentParser()
    p.add_argument("--json", action="store_true")
    sub = p.add_subparsers(dest="cmd")

    def _add_target(sp: argparse.ArgumentParser, for_act: bool = False) -> None:
        for flg in ("--target", "--cell", "--xy", "--window", "--frame", "--speed"):
            sp.add_argument(flg)
        for flg in ("--observe", "--expect-change", "--restore-focus"):
            sp.add_argument(flg, action="store_true")
        sp.add_argument("--json", action="store_true", default=argparse.SUPPRESS)

    act_cli.register_act_parser(sub, argparse.ArgumentParser, _add_target)
    args = p.parse_args(["act", "draw", "--shape", "bezier", "--points", "[[0,0],[40,80],[80,0]]", "--open"])
    assert act_cli.handle_act(
        args,
        rpc_call_fn=_rpc,
        emit_error_fn=lambda msg, **_: (_ for _ in ()).throw(AssertionError(msg)),
        emit_result_fn=lambda *_a, **_kw: None,
        daemon_err_cls=RuntimeError,
        rpc_err_cls=RuntimeError,
    ) == 0
    assert captured[0][1]["shape"] == "bezier"
    assert captured[0][1]["points"] == [[0, 0], [40, 80], [80, 0]]
    assert captured[0][1]["closed"] is False
