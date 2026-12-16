#!/usr/bin/python3
"""
Resident ``linux-automationd`` Unix-socket daemon.

Manages AT-SPI2 worker supervision (2.5 s timeout + 30 s PID quarantine),
filtered Hyprland window epochs, privacy-masked captures, non-destructive
agent-window tracking, and exclusive input leases with takeover detection.
"""
from __future__ import annotations

import asyncio
from collections import OrderedDict
import fcntl
import json
import math
import os
from pathlib import Path
import secrets
import signal
import socket
import struct
import subprocess
import sys
import time
from typing import Any, Callable, Optional

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from _console import console
import accessibility
import clipboard
import coords
import daemon_client
import events
import hyprland
import input as sys_input
import ocr
import privacy
import screen
import window_rules

WORKER_TIMEOUT_SEC = 2.5
QUARANTINE_SECONDS = 30.0
LEASE_TTL_SEC = 10.0
MAX_LEASE_QUEUE = 4
CURSOR_TAKEOVER_PX = 15.0
SELF_ACTION_SUPPRESS_SEC = 0.35
MAX_REFS = 4096
SYSTEM_PYTHON = os.environ.get("LINUX_AUTOMATION_SYSTEM_PYTHON", "/usr/bin/python3")
WORKER_SCRIPT = str(SCRIPTS_DIR / "_atspi_worker.py")


def _extract_peer_uid(writer: asyncio.StreamWriter) -> Optional[int]:
    sock = writer.get_extra_info("socket")
    if sock is None:
        return None
    try:
        creds = sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
        _pid, uid, _gid = struct.unpack("3i", creds)
        return uid
    except OSError:
        return None


