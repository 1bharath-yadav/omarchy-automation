"""Unit tests for scripts/frame_stream.py and scripts/capture_client.py."""

from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np
from capture_client import GrimCaptureClient, native_capture_binary
from frame_stream import RingBuffer, StreamConfig, load_stream_config, sample_with_sandwich_privacy
from safety import PrivacyVerdict


def _solid_frame(color: tuple[int, int, int], *, h: int = 360, w: int = 640) -> np.ndarray:
    arr = np.empty((h, w, 3), dtype=np.uint8)
    arr[:, :] = color
    return arr


def test_stream_config_clamps_bounds() -> None:
    cfg = load_stream_config({
        "stream": {
            "enabled": True,
            "fps": 99.0,
            "max_keyframes": 1,
            "ttl_sec": 0.1,
            "max_memory_mb": 1,
            "history_scale": "800x450",
            "history_format": "webp",
            "history_quality": 100,
            "strip_grid": "2x3",
        }
    })
    assert cfg.enabled is True
    assert cfg.fps == 4.0
    assert cfg.max_keyframes == 2
    assert cfg.ttl_sec == 1.0
    assert cfg.max_memory_mb == 4.0
    assert cfg.history_scale == (800, 450)
    assert cfg.history_format == "webp"
    assert cfg.history_quality == 90
    assert cfg.strip_grid == "2x3"


def test_rle_deduplication_and_memory_cap() -> None:
    now = [100.0]
    buf = RingBuffer(StreamConfig(enabled=True, max_keyframes=5, ttl_sec=30.0, max_memory_mb=4.0), clock=lambda: now[0])
    f1 = _solid_frame((30, 60, 90))
    assert buf.push_frame(f1, window_address="0x1") is True
    for _ in range(9):
        now[0] += 0.5
        assert buf.push_frame(f1, window_address="0x1") is False
    st = buf.status()
    assert st["keyframes"] == 1
    tl = buf.timeline(last_sec=10.0)
    assert tl[0]["type"] == "keyframe"
    assert tl[0]["duration_ms"] == 4500.0

    # A single-tile cursor blink (<= min_diff_tiles=1) must deduplicate cleanly
    blink = f1.copy()
    blink[0:20, 0:20] = (255, 255, 255)
    now[0] += 0.5
    assert buf.push_frame(blink, window_address="0x1") is False
    assert buf.status()["keyframes"] == 1

    # Pushing > max_keyframes distinct frames evicts oldest
    for i in range(8):
        now[0] += 0.5
        f = _solid_frame((i * 30 % 255, 80, 140))
        buf.push_frame(f, window_address="0x1")
    assert buf.status()["keyframes"] <= 5
    assert buf.status()["memory_mb"] <= 4.0


def test_sandwich_privacy_drops_and_preserves_prior_history() -> None:
    now = [10.0]
    buf = RingBuffer(StreamConfig(enabled=True), clock=lambda: now[0])
    f_ok = _solid_frame((40, 120, 40))
    assert sample_with_sandwich_privacy(lambda: f_ok, lambda: PrivacyVerdict("allow"), buf, window_address="0x1") == "stored"

    # Denied on post-check drops the frame and records privacy_gap without wiping f_ok
    verdicts = iter([PrivacyVerdict("allow"), PrivacyVerdict("deny", reason="app:1password")])
    now[0] += 0.5
    res = sample_with_sandwich_privacy(lambda: _solid_frame((250, 0, 0)), lambda: next(verdicts), buf, window_address="0x1")
    assert res == "privacy_gap"
    assert buf.status()["keyframes"] == 1
    assert buf.status()["privacy_gaps"] == 1

    # Mask verdict zeroes rect before insertion
    now[0] += 0.5
    res2 = sample_with_sandwich_privacy(
        lambda: _solid_frame((200, 200, 200)),
        lambda: PrivacyVerdict("mask", mask_rects=((0, 0, 100, 100),), redacted_windows=("keepassxc:app:keepassxc",)),
        buf,
        window_address="0x1",
    )
    assert res2 == "stored"
    latest = buf.latest_if_fresh()
    assert latest is not None
    assert int(latest.rgb[10, 10].sum()) == 0
    assert int(latest.rgb[300, 300].sum()) == 600


