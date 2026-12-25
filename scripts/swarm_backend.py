"""Swarm registry + Herdr (protocol 16+/22) and tmux worker backends."""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

DEFAULT_TMUX_SESSION = "oa-swarm"
DEFAULT_HERDR_WORKSPACE = "oa-swarm"
DEFAULT_HERDR_SOCK = Path.home() / ".config" / "herdr" / "herdr.sock"
TERMINAL_STATUSES = frozenset({"idle", "done", "blocked"})
STALL_THRESHOLD_SEC = 300.0


def default_registry_path() -> Path:
    state = os.environ.get("XDG_STATE_HOME")
    base = Path(state) if state else (Path.home() / ".local" / "state")
    return base / "omarchy-automation" / "swarm.json"


def _run(cmd: list[str], *, timeout: float = 15.0) -> tuple[int, str, str]:
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
        return res.returncode, res.stdout.strip(), res.stderr.strip()
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 1, "", str(exc)


class SwarmRegistry:
    """Atomic 0600 JSON worker registry persisted across harness restarts."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or default_registry_path()

    def load(self) -> dict[str, dict[str, Any]]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, json.JSONDecodeError):
            return {}

    def save(self, data: dict[str, dict[str, Any]]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        tmp = self.path.with_suffix(".tmp")
        with tmp.open("w", encoding="utf-8") as fh:
            fh.write(json.dumps(data, indent=2, sort_keys=True) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, self.path)

    def put(self, worker_id: str, record: dict[str, Any]) -> None:
        data = self.load()
        data[worker_id] = record
        self.save(data)

    def remove(self, worker_id: str) -> dict[str, Any] | None:
        data = self.load()
        old = data.pop(worker_id, None)
        if old is not None:
            self.save(data)
        return old


def herdr_socket_path() -> Path:
    env = os.environ.get("HERDR_SOCKET_PATH", "").strip()
    return Path(env) if env else DEFAULT_HERDR_SOCK


def herdr_available(sock_path: Path | None = None, *, timeout: float = 0.3) -> bool:
    """Verify herdr CLI exists AND its AF_UNIX control socket is actually accepting connections."""
    if shutil.which("herdr") is None:
        return False
    target = sock_path or herdr_socket_path()
    if not target.exists():
        return False
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as cli:
            cli.settimeout(timeout)
            cli.connect(str(target))
        return True
    except OSError:
        return False


def ensure_herdr_server(sock_path: Path | None = None, *, wait_sec: float = 3.0) -> bool:
    """Ensure a persistent `herdr server` is running; starts one detached if down."""
    target = sock_path or herdr_socket_path()
    if herdr_available(target):
        return True
    if shutil.which("herdr") is None:
        return False
    try:
        subprocess.Popen(
            ["herdr", "server"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError:
        return False
    deadline = time.monotonic() + wait_sec
    while time.monotonic() < deadline:
        if herdr_available(target):
            return True
        time.sleep(0.1)
    return False


def _rpc_herdr(sock_path: Path, request: dict[str, Any], *, timeout: float = 5.0) -> dict[str, Any]:
    """Send one newline-delimited JSON-RPC request to Herdr's control socket."""
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as cli:
        cli.settimeout(timeout)
        cli.connect(str(sock_path))
        cli.sendall((json.dumps(request, separators=(",", ":")) + "\n").encode("utf-8"))
        buf = b""
        deadline = time.monotonic() + timeout
        while b"\n" not in buf:
            rem = deadline - time.monotonic()
            if rem <= 0:
                raise TimeoutError("herdr RPC timed out")
            cli.settimeout(rem)
            chunk = cli.recv(65536)
            if not chunk:
                raise ConnectionError("herdr socket closed before reply")
            buf += chunk
        line = buf.split(b"\n", 1)[0]
        resp = json.loads(line.decode("utf-8", "replace"))
        if not isinstance(resp, dict) or resp.get("error") is not None:
            raise RuntimeError(f"herdr RPC error: {resp!r}")
        return resp


