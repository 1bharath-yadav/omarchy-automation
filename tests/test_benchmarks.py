"""Unit tests for benchmarks/ schema, fixtures, Tier 1 runner, and compare.py."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
BENCH_DIR = REPO_ROOT / "benchmarks"
if str(BENCH_DIR) not in sys.path:
    sys.path.insert(0, str(BENCH_DIR))

import common
import compare
from fixtures.synthetic import (
    generate_dirty_pair,
    generate_synthetic_frames,
    load_local_cache_pack,
)
from grounding_layout import DetectedElement
from micro import run_micro
from models import sha256_file
from PIL import Image

_PERC_SPEC = importlib.util.spec_from_file_location("bench_run_perception", BENCH_DIR / "perception/run_perception.py")
assert _PERC_SPEC and _PERC_SPEC.loader
run_perception = importlib.util.module_from_spec(_PERC_SPEC)
sys.modules["bench_run_perception"] = run_perception
_PERC_SPEC.loader.exec_module(run_perception)


def test_summarize_samples_and_rounding() -> None:
    stats = common.summarize_samples([10.0, 20.0, 30.0, 40.0, 100.0])
    assert stats["p50"] == 30.0
    assert stats["max"] == 100.0
    assert stats["p95"] >= stats["p50"]

    rounded = common.round_baseline_metrics(
        {"full_frame_ms": {"p50": 123.456}, "accuracy": {"click_in_box": 0.91234}}
    )
    assert rounded["full_frame_ms"]["p50"] == 123.5
    assert rounded["accuracy"]["click_in_box"] == 0.912


def test_synthetic_frames_and_local_cache_pack(tmp_path: Path) -> None:
    frames = generate_synthetic_frames([(1920, 1080)])
    assert len(frames) == 1
    assert frames[0].image.size == (1920, 1080)
    assert len(frames[0].targets) >= 5

    dirty = generate_dirty_pair(frames[0].image)
    assert dirty.size == frames[0].image.size
    assert dirty.tobytes() != frames[0].image.tobytes()

    img_path = tmp_path / "shot.png"
    Image.new("RGB", (64, 64), (10, 20, 30)).save(img_path)
    digest = sha256_file(img_path)
    manifest = tmp_path / "manifest.jsonl"
    manifest.write_text(
        json.dumps({"id": "c1", "filename": "shot.png", "sha256": digest, "targets": [{"label": "OK", "kind": "clickable_text", "box": [1, 1, 20, 20]}]}) + "\n",
        encoding="utf-8",
    )
    loaded = load_local_cache_pack(manifest, tmp_path)
    assert len(loaded) == 1
    assert loaded[0].case_id == "c1"

    manifest.write_text(
        json.dumps({"id": "bad", "filename": "shot.png", "sha256": "0" * 64, "targets": []}) + "\n",
        encoding="utf-8",
    )
    assert load_local_cache_pack(manifest, tmp_path) == []


def test_micro_runner_emits_schema(tmp_path: Path) -> None:
    out_file = tmp_path / "micro.json"
    code = run_micro.main(["--iterations", "3", "--warmup", "1", "--suite", "tile_hashes_1080p,dirty_tiles", "--out", str(out_file)])
    assert code == 0
    data = json.loads(out_file.read_text(encoding="utf-8"))
    assert data["schema_version"] == "1.0"
    assert data["tier"] == "micro"
    assert set(data["metrics"]["cases"]) == {"tile_hashes_1080p", "dirty_tiles"}


def _sample_perception(p50: float, click_acc: float, *, ac_online: bool = True, gov: str = "performance") -> dict:
    return {
        "schema_version": "1.0",
        "suite": "perception_grounding_v1",
        "tier": "perception",
        "git": {"commit": "abc1234", "branch": "main", "dirty": False},
        "environment": {"ac_online": ac_online, "cpu_governor": gov},
        "config": {"openvino_device": "AUTO:GPU,CPU"},
        "metrics": {
            "compile_cached_ms": 200.0,
            "full_frame_ms": {"mean": p50, "p50": p50, "p95": p50 + 5.0, "max": p50 + 10.0},
            "dirty_crop_ms": {"mean": 40.0, "p50": 40.0, "p95": 45.0, "max": 50.0},
            "peak_rss_mb": 450.0,
            "accuracy": {"click_in_box": click_acc, "iou_50": click_acc, "ocr_cer": 0.02},
        },
    }


def test_compare_runs_thresholds_and_warnings() -> None:
    base = _sample_perception(100.0, 0.90)
    ok_cand = _sample_perception(114.0, 0.895, ac_online=False, gov="powersave")
    passed, warnings, table = compare.compare_runs(base, ok_cand, max_latency_regression=0.15, max_accuracy_drop=0.01)
    assert passed is True
    assert len(warnings) == 2
    assert "PASS" in table

    slow_cand = _sample_perception(120.0, 0.90)
    passed_slow, _, table_slow = compare.compare_runs(base, slow_cand, max_latency_regression=0.15)
    assert passed_slow is False
    assert "FAIL" in table_slow

    inacc_cand = _sample_perception(100.0, 0.85)
    passed_acc, _, _ = compare.compare_runs(base, inacc_cand, max_accuracy_drop=0.01)
    assert passed_acc is False


def test_update_baseline_guards_and_render_docs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cand_path = tmp_path / "cand.json"
    cand_path.write_text(json.dumps(_sample_perception(100.123, 0.91234, ac_online=False)), encoding="utf-8")
    baselines_dir = tmp_path / "baselines"
    docs_path = tmp_path / "docs/benchmarks.md"

    monkeypatch.setattr(compare, "collect_git_metadata", lambda cwd=REPO_ROOT: {"dirty": True})
    with pytest.raises(RuntimeError, match="dirty"):
        compare.update_baseline("prof", cand_path, baselines_dir=baselines_dir, docs_path=docs_path)

    monkeypatch.setattr(compare, "collect_git_metadata", lambda cwd=REPO_ROOT: {"dirty": False})
    with pytest.raises(RuntimeError, match="battery"):
        compare.update_baseline("prof", cand_path, baselines_dir=baselines_dir, docs_path=docs_path)

    out = compare.update_baseline(
        "prof",
        cand_path,
        allow_battery=True,
        baselines_dir=baselines_dir,
        docs_path=docs_path,
    )
    assert out.is_file()
    saved = json.loads(out.read_text(encoding="utf-8"))
    assert saved["metrics"]["full_frame_ms"]["p50"] == 100.1
    assert saved["metrics"]["accuracy"]["click_in_box"] == 0.912
    md = docs_path.read_text(encoding="utf-8")
    assert "`prof`" in md
    assert "100.1" in md


def test_evaluate_case_accuracy_prefers_text_inside_button() -> None:
    case = generate_synthetic_frames([(1920, 1080)])[0]
    first = next(t for t in case.targets if t.kind == "clickable_text")
    tx1, ty1, tx2, ty2 = first.box
    elements = [
        DetectedElement(id=1, kind="icon", label="", box=first.box, confidence=0.95),
        DetectedElement(id=2, kind="clickable_text", label=first.label, box=(tx1 + 10, ty1 + 6, tx2 - 10, ty2 - 6), confidence=0.99),
    ]
    metrics = run_perception.evaluate_case_accuracy(case, elements)
    assert metrics["ocr_cer"] < 1.0
    assert metrics["click_in_box"] > 0.0
