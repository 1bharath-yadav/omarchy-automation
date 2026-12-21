"""Compare benchmark JSON runs, promote baselines, run A/B checks, and render docs/benchmarks.md."""

from __future__ import annotations

import argparse
import json
import shutil
import statistics
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

BENCH_DIR = Path(__file__).resolve().parent
if str(BENCH_DIR) not in sys.path:
    sys.path.insert(0, str(BENCH_DIR))

from common import REPO_ROOT, collect_git_metadata, write_json

BASELINES_DIR = BENCH_DIR / "results" / "baselines"
DOCS_PATH = REPO_ROOT / "docs" / "benchmarks.md"


def _load_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _extract_metrics(payload: dict[str, Any]) -> tuple[dict[str, float], dict[str, float], dict[str, float], dict[str, float]]:
    """Return (latencies_ms, higher_is_better_acc, lower_is_better_err, info_metrics)."""
    metrics = payload.get("metrics", {})
    tier = payload.get("tier", "")
    lat: dict[str, float] = {}
    acc_hi: dict[str, float] = {}
    acc_lo: dict[str, float] = {}
    info: dict[str, float] = {}

    if tier == "micro":
        for name, stats in (metrics.get("cases") or {}).items():
            if isinstance(stats, dict) and "p50" in stats:
                lat[f"{name}.p50_ms"] = float(stats["p50"])
    elif tier == "perception":
        for key in ("full_frame_ms", "dirty_crop_ms", "scroll_shift_ms"):
            block = metrics.get(key) or {}
            if "p50" in block:
                lat[f"{key}.p50"] = float(block["p50"])
            if "p95" in block:
                info[f"{key}.p95"] = float(block["p95"])
        if metrics.get("compile_cached_ms") is not None:
            info["compile_cached_ms"] = float(metrics["compile_cached_ms"])
        if metrics.get("peak_rss_mb") is not None:
            info["peak_rss_mb"] = float(metrics["peak_rss_mb"])
        acc = metrics.get("accuracy") or {}
        for key in ("click_in_box", "iou_50"):
            if key in acc and isinstance(acc[key], (int, float)):
                acc_hi[f"accuracy.{key}"] = float(acc[key])
        if "ocr_cer" in acc and isinstance(acc["ocr_cer"], (int, float)):
            acc_lo["accuracy.ocr_cer"] = float(acc["ocr_cer"])
    elif tier == "e2e":
        wall = metrics.get("wall_ms") or {}
        if "p50" in wall:
            lat["wall_ms.p50"] = float(wall["p50"])
        if "pass_rate" in metrics:
            acc_hi["pass_rate"] = float(metrics["pass_rate"])

    return lat, acc_hi, acc_lo, info


def compare_runs(
    baseline: dict[str, Any],
    candidate: dict[str, Any],
    *,
    max_latency_regression: float = 0.15,
    max_accuracy_drop: float = 0.01,
) -> tuple[bool, list[str], str]:
    """Compare candidate against baseline; return (passed, warnings, markdown_table)."""
    warnings: list[str] = []
    env = candidate.get("environment") or {}
    if env.get("ac_online") is False:
        warnings.append("warning: candidate ran on battery power (ac_online=false)")
    if env.get("cpu_governor") == "powersave":
        warnings.append("warning: candidate ran under powersave CPU governor")

    b_lat, b_hi, b_lo, b_info = _extract_metrics(baseline)
    c_lat, c_hi, c_lo, c_info = _extract_metrics(candidate)

    rows: list[str] = [
        "| Metric | Baseline | Current | Delta | Status |",
        "| --- | ---: | ---: | ---: | --- |",
    ]
    failed = False

    for key, b_val in sorted(b_lat.items()):
        if key not in c_lat:
            continue
        c_val = c_lat[key]
        ratio = ((c_val - b_val) / b_val) if b_val > 0 else 0.0
        status = "PASS" if ratio <= max_latency_regression else "FAIL"
        if status == "FAIL":
            failed = True
        rows.append(f"| {key} | {b_val:.2f} | {c_val:.2f} | {ratio:+.1%} | {status} |")

    for key, b_val in sorted(b_hi.items()):
        if key not in c_hi:
            continue
        c_val = c_hi[key]
        diff = c_val - b_val
        status = "PASS" if (b_val - c_val) <= max_accuracy_drop else "FAIL"
        if status == "FAIL":
            failed = True
        rows.append(f"| {key} | {b_val:.3f} | {c_val:.3f} | {diff:+.3f} | {status} |")

    for key, b_val in sorted(b_lo.items()):
        if key not in c_lo:
            continue
        c_val = c_lo[key]
        diff = c_val - b_val
        status = "PASS" if diff <= max_accuracy_drop else "FAIL"
        if status == "FAIL":
            failed = True
        rows.append(f"| {key} | {b_val:.3f} | {c_val:.3f} | {diff:+.3f} | {status} |")

    for key, b_val in sorted(b_info.items()):
        if key not in c_info:
            continue
        c_val = c_info[key]
        diff = c_val - b_val
        rows.append(f"| {key} | {b_val:.2f} | {c_val:.2f} | {diff:+.2f} | INFO |")

    return (not failed), warnings, "\n".join(rows)


