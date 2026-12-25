from __future__ import annotations

import json
import socket
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import swarm_backend
import swarm_cli
import swarm_worktree


def test_swarm_registry_atomic_roundtrip(tmp_path: Path) -> None:
    reg = swarm_backend.SwarmRegistry(tmp_path / "swarm.json")
    reg.put("alpha", {"id": "alpha", "agent": "omp", "backend": "tmux"})
    assert reg.load()["alpha"]["agent"] == "omp"
    removed = reg.remove("alpha")
    assert removed is not None and removed["id"] == "alpha"
    assert reg.load() == {}


def test_herdr_backend_spawn_and_peek() -> None:
    calls: list[list[str]] = []

    def _fake_run(cmd: list[str], timeout: float = 15.0) -> tuple[int, str, str]:
        del timeout
        calls.append(cmd)
        if cmd[:3] == ["herdr", "workspace", "list"]:
            return 0, json.dumps({"result": {"type": "workspace_list", "workspaces": [{"workspace_id": "wH", "label": "oa-swarm"}]}}), ""
        if cmd[:3] == ["herdr", "tab", "create"]:
            return 0, json.dumps({"result": {"tab": {"tab_id": "wH:t2"}, "root_pane": {"pane_id": "wH:p2"}}}), ""
        if cmd[:3] == ["herdr", "agent", "start"]:
            return 0, "ok", ""
        if cmd[:3] == ["herdr", "agent", "prompt"]:
            return 0, "prompted", ""
        if cmd[:3] == ["herdr", "agent", "read"]:
            return 0, "line1\nline2\nline3", ""
        if cmd[:3] == ["herdr", "agent", "list"]:
            return 0, json.dumps({"result": {"type": "agent_list", "agents": [{"name": "fix-bug", "pane_id": "wH:p2", "agent_status": "idle"}]}}), ""
        return 0, "", ""

    be = swarm_backend.HerdrBackend(run_fn=_fake_run)
    info = be.spawn("fix-bug", "omp", Path("/tmp/wt"), task="run tests")
    assert info == {"workspace_id": "wH", "tab_id": "wH:t2", "pane_id": "wH:p2"}
    assert calls[1][:4] == ["herdr", "tab", "create", "--workspace"]
    assert "--no-focus" in calls[1]
    assert calls[2] == ["herdr", "agent", "start", "fix-bug", "--kind", "omp", "--pane", "wH:p2"]
    assert calls[3] == ["herdr", "agent", "prompt", "fix-bug", "run tests"]
    assert be.peek("fix-bug", lines=2) == "line2\nline3"
    assert be.list_live()["fix-bug"]["agent_status"] == "idle"


def test_herdr_available_rejects_stale_socket(tmp_path: Path) -> None:
    stale = tmp_path / "stale.sock"
    stale.write_text("", encoding="utf-8")
    assert swarm_backend.herdr_available(stale) is False


def test_herdr_agent_view_rpc(tmp_path: Path) -> None:
    sock_path = tmp_path / "herdr.sock"
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(str(sock_path))
    srv.listen(1)

    def _serve() -> None:
        conn, _ = srv.accept()
        with conn:
            req = json.loads(conn.recv(4096).decode("utf-8"))
            assert req["method"] == "agent.view.set"
            conn.sendall((json.dumps({"id": req["id"], "result": {"type": "agent_view", "active": True}}) + "\n").encode())

    t = threading.Thread(target=_serve, daemon=True)
    t.start()
    try:
        resp = swarm_backend.set_herdr_agent_view(sock_path, "set")
        assert resp["result"]["active"] is True
    finally:
        srv.close()


