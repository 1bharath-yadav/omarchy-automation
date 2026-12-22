"""Unit tests for Phase 2 SigLIP 2 zero-shot icon classifier fallback."""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from icon_cache import IconCache, compute_dhash
from icon_classifier import SiglipIconClassifier, preprocess_icon_crop, rank_embedding
from perception import PerceptionEngine


def test_preprocess_icon_crop_preserves_bg_and_range() -> None:
    img = Image.new("RGB", (200, 200), (30, 32, 38))
    dr = ImageDraw.Draw(img)
    dr.ellipse((86, 86, 114, 114), outline=(240, 240, 240), width=2)
    arr = preprocess_icon_crop(img, (84, 84, 116, 116))
    assert arr.shape == (3, 224, 224)
    assert arr.dtype == np.float32
    assert arr.min() >= -1.0 and arr.max() <= 1.0
    # Corner pixel matches normalized dark toolbar background (30/127.5 - 1 ≈ -0.76).
    assert -0.85 < float(arr[0, 0, 0]) < -0.65


def test_rank_embedding_accept_uncertain_and_abstain() -> None:
    vocab = np.asarray(
        [
            [1.0, 0.0, 0.0],
            [0.0, 1.0, 0.0],
            [0.0, 0.0, 1.0],
        ],
        dtype=np.float32,
    )
    labels = ["Circle", "Square", "Arrow"]
    assert rank_embedding(np.asarray([0.9, 0.1, 0.0]), vocab, labels, accept_sim=0.5, uncertain_sim=0.2, min_margin=0.1)[0] == "Circle"
    assert rank_embedding(np.asarray([0.3, 0.4, 0.86]), np.asarray([[1, 0, 0], [0.8, 0.6, 0]], np.float32), ["Circle", "Clock"], accept_sim=0.95, uncertain_sim=0.2, min_margin=0.05)[0] == "~Clock"
    assert rank_embedding(np.asarray([0.1, 0.1, 0.1]), vocab, labels, accept_sim=0.5, uncertain_sim=0.3, min_margin=0.05)[0] == ""


def test_missing_model_classifier_is_noop(tmp_path: Path) -> None:
    clf = SiglipIconClassifier(model_dir=tmp_path / "missing")
    assert clf.available() is False
    img = Image.new("RGB", (64, 64), (240, 240, 240))
    assert clf.classify_crops(img, [(10, 10, 30, 30), (32, 10, 52, 30)]) == ["", ""]


def test_perception_calls_classifier_only_on_cache_misses(tmp_path: Path) -> None:
    img = Image.new("RGB", (300, 100), (245, 245, 245))
    dr = ImageDraw.Draw(img)
    dr.rectangle((20, 20, 52, 52), outline=(20, 20, 20), width=3)
    dr.ellipse((90, 20, 122, 52), outline=(20, 20, 20), width=3)

    cache = IconCache(tmp_path / "icons.db")
    cache.store(compute_dhash(img, (16, 16, 56, 56)), "genoffice", "Rectangle", "R")

    seen_boxes: list[tuple[int, int, int, int]] = []

    class FakeOcr:
        def detect(self, _im):
            return []

    class FakeDet:
        def detect(self, _im):
            return [((16, 16, 56, 56), 0.90), ((86, 16, 126, 56), 0.88)]

    class FakeClf:
        def classify_crops(self, _im, boxes):
            seen_boxes.extend(boxes)
            return ["~Circle ellipse shape"] * len(boxes)

    eng = PerceptionEngine(ocr=FakeOcr(), detector=FakeDet(), icon_cache=cache, icon_classifier=FakeClf())
    res = eng.parse(img, window_key="k1", app_class="genoffice")
    labels = sorted(el.label for el in res.elements)
    assert seen_boxes == [(86, 16, 126, 56)]
    assert labels == ["Rectangle [R]", "~Circle ellipse shape"]
    # Zero-shot guesses must NEVER pollute ground-truth IconCache.
    assert cache.lookup(compute_dhash(img, (86, 16, 126, 56)), "genoffice") is None
    cache.close()
