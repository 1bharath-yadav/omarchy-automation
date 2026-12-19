"""Perceptual dHash computation and SQLite icon label cache."""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path

import numpy as np
from PIL import Image


def default_icons_db_path() -> Path:
    cache_home = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache"))
    return cache_home / "omarchy-automation" / "icons.db"


def compute_dhash(image: Image.Image, box: tuple[int, int, int, int], hash_size: int = 8) -> str:
    """Compute a 64-bit horizontal difference hash (16 hex chars) for an image crop."""
    x1, y1, x2, y2 = box
    width, height = image.size
    cx1 = max(0, min(width - 1, int(x1)))
    cy1 = max(0, min(height - 1, int(y1)))
    cx2 = max(cx1 + 1, min(width, int(x2)))
    cy2 = max(cy1 + 1, min(height, int(y2)))

    crop = image.crop((cx1, cy1, cx2, cy2)).convert("L")
    resized = crop.resize((hash_size + 1, hash_size), Image.Resampling.BILINEAR)
    pixels = np.asarray(resized, dtype=np.int16)
    diff = pixels[:, 1:] > pixels[:, :-1]
    bits = 0
    for bit in diff.flatten():
        bits = (bits << 1) | int(bool(bit))
    return f"{bits:0{(hash_size * hash_size) // 4}x}"


class IconCache:
    """SQLite cache mapping (dhash, app_class) -> semantic icon label."""

    def __init__(self, db_path: Path | None = None) -> None:
        self.db_path = db_path or default_icons_db_path()
        self.db_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS icon_labels (
                dhash TEXT NOT NULL,
                app_class TEXT NOT NULL,
                label TEXT NOT NULL,
                hits INTEGER NOT NULL DEFAULT 1,
                PRIMARY KEY (dhash, app_class)
            )
            """
        )
        self._conn.commit()

    def lookup(self, dhash: str, app_class: str) -> str | None:
        row = self._conn.execute(
            "SELECT label FROM icon_labels WHERE dhash = ? AND app_class = ?",
            (dhash, app_class),
        ).fetchone()
        if row is None:
            return None
        self._conn.execute(
            "UPDATE icon_labels SET hits = hits + 1 WHERE dhash = ? AND app_class = ?",
            (dhash, app_class),
        )
        self._conn.commit()
        return str(row[0])

    def store(self, dhash: str, app_class: str, label: str) -> None:
        if not label:
            return
        self._conn.execute(
            """
            INSERT INTO icon_labels (dhash, app_class, label, hits)
            VALUES (?, ?, ?, 1)
            ON CONFLICT(dhash, app_class) DO UPDATE SET
                label = excluded.label,
                hits = icon_labels.hits + 1
            """,
            (dhash, app_class, label),
        )
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()
