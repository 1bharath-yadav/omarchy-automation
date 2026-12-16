#!/usr/bin/python3
"""AXI-compliant CLI entrypoint for ``linux-automation``."""

from __future__ import annotations

import os
from pathlib import Path
import sys

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

# Zero-import leaf --version fast-path before loading parser or formatters.
if len(sys.argv) == 2 and sys.argv[1] in ("--version", "-v", "-V"):
    from version import VERSION

    sys.stdout.write(f"linux-automation {VERSION}\n")
    sys.exit(0)

import argparse
import signal
import subprocess
import time

import axi_format
import daemon_client

# Default AXI minimal column schemas (AXI §2: 3-4 fields by default; full fields via --fields)
WINDOW_LIST_DEFAULT_FIELDS = ["address", "class", "title", "workspace"]
WINDOW_ACTIVE_DEFAULT_FIELDS = ["address", "class", "title", "workspace", "bounds_logical"]
WORKSPACE_LIST_DEFAULT_FIELDS = ["id", "name", "windows", "slots_free"]
MONITOR_LIST_DEFAULT_FIELDS = ["name", "logical_size", "scale", "active_workspace"]
RULE_LIST_DEFAULT_FIELDS = ["id", "enabled", "match", "actions"]
A11Y_DEFAULT_FIELDS = ["ref", "role", "name"]


class AxiArgumentParser(argparse.ArgumentParser):
    """Fail loud on invalid flags/arguments with exit code 2 and inline subcommand help on stdout."""

    def _active_subparser(self) -> argparse.ArgumentParser:
        if self._subparsers is None:
            return self
        choices_map: dict[str, argparse.ArgumentParser] = {}
        for action in self._subparsers._actions:
            if isinstance(action, argparse._SubParsersAction):
                choices_map.update(action.choices)
        for tok in sys.argv[1:]:
            if tok in choices_map:
                return choices_map[tok]
        return self

    def error(self, message: str):
        target_parser = self._active_subparser()
        help_line = f"{target_parser.prog} --help"
        usage_block = target_parser.format_help()
        axi_format.emit_error(
            message,
            help_cmd=help_line,
            help_block=usage_block,
            code="usage_error",
            as_json=("--json" in sys.argv),
        )
        sys.exit(axi_format.EXIT_USAGE)


def _shared_flags_parent(*, with_defaults: bool) -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(add_help=False)
    default_false = False if with_defaults else argparse.SUPPRESS
    default_none = None if with_defaults else argparse.SUPPRESS
    p.add_argument("--json", action="store_true", default=default_false, help="Emit structured JSON on stdout")
    p.add_argument("--fields", type=str, default=default_none, help="Comma-separated fields to project")
    p.add_argument("--autostart", action="store_true", default=default_false, help="Autostart linux-automationd if stopped")
    return p


