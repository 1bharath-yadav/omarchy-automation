"""Wayscriber keybindings, palette labels, config loader, and Wayland clipboard guard."""

from __future__ import annotations

import os
import subprocess
import tomllib
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

TOOL_DEFAULT_CHORDS: dict[str, str] = {
    "pen": "f",
    "shape_pen": "s",
    "marker": "h",
    "laser": "l",
    "eraser": "d",
    "select": "v",
    "text": "t",
    "sticky": "n",
}

TOOL_CONFIG_KEYS: dict[str, str] = {
    "pen": "select_pen_tool",
    "shape_pen": "select_live_shape_tool",
    "marker": "select_marker_tool",
    "laser": "select_laser_tool",
    "eraser": "select_eraser_tool",
    "select": "select_selection_tool",
    "text": "enter_text_mode",
    "sticky": "enter_sticky_note_mode",
    "spotlight": "select_spotlight_tool",
    "blur": "select_blur_tool",
    "step_marker": "select_step_marker_tool",
    "arrow_style": "cycle_arrow_style",
    "blur_style": "cycle_blur_style",
    "reset_step_markers": "reset_step_markers",
    "reset_arrow_labels": "reset_arrow_labels",
    "font_picker": "open_font_picker",
    "clear": "clear_canvas",
    "paste": "paste_selection",
}

PALETTE_LABELS: dict[str, str] = {
    "spotlight": "Spotlight Tool",
    "blur": "Blur Tool",
    "step_marker": "Step Marker Tool",
    "arrow_style": "Cycle Arrow Style",
    "blur_style": "Cycle Blur Style",
    "reset_step_markers": "Reset Step Markers",
    "reset_arrow_labels": "Reset Arrow Labels",
    "font_picker": "Font Picker",
    "paste": "Paste",
    "clear": "Clear Canvas",
}

COLOR_KEYS: dict[str, str] = {
    "red": "r",
    "r": "r",
    "green": "g",
    "g": "g",
    "blue": "b",
    "b": "b",
    "yellow": "y",
    "y": "y",
    "orange": "o",
    "o": "o",
    "pink": "p",
    "p": "p",
    "white": "w",
    "w": "w",
    "black": "k",
    "k": "k",
}

DRAG_MOD_CODES: dict[str, list[int]] = {
    "box": [29],
    "circle": [15],
    "line": [42],
    "arrow": [29, 42],
}

BOARD_CHORDS: dict[str, list[str]] = {
    "transparent": ["wtype", "-M", "ctrl", "-M", "shift", "-k", "t", "-m", "shift", "-m", "ctrl"],
    "whiteboard": ["wtype", "-M", "ctrl", "-k", "w", "-m", "ctrl"],
    "blackboard": ["wtype", "-M", "ctrl", "-k", "b", "-m", "ctrl"],
}

VIEW_CHORDS: dict[str, list[str]] = {
    "undo": ["wtype", "-M", "ctrl", "-k", "z", "-m", "ctrl"],
    "redo": ["wtype", "-M", "ctrl", "-k", "y", "-m", "ctrl"],
    "clear": ["wtype", "-k", "e"],
    "freeze": ["wtype", "-M", "ctrl", "-M", "shift", "-k", "f", "-m", "shift", "-m", "ctrl"],
    "zoom_in": ["wtype", "-M", "ctrl", "-M", "alt", "-k", "plus", "-m", "alt", "-m", "ctrl"],
    "zoom_out": ["wtype", "-M", "ctrl", "-M", "alt", "-k", "minus", "-m", "alt", "-m", "ctrl"],
    "zoom_reset": ["wtype", "-M", "ctrl", "-M", "alt", "-k", "0", "-m", "alt", "-m", "ctrl"],
    "zoom_lock": ["wtype", "-M", "ctrl", "-M", "alt", "-k", "l", "-m", "alt", "-m", "ctrl"],
    "page_prev": ["wtype", "-M", "ctrl", "-M", "alt", "-k", "Left", "-m", "alt", "-m", "ctrl"],
    "page_next": ["wtype", "-M", "ctrl", "-M", "alt", "-k", "Right", "-m", "alt", "-m", "ctrl"],
    "page_new": ["wtype", "-M", "ctrl", "-M", "alt", "-k", "n", "-m", "alt", "-m", "ctrl"],
    "page_dup": ["wtype", "-M", "ctrl", "-M", "alt", "-k", "d", "-m", "alt", "-m", "ctrl"],
    "page_delete": ["wtype", "-M", "ctrl", "-M", "alt", "-k", "Delete", "-m", "alt", "-m", "ctrl"],
}