def render_docs(baselines_dir: Path = BASELINES_DIR, docs_path: Path = DOCS_PATH) -> str:
    """Regenerate docs/benchmarks.md from committed JSON baselines."""
    files = sorted(baselines_dir.glob("*.json")) if baselines_dir.is_dir() else []
    lines = [
        "# Omarchy Automation Benchmarks",
        "",
        "Generated automatically from `benchmarks/results/baselines/*.json` via `uv run python benchmarks/compare.py --render-docs`. See [benchmarks/README.md](../benchmarks/README.md) for how to run benchmarks and promote baselines.",
        "",
    ]
    if not files:
        lines.append("No committed baselines yet. Run Tier 1 or Tier 2 on AC power and promote with `compare.py --update-baseline`.")
    else:
        lines.extend([
            "| Profile | Tier | Commit | Device | Full p50 (ms) | Dirty p50 (ms) | Peak RSS (MB) | Click-in-Box |",
            "| --- | --- | --- | --- | ---: | ---: | ---: | ---: |",
        ])
        for path in files:
            data = _load_json(path)
            m = data.get("metrics", {})
            cfg = data.get("config", {})
            git = data.get("git", {})
            full_p50 = (m.get("full_frame_ms") or {}).get("p50", "-")
            dirty_p50 = (m.get("dirty_crop_ms") or {}).get("p50", "-")
            rss = m.get("peak_rss_mb", "-")
            acc = (m.get("accuracy") or {}).get("click_in_box", "-")
            device = cfg.get("openvino_device", "cpu")
            lines.append(
                f"| `{path.stem}` | {data.get('tier', '-')} | `{git.get('commit', '-')}` | `{device}` | {full_p50} | {dirty_p50} | {rss} | {acc} |"
            )

    content = "\n".join(lines) + "\n"
    docs_path.parent.mkdir(parents=True, exist_ok=True)
    docs_path.write_text(content, encoding="utf-8")
    return content


def update_baseline(
    profile: str,
    candidate_path: Path,
    *,
    allow_dirty: bool = False,
    allow_battery: bool = False,
    baselines_dir: Path = BASELINES_DIR,
    docs_path: Path = DOCS_PATH,
    cwd: Path = REPO_ROOT,
) -> Path:
    """Promote candidate JSON into benchmarks/results/baselines/<profile>.json after pre-flight checks."""
    if not allow_dirty and collect_git_metadata(cwd=cwd)["dirty"]:
        raise RuntimeError("refusing --update-baseline on dirty working tree (pass --allow-dirty to override)")
    candidate = _load_json(candidate_path)
    env = candidate.get("environment") or {}
    if not allow_battery:
        if env.get("ac_online") is False:
            raise RuntimeError("refusing --update-baseline on battery power (pass --allow-battery to override)")
        if env.get("cpu_governor") == "powersave":
            raise RuntimeError("refusing --update-baseline under powersave governor (pass --allow-battery to override)")

    out_path = baselines_dir / f"{profile}.json"
    write_json(out_path, candidate, round_baseline=True)
    render_docs(baselines_dir=baselines_dir, docs_path=docs_path)
    return out_path


def _run_runner_json(repo_dir: Path, tier: str, out_path: Path, device: str) -> dict[str, Any]:
    if tier == "micro":
        script = repo_dir / "benchmarks/micro/run_micro.py"
        cmd = ["uv", "run", "--project", str(REPO_ROOT), "python", str(script), "--iterations", "20", "--out", str(out_path)]
    else:
        script = repo_dir / "benchmarks/perception/run_perception.py"
        cmd = ["uv", "run", "--project", str(REPO_ROOT), "python", str(script), "--device", device, "--runs", "10", "--out", str(out_path)]
    proc = subprocess.run(cmd, cwd=repo_dir, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"{script.name} failed ({proc.returncode}): {proc.stderr or proc.stdout}")
    return _load_json(out_path)


