"""AXI CLI subcommand `oa swarm` for multi-agent worktree + herdr/tmux orchestration."""

from __future__ import annotations

import argparse
import re
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

from hud_hub import publish_hud_event
from oa_config import cfg_int, cfg_str, load_config
from swarm_backend import (
    STALL_THRESHOLD_SEC,
    TERMINAL_STATUSES,
    HerdrBackend,
    SwarmRegistry,
    TmuxBackend,
    ensure_herdr_server,
    herdr_available,
    herdr_socket_path,
    pick_backend,
    set_herdr_agent_view,
    wait_herdr_status_event,
)
from swarm_worktree import create_worktree, remove_worktree

_ID_RE = re.compile(r"[^a-z0-9_-]+")


def _slug_id(raw: str | None) -> str:
    if raw:
        slug = _ID_RE.sub("-", raw.strip().lower()).strip("-")[:24]
        if slug:
            return slug
    return f"w-{uuid.uuid4().hex[:6]}"


def _swarm_cfg() -> dict[str, Any]:
    cfg = load_config()
    return {
        "backend": cfg_str(cfg, "swarm", "backend", "auto", env="OA_SWARM_BACKEND"),
        "default_agent": cfg_str(cfg, "swarm", "default_agent", "omp", env="OA_SWARM_AGENT"),
        "worktree_tool": cfg_str(cfg, "swarm", "worktree_tool", "auto", env="OA_SWARM_WORKTREE"),
        "max_workers": max(1, cfg_int(cfg, "swarm", "max_workers", 3, env="OA_SWARM_MAX_WORKERS")),
    }


def register_swarm_parser(sub: argparse._SubParsersAction, parser_cls: Any) -> None:
    p = sub.add_parser("swarm", help="spawn and steer isolated multi-agent workers (herdr/tmux + worktrees)", allow_abbrev=False)
    p.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="emit JSON instead of TOON")
    sw_sub = p.add_subparsers(dest="swarm_cmd", parser_class=parser_cls)

    sp = sw_sub.add_parser("spawn", help="provision worktree and launch worker agent", allow_abbrev=False)
    sp.add_argument("--agent", help="agent CLI kind (default from [swarm].default_agent: omp)")
    sp.add_argument("--task", help="initial task prompt submitted after launch")
    sp.add_argument("--name", help="worker id slug (default: auto)")
    sp.add_argument("--repo", default=".", help="repository path")
    sp.add_argument("--branch", help="git branch name (default: swarm/<id>)")
    sp.add_argument("--base", default="HEAD", help="base git ref for worktree")
    sp.add_argument("--worktree", choices=["auto", "git", "treehouse", "none"], help="worktree isolation mode")
    sp.add_argument("--backend", choices=["auto", "herdr", "tmux"], help="terminal multiplexer backend")
    sp.add_argument("--json", action="store_true", default=argparse.SUPPRESS)

    ls = sw_sub.add_parser("ls", help="list registered workers reconciled against live panes", allow_abbrev=False)
    ls.add_argument("--backend", choices=["auto", "herdr", "tmux"], help="backend override")
    ls.add_argument("--json", action="store_true", default=argparse.SUPPRESS)

    pk = sw_sub.add_parser("peek", help="read recent output from a worker pane", allow_abbrev=False)
    pk.add_argument("id", help="worker id")
    pk.add_argument("--lines", type=int, default=40)
    pk.add_argument("--json", action="store_true", default=argparse.SUPPRESS)

    sd = sw_sub.add_parser("send", help="submit prompt or follow-up text to a worker", allow_abbrev=False)
    sd.add_argument("id", help="worker id")
    sd.add_argument("--text", required=True)
    sd.add_argument("--wait", action="store_true", help="wait for completion/blocked on herdr")
    sd.add_argument("--timeout", type=float, default=60.0)
    sd.add_argument("--json", action="store_true", default=argparse.SUPPRESS)

    ky = sw_sub.add_parser("keys", help="send raw key names to a worker (e.g. Enter, Escape)", allow_abbrev=False)
    ky.add_argument("id", help="worker id")
    ky.add_argument("keys", nargs="+")
    ky.add_argument("--json", action="store_true", default=argparse.SUPPRESS)

    wt = sw_sub.add_parser("wait", help="zero-token wait until worker reaches blocked/done/idle", allow_abbrev=False)
    wt.add_argument("id", nargs="?", help="worker id (omit to watch all active workers)")
    wt.add_argument("--until", action="append", choices=["idle", "working", "blocked", "done"], help="target status")
    wt.add_argument("--timeout", type=float, default=60.0)
    wt.add_argument("--hud", action="store_true", help="publish status alert to hud.sock when matched")
    wt.add_argument("--json", action="store_true", default=argparse.SUPPRESS)

    st = sw_sub.add_parser("stop", help="close worker pane/tab and remove its worktree", allow_abbrev=False)
    st.add_argument("id", help="worker id")
    st.add_argument("--keep-worktree", action="store_true")
    st.add_argument("--force", action="store_true")
    st.add_argument("--json", action="store_true", default=argparse.SUPPRESS)

    vw = sw_sub.add_parser("view", help="set or clear Herdr agent view grouping (protocol 22)", allow_abbrev=False)
    vw.add_argument("action", choices=["set", "clear"], help="set or clear oa-swarm agent view")
    vw.add_argument("--json", action="store_true", default=argparse.SUPPRESS)

    sv = sw_sub.add_parser("server", help="ensure or inspect persistent Herdr server", allow_abbrev=False)
    sv.add_argument("action", choices=["start", "status"], help="start or check Herdr server")
    sv.add_argument("--json", action="store_true", default=argparse.SUPPRESS)

    lk = sw_sub.add_parser("link", help="emit a lightning communication pulse on the HUD between two agents", allow_abbrev=False)
    lk.add_argument("--from", dest="src", default="parent", help="source node id ('parent' or worker id)")
    lk.add_argument("--to", dest="dst", required=True, help="destination node id ('parent' or worker id)")
    lk.add_argument("--json", action="store_true", default=argparse.SUPPRESS)


