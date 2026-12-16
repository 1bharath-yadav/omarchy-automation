"""Privacy-masked grim capture with runtime frame pruning and external recording controls."""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import time
from typing import Any, Optional

from _console import console
import coords
import hyprland
import privacy

MAX_FRAMES = 20
MAX_TOTAL_BYTES = 64 * 1024 * 1024
FRAME_TTL_SECONDS = 120.0


def frames_dir() -> Path:
    """Return ``$XDG_RUNTIME_DIR/linux-automation/frames`` with strict ``0700`` permissions."""
    xdg_runtime = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    if not Path(xdg_runtime).exists():
        xdg_runtime = f"/tmp/linux-automation-{os.getuid()}"
    root = Path(xdg_runtime) / "linux-automation"
    frames = root / "frames"
    root.mkdir(parents=True, exist_ok=True)
    frames.mkdir(parents=True, exist_ok=True)
    os.chmod(root, 0o700)
    os.chmod(frames, 0o700)
    return frames


def prune_frames(target_dir: Optional[Path] = None) -> None:
    """Prune stale frames older than TTL, above count cap, or exceeding byte cap."""
    d = target_dir or frames_dir()
    if not d.is_dir():
        return
    now = time.time()
    files = sorted((p for p in d.iterdir() if p.is_file()), key=lambda p: p.stat().st_mtime)
    kept: list[tuple[Path, int]] = []
    for p in files:
        st = p.stat()
        if (now - st.st_mtime) > FRAME_TTL_SECONDS:
            p.unlink(missing_ok=True)
            continue
        kept.append((p, st.st_size))

    while len(kept) > MAX_FRAMES or sum(sz for _, sz in kept) > MAX_TOTAL_BYTES:
        old_path, _sz = kept.pop(0)
        old_path.unlink(missing_ok=True)


def _epoch_snapshot(clients: list[dict] | None, win: dict | None, window_epochs: dict[str, int] | None) -> dict:
    active_addr = hyprland.normalize_address((win or {}).get("address"))
    sensitive_set = frozenset(
        hyprland.normalize_address(c.get("address"))
        for c in (clients or [])
        if privacy.is_client_sensitive(c)
    )
    epoch = (window_epochs or {}).get(active_addr, 0) if window_epochs is not None else len(clients or [])
    return {"active_addr": active_addr, "sensitive_set": sensitive_set, "epoch": epoch}


