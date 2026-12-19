#!/usr/bin/env python3
"""AXI CLI for Omarchy route discovery, non-AT-SPI screen grounding, and gated input."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from collections import Counter
from pathlib import Path
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from axi_format import emit_error, emit_home, emit_result
from rpc_client import (
    DaemonUnavailableError,
    RpcCallError,
    daemon_socket_path,
    rpc_call,
    start_daemon_background,
)
from version import VERSION

DESCRIPTION = "Discover Omarchy routes and run non-AT-SPI grounded desktop actions with safety gates."
DEFAULT_FIELDS = ["route", "summary", "group"]
ALL_FIELDS = ["route", "summary", "group", "args", "requires_sudo", "hidden"]
WINDOW_DEFAULT_FIELDS = ["address", "app", "title", "workspace", "focused"]
ELEMENT_DEFAULT_FIELDS = ["id", "kind", "label", "cell", "neighbor"]


def _registry() -> list[dict]:
    try:
        result = subprocess.run(["omarchy", "commands", "--json"], check=False, capture_output=True, text=True)
    except FileNotFoundError:
        raise RuntimeError("omarchy was not found on PATH; install or activate Omarchy first") from None
    if result.returncode:
        detail = result.stderr.strip() or result.stdout.strip()
        raise RuntimeError(detail or f"omarchy commands --json exited {result.returncode}")
    try:
        payload = json.loads(result.stdout)
    except json.JSONDecodeError:
        raise RuntimeError("Omarchy returned invalid JSON from `omarchy commands --json`") from None
    commands = payload.get("commands") if isinstance(payload, dict) else None
    if not isinstance(commands, list):
        raise TypeError("Omarchy command registry has an unexpected format")
    return [item for item in commands if isinstance(item, dict) and item.get("route")]


class AxiHelpFormatter(argparse.ArgumentDefaultsHelpFormatter, argparse.RawDescriptionHelpFormatter):
    pass


class AxiParser(argparse.ArgumentParser):
    def __init__(self, *args, **kwargs):
        kwargs.setdefault("formatter_class", AxiHelpFormatter)
        super().__init__(*args, **kwargs)

    def error(self, message: str) -> None:
        emit_error(message, as_json=("--json" in sys.argv), help_cmd=f"{self.prog} --help", code="usage_error")
        if "--json" not in sys.argv:
            self.print_help(sys.stdout)
        raise SystemExit(2)


def _add_act_target_flags(sub: argparse.ArgumentParser) -> None:
    sub.add_argument("--target", type=int, help="element ID from observe")
    sub.add_argument("--cell", help="grid cell A1..H8 from observe")
    sub.add_argument("--xy", help="explicit logical x,y escape hatch")
    sub.add_argument("--window", help="target window address")
    sub.add_argument("--frame", help="frame_id from observe")
    sub.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="emit JSON instead of TOON")


def _parser() -> argparse.ArgumentParser:
    parser = AxiParser(prog="omarchy-automation", description=DESCRIPTION, allow_abbrev=False)
    parser.add_argument("--json", action="store_true", help="emit JSON instead of TOON")
    sub = parser.add_subparsers(dest="command", parser_class=AxiParser)

    listing = sub.add_parser("commands", help="list Omarchy's native commands", allow_abbrev=False)
    listing.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="emit JSON instead of TOON")
    listing.add_argument("--group", help="filter by command group")
    listing.add_argument("--all", action="store_true", help="include hidden commands")
    listing.add_argument("--fields", help="comma-separated fields: " + ", ".join(ALL_FIELDS))
    listing.add_argument("--limit", type=int, default=1000, help="maximum rows")

    run = sub.add_parser("run", help="invoke one exact native Omarchy route", allow_abbrev=False)
    run.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="emit JSON instead of TOON")
    run.add_argument("route", help='exact route, e.g. "omarchy hyprland window tile"')
    run.add_argument("args", nargs=argparse.REMAINDER, help="native command arguments after --")

    wins = sub.add_parser("windows", help="list mapped Hyprland windows", allow_abbrev=False)
    wins.add_argument("--fields", help="comma-separated window fields")
    wins.add_argument("--limit", type=int, default=100, help="maximum windows")
    wins.add_argument("--no-daemon", action="store_true", help="query Hyprland directly without daemon")
    wins.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="emit JSON instead of TOON")

    obs = sub.add_parser("observe", help="capture window and emit grounded UI targets", allow_abbrev=False)
    obs.add_argument("--window", help="target window address")
    obs.add_argument("--ascii", action="store_true", help="include 120x40 ASCII spatial canvas")
    obs.add_argument("--crop", help="save 512x512 native crop around ID or cell")
    obs.add_argument("--fields", help="comma-separated element fields")
    obs.add_argument("--limit", type=int, default=100, help="maximum elements")
    obs.add_argument("--no-daemon", action="store_true", help="parse inline without daemon")
    obs.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="emit JSON instead of TOON")

    act = sub.add_parser("act", help="execute gated desktop input action", allow_abbrev=False)
    act_sub = act.add_subparsers(dest="act_action", parser_class=AxiParser)
    for name in ("click", "dblclick"):
        _add_act_target_flags(act_sub.add_parser(name, help=f"{name} on target", allow_abbrev=False))
    drag = act_sub.add_parser("drag", help="drag from source spec to dest spec", allow_abbrev=False)
    drag.add_argument("--from", dest="from_spec", required=True, help="source spec: id:<n>|cell:<A1>|xy:<x,y>")
    drag.add_argument("--to", dest="to_spec", required=True, help="dest spec: id:<n>|cell:<A1>|xy:<x,y>")
    drag.add_argument("--window", help="target window address")
    drag.add_argument("--frame", help="frame_id from observe")
    drag.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="emit JSON instead of TOON")
    scroll = act_sub.add_parser("scroll", help="scroll wheel at target", allow_abbrev=False)
    scroll.add_argument("--dir", dest="direction", required=True, choices=["up", "down", "left", "right"])
    scroll.add_argument("--steps", type=int, default=3, help="scroll steps")
    _add_act_target_flags(scroll)
    typ = act_sub.add_parser("type", help="type literal text", allow_abbrev=False)
    typ_grp = typ.add_mutually_exclusive_group(required=True)
    typ_grp.add_argument("--text", help="literal text to type")
    typ_grp.add_argument("--stdin", action="store_true", help="read text from stdin")
    _add_act_target_flags(typ)
    prs = act_sub.add_parser("press", help="press key or chord", allow_abbrev=False)
    prs.add_argument("--key", required=True, help="key or chord, e.g. Ctrl+Shift+C")
    _add_act_target_flags(prs)

    ann = sub.add_parser("annotate", help="draw non-stealing wayscriber screen overlays", allow_abbrev=False)
    ann_sub = ann.add_subparsers(dest="ann_shape", parser_class=AxiParser)
    for name in ("box", "circle", "line", "arrow"):
        p = ann_sub.add_parser(name, help=f"draw {name} overlay", allow_abbrev=False)
        p.add_argument("--from", dest="from_spec", help="start spec: id:<n>|cell:<A1>|xy:<x,y>")
        p.add_argument("--to", dest="to_spec", help="end spec: id:<n>|cell:<A1>|xy:<x,y>")
        _add_act_target_flags(p)
    ann_txt = ann_sub.add_parser("text", help="write text overlay on screen", allow_abbrev=False)
    ann_txt.add_argument("--text", required=True, help="text label to write on screen")
    _add_act_target_flags(ann_txt)
    for name in ("clear", "hide"):
        p = ann_sub.add_parser(name, help=f"{name} wayscriber overlay", allow_abbrev=False)
        p.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="emit JSON instead of TOON")

    safety = sub.add_parser("safety", help="inspect safety rules and abort watcher", allow_abbrev=False)
    saf_sub = safety.add_subparsers(dest="safety_cmd", parser_class=AxiParser)
    for name in ("status", "rules"):
        p = saf_sub.add_parser(name, help=f"show safety {name}", allow_abbrev=False)
        p.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="emit JSON instead of TOON")

    daemon = sub.add_parser("daemon", help="manage omarchy-automationd", allow_abbrev=False)
    dmn_sub = daemon.add_subparsers(dest="daemon_cmd", parser_class=AxiParser)
    st = dmn_sub.add_parser("start", help="start daemon", allow_abbrev=False)
    st.add_argument("--foreground", action="store_true", help="run in foreground")
    st.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="emit JSON instead of TOON")
    for name in ("stop", "status", "abort"):
        p = dmn_sub.add_parser(name, help=f"{name} daemon", allow_abbrev=False)
        p.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="emit JSON instead of TOON")

    setup = sub.add_parser("setup", help="install hooks, models, systemd, or verify SKILL.md", allow_abbrev=False)
    setup.add_argument("--claude", action="store_true", help="install Claude Code SessionStart hook")
    setup.add_argument("--codex", action="store_true", help="install Codex SessionStart hook")
    setup.add_argument("--opencode", action="store_true", help="install OpenCode plugin")
    setup.add_argument("--models", action="store_true", help="provision icon_detect_v3 OpenVINO IR weights")
    setup.add_argument("--from-dir", help="local model directory for offline install")
    setup.add_argument("--systemd", action="store_true", help="install and enable user systemd service")
    setup.add_argument("--check", action="store_true", help="verify SKILL.md matches generated output")
    setup.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="emit JSON instead of TOON")
    return parser


def _parse_fields(raw: str | None, default: list[str], allowed: list[str], help_cmd: str) -> list[str]:
    if raw is None:
        return default
    fields = [f.strip() for f in raw.split(",") if f.strip()]
    bad = [f for f in fields if f not in allowed]
    if bad:
        raise ValueError(f"unknown field {bad[0]!r}; valid fields: {', '.join(allowed)} ({help_cmd})")
    if not fields:
        raise ValueError("--fields needs at least one field")
    return fields


def _home(as_json: bool) -> int:
    try:
        commands = _registry()
    except (RuntimeError, TypeError) as exc:
        emit_error(str(exc), as_json=as_json)
        return 1
    groups = Counter(str(c.get("group", "other")) for c in commands if not c.get("hidden"))
    focus_groups = [{"group": name, "count": groups[name]} for name in ("hyprland", "windows", "launch") if groups.get(name)]
    daemon_state = "running"
    try:
        rpc_call("safety_status", timeout=0.6)
    except (DaemonUnavailableError, RpcCallError):
        daemon_state = "stopped"
    emit_home(
        bin_path=Path(sys.argv[0]).resolve(),
        description=DESCRIPTION,
        data={"commands": len(commands), "group_count": len(groups), "daemon": daemon_state, "common_groups": focus_groups},
        as_json=as_json,
        helps=[
            "Run `omarchy-automation commands --group hyprland` or `omarchy hyprland focus app <app>` for fast window routing.",
            "Run `omarchy-automation observe --ascii` to inspect UI targets without raw coordinates.",
        ],
    )
    return 0


def _list(args: argparse.Namespace) -> int:
    if args.limit < 1:
        emit_error("--limit must be at least 1", as_json=args.json, help_cmd="omarchy-automation commands --help")
        return 2
    try:
        fields = _parse_fields(args.fields, DEFAULT_FIELDS, ALL_FIELDS, "omarchy-automation commands --help")
        commands = _registry()
    except ValueError as exc:
        emit_error(str(exc), as_json=args.json, help_cmd="omarchy-automation commands --help")
        return 2
    except (RuntimeError, TypeError) as exc:
        emit_error(str(exc), as_json=args.json)
        return 1

    rows = [c for c in commands if args.all or not c.get("hidden")]
    if args.group:
        rows = [c for c in rows if c.get("group") == args.group]
    total = len(rows)
    rows = rows[: args.limit]
    payload = {"count": len(rows), "total": total, "commands": [{f: c.get(f) for f in fields if f in c} for c in rows]}
    helps = [f"Run `omarchy-automation commands --group {args.group or '<group>'} --limit {total}` to list all {total}."] if total > len(rows) else []
    helps.append('Run `omarchy-automation run "<exact route>" -- <native args>` to invoke a listed route.' if rows else "Run `omarchy-automation commands --all` to include hidden commands.")
    emit_result(payload, root_name="commands", as_json=args.json, helps=helps)
    return 0


def _run(args: argparse.Namespace) -> int:
    try:
        commands = _registry()
    except (RuntimeError, TypeError) as exc:
        emit_error(str(exc), as_json=args.json)
        return 1
    route = " ".join(args.route.split())
    if not any(item.get("route") == route for item in commands):
        emit_error(f"unknown Omarchy route {route!r}", as_json=args.json, help_cmd="omarchy-automation commands", code="unknown_route")
        return 2
    native_args = args.args[1:] if args.args[:1] == ["--"] else args.args
    try:
        return subprocess.call([*route.split(), *native_args])
    except FileNotFoundError:
        emit_error("Omarchy's command executable was not found; check the installation", as_json=args.json)
        return 1


def _windows(args: argparse.Namespace) -> int:
    allowed = ["address", "app", "title", "workspace", "focused", "x", "y", "w", "h", "scale"]
    try:
        fields = _parse_fields(args.fields, WINDOW_DEFAULT_FIELDS, allowed, "omarchy-automation windows --help")
        if args.no_daemon:
            from compositor import HyprlandCompositor

            raw_wins = [w.to_dict() for w in HyprlandCompositor().list_windows()]
            res = {"count": len(raw_wins), "total": len(raw_wins), "windows": raw_wins}
        else:
            res = rpc_call("windows")
    except ValueError as exc:
        emit_error(str(exc), as_json=args.json, help_cmd="omarchy-automation windows --help")
        return 2
    except DaemonUnavailableError as exc:
        emit_error(str(exc), as_json=args.json, help_cmd="Run `omarchy-automation daemon start` (or pass `--no-daemon`)")
        return 1
    except (RpcCallError, RuntimeError, OSError) as exc:
        emit_error(str(exc), as_json=args.json)
        return 1

    rows = res.get("windows", [])[: args.limit]
    payload = {"count": len(rows), "total": res.get("total", len(rows)), "windows": [{f: w.get(f) for f in fields if f in w} for w in rows]}
    emit_result(payload, root_name="windows", as_json=args.json, helps=["Run `omarchy-automation observe --window <address> --ascii` to inspect a window."])
    return 0


def _maybe_reexec_venv() -> None:
    import os

    venv_py = Path(__file__).resolve().parents[1] / ".venv" / "bin" / "python"
    if venv_py.is_file() and Path(sys.executable).resolve() != venv_py.resolve():
        os.execv(str(venv_py), [str(venv_py), str(Path(__file__).resolve().parent / "omarchy-automation"), *sys.argv[1:]])


def _observe(args: argparse.Namespace) -> int:
    allowed = ["id", "kind", "label", "cell", "neighbor", "box", "confidence", "dhash"]
    try:
        fields = _parse_fields(args.fields, ELEMENT_DEFAULT_FIELDS, allowed, "omarchy-automation observe --help")
        if args.no_daemon:
            _maybe_reexec_venv()
            from daemon import AutomationService

            res = AutomationService().handle("observe", {"window": args.window, "ascii": args.ascii, "crop": args.crop, "limit": args.limit})
        else:
            res = rpc_call("observe", {"window": args.window, "ascii": args.ascii, "crop": args.crop, "limit": args.limit}, timeout=45.0)
    except ValueError as exc:
        emit_error(str(exc), as_json=args.json, help_cmd="omarchy-automation observe --help")
        return 2
    except DaemonUnavailableError as exc:
        emit_error(str(exc), as_json=args.json, help_cmd="Run `omarchy-automation daemon start` (or pass `--no-daemon`)")
        return 1
    except (RpcCallError, RuntimeError, OSError) as exc:
        emit_error(str(exc), as_json=args.json, code=getattr(exc, "code", "error"), help_cmd=getattr(exc, "help_cmd", None))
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
    if "ascii_map" in res:
        payload["ascii_map"] = res["ascii_map"]
    if "crop_path" in res:
        payload["crop_path"] = res["crop_path"]
    helps = []
    if res.get("total", len(elems)) > len(elems):
        helps.append(f"Run `omarchy-automation observe --limit {res['total']}` to see all {res['total']} targets.")
    helps.append("Run `omarchy-automation observe --crop <id|cell>` for a 512x512 zoom crop.")
    emit_result(payload, root_name="observe", as_json=args.json, helps=helps)
    return 0


def _act(args: argparse.Namespace) -> int:
    if not args.act_action:
        emit_error("act subcommand required (click|dblclick|drag|scroll|type|press)", as_json=args.json, help_cmd="omarchy-automation act --help")
        return 2
    params: dict[str, Any] = {"action": args.act_action, "window": getattr(args, "window", None), "frame_id": getattr(args, "frame", None)}
    if args.act_action in ("click", "dblclick", "scroll", "type", "press"):
        if getattr(args, "target", None) is not None:
            params["target"] = args.target
        if getattr(args, "cell", None) is not None:
            params["cell"] = args.cell
        if getattr(args, "xy", None) is not None:
            try:
                px, py = [int(v.strip()) for v in args.xy.split(",")]
                params["xy"] = [px, py]
            except ValueError:
                emit_error("invalid --xy format; expected X,Y", as_json=args.json, code="usage_error")
                return 2
    if args.act_action == "drag":
        params["from"] = args.from_spec
        params["to"] = args.to_spec
    if args.act_action == "scroll":
        params["dir"] = args.direction
        params["steps"] = args.steps
    if args.act_action == "type":
        params["text"] = sys.stdin.read() if args.stdin else args.text
    if args.act_action == "press":
        params["key"] = args.key

    try:
        res = rpc_call("act", params, timeout=60.0)
    except DaemonUnavailableError as exc:
        emit_error(str(exc), as_json=args.json, help_cmd="Run `omarchy-automation daemon start`")
        return 1
    except RpcCallError as exc:
        emit_error(str(exc), as_json=args.json, code=exc.code, help_cmd=exc.help_cmd)
        return 1
    emit_result(res, root_name="act", as_json=args.json)
    return 0


def _annotate(args: argparse.Namespace) -> int:
    if not args.ann_shape:
        emit_error("annotate shape required (box|arrow|circle|line|text|clear|hide)", as_json=args.json, help_cmd="omarchy-automation annotate --help")
        return 2
    params: dict[str, Any] = {
        "shape": args.ann_shape,
        "window": getattr(args, "window", None),
        "frame_id": getattr(args, "frame", None),
    }
    for attr, key in (("target", "target"), ("cell", "cell"), ("from_spec", "from"), ("to_spec", "to"), ("text", "text")):
        val = getattr(args, attr, None)
        if val is not None:
            params[key] = val
    if getattr(args, "xy", None) is not None:
        try:
            px, py = [int(v.strip()) for v in args.xy.split(",")]
            params["xy"] = [px, py]
        except ValueError:
            emit_error("invalid --xy format; expected X,Y", as_json=args.json, code="usage_error")
            return 2
    try:
        res = rpc_call("annotate", params, timeout=30.0)
    except DaemonUnavailableError as exc:
        emit_error(str(exc), as_json=args.json, help_cmd="Run `omarchy-automation daemon start`")
        return 1
    except RpcCallError as exc:
        emit_error(str(exc), as_json=args.json, code=exc.code, help_cmd=exc.help_cmd)
        return 1
    emit_result(res, root_name="annotate", as_json=args.json)
    return 0


def _safety(args: argparse.Namespace) -> int:
    if args.safety_cmd == "rules":
        from safety import load_policy

        pol = load_policy()
        emit_result({"rules_path": str(pol.rules_path), "strict_exit": pol.strict_exit, "prompt_timeout_sec": pol.prompt_timeout_sec, "patterns": list(pol.patterns), "allow_apps": list(pol.allow_apps)}, root_name="rules", as_json=args.json)
        return 0
    if args.safety_cmd == "status":
        try:
            emit_result(rpc_call("safety_status"), root_name="safety", as_json=args.json)
            return 0
        except DaemonUnavailableError as exc:
            emit_error(str(exc), as_json=args.json, help_cmd="Run `omarchy-automation daemon start`")
            return 1
    emit_error("safety subcommand required (status|rules)", as_json=args.json, help_cmd="omarchy-automation safety --help")
    return 2


def _daemon(args: argparse.Namespace) -> int:
    cmd = args.daemon_cmd
    if cmd == "start":
        if args.foreground:
            from daemon import serve_forever

            serve_forever()
            return 0
        start_daemon_background()
        emit_result({"daemon": "starting", "socket": str(daemon_socket_path())}, root_name="daemon", as_json=args.json)
        return 0
    if cmd == "status":
        try:
            emit_result({"running": True, **rpc_call("safety_status", timeout=1.0)}, root_name="daemon", as_json=args.json)
            return 0
        except DaemonUnavailableError:
            emit_result({"running": False, "socket": str(daemon_socket_path())}, root_name="daemon", as_json=args.json)
            return 0
    if cmd == "abort":
        try:
            emit_result(rpc_call("abort", timeout=1.0), root_name="daemon", as_json=args.json)
            return 0
        except DaemonUnavailableError:
            emit_result({"aborted": False, "had_active_run": False, "note": "daemon stopped (no-op)"}, root_name="daemon", as_json=args.json)
            return 0
    if cmd == "stop":
        sock = daemon_socket_path()
        if not sock.exists():
            emit_result({"stopped": True, "note": "already stopped (no-op)"}, root_name="daemon", as_json=args.json)
            return 0
        subprocess.run(["pkill", "-f", "scripts/daemon.py"], capture_output=True, check=False)
        emit_result({"stopped": True}, root_name="daemon", as_json=args.json)
        return 0
    emit_error("daemon subcommand required (start|stop|status|abort)", as_json=args.json, help_cmd="omarchy-automation daemon --help")
    return 2


def _setup(args: argparse.Namespace) -> int:
    from setup_integrations import check_skill_md, install_hooks, install_systemd, write_skill_md

    if args.check:
        ok = check_skill_md()
        if not ok:
            emit_error("SKILL.md is out of date", as_json=args.json, help_cmd="Run `omarchy-automation setup` to regenerate SKILL.md", code="stale_skill")
            return 1
        emit_result({"skill_in_sync": True}, root_name="setup", as_json=args.json)
        return 0
    out: dict[str, Any] = {}
    if args.models:
        _maybe_reexec_venv()
        from models import provision_icon_detect_v3

        out["models"] = provision_icon_detect_v3(from_dir=Path(args.from_dir) if args.from_dir else None)
    if args.systemd:
        out["systemd"] = install_systemd()
    if args.claude or args.codex or args.opencode or (not args.models and not args.systemd):
        write_skill_md()
        out["hooks"] = install_hooks(claude=args.claude, codex=args.codex, opencode=args.opencode)
        out["skill"] = "updated"
    emit_result(out, root_name="setup", as_json=args.json)
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) == 1 and argv[0] in ("--version", "-v", "-V"):
        print(VERSION)
        return 0
    parser = _parser()
    if not argv or argv == ["--json"]:
        return _home(argv == ["--json"])
    args = parser.parse_args(argv)
    dispatch = {"commands": _list, "run": _run, "windows": _windows, "observe": _observe, "act": _act, "annotate": _annotate, "safety": _safety, "daemon": _daemon, "setup": _setup}
    handler = dispatch.get(args.command)
    if handler is None:
        parser.print_help(sys.stdout)
        return 0
    return handler(args)


if __name__ == "__main__":
    raise SystemExit(main())