class AtspiSupervisor:
    """Supervises persistent ``_atspi_worker.py serve`` process with quarantine."""

    def __init__(self, python_bin: str = SYSTEM_PYTHON, worker_path: str = WORKER_SCRIPT):
        self.python_bin = python_bin
        self.worker_path = worker_path
        self._proc: Optional[subprocess.Popen[str]] = None
        self._lock = asyncio.Lock()
        self._seq = 0
        self.quarantine: dict[str, float] = {}

    def _prune_quarantine(self) -> None:
        now = time.monotonic()
        expired = [k for k, deadline in self.quarantine.items() if deadline <= now]
        for k in expired:
            del self.quarantine[k]

    def check_quarantined(self, app: str | None = None, pid: int | None = None) -> Optional[dict[str, Any]]:
        self._prune_quarantine()
        now = time.monotonic()
        if app and app.lower() in self.quarantine:
            rem = round(self.quarantine[app.lower()] - now, 1)
            return {"key": app.lower(), "remaining_s": rem}
        if pid is not None and pid > 0 and f"pid:{pid}" in self.quarantine:
            rem = round(self.quarantine[f"pid:{pid}"] - now, 1)
            return {"key": f"pid:{pid}", "remaining_s": rem}
        return None

    def mark_quarantined(self, app: str | None = None, pid: int | None = None, seconds: float = QUARANTINE_SECONDS) -> None:
        deadline = time.monotonic() + seconds
        if app:
            self.quarantine[app.lower()] = deadline
        if pid is not None and pid > 0:
            self.quarantine[f"pid:{pid}"] = deadline

    def _ensure_proc(self) -> subprocess.Popen[str]:
        if self._proc is None or self._proc.poll() is not None:
            self._proc = subprocess.Popen(
                [self.python_bin, self.worker_path, "serve"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
        return self._proc

    def close(self) -> None:
        if self._proc is not None:
            try:
                self._proc.kill()
                self._proc.wait(timeout=1.0)
            except Exception:
                pass
            for stream in (self._proc.stdin, self._proc.stdout, self._proc.stderr):
                if stream is not None:
                    try:
                        stream.close()
                    except Exception:
                        pass
            self._proc = None

    def _blocking_exchange(self, req: dict[str, Any]) -> dict[str, Any]:
        proc = self._ensure_proc()
        assert proc.stdin is not None and proc.stdout is not None
        proc.stdin.write(json.dumps(req, ensure_ascii=False) + "\n")
        proc.stdin.flush()
        line = proc.stdout.readline()
        if not line:
            raise RuntimeError("AT-SPI worker closed stdout unexpectedly")
        return json.loads(line)

    async def call(
        self,
        action: str,
        params: dict[str, Any] | None = None,
        *,
        target_app: str | None = None,
        target_pid: int | None = None,
        timeout: float = WORKER_TIMEOUT_SEC,
    ) -> dict[str, Any]:
        q = self.check_quarantined(app=target_app, pid=target_pid)
        if q is not None:
            return {
                "ok": False,
                "code": "atspi_quarantined",
                "reason": f"AT-SPI target {q['key']!r} quarantined for {q['remaining_s']}s after timeout",
            }
        async with self._lock:
            self._seq += 1
            req = {"id": f"w_{self._seq}", "action": action, "params": params or {}}
            try:
                resp = await asyncio.wait_for(asyncio.to_thread(self._blocking_exchange, req), timeout=timeout)
            except asyncio.TimeoutError:
                self.close()
                self.mark_quarantined(app=target_app, pid=target_pid)
                return {
                    "ok": False,
                    "code": "atspi_quarantined",
                    "reason": f"AT-SPI worker timed out after {int(timeout * 1000)}ms; target quarantined for {int(QUARANTINE_SECONDS)}s",
                }
            except Exception as e:
                self.close()
                return {"ok": False, "code": "atspi_error", "reason": str(e)}

        if not resp.get("ok"):
            err = resp.get("error") or {}
            return {"ok": False, "code": err.get("code", "worker_error"), "reason": err.get("message", "worker failed")}
        return {"ok": True, "data": resp.get("data")}


class AutomationDaemon:
    """Asyncio server coordinating epochs, AT-SPI refs, captures, leases, and RPC."""

    def __init__(
        self,
        sock_path: Path | None = None,
        *,
        cursor_query: Callable[[], Optional[tuple[int, int]]] = events.query_cursorpos,
        start_listener: bool = True,
        rules_path: Path | None = None,
        rule_dispatcher: Callable[[list[str]], str] = hyprland.dispatch_batch,
    ):
        self.sock_path = Path(sock_path) if sock_path else daemon_client.socket_path()
        self.runtime_dir = self.sock_path.parent / "linux-automation"
        self.rules_path = Path(rules_path) if rules_path else window_rules.rules_path()
        self.rule_dispatcher = rule_dispatcher
        self.boot_nonce = secrets.token_hex(4)
        self.cursor_query = cursor_query
        self.start_listener = start_listener

        self.window_epoch: dict[str, int] = {"0x0": 1}
        self.active_addr: str = "0x0"
        self.agent_windows: set[str] = set()
        self.window_rules: list[dict[str, Any]] = window_rules.load_rules(self.rules_path)
        self._applied_rules: set[tuple[str, str]] = set()
        self.refs: OrderedDict[str, dict[str, Any]] = OrderedDict()
        self._ref_seq = 0
        self._a11y_cache: OrderedDict[tuple[str, int, str, int], dict[str, Any]] = OrderedDict()

        # Live Hyprland state mirror invalidated on .socket2.sock events
        self._hypr_clients: list[dict[str, Any]] = []
        self._hypr_workspaces: list[dict[str, Any]] = []
        self._hypr_monitors: list[dict[str, Any]] = []
        self._hypr_active_win: dict[str, Any] = {}
        self._hypr_dirty: bool = True

        self.clients: set[asyncio.StreamWriter] = set()
        self.atspi = AtspiSupervisor()
        self.listener = events.HyprlandEventListener(max_events=256)
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._server: Optional[asyncio.AbstractServer] = None
        self._lock_fd = None

        self.active_lease: Optional[dict[str, Any]] = None
        self.lease_waiters: list[tuple[asyncio.Future, asyncio.StreamWriter, bool]] = []
        self.suppress_until: float = 0.0

    def current_epoch_num(self, addr: str | None = None) -> int:
        key = hyprland.normalize_address(addr) or self.active_addr or "0x0"
        return self.window_epoch.get(key, self.window_epoch.get("0x0", 1))

    def format_epoch(self, addr: str | None = None) -> str:
        return f"a:{self.boot_nonce}:{self.current_epoch_num(addr)}"

    def suppress_self_events(self, duration: float = SELF_ACTION_SUPPRESS_SEC) -> None:
        self.suppress_until = max(self.suppress_until, time.monotonic() + duration)

    def _bump_epoch(self, addr: str | None = None) -> tuple[str, int]:
        key = hyprland.normalize_address(addr) or self.active_addr or "0x0"
        self.window_epoch[key] = self.window_epoch.get(key, 0) + 1
        return key, self.window_epoch[key]

    def _refresh_hypr_state_sync(self, force: bool = False) -> None:
        if not force and not self._hypr_dirty:
            return
        mons = hyprland.get_json("monitors")
        clients = hyprland.get_json("clients")
        workspaces = hyprland.get_json("workspaces")
        active = hyprland.get_json("activewindow")
        if isinstance(mons, list):
            self._hypr_monitors = mons
        if isinstance(clients, list):
            self._hypr_clients = clients
        if isinstance(workspaces, list):
            self._hypr_workspaces = workspaces
        if isinstance(active, dict):
            self._hypr_active_win = active
            norm = hyprland.normalize_address(active.get("address"))
            if norm:
                self.active_addr = norm
        self._hypr_dirty = False

    async def _dispatch_rule_batch(self, cmds: list[str], addr: str, rule_ids: list[str]) -> None:
        if not cmds:
            return
        try:
            await asyncio.to_thread(self.rule_dispatcher, cmds)
        except Exception as e:
            console.print(f"Reactive window rule error ({addr}, {rule_ids}): {e}")
        self._hypr_dirty = True
        await self._broadcast({"event": "rule.applied", "addr": addr, "rule_ids": rule_ids})

    def _apply_openwindow_rules(self, ev_data: str) -> list[str]:
        if not self.window_rules:
            return []
        addr, ws_name, win_class, win_title = window_rules.parse_openwindow_payload(ev_data)
        if not addr:
            return []
        batch_cmds: list[str] = []
        matched_ids: list[str] = []
        for rule in list(self.window_rules):
            rid = rule["id"]
            if (addr, rid) in self._applied_rules:
                continue
            if window_rules.rule_matches(rule, win_class=win_class, win_title=win_title, workspace=ws_name):
                cmds = window_rules.build_batch_commands(rule, addr)
                if cmds:
                    self._applied_rules.add((addr, rid))
                    batch_cmds.extend(cmds)
                    matched_ids.append(rid)
        if batch_cmds:
            self.suppress_self_events()
            self._hypr_dirty = True
            if self._loop is not None and self._loop.is_running():
                self._loop.call_soon_threadsafe(
                    asyncio.create_task,
                    self._dispatch_rule_batch(batch_cmds, addr, matched_ids),
                )
            else:
                try:
                    self.rule_dispatcher(batch_cmds)
                except Exception as e:
                    console.print(f"Reactive window rule error ({addr}, {matched_ids}): {e}")
        return matched_ids

    def _on_hypr_event(self, ev_name: str, ev_data: str, _seq: int = 0) -> None:
        if ev_name in (
            "openwindow", "closewindow", "movewindow", "movewindowv2",
            "activewindowv2", "workspace", "workspacev2",
            "createworkspace", "destroyworkspace", "focusedmon", "focusedmonv2",
            "fullscreen", "changefloatingmode", "windowtitlev2",
        ):
            self._hypr_dirty = True
        if ev_name == "openwindow":
            self._apply_openwindow_rules(ev_data)
        if not events.is_epoch_relevant(ev_name, ev_data):
            return
        addr = None
        if ev_name in ("activewindowv2", "closewindow"):
            addr = ev_data.split(",", 1)[0]
            if ev_name == "activewindowv2":
                norm = hyprland.normalize_address(addr) or "0x0"
                self.active_addr = norm
            elif ev_name == "closewindow":
                norm_closed = hyprland.normalize_address(addr)
                self.agent_windows.discard(norm_closed)
                self._applied_rules = {(a, rid) for (a, rid) in self._applied_rules if a != norm_closed}
                self._hypr_clients = [
                    c for c in self._hypr_clients
                    if hyprland.normalize_address(c.get("address")) != norm_closed
                ]
        elif ev_name in ("openwindow", "movewindow", "movewindowv2"):
            addr = ev_data.split(",", 1)[0]

        key, new_epoch = self._bump_epoch(addr)
        if self._loop is not None:
            self._loop.call_soon_threadsafe(
                asyncio.create_task,
                self._broadcast({"event": "epoch.changed", "addr": key, "window_epoch": new_epoch}),
            )
            if (
                self.active_lease is not None
                and time.monotonic() >= self.suppress_until
                and ev_name in ("activewindowv2", "workspacev2", "focusedmon", "focusedmonv2", "closewindow")
            ):
                self._loop.call_soon_threadsafe(
                    asyncio.create_task,
                    self.revoke_active_lease("focus_changed"),
                )

    def _execute_window_action_sync(
        self,
        act: str,
        target: str | None,
        window_sel: str | None,
        silent: bool,
        win: dict[str, Any] | None,
    ) -> dict[str, Any]:
        addr = hyprland.normalize_address((win or {}).get("address")) or window_sel or ""
        ws_id = ((win or {}).get("workspace") or {}).get("id") if isinstance((win or {}).get("workspace"), dict) else (win or {}).get("workspace")
        is_floating = bool((win or {}).get("floating", False))
        fs_mode = int((win or {}).get("fullscreen", 0) or 0)

        if act == "focus":
            sel = window_sel or target or ""
            if win and addr and addr == self.active_addr:
                return {"ok": True, "action": "focus", "address": addr, "status": "already focused (no-op)"}
            hyprland.focus_window(sel)
            return {"ok": True, "action": "focus", "target": sel, "address": addr or None}
        if act == "move":
            if not target:
                return {"ok": False, "code": "usage_error", "message": "--target WORKSPACE is required"}
            if win and str(ws_id) == str(target):
                return {"ok": True, "action": "move", "address": addr, "workspace": target, "status": f"already on workspace {target} (no-op)"}
            hyprland.move_window_to_workspace(target, target=window_sel, silent=silent)
            return {"ok": True, "action": "move", "address": addr or None, "workspace": target, "silent": silent}
        if act == "move-pixel":
            parts = (target or "").split()
            if len(parts) != 2:
                return {"ok": False, "code": "usage_error", "message": "move-pixel target must be 'X Y', e.g. '100 200'"}
            hyprland.move_window_pixel(int(parts[0]), int(parts[1]), target=window_sel, relative=False)
            return {"ok": True, "action": "move-pixel", "address": addr or None, "x": int(parts[0]), "y": int(parts[1])}
        if act == "resize":
            parts = (target or "").split()
            if len(parts) != 2:
                return {"ok": False, "code": "usage_error", "message": "resize target must be 'W H', e.g. '20 -10'"}
            hyprland.resize_window(int(parts[0]), int(parts[1]), target=window_sel)
            return {"ok": True, "action": "resize", "address": addr or None, "dw": int(parts[0]), "dh": int(parts[1])}
        if act == "resize-pixel":
            parts = (target or "").split()
            if len(parts) != 2:
                return {"ok": False, "code": "usage_error", "message": "resize-pixel target must be 'W H', e.g. '800 600'"}
            hyprland.resize_window_pixel(int(parts[0]), int(parts[1]), target=window_sel, relative=False)
            return {"ok": True, "action": "resize-pixel", "address": addr or None, "width": int(parts[0]), "height": int(parts[1])}
        if act == "float":
            if win and is_floating:
                return {"ok": True, "action": "float", "address": addr, "status": "already floating (no-op)"}
            hyprland.set_window_float("on" if win else "toggle", target=window_sel)
            return {"ok": True, "action": "float", "address": addr or None}
        if act == "tile":
            if win and not is_floating:
                return {"ok": True, "action": "tile", "address": addr, "status": "already tiled (no-op)"}
            hyprland.set_window_float("off" if win else "toggle", target=window_sel)
            return {"ok": True, "action": "tile", "address": addr or None}
        if act == "fullscreen":
            if win and fs_mode == 2:
                return {"ok": True, "action": "fullscreen", "address": addr, "status": "already fullscreen (no-op)"}
            hyprland.set_window_fullscreen("fullscreen", "set" if win else "toggle", target=window_sel)
            return {"ok": True, "action": "fullscreen", "address": addr or None}
        if act == "maximize":
            if win and fs_mode == 1:
                return {"ok": True, "action": "maximize", "address": addr, "status": "already maximized (no-op)"}
            hyprland.set_window_fullscreen("maximized", "set" if win else "toggle", target=window_sel)
            return {"ok": True, "action": "maximize", "address": addr or None}
        if act == "minimize":
            if win and str(ws_id) == "special:minimized":
                return {"ok": True, "action": "minimize", "address": addr, "status": "already minimized (no-op)"}
            hyprland.move_window_to_workspace("special:minimized", target=window_sel, silent=True)
            return {"ok": True, "action": "minimize", "address": addr or None}
        if act == "pin":
            hyprland.pin_window(target=window_sel)
            return {"ok": True, "action": "pin", "address": addr or None}
        if act == "center":
            hyprland.center_window(target=window_sel)
            return {"ok": True, "action": "center", "address": addr or None}
        if act == "close":
            if window_sel and not win:
                return {"ok": True, "action": "close", "target": window_sel, "status": "already closed (no-op)"}
            hyprland.close_window(target=window_sel)
            return {"ok": True, "action": "close", "address": addr or None}
        if act == "kill":
            if window_sel and not win:
                return {"ok": True, "action": "kill", "target": window_sel, "status": "already closed (no-op)"}
            if win and win.get("pid"):
                try:
                    os.kill(int(win["pid"]), signal.SIGKILL)
                    return {"ok": True, "action": "kill", "address": addr, "pid": int(win["pid"])}
                except OSError:
                    return {"ok": True, "action": "kill", "address": addr, "status": "already closed (no-op)"}
            hyprland.run_hyprctl("kill")
            return {"ok": True, "action": "kill"}
        return {"ok": False, "code": "usage_error", "message": f"unsupported window action {act!r}"}
    async def _send(self, writer: asyncio.StreamWriter, payload: dict[str, Any]) -> None:
        if writer.is_closing():
            self.clients.discard(writer)
            return
        try:
            writer.write((json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8"))
            await writer.drain()
        except Exception:
            self.clients.discard(writer)

    async def _broadcast(self, payload: dict[str, Any]) -> None:
        for w in list(self.clients):
            await self._send(w, payload)

    async def _expire_lease_if_needed(self) -> None:
        if self.active_lease and time.monotonic() >= self.active_lease["expires_at"]:
            await self.revoke_active_lease("timeout", clear_queue=False)

    async def revoke_active_lease(self, reason: str, *, clear_queue: bool = True) -> dict[str, Any]:
        sys_input.release_all_held()
        revoked_id = None
        if self.active_lease is not None:
            revoked_id = self.active_lease["lease_id"]
            owner = self.active_lease.get("owner_writer")
            ev = {
                "event": "lease.revoked",
                "lease_id": revoked_id,
                "reason": reason,
                "epoch": self.format_epoch(),
            }
            self.active_lease = None
            await self._broadcast(ev)
            if owner and owner not in self.clients:
                await self._send(owner, ev)

        if clear_queue:
            while self.lease_waiters:
                fut, _w, _b = self.lease_waiters.pop(0)
                if not fut.done():
                    fut.set_result({"ok": False, "code": "lease_revoked", "reason": reason})
        elif self.lease_waiters:
            fut, _w, _b = self.lease_waiters.pop(0)
            if not fut.done():
                fut.set_result({"ok": True})
        return {"revoked_lease_id": revoked_id, "reason": reason}

    async def acquire_lease(
        self,
        writer: asyncio.StreamWriter,
        *,
        bind_connection: bool = True,
        ttl_ms: int = int(LEASE_TTL_SEC * 1000),
    ) -> dict[str, Any]:
        await self._expire_lease_if_needed()
        if self.active_lease is not None:
            if len(self.lease_waiters) >= MAX_LEASE_QUEUE:
                return {"ok": False, "code": "lease_queue_full", "reason": f"max_queued={MAX_LEASE_QUEUE} reached", "retry": "abort"}
            fut: asyncio.Future = asyncio.get_running_loop().create_future()
            self.lease_waiters.append((fut, writer, bind_connection))
            gate = await fut
            if not gate.get("ok"):
                return {"ok": False, "code": gate.get("code", "lease_revoked"), "reason": gate.get("reason", "cancelled"), "retry": "abort"}

        lease_id = f"l_{secrets.token_hex(6)}"
        pos = self.cursor_query()
        self.active_lease = {
            "lease_id": lease_id,
            "owner_writer": writer if bind_connection else None,
            "acquired_at": time.monotonic(),
            "expires_at": time.monotonic() + (max(500, ttl_ms) / 1000.0),
            "last_cursor": pos,
        }
        return {
            "ok": True,
            "lease_id": lease_id,
            "ttl_ms": max(500, ttl_ms),
            "cursor": list(pos) if pos else None,
        }

    async def release_lease(self, lease_id: str | None = None) -> dict[str, Any]:
        if self.active_lease is None:
            return {"ok": True, "released": False, "reason": "no active lease (no-op)"}
        if lease_id and self.active_lease["lease_id"] != lease_id:
            return {"ok": False, "code": "lease_mismatch", "reason": "specified lease_id is not active"}
        sys_input.release_all_held()
        old = self.active_lease["lease_id"]
        self.active_lease = None
        if self.lease_waiters:
            fut, _w, _b = self.lease_waiters.pop(0)
            if not fut.done():
                fut.set_result({"ok": True})
        return {"ok": True, "released": True, "lease_id": old}

    async def _guard_lease_for_input(self, lease_id: str | None) -> Optional[dict[str, Any]]:
        await self._expire_lease_if_needed()
        if self.active_lease is None:
            return {"code": "lease_revoked", "message": "No active input lease; acquire lease before input", "retry": "abort"}
        if lease_id and self.active_lease["lease_id"] != lease_id:
            return {"code": "lease_revoked", "message": "Supplied lease_id is no longer active", "retry": "abort"}
        last = self.active_lease.get("last_cursor")
        cur = self.cursor_query()
        if last is not None and cur is not None:
            dist = math.hypot(cur[0] - last[0], cur[1] - last[1])
            if dist > CURSOR_TAKEOVER_PX:
                await self.revoke_active_lease("cursor_moved")
                return {
                    "code": "lease_revoked",
                    "message": f"User moved pointer {round(dist, 1)}px (> {int(CURSOR_TAKEOVER_PX)}px); lease revoked",
                    "retry": "abort",
                }
        self.active_lease["expires_at"] = time.monotonic() + LEASE_TTL_SEC
        return None

    def _register_nodes(self, payload: Any, addr: str = "0x0") -> Any:
        epoch_num = self.current_epoch_num(addr)

        def _stamp(obj: Any) -> None:
            if isinstance(obj, list):
                for item in obj:
                    _stamp(item)
                return
            if not isinstance(obj, dict):
                return
            if "path" in obj and isinstance(obj["path"], list):
                self._ref_seq += 1
                ref = f"a:{self.boot_nonce}:{epoch_num}:{self._ref_seq}"
                obj["ref"] = ref
                self.refs[ref] = {
                    "addr": addr,
                    "window_epoch": epoch_num,
                    "app": obj.get("app", ""),
                    "pid": obj.get("pid"),
                    "path": list(obj["path"]),
                    "role": obj.get("role", ""),
                    "name_hash": obj.get("name_hash", ""),
                    "bounds": obj.get("bounds"),
                }
                while len(self.refs) > MAX_REFS:
                    self.refs.popitem(last=False)
            if "children" in obj:
                _stamp(obj["children"])

        _stamp(payload)
        return payload

    def _resolve_ref_and_epoch(self, req: dict[str, Any]) -> tuple[dict[str, Any] | None, Optional[dict[str, Any]]]:
        params = req.get("params") or {}
        ref = params.get("ref")
        expected_epoch = req.get("expected_epoch") or params.get("expected_epoch")
        ref_rec: Optional[dict[str, Any]] = None

        if ref:
            try:
                parsed = accessibility.parse_ref(ref)
            except ValueError as e:
                return None, {"code": "stale_ref", "message": str(e), "retry": "reobserve"}
            if parsed["boot_nonce"] != self.boot_nonce or ref not in self.refs:
                return None, {"code": "stale_ref", "message": f"unknown or expired ref {ref}", "retry": "reobserve"}
            ref_rec = self.refs[ref]
            cur = self.current_epoch_num(ref_rec["addr"])
            if cur != ref_rec["window_epoch"]:
                return None, {"code": "stale_ref", "message": "window epoch advanced since ref observation", "retry": "reobserve"}

        if expected_epoch:
            parts = str(expected_epoch).split(":")
            if len(parts) >= 3 and parts[0] == "a":
                if parts[1] != self.boot_nonce:
                    return None, {"code": "stale_ref", "message": "daemon rebooted since observation", "retry": "reobserve"}
                exp_num = int(parts[2])
            else:
                exp_num = int(parts[0])
            target_addr = ref_rec["addr"] if ref_rec else self.active_addr
            if self.current_epoch_num(target_addr) != exp_num:
                return None, {"code": "stale_ref", "message": "expected_epoch mismatch", "retry": "reobserve"}

        return ref_rec, None

    async def _run_guarded_input(
        self,
        writer: Optional[asyncio.StreamWriter],
        lease_id: str | None,
        fn: Callable[[], Any],
    ) -> tuple[bool, Any]:
        ephemeral = False
        active_lease_id = lease_id
        if not active_lease_id:
            acq = await self.acquire_lease(writer, bind_connection=False)  # type: ignore[arg-type]
            if not acq.get("ok"):
                return False, {"code": acq.get("code", "lease_revoked"), "message": acq.get("reason", "lease busy"), "retry": acq.get("retry", "abort")}
            active_lease_id = acq["lease_id"]
            ephemeral = True

        err = await self._guard_lease_for_input(active_lease_id)
        if err is not None:
            return False, err

        try:
            self.suppress_self_events()
            result = await asyncio.to_thread(fn)
            if self.active_lease and self.active_lease["lease_id"] == active_lease_id:
                self.active_lease["last_cursor"] = self.cursor_query()
            return True, result
        except Exception as e:
            sys_input.release_all_held()
            return False, {"code": "input_error", "message": str(e), "retry": "none"}
        finally:
            if ephemeral:
                await self.release_lease(active_lease_id)

    async def handle_request(self, writer: asyncio.StreamWriter, req: dict[str, Any]) -> dict[str, Any]:
        req_id = req.get("id")
        op = req.get("op")
        params = dict(req.get("params") or {})
        lease_id = req.get("lease_id") or params.get("lease_id")

        def ok(data: Any) -> dict[str, Any]:
            return {"id": req_id, "ok": True, "data": data, "epoch": self.format_epoch()}

        def fail(code: str, message: str, retry: str = "none") -> dict[str, Any]:
            return {"id": req_id, "ok": False, "error": {"code": code, "message": message, "retry": retry}, "epoch": self.format_epoch()}

        if op == "health":
            return ok({
                "pid": os.getpid(),
                "boot_nonce": self.boot_nonce,
                "active_epoch": self.current_epoch_num(),
                "active_lease": self.active_lease["lease_id"] if self.active_lease else None,
                "quarantined_count": len(self.atspi.quarantine),
                "agent_window_count": len(self.agent_windows),
                "window_rule_count": len(self.window_rules),
            })

        if op == "rule.list":
            return ok([window_rules.summarize_rule(r) for r in self.window_rules])

        if op == "rule.add":
            try:
                new_rule = window_rules.normalize_rule(params)
            except ValueError as e:
                return fail("usage_error", str(e), retry="none")
            if any(r["id"] == new_rule["id"] for r in self.window_rules):
                return fail("rule_exists", f"window rule {new_rule['id']!r} already exists", retry="none")
            self.window_rules.append(new_rule)
            await asyncio.to_thread(window_rules.save_rules, self.window_rules, self.rules_path)
            applied_to: list[str] = []
            if params.get("apply_existing"):
                await asyncio.to_thread(self._refresh_hypr_state_sync)
                batch_cmds: list[str] = []
                for c in self._hypr_clients:
                    c_addr = hyprland.normalize_address(c.get("address"))
                    c_ws = str(((c.get("workspace") or {}).get("name") if isinstance(c.get("workspace"), dict) else c.get("workspace")) or "")
                    if c_addr and (c_addr, new_rule["id"]) not in self._applied_rules and window_rules.rule_matches(
                        new_rule,
                        win_class=str(c.get("class") or ""),
                        win_title=str(c.get("title") or ""),
                        workspace=c_ws,
                    ):
                        cmds = window_rules.build_batch_commands(new_rule, c_addr)
                        if cmds:
                            self._applied_rules.add((c_addr, new_rule["id"]))
                            batch_cmds.extend(cmds)
                            applied_to.append(c_addr)
                if batch_cmds:
                    self.suppress_self_events()
                    await asyncio.to_thread(self.rule_dispatcher, batch_cmds)
                    self._hypr_dirty = True
            summary = window_rules.summarize_rule(new_rule)
            if applied_to:
                summary["applied_to"] = applied_to
            return ok(summary)

        if op == "rule.remove":
            rid = str(params.get("id") or "").strip()
            if not rid:
                return fail("usage_error", "rule id is required", retry="none")
            kept = [r for r in self.window_rules if r["id"] != rid]
            if len(kept) == len(self.window_rules):
                return fail("rule_not_found", f"window rule {rid!r} not found", retry="none")
            self.window_rules = kept
            self._applied_rules = {(a, x) for (a, x) in self._applied_rules if x != rid}
            await asyncio.to_thread(window_rules.save_rules, self.window_rules, self.rules_path)
            return ok({"removed": True, "id": rid})

        if op == "rule.set":
            rid = str(params.get("id") or "").strip()
            if not rid:
                return fail("usage_error", "rule id is required", retry="none")
            enabled = bool(params.get("enabled", True))
            target_rule = next((r for r in self.window_rules if r["id"] == rid), None)
            if target_rule is None:
                return fail("rule_not_found", f"window rule {rid!r} not found", retry="none")
            target_rule["enabled"] = enabled
            await asyncio.to_thread(window_rules.save_rules, self.window_rules, self.rules_path)
            return ok(window_rules.summarize_rule(target_rule))

        if op == "rule.reload":
            self.window_rules = await asyncio.to_thread(window_rules.load_rules, self.rules_path)
            return ok({"reloaded": True, "count": len(self.window_rules), "path": str(self.rules_path)})

        if op == "windows.list":
            await asyncio.to_thread(self._refresh_hypr_state_sync)
            return ok([
                hyprland.summarize_window(c, self._hypr_monitors, active_addr=self.active_addr)
                for c in self._hypr_clients
            ])

        if op == "window.active":
            await asyncio.to_thread(self._refresh_hypr_state_sync)
            if not self._hypr_active_win:
                return fail("no_window", "no active Hyprland window", retry="none")
            return ok(
                hyprland.summarize_window(
                    self._hypr_active_win, self._hypr_monitors, active_addr=self.active_addr
                )
            )

        if op == "workspaces.list":
            await asyncio.to_thread(self._refresh_hypr_state_sync)
            return ok([
                hyprland.summarize_workspace(ws, clients=self._hypr_clients)
                for ws in self._hypr_workspaces
            ])

        if op == "monitors.list":
            await asyncio.to_thread(self._refresh_hypr_state_sync)
            return ok([hyprland.summarize_monitor(m) for m in self._hypr_monitors])

        if op == "window.focus":
            target = params.get("target") or ""
            self.suppress_self_events()
            out = await asyncio.to_thread(hyprland.focus_window, target)
            self._hypr_dirty = True
            return ok({"focused": target, "output": out})

        if op == "window.action":
            act = params.get("action") or ""
            target = params.get("target")
            window_sel = params.get("window")
            silent = bool(params.get("silent", False))
            await asyncio.to_thread(self._refresh_hypr_state_sync)
            win = hyprland.resolve_window(window_sel or (target if act in ("focus", "close", "kill", "float", "tile", "fullscreen", "maximize", "minimize", "pin", "center") and target else None), clients=self._hypr_clients)
            self.suppress_self_events()
            res_data = await asyncio.to_thread(
                self._execute_window_action_sync, act, target, window_sel, silent, win
            )
            if not res_data.get("ok", True):
                return fail(res_data.get("code", "window_error"), res_data.get("message", "window action failed"))
            self._hypr_dirty = True
            return ok(res_data)

        if op == "launch.track":
            addr = hyprland.normalize_address(params.get("address"))
            if addr:
                self.agent_windows.add(addr)
            return ok({"tracked": addr, "agent_window_count": len(self.agent_windows)})

        if op == "workspace.ensure":
            await asyncio.to_thread(self._refresh_hypr_state_sync)
            res = await asyncio.to_thread(
                hyprland.organize_workspaces,
                agent_windows=self.agent_windows,
                clients=self._hypr_clients or None,
                dry_run=bool(params.get("dry_run", False)),
            )
            if res.get("error_code"):
                return fail(res["error_code"], res["error"], retry="none")
            self._hypr_dirty = True
            return ok(res)

        if op in ("a11y.tree", "a11y.find"):
            action = "tree" if op == "a11y.tree" else "find"
            cache_key = (
                self.active_addr,
                self.current_epoch_num(self.active_addr),
                str(params.get("app") or ""),
                int(params.get("max_depth", 6)),
            )
            if op == "a11y.tree" and cache_key in self._a11y_cache:
                cached = self._a11y_cache[cache_key]
                self._a11y_cache.move_to_end(cache_key)
                return ok(cached)
            worker_res = await self.atspi.call(
                action, params, target_app=params.get("app"), target_pid=params.get("pid"),
            )
            if not worker_res.get("ok"):
                return fail(worker_res["code"], worker_res["reason"], retry="abort")
            data = worker_res["data"]
            nodes = data.get("nodes") if isinstance(data, dict) and "nodes" in data else data
            self._register_nodes(nodes, addr=self.active_addr)
            if op == "a11y.tree" and isinstance(data, dict):
                self._a11y_cache[cache_key] = data
                while len(self._a11y_cache) > 16:
                    self._a11y_cache.popitem(last=False)
            return ok(data)

        if op in ("a11y.act", "a11y.read"):
            ref_rec, ref_err = self._resolve_ref_and_epoch(req)
            if ref_err is not None:
                return fail(ref_err["code"], ref_err["message"], retry=ref_err["retry"])
            worker_action = "act" if op == "a11y.act" else "get_text"
            wparams = dict(params)
            if ref_rec is not None:
                wparams["path"] = ref_rec["path"]
                wparams["expected"] = {
                    "role": ref_rec["role"],
                    "name_hash": ref_rec["name_hash"],
                    "bounds": ref_rec["bounds"],
                }
            worker_res = await self.atspi.call(
                worker_action,
                wparams,
                target_app=(ref_rec or {}).get("app") or params.get("app"),
                target_pid=(ref_rec or {}).get("pid") or params.get("pid"),
            )
            if not worker_res.get("ok"):
                return fail(worker_res["code"], worker_res["reason"], retry="reobserve")
            payload = worker_res["data"]
            if not payload.get("ok", True):
                if payload.get("code") == "no_atspi_action" and params.get("allow_pointer_fallback") and payload.get("fallback"):
                    fb = payload["fallback"]
                    if fb.get("kind") == "pointer_click":
                        in_ok, in_data = await self._run_guarded_input(
                            writer, lease_id, lambda: sys_input.mouse_action("click", int(fb["x"]), int(fb["y"])),
                        )
                        if not in_ok:
                            return fail(in_data["code"], in_data["message"], retry=in_data.get("retry", "abort"))
                        return ok({"method": "tier5_pointer_fallback", "x": fb["x"], "y": fb["y"]})
                return fail(payload.get("code", "action_failed"), payload.get("reason", "AT-SPI failed"), retry=payload.get("retry", "none"))
            return ok(payload)

        if op == "capture.frame":
            try:
                cap = await asyncio.to_thread(
                    screen.capture_frame,
                    mode=params.get("mode", "fullscreen"),
                    output=params.get("output"),
                    delay=float(params.get("delay", 0.0)),
                    window=params.get("window"),
                    region=params.get("region"),
                    window_epochs=dict(self.window_epoch),
                )
            except PermissionError as e:
                return fail("privacy_blocked", str(e), retry="abort")
            except Exception as e:
                return fail("capture_error", str(e), retry="none")
            if not cap.get("ok"):
                return fail(cap.get("code", "capture_error"), cap.get("reason", "capture blocked"), retry="reobserve")
            return ok(cap)

        if op == "ocr.read":
            res = await asyncio.to_thread(
                ocr.run_ocr_structured,
                source=params.get("source", "active"),
                file=params.get("file"),
                boxes=bool(params.get("boxes", False)),
                window=params.get("window"),
                region=params.get("region"),
                window_epochs=dict(self.window_epoch),
            )
            if not res.get("ok"):
                return fail(res.get("code", "ocr_error"), res.get("reason", "OCR failed"), retry="reobserve")
            return ok(res)

        if op == "clipboard.read":
            kind = params.get("kind", "paste")
            res = await asyncio.to_thread(clipboard.history_checked if kind == "history" else clipboard.paste_text_checked)
            if not res.get("ok"):
                return fail(res.get("code", "privacy_blocked"), res.get("reason", "clipboard blocked"), retry="abort")
            return ok(res)

        if op == "lease.acquire":
            res = await self.acquire_lease(
                writer,
                bind_connection=bool(params.get("bind_connection", True)),
                ttl_ms=int(params.get("ttl_ms", int(LEASE_TTL_SEC * 1000))),
            )
            if not res.get("ok"):
                return fail(res.get("code", "lease_error"), res.get("reason", "lease failed"), retry=res.get("retry", "abort"))
            return ok(res)

        if op == "lease.release":
            res = await self.release_lease(lease_id)
            if not res.get("ok"):
                return fail(res.get("code", "lease_mismatch"), res.get("reason", "release failed"), retry="none")
            return ok(res)

        if op == "lease.revoke":
            res = await self.revoke_active_lease(params.get("reason", "panic"), clear_queue=True)
            return ok(res)

        if op == "input.action":
            kind = params.get("kind")
            if kind == "mouse":
                in_ok, in_data = await self._run_guarded_input(
                    writer,
                    lease_id,
                    lambda: sys_input.mouse_action(
                        params["action"],
                        params.get("x"),
                        params.get("y"),
                        to_x=params.get("to_x"),
                        to_y=params.get("to_y"),
                        dx=int(params.get("dx", 0)),
                        dy=int(params.get("dy", 0)),
                    ),
                )
            elif kind == "keyboard":
                kb_action = params.get("action")
                if kb_action == "type":
                    in_ok, in_data = await self._run_guarded_input(
                        writer, lease_id, lambda: {"backend": sys_input.type_text(params["text"])}
                    )
                elif kb_action == "hotkey":
                    in_ok, in_data = await self._run_guarded_input(
                        writer, lease_id, lambda: {"backend": sys_input.hotkey(params["text"], window_address=params.get("window"))}
                    )
                else:
                    return fail("usage_error", f"unknown keyboard action {kb_action!r}")
            else:
                return fail("usage_error", f"unknown input kind {kind!r}")

            if not in_ok:
                return fail(in_data["code"], in_data["message"], retry=in_data.get("retry", "abort"))
            return ok(in_data)

        if op == "wait.event":
            since_seq = params.get("since_seq")
            if since_seq is None:
                since_seq = self.listener.current_seq()
            ev = await asyncio.to_thread(
                self.listener.wait_buffered,
                params["event"],
                params.get("match"),
                float(params.get("timeout", 10.0)),
                int(since_seq),
            )
            if ev is None:
                return fail("timeout", f"timed out waiting for {params.get('event')}", retry="none")
            return ok(ev)

        return fail("unknown_op", f"unsupported daemon op {op!r}")

    async def _handle_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        uid = _extract_peer_uid(writer)
        if uid is not None and uid != os.getuid():
            await self._send(writer, {"ok": False, "error": {"code": "unauthorized_uid", "message": "peer UID mismatch"}})
            writer.close()
            return

        self.clients.add(writer)
        try:
            while True:
                try:
                    line = await reader.readline()
                except (BrokenPipeError, ConnectionResetError, OSError):
                    break
                if not line:
                    break
                text = line.decode("utf-8", errors="replace").strip()
                if not text:
                    continue
                try:
                    req = json.loads(text)
                except json.JSONDecodeError as e:
                    await self._send(writer, {"ok": False, "error": {"code": "invalid_json", "message": str(e)}})
                    continue
                resp = await self.handle_request(writer, req)
                await self._send(writer, resp)
        finally:
            self.clients.discard(writer)
            self.lease_waiters = [(f, w, b) for (f, w, b) in self.lease_waiters if w is not writer]
            if self.active_lease and self.active_lease.get("owner_writer") is writer:
                await self.revoke_active_lease("disconnect", clear_queue=False)
            writer.close()

    async def start(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._stop_event = asyncio.Event()
        self.sock_path.parent.mkdir(parents=True, exist_ok=True)
        os.chmod(self.sock_path.parent, 0o700)
        self.runtime_dir.mkdir(parents=True, exist_ok=True)
        os.chmod(self.runtime_dir, 0o700)

        lock_path = self.runtime_dir / "daemon.lock"
        self._lock_fd = open(lock_path, "w")
        os.chmod(lock_path, 0o600)
        fcntl.flock(self._lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)

        if self.sock_path.exists():
            self.sock_path.unlink()

        self._server = await asyncio.start_unix_server(self._handle_client, path=str(self.sock_path))
        os.chmod(self.sock_path, 0o600)

        if self.start_listener:
            self.listener.add_callback(self._on_hypr_event)
            self.listener.start()

    async def stop(self) -> None:
        self.listener.stop()
        self.atspi.close()
        sys_input.release_all_held()
        for writer in list(self.clients):
            try:
                writer.close()
            except Exception:
                pass
        if self._server is not None:
            self._server.close()
            try:
                await asyncio.wait_for(self._server.wait_closed(), timeout=0.5)
            except TimeoutError:
                pass
        if self.sock_path.exists():
            self.sock_path.unlink()
        if self._lock_fd is not None:
            fcntl.flock(self._lock_fd, fcntl.LOCK_UN)
            self._lock_fd.close()
            self._lock_fd = None

    async def serve_forever(self) -> None:
        await self.start()
        assert self._server is not None
        assert self._stop_event is not None
        try:
            await self._server.start_serving()
            await self._stop_event.wait()
        finally:
            await self.stop()


def run_server() -> None:
    daemon = AutomationDaemon()
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, lambda: daemon._stop_event.set() if daemon._stop_event else None)
    try:
        loop.run_until_complete(daemon.serve_forever())
    except (asyncio.CancelledError, KeyboardInterrupt):
        pass
    finally:
        loop.close()


if __name__ == "__main__":
    run_server()