def set_herdr_agent_view(sock_path: Path, action: str = "set", *, source: str = "oa-swarm", label: str = "swarm") -> dict[str, Any]:
    """Set or clear display-only agent view grouping on Herdr (protocol 22, Firstmate pattern)."""
    if action == "set":
        req: dict[str, Any] = {
            "id": "oa-agent-view",
            "method": "agent.view.set",
            "params": {"source": source, "label": label, "sort": [{"field": "workspace_order"}]},
        }
    elif action == "clear":
        req = {"id": "oa-agent-view", "method": "agent.view.clear", "params": {"source": source}}
    else:
        raise ValueError(f"unknown view action {action!r}; expected set or clear")
    return _rpc_herdr(sock_path, req)


def _unwrap_result(raw: str) -> dict[str, Any]:
    parsed = json.loads(raw)
    if not isinstance(parsed, dict):
        return {}
    res = parsed.get("result")
    return res if isinstance(res, dict) else parsed


def wait_herdr_status_event(
    sock_path: Path,
    pane_ids: list[str],
    *,
    until: frozenset[str] = TERMINAL_STATUSES,
    timeout: float = 60.0,
) -> dict[str, str] | None:
    """Block on Herdr's AF_UNIX pane.agent_status_changed stream with zero polling tokens."""
    if not pane_ids or timeout <= 0:
        return None
    deadline = time.monotonic() + timeout
    try:
        cli = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        cli.settimeout(min(5.0, timeout))
        cli.connect(str(sock_path))
    except OSError:
        return None
    with cli:
        req = {
            "id": "oa-swarm-wait",
            "method": "events.subscribe",
            "params": {"subscriptions": [{"type": "pane.agent_status_changed", "pane_id": pid} for pid in pane_ids]},
        }
        try:
            cli.sendall((json.dumps(req) + "\n").encode("utf-8"))
        except OSError:
            return None
        buf = b""
        acked = False
        while True:
            while b"\n" not in buf:
                rem = deadline - time.monotonic()
                if rem <= 0:
                    return None
                cli.settimeout(rem)
                try:
                    chunk = cli.recv(65536)
                except (TimeoutError, OSError):
                    return None
                if not chunk:
                    return None
                buf += chunk
            raw, buf = buf.split(b"\n", 1)
            try:
                msg = json.loads(raw.decode("utf-8", "replace"))
            except json.JSONDecodeError:
                continue
            if not acked:
                if (msg.get("result") or {}).get("type") == "subscription_started":
                    acked = True
                    continue
                return None
            if msg.get("event") != "pane.agent_status_changed":
                continue
            data = msg.get("data") or {}
            status = str(data.get("agent_status") or "").lower()
            if status in until:
                return {
                    "pane_id": str(data.get("pane_id") or ""),
                    "workspace_id": str(data.get("workspace_id") or ""),
                    "status": status,
                    "agent": str(data.get("agent") or ""),
                }


