"""Parser registration and handler for `omarchy-automation stream`."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any


def register_stream_parser(subparsers: Any, parser_cls: type[argparse.ArgumentParser]) -> None:
    st = subparsers.add_parser("stream", help="inspect configurable live frame ring buffer", allow_abbrev=False)
    st_sub = st.add_subparsers(dest="stream_cmd", parser_class=parser_cls)

    st_stat = st_sub.add_parser("status", help="show stream config, buffer usage, and privacy gaps", allow_abbrev=False)
    st_stat.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="emit JSON instead of TOON")

    st_tl = st_sub.add_parser("timeline", help="show recent keyframes, events, and privacy gaps", allow_abbrev=False)
    st_tl.add_argument("--last", type=float, default=6.0, help="seconds of history to inspect")
    st_tl.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="emit JSON instead of TOON")

    st_strip = st_sub.add_parser("strip", help="render labeled 2x2 (or 2x3) JPEG contact sheet", allow_abbrev=False)
    st_strip.add_argument("--last", type=float, default=6.0, help="seconds of history to include")
    st_strip.add_argument("--grid", choices=["2x2", "2x3"], default=None, help="tile grid layout (default from config.toml)")
    st_strip.add_argument("--out", type=Path, default=None, help="output JPEG path")
    st_strip.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="emit JSON instead of TOON")


def handle_stream(
    args: argparse.Namespace,
    *,
    rpc_call_fn: Any,
    emit_error_fn: Any,
    emit_result_fn: Any,
    daemon_err_cls: type[Exception],
    rpc_err_cls: type[Exception],
) -> int:
    cmd = args.stream_cmd
    try:
        if cmd == "status":
            res = rpc_call_fn("stream_status", timeout=2.0)
            emit_result_fn(res, root_name="stream", as_json=args.json)
            return 0
        if cmd == "timeline":
            res = rpc_call_fn("stream_timeline", {"last_sec": args.last}, timeout=3.0)
            emit_result_fn(res, root_name="timeline", as_json=args.json)
            return 0
        if cmd == "strip":
            params: dict[str, Any] = {"last_sec": args.last}
            if args.grid:
                params["grid"] = args.grid
            if args.out is not None:
                params["out"] = str(args.out.expanduser())
            res = rpc_call_fn("stream_strip", params, timeout=5.0)
            emit_result_fn(res, root_name="strip", as_json=args.json)
            return 0
    except daemon_err_cls as exc:
        emit_error_fn(str(exc), as_json=args.json, help_cmd="Run `omarchy-automation daemon start`")
        return 1
    except (rpc_err_cls, ValueError, RuntimeError, OSError) as exc:
        emit_error_fn(str(exc), as_json=args.json, code=getattr(exc, "code", "error"))
        return 1
    emit_error_fn("stream subcommand required (status|timeline|strip)", as_json=args.json, help_cmd="omarchy-automation stream --help")
    return 2
