"""4-stage focus-guarded text entry for web canvas apps without AT-SPI or CDP."""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import Any

import numpy as np
from compositor import WindowInfo, logical_to_image_px
from PIL import Image

DEFAULT_ROI_SIZE = (120, 40)
DEFAULT_SETTLE_MS = 200
DEFAULT_DELTA_THRESH = 2.0
_WS_RE = re.compile(r"\s+")
_UNIT_SUFFIX_RE = re.compile(r"(px|em|rem|%|deg)$", re.IGNORECASE)


@dataclass(frozen=True)
class FocusGuardResult:
    status: str  # "ok" | "focus_mismatch" | "aborted_by_user" | "interrupted_by_user"
    stage: str   # "pre_click" | "focus_delta" | "readback" | "done"
    expected: str
    observed_text: str = ""
    roi_delta: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "status": self.status,
            "stage": self.stage,
            "expected": self.expected,
            "roi_delta": round(self.roi_delta, 2),
        }
        if self.observed_text:
            out["observed_text"] = self.observed_text
        return out


def crop_logical_roi(
    frame: Any,
    win: WindowInfo,
    center_xy: tuple[int, int],
    *,
    size: tuple[int, int] = DEFAULT_ROI_SIZE,
) -> np.ndarray:
    """Crop a logical (w, h) ROI centered on center_xy from a captured RGB frame."""
    rgb = frame if isinstance(frame, np.ndarray) else np.asarray(frame.convert("RGB"))
    fh, fw = rgb.shape[:2]
    cx, cy = logical_to_image_px(center_xy[0], center_xy[1], win)
    hw = max(8, round((size[0] / 2.0) * win.scale))
    hh = max(6, round((size[1] / 2.0) * win.scale))
    x1 = max(0, min(fw - 1, cx - hw))
    y1 = max(0, min(fh - 1, cy - hh))
    x2 = max(x1 + 1, min(fw, cx + hw))
    y2 = max(y1 + 1, min(fh, cy + hh))
    return np.ascontiguousarray(rgb[y1:y2, x1:x2])


def compute_roi_delta(before: np.ndarray, after: np.ndarray) -> float:
    """Mean absolute grayscale pixel delta between two equal-sized ROI crops."""
    if before.shape != after.shape or before.size == 0:
        return 0.0
    g1 = before.astype(np.float32).mean(axis=2) if before.ndim == 3 else before.astype(np.float32)
    g2 = after.astype(np.float32).mean(axis=2) if after.ndim == 3 else after.astype(np.float32)
    return float(np.mean(np.abs(g2 - g1)))


def normalize_readback(text: str) -> str:
    """Normalize OCR text for tolerant hex/numeric matching (case-insensitive, trims spaces/units)."""
    cleaned = _WS_RE.sub("", text.strip()).lower()
    cleaned = _UNIT_SUFFIX_RE.sub("", cleaned)
    return cleaned


def readback_matches(expected: str, observed_parts: list[str]) -> tuple[bool, str]:
    joined = " ".join(p.strip() for p in observed_parts if p.strip())
    exp_norm = normalize_readback(expected)
    obs_norm = normalize_readback(joined)
    if not exp_norm:
        return True, joined
    if exp_norm in obs_norm:
        return True, joined
    # Allow missing leading '#' on OCR hex readbacks (e.g. "3b82f6" matching "#3b82f6").
    exp_no_hash = exp_norm.lstrip("#")
    if exp_no_hash and exp_no_hash in obs_norm.lstrip("#"):
        return True, joined
    return False, joined


def _grab_rgb(compositor: Any, win: WindowInfo) -> Any:
    fn = getattr(compositor, "capture_window_rgb", None)
    return fn(win) if callable(fn) else compositor.capture_window(win)


def run_guarded_type(
    *,
    compositor: Any,
    executor: Any,
    ocr_backend: Any,
    win: WindowInfo,
    target_xy: tuple[int, int],
    text: str,
    select_mode: str = "all",
    submit: bool = False,
    speed: str = "balanced",
    settle_ms: int = DEFAULT_SETTLE_MS,
    delta_thresh: float = DEFAULT_DELTA_THRESH,
    roi_size: tuple[int, int] = DEFAULT_ROI_SIZE,
    abort_event: Any = None,
    interrupt_event: Any = None,
) -> FocusGuardResult:
    """Run focus-delta gate, double/triple-click selection, atomic paste, and OCR readback."""
    env = executor._build_env() if hasattr(executor, "_build_env") else {}

    # Stage 1: pre-click ROI snapshot.
    before_roi = crop_logical_roi(_grab_rgb(compositor, win), win, target_xy, size=roi_size)

    # Stage 2: click target, settle for CSS/focus transition, and verify pixel delta.
    if stop := executor._travel_to(target_xy[0], target_xy[1], env, speed=speed, abort_event=abort_event, interrupt_event=interrupt_event):
        return FocusGuardResult(status=stop, stage="pre_click", expected=text)
    executor._click_btn("0xC0", env)
    if settle_ms > 0:
        time.sleep(settle_ms / 1000.0)
    after_click_roi = crop_logical_roi(_grab_rgb(compositor, win), win, target_xy, size=roi_size)
    delta = compute_roi_delta(before_roi, after_click_roi)
    if delta < delta_thresh:
        return FocusGuardResult(status="focus_mismatch", stage="focus_delta", expected=text, roi_delta=delta)

    # Stage 3: scoped pointer selection (never Ctrl+a) + atomic clipboard paste with restore.
    clicks = 2 if select_mode == "word" else 3
    executor.click_multi(target_xy[0], target_xy[1], clicks, env)
    time.sleep(0.06)
    paste_res = executor._paste_text(text, "Ctrl+v", env, abort_event, interrupt_event)
    if paste_res.get("status") != "ok":
        return FocusGuardResult(status=str(paste_res.get("status")), stage="focus_delta", expected=text, roi_delta=delta)

    # Stage 4: post-paste RapidOCR readback on the small ROI crop.
    post_roi = crop_logical_roi(_grab_rgb(compositor, win), win, target_xy, size=roi_size)
    ocr_items = ocr_backend.detect(Image.fromarray(post_roi, mode="RGB"))
    matched, observed = readback_matches(text, [str(item[1]) for item in ocr_items])
    if not matched:
        return FocusGuardResult(
            status="focus_mismatch",
            stage="readback",
            expected=text,
            observed_text=observed,
            roi_delta=delta,
        )

    if submit:
        executor.execute("press", key="Return", speed=speed, abort_event=abort_event, interrupt_event=interrupt_event)
    return FocusGuardResult(status="ok", stage="done", expected=text, observed_text=observed, roi_delta=delta)
