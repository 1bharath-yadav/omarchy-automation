"""Unit tests for scripts/focus_guard.py."""

from __future__ import annotations

import numpy as np
from compositor import WindowInfo
from focus_guard import compute_roi_delta, normalize_readback, readback_matches, run_guarded_type
from PIL import Image, ImageDraw


def _win() -> WindowInfo:
    return WindowInfo("0x1", "google-chrome", "Sketchpad", "1", True, 0, 0, 800, 600, 1.0)


class _StubComp:
    def __init__(self, frames: list[Image.Image]) -> None:
        self.frames = frames
        self.idx = 0

    def capture_window_rgb(self, win: WindowInfo) -> np.ndarray:
        cur = self.frames[min(self.idx, len(self.frames) - 1)]
        if self.idx + 1 < len(self.frames):
            self.idx += 1
        return np.asarray(cur.convert("RGB"))


class _StubExec:
    def __init__(self) -> None:
        self.events: list[tuple] = []

    def _build_env(self) -> dict[str, str]:
        return {}

    def _travel_to(self, x: int, y: int, env: dict[str, str], **kw) -> None:
        self.events.append(("move", x, y))

    def _click_btn(self, code: str, env: dict[str, str], **kw) -> None:
        self.events.append(("click", code))

    def click_multi(self, x: int, y: int, count: int, env: dict[str, str]) -> None:
        self.events.append(("click_multi", x, y, count))

    def _paste_text(self, text: str, key: str, env: dict[str, str], abort_event, interrupt_event) -> dict:
        self.events.append(("paste", text, key))
        return {"status": "ok"}

    def execute(self, action: str, **kw) -> dict:
        self.events.append(("exec", action, kw.get("key")))
        return {"status": "ok"}


class _StubOcr:
    def __init__(self, text: str) -> None:
        self.text = text

    def detect(self, image: Image.Image):
        return [((0, 0, 60, 20), self.text, 0.99)] if self.text else []


def test_normalize_and_readback_matches() -> None:
    assert normalize_readback(" 120 px ") == "120"
    assert readback_matches("#3b82f6", ["3B82F6"])[0] is True
    assert readback_matches("#3b82f6", ["#000000"])[0] is False


def test_guarded_type_aborts_on_zero_focus_delta() -> None:
    static = Image.new("RGB", (800, 600), (20, 20, 20))
    comp = _StubComp([static, static])
    ex = _StubExec()
    res = run_guarded_type(
        compositor=comp,
        executor=ex,
        ocr_backend=_StubOcr("#3b82f6"),
        win=_win(),
        target_xy=(200, 200),
        text="#3b82f6",
        select_mode="word",
        submit=True,
        settle_ms=0,
    )
    assert res.status == "focus_mismatch"
    assert res.stage == "focus_delta"
    assert compute_roi_delta(np.asarray(static), np.asarray(static)) == 0.0
    assert not any(ev[0] in ("click_multi", "paste", "exec") for ev in ex.events)


def test_guarded_type_pastes_verifies_and_submits_on_match() -> None:
    before = Image.new("RGB", (800, 600), (40, 40, 40))
    focused = before.copy()
    ImageDraw.Draw(focused).rectangle((150, 185, 250, 215), outline=(255, 220, 60), width=2)
    comp = _StubComp([before, focused, focused])
    ex = _StubExec()
    res = run_guarded_type(
        compositor=comp,
        executor=ex,
        ocr_backend=_StubOcr("#3b82f6"),
        win=_win(),
        target_xy=(200, 200),
        text="#3b82f6",
        select_mode="word",
        submit=True,
        settle_ms=0,
    )
    assert res.status == "ok"
    assert res.stage == "done"
    assert ("click_multi", 200, 200, 2) in ex.events
    assert ("paste", "#3b82f6", "Ctrl+v") in ex.events
    assert ("exec", "press", "Return") in ex.events


def test_guarded_type_halts_before_submit_on_readback_mismatch() -> None:
    before = Image.new("RGB", (800, 600), (40, 40, 40))
    focused = before.copy()
    ImageDraw.Draw(focused).rectangle((150, 185, 250, 215), outline=(255, 220, 60), width=2)
    comp = _StubComp([before, focused, focused])
    ex = _StubExec()
    res = run_guarded_type(
        compositor=comp,
        executor=ex,
        ocr_backend=_StubOcr("#000000"),
        win=_win(),
        target_xy=(200, 200),
        text="#3b82f6",
        select_mode="all",
        submit=True,
        settle_ms=0,
    )
    assert res.status == "focus_mismatch"
    assert res.stage == "readback"
    assert res.observed_text == "#000000"
    assert ("click_multi", 200, 200, 3) in ex.events
    assert not any(ev[0] == "exec" for ev in ex.events)
