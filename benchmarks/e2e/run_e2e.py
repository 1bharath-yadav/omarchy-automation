"""Tier 3 live Hyprland desktop end-to-end benchmark runner (local-only)."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

BENCH_DIR = Path(__file__).resolve().parents[1]
if str(BENCH_DIR) not in sys.path:
    sys.path.insert(0, str(BENCH_DIR))

from common import (
    REPO_ROOT,
    build_run_payload,
    peak_rss_mb,
    summarize_samples,
    write_json,
)


def _run_cli(*args: str, timeout: int) -> tuple[int, dict[str, Any]]:
    proc = subprocess.run(
        ["omarchy-automation", "--json", *args],
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    try:
        data = json.loads(proc.stdout) if proc.stdout.strip() else {}
    except json.JSONDecodeError:
        data = {"raw": proc.stdout.strip()}
    return proc.returncode, data


def run_e2e(*, task_filter: str = "all", timeout_sec: int = 30) -> dict[str, Any]:
    if not os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
        return build_run_payload(
            suite="e2e_hyprland_v1",
            tier="e2e",
            config={"tasks": [], "timeout_sec": timeout_sec, "skipped": "no_hyprland_session"},
            metrics={
                "pass_rate": 0.0,
                "tasks_passed": 0,
                "tasks_total": 0,
                "median_steps": 0,
                "wall_ms": {"mean": 0.0, "p50": 0.0, "p95": 0.0, "max": 0.0},
                "peak_rss_mb": peak_rss_mb(),
            },
        )

    tasks: list[tuple[str, list[str]]] = [
        ("windows_list", ["windows"]),
        ("safety_status", ["safety", "status"]),
        ("observe_active", ["observe"]),
    ]
    if task_filter != "all":
        wanted = {t.strip() for t in task_filter.split(",") if t.strip()}
        tasks = [t for t in tasks if t[0] in wanted]

    passed = 0
    steps_per_task: list[int] = []
    wall_samples: list[float] = []
    task_results: dict[str, dict[str, Any]] = {}

    for name, argv in tasks:
        t0 = time.perf_counter_ns()
        code, data = _run_cli(*argv, timeout=timeout_sec)
        elapsed_ms = (time.perf_counter_ns() - t0) / 1_000_000.0
        ok = code == 0 and bool(data)
        if ok:
            passed += 1
        steps_per_task.append(1)
        wall_samples.append(elapsed_ms)
        task_results[name] = {"ok": ok, "code": code, "wall_ms": round(elapsed_ms, 2)}

    total = len(tasks)
    return build_run_payload(
        suite="e2e_hyprland_v1",
        tier="e2e",
        config={"tasks": [t[0] for t in tasks], "timeout_sec": timeout_sec},
        metrics={
            "pass_rate": round(passed / float(total), 4) if total else 0.0,
            "tasks_passed": passed,
            "tasks_total": total,
            "median_steps": sorted(steps_per_task)[len(steps_per_task) // 2] if steps_per_task else 0,
            "wall_ms": summarize_samples(wall_samples) if wall_samples else {"mean": 0.0, "p50": 0.0, "p95": 0.0, "max": 0.0},
            "tasks": task_results,
            "peak_rss_mb": peak_rss_mb(),
        },
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run Tier 3 live Hyprland desktop benchmarks.")
    parser.add_argument("--tasks", default="all", help="all or comma-separated task names")
    parser.add_argument("--timeout-sec", type=int, default=30)
    parser.add_argument("--out", default=str(REPO_ROOT / ".artifacts/benchmarks/e2e-latest.json"))
    args = parser.parse_args(argv)

    payload = run_e2e(task_filter=args.tasks, timeout_sec=args.timeout_sec)
    out_path = Path(args.out)
    write_json(out_path, payload)
    m = payload["metrics"]
    print(f"wrote {out_path} | passed={m['tasks_passed']}/{m['tasks_total']} | wall_p50={m['wall_ms']['p50']}ms")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
