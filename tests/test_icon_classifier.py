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


def test_icon_vec_jitter_polarity_and_legacy_migration(tmp_path: Path) -> None:
    import sqlite3

    from icon_cache import compute_icon_vec

    # Light icon with tight box
    light = Image.new("RGB", (60, 60), (245, 245, 245))
    dr = ImageDraw.Draw(light)
    dr.rectangle((18, 18, 42, 42), outline=(20, 20, 20), width=3)

    # Dark polarity + asymmetric YOLO box jitter (shifted/padded by 4-5px)
    dark = Image.new("RGB", (60, 60), (24, 28, 34))
    dr2 = ImageDraw.Draw(dark)
    dr2.rectangle((18, 18, 42, 42), outline=(240, 240, 240), width=3)

    # Distinct shape (diagonal X)
    cross = Image.new("RGB", (60, 60), (245, 245, 245))
    dr3 = ImageDraw.Draw(cross)
    dr3.line((18, 18, 42, 42), fill=(20, 20, 20), width=3)
    dr3.line((42, 18, 18, 42), fill=(20, 20, 20), width=3)

    # Create legacy DB without `vec` column to verify automatic migration
    db_path = tmp_path / "legacy_icons.db"
    conn = sqlite3.connect(db_path)
    conn.execute(
        "CREATE TABLE icon_labels (dhash TEXT NOT NULL, app_class TEXT NOT NULL, "
        "label TEXT NOT NULL, hits INTEGER NOT NULL DEFAULT 1, PRIMARY KEY (dhash, app_class))"
    )
    conn.execute("INSERT INTO icon_labels VALUES ('0000000000000001', 'app', 'Legacy', 1)")
    conn.commit()
    conn.close()

    cache = IconCache(db_path)
    assert cache.lookup("0000000000000001", "app") == "Legacy"

    v_light = compute_icon_vec(light, (10, 10, 50, 50))
    assert len(v_light) == 16 * 16 * 2  # float16[256] = 512 bytes
    cache.store("aaaaaaaaaaaaaaaa", "genoffice", "Rectangle", "R", vec=v_light)

    v_dark_jitter = compute_icon_vec(dark, (8, 12, 52, 50))
    # Force dHash miss to verify 16x16 cosine matcher resolves it cleanly
    assert cache.lookup("ffffffffffffffff", "genoffice", vec=v_dark_jitter) == "Rectangle [R]"

    v_cross = compute_icon_vec(cross, (10, 10, 50, 50))
    assert cache.lookup("ffffffffffffffff", "genoffice", vec=v_cross) is None
    cache.close()


def test_siglip_classifier_lazy_unload_ttl(tmp_path: Path) -> None:
    clf = SiglipIconClassifier(model_dir=tmp_path / "missing", idle_ttl_sec=90.0)
    clf._compiled = object()
    clf._vocab_emb = np.zeros((1, 4), dtype=np.float32)
    clf._last_used = 100.0

    assert clf.is_loaded is True
    assert clf.maybe_unload(now=150.0) is False
    assert clf.is_loaded is True
    assert clf.maybe_unload(now=195.0) is True
    assert clf.is_loaded is False


def test_preprocess_normalizes_yellow_highlight_without_inverting_to_light_on_dark() -> None:
    from PIL import ImageDraw

    # Bright yellow active toolbar button with dark glyph inside.
    img = Image.new("RGB", (60, 60), (244, 234, 87))
    ImageDraw.Draw(img).rectangle((22, 22, 38, 38), fill=(25, 25, 25))
    tensor = preprocess_icon_crop(img, (10, 10, 50, 50))
    # Border remains high (+1.0) and glyph center remains low (-1.0) after grayscale contrast stretch.
    assert float(tensor[0, 5, 5]) > 0.7
    assert float(tensor[0, 112, 112]) < -0.5
    # All three channels equal -> grayscale normalized.
    assert np.allclose(tensor[0], tensor[1]) and np.allclose(tensor[1], tensor[2])


def test_preprocess_inverts_dark_pill_to_dark_on_light() -> None:
    from PIL import ImageDraw

    img = Image.new("RGB", (60, 60), (28, 30, 38))
    ImageDraw.Draw(img).rectangle((22, 22, 38, 38), fill=(230, 230, 235))
    tensor = preprocess_icon_crop(img, (10, 10, 50, 50), normalize_polarity=True)
    assert float(tensor[0, 5, 5]) > 0.7
    assert float(tensor[0, 112, 112]) < -0.5


def test_resolve_chiral_pair_distinguishes_undo_and_redo() -> None:
    from icon_classifier import resolve_chiral_pair

    # Undo: arrow mass leaning left in upper half.
    undo = np.full((32, 32), 240, dtype=np.uint8)
    undo[4:16, 4:14] = 20
    undo[16:28, 12:20] = 20
    assert resolve_chiral_pair(undo, "Redo", "Undo") == "Undo"

    # Redo: arrow mass leaning right in upper half.
    redo = np.fliplr(undo)
    assert resolve_chiral_pair(redo, "Undo", "Redo") == "Redo"
