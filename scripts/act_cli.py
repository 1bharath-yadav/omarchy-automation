"""Parser registration and handler for `omarchy-automation act`."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any


def register_act_parser(
    subparsers: Any,
    parser_cls: type[argparse.ArgumentParser],
    add_target_flags: Callable[..., None],
) -> None:
    act = subparsers.add_parser("act", help="execute gated desktop input action", allow_abbrev=False)
    act_sub = act.add_subparsers(dest="act_action", parser_class=parser_cls)
    for name in ("click", "dblclick"):
        cp = act_sub.add_parser(name, help=f"{name} on target", allow_abbrev=False)
        cp.add_argument("target_id", nargs="?", type=int, metavar="TARGET", help="element ID from observe (same as --target)")
        add_target_flags(cp, for_act=True)
    drag = act_sub.add_parser("drag", help="drag from source spec to dest spec", allow_abbrev=False)
    drag.add_argument("--from", dest="from_spec", required=True, help="source spec: id:<n>|cell:<A1>|xy:<x,y>")
    drag.add_argument("--to", dest="to_spec", required=True, help="dest spec: id:<n>|cell:<A1>|xy:<x,y>")
    for flg, htxt in (("--window", "target window address"), ("--frame", "frame_id from observe")):
        drag.add_argument(flg, help=htxt)
    drag.add_argument("--speed", choices=["fast", "balanced", "deliberate"], help="pointer cadence preset")
    for flg, htxt in (
        ("--observe", "return fresh observe targets"),
        ("--expect-change", "report no_change if pixels stay unchanged"),
        ("--restore-focus", "restore previous window focus after action"),
    ):
        drag.add_argument(flg, action="store_true", help=htxt)
    drag.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="emit JSON instead of TOON")

    scroll = act_sub.add_parser("scroll", help="scroll wheel at target", allow_abbrev=False)
    scroll.add_argument("--dir", dest="direction", required=True, choices=["up", "down", "left", "right"])
    scroll.add_argument("--steps", type=int, default=3, help="scroll steps")
    add_target_flags(scroll, for_act=True)

    for mode, htxt in (("type", "type literal text (auto-pastes formulas/edges)"), ("paste", "paste text via Wayland clipboard + Ctrl+v")):
        tp = act_sub.add_parser(mode, help=htxt, allow_abbrev=False)
        tgrp = tp.add_mutually_exclusive_group(required=True)
        tgrp.add_argument("--text", help="literal text")
        tgrp.add_argument("--stdin", action="store_true", help="read text from stdin")
        if mode == "type":
            tp.add_argument("--raw", action="store_true", help="force raw wtype keystrokes")
            tp.add_argument("--guard", action="store_true", help="verify focus delta, paste via clipboard, and OCR readback")
            tp.add_argument("--select", dest="select_mode", choices=["all", "word"], default="all", help="selection gesture when --guard is set")
            tp.add_argument("--submit", action="store_true", help="press Return only after --guard readback matches")
        else:
            tp.add_argument("--key", help="paste shortcut (default Ctrl+v)")
        add_target_flags(tp, for_act=True)

    prs = act_sub.add_parser("press", help="press key or chord", allow_abbrev=False)
    prs.add_argument("--key", required=True, help="key or chord, e.g. Ctrl+Shift+C")
    add_target_flags(prs, for_act=True)

    hw = act_sub.add_parser("handwrite", help="write single-stroke handwriting directly on the active canvas (no Wayscriber)", allow_abbrev=False)
    hw.add_argument("--text", required=True, help="text to write stroke-by-stroke")
    hw.add_argument("--box", help="optional X,Y,W,H logical bounding box (defaults to focused window center)")
    hw.add_argument("--style", choices=["tech", "neat", "script"], default="neat", help="handwriting style")
    hw.add_argument("--align", choices=["left", "center", "right"], default="left", help="horizontal alignment")
    hw.add_argument("--seed", type=int, help="optional deterministic variation seed")
    for flg, htxt in (("--window", "target window address"), ("--frame", "frame_id from observe")):
        hw.add_argument(flg, help=htxt)
    hw.add_argument("--speed", choices=["fast", "balanced", "deliberate"], help="pointer cadence preset")
    for flg, htxt in (("--observe", "return fresh observe targets"), ("--expect-change", "report no_change if pixels stay unchanged"), ("--restore-focus", "restore previous window focus after action")):
        hw.add_argument(flg, action="store_true", help=htxt)
    hw.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="emit JSON instead of TOON")

    mt = act_sub.add_parser("math", help="write single-stroke LaTeX math directly on the active canvas (no Wayscriber)", allow_abbrev=False)
    mt.add_argument("--latex", required=True, help="LaTeX expression to write stroke-by-stroke")
    mt.add_argument("--box", help="optional X,Y,W,H logical bounding box (defaults to focused window center)")
    mt.add_argument("--style", choices=["tech", "neat", "script"], default="tech", help="handwriting style")
    mt.add_argument("--align", choices=["left", "center", "right"], default="center", help="horizontal alignment")
    for flg, htxt in (("--window", "target window address"), ("--frame", "frame_id from observe")):
        mt.add_argument(flg, help=htxt)
    mt.add_argument("--speed", choices=["fast", "balanced", "deliberate"], help="pointer cadence preset")
    for flg, htxt in (("--observe", "return fresh observe targets"), ("--expect-change", "report no_change if pixels stay unchanged"), ("--restore-focus", "restore previous window focus after action")):
        mt.add_argument(flg, action="store_true", help=htxt)
    mt.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="emit JSON instead of TOON")

    dr = act_sub.add_parser("draw", help="draw shapes, arrows, curves, or SVG paths directly on the active canvas (no Wayscriber)", allow_abbrev=False)
    dr.add_argument("--shape", required=True, choices=["circle", "ellipse", "rect", "box", "line", "arrow", "poly", "polyline", "pen", "bezier", "arc", "path"], help="geometry shape to draw")
    dr.add_argument("--box", help="optional X,Y,W,H logical bounding box (defaults to focused window center)")
    dr.add_argument("--center", help="optional X,Y logical center")
    dr.add_argument("--radius", type=float, help="circle/polygon radius in logical px")
    dr.add_argument("--rx", type=float, help="ellipse/arc horizontal radius")
    dr.add_argument("--ry", type=float, help="ellipse/arc vertical radius")
    dr.add_argument("--sides", type=int, default=5, help="polygon sides (default 5)")
    dr.add_argument("--rotation", dest="rotation_deg", type=float, default=-90.0, help="polygon rotation degrees")
    dr.add_argument("--start", dest="start_deg", type=float, default=0.0, help="arc start angle degrees")
    dr.add_argument("--end", dest="end_deg", type=float, default=180.0, help="arc end angle degrees")
    dr.add_argument("--from", dest="from_spec", help="line/arrow start spec: id:<n>|cell:<A1>|xy:<x,y>")
    dr.add_argument("--to", dest="to_spec", help="line/arrow end spec: id:<n>|cell:<A1>|xy:<x,y>")
    dr.add_argument("--points", help="JSON array [[x,y], ...] for poly, polyline/pen, or bezier (3 or 4 pts)")
    dr.add_argument("--open", dest="open_poly", action="store_true", help="keep --shape poly open instead of closing loop")
    dr.add_argument("--d", dest="svg_d", help="SVG path data for --shape path")
    dr.add_argument("--smooth", dest="smooth_iters", type=int, default=0, help="Chaikin smoothing iterations (0-4)")
    for flg, htxt in (("--window", "target window address"), ("--frame", "frame_id from observe")):
        dr.add_argument(flg, help=htxt)
    dr.add_argument("--speed", choices=["fast", "balanced", "deliberate"], help="pointer cadence preset")
    for flg, htxt in (("--observe", "return fresh observe targets"), ("--expect-change", "report no_change if pixels stay unchanged"), ("--restore-focus", "restore previous window focus after action")):
        dr.add_argument(flg, action="store_true", help=htxt)
    dr.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="emit JSON instead of TOON")

    act_run = act_sub.add_parser("run", help="run multi-step act JSON sequence (--stdin or --file)", allow_abbrev=False)
    ar_grp = act_run.add_mutually_exclusive_group(required=True)
    ar_grp.add_argument("--stdin", action="store_true", help="read steps JSON from stdin")
    ar_grp.add_argument("--file", help="read steps JSON from file")
    for flg, htxt in (("--window", "target window address"), ("--frame", "frame_id from observe")):
        act_run.add_argument(flg, help=htxt)
    act_run.add_argument("--speed", choices=["fast", "balanced", "deliberate"], help="default step cadence preset")
    act_run.add_argument("--observe", action="store_true", help="return fresh observe targets after batch")
    act_run.add_argument("--restore-focus", action="store_true", help="restore previous window focus after batch")
    act_run.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="emit JSON instead of TOON")


def handle_act(
    args: argparse.Namespace,
    *,
    rpc_call_fn: Any,
    emit_error_fn: Any,
    emit_result_fn: Any,
    daemon_err_cls: type[Exception],
    rpc_err_cls: type[Exception],
) -> int:
    if not args.act_action:
        emit_error_fn("act subcommand required (click|dblclick|drag|scroll|type|paste|press|handwrite|math|draw|run)", as_json=args.json, help_cmd="omarchy-automation act --help")
        return 2
    params: dict[str, Any] = {"action": args.act_action, "window": getattr(args, "window", None), "frame_id": getattr(args, "frame", None)}
    timeout = 60.0
    if args.act_action == "run":
        try:
            raw = sys.stdin.read() if args.stdin else Path(args.file).read_text(encoding="utf-8")
            parsed = json.loads(raw)
            steps = parsed if isinstance(parsed, list) else parsed.get("steps")
            if not isinstance(steps, list) or not steps:
                raise ValueError("expected non-empty 'steps' JSON array")
            params["steps"], timeout = steps, 120.0
            if isinstance(parsed, dict):
                params["window"] = params["window"] or parsed.get("window")
                params["frame_id"] = params["frame_id"] or parsed.get("frame_id")
        except (ValueError, OSError, json.JSONDecodeError) as exc:
            emit_error_fn(f"invalid act run payload: {exc}", as_json=args.json, code="usage_error")
            return 2
    if args.act_action in ("click", "dblclick", "scroll", "type", "paste", "press"):
        pos_target = getattr(args, "target_id", None)
        flag_target = getattr(args, "target", None)
        if pos_target is not None and flag_target is not None:
            emit_error_fn("pass either positional TARGET or --target, not both", as_json=args.json, code="usage_error")
            return 2
        if pos_target is not None:
            params["target"] = pos_target
        for k in ("target", "cell"):
            if getattr(args, k, None) is not None:
                params[k] = getattr(args, k)
        if getattr(args, "xy", None) is not None:
            try:
                params["xy"] = [int(v.strip()) for v in args.xy.split(",")]
                if len(params["xy"]) != 2:
                    raise ValueError
            except ValueError:
                emit_error_fn("invalid --xy format; expected X,Y", as_json=args.json, code="usage_error")
                return 2
    if args.act_action == "drag":
        params["from"], params["to"] = args.from_spec, args.to_spec
    if args.act_action == "scroll":
        params["dir"], params["steps"] = args.direction, args.steps
    if args.act_action in ("type", "paste"):
        params["text"] = sys.stdin.read() if args.stdin else args.text
    if args.act_action in ("handwrite", "math", "draw"):
        if args.act_action == "handwrite":
            params["text"] = args.text
            if getattr(args, "seed", None) is not None:
                params["seed"] = args.seed
            params["style"] = args.style
            params["align"] = args.align
        elif args.act_action == "math":
            params["latex"] = args.latex
            params["style"] = args.style
            params["align"] = args.align
        else:
            params["shape"] = args.shape
            for k in ("radius", "rx", "ry", "sides", "rotation_deg", "start_deg", "end_deg", "smooth_iters"):
                if getattr(args, k, None) is not None:
                    params[k] = getattr(args, k)
            if getattr(args, "from_spec", None) is not None:
                params["from"] = args.from_spec
            if getattr(args, "to_spec", None) is not None:
                params["to"] = args.to_spec
            if getattr(args, "svg_d", None) is not None:
                params["d"] = args.svg_d
            if getattr(args, "open_poly", False):
                params["closed"] = False
            if getattr(args, "points", None) is not None:
                try:
                    pts = json.loads(args.points)
                    if not isinstance(pts, list) or not pts:
                        raise ValueError
                    params["points"] = pts
                except (ValueError, json.JSONDecodeError):
                    emit_error_fn("invalid --points JSON; expected [[x,y], ...]", as_json=args.json, code="usage_error")
                    return 2
            if getattr(args, "center", None) is not None:
                try:
                    cvals = [float(v.strip()) for v in args.center.split(",")]
                    if len(cvals) != 2:
                        raise ValueError
                    params["center"] = cvals
                except ValueError:
                    emit_error_fn("invalid --center format; expected X,Y", as_json=args.json, code="usage_error")
                    return 2
        if getattr(args, "box", None) is not None:
            try:
                vals = [float(v.strip()) for v in args.box.split(",")]
                if len(vals) != 4 or vals[2] <= 0 or vals[3] <= 0:
                    raise ValueError
                params["box"] = vals
            except ValueError:
                emit_error_fn("invalid --box format; expected X,Y,W,H with positive W,H", as_json=args.json, code="usage_error")
                return 2
        timeout = 120.0
    if args.act_action == "type" and getattr(args, "guard", False) and getattr(args, "raw", False):
        emit_error_fn("cannot combine --guard with --raw", as_json=args.json, code="usage_error")
        return 2
    for attr in ("raw", "guard", "submit", "observe", "expect_change", "restore_focus"):
        if getattr(args, attr, False):
            params[attr] = True
    if args.act_action == "type" and getattr(args, "guard", False):
        params["select_mode"] = getattr(args, "select_mode", "all")
    for attr in ("key", "speed"):
        if getattr(args, attr, None) is not None:
            params[attr] = getattr(args, attr)

    try:
        res = rpc_call_fn("act", params, timeout=timeout)
    except daemon_err_cls as exc:
        emit_error_fn(str(exc), as_json=args.json, help_cmd="Run `omarchy-automation daemon start`")
        return 1
    except rpc_err_cls as exc:
        emit_error_fn(str(exc), as_json=args.json, code=exc.code, help_cmd=exc.help_cmd)
        return 1
    helps = ["Run `observe` or execute `remaining_steps` after user adjustment."] if res.get("status") == "interrupted_by_user" else None
    emit_result_fn(res, root_name="act", as_json=args.json, helps=helps)
    return 1 if (res.get("strict_exit") and res.get("status") in ("cancelled_by_user", "aborted_by_user")) else 0
