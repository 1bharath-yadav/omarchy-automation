"""Two-tier RAM ring buffer, RLE deduplication, privacy sandwich check, and 2x2 contact sheet renderer."""

from __future__ import annotations

import collections
import contextlib
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from oa_config import cfg_bool, cfg_float, cfg_int, cfg_str, load_config
from perception import dirty_tiles, tile_hashes
from safety import PrivacyVerdict, apply_privacy_mask


def _parse_scale(raw: str, default: tuple[int, int] = (960, 540)) -> tuple[int, int]:
    parts = raw.lower().split("x")
    if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
        return max(160, int(parts[0])), max(90, int(parts[1]))
    return default


@dataclass(frozen=True)
class StreamConfig:
    enabled: bool = False
    fps: float = 2.0
    max_keyframes: int = 30
    ttl_sec: float = 30.0
    max_memory_mb: float = 16.0
    post_turn_tail_sec: float = 8.0
    history_scale: tuple[int, int] = (960, 540)
    history_format: str = "jpeg"
    history_quality: int = 78
    strip_grid: str = "2x2"
    min_diff_tiles: int = 1


def load_stream_config(cfg: dict[str, Any] | None = None) -> StreamConfig:
    raw = cfg if cfg is not None else load_config()
    fps = min(4.0, max(0.5, cfg_float(raw, "stream", "fps", 2.0)))
    fmt = cfg_str(raw, "stream", "history_format", "jpeg").lower()
    if fmt not in ("jpeg", "jpg", "webp"):
        fmt = "jpeg"
    if fmt == "jpg":
        fmt = "jpeg"
    grid = cfg_str(raw, "stream", "strip_grid", "2x2").lower()
    if grid not in ("2x2", "2x3"):
        grid = "2x2"
    quality = min(90, max(50, cfg_int(raw, "stream", "history_quality", 78)))
    return StreamConfig(
        enabled=cfg_bool(raw, "stream", "enabled", False),
        fps=fps,
        max_keyframes=max(2, cfg_int(raw, "stream", "max_keyframes", 30)),
        ttl_sec=max(1.0, cfg_float(raw, "stream", "ttl_sec", 30.0)),
        max_memory_mb=max(4.0, cfg_float(raw, "stream", "max_memory_mb", 16.0)),
        post_turn_tail_sec=max(0.0, cfg_float(raw, "stream", "post_turn_tail_sec", 8.0)),
        history_scale=_parse_scale(cfg_str(raw, "stream", "history_scale", "960x540")),
        history_format=fmt,
        history_quality=quality,
        strip_grid=grid,
        min_diff_tiles=max(0, cfg_int(raw, "stream", "min_diff_tiles", 1)),
    )


@dataclass
class LatestFrame:
    rgb: np.ndarray
    ts: float
    window_address: str
    w: int
    h: int
    scale: float
    tile_hashes: list[str]
    redacted_windows: tuple[str, ...] = ()

    @property
    def byte_size(self) -> int:
        return int(self.rgb.nbytes)


@dataclass
class KeyframeEntry:
    start_ts: float
    end_ts: float
    diff_pct: float
    crop_boxes: tuple[tuple[int, int, int, int], ...]
    encoded: bytes
    window_address: str = ""
    redacted_windows: tuple[str, ...] = ()

    @property
    def duration_ms(self) -> float:
        return round(max(0.0, (self.end_ts - self.start_ts) * 1000.0), 1)

    @property
    def byte_size(self) -> int:
        return len(self.encoded)


@dataclass
class PrivacyGap:
    start_ts: float
    end_ts: float
    reason: str
    type: str = "privacy_gap"


@dataclass
class StreamEvent:
    ts: float
    kind: str
    detail: str = ""
    extra: dict[str, Any] = field(default_factory=dict)