def _resolve_capture_target(
    mode: str,
    window: str | None = None,
    region: str | None = None,
) -> tuple[list[str], tuple[int, int, int, int], dict]:
    monitors = hyprland.get_json("monitors") or []
    clients = hyprland.get_json("clients") or []

    if mode == "fullscreen":
        if monitors:
            xs = [coords.monitor_logical_rect(m)[0] for m in monitors if not m.get("disabled")]
            ys = [coords.monitor_logical_rect(m)[1] for m in monitors if not m.get("disabled")]
            x2 = [coords.monitor_logical_rect(m)[0] + coords.monitor_logical_rect(m)[2] for m in monitors if not m.get("disabled")]
            y2 = [coords.monitor_logical_rect(m)[1] + coords.monitor_logical_rect(m)[3] for m in monitors if not m.get("disabled")]
            rect = (min(xs), min(ys), max(x2) - min(xs), max(y2) - min(ys)) if xs else (0, 0, 1920, 1080)
        else:
            rect = (0, 0, 1920, 1080)
        return ["grim"], rect, {"monitors": monitors, "clients": clients, "win": hyprland.get_json("activewindow")}

    if mode == "monitor":
        active_ws = hyprland.get_json("activeworkspace") or {}
        mon_name = active_ws.get("monitor", "")
        mon = next((m for m in monitors if m.get("name") == mon_name), monitors[0] if monitors else None)
        rect = coords.monitor_logical_rect(mon) if mon else (0, 0, 1920, 1080)
        cmd = ["grim", "-o", mon_name] if mon_name else ["grim"]
        return cmd, rect, {"monitors": monitors, "clients": clients, "win": hyprland.get_json("activewindow"), "monitor": mon}

    if mode == "region":
        geom = (region or "").strip()
        if not geom:
            sel = subprocess.run(["slurp"], capture_output=True, text=True)
            geom = sel.stdout.strip()
            if sel.returncode != 0 or not geom:
                raise RuntimeError("region selection cancelled")
        # geom format: "x,y wxh"
        pos_part, size_part = geom.split()
        gx, gy = (int(v) for v in pos_part.split(","))
        gw, gh = (int(v) for v in size_part.split("x"))
        return ["grim", "-g", geom], (gx, gy, gw, gh), {"monitors": monitors, "clients": clients, "win": hyprland.get_json("activewindow")}

    if mode == "active":
        win = hyprland.resolve_window(window, clients=clients)
        if not win:
            raise RuntimeError("no matching window for active capture")
        if privacy.is_client_sensitive(win):
            raise PermissionError(f"window is privacy-blocked: {win.get('class') or win.get('title')}")
        bounds = coords.client_logical_bounds(win, monitors) or [0, 0, 1920, 1080]
        rect = (bounds[0], bounds[1], bounds[2], bounds[3])
        stable_id = win.get("stableId")
        if stable_id:
            return ["grim", "-T", str(stable_id)], rect, {"monitors": monitors, "clients": clients, "win": win, "toplevel": True}
        geom = f"{rect[0]},{rect[1]} {rect[2]}x{rect[3]}"
        return ["grim", "-g", geom], rect, {"monitors": monitors, "clients": clients, "win": win}

    raise ValueError(f"unknown screenshot mode: {mode}")


def capture_frame(
    mode: str = "fullscreen",
    output: str | None = None,
    delay: float = 0.0,
    window: str | None = None,
    region: str | None = None,
    window_epochs: dict[str, int] | None = None,
) -> dict[str, Any]:
    """
    Capture a PNG frame using ``grim``, verify pre/post window epochs (TOCTOU),
    and mask overlapping sensitive windows/layers with ``pycairo``.
    """
    if delay > 0:
        time.sleep(delay)

    prune_frames()
    cmd_base, rect, ctx = _resolve_capture_target(mode, window=window, region=region)
    if output:
        out_path = Path(output)
        out_path.parent.mkdir(parents=True, exist_ok=True)
    else:
        out_path = frames_dir() / f"frame_{int(time.time() * 1000)}_{os.getpid()}.png"

    clients_pre = ctx["clients"]
    monitors = ctx["monitors"]
    pre_snap = _epoch_snapshot(clients_pre, ctx.get("win"), window_epochs)
    layers_pre = hyprland.get_json("layers") or {}

    res = subprocess.run([*cmd_base, str(out_path)], capture_output=True, text=True)
    if (res.returncode != 0 or not out_path.exists() or out_path.stat().st_size == 0) and ctx.get("toplevel"):
        geom = f"{rect[0]},{rect[1]} {rect[2]}x{rect[3]}"
        res = subprocess.run(["grim", "-g", geom, str(out_path)], capture_output=True, text=True)
    if res.returncode != 0 or not out_path.exists():
        raise RuntimeError(f"grim failed: {(res.stderr or res.stdout).strip()}")
    os.chmod(out_path, 0o600)

    clients_post = hyprland.get_json("clients") or []
    win_post = hyprland.resolve_window(window, clients=clients_post) if mode == "active" else hyprland.get_json("activewindow")
    post_snap = _epoch_snapshot(clients_post, win_post, window_epochs)
    layers_post = hyprland.get_json("layers") or {}

    epoch_ok, drift_reason = privacy.capture_epochs_match(pre_snap, post_snap)
    if not epoch_ok and win_post and privacy.is_client_sensitive(win_post):
        out_path.unlink(missing_ok=True)
        return {
            "ok": False,
            "code": "privacy_blocked",
            "reason": f"TOCTOU abort: {drift_reason}",
            "path": "",
        }

    # Combine pre and post visible sensitive surfaces for redaction so no brief transition leaks pixels.
    ws_ids = {m.get("activeWorkspace", {}).get("id") for m in monitors if isinstance(m.get("activeWorkspace"), dict)}
    redact_rects = privacy.sensitive_rects_in_region(
        rect, clients_pre + clients_post, layers_post or layers_pre,
        active_workspaces=ws_ids if ws_ids else None,
        monitors=monitors,
    )
    redacted_count = privacy.redact_png(out_path, rect, redact_rects)

    import cairo
    surf = cairo.ImageSurface.create_from_png(str(out_path))
    img_w, img_h = surf.get_width(), surf.get_height()

    return {
        "ok": True,
        "path": str(out_path),
        "mode": mode,
        "logical_bounds": list(rect),
        "width_px": img_w,
        "height_px": img_h,
        "redacted_count": redacted_count,
        "epoch_stable": epoch_ok,
        "epoch": pre_snap["epoch"],
    }


