"""Unix socket server, CLI client, and interrupt helper for oa-voice."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import signal
import socket
from collections.abc import Callable
from pathlib import Path
from typing import Any

from voice_sessions import list_session_logs, search_session_logs


async def dispatch_command(bridge: Any, cmd: str, *, arg: str = "") -> dict[str, Any]:
    """Dispatch one voice.sock JSON command to a VoiceBridge instance."""
    c = cmd.strip().lower()
    if c == "status":
        return bridge.status()
    if c == "sessions":
        return {"ok": True, "sessions": list_session_logs()}
    if c == "search":
        return {"ok": True, "hits": search_session_logs(arg)}
    if c == "sessions_panel":
        return await bridge.open_sessions_panel(query=arg)
    async_cmds = {
        "start": bridge.cmd_start,
        "stop": bridge.cmd_stop,
        "toggle": bridge.cmd_toggle,
        "interrupt": bridge.cmd_interrupt,
        "new": bridge.cmd_new_session,
    }
    if c in async_cmds:
        return await async_cmds[c]()
    if c == "switch":
        return await bridge.cmd_switch_backend(arg)
    if c == "resume":
        return await bridge.cmd_resume_session(arg)
    return {"ok": False, "error": f"unknown command: {cmd!r}"}


def voice_socket_path() -> Path:
    runtime = os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    return Path(runtime) / "oa" / "voice.sock"


def notify_voice_interrupt(*, sock_path: Path | None = None, timeout: float = 0.05) -> bool:
    """Fire-and-forget interrupt sent by AbortWatcher on Esc x2; never raises."""
    target = sock_path or voice_socket_path()
    if not target.exists():
        return False
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as cli:
            cli.settimeout(timeout)
            cli.connect(str(target))
            cli.sendall(b'{"cmd":"interrupt"}\n')
        return True
    except OSError:
        return False


async def serve_async(sock_path: Path, bridge_factory: Callable[[], Any]) -> None:
    sock_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    sock_path.unlink(missing_ok=True)
    bridge = bridge_factory()
    stop_event = asyncio.Event()

    async def _client(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            raw = await asyncio.wait_for(reader.readline(), timeout=5.0)
            if not raw:
                return
            req = json.loads(raw.decode("utf-8"))
            resp = await dispatch_command(bridge, str(req.get("cmd") or ""), arg=str(req.get("arg") or ""))
            writer.write((json.dumps(resp, separators=(",", ":")) + "\n").encode("utf-8"))
            await writer.drain()
        except (OSError, TimeoutError, json.JSONDecodeError, ValueError) as exc:
            try:
                writer.write((json.dumps({"ok": False, "error": str(exc)}) + "\n").encode("utf-8"))
                await writer.drain()
            except OSError:
                pass
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except OSError:
                pass

    server = await asyncio.start_unix_server(_client, path=str(sock_path))
    os.chmod(sock_path, 0o600)
    prewarm_task: asyncio.Task[Any] | None = None
    if hasattr(bridge, "prewarm_configured_agents"):
        prewarm_task = asyncio.create_task(bridge.prewarm_configured_agents())
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop_event.set)
    try:
        await stop_event.wait()
    finally:
        if prewarm_task is not None and not prewarm_task.done():
            prewarm_task.cancel()
        server.close()
        await server.wait_closed()
        await bridge.shutdown()
        sock_path.unlink(missing_ok=True)


def send_cli_cmd(cmd: str, sock_path: Path, *, arg: str = "") -> int:
    if not sock_path.exists():
        print(json.dumps({"ok": False, "error": f"voice socket missing: {sock_path}"}))
        return 1
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as cli:
        cli.settimeout(25.0)
        cli.connect(str(sock_path))
        payload: dict[str, str] = {"cmd": cmd}
        if arg:
            payload["arg"] = arg
        cli.sendall((json.dumps(payload) + "\n").encode("utf-8"))
        resp = cli.makefile("r", encoding="utf-8").readline().strip()
        print(resp)
        return 0 if '"ok":true' in resp or '"ok": true' in resp else 1


def cli_main(bridge_factory: Callable[[], Any], argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="voice_bridge")
    parser.add_argument(
        "action",
        choices=("serve", "start", "stop", "toggle", "interrupt", "status", "new", "sessions", "sessions_panel", "switch", "resume", "search"),
    )
    parser.add_argument("arg", nargs="?", default="")
    parser.add_argument("--socket", type=Path, default=voice_socket_path())
    args = parser.parse_args(argv)
    if args.action == "serve":
        asyncio.run(serve_async(args.socket, bridge_factory))
        return 0
    return send_cli_cmd(args.action, args.socket, arg=args.arg)