def build_parser() -> AxiArgumentParser:
    root_shared = _shared_flags_parent(with_defaults=True)
    sub_shared = _shared_flags_parent(with_defaults=False)

    parser = AxiArgumentParser(
        prog="linux-automation",
        description="AXI-compliant Arch + Hyprland desktop perception and automation CLI",
        parents=[root_shared],
    )
    parser.add_argument("--version", "-v", "-V", action="store_true", help="Print version and exit")
    sub = parser.add_subparsers(dest="command", help="Available subcommands")

    # daemon
    p_d = sub.add_parser("daemon", parents=[sub_shared], help="Manage linux-automationd user daemon")
    p_d.add_argument("action", choices=["status", "start", "stop", "serve"], nargs="?", default="status")

    # lease
    p_l = sub.add_parser("lease", parents=[sub_shared], help="Inspect or revoke active input lease")
    p_l.add_argument("action", choices=["status", "acquire", "release", "revoke"])
    p_l.add_argument("--lease-id", dest="lease_id", type=str)
    p_l.add_argument("--reason", type=str, default="panic")
    p_l.add_argument("--detach", action="store_true", help="Keep CLI-acquired lease alive up to TTL")
    p_l.add_argument("--ttl-ms", dest="ttl_ms", type=int, default=10000)

    # record
    p_r = sub.add_parser("record", parents=[sub_shared], help="External screen recording control")
    p_r.add_argument("action", choices=["start", "stop", "status"])
    p_r.add_argument("--region", type=str, help="Optional region geometry 'x,y wxh'")
    p_r.add_argument("--output", type=str, help="Output file path")

    # screenshot
    p_shot = sub.add_parser("screenshot", parents=[sub_shared], help="Take privacy-masked screenshot")
    p_shot.add_argument("mode", choices=["fullscreen", "monitor", "active", "region"], nargs="?", default="fullscreen")
    p_shot.add_argument("--window", type=str)
    p_shot.add_argument("--region", type=str, help="Explicit geometry 'x,y wxh'")
    p_shot.add_argument("--delay", type=float, default=0.0)
    p_shot.add_argument("--output", type=str)

    # ocr
    p_ocr = sub.add_parser("ocr", parents=[sub_shared], help="Extract text via masked OCR pipeline")
    p_ocr.add_argument("source", choices=["region", "clipboard", "file", "active", "monitor", "fullscreen"], nargs="?", default="active")
    p_ocr.add_argument("--file", type=str)
    p_ocr.add_argument("--window", type=str)
    p_ocr.add_argument("--region", type=str)
    p_ocr.add_argument("--boxes", action="store_true")

    # clipboard
    p_clip = sub.add_parser("clipboard", parents=[sub_shared], help="Privacy-filtered clipboard operations")
    p_clip.add_argument("action", choices=["copy", "paste", "history", "clear"], nargs="?", default="paste")
    p_clip.add_argument("--text", type=str)

    # notify
    p_not = sub.add_parser("notify", parents=[sub_shared], help="Send desktop notification")
    p_not.add_argument("summary", type=str)
    p_not.add_argument("body", type=str, nargs="?", default="")

    # window / workspace / monitor
    p_win = sub.add_parser(
        "window",
        parents=[sub_shared],
        help="Hyprland window inspection and real-time actions",
        epilog=(
            "Examples:\n"
            "  linux-automation window list\n"
            "  linux-automation window focus --target 0x55a1...\n"
            "  linux-automation window move --target 2 --window 0x55a1... --silent\n"
            "  linux-automation window move-pixel --target \"100 200\" --window 0x55a1..."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_win.add_argument(
        "action",
        choices=[
            "focus", "move", "move-pixel", "resize", "resize-pixel",
            "close", "kill", "float", "tile", "fullscreen",
            "minimize", "maximize", "pin", "center", "active", "list",
        ],
    )
    p_win.add_argument("--target", type=str, help="Target selector (CLASS|0xADDR|title:X) or value ('WORKSPACE', 'X Y', 'W H')")
    p_win.add_argument("--window", type=str, help="Explicit window selector/address (0xADDR|class:X|title:X)")
    p_win.add_argument("--silent", action="store_true", help="Move window silently without switching workspace focus")

    p_ws = sub.add_parser("workspace", parents=[sub_shared], help="Non-destructive workspace hygiene")
    p_ws.add_argument("action", choices=["focus", "movetoworkspace", "toggle_special", "list", "organize"])
    p_ws.add_argument("target", type=str, nargs="?")
    p_ws.add_argument("--dry-run", dest="dry_run", action="store_true")

    p_mon = sub.add_parser("monitor", parents=[sub_shared], help="Monitor inspection and focus")
    p_mon.add_argument("action", choices=["list", "active", "focus"])
    p_mon.add_argument("target", type=str, nargs="?")

    p_rule = sub.add_parser(
        "rule",
        parents=[sub_shared],
        help="Persistent reactive window rules on Hyprland openwindow",
        epilog=(
            "Examples:\n"
            "  linux-automation rule list\n"
            "  linux-automation rule add --class pavucontrol --float --size 800x600 --center\n"
            "  linux-automation rule add --title \"Picture-in-Picture\" --float --pin --workspace 2\n"
            "  linux-automation rule remove --id r_1234abcd"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_rule.add_argument("action", choices=["list", "add", "remove", "enable", "disable", "reload"], nargs="?", default="list")
    p_rule.add_argument("target", type=str, nargs="?", help="Rule ID for remove/enable/disable")
    p_rule.add_argument("--id", dest="rule_id", type=str, help="Explicit rule ID")
    p_rule.add_argument("--class", dest="rule_class", type=str, help="Match window class (regex/substring)")
    p_rule.add_argument("--title", dest="rule_title", type=str, help="Match window title (regex/substring)")
    p_rule.add_argument("--on-workspace", dest="on_workspace", type=str, help="Only match windows opening on workspace")
    float_grp = p_rule.add_mutually_exclusive_group()
    float_grp.add_argument("--float", dest="rule_float", action="store_true", default=None, help="Float matching window")
    float_grp.add_argument("--tile", dest="rule_float", action="store_false", help="Tile matching window")
    p_rule.add_argument("--center", action="store_true", help="Center floating window")
    p_rule.add_argument("--pin", action="store_true", help="Pin floating window across workspaces")
    p_rule.add_argument("--workspace", dest="rule_workspace", type=str, help="Route window to target workspace")
    p_rule.add_argument("--follow", action="store_true", help="Switch focus when routing to workspace (default silent)")
    p_rule.add_argument("--size", type=str, help="Resize window (WxH, e.g. 800x600)")
    p_rule.add_argument("--move-pixel", dest="move_pixel", type=str, help="Move window to pixel coords ('X Y' or 'X,Y')")
    fs_grp = p_rule.add_mutually_exclusive_group()
    fs_grp.add_argument("--fullscreen", dest="rule_fullscreen", action="store_const", const="fullscreen")
    fs_grp.add_argument("--maximize", dest="rule_fullscreen", action="store_const", const="maximized")
    p_rule.add_argument("--focus", action="store_true", help="Focus matching window on open")
    p_rule.add_argument("--apply", action="store_true", help="Also apply immediately to matching open windows")

    # launch
    p_la = sub.add_parser("launch", parents=[sub_shared], help="Launch app inside planned workspace")
    p_la.add_argument("app", type=str)
    p_la.add_argument("--workspace", "-w", type=str)
    p_la.add_argument("--background", action="store_true")

    # mouse / keyboard
    p_m = sub.add_parser("mouse", parents=[sub_shared], help="Mouse input under lease guard")
    p_m.add_argument("action", choices=["move", "click", "doubleclick", "rightclick", "drag", "scroll"])
    p_m.add_argument("x", type=int, nargs="?", default=None)
    p_m.add_argument("y", type=int, nargs="?", default=None)
    p_m.add_argument("--to-x", dest="to_x", type=int, default=None)
    p_m.add_argument("--to-y", dest="to_y", type=int, default=None)
    p_m.add_argument("--dx", type=int, default=0)
    p_m.add_argument("--dy", type=int, default=0)
    p_m.add_argument("--lease-id", dest="lease_id", type=str)

    p_k = sub.add_parser("keyboard", parents=[sub_shared], help="Keyboard input under lease guard")
    p_k.add_argument("action", choices=["type", "hotkey"])
    p_k.add_argument("text", type=str)
    p_k.add_argument("--window", type=str)
    p_k.add_argument("--lease-id", dest="lease_id", type=str)

    # a11y
    p_a = sub.add_parser("a11y", parents=[sub_shared], help="AT-SPI2 semantic accessibility automation")
    p_a.add_argument("action", choices=["check", "switch", "apps", "tree", "find", "click", "type", "read", "act"])
    p_a.add_argument("state", nargs="?", choices=["status", "on", "off"])
    p_a.add_argument("--ref", type=str, help="AT-SPI @ref handle a:<nonce>:<w_epoch>:<seq>")
    p_a.add_argument("--expected-epoch", dest="expected_epoch", type=str)
    p_a.add_argument("--allow-pointer-fallback", dest="allow_pointer_fallback", action="store_true")
    p_a.add_argument("--app", type=str)
    p_a.add_argument("--role", type=str)
    p_a.add_argument("--name", type=str)
    p_a.add_argument("--text", type=str)
    p_a.add_argument("--depth", type=int, default=6)
    p_a.add_argument("--path", type=str)

    # browser
    p_b = sub.add_parser("browser", parents=[sub_shared], help="Optional CDP browser CLI")
    p_b.add_argument("action", choices=["status", "open", "click", "type", "scroll", "extract", "screenshot", "pdf"])
    p_b.add_argument("--url", type=str)
    p_b.add_argument("--selector", type=str)
    p_b.add_argument("--text", type=str)
    p_b.add_argument("--direction", choices=["up", "down", "left", "right"], default="down")
    p_b.add_argument("--amount", type=int, default=500)
    p_b.add_argument("--output", type=str)

    # wait_for / learn / doctor / setup
    p_w = sub.add_parser("wait_for", parents=[sub_shared], help="Wait for Hyprland socket2 event")
    p_w.add_argument("event", type=str)
    p_w.add_argument("--match", type=str)
    p_w.add_argument("--timeout", type=float, default=10.0)

    sub.add_parser("learn", parents=[sub_shared], help="Rebuild Hyprland keybindings knowledge cache")
    sub.add_parser("doctor", parents=[sub_shared], help="Verify backend health without sudo")

    p_setup = sub.add_parser("setup", parents=[sub_shared], help="Install/repair AXI SessionStart hooks or verify SKILL.md sync")
    p_setup.add_argument("--target", choices=["all", "claude", "codex", "opencode"], default="all")
    p_setup.add_argument("--scope", choices=["user", "project"], default="user")
    p_setup.add_argument("--check", action="store_true", help="Verify SKILL.md stays synchronized with CLI surface")

    return parser


def _fail(msg: str, *, code: str = "error", help_cmd: str | None = None, as_json: bool = False, exit_code: int = axi_format.EXIT_ERROR) -> int:
    axi_format.emit_error(msg, help_cmd=help_cmd, code=code, as_json=as_json)
    return exit_code


def _daemon_call(op: str, params: dict | None = None, *, args, expected_epoch: str | None = None, lease_id: str | None = None) -> tuple[bool, dict]:
    try:
        resp = daemon_client.call(
            op, params, expected_epoch=expected_epoch, lease_id=lease_id, autostart=bool(args.autostart)
        )
    except daemon_client.DaemonUnavailableError as e:
        return False, {"code": "daemon_unavailable", "message": str(e), "help": "systemctl --user start linux-automation.service"}
    if not resp.get("ok"):
        err = resp.get("error") or {}
        return False, {"code": err.get("code", "daemon_error"), "message": err.get("message", "daemon error"), "retry": err.get("retry")}
    return True, {"data": resp.get("data"), "epoch": resp.get("epoch")}


def _flatten_a11y_for_toon(nodes: list[dict]) -> list[dict]:
    flat: list[dict] = []

    def _walk(item: dict) -> None:
        flat.append({
            "ref": item.get("ref", ""),
            "role": item.get("role", ""),
            "name": item.get("name", ""),
            "bounds": item.get("bounds"),
            "actions": item.get("actions", []),
        })
        for child in item.get("children", []):
            _walk(child)

    for n in nodes:
        _walk(n)
    return flat


def _home_view(args) -> int:
    import coords
    import hyprland

    health = daemon_client.daemon_alive(timeout=0.25)
    if health:
        ok_w, res_w = _daemon_call("window.active", args=args)
        ok_m, res_m = _daemon_call("monitors.list", args=args)
        active = res_w["data"] if ok_w else None
        monitors = res_m["data"] if ok_m else []
    else:
        mons = hyprland.get_json("monitors") or []
        active = hyprland.summarize_window(hyprland.get_json("activewindow"), mons) or None
        monitors = [
            {
                "name": m.get("name"),
                "logical_size": f"{coords.monitor_logical_size(m)[0]}x{coords.monitor_logical_size(m)[1]}",
                "scale": m.get("scale"),
            }
            for m in mons
        ]

    focused_brief = (
        {
            "address": active.get("address"),
            "class": active.get("class"),
            "title": active.get("title"),
            "workspace": active.get("workspace"),
        }
        if active
        else None
    )
    status = {
        "daemon": "running" if health else "stopped",
        "epoch": health.get("active_epoch") if health else None,
        "monitors": [
            {"name": m.get("name"), "logical_size": m.get("logical_size"), "scale": m.get("scale")}
            for m in monitors
        ],
        "focused_window": focused_brief,
    }
    helps = [
        "linux-automation window list",
        "linux-automation a11y find --role \"push button\" --name \"<label>\"",
        "linux-automation doctor",
    ]
    axi_format.emit_home_view(
        os.path.abspath(sys.argv[0]) if sys.argv[0] else __file__,
        "AXI-compliant Arch + Hyprland desktop perception and automation CLI.",
        status,
        helps,
        as_json=args.json,
    )
    return axi_format.EXIT_OK


def _direct_window_action(hyprland, args) -> dict:
    """Fallback window action execution when linux-automationd is stopped."""
    act = args.action
    win_sel = args.window
    target = args.target
    clients = hyprland.get_json("clients") or []
    active_raw = hyprland.get_json("activewindow") or {}
    active_addr = hyprland.normalize_address(active_raw.get("address"))
    lookup = win_sel or (target if act in ("focus", "close", "kill", "float", "tile", "fullscreen", "maximize", "minimize", "pin", "center") and target else None)
    win = hyprland.resolve_window(lookup, clients=clients) if lookup else (active_raw or None)
    addr = hyprland.normalize_address((win or {}).get("address")) or win_sel or ""
    ws_id = ((win or {}).get("workspace") or {}).get("id") if isinstance((win or {}).get("workspace"), dict) else (win or {}).get("workspace")
    is_floating = bool((win or {}).get("floating", False))
    fs_mode = int((win or {}).get("fullscreen", 0) or 0)

    if act == "focus":
        sel = win_sel or target or ""
        if win and addr and addr == active_addr:
            return {"ok": True, "action": "focus", "address": addr, "status": "already focused (no-op)"}
        hyprland.focus_window(sel)
        return {"ok": True, "action": "focus", "target": sel, "address": addr or None}
    if act == "move":
        if not target:
            return {"ok": False, "code": "usage_error", "message": "--target WORKSPACE is required"}
        if win and str(ws_id) == str(target):
            return {"ok": True, "action": "move", "address": addr, "workspace": target, "status": f"already on workspace {target} (no-op)"}
        hyprland.move_window_to_workspace(target, target=win_sel, silent=bool(args.silent))
        return {"ok": True, "action": "move", "address": addr or None, "workspace": target, "silent": bool(args.silent)}
    if act == "move-pixel":
        parts = (target or "").split()
        if len(parts) != 2:
            return {"ok": False, "code": "usage_error", "message": "move-pixel target must be 'X Y', e.g. '100 200'"}
        hyprland.move_window_pixel(int(parts[0]), int(parts[1]), target=win_sel, relative=False)
        return {"ok": True, "action": "move-pixel", "address": addr or None, "x": int(parts[0]), "y": int(parts[1])}
    if act == "resize":
        parts = (target or "").split()
        if len(parts) != 2:
            return {"ok": False, "code": "usage_error", "message": "resize target must be 'W H', e.g. '20 -10'"}
        hyprland.resize_window(int(parts[0]), int(parts[1]), target=win_sel)
        return {"ok": True, "action": "resize", "address": addr or None, "dw": int(parts[0]), "dh": int(parts[1])}
    if act == "resize-pixel":
        parts = (target or "").split()
        if len(parts) != 2:
            return {"ok": False, "code": "usage_error", "message": "resize-pixel target must be 'W H', e.g. '800 600'"}
        hyprland.resize_window_pixel(int(parts[0]), int(parts[1]), target=win_sel, relative=False)
        return {"ok": True, "action": "resize-pixel", "address": addr or None, "width": int(parts[0]), "height": int(parts[1])}
    if act == "float":
        if win and is_floating:
            return {"ok": True, "action": "float", "address": addr, "status": "already floating (no-op)"}
        hyprland.set_window_float("on" if win else "toggle", target=win_sel)
        return {"ok": True, "action": "float", "address": addr or None}
    if act == "tile":
        if win and not is_floating:
            return {"ok": True, "action": "tile", "address": addr, "status": "already tiled (no-op)"}
        hyprland.set_window_float("off" if win else "toggle", target=win_sel)
        return {"ok": True, "action": "tile", "address": addr or None}
    if act == "fullscreen":
        if win and fs_mode == 2:
            return {"ok": True, "action": "fullscreen", "address": addr, "status": "already fullscreen (no-op)"}
        hyprland.set_window_fullscreen("fullscreen", "set" if win else "toggle", target=win_sel)
        return {"ok": True, "action": "fullscreen", "address": addr or None}
    if act == "maximize":
        if win and fs_mode == 1:
            return {"ok": True, "action": "maximize", "address": addr, "status": "already maximized (no-op)"}
        hyprland.set_window_fullscreen("maximized", "set" if win else "toggle", target=win_sel)
        return {"ok": True, "action": "maximize", "address": addr or None}
    if act == "minimize":
        if win and str(ws_id) == "special:minimized":
            return {"ok": True, "action": "minimize", "address": addr, "status": "already minimized (no-op)"}
        hyprland.move_window_to_workspace("special:minimized", target=win_sel, silent=True)
        return {"ok": True, "action": "minimize", "address": addr or None}
    if act == "pin":
        hyprland.pin_window(target=win_sel)
        return {"ok": True, "action": "pin", "address": addr or None}
    if act == "center":
        hyprland.center_window(target=win_sel)
        return {"ok": True, "action": "center", "address": addr or None}
    if act == "close":
        if win_sel and not win:
            return {"ok": True, "action": "close", "target": window_sel, "status": "already closed (no-op)"}
        hyprland.close_window(target=win_sel)
        return {"ok": True, "action": "close", "address": addr or None}
    if act == "kill":
        if win_sel and not win:
            return {"ok": True, "action": "kill", "target": window_sel, "status": "already closed (no-op)"}
        hyprland.run_hyprctl("kill")
        return {"ok": True, "action": "kill"}
    return {"ok": False, "code": "usage_error", "message": f"unsupported window action {act!r}"}


def _handle_window_workspace_monitor(args, fields: list[str] | None) -> int:
    import hyprland

    use_daemon = daemon_client.socket_path().exists() or bool(args.autostart)

    if args.command == "window":
        if args.action == "active":
            ok, res = _daemon_call("window.active", args=args) if use_daemon else (False, {})
            if ok:
                data = res["data"]
            else:
                mons = hyprland.get_json("monitors") or []
                raw = hyprland.get_json("activewindow")
                data = hyprland.summarize_window(raw, mons)
            if not data:
                return _fail("no active Hyprland window", code="no_window", as_json=args.json)
            eff_fields = fields if (fields or args.json) else WINDOW_ACTIVE_DEFAULT_FIELDS
            axi_format.emit_result(data, root_name="window", as_json=args.json, fields=eff_fields)
            return axi_format.EXIT_OK

        if args.action == "list":
            ok, res = _daemon_call("windows.list", args=args) if use_daemon else (False, {})
            if ok:
                data = res["data"]
            else:
                mons = hyprland.get_json("monitors") or []
                active_raw = hyprland.get_json("activewindow") or {}
                active_addr = hyprland.normalize_address(active_raw.get("address"))
                data = [
                    hyprland.summarize_window(c, mons, active_addr=active_addr)
                    for c in (hyprland.get_json("clients") or [])
                ]
            eff_fields = fields if (fields or args.json) else WINDOW_LIST_DEFAULT_FIELDS
            helps = [
                "linux-automation window focus --target <address>",
                "linux-automation window move --target <workspace> --window <address> --silent",
                "linux-automation window list --fields address,class,title,workspace,bounds_logical,floating",
            ] if data else ["linux-automation launch \"<app>\""]
            axi_format.emit_result(
                data,
                root_name="windows",
                as_json=args.json,
                fields=eff_fields,
                total_count=len(data),
                empty_message="0 windows mapped",
                helps=helps,
            )
            return axi_format.EXIT_OK

        if use_daemon:
            ok, res = _daemon_call(
                "window.action",
                {"action": args.action, "target": args.target, "window": args.window, "silent": bool(args.silent)},
                args=args,
            )
            if not ok:
                code = res.get("code", "window_error")
                exit_c = axi_format.EXIT_USAGE if code == "usage_error" else axi_format.EXIT_ERROR
                return _fail(res["message"], code=code, help_cmd=res.get("help"), as_json=args.json, exit_code=exit_c)
            out = res["data"]
        else:
            out = _direct_window_action(hyprland, args)
            if not out.get("ok", True):
                code = out.get("code", "window_error")
                exit_c = axi_format.EXIT_USAGE if code == "usage_error" else axi_format.EXIT_ERROR
                return _fail(out["message"], code=code, as_json=args.json, exit_code=exit_c)

        helps = ["linux-automation window list"] if args.action in ("close", "kill", "move") else None
        axi_format.emit_result(out, root_name="window", as_json=args.json, helps=helps)
        return axi_format.EXIT_OK

    if args.command == "workspace":
        if args.action == "list":
            ok, res = _daemon_call("workspaces.list", args=args) if use_daemon else (False, {})
            if ok:
                data = res["data"]
            else:
                clients = hyprland.get_json("clients") or []
                data = [hyprland.summarize_workspace(ws, clients=clients) for ws in (hyprland.get_json("workspaces") or [])]
            eff_fields = fields if (fields or args.json) else WORKSPACE_LIST_DEFAULT_FIELDS
            helps = [
                "linux-automation workspace focus <id>",
                "linux-automation workspace organize",
            ] if data else None
            axi_format.emit_result(
                data,
                root_name="workspaces",
                as_json=args.json,
                fields=eff_fields,
                total_count=len(data),
                empty_message="0 workspaces found",
                helps=helps,
            )
            return axi_format.EXIT_OK
        if args.action == "organize":
            ok, res = _daemon_call("workspace.ensure", {"dry_run": args.dry_run}, args=args)
            if not ok:
                return _fail(res["message"], code=res["code"], help_cmd=res.get("help"), as_json=args.json)
            axi_format.emit_result(res["data"], root_name="workspace", as_json=args.json)
            return axi_format.EXIT_OK
        if args.action == "focus":
            hyprland.focus_workspace(args.target or "1")
        elif args.action == "movetoworkspace":
            hyprland.move_window_to_workspace(args.target or "1")
        elif args.action == "toggle_special":
            hyprland.toggle_special(args.target or "special")
        axi_format.emit_result({"ok": True, "action": args.action, "target": args.target}, root_name="workspace", as_json=args.json)
        return axi_format.EXIT_OK

    # monitor
    if args.action == "list":
        ok, res = _daemon_call("monitors.list", args=args) if use_daemon else (False, {})
        if ok:
            data = res["data"]
        else:
            data = [hyprland.summarize_monitor(m) for m in (hyprland.get_json("monitors") or [])]
        eff_fields = fields if (fields or args.json) else MONITOR_LIST_DEFAULT_FIELDS
        axi_format.emit_result(
            data,
            root_name="monitors",
            as_json=args.json,
            fields=eff_fields,
            total_count=len(data),
            empty_message="0 monitors found",
        )
        return axi_format.EXIT_OK
    if args.action == "active":
        ws = hyprland.get_json("activeworkspace") or {}
        mon_id = ws.get("monitorID", 0)
        mons = hyprland.get_json("monitors") or []
        mon = next((m for m in mons if m.get("id") == mon_id), mons[0] if mons else {})
        summarized = hyprland.summarize_monitor(mon) if mon else {}
        eff_fields = fields if (fields or args.json) else MONITOR_LIST_DEFAULT_FIELDS
        axi_format.emit_result(summarized, root_name="monitor", as_json=args.json, fields=eff_fields)
        return axi_format.EXIT_OK
    hyprland.dispatch_lua(f'hl.dsp.focus({{ monitor = "{hyprland._lua_quote(args.target or "")}" }})')
    axi_format.emit_result({"ok": True, "action": "focus", "target": args.target}, root_name="monitor", as_json=args.json)
    return axi_format.EXIT_OK


def _handle_rule(args, fields: list[str] | None) -> int:
    import window_rules

    use_daemon = daemon_client.socket_path().exists() or bool(args.autostart)

    if args.action == "list":
        if use_daemon:
            ok, res = _daemon_call("rule.list", args=args)
            if not ok:
                return _fail(res["message"], code=res["code"], help_cmd=res.get("help"), as_json=args.json)
            data = res["data"]
        else:
            data = [window_rules.summarize_rule(r) for r in window_rules.load_rules()]
        eff_fields = fields if (fields or args.json) else RULE_LIST_DEFAULT_FIELDS
        axi_format.emit_result(
            data,
            root_name="rules",
            as_json=args.json,
            fields=eff_fields,
            total_count=len(data),
            empty_message="0 reactive window rules configured",
            helps=[
                "linux-automation rule add --class <pattern> --float --center",
                "linux-automation rule add --class <pattern> --workspace <ws>",
            ],
        )
        return axi_format.EXIT_OK

    if args.action == "reload":
        if use_daemon:
            ok, res = _daemon_call("rule.reload", args=args)
            if not ok:
                return _fail(res["message"], code=res["code"], help_cmd=res.get("help"), as_json=args.json)
            axi_format.emit_result(res["data"], root_name="rule", as_json=args.json)
            return axi_format.EXIT_OK
        loaded = window_rules.load_rules()
        axi_format.emit_result(
            {"reloaded": True, "count": len(loaded), "path": str(window_rules.rules_path())},
            root_name="rule",
            as_json=args.json,
        )
        return axi_format.EXIT_OK

    if args.action == "add":
        payload = {
            "id": args.rule_id,
            "class_pattern": args.rule_class,
            "title_pattern": args.rule_title,
            "workspace_pattern": args.on_workspace,
            "float": args.rule_float,
            "center": bool(args.center),
            "pin": bool(args.pin),
            "workspace": args.rule_workspace,
            "silent": not bool(args.follow),
            "size": args.size,
            "move_pixel": args.move_pixel,
            "fullscreen": args.rule_fullscreen,
            "focus": bool(args.focus),
            "apply_existing": bool(args.apply),
        }
        if use_daemon:
            ok, res = _daemon_call("rule.add", payload, args=args)
            if not ok:
                code = res.get("code", "rule_error")
                exit_c = axi_format.EXIT_USAGE if code == "usage_error" else axi_format.EXIT_ERROR
                return _fail(res["message"], code=code, help_cmd=res.get("help"), as_json=args.json, exit_code=exit_c)
            axi_format.emit_result(res["data"], root_name="rule", as_json=args.json)
            return axi_format.EXIT_OK
        try:
            new_rule = window_rules.normalize_rule(payload)
        except ValueError as e:
            return _fail(str(e), code="usage_error", help_cmd="linux-automation rule --help", as_json=args.json, exit_code=axi_format.EXIT_USAGE)
        rules = window_rules.load_rules()
        if any(r["id"] == new_rule["id"] for r in rules):
            return _fail(f"window rule {new_rule['id']!r} already exists", code="rule_exists", as_json=args.json)
        rules.append(new_rule)
        window_rules.save_rules(rules)
        axi_format.emit_result(window_rules.summarize_rule(new_rule), root_name="rule", as_json=args.json)
        return axi_format.EXIT_OK

    rid = (args.rule_id or args.target or "").strip()
    if not rid:
        return _fail(f"--id or positional ID is required for rule {args.action}", code="usage_error", help_cmd="linux-automation rule list", as_json=args.json, exit_code=axi_format.EXIT_USAGE)

    if args.action == "remove":
        if use_daemon:
            ok, res = _daemon_call("rule.remove", {"id": rid}, args=args)
            if not ok:
                return _fail(res["message"], code=res["code"], help_cmd="linux-automation rule list", as_json=args.json)
            axi_format.emit_result(res["data"], root_name="rule", as_json=args.json)
            return axi_format.EXIT_OK
        rules = window_rules.load_rules()
        kept = [r for r in rules if r["id"] != rid]
        if len(kept) == len(rules):
            return _fail(f"window rule {rid!r} not found", code="rule_not_found", help_cmd="linux-automation rule list", as_json=args.json)
        window_rules.save_rules(kept)
        axi_format.emit_result({"removed": True, "id": rid}, root_name="rule", as_json=args.json)
        return axi_format.EXIT_OK

    enabled = args.action == "enable"
    if use_daemon:
        ok, res = _daemon_call("rule.set", {"id": rid, "enabled": enabled}, args=args)
        if not ok:
            return _fail(res["message"], code=res["code"], help_cmd="linux-automation rule list", as_json=args.json)
        axi_format.emit_result(res["data"], root_name="rule", as_json=args.json)
        return axi_format.EXIT_OK
    rules = window_rules.load_rules()
    target_rule = next((r for r in rules if r["id"] == rid), None)
    if target_rule is None:
        return _fail(f"window rule {rid!r} not found", code="rule_not_found", help_cmd="linux-automation rule list", as_json=args.json)
    target_rule["enabled"] = enabled
    window_rules.save_rules(rules)
    axi_format.emit_result(window_rules.summarize_rule(target_rule), root_name="rule", as_json=args.json)
    return axi_format.EXIT_OK


def _handle_a11y(args, fields: list[str] | None) -> int:
    import accessibility

    if args.action == "check":
        axi_format.emit_result(accessibility.check_available(), root_name="a11y_check", as_json=args.json)
        return axi_format.EXIT_OK
    if args.action == "switch":
        axi_format.emit_result(accessibility.session_switch(args.state or "status"), root_name="a11y_switch", as_json=args.json)
        return axi_format.EXIT_OK
    if args.action == "apps":
        apps = accessibility.list_applications()
        axi_format.emit_result(
            apps,
            root_name="apps",
            as_json=args.json,
            fields=fields,
            total_count=len(apps),
            empty_message="0 AT-SPI apps registered",
            helps=["linux-automation a11y tree --app \"<name>\""] if apps else None,
        )
        return axi_format.EXIT_OK

    if args.action in ("tree", "find"):
        op = "a11y.tree" if args.action == "tree" else "a11y.find"
        params = {"app": args.app, "max_depth": args.depth}
        if args.action == "find":
            params.update({"role": args.role, "name": args.name})
        ok, res = _daemon_call(op, params, args=args)
        if not ok:
            return _fail(res["message"], code=res["code"], help_cmd=res.get("help"), as_json=args.json)
        payload = res["data"]
        if args.json:
            axi_format.emit_result(payload, root_name="a11y", as_json=True)
            return axi_format.EXIT_OK
        nodes = payload.get("nodes") if isinstance(payload, dict) and "nodes" in payload else payload
        flat = _flatten_a11y_for_toon(nodes or [])
        total = payload.get("node_count", len(flat)) if isinstance(payload, dict) else len(flat)
        eff_fields = fields if fields else A11Y_DEFAULT_FIELDS
        helps = [
            f"epoch: {res.get('epoch')}",
            "linux-automation a11y click --ref <ref>",
            "linux-automation a11y find --fields ref,role,name,bounds,actions",
        ] if flat else ["linux-automation a11y apps"]
        axi_format.emit_result(
            flat,
            root_name="nodes",
            as_json=False,
            fields=eff_fields,
            total_count=total,
            empty_message="0 matching AT-SPI nodes found",
            helps=helps,
        )
        return axi_format.EXIT_OK

    if args.action in ("click", "type", "read", "act"):
        path = [int(p) for p in args.path.split(",")] if args.path else None
        if not (args.ref or path is not None or args.app or args.role or args.name):
            return _fail("pass --ref, --path, or (--app / --role / --name)", code="usage_error", as_json=args.json, exit_code=axi_format.EXIT_USAGE)
        op = "a11y.read" if args.action == "read" else "a11y.act"
        act_kind = "set_text" if args.action == "type" else "click"
        params = {
            "op": act_kind,
            "ref": args.ref,
            "path": path,
            "app": args.app,
            "role": args.role,
            "name": args.name,
            "text": args.text,
            "allow_pointer_fallback": bool(getattr(args, "allow_pointer_fallback", False)),
        }
        ok, res = _daemon_call(op, params, args=args, expected_epoch=args.expected_epoch)
        if not ok:
            return _fail(res["message"], code=res["code"], help_cmd=res.get("help"), as_json=args.json)
        axi_format.emit_result(res["data"], root_name="a11y", as_json=args.json)
        return axi_format.EXIT_OK

    return _fail(f"unsupported a11y action {args.action}", code="usage_error", as_json=args.json, exit_code=axi_format.EXIT_USAGE)


def _handle_daemon_and_lease(args) -> int:
    if args.command == "daemon":
        if args.action == "serve":
            import daemon
            daemon.run_server()
            return axi_format.EXIT_OK
        if args.action == "status":
            health = daemon_client.daemon_alive()
            data = {"running": health is not None, **(health or {"socket": str(daemon_client.socket_path())})}
            axi_format.emit_result(data, root_name="daemon", as_json=args.json)
            return axi_format.EXIT_OK
        if args.action == "start":
            ok = daemon_client.ensure_running(timeout=3.0)
            if not ok:
                return _fail("failed to start linux-automationd", code="daemon_start_failed", as_json=args.json)
            axi_format.emit_result({"running": True, **(daemon_client.daemon_alive() or {})}, root_name="daemon", as_json=args.json)
            return axi_format.EXIT_OK
        if args.action == "stop":
            health = daemon_client.daemon_alive()
            subprocess.run(["systemctl", "--user", "stop", "linux-automation.service"], capture_output=True, check=False)
            if health and health.get("pid") and daemon_client.daemon_alive(timeout=0.3):
                try:
                    os.kill(int(health["pid"]), signal.SIGTERM)
                except OSError:
                    pass
                time.sleep(0.2)
            axi_format.emit_result({"running": False, "stopped": True}, root_name="daemon", as_json=args.json)
            return axi_format.EXIT_OK

    # lease
    if args.action == "revoke":
        if daemon_client.daemon_alive(timeout=0.4) is None:
            axi_format.emit_result({"revoked": False, "reason": "daemon stopped (no-op)"}, root_name="lease", as_json=args.json)
            return axi_format.EXIT_OK
        ok, res = _daemon_call("lease.revoke", {"reason": args.reason}, args=args, lease_id=args.lease_id)
        if not ok:
            return _fail(res["message"], code=res["code"], as_json=args.json)
        axi_format.emit_result(res["data"], root_name="lease", as_json=args.json)
        return axi_format.EXIT_OK
    if args.action == "status":
        health = daemon_client.daemon_alive()
        axi_format.emit_result({"active_lease": health.get("active_lease") if health else None, "daemon_running": health is not None}, root_name="lease", as_json=args.json)
        return axi_format.EXIT_OK
    if args.action == "acquire":
        ok, res = _daemon_call("lease.acquire", {"bind_connection": not args.detach, "ttl_ms": args.ttl_ms}, args=args)
        if not ok:
            return _fail(res["message"], code=res["code"], help_cmd=res.get("help"), as_json=args.json)
        axi_format.emit_result(res["data"], root_name="lease", as_json=args.json)
        return axi_format.EXIT_OK
    if args.action == "release":
        ok, res = _daemon_call("lease.release", {}, args=args, lease_id=args.lease_id)
        if not ok:
            return _fail(res["message"], code=res["code"], help_cmd=res.get("help"), as_json=args.json)
        axi_format.emit_result(res["data"], root_name="lease", as_json=args.json)
        return axi_format.EXIT_OK
    return axi_format.EXIT_USAGE


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    if getattr(args, "version", False):
        sys.stdout.write(f"linux-automation {axi_format.VERSION}\n")
        return axi_format.EXIT_OK
    if not args.command:
        return _home_view(args)

    fields = [f.strip() for f in args.fields.split(",") if f.strip()] if getattr(args, "fields", None) else None

    if args.command in ("daemon", "lease"):
        return _handle_daemon_and_lease(args)
    if args.command in ("window", "workspace", "monitor"):
        return _handle_window_workspace_monitor(args, fields)
    if args.command == "rule":
        return _handle_rule(args, fields)
    if args.command == "a11y":
        return _handle_a11y(args, fields)

    if args.command == "setup":
        import setup_hooks
        if args.check:
            chk = setup_hooks.check_skill_sync()
            if not chk.get("ok"):
                return _fail(chk["reason"], code=chk.get("code", "skill_drift"), help_cmd="Update SKILL.md CLI surface", as_json=args.json)
            axi_format.emit_result(chk, root_name="setup_check", as_json=args.json)
            return axi_format.EXIT_OK
        rows = setup_hooks.install_hooks(target=args.target, scope=args.scope)
        axi_format.emit_result(
            rows,
            root_name="hooks",
            as_json=args.json,
            total_count=len(rows),
            helps=["linux-automation setup --check"],
        )
        return axi_format.EXIT_OK

    if args.command == "doctor":
        import doctor
        results = doctor.check()
        if args.json:
            axi_format.emit_result(results, as_json=True)
            return axi_format.EXIT_OK
        rep = doctor.summary_report(results)
        eff_fields = fields or ["name", "ok", "detail", "fix"]
        axi_format.emit_result(
            rep["checks"],
            root_name="checks",
            as_json=False,
            fields=eff_fields,
            total_count=len(rep["checks"]),
            helps=[f"{rep['passed']} passed, {rep['failed']} failed. Fixes above are run by you (never runs sudo)."],
        )
        return axi_format.EXIT_OK

    if args.command == "record":
        import screen
        if args.action == "start":
            res = screen.start_recording(region=args.region, output=args.output)
        elif args.action == "stop":
            res = screen.stop_recording()
        else:
            res = screen.recording_status()
        if not res.get("ok"):
            return _fail(res.get("reason", "record error"), code=res.get("code", "record_error"), as_json=args.json)
        axi_format.emit_result(res, root_name="record", as_json=args.json)
        return axi_format.EXIT_OK

    if args.command == "screenshot":
        ok, res = _daemon_call(
            "capture.frame",
            {"mode": args.mode, "window": args.window, "region": args.region, "delay": args.delay, "output": args.output},
            args=args,
        )
        if not ok:
            return _fail(res["message"], code=res["code"], help_cmd=res.get("help"), as_json=args.json)
        axi_format.emit_result(res["data"], root_name="capture", as_json=args.json, fields=fields)
        return axi_format.EXIT_OK

    if args.command == "ocr":
        ok, res = _daemon_call(
            "ocr.read",
            {"source": args.source, "file": args.file, "window": args.window, "region": args.region, "boxes": args.boxes},
            args=args,
        )
        if not ok:
            return _fail(res["message"], code=res["code"], help_cmd=res.get("help"), as_json=args.json)
        axi_format.emit_result(res["data"], root_name="ocr", as_json=args.json, fields=fields)
        return axi_format.EXIT_OK

    if args.command == "clipboard":
        import clipboard
        if args.action == "copy":
            if not args.text:
                return _fail("--text is required for clipboard copy", code="usage_error", as_json=args.json, exit_code=axi_format.EXIT_USAGE)
            clipboard.copy_text(args.text)
            axi_format.emit_result({"ok": True, "action": "copy"}, root_name="clipboard", as_json=args.json)
            return axi_format.EXIT_OK
        if args.action == "clear":
            clipboard.clear_clipboard()
            axi_format.emit_result({"ok": True, "action": "clear"}, root_name="clipboard", as_json=args.json)
            return axi_format.EXIT_OK
        res = clipboard.history_checked() if args.action == "history" else clipboard.paste_text_checked()
        if not res.get("ok"):
            return _fail(res.get("reason", "clipboard blocked"), code=res.get("code", "privacy_blocked"), as_json=args.json)
        if args.action == "history" and not args.json:
            entries = res.get("entries") or []
            rows = [
                {
                    "index": idx,
                    "preview": entry[:80] + ("..." if len(entry) > 80 else ""),
                    "chars": len(entry),
                }
                for idx, entry in enumerate(entries)
            ]
            axi_format.emit_result(
                rows,
                root_name="entries",
                as_json=False,
                fields=fields or ["index", "preview", "chars"],
                total_count=len(rows),
                empty_message="0 clipboard history entries",
                helps=["linux-automation clipboard paste"] if rows else None,
            )
            return axi_format.EXIT_OK
        axi_format.emit_result(res, root_name="clipboard", as_json=args.json)
        return axi_format.EXIT_OK

    if args.command == "mouse":
        ok, res = _daemon_call(
            "input.action",
            {"kind": "mouse", "action": args.action, "x": args.x, "y": args.y, "to_x": args.to_x, "to_y": args.to_y, "dx": args.dx, "dy": args.dy},
            args=args,
            lease_id=args.lease_id,
        )
        if not ok:
            return _fail(res["message"], code=res["code"], help_cmd=res.get("help"), as_json=args.json)
        axi_format.emit_result(res["data"], root_name="mouse", as_json=args.json)
        return axi_format.EXIT_OK

    if args.command == "keyboard":
        ok, res = _daemon_call(
            "input.action",
            {"kind": "keyboard", "action": args.action, "text": args.text, "window": args.window},
            args=args,
            lease_id=args.lease_id,
        )
        if not ok:
            return _fail(res["message"], code=res["code"], help_cmd=res.get("help"), as_json=args.json)
        axi_format.emit_result(res["data"], root_name="keyboard", as_json=args.json)
        return axi_format.EXIT_OK

    if args.command == "launch":
        import api
        ws = api.launch(args.app, workspace=args.workspace, background=args.background)
        axi_format.emit_result(
            {"ok": True, "app": args.app, "workspace": ws, "background": args.background},
            root_name="launch",
            as_json=args.json,
            helps=["linux-automation window list", "linux-automation workspace organize"],
        )
        return axi_format.EXIT_OK

    if args.command == "wait_for":
        ok, res = _daemon_call("wait.event", {"event": args.event, "match": args.match, "timeout": args.timeout}, args=args)
        if not ok:
            return _fail(res["message"], code=res["code"], help_cmd=res.get("help"), as_json=args.json)
        axi_format.emit_result(res["data"], root_name="event", as_json=args.json)
        return axi_format.EXIT_OK

    if args.command == "learn":
        import config_learner
        axi_format.emit_result(config_learner.learn_configs(), root_name="learn", as_json=args.json)
        return axi_format.EXIT_OK

    if args.command == "browser":
        import browser
        res = browser.handle_cli(args)
        if not res.get("ok"):
            return _fail(res.get("reason", "browser error"), code=res.get("code", "browser_error"), as_json=args.json)
        axi_format.emit_result(res, root_name="browser", as_json=args.json)
        return axi_format.EXIT_OK

    if args.command == "notify":
        subprocess.run(["notify-send", args.summary, args.body], check=False)
        axi_format.emit_result({"ok": True, "summary": args.summary}, root_name="notify", as_json=args.json)
        return axi_format.EXIT_OK

    return _fail(f"invalid command {args.command}", code="usage_error", as_json=args.json, exit_code=axi_format.EXIT_USAGE)


if __name__ == "__main__":
    sys.exit(main())
