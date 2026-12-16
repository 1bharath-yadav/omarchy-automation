"""Zero-dependency backend health diagnostics for ``linux-automation``."""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import daemon_client

WORKER = str(Path(__file__).resolve().parent / "_atspi_worker.py")
SYSTEM_PYTHON = os.environ.get("LINUX_AUTOMATION_SYSTEM_PYTHON", "/usr/bin/python3")


def _have(binary: str) -> bool:
    return shutil.which(binary) is not None


def _user_service_active(unit: str) -> bool:
    try:
        r = subprocess.run(["systemctl", "--user", "is-active", unit], capture_output=True, text=True)
        return r.stdout.strip() == "active"
    except Exception:
        return False


def _gsetting_true(schema: str, key: str) -> bool | None:
    try:
        out = subprocess.run(["gsettings", "get", schema, key], capture_output=True, text=True).stdout.strip()
        return out == "true" if out else None
    except Exception:
        return None


def _worker_call(action: str) -> dict:
    try:
        r = subprocess.run([SYSTEM_PYTHON, WORKER, action], capture_output=True, text=True, timeout=10)
        if r.returncode != 0:
            return {"ok": False, "reason": f"worker exit {r.returncode}: {r.stderr.strip()}"}
        return json.loads(r.stdout.strip().splitlines()[-1])
    except Exception as e:
        return {"ok": False, "reason": f"worker unreachable: {e}"}


def _has_flag(path: Path, flag: str) -> bool:
    if not path.is_file():
        return False
    return any(line.strip() == flag for line in path.read_text(errors="ignore").splitlines())


def check() -> list[dict]:
    """Run all workstation backend readiness checks and return structured status items."""
    checks: list[dict] = []

    py_ok = sys.version_info >= (3, 12) and Path(SYSTEM_PYTHON).exists()
    checks.append({
        "name": "system python3 (>= 3.12)",
        "ok": py_ok,
        "detail": f"{sys.version.split()[0]} ({SYSTEM_PYTHON})",
        "fix": "sudo pacman -S python",
    })

    try:
        import cairo  # noqa: F401
        cairo_ok = True
        cairo_detail = getattr(cairo, "version", "present")
    except Exception as e:
        cairo_ok = False
        cairo_detail = str(e)
    checks.append({
        "name": "pycairo (cairo redaction)",
        "ok": cairo_ok,
        "detail": str(cairo_detail),
        "fix": "sudo pacman -S python-cairo",
    })

    ping = _worker_call("ping")
    checks.append({
        "name": "AT-SPI worker (gi.repository.Atspi)",
        "ok": bool(ping.get("ok")),
        "detail": ping.get("import_error") or ping.get("reason") or "ok",
        "fix": "sudo pacman -S python-gobject at-spi2-core",
    })

    a11y_bus = _user_service_active("at-spi-dbus-bus.service")
    checks.append({
        "name": "at-spi bus (at-spi-dbus-bus.service)",
        "ok": a11y_bus,
        "detail": "active" if a11y_bus else "not active",
        "fix": "systemctl --user start at-spi-dbus-bus.service",
    })

    toolkit = _gsetting_true("org.gnome.desktop.interface", "toolkit-accessibility")
    checks.append({
        "name": "toolkit-accessibility gsetting",
        "ok": toolkit is True,
        "detail": str(toolkit).lower() if toolkit is not None else "unreadable",
        "fix": "gsettings set org.gnome.desktop.interface toolkit-accessibility true",
    })

    sw = _worker_call("switch")
    sw_ok = bool(sw.get("ok") and sw.get("enabled"))
    checks.append({
        "name": "session a11y switch (org.a11y.Status.IsEnabled)",
        "ok": sw_ok,
        "detail": "on" if sw_ok else ("off" if sw.get("ok") else str(sw.get("reason"))),
        "fix": "linux-automation a11y switch on",
    })

    qt_env = os.environ.get("QT_ACCESSIBILITY")
    if qt_env != "1":
        try:
            sys_env = subprocess.run(["systemctl", "--user", "show-environment"], capture_output=True, text=True).stdout
            if "QT_ACCESSIBILITY=1" in sys_env.splitlines():
                qt_env = "1 (systemd --user)"
        except Exception:
            pass
    qt_a11y = bool(qt_env and qt_env.startswith("1"))
    checks.append({
        "name": "QT_ACCESSIBILITY=1",
        "ok": qt_a11y,
        "detail": qt_env or "unset",
        "fix": "set QT_ACCESSIBILITY=1 in ~/.config/hypr/environment.lua",
    })

    chrome_flags = Path.home() / ".config/chrome-flags.conf"
    chrome_a11y = _has_flag(chrome_flags, "--force-renderer-accessibility")
    checks.append({
        "name": "chrome --force-renderer-accessibility",
        "ok": chrome_a11y,
        "detail": str(chrome_flags) if chrome_a11y else "flag absent",
        "fix": "add --force-renderer-accessibility to ~/.config/chrome-flags.conf",
    })

    health = daemon_client.daemon_alive(timeout=0.4)
    svc_active = _user_service_active("linux-automation.service")
    checks.append({
        "name": "linux-automationd (socket & unit)",
        "ok": health is not None or svc_active,
        "detail": (f"pid={health.get('pid')} epoch={health.get('active_epoch')}" if health else "stopped"),
        "fix": "systemctl --user enable --now linux-automation.service",
    })

    for tool, pkg in [("wtype", "wtype"), ("ydotool", "ydotool"), ("ydotoold", "ydotool")]:
        have = _have(tool)
        checks.append({
            "name": f"{tool} (input)",
            "ok": have,
            "detail": "present" if have else "missing",
            "fix": f"sudo pacman -S {pkg}",
        })

    yd_socket = Path(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}") / ".ydotool_socket"
    yd_running = subprocess.run(["pgrep", "-x", "ydotoold"], capture_output=True).returncode == 0
    checks.append({
        "name": "ydotoold daemon & socket",
        "ok": yd_socket.exists() and yd_running,
        "detail": f"socket={yd_socket.exists()} pid={yd_running}",
        "fix": "start ydotoold --socket-path=$XDG_RUNTIME_DIR/.ydotool_socket --socket-perm=0600",
    })

    for tool, pkg in [
        ("hyprctl", "hyprland"),
        ("grim", "grim"),
        ("slurp", "slurp"),
        ("tesseract", "tesseract"),
        ("wl-copy", "wl-clipboard"),
        ("wl-paste", "wl-clipboard"),
        ("cliphist", "cliphist"),
        ("jq", "jq"),
        ("notify-send", "libnotify"),
    ]:
        have = _have(tool)
        checks.append({
            "name": tool,
            "ok": have,
            "detail": "present" if have else "missing",
            "fix": f"sudo pacman -S {pkg}",
        })

    rec_ok = _have("omarchy") and (_have("gpu-screen-recorder") or _have("wf-recorder"))
    rec_backends = [b for b in ("gpu-screen-recorder", "wf-recorder") if _have(b)]
    checks.append({
        "name": "screen recording (omarchy / gsr / wf-recorder)",
        "ok": rec_ok,
        "detail": ", ".join(rec_backends) if rec_backends else "no recorder binary",
        "fix": "install gpu-screen-recorder or wf-recorder",
    })

    return checks


def summary_report(results: list[dict]) -> dict:
    passed = sum(1 for r in results if r.get("ok"))
    failed = len(results) - passed
    return {"passed": passed, "failed": failed, "total": len(results), "checks": results}
