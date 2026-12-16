#!/usr/bin/env python3
"""
AT-SPI2 accessibility worker (one-shot CLI or persistent pipe ``serve``).

Runs under system ``/usr/bin/python3`` where ``gi.repository.Atspi`` lives.
Does not invoke physical pointer/keyboard injection; returns pointer fallback
coordinates so ``daemon.py`` executes Tier 5 actions under input leases.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
from typing import Any, Optional

import privacy

MAX_TREE_DEPTH = 16
MAX_TREE_NODES = 2500
BOUNDS_TOLERANCE_PX = 4

try:
    import gi

    gi.require_version("Atspi", "2.0")
    from gi.repository import Atspi

    _IMPORT_ERROR = None
except Exception as e:  # pragma: no cover - environment dependent
    Atspi = None  # type: ignore
    _IMPORT_ERROR = str(e)


def _safe(fn, default=None):
    try:
        return fn()
    except Exception:
        return default


def name_hash(name: str) -> str:
    return hashlib.sha256(name.encode("utf-8", errors="replace")).hexdigest()[:12]


def _hypr_clients() -> list[dict]:
    if shutil.which("hyprctl") is None or not os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
        return []
    try:
        res = subprocess.run(["hyprctl", "-j", "clients"], capture_output=True, text=True, timeout=2)
        if res.returncode == 0 and res.stdout.strip():
            data = json.loads(res.stdout)
            return data if isinstance(data, list) else []
    except Exception:
        pass
    return []


def _top_frame(acc):
    cur = acc
    frame_roles = {"frame", "window", "dialog", "alert"}
    last_frame = None
    for _ in range(40):
        if cur is None:
            break
        role = (_safe(cur.get_role_name, "") or "").lower()
        if role == "application":
            break
        if role in frame_roles:
            last_frame = cur
        parent = _safe(cur.get_parent)
        if parent is None or parent == cur:
            break
        cur = parent
    return last_frame


def _match_hypr_origin(acc, clients: list[dict]) -> Optional[tuple[int, int]]:
    if not clients:
        return None
    app = _safe(acc.get_application)
    pid = _safe(app.get_process_id, -1) if app is not None else -1
    frame = _top_frame(acc)
    title = (_safe(frame.get_name, "") or "") if frame is not None else ""

    candidates = [c for c in clients if c.get("mapped", True)]
    if pid is not None and pid > 0:
        by_pid = [c for c in candidates if c.get("pid") == pid]
        if len(by_pid) == 1:
            at = by_pid[0].get("at")
            if isinstance(at, list) and len(at) == 2:
                return int(at[0]), int(at[1])
        if by_pid and title:
            by_title = [c for c in by_pid if c.get("title") == title]
            if len(by_title) == 1:
                at = by_title[0].get("at")
                if isinstance(at, list) and len(at) == 2:
                    return int(at[0]), int(at[1])
    if title:
        by_title = [c for c in candidates if c.get("title") == title]
        if len(by_title) == 1:
            at = by_title[0].get("at")
            if isinstance(at, list) and len(at) == 2:
                return int(at[0]), int(at[1])
    return None


def _bounds_of(acc, clients: list[dict] | None = None) -> Optional[list[int]]:
    """Return ``[x, y, w, h]`` in global logical coordinates, preserving ``0``."""
    component = _safe(lambda: acc.get_component_iface())
    if not component:
        return None
    if clients is None:
        clients = _hypr_clients()
    origin = _match_hypr_origin(acc, clients)
    if origin is not None:
        try:
            ext = component.get_extents(Atspi.CoordType.WINDOW)
            if ext.width > 0 and ext.height > 0 and -20000 < ext.x < 20000 and -20000 < ext.y < 20000:
                return [origin[0] + int(ext.x), origin[1] + int(ext.y), int(ext.width), int(ext.height)]
        except Exception:
            pass
    try:
        ext = component.get_extents(Atspi.CoordType.SCREEN)
        if ext.width > 0 and ext.height > 0 and -20000 < ext.x < 20000 and -20000 < ext.y < 20000:
            return [int(ext.x), int(ext.y), int(ext.width), int(ext.height)]
    except Exception:
        pass
    return None


def _states_of(acc) -> list[str]:
    try:
        state_set = acc.get_state_set()
        return [s.value_nick for s in state_set.get_states()]
    except Exception:
        return []


def _actions_of(acc) -> list[str]:
    action_iface = _safe(lambda: acc.get_action_iface())
    if not action_iface:
        return []
    count = _safe(action_iface.get_n_actions, 0) or 0
    names: list[str] = []
    for i in range(min(count, 16)):
        name = _safe(lambda idx=i: action_iface.get_action_name(idx))
        if name:
            names.append(str(name))
    return names


def _is_sensitive_acc(app_name: str, frame_title: str = "") -> bool:
    return privacy.matches_sensitive_label(app_name) or privacy.matches_sensitive_label(frame_title)


def _node_dict(
    acc,
    app_name: str,
    pid: int,
    path: list[int],
    include_children: bool,
    *,
    depth: int = 0,
    max_depth: int = 6,
    clients: list[dict] | None = None,
    budget: list[int] | None = None,
) -> tuple[dict[str, Any], bool]:
    if clients is None:
        clients = _hypr_clients()
    raw_name = _safe(acc.get_name, "") or ""
    role = _safe(acc.get_role_name, "") or ""
    sensitive_role = role.lower() == "password text"
    disp_name = "[withheld]" if sensitive_role else raw_name
    bounds = _bounds_of(acc, clients=clients)
    actions = _actions_of(acc)
    d: dict[str, Any] = {
        "name": disp_name,
        "role": role,
        "states": _states_of(acc),
        "actions": actions,
        "bounds": bounds,
        "path": path,
        "app": app_name,
        "pid": pid,
        "name_hash": name_hash(disp_name),
    }
    if bounds is not None and not actions:
        d["fallback_point"] = [bounds[0] + bounds[2] // 2, bounds[1] + bounds[3] // 2]

    truncated = False
    if budget is not None:
        budget[0] += 1
        if budget[0] >= MAX_TREE_NODES:
            return d, True

    if include_children and depth < min(max_depth, MAX_TREE_DEPTH):
        children: list[dict[str, Any]] = []
        count = _safe(acc.get_child_count, 0) or 0
        for i in range(count):
            if budget is not None and budget[0] >= MAX_TREE_NODES:
                truncated = True
                break
            child = _safe(lambda idx=i: acc.get_child_at_index(idx))
            if child is not None:
                cnode, child_trunc = _node_dict(
                    child, app_name, pid, path + [i], True,
                    depth=depth + 1, max_depth=max_depth, clients=clients, budget=budget,
                )
                children.append(cnode)
                if child_trunc:
                    truncated = True
                    break
        d["children"] = children
    return d, truncated


def _resolve_path(path: list[int]):
    desktop = Atspi.get_desktop(0)
    if not path:
        return None
    acc = desktop.get_child_at_index(path[0])
    for idx in path[1:]:
        if acc is None:
            return None
        acc = acc.get_child_at_index(idx)
    return acc


def verify_fingerprint(acc, expected: dict[str, Any] | None, clients: list[dict] | None = None) -> tuple[bool, Optional[str]]:
    """Verify live AT-SPI node matches ``role``, ``name_hash``, and ``bounds`` within 4 px."""
    if not expected:
        return True, None
    exp_role = str(expected.get("role") or "").lower()
    act_role = (_safe(acc.get_role_name, "") or "").lower()
    if exp_role and exp_role != act_role:
        return False, f"role changed ({exp_role!r} -> {act_role!r})"

    exp_hash = expected.get("name_hash")
    act_name = _safe(acc.get_name, "") or ""
    if act_role == "password text":
        act_name = "[withheld]"
    if exp_hash and name_hash(act_name) != exp_hash:
        return False, "accessible name changed since observation"

    exp_bounds = expected.get("bounds")
    if isinstance(exp_bounds, list) and len(exp_bounds) == 4:
        act_bounds = _bounds_of(acc, clients=clients)
        if act_bounds is None:
            return False, "element lost bounds since observation"
        drift = max(abs(int(a) - int(b)) for a, b in zip(exp_bounds, act_bounds))
        if drift > BOUNDS_TOLERANCE_PX:
            return False, f"element moved {drift}px (> {BOUNDS_TOLERANCE_PX}px tolerance)"
    return True, None


def ping() -> dict:
    return {"ok": Atspi is not None, "import_error": _IMPORT_ERROR}


def session_switch(state: str = "status") -> dict:
    if shutil.which("busctl") is None:
        return {"ok": False, "reason": "busctl not found"}
    if state in ("on", "off"):
        val = "true" if state == "on" else "false"
        r = subprocess.run(
            ["busctl", "--user", "set-property", "org.a11y.Bus", "/org/a11y/bus", "org.a11y.Status", "IsEnabled", "b", val],
            capture_output=True, text=True, timeout=5,
        )
        if r.returncode != 0:
            return {"ok": False, "reason": (r.stderr or r.stdout).strip()}
    r = subprocess.run(
        ["busctl", "--user", "get-property", "org.a11y.Bus", "/org/a11y/bus", "org.a11y.Status", "IsEnabled"],
        capture_output=True, text=True, timeout=5,
    )
    if r.returncode != 0:
        return {"ok": False, "reason": (r.stderr or r.stdout).strip()}
    return {"ok": True, "enabled": r.stdout.strip().endswith("true")}


def check() -> dict:
    result: dict[str, Any] = {
        "gi_repository_atspi": Atspi is not None,
        "import_error": _IMPORT_ERROR,
        "toolkit_accessibility_enabled": None,
        "session_a11y_switch": None,
        "desktop_app_count": None,
        "notes": [],
    }
    if Atspi is None:
        result["notes"].append("gi.repository.Atspi not importable. Install: sudo pacman -S python-gobject at-spi2-core")
        return result
    try:
        out = subprocess.run(["gsettings", "get", "org.gnome.desktop.interface", "toolkit-accessibility"], capture_output=True, text=True).stdout.strip()
        result["toolkit_accessibility_enabled"] = out == "true"
    except Exception:
        pass
    sw = session_switch("status")
    if sw.get("ok"):
        result["session_a11y_switch"] = sw["enabled"]
    try:
        desktop = Atspi.get_desktop(0)
        result["desktop_app_count"] = desktop.get_child_count()
    except Exception as e:
        result["notes"].append(f"Could not query AT-SPI desktop: {e}")
    return result


def apps() -> list[dict[str, Any]]:
    desktop = Atspi.get_desktop(0)
    out: list[dict[str, Any]] = []
    for i in range(desktop.get_child_count()):
        app = _safe(lambda idx=i: desktop.get_child_at_index(idx))
        if app is None:
            continue
        out.append({
            "index": i,
            "name": _safe(app.get_name, "") or "",
            "role": _safe(app.get_role_name, "") or "",
            "pid": _safe(app.get_process_id, -1),
        })
    return out


def tree(app_name: Optional[str], max_depth: int = 6, max_nodes: int = MAX_TREE_NODES) -> dict[str, Any]:
    desktop = Atspi.get_desktop(0)
    clients = _hypr_clients()
    depth_cap = min(max(1, int(max_depth or 6)), MAX_TREE_DEPTH)
    budget = [0]
    nodes: list[dict[str, Any]] = []
    truncated = False
    for i in range(desktop.get_child_count()):
        if budget[0] >= min(max_nodes, MAX_TREE_NODES):
            truncated = True
            break
        app = _safe(lambda idx=i: desktop.get_child_at_index(idx))
        if app is None:
            continue
        name = _safe(app.get_name, "") or ""
        pid = _safe(app.get_process_id, -1) or -1
        if app_name and app_name.lower() not in name.lower():
            continue
        if _is_sensitive_acc(name):
            nodes.append({"name": "[withheld]", "role": "application", "path": [i], "pid": pid, "redacted": True})
            continue
        node, t = _node_dict(app, name, pid, [i], True, depth=0, max_depth=depth_cap, clients=clients, budget=budget)
        nodes.append(node)
        if t:
            truncated = True
            break
    return {"nodes": nodes, "node_count": budget[0], "truncated": truncated}


def find(app_name: Optional[str], role: Optional[str], name_contains: Optional[str], max_depth: int = MAX_TREE_DEPTH) -> list[dict[str, Any]]:
    desktop = Atspi.get_desktop(0)
    clients = _hypr_clients()
    depth_cap = min(max(1, int(max_depth or MAX_TREE_DEPTH)), MAX_TREE_DEPTH)
    matches: list[dict[str, Any]] = []
    visited = 0

    def visit(acc, app_disp_name: str, pid: int, path: list[int], depth: int):
        nonlocal visited
        if depth > depth_cap or visited >= MAX_TREE_NODES:
            return
        visited += 1
        n = _safe(acc.get_name, "") or ""
        r = _safe(acc.get_role_name, "") or ""
        role_ok = role is None or role.lower() == r.lower()
        name_ok = name_contains is None or name_contains.lower() in n.lower()
        if role_ok and name_ok and (role is not None or name_contains is not None):
            node, _ = _node_dict(acc, app_disp_name, pid, path, False, clients=clients)
            matches.append(node)
        count = _safe(acc.get_child_count, 0) or 0
        for i in range(count):
            if visited >= MAX_TREE_NODES:
                break
            child = _safe(lambda idx=i: acc.get_child_at_index(idx))
            if child is not None:
                visit(child, app_disp_name, pid, path + [i], depth + 1)

    for i in range(desktop.get_child_count()):
        app = _safe(lambda idx=i: desktop.get_child_at_index(idx))
        if app is None:
            continue
        disp_name = _safe(app.get_name, "") or ""
        pid = _safe(app.get_process_id, -1) or -1
        if app_name and app_name.lower() not in disp_name.lower():
            continue
        if _is_sensitive_acc(disp_name):
            continue
        visit(app, disp_name, pid, [i], 0)
    return matches


def _resolve_target(path=None, app=None, role=None, name=None) -> tuple[object | None, str | None]:
    if path is not None:
        acc = _resolve_path(path)
        return (acc, None) if acc is not None else (None, "element not found at path")
    matches = find(app, role, name)
    if not matches:
        return None, "no matching element found"
    if len(matches) > 1 and name:
        exact = [m for m in matches if m["name"].lower() == name.lower()]
        if len(exact) == 1:
            return _resolve_path(exact[0]["path"]), None
    if len(matches) > 1:
        return None, f"ambiguous target: {len(matches)} matches"
    return _resolve_path(matches[0]["path"]), None


def act(
    op: str = "click",
    *,
    path: list[int] | None = None,
    app: str | None = None,
    role: str | None = None,
    name: str | None = None,
    text: str | None = None,
    expected: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Execute verified semantic AT-SPI action or return Tier 5 pointer fallback."""
    clients = _hypr_clients()
    acc, err = _resolve_target(path=path, app=app, role=role, name=name)
    if acc is None:
        code = "stale_ref" if path is not None else "not_found"
        return {"ok": False, "code": code, "reason": err or "element not found", "retry": "reobserve"}

    app_obj = _safe(acc.get_application)
    app_name = (_safe(app_obj.get_name, "") or "") if app_obj is not None else ""
    if _is_sensitive_acc(app_name):
        return {"ok": False, "code": "privacy_blocked", "reason": "target app is privacy-blocked", "retry": "abort"}

    valid, fp_err = verify_fingerprint(acc, expected, clients=clients)
    if not valid:
        return {"ok": False, "code": "stale_ref", "reason": fp_err, "retry": "reobserve"}

    if op == "click":
        action_iface = _safe(lambda: acc.get_action_iface())
        if action_iface and (_safe(action_iface.get_n_actions, 0) or 0) > 0:
            try:
                action_iface.do_action(0)
                return {"ok": True, "method": "atspi_action"}
            except Exception as e:
                return {"ok": False, "code": "action_failed", "reason": str(e)}
        bounds = _bounds_of(acc, clients=clients)
        if bounds is not None:
            cx, cy = bounds[0] + bounds[2] // 2, bounds[1] + bounds[3] // 2
            return {
                "ok": False,
                "code": "no_atspi_action",
                "reason": "no semantic do_action on node; Tier 5 pointer fallback available",
                "fallback": {"kind": "pointer_click", "bounds": bounds, "x": cx, "y": cy},
            }
        return {"ok": False, "code": "no_bounds", "reason": "no invocable action and no bounds"}

    if op == "set_text":
        if text is None:
            return {"ok": False, "code": "usage_error", "reason": "text is required for set_text"}
        editable = _safe(lambda: acc.get_editable_text_iface())
        if editable:
            try:
                editable.set_text_contents(text)
                return {"ok": True, "method": "editable_text"}
            except Exception as e:
                return {"ok": False, "code": "action_failed", "reason": str(e)}
        bounds = _bounds_of(acc, clients=clients)
        fallback = None
        if bounds is not None:
            fallback = {"kind": "pointer_focus_and_type", "bounds": bounds, "x": bounds[0] + bounds[2] // 2, "y": bounds[1] + bounds[3] // 2}
        return {"ok": False, "code": "no_atspi_action", "reason": "no EditableText interface on node", "fallback": fallback}

    return {"ok": False, "code": "usage_error", "reason": f"unknown act op {op!r}"}


def get_text(
    path: list[int] | None = None,
    app: str | None = None,
    role: str | None = None,
    name: str | None = None,
    expected: dict[str, Any] | None = None,
) -> dict[str, Any]:
    acc, err = _resolve_target(path=path, app=app, role=role, name=name)
    if acc is None:
        code = "stale_ref" if path is not None else "not_found"
        return {"ok": False, "code": code, "reason": err or "element not found", "retry": "reobserve"}
    valid, fp_err = verify_fingerprint(acc, expected)
    if not valid:
        return {"ok": False, "code": "stale_ref", "reason": fp_err, "retry": "reobserve"}
    if (_safe(acc.get_role_name, "") or "").lower() == "password text":
        return {"ok": True, "text": "[withheld]", "redacted": True}
    text_iface = _safe(lambda: acc.get_text_iface())
    if text_iface:
        try:
            length = text_iface.get_character_count()
            return {"ok": True, "text": text_iface.get_text(0, length)}
        except Exception:
            pass
    return {"ok": True, "text": _safe(acc.get_name, "") or ""}


def _dispatch(action: str, kwargs: dict[str, Any]) -> Any:
    if action == "ping":
        return ping()
    if action == "check":
        return check()
    if action == "switch":
        return session_switch(kwargs.get("state", "status"))
    if Atspi is None:
        return {"ok": False, "code": "atspi_unavailable", "reason": f"Atspi unavailable: {_IMPORT_ERROR}"}
    if action == "apps":
        return apps()
    if action == "tree":
        return tree(kwargs.get("app"), kwargs.get("max_depth", 6), kwargs.get("max_nodes", MAX_TREE_NODES))
    if action == "find":
        return find(kwargs.get("app"), kwargs.get("role"), kwargs.get("name"), kwargs.get("max_depth", MAX_TREE_DEPTH))
    if action in ("act", "click", "set_text"):
        op = kwargs.get("op") or ("set_text" if action == "set_text" else "click")
        return act(
            op,
            path=kwargs.get("path"),
            app=kwargs.get("app"),
            role=kwargs.get("role"),
            name=kwargs.get("name"),
            text=kwargs.get("text"),
            expected=kwargs.get("expected"),
        )
    if action == "get_text":
        return get_text(path=kwargs.get("path"), app=kwargs.get("app"), role=kwargs.get("role"), name=kwargs.get("name"), expected=kwargs.get("expected"))
    return {"ok": False, "code": "usage_error", "reason": f"unknown action {action!r}"}


def _emit(obj: Any) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def serve_loop() -> None:
    """Persistent stdin/stdout NDJSON request loop supervised by ``daemon.py``."""
    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        req_id = None
        try:
            req = json.loads(line)
            req_id = req.get("id")
            res = _dispatch(str(req.get("action") or ""), dict(req.get("params") or {}))
            _emit({"id": req_id, "ok": True, "data": res})
        except Exception as e:
            _emit({"id": req_id, "ok": False, "error": {"code": "worker_error", "message": str(e)}})


def main() -> None:
    if len(sys.argv) < 2:
        _emit({"ok": False, "reason": "usage: _atspi_worker.py <action|serve> [json-args]"})
        sys.exit(1)
    action = sys.argv[1]
    if action == "serve":
        serve_loop()
        return
    raw_args = sys.argv[2] if len(sys.argv) > 2 else "{}"
    try:
        kwargs = json.loads(raw_args)
    except json.JSONDecodeError:
        _emit({"ok": False, "reason": f"invalid json args: {raw_args!r}"})
        sys.exit(1)
    try:
        res = _dispatch(action, kwargs)
        if action == "tree" and isinstance(res, dict) and "nodes" in res:
            # One-shot `tree` preserves list compatibility if direct caller expects nodes list,
            # while `tree_meta` holds truncation info via worker RPC.
            _emit(res["nodes"])
        else:
            _emit(res)
    except Exception as e:
        _emit({"ok": False, "reason": f"worker crash: {e}"})


if __name__ == "__main__":
    main()