_SKIP_MIME = {"TARGETS", "MULTIPLE", "TIMESTAMP", "SAVE_TARGETS", "DELETE"}
_MIME_PRIORITY = ("image/png", "image/jpeg", "text/html", "text/uri-list", "text/plain;charset=utf-8", "text/plain", "UTF8_STRING")


@dataclass(frozen=True)
class ClipboardSnapshot:
    empty: bool
    mime: str = ""
    data: bytes = b""


def load_wayscriber_keybindings(config_path: Path | None = None) -> dict[str, list[str]]:
    cfg_dir = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "wayscriber"
    target = config_path or (cfg_dir / "config.toml")
    if not target.is_file():
        return {}
    try:
        raw = tomllib.loads(target.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return {}
    out: dict[str, list[str]] = {}
    kb = raw.get("keybindings")
    if isinstance(kb, dict):
        for k, v in kb.items():
            if isinstance(v, list):
                out[str(k)] = [str(x) for x in v if str(x)]
            elif isinstance(v, dict):
                for sk, sv in v.items():
                    if isinstance(sv, list):
                        out[str(sk)] = [str(x) for x in sv if str(x)]
    return out


def chord_to_wtype(chord: str) -> list[str]:
    low_map = {"ctrl": "ctrl", "control": "ctrl", "shift": "shift", "alt": "alt", "super": "win", "meta": "win", "win": "win"}
    key_map = {"enter": "Return", "return": "Return", "esc": "Escape", "escape": "Escape", "space": "space", "tab": "Tab", "+": "plus", "-": "minus", "=": "equal"}
    if chord in ("+", "-", "="):
        return ["wtype", "-k", key_map[chord]]
    parts = [p.strip() for p in chord.split("+") if p.strip()]
    if chord.endswith("++"):
        parts.append("+")
    mods: list[str] = []
    keys: list[str] = []
    for p in parts:
        lp = p.lower()
        if lp in low_map:
            if low_map[lp] not in mods:
                mods.append(low_map[lp])
        else:
            keys.append(key_map.get(lp, p if len(p) > 1 else lp))
    if not keys:
        raise ValueError(f"invalid chord {chord!r}")
    argv = ["wtype"]
    for m in mods:
        argv.extend(["-M", m])
    for k in keys:
        argv.extend(["-k", k])
    for m in reversed(mods):
        argv.extend(["-m", m])
    return argv


def snapshot_clipboard(run_clip: Callable[..., subprocess.CompletedProcess[bytes]] | None = None) -> ClipboardSnapshot:
    runner = run_clip or (lambda argv, **kw: subprocess.run(argv, capture_output=True, check=False, **kw))
    try:
        listed = runner(["wl-paste", "--list-types"], timeout=0.5)
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        return ClipboardSnapshot(empty=True)
    if listed.returncode != 0:
        return ClipboardSnapshot(empty=True)
    types = [t.strip() for t in listed.stdout.decode("utf-8", errors="ignore").splitlines() if t.strip() and t.strip() not in _SKIP_MIME]
    if not types:
        return ClipboardSnapshot(empty=True)
    mime = next((m for m in _MIME_PRIORITY if m in types), types[0])
    try:
        val = runner(["wl-paste", "--no-newline", "--type", mime], timeout=0.5)
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        return ClipboardSnapshot(empty=True)
    if val.returncode != 0:
        return ClipboardSnapshot(empty=True)
    return ClipboardSnapshot(empty=False, mime=mime, data=bytes(val.stdout))


def restore_clipboard(snap: ClipboardSnapshot, run_clip: Callable[..., subprocess.CompletedProcess[bytes]] | None = None) -> None:
    runner = run_clip or (lambda argv, **kw: subprocess.run(argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False, **kw))
    try:
        if snap.empty or not snap.mime:
            runner(["wl-copy", "--clear"], timeout=0.5)
        else:
            runner(["wl-copy", "--type", snap.mime], input=snap.data, timeout=0.5)
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        return


def draw_confirm_reticle(
    executor: Any,
    compositor: Any,
    *,
    snap: Any,
    target_el: Any,
    target_xy: tuple[int, int] | None,
    from_xy: tuple[int, int] | None,
    to_xy: tuple[int, int] | None,
    image_px_to_logical: Any,
    error_cls: type[Exception],
) -> bool:
    if not callable(getattr(executor, "annotate_wayscriber", None)) or not callable(getattr(compositor, "monitors", None)):
        return False
    box_from: tuple[int, int] | None = None
    box_to: tuple[int, int] | None = None
    if target_el is not None and snap is not None:
        bx1, by1, bx2, by2 = target_el.box
        p1 = image_px_to_logical(bx1, by1, snap.window, snap.img_size)
        p2 = image_px_to_logical(bx2, by2, snap.window, snap.img_size)
        box_from = (p1[0] - 6, p1[1] - 6)
        box_to = (p2[0] + 6, p2[1] + 6)
    elif target_xy is not None:
        box_from = (target_xy[0] - 18, target_xy[1] - 18)
        box_to = (target_xy[0] + 18, target_xy[1] + 18)
    elif from_xy is not None and to_xy is not None:
        box_from, box_to = from_xy, to_xy
    if box_from is None or box_to is None:
        return False
    try:
        executor.annotate_wayscriber("box", from_xy=box_from, to_xy=box_to)
        return True
    except (error_cls, OSError):
        return False


def clear_confirm_reticle(executor: Any, error_cls: type[Exception]) -> None:
    try:
        executor.annotate_wayscriber("clear")
    except (error_cls, OSError):
        pass


def build_single_annotate_ops(
    shape: str,
    params: dict[str, Any],
    lbox: tuple[int, int, int, int] | None,
    xy_point: tuple[int, int] | None,
    error_cls: type[Exception],
) -> list[dict[str, Any]]:
    ops: list[dict[str, Any]] = []
    if params.get("color"):
        ops.append({"op": "style", "color": params["color"]})
    if shape == "sticky":
        pt = xy_point or ((lbox[0], lbox[1] - 28) if lbox else None)
        if pt is None:
            raise error_cls("invalid_args", "sticky requires --target, --cell, or --xy")
        ops.append({"op": "sticky", "xy": [pt[0], pt[1]], "text": params.get("text")})
    elif shape == "paste":
        pt = xy_point or (((lbox[0] + lbox[2]) // 2, (lbox[1] + lbox[3]) // 2) if lbox else None)
        op: dict[str, Any] = {"op": "paste", "image": params.get("image")}
        if pt is not None:
            op["xy"] = [pt[0], pt[1]]
        ops.append(op)
    elif shape == "style":
        ops.append({"op": "style", **{k: params[k] for k in ("color", "thickness", "font_size", "preset") if k in params}})
    elif shape == "board":
        ops.append({"op": "board", "board": params.get("board", "transparent")})
    elif shape in ("freeze", "undo", "redo"):
        ops.append({"op": shape, **({"steps": params["steps"]} if "steps" in params else {})})
    elif shape == "handwrite":
        op = {
            "op": "handwrite",
            "text": params.get("text"),
            **{k: params[k] for k in ("box", "style", "speed", "align", "coord_space", "seed") if k in params},
        }
        if lbox is not None and "box" not in op:
            op["box"] = [lbox[0], lbox[1], max(1, lbox[2] - lbox[0]), max(1, lbox[3] - lbox[1])]
        ops.append(op)
    elif shape == "math":
        op = {
            "op": "math",
            "latex": params.get("latex"),
            **{k: params[k] for k in ("box", "style", "speed", "align", "coord_space") if k in params},
        }
        if lbox is not None and "box" not in op:
            op["box"] = [lbox[0], lbox[1], max(1, lbox[2] - lbox[0]), max(1, lbox[3] - lbox[1])]
        ops.append(op)
    elif shape in ("path", "poly", "pen", "marker", "laser", "eraser"):
        op = {"op": shape, **{k: v for k, v in params.items() if k in ("d", "fit_box", "smooth_iters", "points", "center", "sides", "radius", "coord_space", "speed")}}
        if shape == "path" and lbox is not None and "fit_box" not in op and params.get("coord_space", "screen_logical") == "screen_logical":
            op["fit_box"] = list(lbox)
        ops.append(op)
    else:
        raise error_cls("invalid_args", f"unsupported annotate shape {shape!r}")
    return ops


def _resolve_box_logical(
    service: Any,
    *,
    snap: Any,
    target: int | None = None,
    cell: str | None = None,
    image_px_to_logical: Any,
    cell_bounds: Any,
    error_cls: type[Exception],
) -> tuple[int, int, int, int] | None:
    if target is None and cell is None:
        return None
    if snap is None:
        raise error_cls("unknown_target", "no observe frame available; run observe first")
    if target is not None:
        el = next((item for item in snap.elements if item.id == int(target)), None)
        if el is None:
            raise error_cls("unknown_target", f"target {target} not found in frame {snap.frame_id}")
        bx1, by1, bx2, by2 = el.box
    else:
        bx1, by1, bx2, by2 = cell_bounds(str(cell), *snap.img_size)
    return (
        *image_px_to_logical(bx1, by1, snap.window, snap.img_size),
        *image_px_to_logical(bx2, by2, snap.window, snap.img_size),
    )


def _default_screen_box(compositor: Any) -> tuple[int, int, int, int]:
    mons_fn = getattr(compositor, "monitors", None)
    if callable(mons_fn):
        mons = mons_fn()
        if mons:
            m = next((item for item in mons if item.focused), mons[0])
            return (m.x, m.y, m.x + round(m.width / max(0.1, m.scale)), m.y + round(m.height / max(0.1, m.scale)))
    return (0, 0, 1536, 864)


def execute_annotate_rpc(
    service: Any,
    params: dict[str, Any],
    *,
    verify_window_bounds: Any,
    image_px_to_logical: Any,
    cell_bounds: Any,
    error_cls: type[Exception],
) -> dict[str, Any]:
    shape = str(params.get("shape") or "")
    if shape in ("clear", "hide") and "ops" not in params:
        service.watcher.begin_run()
        try:
            return service.apply_strict(service.executor.annotate_wayscriber(shape, abort_event=service.watcher.abort_event))
        finally:
            service.watcher.end_run()

    fid = params.get("frame_id") or service._last_frame_id
    snap = service._frames.get(str(fid)) if fid else None
    win_addr = params.get("window") or (snap.window.address if snap else None)
    cur_win = snap.window if snap else None
    if win_addr:
        cur_win = verify_window_bounds(service.compositor.list_windows(), str(win_addr), None)
        service._ensure_visible_focus(cur_win)

    from_xy, _ = service._resolve_spec(snap=snap, spec=params.get("from"))
    to_xy, _ = service._resolve_spec(snap=snap, spec=params.get("to"))
    xy_point, _ = service._resolve_spec(snap=snap, xy=params.get("xy"))
    anchor_spec = params.get("anchor")
    anchor_target = int(anchor_spec[3:]) if isinstance(anchor_spec, str) and anchor_spec.startswith("id:") else params.get("target")
    anchor_cell = anchor_spec[5:] if isinstance(anchor_spec, str) and anchor_spec.startswith("cell:") else params.get("cell")
    lbox = _resolve_box_logical(
        service, snap=snap, target=anchor_target, cell=anchor_cell,
        image_px_to_logical=image_px_to_logical, cell_bounds=cell_bounds, error_cls=error_cls,
    )

    if shape in ("box", "circle", "line", "arrow", "text") and "ops" not in params:
        if shape in ("box", "circle", "line") and from_xy is None and lbox is not None:
            pad = 6 if shape != "line" else 0
            from_xy = (lbox[0] - pad, lbox[1] - pad)
            to_xy = (lbox[2] + pad, lbox[3] + pad)
        elif shape == "arrow" and (from_xy is None or to_xy is None) and lbox is not None:
            to_xy = to_xy or (lbox[0], lbox[1])
            from_xy = from_xy or (to_xy[0] - 70, to_xy[1] - 45)
        elif shape == "text" and from_xy is None:
            from_xy = xy_point or ((lbox[0], lbox[1] - 28) if lbox is not None else None)
        service.watcher.begin_run(expected_cursor=from_xy)
        try:
            return service.apply_strict(service.executor.annotate_wayscriber(shape, from_xy=from_xy, to_xy=to_xy, text=params.get("text"), abort_event=service.watcher.abort_event))
        finally:
            service.watcher.end_run()

    anchor_box = lbox or ((cur_win.x, cur_win.y, cur_win.x + cur_win.w, cur_win.y + cur_win.h) if cur_win else _default_screen_box(service.compositor))
    ops = list(params["ops"]) if "ops" in params else build_single_annotate_ops(shape, params, lbox, xy_point, error_cls)
    service.watcher.begin_run()
    try:
        j_raw = params.get("jitter_px")
        return service.apply_strict(service.executor.annotate_batch(
            ops=ops, anchor_box=anchor_box, win=snap.window if snap else cur_win, img_size=snap.img_size if snap else None,
            coord_space=str(params.get("coord_space") or "screen_logical"), speed=str(params.get("speed") or "fast"),
            jitter_px=float(j_raw if j_raw is not None else 0.6), board=str(params.get("board") or "transparent"),
            abort_event=service.watcher.abort_event,
        ))
    finally:
        service.watcher.end_run()
