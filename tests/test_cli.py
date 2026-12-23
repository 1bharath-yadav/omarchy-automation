from __future__ import annotations

import contextlib
import io
import json
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import cli
from axi_format import to_toon


class CliTests(unittest.TestCase):
    @patch.object(cli, "_registry", return_value=[
        {"route": "omarchy hyprland window tile", "group": "hyprland", "hidden": False},
    ])
    def test_home_view_includes_compact_help(self, _registry):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = cli.main([])
        self.assertEqual(code, 0)
        self.assertIn("commands: 1", output.getvalue())
        self.assertIn("group_count: 1", output.getvalue())
        self.assertIn("spotlight:", output.getvalue())
        self.assertIn("mem-recall", output.getvalue())
        self.assertIn("omarchy-automation commands --group hyprland", output.getvalue())

    def test_toon_uses_compact_tabular_rows_and_multiline_blocks(self):
        rendered = to_toon({"commands": [{"route": "omarchy theme", "summary": "Set a theme"}]})
        self.assertEqual(rendered, "commands[1]{route,summary}:\n  omarchy theme,Set a theme")
        ascii_rendered = to_toon({"ascii_map": "+--+\n|  |\n+--+"})
        self.assertIn("ascii_map: |\n  +--+\n  |  |\n  +--+", ascii_rendered)

    @patch.object(cli, "_registry", return_value=[
        {"route": "omarchy hyprland window tile", "summary": "Tile windows", "group": "hyprland", "hidden": False},
        {"route": "omarchy hidden", "summary": "Hidden", "group": "other", "hidden": True},
    ])
    def test_list_defaults_to_visible_commands_and_json(self, _registry):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = cli.main(["commands", "--json", "--group", "hyprland"])
        self.assertEqual(code, 0)
        data = json.loads(output.getvalue())
        self.assertEqual(data["count"], 1)
        self.assertEqual(data["total"], 1)
        self.assertEqual(data["commands"][0]["route"], "omarchy hyprland window tile")

    @patch.object(cli, "_registry", return_value=[{"route": "omarchy hyprland window tile", "group": "hyprland"}])
    @patch.object(cli.subprocess, "call", return_value=0)
    def test_run_executes_validated_route_without_shell(self, call, _registry):
        self.assertEqual(cli.main(["run", "omarchy hyprland window tile", "--", "--all"]), 0)
        call.assert_called_once_with(["omarchy", "hyprland", "window", "tile", "--all"])

    @patch.object(cli, "_registry", return_value=[])
    @patch.object(cli.subprocess, "call")
    def test_run_rejects_unknown_route(self, call, _registry):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = cli.main(["run", "omarchy unknown"])
        self.assertEqual(code, 2)
        self.assertIn("unknown_route", output.getvalue())
        call.assert_not_called()

    def test_invalid_flag_emits_json_when_requested(self):
        output = io.StringIO()
        with (
            patch.object(sys, "argv", ["omarchy-automation", "windows", "--json", "--bogus"]),
            contextlib.redirect_stdout(output),
            self.assertRaises(SystemExit) as ctx,
        ):
            cli.main(["windows", "--json", "--bogus"])
        self.assertEqual(ctx.exception.code, 2)
        err = json.loads(output.getvalue())
        self.assertEqual(err["code"], "usage_error")

    def test_windows_observe_act_safety_rpc_routing(self):
        with patch.object(cli, "rpc_call", return_value={"count": 1, "total": 1, "windows": [{"address": "0x1", "app": "kitty", "title": "zsh", "workspace": "1", "focused": True}]}) as rpc:
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(cli.main(["windows"]), 0)
            rpc.assert_called_once_with("windows")
            self.assertIn("kitty", out.getvalue())

        with patch.object(cli, "rpc_call", return_value={"frame_id": "f1", "count": 1, "total": 1, "cache_hit": False, "elements": [{"id": 1, "kind": "icon", "label": "", "cell": "A1", "neighbor": 'left of "Go"'}], "ascii_map": "+-+\n|1|\n+-+"}) as rpc:
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(cli.main(["observe", "--ascii"]), 0)
            self.assertIn("ascii_map: |", out.getvalue())

        with patch.object(cli, "rpc_call", return_value={"status": "ok", "window": "0x1"}) as rpc:
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(cli.main(["act", "click", "--target", "1"]), 0)
            rpc.assert_called_once_with("act", {"action": "click", "window": None, "frame_id": None, "target": 1}, timeout=60.0)

        with patch.object(cli, "rpc_call", return_value={"status": "ok", "window": "0x1"}) as rpc:
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(cli.main(["act", "click", "94"]), 0)
            rpc.assert_called_once_with("act", {"action": "click", "window": None, "frame_id": None, "target": 94}, timeout=60.0)

        with patch.object(cli, "rpc_call", return_value={"status": "ok", "window": "0x1"}) as rpc:
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(cli.main(["act", "dblclick", "94"]), 0)
            rpc.assert_called_once_with("act", {"action": "dblclick", "window": None, "frame_id": None, "target": 94}, timeout=60.0)

        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(cli.main(["act", "click", "94", "--target", "95"]), 2)
        self.assertIn("not both", out.getvalue())

        with patch.object(cli, "rpc_call", return_value={"status": "cancelled_by_user", "strict_exit": True}):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(cli.main(["act", "click", "--target", "1"]), 1)

        with patch.object(cli, "rpc_call", return_value={"status": "ok", "steps_executed": 2}) as rpc:
            out = io.StringIO()
            with (
                patch.object(sys, "stdin", io.StringIO('{"steps": [{"action": "click", "target": 1}, {"action": "wait", "ms": 50}]}')),
                contextlib.redirect_stdout(out),
            ):
                self.assertEqual(cli.main(["act", "run", "--stdin"]), 0)
            self.assertEqual(rpc.call_args.args[0], "act")
            self.assertEqual(rpc.call_args.args[1]["action"], "run")
            self.assertEqual(len(rpc.call_args.args[1]["steps"]), 2)

        with patch.object(cli, "rpc_call", return_value={"status": "ok", "shape": "arrow"}) as rpc:
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(cli.main(["annotate", "arrow", "--target", "1"]), 0)
            rpc.assert_called_once_with("annotate", {"shape": "arrow", "window": None, "frame_id": None, "target": 1}, timeout=30.0)

        with patch.object(cli, "rpc_call", return_value={"status": "ok", "ops_executed": 1}) as rpc:
            out = io.StringIO()
            with (
                patch.object(sys, "stdin", io.StringIO('{"ops": [{"op": "path", "d": "M 0 0 L 10 10"}]}')),
                contextlib.redirect_stdout(out),
            ):
                self.assertEqual(cli.main(["annotate", "run", "--stdin", "--speed", "normal"]), 0)
            self.assertEqual(rpc.call_args.args[0], "annotate")
            self.assertEqual(rpc.call_args.args[1]["speed"], "normal")
            self.assertEqual(rpc.call_args.kwargs["timeout"], 120.0)

        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(cli.main(["annotate", "paste", "--image", "/nonexistent/missing.png"]), 2)
        self.assertIn("usage_error", out.getvalue())

        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(cli.main(["safety", "rules", "--json"]), 0)
        self.assertIn("patterns", json.loads(out.getvalue()))

        with patch.object(cli, "rpc_call", return_value={"status": "ok", "changed_tiles": 4, "frame_id": "f2", "count": 1, "total": 1, "elements": [{"id": 1, "kind": "clickable_text", "label": "Ok", "cell": "A1", "neighbor": ""}]}) as rpc:
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(cli.main(["act", "paste", "--text", " north ", "--target", "2", "--observe", "--expect-change"]), 0)
            self.assertEqual(rpc.call_args.args[0], "act")
            self.assertEqual(rpc.call_args.args[1]["action"], "paste")
            self.assertEqual(rpc.call_args.args[1]["text"], " north ")
            self.assertTrue(rpc.call_args.args[1]["observe"])
            self.assertTrue(rpc.call_args.args[1]["expect_change"])
            self.assertIn("frame_id: f2", out.getvalue())

        with patch.object(cli, "rpc_call", return_value={"frame_id": "f3", "count": 1, "total": 5, "changed_tiles": 3, "cache_hit": False, "timed_out": False, "steering_note": "use col C", "crop_count": 1, "elements": [{"id": 4, "kind": "clickable_text", "label": "Chart", "cell": "C3", "neighbor": ""}]}) as rpc:
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(cli.main(["observe", "--find", "Chart", "--region", "C2:D4", "--wait-change", "--timeout-ms", "500"]), 0)
            self.assertEqual(rpc.call_args.args[1]["find"], "Chart")
            self.assertEqual(rpc.call_args.args[1]["region"], "C2:D4")
            self.assertTrue(rpc.call_args.args[1]["wait_change"])
            self.assertEqual(rpc.call_args.args[1]["timeout_ms"], 500)
            self.assertIn("timed_out: false", out.getvalue())
            self.assertIn("steering_note: use col C", out.getvalue())

        with patch.object(cli, "rpc_call", return_value={"status": "ok", "window": "0x1"}) as rpc:
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(cli.main(["act", "click", "--target", "2", "--speed", "balanced"]), 0)
            self.assertEqual(rpc.call_args.args[1]["speed"], "balanced")

        with patch.object(cli, "rpc_call", return_value={"steered": True, "interrupted": True, "text": "fix B2", "seq": 1, "ttl_sec": 30.0}) as rpc:
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(cli.main(["daemon", "steer", "--text", "fix B2"]), 0)
            rpc.assert_called_once_with("steer", {"text": "fix B2", "interrupt": True}, timeout=1.5)

        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(cli.main(["safety", "rules", "--json"]), 0)
        self.assertIn("action_speed", json.loads(out.getvalue()))

        from setup_integrations import render_skill_md
        skill = render_skill_md()
        self.assertIn("mem-recall", skill)
        self.assertIn("references/bootstrap-and-memory.md", skill)
        self.assertIn("Super+x", skill)
        self.assertIn("{type|paste}", skill)
        self.assertIn("oa workspace 9", skill)
        self.assertIn("--crop-only", skill)
        self.assertIn("--until-stable", skill)
        self.assertIn("interrupt", skill)
        self.assertIn('"op":"box"', skill)
        self.assertNotIn("omarchy-hud", skill)
        self.assertNotIn("AT-SPI", skill)
        self.assertNotIn("hyprctl", skill)

        with patch("compositor.HyprlandCompositor") as comp_cls:
            comp_inst = comp_cls.return_value
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(cli.main(["workspace", "9", "--json"]), 0)
                self.assertEqual(cli.main(["window", "move", "--workspace", "9", "--window", "0x2", "--json"]), 0)
                self.assertEqual(cli.main(["window", "close", "--window", "0x2", "--json"]), 0)
            comp_inst.switch_workspace.assert_called_once_with("9")
            comp_inst.move_window_workspace.assert_called_once_with("9", address="0x2", follow=False)
            comp_inst.close_window.assert_called_once_with("0x2")

            comp_inst.active_workspace_name.return_value = "3"
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(cli.main(["workspace", "current", "--json"]), 0)
            self.assertEqual(json.loads(out.getvalue()), {"workspace": "3", "status": "ok"})

        with patch.object(cli, "rpc_call", return_value={"interrupted": True, "had_active_run": True}) as rpc:
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(cli.main(["daemon", "interrupt"]), 0)
            rpc.assert_called_once_with("interrupt", timeout=1.0)
            self.assertIn("interrupted: true", out.getvalue())

        with patch.object(cli, "rpc_call", return_value={"frame_id": "f4", "count": 1, "total": 1, "changed_tiles": 0, "cache_hit": True, "timed_out": False, "elements": []}) as rpc:
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(cli.main(["observe", "--until-stable", "--stable-ms", "200", "--blink-tiles", "2"]), 0)
            self.assertTrue(rpc.call_args.args[1]["until_stable"])
            self.assertEqual(rpc.call_args.args[1]["stable_ms"], 200)
            self.assertEqual(rpc.call_args.args[1]["blink_tiles"], 2)

        with patch.object(cli, "rpc_call", return_value={"status": "ok", "window": "0x2", "restored_focus": "0x1"}) as rpc:
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(cli.main(["act", "click", "--target", "3", "--restore-focus"]), 0)
            self.assertTrue(rpc.call_args.args[1]["restore_focus"])

        import tempfile
        with tempfile.TemporaryDirectory() as td:
            out_file = Path(td) / "macro.json"
            sample = [{"event": "act", "app": "foot", "status": "ok", "window": "0x1", "step": {"action": "press", "key": "Return"}}]
            with patch("audit_macro.read_audit_entries", return_value=sample):
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    self.assertEqual(cli.main(["audit", "compile", "--app", "foot", "--out", str(out_file), "--json"]), 0)
                self.assertEqual(json.loads(out.getvalue())["step_count"], 1)
                self.assertEqual(json.loads(out_file.read_text(encoding="utf-8"))["steps"], [{"action": "press", "key": "Return"}])

    def test_version_fast_path_ceiling_above_python_floor(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = cli.main(["--version"])
        self.assertEqual(code, 0)
        self.assertEqual(output.getvalue().strip(), cli.VERSION)

        entry = str(Path(__file__).resolve().parents[1] / "scripts" / "omarchy-automation")
        t0 = time.monotonic()
        subprocess.run([sys.executable, "-c", "print(1)"], check=True, capture_output=True)
        floor = time.monotonic() - t0
        t1 = time.monotonic()
        proc = subprocess.run([sys.executable, entry, "--version"], check=True, capture_output=True, text=True)
        elapsed = time.monotonic() - t1
        self.assertEqual(proc.stdout.strip(), cli.VERSION)
        self.assertLess(elapsed - floor, 0.05)

    def test_observe_visual_fallback_and_act_guard_flags(self):
        with patch.object(
            cli,
            "rpc_call",
            return_value={
                "frame_id": "f9",
                "count": 0,
                "total": 0,
                "changed_tiles": 2,
                "cache_hit": False,
                "elements": [],
                "scale": 1.0,
                "logical_size": [1920, 1080],
                "warning": "2 unlabeled/low_conf icons -> retry with oa observe --som",
                "som_path": "/tmp/f9_som.png",
            },
        ) as rpc:
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(cli.main(["observe", "--som", "--image", "--img-format", "png"]), 0)
            self.assertTrue(rpc.call_args.args[1]["som"])
            self.assertTrue(rpc.call_args.args[1]["image"])
            self.assertEqual(rpc.call_args.args[1]["img_format"], "png")
            self.assertIn("som_path: /tmp/f9_som.png", out.getvalue())
            self.assertIn("scale: 1.0", out.getvalue())

        with patch.object(cli, "rpc_call", return_value={"status": "focus_mismatch", "stage": "readback", "expected": "#3b82f6"}) as rpc:
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(cli.main(["act", "type", "--xy", "380,342", "--text", "#3b82f6", "--guard", "--select", "word", "--submit"]), 0)
            self.assertTrue(rpc.call_args.args[1]["guard"])
            self.assertEqual(rpc.call_args.args[1]["select_mode"], "word")
            self.assertTrue(rpc.call_args.args[1]["submit"])
            self.assertIn("focus_mismatch", out.getvalue())

        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(cli.main(["act", "type", "--xy", "10,10", "--text", "abc", "--guard", "--raw"]), 2)
        self.assertIn("usage_error", out.getvalue())


if __name__ == "__main__":
    unittest.main()