def test_contact_sheet_2x2_and_2x3_dimensions_and_bracket(tmp_path: Path) -> None:
    now = [1.0]
    buf = RingBuffer(StreamConfig(enabled=True), clock=lambda: now[0])
    for i in range(4):
        now[0] = 1.0 + i * 1.5
        buf.push_frame(_solid_frame((40 + i * 40, 80, 180)), window_address="0x1")
    out_jpg = tmp_path / "strip.jpg"
    data, meta = buf.render_contact_sheet(last_sec=10.0, grid="2x2", out_path=out_jpg)
    assert out_jpg.is_file() and len(data) == out_jpg.stat().st_size
    decoded = cv2.imdecode(np.frombuffer(data, dtype=np.uint8), cv2.IMREAD_COLOR)
    assert decoded is not None
    assert decoded.shape[:2] == (720, 1280)
    assert len(meta) == 4

    data_23, _ = buf.render_contact_sheet(last_sec=10.0, grid="2x3")
    dec_23 = cv2.imdecode(np.frombuffer(data_23, dtype=np.uint8), cv2.IMREAD_COLOR)
    assert dec_23 is not None
    assert dec_23.shape[:2] == (540, 1440)

    bracket = buf.pin_bracket(2.0)
    assert bracket["t_before"] == 1.0
    assert bracket["t_immediate"] == 2.5


def test_capture_client_seam() -> None:
    assert native_capture_binary() is None or native_capture_binary().is_file()
    client = GrimCaptureClient()
    client.close()


def test_daemon_reuses_fresh_stream_frame_and_attaches_bracket() -> None:
    from unittest.mock import MagicMock

    from compositor import WindowInfo
    from daemon import AutomationService
    from perception import ParseResult
    from safety import load_policy

    win = WindowInfo(
        "0x1", "kitty", "zsh", "1", True,
        100, 50, 400, 300, scale=1.0,
        monitor_x=0, monitor_y=0, monitor_w=1920, monitor_h=1080,
    )
    comp = MagicMock()
    comp.list_windows.return_value = [win]
    comp.list_workspace_windows.return_value = [win]
    comp.list_mapped_layers.return_value = []
    comp.resolve_window.return_value = win
    comp.has_layer.return_value = False
    comp.cursor_pos.return_value = (200, 200)
    comp.capture_window_rgb.side_effect = AssertionError("should reuse stream frame instead of calling capture_window_rgb")

    perc = MagicMock()
    perc.parse.return_value = ParseResult(elements=[], changed_tiles=0, cache_hit=False, ascii_map=None)

    executor = MagicMock()
    executor.execute.return_value = {"status": "ok"}

    svc = AutomationService(
        compositor=comp,
        perception=perc,
        executor=executor,
        policy=load_policy(Path("/nonexistent/config.toml")),
        watcher=MagicMock(),
        hud=MagicMock(),
        audit=MagicMock(),
        model_ttl_sec=0,
    )
    svc.stream_buffer = RingBuffer(StreamConfig(enabled=True))
    svc.stream_buffer.push_frame(_solid_frame((12, 34, 56), h=1080, w=1920), window_address="monitor:eDP-1", scale=1.0)

    obs = svc.observe_snapshot({"window": "0x1"})
    assert obs["stream_reused"] is True
    assert isinstance(obs["stream_age_ms"], float)
    passed_img = perc.parse.call_args.args[0]
    assert passed_img.shape == (300, 400, 3)

    # Pre-action hashes reuse the stream frame; post-action diff grabs 1 fresh frame.
    comp.capture_window_rgb.side_effect = None
    comp.capture_window_rgb.return_value = _solid_frame((90, 34, 56), h=300, w=400)
    act_res = svc.execute_step({"action": "press", "key": "a"}, clear_hud=False, manage_watcher=False)
    assert comp.capture_window_rgb.call_count == 1
    assert act_res["status"] == "ok"
    assert "stream_bracket" in act_res
    assert act_res["stream_bracket"]["t_before"] is not None
