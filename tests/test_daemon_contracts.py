"""Contract tests for linux-automationd, privacy redaction, coords, leases, and AXI."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import cairo

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import _atspi_worker
import axi_format
import coords
import daemon
import daemon_client
import hyprland
import input as sys_input
import ocr
import privacy


class TestCoordsAndAxi(unittest.TestCase):
    def test_monitor_transforms_and_scale(self):
        landscape = {"x": 0, "y": 0, "width": 1920, "height": 1080, "scale": 1.25, "transform": 0}
        self.assertEqual(coords.monitor_logical_size(landscape), (1536, 864))
        rotated = {"x": 1536, "y": 0, "width": 1920, "height": 1080, "scale": 1.5, "transform": 1}
        self.assertEqual(coords.monitor_logical_size(rotated), (720, 1280))

        px, py = coords.logical_to_physical(100, 200, landscape)
        self.assertEqual((px, py), (125, 250))
        self.assertEqual(coords.physical_to_logical(px, py, landscape), (100, 200))

    def test_axi_toon_and_json_parity(self):
        rows = [
            {"id": 1, "name": "Save", "status": "ok"},
            {"id": 2, "name": "Close, all", "status": "ok"},
        ]
        toon = axi_format.to_toon(rows, root_name="buttons", total_count=5, fields=["id", "name"])
        self.assertIn("count: 2 of 5 total", toon)
        self.assertIn("buttons[2]{id,name}:", toon)
        self.assertIn('"Close, all"', toon)
        empty = axi_format.to_toon([], root_name="windows", empty_message="0 windows mapped")
        self.assertEqual(empty, "windows: 0 windows mapped")


class TestZeroPreserveAndOcr(unittest.TestCase):
    def test_tesseract_tsv_preserves_zero_origin(self):
        tsv = (
            "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext\n"
            "5\t1\t1\t1\t1\t1\t0\t0\t42\t16\t95\tTopLeft\n"
        )
        rows = ocr.parse_tesseract_tsv(tsv)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["x"], 0)
        self.assertEqual(rows[0]["y"], 0)

    def test_mouse_move_zero_origin_executes(self):
        moved: list[tuple[int, int]] = []
        with mock.patch.object(sys_input, "move_pointer", side_effect=lambda x, y: moved.append((x, y))), \
             mock.patch.object(sys_input, "run_ydotool"):
            sys_input.mouse_action("click", 0, 0)
        self.assertEqual(moved, [(0, 0)])


class TestPrivacyRedaction(unittest.TestCase):
    def test_sensitive_layers_and_pycairo_png_redaction(self):
        with tempfile.TemporaryDirectory() as tmp:
            png = Path(tmp) / "shot.png"
            surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, 200, 100)
            ctx = cairo.Context(surf)
            ctx.set_source_rgb(1.0, 1.0, 1.0)
            ctx.paint()
            surf.write_to_png(str(png))

            clients = [{"address": "0x1", "class": "kitty", "title": "~/app/.env - nvim", "at": [10, 10], "size": [40, 20], "workspace": {"id": 1}}]
            layers = {"eDP-1": {"levels": {"2": [{"namespace": "polkit-agent", "x": 120, "y": 40, "w": 60, "h": 40}]}}}
            rects = privacy.sensitive_rects_in_region((0, 0, 200, 100), clients, layers, active_workspaces={1})
            self.assertEqual(len(rects), 2)

            count = privacy.redact_png(png, (0, 0, 200, 100), rects)
            self.assertEqual(count, 2)

            after = cairo.ImageSurface.create_from_png(str(png))
            data = after.get_data()
            stride = after.get_stride()
            # Clean pixel (0, 0) remains white; redacted (15, 15) is dark.
            b0, g0, r0, _a0 = data[0:4]
            self.assertEqual((r0, g0, b0), (255, 255, 255))
            off = 15 * stride + 15 * 4
            b1, g1, r1, _a1 = data[off:off + 4]
            self.assertLess(r1, 40)
            self.assertLess(g1, 40)

    def test_toctou_epoch_mismatch_detected(self):
        ok, reason = privacy.capture_epochs_match(
            {"active_addr": "0x1", "epoch": 3, "sensitive_set": frozenset()},
            {"active_addr": "0x2", "epoch": 4, "sensitive_set": frozenset({"0x2"})},
        )
        self.assertFalse(ok)
        self.assertIsNotNone(reason)

    def test_clipboard_blocks_private_key(self):
        blocked, _reason = privacy.is_clipboard_sensitive("-----BEGIN OPENSSH PRIVATE KEY-----\nabc")
        self.assertTrue(blocked)


class TestWorkspacesAndInputRecovery(unittest.TestCase):
    def test_organize_never_moves_unowned_user_windows(self):
        clients = [
            {"address": "0xuser1", "class": "firefox", "workspace": {"id": 1}},
            {"address": "0xuser2", "class": "kitty", "workspace": {"id": 1}},
            {"address": "0xuser3", "class": "obsidian", "workspace": {"id": 1}},
            {"address": "0xagent1", "class": "code", "workspace": {"id": 1}},
        ]
        rep = hyprland.organize_workspaces(agent_windows={"0xagent1"}, clients=clients, dry_run=True)
        self.assertEqual(rep["skipped_user_windows"], 1)
        self.assertEqual(len(rep["moved"]), 1)
        self.assertEqual(rep["moved"][0]["address"], "0xagent1")
        self.assertEqual(rep["moved"][0]["to"], 2)

    def test_workspace_capacity_exceeded(self):
        clients = []
        for ws in range(1, 11):
            for idx in range(4):
                addr = f"0x{ws:02x}{idx:02x}"
                clients.append({"address": addr, "class": "app", "workspace": {"id": ws}})
        rep = hyprland.organize_workspaces(agent_windows={"0x0103"}, clients=clients, dry_run=True)
        self.assertEqual(rep.get("error_code"), "workspace_capacity_exceeded")

    def test_dispatch_batch_uses_single_socket_payload(self):
        sent: list[str] = []
        with mock.patch.object(hyprland, "_socket_send", side_effect=lambda w, timeout=0.5: sent.append(w) or "ok"):
            out = hyprland.dispatch_batch(["focuswindow address:0x1", "centerwindow"])
        self.assertEqual(out, "ok")
        self.assertEqual(sent, ["[[BATCH]]dispatch focuswindow address:0x1;dispatch centerwindow"])

    def test_release_all_held_on_failure(self):
        calls: list[list[str]] = []

        def fake_ydotool_subproc(cmd, **_kwargs):
            calls.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, "", "")

        # Simulate mid-drag failure after button-down (0x40110) before button-up.
        with mock.patch.object(sys_input, "move_pointer", side_effect=[None, RuntimeError("cursor lost")]), \
             mock.patch.object(sys_input.subprocess, "run", side_effect=fake_ydotool_subproc):
            with self.assertRaises(RuntimeError):
                sys_input.mouse_action("drag", 10, 10, to_x=50, to_y=50)

        self.assertEqual(sys_input.held_state_snapshot(), {"keys": [], "buttons": []})
        self.assertIn(["ydotool", "click", "0x40110"], calls)
        self.assertIn(["ydotool", "click", "0x80110"], calls)

        calls.clear()
        with sys_input._HELD_LOCK:
            sys_input._HELD_YDOTOOL_KEYS.update({29, 42})
        rel = sys_input.release_all_held(runner=fake_ydotool_subproc)
        self.assertEqual(rel["released_keys"], 2)
        self.assertIn(["ydotool", "key", "42:0", "29:0"], calls)


class TestAtspiFingerprintAndDaemon(unittest.IsolatedAsyncioTestCase):
    async def test_supervisor_hang_quarantine_and_respawn(self):
        with tempfile.TemporaryDirectory() as tmp:
            mock_worker = Path(tmp) / "mock_worker.py"
            mock_worker.write_text(
                "import json, sys, time\n"
                "for line in sys.stdin:\n"
                "    req = json.loads(line)\n"
                "    if req['action'] == 'hang':\n"
                "        time.sleep(2.0)\n"
                "    print(json.dumps({'id': req['id'], 'ok': True, 'data': {'pong': True}}), flush=True)\n"
            )
            sup = daemon.AtspiSupervisor(python_bin=sys.executable, worker_path=str(mock_worker))
            try:
                res1 = await sup.call("ping", {}, target_app="GoodApp", target_pid=100, timeout=1.0)
                self.assertTrue(res1["ok"])

                res2 = await sup.call("hang", {}, target_app="SlowApp", target_pid=4242, timeout=0.15)
                self.assertFalse(res2["ok"])
                self.assertEqual(res2["code"], "atspi_quarantined")

                # Subsequent call to SlowApp / pid 4242 immediately returns atspi_quarantined without spawning.
                res3 = await sup.call("ping", {}, target_app="SlowApp", target_pid=4242, timeout=1.0)
                self.assertFalse(res3["ok"])
                self.assertEqual(res3["code"], "atspi_quarantined")

                # GoodApp still recovers after worker respawn.
                res4 = await sup.call("ping", {}, target_app="GoodApp", target_pid=100, timeout=1.0)
                self.assertTrue(res4["ok"])
            finally:
                sup.close()

    async def test_daemon_stale_ref_epoch_and_lease_cursor_revoke(self):
        cur = [100, 100]
        with tempfile.TemporaryDirectory() as tmp:
            sock_path = Path(tmp) / "test.sock"
            d = daemon.AutomationDaemon(sock_path=sock_path, cursor_query=lambda: tuple(cur), start_listener=False)
            await d.start()
            try:
                # Register synthetic ref on active epoch 1
                nodes = [{"name": "Save", "role": "push button", "bounds": [10, 10, 40, 20], "path": [0, 1], "app": "Test", "pid": 99, "name_hash": _atspi_worker.name_hash("Save")}]
                d._register_nodes(nodes, addr="0x123")
                ref = nodes[0]["ref"]

                # Simulate epoch bump on 0x123 and verify stale_ref
                d._bump_epoch("0x123")
                resp = await d.handle_request(None, {"id": "1", "op": "a11y.act", "params": {"ref": ref, "op": "click"}})  # type: ignore[arg-type]
                self.assertFalse(resp["ok"])
                self.assertEqual(resp["error"]["code"], "stale_ref")
                self.assertEqual(resp["error"]["retry"], "reobserve")

                # Verify live Hyprland state mirror + idempotent no-op mutations
                d._hypr_monitors = [{"id": 0, "name": "eDP-1", "width": 1920, "height": 1080, "scale": 1.25, "transform": 0, "activeWorkspace": {"id": 1}}]
                d._hypr_clients = [{"address": "0x123", "class": "kitty", "title": "term", "workspace": {"id": 1}, "monitor": 0, "pid": 10, "stableId": "1", "at": [0, 0], "size": [800, 600], "floating": True, "fullscreen": 1}]
                d._hypr_workspaces = [{"id": 1, "name": "1", "windows": 1, "monitor": "eDP-1"}]
                d._hypr_active_win = d._hypr_clients[0]
                d.active_addr = "0x123"
                d._hypr_dirty = False

                wlist = await d.handle_request(None, {"id": "w1", "op": "windows.list", "params": {}})  # type: ignore[arg-type]
                self.assertTrue(wlist["ok"])
                self.assertEqual(wlist["data"][0]["address"], "0x123")
                self.assertTrue(wlist["data"][0]["focused"])

                noop_float = await d.handle_request(None, {"id": "w2", "op": "window.action", "params": {"action": "float", "window": "0x123"}})  # type: ignore[arg-type]
                self.assertTrue(noop_float["ok"])
                self.assertIn("no-op", noop_float["data"].get("status", ""))

                # Acquire lease over real UNIX socket and trigger >15px cursor movement takeover
                reader, writer = await asyncio.open_unix_connection(str(sock_path))
                try:
                    writer.write((json.dumps({"id": "l1", "op": "lease.acquire", "params": {}}) + "\n").encode())
                    await writer.drain()
                    lresp = json.loads((await reader.readline()).decode())
                    self.assertTrue(lresp["ok"])
                    lease_id = lresp["data"]["lease_id"]

                    # User nudges mouse > 15 px before next physical input
                    cur[0] = 140
                    writer.write((json.dumps({"id": "m1", "op": "input.action", "lease_id": lease_id, "params": {"kind": "mouse", "action": "move", "x": 10, "y": 10}}) + "\n").encode())
                    await writer.drain()
                    msg1 = json.loads((await reader.readline()).decode())
                    msg2 = json.loads((await reader.readline()).decode())
                    events_seen = {m.get("event") for m in (msg1, msg2) if "event" in m}
                    errs = [m for m in (msg1, msg2) if "ok" in m]
                    self.assertIn("lease.revoked", events_seen)
                    self.assertFalse(errs[0]["ok"])
                    self.assertEqual(errs[0]["error"]["code"], "lease_revoked")
                finally:
                    writer.close()
                    await writer.wait_closed()
            finally:
                await d.stop()

    def test_verify_fingerprint_drift_detection(self):
        class _FakeComp:
            def get_extents(self, _coord_type):
                return type("Ext", (), {"x": 50, "y": 50, "width": 30, "height": 20})()

        class _FakeAcc:
            def get_role_name(self):
                return "push button"
            def get_name(self):
                return "Submit"
            def get_component_iface(self):
                return _FakeComp()

        with mock.patch.object(_atspi_worker, "_bounds_of", return_value=[50, 50, 30, 20]):
            ok, _err = _atspi_worker.verify_fingerprint(_FakeAcc(), {
                "role": "push button",
                "name_hash": _atspi_worker.name_hash("Submit"),
                "bounds": [48, 50, 30, 20],
            })
            self.assertTrue(ok)

            ok2, err2 = _atspi_worker.verify_fingerprint(_FakeAcc(), {
                "role": "push button",
                "name_hash": _atspi_worker.name_hash("Submit"),
                "bounds": [10, 50, 30, 20],
            })
            self.assertFalse(ok2)
            self.assertIn("tolerance", err2 or "")

    def test_stopped_daemon_cli_exits_1_and_panic_exits_0(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = {**os.environ, "XDG_RUNTIME_DIR": tmp}
            r1 = subprocess.run(
                [sys.executable, str(SCRIPTS / "cli.py"), "--json", "screenshot", "fullscreen"],
                env=env, capture_output=True, text=True,
            )
            self.assertEqual(r1.returncode, 1)
            self.assertIn("systemctl --user start linux-automation.service", r1.stdout)

            # Panic revoke must stay idempotent exit 0 so `&& passist-ctl cancel` always runs.
            r2 = subprocess.run(
                [sys.executable, str(SCRIPTS / "cli.py"), "--json", "lease", "revoke"],
                env=env, capture_output=True, text=True,
            )
            self.assertEqual(r2.returncode, 0)

    def test_daemon_client_skips_broadcast_events(self):
        import socket as std_socket
        import threading

        with tempfile.TemporaryDirectory() as tmp:
            sock_path = Path(tmp) / "linux-automation.sock"
            srv = std_socket.socket(std_socket.AF_UNIX, std_socket.SOCK_STREAM)
            srv.bind(str(sock_path))
            srv.listen(1)

            def _serve():
                conn, _ = srv.accept()
                with conn:
                    req_line = conn.recv(4096).decode("utf-8").strip()
                    req = json.loads(req_line)
                    conn.sendall((json.dumps({"event": "epoch.changed", "addr": "0x1", "window_epoch": 9}) + "\n").encode())
                    conn.sendall((json.dumps({"id": req["id"], "ok": True, "data": {"pong": 42}}) + "\n").encode())

            t = threading.Thread(target=_serve, daemon=True)
            t.start()
            try:
                with mock.patch.dict(os.environ, {"XDG_RUNTIME_DIR": tmp}):
                    resp = daemon_client.call("health", timeout=2.0)
                self.assertTrue(resp["ok"])
                self.assertEqual(resp["data"]["pong"], 42)
            finally:
                srv.close()
                t.join(timeout=1.0)


class TestReactiveWindowRules(unittest.IsolatedAsyncioTestCase):
    async def test_persistent_openwindow_rules_and_reload(self):
        dispatched: list[list[str]] = []
        with tempfile.TemporaryDirectory() as tmp:
            sock_path = Path(tmp) / "daemon.sock"
            rules_file = Path(tmp) / "window_rules.json"
            d = daemon.AutomationDaemon(
                sock_path=sock_path,
                start_listener=False,
                rules_path=rules_file,
                rule_dispatcher=lambda cmds: (dispatched.append(list(cmds)), "ok")[1],
            )
            await d.start()
            try:
                add_resp = await d.handle_request(None, {  # type: ignore[arg-type]
                    "id": "r1",
                    "op": "rule.add",
                    "params": {
                        "id": "pavu_float",
                        "class_pattern": "pavucontrol",
                        "float": True,
                        "size": "800x500",
                        "center": True,
                        "workspace": "2",
                    },
                })
                self.assertTrue(add_resp["ok"], add_resp)
                self.assertTrue(rules_file.exists())

                # Simulate openwindow from Hyprland .socket2.sock (address omits 0x prefix)
                d._on_hypr_event("openwindow", "55a1b2c3,1,org.pulseaudio.pavucontrol,Volume Control")
                await asyncio.sleep(0.05)

                self.assertEqual(len(dispatched), 1)
                batch = dispatched[0]
                self.assertIn('hl.dsp.window.float({ action = "on", window = "address:0x55a1b2c3" })', batch)
                self.assertIn('hl.dsp.window.resize({ x = 800, y = 500, relative = false, window = "address:0x55a1b2c3" })', batch)
                self.assertIn('hl.dsp.window.center({ window = "address:0x55a1b2c3" })', batch)
                self.assertIn('hl.dsp.window.move({ workspace = "2", follow = false, window = "address:0x55a1b2c3" })', batch)

                # Duplicate openwindow for same address is deduplicated until closewindow
                d._on_hypr_event("openwindow", "55a1b2c3,1,org.pulseaudio.pavucontrol,Volume Control")
                await asyncio.sleep(0.02)
                self.assertEqual(len(dispatched), 1)

                # Closing clears applied-rule cache for that address
                d._on_hypr_event("closewindow", "55a1b2c3")
                self.assertNotIn(("0x55a1b2c3", "pavu_float"), d._applied_rules)

                # Disabled rule does not fire
                set_resp = await d.handle_request(None, {"id": "r2", "op": "rule.set", "params": {"id": "pavu_float", "enabled": False}})  # type: ignore[arg-type]
                self.assertTrue(set_resp["ok"])
                d._on_hypr_event("openwindow", "99a1,1,org.pulseaudio.pavucontrol,Volume Control")
                await asyncio.sleep(0.02)
                self.assertEqual(len(dispatched), 1)
            finally:
                await d.stop()

            # New daemon instance reloads persisted rules from disk
            d2 = daemon.AutomationDaemon(
                sock_path=sock_path,
                start_listener=False,
                rules_path=rules_file,
                rule_dispatcher=lambda cmds: (dispatched.append(list(cmds)), "ok")[1],
            )
            self.assertEqual(len(d2.window_rules), 1)
            self.assertEqual(d2.window_rules[0]["id"], "pavu_float")
            self.assertFalse(d2.window_rules[0]["enabled"])


if __name__ == "__main__":
    unittest.main()