def test_tmux_backend_spawn_list_and_send() -> None:
    calls: list[list[str]] = []

    def _fake_run(cmd: list[str], timeout: float = 15.0) -> tuple[int, str, str]:
        del timeout
        calls.append(cmd)
        if cmd[:2] == ["tmux", "has-session"]:
            return 1, "", ""
        if cmd[:2] == ["tmux", "new-window"]:
            return 0, "@1:%5", ""
        if cmd[:2] == ["tmux", "list-windows"]:
            return 0, "@1\tsw-demo\t%5\t0", ""
        return 0, "", ""

    be = swarm_backend.TmuxBackend(run_fn=_fake_run)
    info = be.spawn("demo", "omp", Path("/tmp"))
    assert info == {"tab_id": "@1", "pane_id": "%5"}
    live = be.list_live()
    assert live["demo"]["status"] == "working"
    be.send("%5", "status")
    assert any(c[:4] == ["tmux", "send-keys", "-t", "%5"] and "status" in c for c in calls)


def test_wait_herdr_status_event_stream(tmp_path: Path) -> None:
    sock_path = tmp_path / "herdr.sock"
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(str(sock_path))
    srv.listen(1)

    def _serve() -> None:
        conn, _ = srv.accept()
        with conn:
            req = conn.recv(4096)
            assert b"events.subscribe" in req
            conn.sendall((json.dumps({"id": "oa-swarm-wait", "result": {"type": "subscription_started"}}) + "\n").encode())
            conn.sendall(
                (json.dumps({"event": "pane.agent_status_changed", "data": {"pane_id": "p9", "workspace_id": "w1", "agent_status": "working", "agent": "omp"}}) + "\n").encode()
            )
            conn.sendall(
                (json.dumps({"event": "pane.agent_status_changed", "data": {"pane_id": "p9", "workspace_id": "w1", "agent_status": "blocked", "agent": "omp"}}) + "\n").encode()
            )

    t = threading.Thread(target=_serve, daemon=True)
    t.start()
    try:
        hit = swarm_backend.wait_herdr_status_event(sock_path, ["p9"], until=frozenset({"blocked", "done"}), timeout=3.0)
        assert hit is not None
        assert hit["status"] == "blocked"
        assert hit["pane_id"] == "p9"
    finally:
        srv.close()


def test_swarm_worktree_none_and_git_fallback(tmp_path: Path, monkeypatch) -> None:
    info = swarm_worktree.create_worktree(tmp_path, "w1", tool="none")
    assert info.tool == "none"
    assert swarm_worktree.remove_worktree(tmp_path, info.path, tool="none")["removed"] is False

    seen: list[list[str]] = []

    def _fake_run(cmd: list[str], cwd=None, timeout=30.0):
        del cwd, timeout
        seen.append(cmd)
        if cmd[:3] == ["git", "rev-parse", "--show-toplevel"]:
            return 0, str(tmp_path), ""
        if cmd[:3] == ["git", "worktree", "add"]:
            Path(cmd[5]).mkdir(parents=True, exist_ok=True)
            return 0, "", ""
        return 0, "", ""

    monkeypatch.setattr(swarm_worktree, "_run", _fake_run)
    wt = swarm_worktree.create_worktree(tmp_path, "w2", tool="git", worktrees_root=tmp_path / "wts")
    assert wt.tool == "git"
    assert wt.branch == "swarm/w2"
    assert any(c[:3] == ["git", "worktree", "add"] for c in seen)


def test_swarm_cli_enforces_max_workers(tmp_path: Path, monkeypatch) -> None:
    reg_path = tmp_path / "swarm.json"
    reg = swarm_backend.SwarmRegistry(reg_path)
    reg.put("a", {"id": "a", "agent": "omp", "backend": "tmux"})
    monkeypatch.setattr(swarm_cli, "SwarmRegistry", lambda: reg)
    monkeypatch.setenv("OA_SWARM_MAX_WORKERS", "1")
    errors: list[str] = []
    rc = swarm_cli.handle_swarm(
        SimpleNamespace(swarm_cmd="spawn", name="b", agent="omp", task="hi", repo=".", branch=None, base="HEAD", worktree="none", backend="tmux", json=True),
        emit_error_fn=lambda msg, **_kw: errors.append(msg),
        emit_result_fn=lambda *_a, **_kw: None,
    )
    assert rc == 1
    assert "max_workers=1" in errors[0]
