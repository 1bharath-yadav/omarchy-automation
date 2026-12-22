"""Unit tests for Phase 1 perception improvements: CJK filter, polarity dHash, and tooltip harvesting."""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from grounding_layout import enrich_neighbors, merge_ocr_and_icons
from icon_cache import IconCache, compute_dhash, hamming_distance
from icon_harvest import clamped_roi, clean_tooltip_text, find_tooltip_box


def test_merge_suppresses_cjk_garbage_and_promotes_valid_glyphs() -> None:
    ocr = [
        ((34, 6, 109, 24), "GenOffice", 0.99),
        ((23, 245, 37, 260), "口", 0.95),  # square icon hallucination overlapping icon
        ((23, 282, 37, 297), "O", 0.71),   # low-conf circle glyph -> keep icon, promote? conf < 0.75
        ((22, 206, 37, 221), "T", 0.98),   # clean Text tool glyph -> promote onto icon
        ((1883, 1044, 1900, 1059), "?", 0.94),  # clean Help glyph -> promote onto icon
        ((13, 42, 29, 57), "三", 0.70),    # orphan square CJK menu icon hallucination
    ]
    icons = [
        ((9, 231, 49, 269), 0.72),   # square
        ((8, 271, 50, 308), 0.73),   # circle
        ((8, 194, 49, 231), 0.72),   # T
        ((1875, 1035, 1908, 1068), 0.62),  # ?
    ]
    els = merge_ocr_and_icons(ocr, icons)
    labels = [el.label for el in els]
    assert "口" not in labels
    assert "三" not in labels
    assert "O" not in labels
    assert "GenOffice" in labels
    t_icon = next(el for el in els if el.kind == "icon" and el.label == "T")
    assert t_icon.box == (8, 194, 49, 231)
    q_icon = next(el for el in els if el.kind == "icon" and el.label == "?")
    assert q_icon.box == (1875, 1035, 1908, 1068)

    enrich_neighbors(els)
    assert all("口" not in el.neighbor and "三" not in el.neighbor for el in els)
    assert '"T"' not in t_icon.neighbor
    assert '"?"' not in q_icon.neighbor


def test_merge_preserves_cjk_in_cjk_frame() -> None:
    ocr = [
        ((20, 20, 180, 44), "文件保存设置菜单选项", 0.95),
        ((20, 80, 44, 104), "口", 0.90),
    ]
    icons = [((16, 76, 48, 108), 0.60)]
    els = merge_ocr_and_icons(ocr, icons)
    assert any(el.label == "口" for el in els)


def test_dhash_polarity_invariant_and_fuzzy_cache(tmp_path: Path) -> None:
    light = Image.new("RGB", (40, 40), (245, 245, 245))
    dr = ImageDraw.Draw(light)
    dr.rectangle((12, 12, 28, 28), outline=(30, 30, 30), width=3)

    dark = Image.new("RGB", (40, 40), (25, 100, 220))
    dr2 = ImageDraw.Draw(dark)
    dr2.rectangle((12, 12, 28, 28), outline=(245, 245, 245), width=3)

    h_light = compute_dhash(light, (0, 0, 40, 40))
    h_dark = compute_dhash(dark, (0, 0, 40, 40))
    assert hamming_distance(h_light, h_dark) <= 4

    cache = IconCache(tmp_path / "icons.db")
    cache.store(h_light, "genoffice", "Rectangle", "R")
    assert cache.lookup(h_dark, "genoffice") == "Rectangle [R]"
    assert cache.lookup(h_dark, "other-app") is None
    cache.close()


def test_clamped_roi_edges() -> None:
    assert clamped_roi(20, 200, 1920, 1080) == (0, 90, 360, 310)
    assert clamped_roi(1880, 1050, 1920, 1080) == (1560, 860, 1920, 1080)
    assert clamped_roi(960, 20, 1920, 1080) == (780, 0, 1140, 220)


def test_clean_tooltip_text() -> None:
    assert clean_tooltip_text("Circle (O)", 0.92) == ("Circle", "O")
    assert clean_tooltip_text("Undo Ctrl+Z", 0.88) == ("Undo", "Ctrl+Z")
    assert clean_tooltip_text("| Save |", 0.95) == ("Save", "")
    assert clean_tooltip_text("Too low", 0.40) is None
    assert clean_tooltip_text("x" * 60, 0.95) is None
    assert clean_tooltip_text("a\nb\nc", 0.95) is None


def test_find_tooltip_box_ignores_hover_pill_and_caret() -> None:
    before = np.full((220, 360, 3), 245, dtype=np.uint8)
    after = before.copy()
    icon_box = (16, 90, 56, 130)
    # Gray hover highlight strictly around the icon button itself must be masked out.
    after[86:134, 12:60] = 205
    # Thin blinking caret far away must be ignored.
    after[100:118, 250:252] = 20
    # Real tooltip box appearing 14px to the right of the icon.
    after[98:124, 70:160] = 30
    after[105:117, 80:145] = 250

    tbox = find_tooltip_box(before, after, icon_box)
    assert tbox is not None
    x1, y1, x2, y2 = tbox
    assert 60 <= x1 <= 74 and x2 >= 155 and 92 <= y1 <= 104 and 118 <= y2 <= 130


def test_low_variance_dot_grid_icon_filtered() -> None:
    from perception import OpenVinoIconDetector

    dot_gray = np.full((60, 60), 244.0, dtype=np.float32)
    dot_gray[29:31, 29:31] = 209.0  # faint 2x2 canvas grid dot
    assert OpenVinoIconDetector.is_low_variance_icon(dot_gray, (10, 10, 40, 40)) is True

    icon_gray = np.full((60, 60), 30.0, dtype=np.float32)
    icon_gray[18:42, 18:42] = 210.0  # real dark-toolbar glyph
    icon_gray[21:39, 21:39] = 30.0
    assert OpenVinoIconDetector.is_low_variance_icon(icon_gray, (10, 10, 40, 40)) is False
