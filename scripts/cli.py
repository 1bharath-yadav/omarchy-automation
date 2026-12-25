#!/usr/bin/env python3
"""AXI CLI for Omarchy route discovery, non-AT-SPI screen grounding, and gated input."""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from collections import Counter
from pathlib import Path
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from act_cli import handle_act, register_act_parser
from annotate_cli import handle_annotate, register_annotate_parser
from axi_format import emit_error, emit_home, emit_result
from observe_cli import handle_observe, register_observe_parser
from rpc_client import (
    DaemonUnavailableError,
    RpcCallError,
    daemon_socket_path,
    rpc_call,
    start_daemon_background,
    stop_daemon,
)
from stream_cli import handle_stream, register_stream_parser
from swarm_cli import handle_swarm, register_swarm_parser
from version import VERSION

DESCRIPTION = "Discover Omarchy routes and run non-AT-SPI grounded desktop actions with safety gates."
DEFAULT_FIELDS = ["route", "summary", "group"]
ALL_FIELDS = ["route", "summary", "group", "args", "requires_sudo", "hidden"]
WINDOW_DEFAULT_FIELDS = ["address", "app", "title", "workspace", "focused"]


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


def _add_act_target_flags(sub: argparse.ArgumentParser, *, for_act: bool = False) -> None:
    sub.add_argument("--target", type=int, help="element ID from observe")
    sub.add_argument("--cell", help="grid cell A1..H8 from observe")
    sub.add_argument("--xy", help="explicit logical x,y escape hatch")
    sub.add_argument("--window", help="target window address")
    sub.add_argument("--frame", help="frame_id from observe")
    if for_act:
        sub.add_argument("--observe", action="store_true", help="return fresh observe targets after execution")
        sub.add_argument("--expect-change", action="store_true", help="report no_change if pixels do not change")
        sub.add_argument("--restore-focus", action="store_true", help="restore previous window focus after execution")
        sub.add_argument("--speed", choices=["fast", "balanced", "deliberate"], help="pointer cadence preset")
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

    ws = sub.add_parser("workspace", help="switch Hyprland workspace without raw hyprctl", allow_abbrev=False)
    ws.add_argument("target", help="workspace number (e.g. 9) or name")
    ws.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="emit JSON instead of TOON")

    win = sub.add_parser("window", help="focus, move, or close a Hyprland window", allow_abbrev=False)
    win.add_argument("window_action", choices=["focus", "move", "close"], help="window action")
    win.add_argument("--window", help="window address (default: active/focused)")
    win.add_argument("--workspace", help="destination workspace for move")
    win.add_argument("--follow", action="store_true", help="follow window when moving workspace")
    win.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="emit JSON instead of TOON")

    register_observe_parser(sub, AxiParser)
    register_act_parser(sub, AxiParser, _add_act_target_flags)
    register_annotate_parser(sub, AxiParser, _add_act_target_flags)
    register_stream_parser(sub, AxiParser)
    register_swarm_parser(sub, AxiParser)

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
    for name in ("stop", "status", "abort", "interrupt"):
        p = dmn_sub.add_parser(name, help=f"{name} daemon", allow_abbrev=False)
        p.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="emit JSON instead of TOON")
    steer_p = dmn_sub.add_parser("steer", help="queue steering note for active or next task", allow_abbrev=False)
    sgrp = steer_p.add_mutually_exclusive_group(required=True)
    sgrp.add_argument("--text", help="steering instruction text")
    sgrp.add_argument("--stdin", action="store_true", help="read steering text from stdin")
    steer_p.add_argument("--no-interrupt", action="store_true", help="queue steering note without interrupting running batch")
    steer_p.add_argument("--ttl-sec", type=float, help="override steering note TTL seconds (default 30)")
    steer_p.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="emit JSON instead of TOON")

    aud = sub.add_parser("audit", help="inspect audit log and compile replay macros", allow_abbrev=False)
    aud_sub = aud.add_subparsers(dest="audit_cmd", parser_class=AxiParser)
    aud_tail = aud_sub.add_parser("tail", help="show recent audit entries", allow_abbrev=False)
    aud_tail.add_argument("--app", help="filter by app class substring")
    aud_tail.add_argument("-n", "--limit", "--last", dest="limit", type=int, default=20, help="max entries")
    aud_tail.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="emit JSON instead of TOON")
    aud_cmp = aud_sub.add_parser("compile", help="compile recent ok acts into an act run macro", allow_abbrev=False)
    aud_cmp.add_argument("--app", help="filter by app class substring")
    aud_cmp.add_argument("--window", help="pin target window address")
    aud_cmp.add_argument("--last", type=int, default=20, help="max steps to include")
    aud_cmp.add_argument("--since-min", type=float, help="only include entries from the last N minutes")
    aud_cmp.add_argument("--out", help="write compiled macro JSON to file")
    aud_cmp.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="emit JSON instead of TOON")

    setup = sub.add_parser("setup", help="install hooks, models, systemd, Hyprland rule, or verify SKILL.md", allow_abbrev=False)
    for flg, htxt in (
        ("--claude", "install Claude Code SessionStart hook"),
        ("--codex", "install Codex SessionStart hook"),
        ("--opencode", "install OpenCode plugin"),
        ("--models", "provision icon_detect_v3 OpenVINO IR weights"),
        ("--systemd", "install and enable user systemd service"),
        ("--hypr", "install or update ~/.config/hypr/omarchy-hud.lua"),
        ("--check", "verify SKILL.md matches generated output"),
    ):
        setup.add_argument(flg, action="store_true", help=htxt)
    setup.add_argument("--from-dir", help="local model directory for offline install")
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
    from safety import load_policy

    pol = load_policy()
    home_dir = Path.home()
    prefs_file = home_dir / ".agents" / "memories" / "preferences.md"
    mem_recall = home_dir / ".agents" / "scripts" / "mem-recall"
    companion = [
        name
        for name, probe in (
            ("omarchy-hud", shutil.which("omarchy-hud") is not None),
            ("tts-say", shutil.which("tts-say") is not None),
            ("omaviz", (home_dir / ".agents" / "skills" / "omaviz").exists()),
        )
        if probe
    ]
    emit_home(
        bin_path=Path(sys.argv[0]).resolve(),
        description=DESCRIPTION,
        data={
            "commands": len(commands),
            "group_count": len(groups),
            "daemon": daemon_state,
            "action_speed": pol.action_speed,
            "rules_path": str(pol.rules_path),
            "spotlight": "Super+x | omarchy-shell shell toggle io.github.maajix.spotlight '{}'",
            "memory": {
                "prefs": str(prefs_file) if prefs_file.is_file() else "",
                "recall": str(mem_recall) if mem_recall.is_file() else "",
            },
            "skill": str(Path(__file__).resolve().parents[1] / "SKILL.md"),
            "companion": companion,
            "common_groups": focus_groups,
        },
        as_json=as_json,
        helps=[
            "Prefs & Memory: run `mem-recall \"<topic>\"` or read `~/.agents/memories/preferences.md`; check `oa safety rules`.",
            "Quick Launch & Routing: press `Super+x` for Spotlight, run `omarchy-automation commands --group hyprland` or `omarchy` routes (NEVER raw `hyprctl`).",
            "Observe: run `oa observe --ascii` to inspect UI targets without raw coordinates.",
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

            comp = HyprlandCompositor()
            raw_wins = [w.to_dict() for w in comp.list_windows()]
            res = {"count": len(raw_wins), "total": len(raw_wins), "windows": raw_wins}
            ws_name = comp.active_workspace_name()
            if ws_name:
                res["active_workspace"] = ws_name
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
    payload: dict[str, Any] = {"count": len(rows), "total": res.get("total", len(rows)), "windows": [{f: w.get(f) for f in fields if f in w} for w in rows]}
    if res.get("active_workspace"):
        payload["active_workspace"] = res["active_workspace"]
    emit_result(payload, root_name="windows", as_json=args.json, helps=["Run `oa observe --window <address> --ascii` to inspect a window."])
    return 0


def _workspace(args: argparse.Namespace) -> int:
    from compositor import CompositorError, HyprlandCompositor

    comp = HyprlandCompositor()
    try:
        if str(args.target).strip().lower() in ("current", "active"):
            target = comp.active_workspace_name() or str(args.target)
        else:
            comp.switch_workspace(args.target)
            target = args.target
    except CompositorError as exc:
        emit_error(str(exc), as_json=args.json)
        return 1
    emit_result({"workspace": target, "status": "ok"}, root_name="workspace", as_json=args.json)
    return 0


def _window(args: argparse.Namespace) -> int:
    from compositor import CompositorError, HyprlandCompositor

    comp = HyprlandCompositor()
    try:
        if args.window_action == "focus":
            if not args.window:
                emit_error("focus requires --window <address>", as_json=args.json, help_cmd="oa windows")
                return 2
            comp.focus_window(args.window)
            payload: dict[str, Any] = {"action": "focus", "window": args.window, "status": "ok"}
        elif args.window_action == "move":
            if not args.workspace:
                emit_error("move requires --workspace <target>", as_json=args.json, help_cmd="oa window --help")
                return 2
            comp.move_window_workspace(args.workspace, address=args.window, follow=args.follow)
            payload = {"action": "move", "workspace": args.workspace, "window": args.window or "active", "status": "ok"}
        else:
            comp.close_window(args.window)
            payload = {"action": "close", "window": args.window or "active", "status": "ok"}
    except CompositorError as exc:
        emit_error(str(exc), as_json=args.json)
        return 1
    emit_result(payload, root_name="window", as_json=args.json)
    return 0


def _maybe_reexec_venv() -> None:
    import os

    venv_py = Path(__file__).resolve().parents[1] / ".venv" / "bin" / "python"
    if venv_py.is_file() and Path(sys.executable).resolve() != venv_py.resolve():
        os.execv(str(venv_py), [str(venv_py), str(Path(__file__).resolve().parent / "omarchy-automation"), *sys.argv[1:]])


def _observe(args: argparse.Namespace) -> int:
    return handle_observe(args, parse_fields_fn=_parse_fields, maybe_reexec_venv_fn=_maybe_reexec_venv, rpc_call_fn=rpc_call, emit_error_fn=emit_error, emit_result_fn=emit_result, daemon_err_cls=DaemonUnavailableError, rpc_err_cls=RpcCallError)


def _act(args: argparse.Namespace) -> int:
    return handle_act(args, rpc_call_fn=rpc_call, emit_error_fn=emit_error, emit_result_fn=emit_result, daemon_err_cls=DaemonUnavailableError, rpc_err_cls=RpcCallError)


def _annotate(args: argparse.Namespace) -> int:
    return handle_annotate(args, rpc_call_fn=rpc_call, emit_error_fn=emit_error, emit_result_fn=emit_result, daemon_err_cls=DaemonUnavailableError, rpc_err_cls=RpcCallError)


def _stream(args: argparse.Namespace) -> int:
    return handle_stream(args, rpc_call_fn=rpc_call, emit_error_fn=emit_error, emit_result_fn=emit_result, daemon_err_cls=DaemonUnavailableError, rpc_err_cls=RpcCallError)


def _swarm(args: argparse.Namespace) -> int:
    return handle_swarm(args, emit_error_fn=emit_error, emit_result_fn=emit_result)


def _safety(args: argparse.Namespace) -> int:
    if args.safety_cmd == "rules":
        from safety import load_policy

        pol = load_policy()
        apps_summary = {k: {"speed": v.speed, "instructions": v.instructions} for k, v in pol.app_rules.items()}
        emit_result({"rules_path": str(pol.rules_path), "strict_exit": pol.strict_exit, "prompt_timeout_sec": pol.prompt_timeout_sec, "action_speed": pol.action_speed, "patterns": list(pol.patterns), "allow_apps": list(pol.allow_apps), "deny_apps": list(pol.deny_apps), "deny_titles": list(pol.deny_titles), "deny_titles_browser": list(pol.deny_titles_browser), "app_rules": apps_summary}, root_name="rules", as_json=args.json)
        return 0
    if args.safety_cmd != "status":
        emit_error("safety subcommand required (status|rules)", as_json=args.json, help_cmd="omarchy-automation safety --help")
        return 2
    try:
        emit_result(rpc_call("safety_status"), root_name="safety", as_json=args.json)
        return 0
    except DaemonUnavailableError as exc:
        emit_error(str(exc), as_json=args.json, help_cmd="Run `omarchy-automation daemon start`")
        return 1


def _daemon(args: argparse.Namespace) -> int:
    cmd = args.daemon_cmd
    if cmd == "start":
        if args.foreground:
            from daemon import serve_forever

            serve_forever()
            return 0
        try:
            start_daemon_background()
        except (DaemonUnavailableError, RuntimeError, OSError) as exc:
            emit_error(str(exc), as_json=args.json, help_cmd="Enable `oa-lease.service` via `omarchy-automation setup --systemd`")
            return 1
        payload: dict[str, Any] = {"daemon": "ready", "target": "oa-session.target", "socket": str(daemon_socket_path())}
    elif cmd == "status":
        from lease_client import lease_status

        lease = lease_status()
        try:
            payload = {"running": True, **rpc_call("safety_status", timeout=1.0)}
        except DaemonUnavailableError:
            payload = {"running": False, "socket": str(daemon_socket_path())}
        if lease is not None:
            payload["lease"] = lease
    elif cmd in ("abort", "interrupt"):
        try:
            payload = rpc_call(cmd, timeout=1.0)
        except DaemonUnavailableError:
            key = "aborted" if cmd == "abort" else "interrupted"
            payload = {key: False, "had_active_run": False, "note": "daemon stopped (no-op)"}
    elif cmd == "steer":
        text = sys.stdin.read() if args.stdin else args.text
        steer_params: dict[str, Any] = {"text": text, "interrupt": not args.no_interrupt}
        if args.ttl_sec is not None:
            steer_params["ttl_sec"] = args.ttl_sec
        try:
            payload = rpc_call("steer", steer_params, timeout=1.5)
        except DaemonUnavailableError as exc:
            emit_error(str(exc), as_json=args.json, help_cmd="Run `omarchy-automation daemon start`")
            return 1
        except RpcCallError as exc:
            emit_error(str(exc), as_json=args.json, code=exc.code, help_cmd=exc.help_cmd)
            return 1
    elif cmd == "stop":
        stopped = stop_daemon()
        payload = {"stopped": stopped, "target": "oa-session.target"}
    else:
        emit_error("daemon subcommand required (start|stop|status|abort|interrupt|steer)", as_json=args.json, help_cmd="omarchy-automation daemon --help")
        return 2
    emit_result(payload, root_name="daemon", as_json=args.json)
    return 0


def _setup(args: argparse.Namespace) -> int:
    from setup_integrations import (
        check_skill_md,
        install_hooks,
        install_hypr_rule,
        install_systemd,
        write_skill_md,
    )

    if args.check:
        if not check_skill_md():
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
    if getattr(args, "hypr", False):
        out["hypr"] = install_hypr_rule()
    if args.claude or args.codex or args.opencode or (not args.models and not args.systemd and not getattr(args, "hypr", False)):
        write_skill_md()
        out["hooks"] = install_hooks(claude=args.claude, codex=args.codex, opencode=args.opencode)
        out["skill"] = "updated"
    emit_result(out, root_name="setup", as_json=args.json)
    return 0


def _audit(args: argparse.Namespace) -> int:
    from audit_macro import compile_audit_macro, read_audit_entries

    if args.audit_cmd == "tail":
        entries = read_audit_entries(limit=max(1, args.limit * 3))
        if args.app:
            entries = [e for e in entries if args.app.lower() in str(e.get("app") or "").lower()]
        rows = [
            {k: e.get(k, "") for k in ("ts", "event", "app", "action", "target", "status", "rule")}
            for e in entries[-args.limit :]
        ]
        emit_result({"count": len(rows), "entries": rows}, root_name="audit", as_json=args.json)
        return 0
    if args.audit_cmd == "compile":
        entries = read_audit_entries(limit=500)
        macro = compile_audit_macro(entries, app=args.app, window=args.window, last=args.last, since_min=args.since_min)
        if args.out:
            out_path = Path(args.out).expanduser()
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(json.dumps({"window": macro["window"], "steps": macro["steps"]}, indent=2) + "\n", encoding="utf-8")
            emit_result({"out": str(out_path), "step_count": macro["step_count"], "window": macro["window"]}, root_name="macro", as_json=args.json)
        else:
            emit_result(macro, root_name="macro", as_json=args.json)
        return 0
    emit_error("audit subcommand required (tail|compile)", as_json=args.json, help_cmd="omarchy-automation audit --help")
    return 2


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) == 1 and argv[0] in ("--version", "-v", "-V"):
        print(VERSION)
        return 0
    parser = _parser()
    if not argv or argv == ["--json"]:
        return _home(argv == ["--json"])
    args = parser.parse_args(argv)
    dispatch = {"commands": _list, "run": _run, "windows": _windows, "workspace": _workspace, "window": _window, "observe": _observe, "act": _act, "annotate": _annotate, "stream": _stream, "swarm": _swarm, "safety": _safety, "daemon": _daemon, "audit": _audit, "setup": _setup}
    handler = dispatch.get(args.command)
    return handler(args) if handler else (parser.print_help(sys.stdout) or 0)


if __name__ == "__main__":
    raise SystemExit(main())
