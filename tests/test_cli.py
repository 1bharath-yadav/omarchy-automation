from __future__ import annotations

import contextlib
import io
import json
import unittest
from unittest.mock import patch

import sys
from pathlib import Path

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
        self.assertIn("omarchy-automation commands --group hyprland", output.getvalue())

    def test_toon_uses_compact_tabular_rows(self):
        rendered = to_toon({"commands": [{"route": "omarchy theme", "summary": "Set a theme"}]})
        self.assertEqual(rendered, "commands[1]{route,summary}:\n  omarchy theme,Set a theme")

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

    def test_version_fast_path_stays_bare(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = cli.main(["--version"])
        self.assertEqual(code, 0)
        self.assertEqual(output.getvalue().strip(), cli.VERSION)


if __name__ == "__main__":
    unittest.main()
