"""Hyprland compositor queries, window controls, and non-destructive workspace hygiene."""

from __future__ import annotations

import json
import shlex
import subprocess
from typing import Any, Iterable, Optional

from _console import console
import coords

MAX_PREFERRED_PER_WS = 2
MAX_HARD_PER_WS = 4


def _socket_send(wire: str, timeout: float = 0.5) -> Optional[str]:
    """Send a wire command directly to Hyprland ``.socket.sock`` if available."""
    try:
        import events

        return events.send_command_socket(wire, timeout=timeout)
    except Exception:
        return None


def run_hyprctl(command: str) -> str:
    """Run a hyprctl command via UNIX socket with subprocess fallback."""
    sock_res = _socket_send(command)
    if sock_res is not None:
        return sock_res
    try:
        result = subprocess.run(["hyprctl", *shlex.split(command)], capture_output=True, text=True, check=True)
        return result.stdout.strip()
    except subprocess.CalledProcessError as e:
        try:
            result = subprocess.run(["hyprctl", command], capture_output=True, text=True, check=True)
            return result.stdout.strip()
        except subprocess.CalledProcessError:
            console.print(f"hyprctl error: {e.stderr}")
            return ""


def get_json(command: str) -> Any:
    """Run a hyprctl JSON query via ``.socket.sock`` with subprocess fallback."""
    sock_res = _socket_send(f"j/{command}")
    if sock_res is not None:
        try:
            return json.loads(sock_res) if sock_res else None
        except json.JSONDecodeError:
            pass
    try:
        args = ["hyprctl", "-j", *shlex.split(command)]
        res = subprocess.run(args, capture_output=True, text=True, check=True)
        output = res.stdout.strip()
        return json.loads(output) if output else None
    except (subprocess.CalledProcessError, json.JSONDecodeError):
        return None


def _encode_batch_item(expr: str) -> str:
    escaped = expr.strip().replace("\\", "\\\\").replace(";", "\\;")
    return f"dispatch {escaped}"


def dispatch_lua(expression: str) -> str:
    """Execute a Hyprland/Hyprlua dispatcher expression via ``.socket.sock``."""
    sock_res = _socket_send(f"[[BATCH]]{_encode_batch_item(expression)}")
    if sock_res is not None:
        return sock_res
    try:
        result = subprocess.run(["hyprctl", "dispatch", expression], capture_output=True, text=True, check=True)
        return result.stdout.strip()
    except subprocess.CalledProcessError as e:
        console.print(f"dispatch error: {e.stderr}")
        return ""


def dispatch(expression: str) -> str:
    """Alias for raw ``hyprctl dispatch <expr>``."""
    return dispatch_lua(expression)


def dispatch_batch(expressions: list[str]) -> str:
    """Execute multiple dispatchers atomically in a single compositor frame via ``[[BATCH]]``."""
    clean = [e.strip() for e in expressions if e and e.strip()]
    if not clean:
        return "ok"
    if len(clean) == 1:
        return dispatch_lua(clean[0])
    wire = "[[BATCH]]" + ";".join(_encode_batch_item(e) for e in clean)
    sock_res = _socket_send(wire)
    if sock_res is not None:
        return sock_res
    outputs = [dispatch_lua(e) for e in clean]
    return "\n".join(o for o in outputs if o)


def _normalize_window_selector(target: str) -> str:
    """Normalize addresses/selectors (fixes accidental ``address:0x0x...``)."""
    t = target.strip()
    if t.startswith("address:0x0x"):
        return "address:0x" + t[len("address:0x0x"):]
    if t.startswith("0x0x"):
        return "address:0x" + t[4:]
    if not t.startswith(("address:", "class:", "title:", "pid:")):
        if t.startswith("0x"):
            return f"address:{t}"
        return f"class:{t}"
    return t


def normalize_address(addr: str | None) -> str:
    """Return canonical lowercase ``0x...`` window address."""
    if not addr:
        return ""
    s = addr.strip().lower()
    if s.startswith("address:"):
        s = s[len("address:"):]
    while s.startswith("0x0x"):
        s = "0x" + s[4:]
    if s and not s.startswith("0x"):
        s = f"0x{s}"
    return s