def _backend_for_record(record: dict[str, Any]) -> HerdrBackend | TmuxBackend:
    bname = str(record.get("backend") or "auto")
    return pick_backend(bname)


def _target_for_record(record: dict[str, Any], backend: HerdrBackend | TmuxBackend) -> str:
    if isinstance(backend, HerdrBackend):
        return str(record.get("id") or record.get("pane_id") or "")
    return str(record.get("pane_id") or "")


def _publish_swarm_snapshot(workers: dict[str, dict[str, Any]]) -> None:
    payload = [
        {"id": wid, "agent": str(rec.get("agent") or ""), "status": str(rec.get("last_status") or "idle")}
        for wid, rec in sorted(workers.items())
    ]
    publish_hud_event({"t": "swarm", "workers": payload})


def _publish_swarm_link(src: str, dst: str) -> None:
    publish_hud_event({"t": "swarm_link", "from": src, "to": dst})


def handle_swarm(
    args: argparse.Namespace,
    *,
    emit_error_fn: Callable[..., Any],
    emit_result_fn: Callable[..., Any],
) -> int:
    cmd = getattr(args, "swarm_cmd", None)
    if not cmd:
        emit_error_fn("swarm subcommand required (spawn|ls|peek|send|keys|wait|stop)", as_json=args.json, help_cmd="oa swarm --help")
        return 2
    reg = SwarmRegistry()
    scfg = _swarm_cfg()
    try:
        if cmd == "spawn":
            workers = reg.load()
            if len(workers) >= scfg["max_workers"]:
                emit_error_fn(
                    f"max_workers={scfg['max_workers']} reached ({len(workers)} active); stop a worker or raise [swarm].max_workers",
                    as_json=args.json,
                    code="worker_limit",
                )
                return 1
            wid = _slug_id(args.name)
            if wid in workers:
                emit_error_fn(f"worker {wid!r} already exists", as_json=args.json, code="worker_exists")
                return 2
            agent = (args.agent or scfg["default_agent"]).strip().lower()
            backend = pick_backend(args.backend or scfg["backend"])
            wt = create_worktree(
                Path(args.repo),
                wid,
                tool=args.worktree or scfg["worktree_tool"],
                branch=args.branch,
                base=args.base,
            )
            info = backend.spawn(wid, agent, wt.path, task=args.task)
            now = time.time()
            record = {
                "id": wid,
                "agent": agent,
                "backend": backend.name,
                "workspace_id": info.get("workspace_id", ""),
                "tab_id": info["tab_id"],
                "pane_id": info["pane_id"],
                "repo": str(Path(args.repo).resolve()),
                "worktree": str(wt.path),
                "branch": wt.branch,
                "worktree_tool": wt.tool,
                "task": (args.task or "")[:200],
                "last_status": "working" if args.task else "idle",
                "status_since": now,
                "created_at": now,
            }
            reg.put(wid, record)
            _publish_swarm_snapshot(reg.load())
            _publish_swarm_link("parent", wid)
            emit_result_fn(record, root_name="swarm", as_json=args.json, helps=[f"Run `oa swarm peek {wid}` or `oa swarm wait {wid}`."])
            return 0

        if cmd == "link":
            _publish_swarm_link(args.src, args.dst)
            emit_result_fn({"from": args.src, "to": args.dst, "status": "ok"}, root_name="swarm", as_json=args.json)
            return 0

        if cmd == "server":
            if args.action == "start":
                ok = ensure_herdr_server()
                emit_result_fn({"herdr_running": ok, "socket": str(herdr_socket_path())}, root_name="swarm", as_json=args.json)
                return 0 if ok else 1
            emit_result_fn({"herdr_running": herdr_available(), "socket": str(herdr_socket_path())}, root_name="swarm", as_json=args.json)
            return 0

        if cmd == "view":
            if not ensure_herdr_server():
                emit_error_fn("herdr server is not running", as_json=args.json)
                return 1
            resp = set_herdr_agent_view(herdr_socket_path(), args.action)
            emit_result_fn({"action": args.action, "result": resp.get("result")}, root_name="swarm", as_json=args.json)
            return 0

        if cmd == "ls":
            workers = reg.load()
            now = time.time()
            changed = False
            live_by_backend: dict[str, dict[str, dict[str, Any]]] = {}
            rows: list[dict[str, Any]] = []
            for wid, rec in sorted(workers.items()):
                bname = str(rec.get("backend") or "tmux")
                if bname not in live_by_backend:
                    try:
                        live_by_backend[bname] = pick_backend(bname).list_live()
                    except RuntimeError:
                        live_by_backend[bname] = {}
                live_info = live_by_backend[bname].get(wid)
                status = str((live_info or {}).get("agent_status") or (live_info or {}).get("status") or ("running" if live_info else "missing")).lower()
                if status != rec.get("last_status"):
                    rec["last_transition"] = f"{rec.get('last_status', 'unknown')}->{status}"
                    rec["last_status"] = status
                    rec["status_since"] = now
                    changed = True
                age_sec = round(max(0.0, now - float(rec.get("status_since") or rec.get("created_at") or now)), 1)
                rows.append({
                    "id": wid,
                    "agent": rec.get("agent", ""),
                    "backend": bname,
                    "status": status,
                    "age_sec": age_sec,
                    "stalled": status == "working" and age_sec >= STALL_THRESHOLD_SEC,
                    "branch": rec.get("branch", ""),
                    "worktree": rec.get("worktree", ""),
                })
            if changed:
                reg.save(workers)
            _publish_swarm_snapshot(workers)
            emit_result_fn({"count": len(rows), "max_workers": scfg["max_workers"], "workers": rows}, root_name="swarm", as_json=args.json)
            return 0

        workers = reg.load()
        wid = getattr(args, "id", None)
        if cmd == "wait":
            targets = [workers[wid]] if (wid and wid in workers) else (list(workers.values()) if not wid else [])
            if not targets:
                emit_error_fn("no matching active workers", as_json=args.json, help_cmd="oa swarm ls")
                return 2
            until = frozenset(args.until) if args.until else TERMINAL_STATUSES
            herdr_panes = [str(r["pane_id"]) for r in targets if r.get("backend") == "herdr" and r.get("pane_id")]
            hit: dict[str, str] | None = None
            if herdr_panes:
                backend = HerdrBackend()
                hit = wait_herdr_status_event(backend.sock_path, herdr_panes, until=until, timeout=float(args.timeout))
            if hit is not None:
                matched_id = next((str(r["id"]) for r in targets if str(r.get("pane_id")) == hit["pane_id"]), "")
                if matched_id:
                    _publish_swarm_link(matched_id, "parent")
                if args.hud:
                    publish_hud_event({"t": "audit", "op": f"swarm {hit['status']}", "ctx": matched_id or hit["pane_id"]})
            emit_result_fn({"matched": hit is not None, "event": hit, "until": sorted(until)}, root_name="swarm", as_json=args.json)
            return 0

        if not wid or wid not in workers:
            emit_error_fn(f"unknown worker {wid!r}", as_json=args.json, help_cmd="oa swarm ls")
            return 2
        rec = workers[wid]
        backend = _backend_for_record(rec)
        target = _target_for_record(rec, backend)

        if cmd == "peek":
            text = backend.peek(target, lines=args.lines)
            _publish_swarm_link(wid, "parent")
            emit_result_fn({"id": wid, "output": text}, root_name="swarm", as_json=args.json)
            return 0
        if cmd == "send":
            _publish_swarm_link("parent", wid)
            out = backend.send(target, args.text, wait=args.wait, timeout_sec=args.timeout)
            emit_result_fn({"id": wid, "status": "ok", "reply": out}, root_name="swarm", as_json=args.json)
            return 0
        if cmd == "keys":
            backend.send_keys(target, args.keys)
            emit_result_fn({"id": wid, "status": "ok", "keys": args.keys}, root_name="swarm", as_json=args.json)
            return 0
        if cmd == "stop":
            backend.stop(rec)
            wt_res: dict[str, Any] = {"removed": False, "reason": "keep_worktree"}
            if not args.keep_worktree and rec.get("worktree"):
                wt_res = remove_worktree(
                    Path(str(rec.get("repo") or ".")),
                    Path(str(rec["worktree"])),
                    tool=str(rec.get("worktree_tool") or "auto"),
                    force=args.force,
                )
            reg.remove(wid)
            _publish_swarm_snapshot(reg.load())
            emit_result_fn({"id": wid, "status": "stopped", "worktree": wt_res}, root_name="swarm", as_json=args.json)
            return 0
    except (ValueError, RuntimeError) as exc:
        emit_error_fn(str(exc), as_json=args.json)
        return 1
    return 2
