"""Shared schema, environment/power probes, timing quantiles, and JSON helpers."""

from __future__ import annotations

import importlib.metadata
import json
import os
import platform
import resource
import statistics
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
DEFAULT_CACHE_DATA_DIR = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "omarchy-automation" / "bench-data"


def ensure_scripts_on_path() -> None:
    """Ensure repository scripts/ directory is importable."""
    s = str(SCRIPTS_DIR)
    if s not in sys.path:
        sys.path.insert(0, s)


def _git_output(*args: str, cwd: Path = REPO_ROOT) -> str:
    proc = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=False)
    return proc.stdout.strip() if proc.returncode == 0 else ""


def collect_git_metadata(cwd: Path = REPO_ROOT) -> dict[str, Any]:
    """Capture short commit SHA, branch, and working-tree dirty state."""
    return {
        "commit": _git_output("rev-parse", "--short", "HEAD", cwd=cwd) or "unknown",
        "branch": _git_output("rev-parse", "--abbrev-ref", "HEAD", cwd=cwd) or "unknown",
        "dirty": bool(_git_output("status", "--porcelain", cwd=cwd)),
    }


def _read_cpu_model() -> str:
    cpuinfo = Path("/proc/cpuinfo")
    if cpuinfo.is_file():
        for line in cpuinfo.read_text(encoding="utf-8", errors="ignore").splitlines():
            if line.lower().startswith("model name"):
                return line.split(":", 1)[1].strip()
    return platform.processor() or platform.machine()


def _read_ram_gb() -> float:
    meminfo = Path("/proc/meminfo")
    if meminfo.is_file():
        for line in meminfo.read_text(encoding="utf-8", errors="ignore").splitlines():
            if line.startswith("MemTotal:"):
                kb = int(line.split()[1])
                return round(kb / (1024 * 1024), 1)
    return 0.0


def read_power_state() -> tuple[bool | None, str]:
    """Return (ac_online, cpu_governor) from Linux sysfs when available."""
    ac_online: bool | None = None
    ps_dir = Path("/sys/class/power_supply")
    if ps_dir.is_dir():
        online_vals: list[bool] = []
        for entry in sorted(ps_dir.iterdir()):
            online_file = entry / "online"
            type_file = entry / "type"
            if online_file.is_file():
                kind = type_file.read_text(encoding="utf-8", errors="ignore").strip().lower() if type_file.is_file() else ""
                if kind in ("", "mains"):
                    online_vals.append(online_file.read_text(encoding="utf-8", errors="ignore").strip() == "1")
        if online_vals:
            ac_online = any(online_vals)

    gov_file = Path("/sys/devices/system/cpu/cpu0/cpufreq/scaling_governor")
    governor = gov_file.read_text(encoding="utf-8", errors="ignore").strip() if gov_file.is_file() else "unknown"
    return ac_online, governor or "unknown"


def _pkg_version(name: str) -> str | None:
    try:
        return importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return None


def collect_environment() -> dict[str, Any]:
    """Collect OS, CPU, RAM, Python, ML library versions, and Linux power state."""
    ac_online, governor = read_power_state()
    return {
        "os": f"{platform.system()} {platform.release()}",
        "cpu": _read_cpu_model(),
        "ram_gb": _read_ram_gb(),
        "python": platform.python_version(),
        "openvino_version": _pkg_version("openvino"),
        "rapidocr_version": _pkg_version("rapidocr-onnxruntime"),
        "ac_online": ac_online,
        "cpu_governor": governor,
    }


def summarize_samples(samples_ms: list[float], *, decimals: int = 3) -> dict[str, float]:
    """Summarize millisecond latency samples into mean, p50, p95, and max."""
    if not samples_ms:
        raise ValueError("samples_ms must not be empty")
    ordered = sorted(float(x) for x in samples_ms)
    mean_v = statistics.fmean(ordered)
    p50_v = statistics.median(ordered)
    p95_v = statistics.quantiles(ordered, n=20, method="inclusive")[18] if len(ordered) >= 2 else ordered[0]
    max_v = ordered[-1]
    return {
        "mean": round(mean_v, decimals),
        "p50": round(p50_v, decimals),
        "p95": round(p95_v, decimals),
        "max": round(max_v, decimals),
    }


def peak_rss_mb() -> float:
    """Return process peak resident set size in MiB."""
    return round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0, 1)


def build_run_payload(
    *,
    suite: str,
    tier: str,
    config: dict[str, Any],
    metrics: dict[str, Any],
    cwd: Path = REPO_ROOT,
) -> dict[str, Any]:
    """Build a schema_version 1.0 benchmark payload."""
    return {
        "schema_version": "1.0",
        "suite": suite,
        "tier": tier,
        "timestamp_utc": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "git": collect_git_metadata(cwd=cwd),
        "environment": collect_environment(),
        "config": config,
        "metrics": metrics,
    }


def round_baseline_metrics(obj: Any, *, key: str = "") -> Any:
    """Round floating-point metrics deterministically for clean git diffs."""
    if isinstance(obj, dict):
        return {k: round_baseline_metrics(v, key=k) for k, v in obj.items()}
    if isinstance(obj, list):
        return [round_baseline_metrics(item, key=key) for item in obj]
    if isinstance(obj, float):
        if key in ("click_in_box", "iou_50", "ocr_cer", "pass_rate"):
            return round(obj, 3)
        return round(obj, 1)
    return obj


def write_json(path: Path, payload: dict[str, Any], *, round_baseline: bool = False) -> None:
    """Write deterministic formatted JSON to path."""
    data = dict(payload)
    if round_baseline and "metrics" in data:
        data["metrics"] = round_baseline_metrics(data["metrics"])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
