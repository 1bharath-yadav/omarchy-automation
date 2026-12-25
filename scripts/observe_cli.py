"""Parser registration and handler for `omarchy-automation observe`."""

from __future__ import annotations

import argparse
from typing import Any

ELEMENT_DEFAULT_FIELDS = ["id", "kind", "label", "cell", "neighbor"]
ELEMENT_ALL_FIELDS = ["id", "kind", "label", "cell", "neighbor", "box", "confidence", "dhash"]


def register_observe_parser(subparsers: Any, parser_cls: type[argparse.ArgumentParser]) -> None:
    obs = subparsers.add_parser("observe", help="capture window and emit grounded UI targets", allow_abbrev=False)
    for flag, htxt in (
        ("--window", "target window address"),
        ("--crop", "save 512x512 crop around ID or cell"),
        ("--find", "filter by label/neighbor substring"),
        ("--region", "filter cell A1..H8 or A1:C4"),
        ("--wait-text", "wait until text appears in OCR"),
        ("--fields", "comma-separated element fields"),
    ):
        obs.add_argument(flag, help=htxt)
    for flag, htxt in (
        ("--ascii", "include 120x40 ASCII spatial canvas"),
        ("--image", "save privacy-masked downscaled window image (<=1280x720)"),
        ("--som", "save privacy-masked Set-of-Mark annotated image (<=1280x720)"),
        ("--crop-only", "capture 512x512 --crop without running OCR/YOLO"),
        ("--with-overlays", "keep Wayscriber overlay visible during capture"),
        ("--wait-change", "wait until pixels change before returning"),
        ("--until-stable", "wait until window stops changing before OCR"),
        ("--learn-icons", "hover unlabeled icons to harvest tooltips into IconCache"),
        ("--no-daemon", "parse inline without daemon"),
    ):
        obs.add_argument(flag, action="store_true", help=htxt)
    obs.add_argument("--screen", action=argparse.BooleanOptionalAction, default=None, help="capture entire active monitor instead of focused window")
    obs.add_argument("--img-format", choices=["webp", "png"], default="webp", help="format for --image/--som output")
    obs.add_argument("--stable-ms", type=int, default=300, help="quiet stability duration in ms")
    obs.add_argument("--blink-tiles", type=int, default=1, help="blinking tiles ignored for stability")
    obs.add_argument("--timeout-ms", type=int, default=2500, help="wait timeout in ms")
    obs.add_argument("--limit", type=int, default=180, help="maximum elements")
    obs.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="emit JSON instead of TOON")


def handle_observe(
    args: argparse.Namespace,
    *,
    parse_fields_fn: Any,
    maybe_reexec_venv_fn: Any,
    rpc_call_fn: Any,
    emit_error_fn: Any,
    emit_result_fn: Any,
    daemon_err_cls: type[Exception],
    rpc_err_cls: type[Exception],
) -> int:
    try:
        if args.window and args.screen is True:
            raise ValueError("cannot combine --screen with --window")
        fields = parse_fields_fn(args.fields, ELEMENT_DEFAULT_FIELDS, ELEMENT_ALL_FIELDS, "omarchy-automation observe --help")
        obs_p: dict[str, Any] = {"window": args.window, "ascii": args.ascii, "crop": args.crop, "limit": args.limit}
        if args.screen is not None:
            obs_p["full_screen"] = args.screen
        for key in ("find", "region", "wait_text"):
            if getattr(args, key, None):
                obs_p[key] = getattr(args, key)
        for flag in ("image", "som", "crop_only", "with_overlays", "wait_change", "until_stable", "learn_icons"):
            if getattr(args, flag, False):
                obs_p[flag] = True
        if args.image or args.som:
            obs_p["img_format"] = args.img_format
        if args.wait_change or args.wait_text or args.until_stable:
            obs_p["timeout_ms"] = args.timeout_ms
        if args.until_stable:
            obs_p["stable_ms"] = args.stable_ms
            obs_p["blink_tiles"] = args.blink_tiles
        if args.no_daemon:
            maybe_reexec_venv_fn()
            from daemon import AutomationService

            res = AutomationService().handle("observe", obs_p)
        else:
            res = rpc_call_fn("observe", obs_p, timeout=max(45.0, args.timeout_ms / 1000.0 + 10.0))
    except ValueError as exc:
        emit_error_fn(str(exc), as_json=args.json, help_cmd="omarchy-automation observe --help")
        return 2
    except daemon_err_cls as exc:
        emit_error_fn(str(exc), as_json=args.json, help_cmd="Run `omarchy-automation daemon start` (or pass `--no-daemon`)")
        return 1
    except (rpc_err_cls, RuntimeError, OSError) as exc:
        emit_error_fn(str(exc), as_json=args.json, code=getattr(exc, "code", "error"), help_cmd=getattr(exc, "help_cmd", None))
        return 1

    elems = res.get("elements", [])[: args.limit]
    payload: dict[str, Any] = {
        "frame_id": res.get("frame_id"),
        "count": len(elems),
        "total": res.get("total", len(elems)),
        "changed_tiles": res.get("changed_tiles", 0),
        "cache_hit": res.get("cache_hit", False),
        "elements": [{f: el.get(f) for f in fields if f in el} for el in elems],
    }
    for extra in (
        "timed_out",
        "matched",
        "ascii_map",
        "image_path",
        "som_path",
        "warning",
        "scale",
        "logical_size",
        "timings",
        "crop_path",
        "crop_only",
        "crop_count",
        "dirty_crops",
        "redacted_windows",
        "stream_reused",
        "stream_age_ms",
        "icons_learned",
        "latency_ms",
        "steering_note",
    ):
        if res.get(extra) or (extra in res and extra in ("timed_out", "matched", "ascii_map", "crop_path", "crop_only", "latency_ms")):
            payload[extra] = res[extra]
    helps = []
    if res.get("total", len(elems)) > len(elems):
        helps.append(f"Run `omarchy-automation observe --limit {res['total']}` or `--find <text>` / `--region A1:C4`.")
    if res.get("warning"):
        helps.append("Run `omarchy-automation observe --som` for ID overlay or `--crop <cell>` for native detail.")
    helps.append("Run `omarchy-automation observe --crop <id|cell>` for a 512x512 zoom crop.")
    emit_result_fn(payload, root_name="observe", as_json=args.json, helps=helps)
    return 0