class HerdrBackend:
    """Agent-native multiplexer backend wrapping `herdr` CLI + AF_UNIX push events."""

    name = "herdr"

    def __init__(
        self,
        *,
        run_fn: Callable[..., tuple[int, str, str]] = _run,
        sock_path: Path | None = None,
        workspace_label: str = DEFAULT_HERDR_WORKSPACE,
    ) -> None:
        self._run = run_fn
        self.sock_path = sock_path or herdr_socket_path()
        self.workspace_label = workspace_label

    def ensure_workspace(self) -> str:
        """Find or create the single dedicated swarm workspace (refuses ambiguous duplicates)."""
        rc, out, _err = self._run(["herdr", "workspace", "list"])
        if rc == 0 and out:
            try:
                res = _unwrap_result(out)
                matches = [
                    str(ws.get("workspace_id") or "")
                    for ws in (res.get("workspaces") or [])
                    if isinstance(ws, dict) and ws.get("label") == self.workspace_label
                ]
                matches = [m for m in matches if m]
                if len(matches) == 1:
                    return matches[0]
                if len(matches) > 1:
                    raise RuntimeError(
                        f"ambiguous duplicate herdr workspaces labeled {self.workspace_label!r}: {matches}"
                    )
            except json.JSONDecodeError:
                pass
        rc2, out2, err2 = self._run(["herdr", "workspace", "create", "--label", self.workspace_label, "--no-focus"])
        if rc2 != 0:
            raise RuntimeError(f"herdr workspace create failed: {err2 or out2}")
        res2 = _unwrap_result(out2)
        ws_id = str((res2.get("workspace") or {}).get("workspace_id") or res2.get("workspace_id") or "")
        if not ws_id:
            raise RuntimeError(f"herdr workspace create did not return workspace_id: {out2!r}")
        return ws_id

    def spawn(self, worker_id: str, agent: str, cwd: Path, task: str | None = None) -> dict[str, str]:
        ws_id = self.ensure_workspace()
        rc, out, err = self._run(
            ["herdr", "tab", "create", "--workspace", ws_id, "--cwd", str(cwd), "--label", worker_id, "--no-focus"]
        )
        if rc != 0:
            raise RuntimeError(f"herdr tab create failed: {err or out}")
        tab_id = ""
        pane_id = ""
        try:
            res = _unwrap_result(out)
            tab_id = str((res.get("tab") or {}).get("tab_id") or res.get("tab_id") or "")
            pane_id = str((res.get("root_pane") or {}).get("pane_id") or (res.get("pane") or {}).get("pane_id") or res.get("pane_id") or "")
        except json.JSONDecodeError:
            pane_id = out.splitlines()[-1].strip()
        if not pane_id:
            raise RuntimeError(f"herdr tab create did not return pane_id: {out!r}")
        rc2, out2, err2 = self._run(["herdr", "agent", "start", worker_id, "--kind", agent, "--pane", pane_id])
        if rc2 != 0:
            raise RuntimeError(f"herdr agent start failed: {err2 or out2}")
        if task:
            self.send(worker_id, task)
        return {"workspace_id": ws_id, "tab_id": tab_id, "pane_id": pane_id}

    def list_live(self) -> dict[str, dict[str, Any]]:
        rc, out, _ = self._run(["herdr", "agent", "list"])
        if rc != 0 or not out:
            return {}
        try:
            res = _unwrap_result(out)
        except json.JSONDecodeError:
            return {}
        items = res.get("agents") if isinstance(res, dict) else []
        live: dict[str, dict[str, Any]] = {}
        if isinstance(items, list):
            for it in items:
                if isinstance(it, dict):
                    key = str(it.get("name") or it.get("pane_id") or "")
                    if key:
                        live[key] = it
        return live

    def peek(self, target: str, *, lines: int = 40) -> str:
        rc, out, err = self._run(["herdr", "agent", "read", target])
        if rc != 0:
            raise RuntimeError(f"herdr agent read failed: {err or out}")
        return "\n".join(out.splitlines()[-max(1, lines) :])

    def send(self, target: str, text: str, *, wait: bool = False, timeout_sec: float = 60.0) -> str:
        cmd = ["herdr", "agent", "prompt", target, text]
        if wait:
            cmd.extend(["--wait", "--timeout", str(int(timeout_sec * 1000))])
        rc, out, err = self._run(cmd, timeout=max(15.0, timeout_sec + 5.0))
        if rc != 0:
            raise RuntimeError(f"herdr agent prompt failed: {err or out}")
        return out

    def send_keys(self, target: str, keys: list[str]) -> None:
        rc, out, err = self._run(["herdr", "agent", "send-keys", target, *keys])
        if rc != 0:
            raise RuntimeError(f"herdr agent send-keys failed: {err or out}")

    def stop(self, record: dict[str, Any]) -> None:
        tab_id = str(record.get("tab_id") or "")
        pane_id = str(record.get("pane_id") or "")
        if tab_id:
            self._run(["herdr", "tab", "close", tab_id])
        elif pane_id:
            self._run(["herdr", "pane", "close", pane_id])


