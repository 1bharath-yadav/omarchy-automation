"""Unit tests for Slice 2 single-stroke math layout (`scripts/annotate_math.py`)."""

from __future__ import annotations

import builtins
from typing import Any

import pytest
from annotate_math import MissingMathDependencyError, compile_vector_parse, layout_math
from annotate_wayscriber import WayscriberController


def test_compile_vector_parse_glyphs_bars_and_alignment() -> None:
    # Synthetic Y-up mathtext output for: sqrt(pi) / 2
    glyphs = [
        (None, 24.0, ord("√"), 0, 0.0, 8.0),
        (None, 24.0, ord("π"), 0, 14.0, 8.5),
        (None, 24.0, ord("2"), 0, 7.0, -10.0),
    ]
    rects = [
        (12.0, 24.0, 16.0, 1.2),  # sqrt overbar (horizontal -> single stroke)
        (0.0, 5.0, 28.0, 1.5),    # fraction bar (horizontal -> single stroke)
        (40.0, -10.0, 1.2, 30.0), # vertical stem (vertical -> single stroke)
    ]
    strokes = compile_vector_parse(glyphs, rects, (100, 100, 320, 140), style="tech", align="center")
    # 1(sqrt) + 3(pi) + 1(2) + 3(rects) = 8 open strokes
    assert len(strokes) == 8
    xs = [pt[0] for sp in strokes for pt in sp]
    ys = [pt[1] for sp in strokes for pt in sp]
    assert min(xs) >= 99.0 and max(xs) <= 421.0
    assert min(ys) >= 99.0 and max(ys) <= 241.0

    # Left alignment shifts strokes flush to box left edge.
    left_s = compile_vector_parse(glyphs, rects, (100, 100, 320, 140), style="tech", align="left")
    assert min(pt[0] for sp in left_s for pt in sp) == pytest.approx(100.0, abs=0.5)


def test_layout_math_missing_matplotlib_error(monkeypatch: pytest.MonkeyPatch) -> None:
    real_import = builtins.__import__

    def _fake_import(name: str, *args: Any, **kwargs: Any) -> Any:
        if name.startswith("matplotlib"):
            raise ImportError("no matplotlib")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", _fake_import)
    with pytest.raises(MissingMathDependencyError, match="uv sync --extra math"):
        layout_math(r"x^2", (0, 0, 200, 80))

    # WayscriberController translates MissingMathDependencyError into explicit error code.
    class _Err(Exception):
        def __init__(self, code: str, msg: str) -> None:
            super().__init__(msg)
            self.code = code

    ctrl = WayscriberController(
        exec_cmd=lambda *_a: None,
        move_abs=lambda *_a: None,
        click_btn=lambda *_a, **_k: None,
        mark_synthetic=lambda *_a, **_k: None,
        env_fn=dict,
        error_cls=_Err,
    )
    with pytest.raises(_Err) as exc_info:
        ctrl.run_batch(ops=[{"op": "math", "latex": "x^2", "box": [10, 10, 200, 80]}], board="transparent")
    assert exc_info.value.code == "missing_optional_dependency"


def test_layout_math_with_real_matplotlib_when_available() -> None:
    pytest.importorskip("matplotlib")
    sps = layout_math(r"\int_0^\infty e^{-x^2} dx = \frac{\sqrt{\pi}}{2}", (100, 100, 500, 150), style="tech")
    assert len(sps) >= 12
    xs = [pt[0] for sp in sps for pt in sp]
    ys = [pt[1] for sp in sps for pt in sp]
    assert min(xs) >= 99.0 and max(xs) <= 601.0
    assert min(ys) >= 99.0 and max(ys) <= 251.0