def capture(
    mode: str = "fullscreen",
    output: str | None = None,
    delay: float = 0.0,
    window: str | None = None,
) -> str:
    """Backward-compatible wrapper returning saved PNG path (or empty string on abort)."""
    try:
        res = capture_frame(mode=mode, output=output, delay=delay, window=window)
        if not res.get("ok"):
            console.print(f"capture blocked: {res.get('reason')}")
            return ""
        return str(res["path"])
    except Exception as e:
        console.print(f"capture failed: {e}")
        return ""


def start_recording(region: str | None = None, output: str | None = None) -> dict[str, Any]:
    """Start external recording via ``omarchy screenrecord`` or ``wf-recorder``."""
    if region:
        if shutil.which("wf-recorder"):
            out_dir = Path(os.environ.get("OMARCHY_SCREENRECORD_DIR") or (Path.home() / "Videos/Screencasts"))
            out_dir.mkdir(parents=True, exist_ok=True)
            out_file = Path(output) if output else out_dir / f"recording_{time.strftime('%Y-%m-%d_%H-%M-%S')}.mp4"
            proc = subprocess.Popen(
                ["wf-recorder", "-g", region, "-f", str(out_file)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return {"ok": True, "backend": "wf-recorder", "pid": proc.pid, "path": str(out_file), "region": region}
        return {"ok": False, "code": "unsupported", "reason": "wf-recorder not installed for headless --region recording; omit --region for omarchy screenrecord --fullscreen"}

    res = subprocess.run(["omarchy", "screenrecord", "--fullscreen"], capture_output=True, text=True)
    if res.returncode != 0:
        return {"ok": False, "code": "record_error", "reason": (res.stderr or res.stdout).strip()}
    return {"ok": True, "backend": "omarchy-screenrecord", "detail": res.stdout.strip() or "started"}


def stop_recording() -> dict[str, Any]:
    """Stop active Omarchy or wf-recorder screen recording."""
    res = subprocess.run(["omarchy", "screenrecord", "--stop-recording"], capture_output=True, text=True)
    if res.returncode == 0:
        return {"ok": True, "backend": "omarchy-screenrecord", "detail": res.stdout.strip() or "stopped"}
    wf = subprocess.run(["pkill", "-INT", "wf-recorder"], capture_output=True, text=True)
    if wf.returncode == 0:
        return {"ok": True, "backend": "wf-recorder", "detail": "stopped"}
    return {"ok": True, "detail": "no active screen recording (no-op)"}


def recording_status() -> dict[str, Any]:
    """Query active Omarchy screen recording status."""
    res = subprocess.run(["omarchy", "screenrecord", "--status"], capture_output=True, text=True)
    active = res.returncode == 0 and bool(res.stdout.strip())
    return {"ok": True, "recording": active, "detail": res.stdout.strip() or "idle"}
