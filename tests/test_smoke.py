"""Smoke & CLI tests for linux-automation using stdlib unittest and /usr/bin/python3."""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
CLI = SCRIPTS / "cli.py"
WORKER = SCRIPTS / "_atspi_worker.py"
SYSTEM_PYTHON = os.environ.get("LINUX_AUTOMATION_SYSTEM_PYTHON", "/usr/bin/python3")

if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))


def _have(binary: str) -> bool:
    return shutil.which(binary) is not None


def run_cli(*args: str, timeout: float = 30.0) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [SYSTEM_PYTHON, str(CLI), *args],
        capture_output=True,
        text=True,
        timeout=timeout,
    )


class TestSmoke(unittest.TestCase):
    def test_version_fast_path(self):
        r = run_cli("--version")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(r.stdout.strip().startswith("linux-automation "))

    def test_bare_home_view(self):
        r = run_cli()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("bin:", r.stdout)
        self.assertIn("description:", r.stdout)
        self.assertIn("help[", r.stdout)

    def test_cli_help(self):
        r = run_cli("--help")
        self.assertEqual(r.returncode, 0, r.stderr)
        for sub in (
            "daemon", "lease", "record", "doctor", "a11y", "browser",
            "window", "workspace", "monitor", "rule", "screenshot", "ocr",
            "clipboard", "mouse", "keyboard", "wait_for", "notify",
            "launch", "learn",
        ):
            self.assertIn(sub, r.stdout, f"missing subcommand {sub!r}")

    def test_doctor_runs(self):
        r = run_cli("doctor")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("passed", r.stdout)
        self.assertIn("failed", r.stdout)

    def test_doctor_json(self):
        r = run_cli("doctor", "--json")
        self.assertEqual(r.returncode, 0, r.stderr)
        data = json.loads(r.stdout)
        self.assertIsInstance(data, list)
        self.assertGreater(len(data), 0)
        self.assertTrue({"name", "ok", "detail", "fix"} <= set(data[0]))

    def test_unknown_flag_exits_2_on_stdout(self):
        r = run_cli("--json", "doctor", "--unknown-flag-xyz")
        self.assertEqual(r.returncode, 2)
        payload = json.loads(r.stdout)
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["error"]["code"], "usage_error")
        self.assertIn("usage", payload)

    def test_setup_check_and_idempotent_hook_install(self):
        r = run_cli("--json", "setup", "--check")
        self.assertEqual(r.returncode, 0, r.stdout)
        data = json.loads(r.stdout)
        self.assertTrue(data["ok"], data)

        import setup_hooks
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            res1 = setup_hooks.install_hooks(target="all", scope="user", home_dir=root)
            self.assertEqual([x["status"] for x in res1], ["installed", "installed", "installed"])
            res2 = setup_hooks.install_hooks(target="all", scope="user", home_dir=root)
            self.assertEqual([x["status"] for x in res2], ["unchanged", "unchanged", "unchanged"])

    @unittest.skipUnless(Path(SYSTEM_PYTHON).exists(), "system python3 missing")
    def test_worker_ping(self):
        r = subprocess.run(
            [SYSTEM_PYTHON, str(WORKER), "ping"],
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        data = json.loads(r.stdout.strip().splitlines()[-1])
        self.assertTrue(data["ok"], data)

    def test_a11y_check(self):
        r = run_cli("--json", "a11y", "check")
        self.assertEqual(r.returncode, 0, r.stderr)
        data = json.loads(r.stdout)
        self.assertTrue(data["gi_repository_atspi"], data)

    def test_a11y_switch_status(self):
        r = run_cli("--json", "a11y", "switch", "status")
        self.assertEqual(r.returncode, 0, r.stderr)
        data = json.loads(r.stdout)
        self.assertTrue(data["ok"])
        self.assertIsInstance(data["enabled"], bool)

    @unittest.skipUnless(_have("hyprctl") and bool(os.environ.get("HYPRLAND_INSTANCE_SIGNATURE")), "Hyprland not active")
    def test_hyprctl_and_window_active(self):
        r = run_cli("--json", "window", "active")
        if r.returncode == 0:
            data = json.loads(r.stdout)
            self.assertIn("address", data)

    @unittest.skipUnless(_have("wl-copy") and _have("wl-paste") and bool(os.environ.get("WAYLAND_DISPLAY")), "Wayland clipboard unavailable")
    def test_clipboard_roundtrip(self):
        prev = subprocess.run(["wl-paste"], capture_output=True, text=True).stdout
        payload = f"linux-automation-smoke-{os.getpid()}"
        try:
            r = run_cli("clipboard", "copy", "--text", payload)
            self.assertEqual(r.returncode, 0, r.stderr)
            r = run_cli("--json", "clipboard", "paste")
            self.assertEqual(r.returncode, 0, r.stderr)
            data = json.loads(r.stdout)
            self.assertIn(payload, data["text"])
        finally:
            if prev:
                p = subprocess.Popen(["wl-copy"], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                try:
                    p.communicate(input=prev.encode(), timeout=2)
                except subprocess.TimeoutExpired:
                    p.kill()

    @unittest.skipUnless(_have("grim") and bool(os.environ.get("WAYLAND_DISPLAY")), "grim/Wayland unavailable")
    def test_screenshot_autostart_writes_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "shot.png"
            r = run_cli("--autostart", "--json", "screenshot", "fullscreen", "--output", str(out))
            self.assertEqual(r.returncode, 0, r.stderr or r.stdout)
            data = json.loads(r.stdout)
            self.assertTrue(out.exists() and out.stat().st_size > 0)
            self.assertIn("width_px", data)

    def test_lua_bind_extractor_balanced(self):
        import config_learner as cl

        sample = (
            'hl.bind("SUPER + SHIFT + X", '
            'hl.dsp.exec_cmd(\'grim -g "$(slurp)" - | tesseract - stdout | wl-copy\'), '
            '{ description = "OCR region" })\n'
            'o.bind("SUPER + Y", "Toggle Yazi scratchpad", hl.dsp.workspace.toggle_special("yazi"))\n'
            'o.bind_hold("F9", "Start dictation", "hex start", "Stop dictation", "hex stop")\n'
        )
        binds = cl.extract_lua_binds(sample)
        self.assertEqual(len(binds), 3)
        self.assertEqual(binds[0]["keys"], "SUPER + SHIFT + X")
        self.assertEqual(binds[0]["action"].count("("), binds[0]["action"].count(")"))
        self.assertEqual(binds[0]["description"], "OCR region")
        self.assertEqual(binds[1]["keys"], "SUPER + Y")
        self.assertEqual(binds[2]["keys"], "F9")

    def test_hotkey_parser_and_wtype_args(self):
        import input as sys_input

        mods, key = sys_input.parse_hotkey("ctrl+shift+t")
        self.assertEqual(mods, ["ctrl", "shift"])
        self.assertEqual(key, "t")
        self.assertEqual(
            sys_input.combo_to_wtype_args("ctrl+shift+t"),
            ["-M", "ctrl", "-M", "shift", "-k", "t", "-m", "shift", "-m", "ctrl"],
        )
        self.assertEqual(
            sys_input.combo_to_wtype_args("super+enter"),
            ["-M", "logo", "-k", "Return", "-m", "logo"],
        )

    def test_hyprland_address_normalization(self):
        import hyprland

        self.assertEqual(hyprland._normalize_window_selector("address:0x0xabc"), "address:0xabc")
        self.assertEqual(hyprland._normalize_window_selector("0x1234"), "address:0x1234")
        self.assertEqual(hyprland._normalize_window_selector("kitty"), "class:kitty")

    @unittest.skipUnless(shutil.which("agent-browser") is not None, "optional agent-browser not installed")
    def test_optional_browser_bin_resolution(self):
        import browser

        resolved = browser.resolve_agent_browser()
        self.assertIsNotNone(resolved)
        self.assertTrue(Path(resolved).exists())

    def test_rule_cli_offline_persistence(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = {**os.environ, "XDG_RUNTIME_DIR": tmp, "XDG_CONFIG_HOME": tmp}
            r_add = subprocess.run(
                [
                    SYSTEM_PYTHON, str(CLI), "--json",
                    "rule", "add", "--id", "pip_float", "--title", "Picture-in-Picture",
                    "--float", "--size", "640x360", "--center", "--pin",
                ],
                env=env, capture_output=True, text=True, timeout=15,
            )
            self.assertEqual(r_add.returncode, 0, r_add.stderr or r_add.stdout)
            added = json.loads(r_add.stdout)
            self.assertEqual(added["id"], "pip_float")
            self.assertTrue(added["float"])
            self.assertEqual(added["size"], [640, 360])

            r_list = subprocess.run(
                [SYSTEM_PYTHON, str(CLI), "rule", "list"],
                env=env, capture_output=True, text=True, timeout=15,
            )
            self.assertEqual(r_list.returncode, 0, r_list.stderr or r_list.stdout)
            self.assertIn("pip_float", r_list.stdout)

            r_dis = subprocess.run(
                [SYSTEM_PYTHON, str(CLI), "--json", "rule", "disable", "pip_float"],
                env=env, capture_output=True, text=True, timeout=15,
            )
            self.assertEqual(r_dis.returncode, 0, r_dis.stderr or r_dis.stdout)
            self.assertFalse(json.loads(r_dis.stdout)["enabled"])

            r_rm = subprocess.run(
                [SYSTEM_PYTHON, str(CLI), "--json", "rule", "remove", "pip_float"],
                env=env, capture_output=True, text=True, timeout=15,
            )
            self.assertEqual(r_rm.returncode, 0, r_rm.stderr or r_rm.stdout)
            self.assertTrue(json.loads(r_rm.stdout)["removed"])


if __name__ == "__main__":
    unittest.main()