def _encode_thumb(rgb: np.ndarray, size: tuple[int, int], fmt: str, quality: int) -> bytes:
    tw, th = size
    bgr = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
    if bgr.shape[1] != tw or bgr.shape[0] != th:
        bgr = cv2.resize(bgr, (tw, th), interpolation=cv2.INTER_AREA)
    ext = ".webp" if fmt == "webp" else ".jpg"
    flag = cv2.IMWRITE_WEBP_QUALITY if fmt == "webp" else cv2.IMWRITE_JPEG_QUALITY
    ok, buf = cv2.imencode(ext, bgr, [int(flag), int(quality)])
    if not ok:
        raise RuntimeError(f"failed to encode {fmt} frame thumbnail")
    return buf.tobytes()


def _decode_thumb_bgr(encoded: bytes) -> np.ndarray:
    arr = np.frombuffer(encoded, dtype=np.uint8)
    bgr = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    if bgr is None:
        raise RuntimeError("failed to decode buffered keyframe")
    return bgr


def _dirty_tile_boxes(
    changed_tiles: list[int],
    w: int,
    h: int,
    *,
    cols: int = 16,
    rows: int = 9,
) -> tuple[tuple[int, int, int, int], ...]:
    """Derive coarse bounding box per changed 16x9 tile row without resizing full 1080p frames."""
    if not changed_tiles or w <= 0 or h <= 0:
        return ()
    tw = w / float(cols)
    th = h / float(rows)
    return tuple(
        (int(idx % cols * tw), int(idx // cols * th), min(w, int((idx % cols + 1) * tw)), min(h, int((idx // cols + 1) * th)))
        for idx in changed_tiles
    )


class RingBuffer:
    """Bounded two-tier RAM buffer: 1 full-res raw frame + RLE-deduplicated compressed keyframes."""

    def __init__(self, config: StreamConfig | None = None, *, clock: Callable[[], float] = time.monotonic) -> None:
        self.config = config or StreamConfig()
        self._clock = clock
        self._lock = threading.Lock()
        self._latest: LatestFrame | None = None
        self._keyframes: collections.deque[KeyframeEntry] = collections.deque()
        self._gaps: collections.deque[PrivacyGap] = collections.deque(maxlen=64)
        self._events: collections.deque[StreamEvent] = collections.deque(maxlen=256)
        self._last_was_gap = False

    def memory_bytes(self) -> int:
        latest_b = self._latest.byte_size if self._latest is not None else 0
        return latest_b + sum(k.byte_size for k in self._keyframes)

    def _evict_locked(self, now: float) -> None:
        cutoff = now - self.config.ttl_sec
        while self._keyframes and self._keyframes[0].end_ts < cutoff:
            self._keyframes.popleft()
        while self._gaps and self._gaps[0].end_ts < cutoff:
            self._gaps.popleft()
        while self._events and self._events[0].ts < cutoff:
            self._events.popleft()
        while len(self._keyframes) > self.config.max_keyframes:
            self._keyframes.popleft()
        max_bytes = int(self.config.max_memory_mb * 1024 * 1024)
        while self._keyframes and self.memory_bytes() > max_bytes:
            self._keyframes.popleft()

    def record_privacy_gap(self, reason: str, *, ts: float | None = None) -> PrivacyGap:
        now = self._clock() if ts is None else ts
        with self._lock:
            if self._last_was_gap and self._gaps and self._gaps[-1].reason == reason:
                self._gaps[-1].end_ts = max(self._gaps[-1].end_ts, now)
                gap = self._gaps[-1]
            else:
                gap = PrivacyGap(start_ts=now, end_ts=now, reason=reason)
                self._gaps.append(gap)
                self._last_was_gap = True
            self._evict_locked(now)
            return gap

    def push_event(self, kind: str, detail: str = "", *, ts: float | None = None, **extra: Any) -> None:
        now = self._clock() if ts is None else ts
        with self._lock:
            self._events.append(StreamEvent(ts=now, kind=kind, detail=detail, extra=dict(extra)))
            self._evict_locked(now)

    def push_frame(
        self,
        rgb: np.ndarray,
        *,
        ts: float | None = None,
        window_address: str = "",
        scale: float = 1.0,
        redacted_windows: tuple[str, ...] = (),
        damage_rects: tuple[tuple[int, int, int, int], ...] = (),
    ) -> bool:
        """Insert frame; returns True if stored as a new keyframe, False if RLE-deduplicated."""
        now = self._clock() if ts is None else ts
        hashes = tile_hashes(rgb)
        with self._lock:
            prev = self._latest
            changed_tiles = dirty_tiles(prev.tile_hashes, hashes) if (prev is not None and prev.rgb.shape == rgb.shape) else list(range(len(hashes)))
            self._last_was_gap = False

            if (
                prev is not None
                and len(changed_tiles) <= self.config.min_diff_tiles
                and prev.window_address == window_address
                and prev.redacted_windows == redacted_windows
                and self._keyframes
            ):
                self._keyframes[-1].end_ts = max(self._keyframes[-1].end_ts, now)
                # Keep prev tile_hashes so gradual multi-frame drift still crosses threshold cleanly.
                self._latest = LatestFrame(
                    rgb=rgb, ts=now, window_address=window_address,
                    w=int(rgb.shape[1]), h=int(rgb.shape[0]), scale=scale,
                    tile_hashes=prev.tile_hashes, redacted_windows=redacted_windows,
                )
                self._evict_locked(now)
                return False

            crops: tuple[tuple[int, int, int, int], ...] = damage_rects
            if not crops and prev is not None and prev.rgb.shape == rgb.shape:
                crops = _dirty_tile_boxes(changed_tiles, int(rgb.shape[1]), int(rgb.shape[0]))
            diff_pct = round((len(changed_tiles) / max(1, len(hashes))) * 100.0, 2)
            encoded = _encode_thumb(rgb, self.config.history_scale, self.config.history_format, self.config.history_quality)
            self._latest = LatestFrame(
                rgb=rgb, ts=now, window_address=window_address,
                w=int(rgb.shape[1]), h=int(rgb.shape[0]), scale=scale,
                tile_hashes=hashes, redacted_windows=redacted_windows,
            )
            self._keyframes.append(KeyframeEntry(
                start_ts=now, end_ts=now, diff_pct=diff_pct,
                crop_boxes=crops, encoded=encoded,
                window_address=window_address, redacted_windows=redacted_windows,
            ))
            self._evict_locked(now)
            return True

    def latest_if_fresh(self, *, window_address: str = "", max_age_ms: float = 750.0) -> LatestFrame | None:
        now = self._clock()
        with self._lock:
            cur = self._latest
            if cur is None:
                return None
            if window_address and cur.window_address != window_address:
                return None
            if (now - cur.ts) * 1000.0 > max_age_ms:
                return None
            return cur

    def status(self) -> dict[str, Any]:
        now = self._clock()
        with self._lock:
            self._evict_locked(now)
            return {
                "enabled": self.config.enabled,
                "fps": self.config.fps,
                "keyframes": len(self._keyframes),
                "max_keyframes": self.config.max_keyframes,
                "privacy_gaps": len(self._gaps),
                "memory_mb": round(self.memory_bytes() / (1024.0 * 1024.0), 2),
                "max_memory_mb": self.config.max_memory_mb,
                "latest_age_ms": round((now - self._latest.ts) * 1000.0, 1) if self._latest is not None else None,
            }

    def pin_bracket(self, t_action: float, *, settle_diff_pct: float = 0.2) -> dict[str, Any]:
        """Return t_before (<= t_action), t_immediate (>= +250 ms), and t_settled metadata from buffer."""
        with self._lock:
            kfs = list(self._keyframes)
        before = max((k for k in kfs if k.start_ts <= t_action), key=lambda k: k.start_ts, default=None)
        imm_target = t_action + 0.25
        immediate = min((k for k in kfs if k.start_ts >= imm_target), key=lambda k: k.start_ts, default=None)
        settled = next((k for k in kfs if k.start_ts >= imm_target and k.diff_pct <= settle_diff_pct), None)
        return {
            "t_before": round(before.start_ts, 3) if before else None,
            "t_immediate": round(immediate.start_ts, 3) if immediate else None,
            "t_settled": round(settled.start_ts, 3) if settled else None,
            "settled_diff_pct": settled.diff_pct if settled else None,
        }

    def timeline(self, *, last_sec: float = 6.0) -> list[dict[str, Any]]:
        now = self._clock()
        since = now - max(0.1, last_sec)
        items: list[dict[str, Any]] = []
        with self._lock:
            self._evict_locked(now)
            for k in self._keyframes:
                if k.end_ts >= since:
                    items.append({
                        "type": "keyframe",
                        "ts": round(k.start_ts, 3),
                        "end_ts": round(k.end_ts, 3),
                        "duration_ms": k.duration_ms,
                        "diff_pct": k.diff_pct,
                        "crop_count": len(k.crop_boxes),
                        "redacted": bool(k.redacted_windows),
                    })
            for g in self._gaps:
                if g.end_ts >= since:
                    items.append({
                        "type": "privacy_gap",
                        "ts": round(g.start_ts, 3),
                        "end_ts": round(g.end_ts, 3),
                        "reason": g.reason,
                    })
            for ev in self._events:
                if ev.ts >= since:
                    items.append({"type": "event", "ts": round(ev.ts, 3), "kind": ev.kind, "detail": ev.detail})
        items.sort(key=lambda row: row["ts"])
        return items

    def render_contact_sheet(
        self,
        *,
        last_sec: float = 6.0,
        grid: str | None = None,
        out_path: Path | None = None,
        quality: int = 82,
    ) -> tuple[bytes, list[dict[str, Any]]]:
        """Render 2x2 (640x360 -> 1280x720) or opt-in 2x3 (480x270) JPEG contact sheet with timestamps."""
        use_grid = (grid or self.config.strip_grid or "2x2").lower()
        if use_grid == "2x3":
            cols, rows, tw, th = 3, 2, 480, 270
        else:
            cols, rows, tw, th = 2, 2, 640, 360
        max_tiles = cols * rows
        now = self._clock()
        since = now - max(0.1, last_sec)
        with self._lock:
            self._evict_locked(now)
            cands = [k for k in self._keyframes if k.end_ts >= since]
        if not cands:
            raise ValueError("no buffered keyframes available for contact sheet")
        if len(cands) > max_tiles:
            idxs = [round(i * (len(cands) - 1) / (max_tiles - 1)) for i in range(max_tiles)]
            picked = [cands[i] for i in idxs]
        else:
            picked = cands

        cw = cols * tw
        ch = rows * th
        canvas = np.full((ch, cw, 3), 14, dtype=np.uint8)
        meta: list[dict[str, Any]] = []
        ref_ts = picked[-1].end_ts
        for idx, kf in enumerate(picked):
            r, c = divmod(idx, cols)
            x0, y0 = c * tw, r * th
            tile = _decode_thumb_bgr(kf.encoded)
            if tile.shape[1] != tw or tile.shape[0] != th:
                tile = cv2.resize(tile, (tw, th), interpolation=cv2.INTER_AREA)
            rel = max(0.0, ref_ts - kf.start_ts)
            label = f"t-{rel:.1f}s"
            cv2.rectangle(tile, (8, 8), (112, 34), (10, 12, 16), thickness=-1)
            cv2.putText(tile, label, (14, 27), cv2.FONT_HERSHEY_SIMPLEX, 0.58, (240, 244, 248), 1, cv2.LINE_AA)
            canvas[y0 : y0 + th, x0 : x0 + tw] = tile
            meta.append({"label": label, "diff_pct": kf.diff_pct, "duration_ms": kf.duration_ms})
        for c in range(1, cols):
            x = c * tw
            canvas[:, max(0, x - 1) : min(cw, x + 1)] = 14
        for r in range(1, rows):
            y = r * th
            canvas[max(0, y - 1) : min(ch, y + 1), :] = 14

        ok, buf = cv2.imencode(".jpg", canvas, [int(cv2.IMWRITE_JPEG_QUALITY), int(quality)])
        if not ok:
            raise RuntimeError("failed to encode contact sheet JPEG")
        data = buf.tobytes()
        if out_path is not None:
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_bytes(data)
        return data, meta


def sample_with_sandwich_privacy(
    capture_fn: Callable[[], np.ndarray],
    privacy_fn: Callable[[], PrivacyVerdict],
    buffer: RingBuffer,
    *,
    window_address: str = "",
    scale: float = 1.0,
) -> str:
    """Execute pre-check -> capture -> post-check sandwich; return 'stored'|'deduped'|'privacy_gap'."""
    pre = privacy_fn()
    if pre.action == "deny":
        buffer.record_privacy_gap(pre.reason or "denied_pre")
        return "privacy_gap"
    rgb = capture_fn()
    post = privacy_fn()
    if post.action == "deny":
        buffer.record_privacy_gap(post.reason or "denied_post")
        return "privacy_gap"
    masks = pre.mask_rects or post.mask_rects
    redacted = pre.redacted_windows or post.redacted_windows
    if masks:
        rgb = apply_privacy_mask(rgb, masks)
    stored = buffer.push_frame(rgb, window_address=window_address, scale=scale, redacted_windows=redacted)
    return "stored" if stored else "deduped"


class StreamSampler:
    """On-demand background sampler tied to active RPC turns; closes capture client after tail expiry."""

    def __init__(
        self,
        buffer: RingBuffer,
        *,
        capture_client_factory: Callable[[], Any],
        monitor_fn: Callable[[], Any],
        privacy_fn: Callable[[], PrivacyVerdict],
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.buffer = buffer
        self._factory = capture_client_factory
        self._monitor_fn = monitor_fn
        self._privacy_fn = privacy_fn
        self._clock = clock
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._active_until = 0.0
        self._thread: threading.Thread | None = None

    def touch(self, *, tail_sec: float | None = None) -> None:
        if not self.buffer.config.enabled:
            return
        tail = self.buffer.config.post_turn_tail_sec if tail_sec is None else max(0.0, tail_sec)
        with self._lock:
            self._active_until = max(self._active_until, self._clock() + max(tail, 1.0))
            if self._thread is None or not self._thread.is_alive():
                self._stop.clear()
                self._thread = threading.Thread(target=self._run, name="oa-stream-sampler", daemon=True)
                self._thread.start()

    def is_running(self) -> bool:
        with self._lock:
            return self._thread is not None and self._thread.is_alive()

    def stop(self, timeout: float = 2.0) -> None:
        self._stop.set()
        with self._lock:
            t = self._thread
        if t is not None and t.is_alive():
            t.join(timeout=timeout)

    def _run(self) -> None:
        interval = 1.0 / max(0.5, float(self.buffer.config.fps))
        client: Any = None
        try:
            while not self._stop.is_set():
                with self._lock:
                    if self._clock() > self._active_until:
                        return
                t0 = self._clock()
                try:
                    mon = self._monitor_fn()
                    if client is None:
                        client = self._factory()
                    sample_with_sandwich_privacy(
                        lambda _c=client, _m=mon: _c.capture_monitor(_m).rgb,
                        self._privacy_fn,
                        self.buffer,
                        window_address=f"monitor:{getattr(mon, 'name', '')}",
                        scale=float(getattr(mon, "scale", 1.0) or 1.0),
                    )
                except (OSError, RuntimeError, ValueError):
                    if client is not None:
                        with contextlib.suppress(OSError, RuntimeError):
                            client.close()
                        client = None
                    self._stop.wait(timeout=min(1.0, interval))
                    continue
                rem = interval - (self._clock() - t0)
                if rem > 0:
                    self._stop.wait(timeout=rem)
        finally:
            if client is not None:
                with contextlib.suppress(OSError, RuntimeError):
                    client.close()