def _lua_quote(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


def resolve_window_selector(target: str | None = None, clients: list[dict] | None = None) -> str:
    """Resolve a user selector/address/substring to ``address:0x...`` when possible."""
    if not target:
        return ""
    win = resolve_window(target, clients=clients)
    if win and win.get("address"):
        return f"address:{normalize_address(win['address'])}"
    return _normalize_window_selector(target)


def _lua_window_field(target: str | None = None, clients: list[dict] | None = None) -> str:
    sel = resolve_window_selector(target, clients=clients)
    if not sel:
        return ""
    return f', window = "{_lua_quote(sel)}"'


def resize_window(width_delta: int = 0, height_delta: int = 0, target: str | None = None) -> str:
    if target:
        return resize_window_pixel(width_delta, height_delta, target=target, relative=True)
    return dispatch_lua(f"resizeactive {width_delta} {height_delta}")


def resize_window_pixel(width: int, height: int, target: str | None = None, relative: bool = False) -> str:
    rel = "true" if relative else "false"
    win_arg = _lua_window_field(target)
    return dispatch_lua(f"hl.dsp.window.resize({{ x = {int(width)}, y = {int(height)}, relative = {rel}{win_arg} }})")


def move_window_pixel(x: int, y: int, target: str | None = None, relative: bool = False) -> str:
    rel = "true" if relative else "false"
    win_arg = _lua_window_field(target)
    return dispatch_lua(f"hl.dsp.window.move({{ x = {int(x)}, y = {int(y)}, relative = {rel}{win_arg} }})")


def move_window_to_workspace(workspace: str, target: str | None = None, silent: bool = False) -> str:
    follow_arg = ", follow = false" if silent else ""
    win_arg = _lua_window_field(target)
    return dispatch_lua(
        f'hl.dsp.window.move({{ workspace = "{_lua_quote(str(workspace))}"{follow_arg}{win_arg} }})'
    )


def set_window_float(state: str = "toggle", target: str | None = None) -> str:
    action = state if state in ("on", "off", "toggle") else "toggle"
    win_arg = _lua_window_field(target)
    return dispatch_lua(f'hl.dsp.window.float({{ action = "{action}"{win_arg} }})')


def set_window_fullscreen(mode: str = "fullscreen", state: str = "toggle", target: str | None = None) -> str:
    m = mode if mode in ("fullscreen", "maximized") else "fullscreen"
    a = state if state in ("set", "unset", "toggle") else "toggle"
    win_arg = _lua_window_field(target)
    return dispatch_lua(f'hl.dsp.window.fullscreen({{ mode = "{m}", action = "{a}"{win_arg} }})')


def close_window(target: str | None = None) -> str:
    sel = resolve_window_selector(target)
    if sel:
        return dispatch_lua(f'hl.dsp.window.close({{ window = "{_lua_quote(sel)}" }})')
    return dispatch_lua("hl.dsp.window.close()")


def pin_window(target: str | None = None) -> str:
    sel = resolve_window_selector(target)
    if sel:
        return dispatch_lua(f"pin {sel}")
    return dispatch_lua("pin")


def center_window(target: str | None = None) -> str:
    sel = resolve_window_selector(target)
    if sel:
        return dispatch_lua(f'hl.dsp.window.center({{ window = "{_lua_quote(sel)}" }})')
    return dispatch_lua("hl.dsp.window.center()")


def focus_workspace(target: str) -> str:
    return dispatch_lua(f'hl.dsp.focus({{ workspace = "{_lua_quote(str(target))}" }})')


def focus_window(target: str) -> str:
    sel = _normalize_window_selector(target)
    return dispatch_lua(f'hl.dsp.focus({{ window = "{_lua_quote(sel)}" }})')


def toggle_special(scratchpad: str) -> str:
    return dispatch_lua(f'hl.dsp.workspace.toggle_special("{_lua_quote(scratchpad)}")')


def resolve_window(target: str | None = None, clients: list[dict] | None = None) -> dict | None:
    """Resolve active window (if target omitted) or match by address/class/title."""
    if not target or target == "active":
        return get_json("activewindow")
    all_clients = clients if clients is not None else (get_json("clients") or [])
    t = target.strip()
    for prefix in ("address:", "class:", "title:"):
        if t.startswith(prefix):
            t = t[len(prefix):]
            break
    if t.startswith("0x0x"):
        t = "0x" + t[4:]
    for c in all_clients:
        if normalize_address(c.get("address")) == normalize_address(t):
            return c
    low = t.lower()
    for c in all_clients:
        if low in str(c.get("class", "")).lower() or low in str(c.get("title", "")).lower():
            return c
    return None


def summarize_window(
    win: dict | None,
    monitors: list[dict] | None = None,
    active_addr: str | None = None,
) -> dict:
    """Produce compact window summary with logical bounds."""
    if not win:
        return {}
    bounds = coords.client_logical_bounds(win, monitors)
    ws = win.get("workspace") or {}
    addr = win.get("address", "")
    summary: dict[str, Any] = {
        "address": addr,
        "class": win.get("class", ""),
        "title": win.get("title", ""),
        "workspace": ws.get("id") if isinstance(ws, dict) else ws,
        "monitor": win.get("monitor"),
        "pid": win.get("pid"),
        "stableId": win.get("stableId"),
        "bounds_logical": bounds,
        "floating": bool(win.get("floating", False)),
        "fullscreen": int(win.get("fullscreen", 0) or 0),
    }
    if active_addr and normalize_address(addr) == normalize_address(active_addr):
        summary["focused"] = True
    return summary


def summarize_workspace(ws: dict, clients: list[dict] | None = None) -> dict:
    """Produce AXI-friendly workspace summary with pre-computed free slot counts."""
    ws_id = ws.get("id")
    win_count = int(ws.get("windows", 0) or 0)
    if clients is not None and isinstance(ws_id, int):
        win_count = sum(
            1
            for c in clients
            if ((c.get("workspace") or {}).get("id") if isinstance(c.get("workspace"), dict) else c.get("workspace")) == ws_id
        )
    free = max(0, MAX_PREFERRED_PER_WS - win_count) if isinstance(ws_id, int) and ws_id > 0 else 0
    return {
        "id": ws_id,
        "name": ws.get("name", str(ws_id)),
        "windows": win_count,
        "slots_free": f"{free}/{MAX_PREFERRED_PER_WS}" if isinstance(ws_id, int) and ws_id > 0 else "special",
        "monitor": ws.get("monitor", ""),
        "lastwindow": ws.get("lastwindow", ""),
        "lastwindowtitle": ws.get("lastwindowtitle", ""),
        "hasfullscreen": bool(ws.get("hasfullscreen", False)),
    }


def summarize_monitor(mon: dict) -> dict:
    """Produce AXI-friendly monitor summary with logical dimensions."""
    lw, lh = coords.monitor_logical_size(mon)
    active_ws = mon.get("activeWorkspace") or {}
    return {
        "name": mon.get("name", ""),
        "logical_size": f"{lw}x{lh}",
        "scale": mon.get("scale", 1.0),
        "active_workspace": active_ws.get("id") if isinstance(active_ws, dict) else active_ws,
        "id": mon.get("id"),
        "refreshRate": mon.get("refreshRate"),
        "dpmsStatus": mon.get("dpmsStatus"),
        "vrr": mon.get("vrr"),
        "position": f"{mon.get('x', 0)},{mon.get('y', 0)}",
    }


def send_shortcut(mods: str, key: str, window_address: str | None = None) -> bool:
    """Send a shortcut via Hyprland ``sendshortcut`` over ``.socket.sock``."""
    target = ""
    if window_address:
        norm = normalize_address(window_address)
        target = f"address:{norm}" if norm else ""
    arg = f"{mods},{key},{target}" if target else f"{mods},{key}"
    sock_res = _socket_send(f"dispatch sendshortcut {arg}")
    if sock_res is not None:
        return "err" not in sock_res.lower()
    res = subprocess.run(["hyprctl", "dispatch", "sendshortcut", arg], capture_output=True, text=True)
    return res.returncode == 0


def get_workspace_window_counts(clients: list[dict] | None = None) -> dict[int, list[dict]]:
    all_clients = clients if clients is not None else (get_json("clients") or [])
    counts: dict[int, list[dict]] = {}
    for c in all_clients:
        ws = c.get("workspace", {})
        ws_id = ws.get("id") if isinstance(ws, dict) else None
        if isinstance(ws_id, int) and ws_id > 0:
            counts.setdefault(ws_id, []).append(c)
    return counts


def find_workspace_slot(
    preferred: str | int | None = None,
    *,
    clients: list[dict] | None = None,
    max_preferred: int = MAX_PREFERRED_PER_WS,
    max_hard: int = MAX_HARD_PER_WS,
) -> Optional[str]:
    """
    Pick a workspace preferring ``< max_preferred`` windows, falling back to ``< max_hard``.
    Returns ``None`` if workspaces 1..10 are all at hard capacity.
    """
    counts = get_workspace_window_counts(clients)
    pref_id: Optional[int] = None
    if preferred is not None:
        try:
            pref_id = int(preferred)
        except (ValueError, TypeError):
            pref_id = None

    if pref_id is not None and len(counts.get(pref_id, [])) < max_preferred:
        return str(pref_id)
    for ws in range(1, 11):
        if len(counts.get(ws, [])) < max_preferred:
            return str(ws)
    if pref_id is not None and len(counts.get(pref_id, [])) < max_hard:
        return str(pref_id)
    for ws in range(1, 11):
        if len(counts.get(ws, [])) < max_hard:
            return str(ws)
    return None


def find_planned_or_available_workspace(preferred: str | int | None = None) -> str:
    """Backward-compatible wrapper returning a workspace ID string."""
    slot = find_workspace_slot(preferred)
    return slot if slot is not None else "1"


def organize_workspaces(
    agent_windows: Iterable[str] | None = None,
    *,
    clients: list[dict] | None = None,
    dry_run: bool = False,
) -> dict:
    """
    Rebalance overcrowded workspaces in a single atomic ``[[BATCH]]`` frame without
    touching unowned user windows when ``agent_windows`` is tracked.
    """
    all_clients = clients if clients is not None else (get_json("clients") or [])
    counts = get_workspace_window_counts(all_clients)
    owned = {normalize_address(a) for a in (agent_windows or ()) if a}
    filter_owned = agent_windows is not None

    moved: list[dict] = []
    batch_cmds: list[str] = []
    skipped_user = 0
    saturated = False

    for ws_id in sorted(counts):
        windows = counts[ws_id]
        if len(windows) <= MAX_PREFERRED_PER_WS:
            continue
        excess = windows[MAX_PREFERRED_PER_WS:]
        for win in excess:
            addr = normalize_address(win.get("address"))
            if filter_owned and addr not in owned:
                skipped_user += 1
                continue
            sim_clients = [c for ws_list in counts.values() for c in ws_list]
            target_ws = find_workspace_slot(clients=sim_clients)
            if target_ws is None or int(target_ws) == ws_id:
                if len(counts[ws_id]) >= MAX_HARD_PER_WS:
                    saturated = True
                continue
            cls = win.get("class") or win.get("title") or "window"
            batch_cmds.append(
                f'hl.dsp.window.move({{ window = "address:{addr}", workspace = "{target_ws}", follow = false }})'
            )
            counts[ws_id].remove(win)
            counts.setdefault(int(target_ws), []).append(win)
            moved.append({"address": addr, "class": cls, "from": ws_id, "to": int(target_ws)})

    if not dry_run and batch_cmds:
        dispatch_batch(batch_cmds)

    result = {
        "moved": moved,
        "skipped_user_windows": skipped_user,
        "max_preferred": MAX_PREFERRED_PER_WS,
        "max_hard": MAX_HARD_PER_WS,
    }
    if saturated and not moved:
        result["error_code"] = "workspace_capacity_exceeded"
        result["error"] = "All candidate workspaces reached hard capacity without moving user windows."
    return result
