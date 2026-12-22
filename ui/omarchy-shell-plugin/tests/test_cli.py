from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import subprocess
import sys
import time
from importlib.machinery import SourceFileLoader
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CLI_BIN = ROOT / "cli" / "omarchy-hud"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from cli.version import VERSION  # noqa: E402


def _load_cli_module():
    spec = importlib.util.spec_from_loader(
        "omarchy_hud_cli", SourceFileLoader("omarchy_hud_cli", str(CLI_BIN))
    )
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


cli = _load_cli_module()


def _ok(stdout: str = "ok") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess([], 0, stdout=stdout, stderr="")


def test_version_fast_path_and_home_view():
    for flag in ("-v", "-V", "--version"):
        p = subprocess.run([sys.executable, str(CLI_BIN), flag], check=True, capture_output=True, text=True)
        assert p.stdout.strip() == VERSION

    t0 = time.monotonic()
    subprocess.run([sys.executable, "-c", "print(1)"], check=True, capture_output=True)
    floor = time.monotonic() - t0
    t1 = time.monotonic()
    subprocess.run([sys.executable, str(CLI_BIN), "--version"], check=True, capture_output=True, text=True)
    elapsed = time.monotonic() - t1
    assert elapsed - floor < 0.05

    status_json = json.dumps({
        "activeMode": "status",
        "bannerState": "acting",
        "bannerText": "Onboarding",
        "bannerSource": "uc24",
        "bannerSteps": [{"status": "active", "label": "Step 1"}],
        "tasks": [{"id": "api", "source": "api", "title": "Rate limit", "state": "working"}],
    })
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = cli.main([], runner=lambda _argv: _ok(status_json))
    assert rc == 0
    out = buf.getvalue()
    assert "active_mode: status" in out
    assert "banner_source: uc24" in out
    assert "tasks[1]{id,source,title,state}:" in out


def test_unknown_flag_fails_loud_and_status_checklist_mutations():
    p = subprocess.run([sys.executable, str(CLI_BIN), "status", "--bogus"], capture_output=True, text=True)
    assert p.returncode == 2
    assert "error:" in p.stdout

    calls: list[list[str]] = []

    def fake_runner(argv: list[str]) -> subprocess.CompletedProcess[str]:
        calls.append(argv)
        return _ok("ok")

    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = cli.main(
            ["status", "--title", "Pressing Search", "--step", "3", "--total", "5"],
            runner=fake_runner,
        )
    assert rc == 0
    assert calls[0][:3] == ["omarchy-shell", "hud", "banner"]
    payload = json.loads(calls[0][3])
    assert payload["title"] == "Pressing Search"
    assert payload["step"] == 3 and payload["total"] == 5

    calls.clear()
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = cli.main(
            [
                "checklist",
                "--title",
                "Preflight",
                "--source",
                "uc18",
                "--step-item",
                "done:GPU ready",
                "--step-item",
                "pending:Display",
                "--cta-label",
                "Open",
            ],
            runner=fake_runner,
        )
    assert rc == 0
    ck = json.loads(calls[0][3])
    assert ck["source"] == "uc18"
    assert ck["steps"] == [
        {"status": "done", "label": "GPU ready"},
        {"status": "pending", "label": "Display"},
    ]
    assert ck["ctaLabel"] == "Open"


def test_blocking_confirm_and_select_and_task_idempotency(tmp_path: Path):
    res_file = tmp_path / "prompt_p1.json"
    res_file.write_text(json.dumps({"id": "p1", "decision": "allow"}), encoding="utf-8")
    buf = io.StringIO()
    reply_p1 = json.dumps({"ok": True, "id": "p1", "resultFile": str(res_file)})
    with contextlib.redirect_stdout(buf):
        rc = cli.main(["confirm", "--title", "Send email?", "--json"], runner=lambda _a: _ok(reply_p1))
    assert rc == 0
    assert json.loads(buf.getvalue())["decision"] == "allow"

    sel_file = tmp_path / "prompt_s1.json"
    sel_file.write_text(
        json.dumps({"id": "s1", "decision": "select", "index": 1, "optionId": "pdf", "label": "Export PDF"}),
        encoding="utf-8",
    )
    buf = io.StringIO()
    reply_s1 = json.dumps({"ok": True, "id": "s1", "resultFile": str(sel_file)})
    with contextlib.redirect_stdout(buf):
        rc = cli.main(
            [
                "select",
                "--title",
                "Which Export?",
                "--option",
                "top:Top Bar",
                "--option",
                "pdf:Export PDF:Sidebar",
                "--json",
            ],
            runner=lambda _a: _ok(reply_s1),
        )
    assert rc == 0
    out = json.loads(buf.getvalue())
    assert out["option_id"] == "pdf" and out["index"] == 1

    cancel_file = tmp_path / "prompt_s2.json"
    cancel_file.write_text(json.dumps({"id": "s2", "decision": "cancel"}), encoding="utf-8")
    buf = io.StringIO()
    reply_s2 = json.dumps({"ok": True, "id": "s2", "resultFile": str(cancel_file)})
    with contextlib.redirect_stdout(buf):
        rc = cli.main(["select", "--title", "Pick", "--option", "a:A"], runner=lambda _a: _ok(reply_s2))
    assert rc == 1

    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        assert cli.main(["task", "done", "--id", "api"], runner=lambda _a: _ok("ok")) == 0
        assert cli.main(["clear"], runner=lambda _a: _ok("ok")) == 0
    assert "done (ok)" in buf.getvalue()
