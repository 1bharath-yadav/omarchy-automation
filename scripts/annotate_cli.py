"""AXI parser registration and RPC handler for `omarchy-automation annotate`."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any


def register_annotate_parser(
    subparsers: Any,
    parser_cls: type[argparse.ArgumentParser],
    add_target_flags: Callable[[argparse.ArgumentParser], None],
) -> None:
    ann = subparsers.add_parser("annotate", help="draw and control wayscriber screen overlays", allow_abbrev=False)
    ann_sub = ann.add_subparsers(dest="ann_shape", parser_class=parser_cls)

    for name in ("box", "circle", "line", "arrow"):
        p = ann_sub.add_parser(name, help=f"draw {name} overlay", allow_abbrev=False)
        p.add_argument("--from", dest="from_spec", help="start spec: id:<n>|cell:<A1>|xy:<x,y>")
        p.add_argument("--to", dest="to_spec", help="end spec: id:<n>|cell:<A1>|xy:<x,y>")
        add_target_flags(p)

    for name, htxt in (("text", "write text overlay on screen"), ("sticky", "place sticky note on screen")):
        p = ann_sub.add_parser(name, help=htxt, allow_abbrev=False)
        p.add_argument("--text", required=True, help="text label to write on screen")
        add_target_flags(p)

    for name in ("clear", "hide", "freeze"):
        p = ann_sub.add_parser(name, help=f"{name} wayscriber overlay", allow_abbrev=False)
        p.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="emit JSON instead of TOON")

    run_p = ann_sub.add_parser(
        "run",
        help="run multi-op drawing script (--stdin or --file)",
        epilog="ops keys: box|circle|line|arrow {from,to}; text|sticky {xy,text}; handwrite {text,box,style}; math {latex,box,style}; poly {center,radius,sides|points}; path {d}; paste {image,xy}; style {color}",
        allow_abbrev=False,
    )
    src_grp = run_p.add_mutually_exclusive_group(required=True)
    src_grp.add_argument("--stdin", action="store_true", help="read batch JSON or JSONL from stdin")
    src_grp.add_argument("--file", help="read batch JSON or JSONL from file")
    run_p.add_argument("--window", help="target window address")
    run_p.add_argument("--frame", help="frame_id from observe")
    run_p.add_argument("--anchor", help="anchor spec: id:<n>|cell:<A1>")
    run_p.add_argument("--coord-space", choices=["screen_logical", "window_px", "norm"], help="coordinate space override")
    run_p.add_argument("--speed", choices=["fast", "normal", "slow"], help="human stroke speed preset")
    run_p.add_argument("--board", choices=["transparent", "whiteboard", "blackboard"], help="initial board backdrop")
    run_p.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="emit JSON instead of TOON")

    path_p = ann_sub.add_parser("path", help="draw SVG <path> string with human pacing", allow_abbrev=False)
    path_p.add_argument("--d", required=True, help="SVG path data string (M/L/H/V/C/S/Q/T/A/Z)")
    path_p.add_argument("--fit-box", help="uniform fit box X1,Y1,X2,Y2 in logical coords")
    path_p.add_argument("--smooth-iters", type=int, default=0, help="Chaikin smoothing iterations (0-4)")
    path_p.add_argument("--coord-space", choices=["screen_logical", "window_px", "norm"], default="screen_logical")
    path_p.add_argument("--speed", choices=["fast", "normal", "slow"], default="fast")
    path_p.add_argument("--color", help="quick color (red|green|blue|yellow|orange|pink|white|black)")
    add_target_flags(path_p)

    poly_p = ann_sub.add_parser("poly", help="draw regular polygon or explicit vertices", allow_abbrev=False)
    poly_p.add_argument("--points", help="JSON array [[x,y], ...] of vertices")
    poly_p.add_argument("--center", help="regular polygon center X,Y")
    poly_p.add_argument("--sides", type=int, default=5, help="regular polygon side count")
    poly_p.add_argument("--radius", type=float, default=60.0, help="regular polygon radius")
    poly_p.add_argument("--coord-space", choices=["screen_logical", "window_px", "norm"], default="screen_logical")
    poly_p.add_argument("--speed", choices=["fast", "normal", "slow"], default="fast")
    poly_p.add_argument("--color", help="quick color")
    add_target_flags(poly_p)

    for name in ("pen", "marker", "laser", "eraser"):
        sp = ann_sub.add_parser(name, help=f"stroke points with {name} tool", allow_abbrev=False)
        sp.add_argument("--points", required=True, help="JSON array [[x,y], ...] of stroke points")
        sp.add_argument("--coord-space", choices=["screen_logical", "window_px", "norm"], default="screen_logical")
        sp.add_argument("--speed", choices=["fast", "normal", "slow"], default="fast")
        sp.add_argument("--color", help="quick color")
        add_target_flags(sp)

    paste_p = ann_sub.add_parser("paste", help="paste PNG/JPEG figure onto canvas via clipboard", allow_abbrev=False)
    paste_p.add_argument("--image", required=True, help="path to PNG or JPEG image")
    add_target_flags(paste_p)

    style_p = ann_sub.add_parser("style", help="set wayscriber color, thickness, preset, or tool style", allow_abbrev=False)
    style_p.add_argument("--color", help="red|green|blue|yellow|orange|pink|white|black")
    style_p.add_argument("--thickness", type=int, help="relative thickness steps (-10..10)")
    style_p.add_argument("--font-size", type=int, help="relative font size steps (-10..10)")
    style_p.add_argument("--preset", type=int, choices=[1, 2, 3, 4, 5], help="apply preset slot 1..5")
    style_p.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="emit JSON instead of TOON")

    board_p = ann_sub.add_parser("board", help="switch board backdrop", allow_abbrev=False)
    board_p.add_argument("mode", choices=["transparent", "whiteboard", "blackboard"], help="target board mode")
    board_p.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="emit JSON instead of TOON")

    hw_p = ann_sub.add_parser("handwrite", help="write single-stroke text with cursor pen movements", allow_abbrev=False)
    hw_p.add_argument("--text", required=True, help="text to write stroke-by-stroke")
    hw_p.add_argument("--box", help="fit box X,Y,W,H in coord_space units")
    hw_p.add_argument("--style", choices=["tech", "neat", "script"], default="neat", help="single-line SVG font style")
    hw_p.add_argument("--speed", choices=["fast", "normal", "slow"], default="fast", help="stroke speed preset")
    hw_p.add_argument("--align", choices=["left", "center", "right"], default="left", help="horizontal alignment")
    hw_p.add_argument("--coord-space", choices=["screen_logical", "window_px", "norm"], default="screen_logical")
    hw_p.add_argument("--color", help="quick color")
    hw_p.add_argument("--seed", type=int, help="deterministic variation seed")
    add_target_flags(hw_p)

    math_p = ann_sub.add_parser("math", help="write single-stroke LaTeX equation via mathtext layout oracle", allow_abbrev=False)
    math_p.add_argument("--latex", required=True, help="LaTeX math expression")
    math_p.add_argument("--box", help="fit box X,Y,W,H in coord_space units")
    math_p.add_argument("--style", choices=["tech", "neat", "script"], default="tech", help="single-line SVG font style")
    math_p.add_argument("--speed", choices=["fast", "normal", "slow"], default="normal", help="stroke speed preset")
    math_p.add_argument("--align", choices=["left", "center", "right"], default="center", help="horizontal alignment")
    math_p.add_argument("--coord-space", choices=["screen_logical", "window_px", "norm"], default="screen_logical")
    math_p.add_argument("--color", help="quick color")
    add_target_flags(math_p)

    sw_p = ann_sub.add_parser("setup-wayscriber", help="check or merge clean-overlay settings into wayscriber config.toml", allow_abbrev=False)
    sw_grp = sw_p.add_mutually_exclusive_group()
    sw_grp.add_argument("--check", action="store_true", help="verify config.toml without editing (default)")
    sw_grp.add_argument("--apply", action="store_true", help="back up and merge clean-overlay keys into config.toml")
    sw_p.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="emit JSON instead of TOON")

    for name in ("undo", "redo"):
        up = ann_sub.add_parser(name, help=f"{name} strokes", allow_abbrev=False)
        up.add_argument("--steps", type=int, default=1, help="number of steps")
        up.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="emit JSON instead of TOON")


def _load_batch_payload(raw_text: str) -> dict[str, Any]:
    text = raw_text.strip()
    if not text:
        raise ValueError("empty batch script")
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        ops = [json.loads(line) for line in text.splitlines() if line.strip()]
        return {"ops": ops}
    if isinstance(parsed, list):
        return {"ops": parsed}
    if isinstance(parsed, dict):
        return parsed
    raise ValueError("batch payload must be a JSON object, array, or JSONL")


def _parse_xy_pair(raw: str) -> list[float]:
    parts = [v.strip() for v in raw.split(",")]
    if len(parts) != 2:
        raise ValueError("expected X,Y")
    return [float(parts[0]), float(parts[1])]


def handle_annotate(args: argparse.Namespace, *, rpc_call_fn: Any, emit_error_fn: Any, emit_result_fn: Any, daemon_err_cls: type[Exception], rpc_err_cls: type[Exception]) -> int:
    shape = getattr(args, "ann_shape", None)
    if not shape:
        emit_error_fn("annotate subcommand required (box|circle|line|arrow|text|sticky|path|poly|pen|marker|laser|eraser|paste|style|board|freeze|undo|redo|clear|hide|run)", as_json=args.json, help_cmd="omarchy-automation annotate --help")
        return 2

    if shape == "setup-wayscriber":
        from wayscriber_setup import apply_wayscriber_config, check_wayscriber_config

        try:
            res = apply_wayscriber_config() if getattr(args, "apply", False) else check_wayscriber_config()
        except (OSError, ValueError) as exc:
            emit_error_fn(f"setup-wayscriber failed: {exc}", as_json=args.json)
            return 1
        emit_result_fn(res, root_name="setup_wayscriber", as_json=args.json)
        return 0 if res.get("in_sync") or getattr(args, "apply", False) else 1

    params: dict[str, Any] = {"shape": shape, "window": getattr(args, "window", None), "frame_id": getattr(args, "frame", None)}
    timeout = 30.0
    try:
        if shape == "run":
            raw = sys.stdin.read() if args.stdin else Path(args.file).read_text(encoding="utf-8")
            payload = _load_batch_payload(raw)
            params.update(payload)
            params["shape"] = "run"
            for attr, key in (("window", "window"), ("frame", "frame_id"), ("anchor", "anchor"), ("coord_space", "coord_space"), ("speed", "speed"), ("board", "board")):
                if getattr(args, attr, None) is not None:
                    params[key] = getattr(args, attr)
            timeout = 120.0
        elif shape in ("box", "circle", "line", "arrow", "text", "sticky"):
            for attr, key in (("target", "target"), ("cell", "cell"), ("from_spec", "from"), ("to_spec", "to"), ("text", "text")):
                val = getattr(args, attr, None)
                if val is not None:
                    params[key] = val
        elif shape == "path":
            params["d"] = args.d
            params["smooth_iters"] = args.smooth_iters
            params["coord_space"] = args.coord_space
            params["speed"] = args.speed
            if args.fit_box:
                box_vals = [int(v.strip()) for v in args.fit_box.split(",")]
                if len(box_vals) != 4:
                    raise ValueError("--fit-box expects X1,Y1,X2,Y2")
                params["fit_box"] = box_vals
            if args.color:
                params["color"] = args.color
            timeout = 60.0
        elif shape == "poly":
            params["coord_space"] = args.coord_space
            params["speed"] = args.speed
            if args.points:
                params["points"] = json.loads(args.points)
            elif args.center:
                params["center"] = _parse_xy_pair(args.center)
                params["sides"] = args.sides
                params["radius"] = args.radius
            else:
                raise ValueError("poly requires --points or --center")
            if args.color:
                params["color"] = args.color
            timeout = 60.0
        elif shape in ("pen", "marker", "laser", "eraser"):
            params["points"] = json.loads(args.points)
            params["coord_space"] = args.coord_space
            params["speed"] = args.speed
            if args.color:
                params["color"] = args.color
            timeout = 60.0
        elif shape == "paste":
            img = Path(args.image)
            if not img.is_file():
                emit_error_fn(f"image file not found: {args.image}", as_json=args.json, code="usage_error")
                return 2
            params["image"] = str(img.resolve())
            for attr, key in (("target", "target"), ("cell", "cell")):
                if getattr(args, attr, None) is not None:
                    params[key] = getattr(args, attr)
        elif shape == "style":
            for attr in ("color", "thickness", "font_size", "preset"):
                if getattr(args, attr, None) is not None:
                    params[attr] = getattr(args, attr)
        elif shape == "handwrite":
            params["text"] = args.text
            params["style"] = args.style
            params["speed"] = args.speed
            params["align"] = args.align
            params["coord_space"] = args.coord_space
            if args.box:
                box_vals = [float(v.strip()) for v in args.box.split(",")]
                if len(box_vals) != 4:
                    raise ValueError("--box expects X,Y,W,H")
                params["box"] = box_vals
            if args.color:
                params["color"] = args.color
            if args.seed is not None:
                params["seed"] = args.seed
            for attr, key in (("target", "target"), ("cell", "cell")):
                if getattr(args, attr, None) is not None:
                    params[key] = getattr(args, attr)
            timeout = 120.0
        elif shape == "math":
            params["latex"] = args.latex
            params["style"] = args.style
            params["speed"] = args.speed
            params["align"] = args.align
            params["coord_space"] = args.coord_space
            if args.box:
                box_vals = [float(v.strip()) for v in args.box.split(",")]
                if len(box_vals) != 4:
                    raise ValueError("--box expects X,Y,W,H")
                params["box"] = box_vals
            if args.color:
                params["color"] = args.color
            for attr, key in (("target", "target"), ("cell", "cell")):
                if getattr(args, attr, None) is not None:
                    params[key] = getattr(args, attr)
            timeout = 120.0
        elif shape == "board":
            params["board"] = args.mode
        elif shape in ("undo", "redo"):
            params["steps"] = args.steps

        if getattr(args, "xy", None) is not None:
            px, py = _parse_xy_pair(args.xy)
            params["xy"] = [round(px), round(py)]
    except (ValueError, OSError, json.JSONDecodeError) as exc:
        emit_error_fn(f"invalid annotate input: {exc}", as_json=args.json, code="usage_error")
        return 2

    try:
        res = rpc_call_fn("annotate", params, timeout=timeout)
    except daemon_err_cls as exc:
        emit_error_fn(str(exc), as_json=args.json, help_cmd="Run `omarchy-automation daemon start`")
        return 1
    except rpc_err_cls as exc:
        emit_error_fn(str(exc), as_json=args.json, code=exc.code, help_cmd=exc.help_cmd)
        return 1
    emit_result_fn(res, root_name="annotate", as_json=args.json)
    return 1 if (res.get("strict_exit") and res.get("status") in ("cancelled_by_user", "aborted_by_user")) else 0
