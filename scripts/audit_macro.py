"""Read audit.jsonl logs and compile verified `act` traces into replayable `act run` macros."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from steering import default_audit_path


def read_audit_entries(path: Path | None = None, *, limit: int = 200) -> list[dict[str, Any]]:
    target = Path(path).expanduser() if path is not None else default_audit_path()
    files = [target.with_name(f"{target.name}.1"), target]
    entries: list[dict[str, Any]] = []
    for fpath in files:
        if not fpath.is_file():
            continue
        for line in fpath.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(obj, dict):
                entries.append(obj)
    return entries[-max(1, int(limit)) :]


def build_audit_step(
    *,
    action: str,
    params: dict[str, Any],
    target_xy: tuple[int, int] | None,
    from_xy: tuple[int, int] | None,
    to_xy: tuple[int, int] | None,
    key_val: str,
    speed: str,
) -> dict[str, Any] | None:
    """Build a compact replayable `act run` step dict for a verified action."""
    if action == "wait":
        return None
    step: dict[str, Any] = {"action": action}
    if target_xy is not None:
        step["xy"] = [target_xy[0], target_xy[1]]
    if from_xy is not None and to_xy is not None:
        step["from"] = f"xy:{from_xy[0]},{from_xy[1]}"
        step["to"] = f"xy:{to_xy[0]},{to_xy[1]}"
    if params.get("cell"):
        step["cell"] = params["cell"]
    if action in ("type", "paste") and params.get("text") is not None:
        step["text"] = params["text"]
    if action == "press" and key_val:
        step["key"] = key_val
    if action == "scroll":
        step["dir"] = str(params.get("dir") or "down")
        step["steps"] = int(params.get("steps") or 3)
    if speed != "fast":
        step["speed"] = speed
    return step


def compile_audit_macro(
    entries: list[dict[str, Any]],
    *,
    app: str | None = None,
    window: str | None = None,
    last: int = 20,
    since_min: float | None = None,
) -> dict[str, Any]:
    """Compile recent ok `act` entries into a deterministic `act run` payload."""
    app_low = app.strip().lower() if app else None
    cutoff = (datetime.now(UTC) - timedelta(minutes=float(since_min))) if since_min is not None else None
    matched: list[dict[str, Any]] = []
    for entry in entries:
        if entry.get("event") != "act" or entry.get("status") != "ok":
            continue
        if cutoff is not None:
            raw_ts = str(entry.get("ts") or "")
            try:
                ts = datetime.fromisoformat(raw_ts)
                if ts.tzinfo is None:
                    ts = ts.replace(tzinfo=UTC)
                if ts < cutoff:
                    continue
            except ValueError:
                continue
        step = entry.get("step")
        if not isinstance(step, dict) or not step.get("action"):
            continue
        if "<redacted>" in json.dumps(step):
            continue
        entry_app = str(entry.get("app") or "").lower()
        if app_low and app_low not in entry_app:
            continue
        if window and str(entry.get("window") or "") != window:
            continue
        matched.append(entry)

    selected = matched[-max(1, int(last)) :]
    target_win = window or (str(selected[-1].get("window") or "") if selected else "")
    resolved_app = app or (str(selected[-1].get("app") or "") if selected else "")
    steps = [dict(item["step"]) for item in selected]
    return {
        "app": resolved_app,
        "window": target_win,
        "step_count": len(steps),
        "steps": steps,
    }
