"""Filtering, grid region slicing, and bounded wait-for-UI helpers for `observe`."""

from __future__ import annotations

import time
from typing import Any

from grounding_layout import COL_LABELS, GRID_ROWS, DetectedElement
from perception import ParseResult, PerceptionEngine, dirty_tiles, tile_hashes


def parse_cell_region(region: str) -> tuple[int, int, int, int]:
    """Parse 'A1' or 'A1:C4' into inclusive (col_min, row_min, col_max, row_max) 0-based bounds."""
    parts = [p.strip().upper() for p in region.split(":")]
    if len(parts) not in (1, 2):
        raise ValueError(f"invalid region {region!r}; expected A1 or A1:C4")

    def _parse_cell(tok: str) -> tuple[int, int]:
        if len(tok) < 2 or tok[0] not in COL_LABELS or not tok[1:].isdigit():
            raise ValueError(f"invalid region {region!r}; expected A1..H8")
        col = COL_LABELS.index(tok[0])
        row = int(tok[1:]) - 1
        if not (0 <= row < GRID_ROWS):
            raise ValueError(f"invalid region {region!r}; expected A1..H8")
        return col, row

    c1, r1 = _parse_cell(parts[0])
    c2, r2 = _parse_cell(parts[1]) if len(parts) == 2 else (c1, r1)
    return (min(c1, c2), min(r1, r2), max(c1, c2), max(r1, r2))


def filter_elements(
    elements: list[DetectedElement],
    *,
    find: str | None = None,
    region: str | None = None,
) -> list[DetectedElement]:
    """Filter detected elements by label/neighbor substring and/or A1..H8 region while keeping IDs."""
    out = list(elements)
    if region:
        c1, r1, c2, r2 = parse_cell_region(region)
        out = [
            el for el in out
            if el.cell
            and el.cell[0] in COL_LABELS
            and el.cell[1:].isdigit()
            and c1 <= COL_LABELS.index(el.cell[0]) <= c2
            and r1 <= (int(el.cell[1:]) - 1) <= r2
        ]
    if find:
        needle = find.strip().lower()
        out = [
            el for el in out
            if needle in el.label.lower() or needle in el.neighbor.lower()
        ]
    return out


def _has_text(elements: list[DetectedElement], needle: str) -> bool:
    low = needle.strip().lower()
    return bool(low) and any(low in el.label.lower() for el in elements)


def _grab_fast(compositor: Any, win: Any) -> Any:
    fn = getattr(compositor, "capture_window_rgb", None)
    return fn(win) if callable(fn) else compositor.capture_window(win)


def _stopped(*events: Any) -> bool:
    return any(ev is not None and ev.is_set() for ev in events)


def capture_with_wait(
    compositor: Any,
    perception: PerceptionEngine,
    win: Any,
    *,
    wait_change: bool = False,
    wait_text: str | None = None,
    until_stable: bool = False,
    stable_ms: int = 300,
    blink_tiles: int = 1,
    timeout_ms: int = 2500,
    poll_ms: int = 80,
    include_ascii: bool = False,
    crop_spec: str | None = None,
    mask_rects: tuple[tuple[int, int, int, int], ...] = (),
    abort_event: Any = None,
    interrupt_event: Any = None,
) -> tuple[Any, ParseResult, bool]:
    """Capture frame once or poll cheaply by PPM tile hash until change, text, or stability."""
    from safety import apply_privacy_mask

    img = _grab_fast(compositor, win)
    if mask_rects:
        img = apply_privacy_mask(img, mask_rects)
    if not wait_change and not wait_text and not until_stable:
        parsed = perception.parse(img, window_key=win.address, app_class=win.app, include_ascii=include_ascii, crop_spec=crop_spec)
        return img, parsed, False

    base_hashes = tile_hashes(img)
    now = time.monotonic()
    deadline = now + max(0, timeout_ms) / 1000.0
    interval = max(0.001, poll_ms / 1000.0)
    stable_sec = max(0.0, stable_ms / 1000.0)
    last_parsed: ParseResult | None = None

    if wait_text:
        last_parsed = perception.parse(img, window_key=win.address, app_class=win.app, include_ascii=include_ascii, crop_spec=crop_spec)
        if _has_text(last_parsed.elements, wait_text):
            return img, last_parsed, False

    prev_hashes = base_hashes
    quiet_since = now
    while time.monotonic() < deadline and not _stopped(abort_event, interrupt_event):
        time.sleep(min(interval, max(0.0, deadline - time.monotonic())))
        if _stopped(abort_event, interrupt_event):
            break
        cand = _grab_fast(compositor, win)
        if mask_rects:
            cand = apply_privacy_mask(cand, mask_rects)
        cand_hashes = tile_hashes(cand)
        changed = dirty_tiles(prev_hashes, cand_hashes)
        if len(changed) > (blink_tiles if until_stable else 0):
            img = cand
            prev_hashes = cand_hashes
            quiet_since = time.monotonic()
            last_parsed = None
            if wait_text:
                last_parsed = perception.parse(img, window_key=win.address, app_class=win.app, include_ascii=include_ascii, crop_spec=crop_spec)
                if _has_text(last_parsed.elements, wait_text):
                    return img, last_parsed, False
            elif wait_change and dirty_tiles(base_hashes, cand_hashes):
                parsed = perception.parse(img, window_key=win.address, app_class=win.app, include_ascii=include_ascii, crop_spec=crop_spec)
                return img, parsed, False
        elif until_stable and not wait_text and not wait_change and (time.monotonic() - quiet_since) >= stable_sec:
            parsed = perception.parse(img, window_key=win.address, app_class=win.app, include_ascii=include_ascii, crop_spec=crop_spec)
            return img, parsed, False

    if last_parsed is None:
        last_parsed = perception.parse(img, window_key=win.address, app_class=win.app, include_ascii=include_ascii, crop_spec=crop_spec)
    if wait_text:
        timed_out = not _has_text(last_parsed.elements, wait_text)
    elif until_stable:
        timed_out = (time.monotonic() - quiet_since) < stable_sec
    else:
        timed_out = not bool(dirty_tiles(base_hashes, prev_hashes))
    return img, last_parsed, timed_out


def build_observe_response(win: Any, frame_id: str, parsed: ParseResult, params: dict[str, Any]) -> dict[str, Any]:
    filtered = filter_elements(parsed.elements, find=params.get("find"), region=params.get("region"))
    limit = int(params.get("limit") or len(filtered) or 180)
    out: dict[str, Any] = {
        "window": win.to_dict(), "frame_id": frame_id,
        "scale": float(getattr(win, "scale", 1.0) or 1.0),
        "logical_size": [int(getattr(win, "w", 0)), int(getattr(win, "h", 0))],
        "count": min(limit, len(filtered)), "total": len(parsed.elements),
        "changed_tiles": parsed.changed_tiles, "cache_hit": parsed.cache_hit,
        "elements": [el.to_dict() for el in filtered[:limit]],
    }
    if params.get("find") or params.get("region"):
        out["matched"] = len(filtered)
    if parsed.ascii_map is not None:
        out["ascii_map"] = parsed.ascii_map
    if parsed.warning:
        out["warning"] = parsed.warning
    if parsed.image_path:
        out["image_path"] = parsed.image_path
    if parsed.som_path:
        out["som_path"] = parsed.som_path
    if parsed.timings:
        out["timings"] = parsed.timings
    if parsed.crop_path is not None:
        out["crop_path"] = parsed.crop_path
    if parsed.crop_count > 0:
        out["crop_count"] = parsed.crop_count
        out["dirty_crops"] = parsed.crop_count
    return out