def run_ab(
    *,
    baseline_ref: str,
    tier: str,
    pairs: int = 5,
    device: str = "AUTO:GPU,CPU",
    repo_root: Path = REPO_ROOT,
) -> int:
    """Alternate benchmark runs between a detached baseline git worktree and the working tree."""
    tmp_dir = Path(tempfile.mkdtemp(prefix="oa-ab-"))
    worktree_dir = tmp_dir / "baseline"
    subprocess.run(
        ["git", "worktree", "add", "--detach", str(worktree_dir), baseline_ref],
        cwd=repo_root,
        check=True,
        capture_output=True,
        text=True,
    )
    try:
        base_samples: list[float] = []
        curr_samples: list[float] = []
        metric_key = "full_frame_ms.p50" if tier == "perception" else "tile_hashes_1080p.p50_ms"
        for idx in range(max(1, pairs)):
            b_run = _run_runner_json(worktree_dir, tier, tmp_dir / f"b_{idx}.json", device)
            c_run = _run_runner_json(repo_root, tier, tmp_dir / f"c_{idx}.json", device)
            b_lat = _extract_metrics(b_run)[0]
            c_lat = _extract_metrics(c_run)[0]
            if metric_key in b_lat and metric_key in c_lat:
                base_samples.append(b_lat[metric_key])
                curr_samples.append(c_lat[metric_key])

        if not base_samples:
            print("A/B check collected no comparable metrics", file=sys.stderr)
            return 2
        b_med = statistics.median(base_samples)
        c_med = statistics.median(curr_samples)
        delta = ((c_med - b_med) / b_med) if b_med > 0 else 0.0
        print(f"A/B {tier} ({metric_key}, {len(base_samples)} pairs): {baseline_ref}={b_med:.2f}ms vs current={c_med:.2f}ms ({delta:+.1%})")
        return 0
    finally:
        subprocess.run(["git", "worktree", "remove", "--force", str(worktree_dir)], cwd=repo_root, check=False)
        shutil.rmtree(tmp_dir, ignore_errors=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Compare benchmark runs, promote baselines, or render docs.")
    parser.add_argument("files", nargs="*", help="<baseline.json> <candidate.json>")
    parser.add_argument("--max-latency-regression", type=float, default=0.15)
    parser.add_argument("--max-accuracy-drop", type=float, default=0.01)
    parser.add_argument("--update-baseline", metavar="PROFILE", help="Promote candidate.json to baselines/<PROFILE>.json")
    parser.add_argument("--allow-dirty", action="store_true")
    parser.add_argument("--allow-battery", action="store_true")
    parser.add_argument("--render-docs", action="store_true")
    parser.add_argument("--ab", action="store_true")
    parser.add_argument("--baseline-ref", default="HEAD")
    parser.add_argument("--tier", default="perception", choices=["micro", "perception"])
    parser.add_argument("--pairs", type=int, default=5)
    parser.add_argument("--device", default="AUTO:GPU,CPU")
    args = parser.parse_args(argv)

    if args.render_docs and not args.files and not args.update_baseline and not args.ab:
        render_docs()
        print(f"rendered {DOCS_PATH}")
        return 0

    if args.ab:
        return run_ab(baseline_ref=args.baseline_ref, tier=args.tier, pairs=args.pairs, device=args.device)

    if args.update_baseline:
        if len(args.files) != 1:
            parser.error("--update-baseline requires exactly one <candidate.json> argument")
        try:
            out = update_baseline(
                args.update_baseline,
                Path(args.files[0]),
                allow_dirty=args.allow_dirty,
                allow_battery=args.allow_battery,
            )
        except RuntimeError as exc:
            print(str(exc), file=sys.stderr)
            return 2
        print(f"updated baseline {out} and rendered {DOCS_PATH}")
        return 0

    if len(args.files) != 2:
        parser.error("expected <baseline.json> <candidate.json>, --update-baseline, --ab, or --render-docs")

    passed, warnings, table = compare_runs(
        _load_json(Path(args.files[0])),
        _load_json(Path(args.files[1])),
        max_latency_regression=args.max_latency_regression,
        max_accuracy_drop=args.max_accuracy_drop,
    )
    for w in warnings:
        print(w, file=sys.stderr)
    print(table)
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
