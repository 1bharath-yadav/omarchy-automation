#!/usr/bin/env python3
"""Small AXI interface for discovering and invoking native Omarchy commands."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess
import sys
from collections import Counter

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

# Keep this path free of the Omarchy command graph for fast version probes.
if len(sys.argv) == 2 and sys.argv[1] in ("--version", "-v", "-V"):
    from version import VERSION

    print(VERSION)
    raise SystemExit(0)

from axi_format import emit_error, emit_result, emit_home
from version import VERSION

DESCRIPTION = "Discover and run native Omarchy commands with concise agent-facing output."
DEFAULT_FIELDS = ["route", "summary", "group"]
ALL_FIELDS = ["route", "summary", "group", "args", "requires_sudo", "hidden"]


def _registry() -> list[dict]:
    try:
        result = subprocess.run(
            ["omarchy", "commands", "--json"],
            check=False,
            capture_output=True,
            text=True,
        )
    except FileNotFoundError:
        raise RuntimeError("omarchy was not found on PATH; install or activate Omarchy first") from None
    if result.returncode:
        detail = result.stderr.strip() or result.stdout.strip()
        raise RuntimeError(detail or f"omarchy commands --json exited {result.returncode}")
    try:
        payload = json.loads(result.stdout)
    except json.JSONDecodeError:
        raise RuntimeError("Omarchy returned invalid JSON from `omarchy commands --json`") from None
    if not isinstance(payload, dict) or not isinstance(payload.get("commands"), list):
        raise RuntimeError("Omarchy command registry has an unexpected format")
    return [item for item in payload["commands"] if isinstance(item, dict) and item.get("route")]


class AxiHelpFormatter(argparse.ArgumentDefaultsHelpFormatter, argparse.RawDescriptionHelpFormatter):
    pass


class AxiParser(argparse.ArgumentParser):
    def __init__(self, *args, **kwargs):
        kwargs.setdefault("formatter_class", AxiHelpFormatter)
        super().__init__(*args, **kwargs)

    def error(self, message: str) -> None:
        emit_error(message, help_cmd=f"{self.prog} --help", code="usage_error")
        self.print_help(sys.stdout)
        raise SystemExit(2)


def _parser() -> argparse.ArgumentParser:
    parser = AxiParser(
        prog="omarchy-automation",
        description=DESCRIPTION,
        allow_abbrev=False,
    )
    parser.add_argument("--json", action="store_true", help="emit JSON instead of TOON")
    sub = parser.add_subparsers(dest="command", parser_class=AxiParser)

    listing = sub.add_parser(
        "commands",
        help="list Omarchy's native commands",
        allow_abbrev=False,
        epilog=(
            "Examples:\n"
            "  omarchy-automation commands --group hyprland\n"
            "  omarchy-automation commands --fields route,summary,args\n"
            "  omarchy-automation commands --all"
        ),
    )
    listing.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="emit JSON instead of TOON")
    listing.add_argument("--group", help="filter by command group")
    listing.add_argument("--all", action="store_true", help="include hidden commands")
    listing.add_argument("--fields", help="comma-separated fields: " + ", ".join(ALL_FIELDS))
    listing.add_argument("--limit", type=int, default=1000, help="maximum rows")

    run = sub.add_parser(
        "run",
        help="invoke one exact native Omarchy route",
        allow_abbrev=False,
        epilog=(
            "Examples:\n"
            '  omarchy-automation run "omarchy hyprland window tile"\n'
            '  omarchy-automation run "omarchy theme set" -- catppuccin'
        ),
    )
    run.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="emit JSON instead of TOON")
    run.add_argument("route", help='exact route, e.g. "omarchy hyprland window tile"')
    run.add_argument("args", nargs=argparse.REMAINDER, help="native command arguments after --")

    return parser


def _fields(raw: str | None) -> list[str]:
    if raw is None:
        return DEFAULT_FIELDS
    fields = [field.strip() for field in raw.split(",") if field.strip()]
    invalid = [field for field in fields if field not in ALL_FIELDS]
    if invalid:
        raise ValueError(f"unknown field {invalid[0]!r}; valid fields: {', '.join(ALL_FIELDS)}")
    if not fields:
        raise ValueError("--fields needs at least one field")
    return fields


def _home(as_json: bool) -> int:
    try:
        commands = _registry()
    except RuntimeError as exc:
        emit_error(str(exc), as_json=as_json)
        return 1
    groups = Counter(str(command.get("group", "other")) for command in commands if not command.get("hidden"))
    focus_groups = [
        {"group": name, "count": groups[name]}
        for name in ("hyprland", "windows", "launch")
        if groups.get(name)
    ]
    emit_home(
        bin_path=Path(sys.argv[0]).resolve(),
        description=DESCRIPTION,
        data={
            "commands": len(commands),
            "group_count": len(groups),
            "common_groups": focus_groups,
        },
        as_json=as_json,
        helps=["Run `omarchy-automation commands --group hyprland` to list window-management routes."],
    )
    return 0


def _list(args: argparse.Namespace) -> int:
    if args.limit < 1:
        emit_error("--limit must be at least 1", as_json=args.json, help_cmd="omarchy-automation commands --help")
        return 2
    try:
        fields = _fields(args.fields)
        commands = _registry()
    except ValueError as exc:
        emit_error(str(exc), as_json=args.json, help_cmd="omarchy-automation commands --help")
        return 2
    except RuntimeError as exc:
        emit_error(str(exc), as_json=args.json)
        return 1

    rows = [command for command in commands if args.all or not command.get("hidden")]
    if args.group:
        rows = [command for command in rows if command.get("group") == args.group]
    total = len(rows)
    rows = rows[: args.limit]
    payload = {
        "count": len(rows),
        "total": total,
        "commands": [{field: command.get(field) for field in fields if field in command} for command in rows],
    }
    helps = []
    if total > len(rows):
        helps.append(f"Run `omarchy-automation commands --group {args.group or '<group>'} --limit {total}` to list all {total} matching commands.")
    if rows:
        helps.append("Run `omarchy-automation run \"<exact route>\" -- <native args>` to invoke a listed route.")
    else:
        helps.append("Run `omarchy-automation commands --all` to include hidden commands.")
    emit_result(payload, root_name="commands", as_json=args.json, helps=helps)
    return 0


def _run(args: argparse.Namespace) -> int:
    try:
        commands = _registry()
    except RuntimeError as exc:
        emit_error(str(exc), as_json=args.json)
        return 1
    route = " ".join(args.route.split())
    command = next((item for item in commands if item.get("route") == route), None)
    if command is None:
        emit_error(
            f"unknown Omarchy route {route!r}",
            as_json=args.json,
            help_cmd="omarchy-automation commands",
            code="unknown_route",
            exit_code=2,
        )
        return 2
    native_args = args.args[1:] if args.args[:1] == ["--"] else args.args
    # Do not use a shell: user-supplied arguments remain literal argv entries.
    try:
        return subprocess.call([*route.split(), *native_args])
    except FileNotFoundError:
        emit_error("Omarchy's command executable was not found; check the installation", as_json=args.json)
        return 1


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) == 1 and argv[0] in ("--version", "-v", "-V"):
        print(VERSION)
        return 0
    parser = _parser()
    if not argv or argv == ["--json"]:
        # argparse is not the home view; AXI favors live data on bare invocation.
        return _home(argv == ["--json"])
    args = parser.parse_args(argv)
    if args.command is None:
        parser.print_help(sys.stdout)
        return 0
    if args.command == "commands":
        return _list(args)
    if args.command == "run":
        return _run(args)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