class TmuxBackend:
    """Zero-dependency tmux fallback backend (one window per worker inside oa-swarm session)."""

    name = "tmux"

    def __init__(self, *, session: str = DEFAULT_TMUX_SESSION, run_fn: Callable[..., tuple[int, str, str]] = _run) -> None:
        self.session = session
        self._run = run_fn

    def _ensure_session(self, cwd: Path) -> None:
        rc, _, _ = self._run(["tmux", "has-session", "-t", self.session])
        if rc != 0:
            rc2, out2, err2 = self._run(["tmux", "new-session", "-d", "-s", self.session, "-n", "lobby", "-c", str(cwd)])
            if rc2 != 0:
                raise RuntimeError(f"tmux new-session failed: {err2 or out2}")

    def spawn(self, worker_id: str, agent: str, cwd: Path, task: str | None = None) -> dict[str, str]:
        self._ensure_session(cwd)
        win_name = f"sw-{worker_id}"
        rc, out, err = self._run([
            "tmux", "new-window", "-d", "-P", "-F", "#{window_id}:#{pane_id}",
            "-t", self.session, "-n", win_name, "-c", str(cwd),
        ])
        if rc != 0 or ":" not in out:
            raise RuntimeError(f"tmux new-window failed: {err or out}")
        tab_id, pane_id = out.splitlines()[-1].split(":", 1)
        self._run(["tmux", "send-keys", "-t", pane_id, agent, "Enter"])
        if task:
            time.sleep(0.5)
            self.send(pane_id, task)
        return {"tab_id": tab_id, "pane_id": pane_id}

    def list_live(self) -> dict[str, dict[str, Any]]:
        rc, out, _ = self._run(["tmux", "list-windows", "-t", self.session, "-F", "#{window_id}\t#{window_name}\t#{pane_id}\t#{pane_dead}"])
        if rc != 0 or not out:
            return {}
        live: dict[str, dict[str, Any]] = {}
        for line in out.splitlines():
            parts = line.split("\t")
            if len(parts) < 4:
                continue
            wid, name, pid, dead = parts[:4]
            if name.startswith("sw-"):
                key = name[3:]
                live[key] = {"tab_id": wid, "pane_id": pid, "status": "done" if dead == "1" else "working"}
        return live

    def peek(self, target: str, *, lines: int = 40) -> str:
        rc, out, err = self._run(["tmux", "capture-pane", "-p", "-t", target, "-S", f"-{max(1, lines)}"])
        if rc != 0:
            raise RuntimeError(f"tmux capture-pane failed: {err or out}")
        return out

    def send(self, target: str, text: str, *, wait: bool = False, timeout_sec: float = 60.0) -> str:
        del wait, timeout_sec
        rc, out, err = self._run(["tmux", "send-keys", "-t", target, "-l", text])
        if rc != 0:
            raise RuntimeError(f"tmux send-keys failed: {err or out}")
        self._run(["tmux", "send-keys", "-t", target, "Enter"])
        return "sent"

    def send_keys(self, target: str, keys: list[str]) -> None:
        rc, out, err = self._run(["tmux", "send-keys", "-t", target, *keys])
        if rc != 0:
            raise RuntimeError(f"tmux send-keys failed: {err or out}")

    def stop(self, record: dict[str, Any]) -> None:
        target = str(record.get("tab_id") or record.get("pane_id") or "")
        if target:
            self._run(["tmux", "kill-window", "-t", target])


def pick_backend(choice: str = "auto") -> HerdrBackend | TmuxBackend:
    mode = (choice or "auto").strip().lower()
    if mode == "herdr":
        if not herdr_available() and not ensure_herdr_server():
            raise RuntimeError("herdr server failed to start (run `herdr` or use --backend tmux)")
        return HerdrBackend()
    if mode == "tmux":
        if shutil.which("tmux") is None:
            raise RuntimeError("tmux not found in PATH")
        return TmuxBackend()
    if mode != "auto":
        raise ValueError(f"unknown swarm backend {choice!r}; expected auto, herdr, or tmux")
    if herdr_available():
        return HerdrBackend()
    if shutil.which("tmux") is not None:
        return TmuxBackend()
    raise RuntimeError("neither running herdr server nor tmux is available")
