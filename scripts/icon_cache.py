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


def hamming_distance(a: str, b: str) -> int:
    """Return bit-level Hamming distance between two equal-length hex digests."""
    if len(a) != len(b):
        return 64
    return (int(a, 16) ^ int(b, 16)).bit_count()


def compute_dhash(image: Image.Image, box: tuple[int, int, int, int], hash_size: int = 8) -> str:
    """Compute a polarity-normalized inner-core 64-bit dHash (16 hex chars) for an icon crop."""
    x1, y1, x2, y2 = box
    width, height = image.size
    bw = max(1, int(x2) - int(x1))
    bh = max(1, int(y2) - int(y1))
    # Inset ~12% (min 2px when large enough) to skip outer hover/selection pill borders.
    pad_x = max(2, round(bw * 0.12)) if bw >= 16 else 0
    pad_y = max(2, round(bh * 0.12)) if bh >= 16 else 0
    cx1 = max(0, min(width - 1, int(x1) + pad_x))
    cy1 = max(0, min(height - 1, int(y1) + pad_y))
    cx2 = max(cx1 + 1, min(width, int(x2) - pad_x))
    cy2 = max(cy1 + 1, min(height, int(y2) - pad_y))

    gray = np.asarray(image.crop((cx1, cy1, cx2, cy2)).convert("L"), dtype=np.uint8)
    border = np.concatenate([gray[0, :], gray[-1, :], gray[:, 0], gray[:, -1]])
    if border.size > 0 and float(np.median(border)) < 128.0:
        # Normalize dark-mode / selected-blue pills to dark-on-light polarity.
        gray = 255 - gray
    resized = Image.fromarray(gray, mode="L").resize((hash_size + 1, hash_size), Image.Resampling.BILINEAR)
    pixels = np.asarray(resized, dtype=np.int16)
    diff = pixels[:, 1:] > pixels[:, :-1]
    bits = 0
    for bit in diff.flatten():
        bits = (bits << 1) | int(bool(bit))
    return f"{bits:0{(hash_size * hash_size) // 4}x}"


DEFAULT_ICON_VEC_SIZE = 16
DEFAULT_ICON_COSINE = 0.90


def compute_icon_vec(
    image: Image.Image,
    box: tuple[int, int, int, int],
    *,
    size: int = DEFAULT_ICON_VEC_SIZE,
    ink_thresh: float = 35.0,
    inset: float = 0.12,
) -> bytes:
    """Compute polarity-normalized, inset tight-ink L2-normalized float16[size*size] icon vector."""
    import cv2

    x1, y1, x2, y2 = box
    width, height = image.size
    bw = max(1, int(x2) - int(x1))
    bh = max(1, int(y2) - int(y1))
    pad_x = max(2, round(bw * inset)) if bw >= 16 and inset > 0 else 0
    pad_y = max(2, round(bh * inset)) if bh >= 16 and inset > 0 else 0
    cx1 = max(0, min(width - 1, int(x1) + pad_x))
    cy1 = max(0, min(height - 1, int(y1) + pad_y))
    cx2 = max(cx1 + 1, min(width, int(x2) - pad_x))
    cy2 = max(cy1 + 1, min(height, int(y2) - pad_y))

    gray = np.asarray(image.crop((cx1, cy1, cx2, cy2)).convert("L"), dtype=np.uint8)
    border = np.concatenate([gray[0, :], gray[-1, :], gray[:, 0], gray[:, -1]])
    bg = float(np.median(border)) if border.size > 0 else 255.0
    if bg < 128.0:
        # Normalize dark-mode / selected pills to dark ink on light background.
        gray = 255 - gray
        bg = 255.0 - bg

    ink_mask = np.abs(gray.astype(np.float32) - bg) > ink_thresh
    ys, xs = np.nonzero(ink_mask)
    if xs.size >= 4:
        ix1, ix2 = int(xs.min()), int(xs.max()) + 1
        iy1, iy2 = int(ys.min()), int(ys.max()) + 1
        ink = np.clip(bg - gray[iy1:iy2, ix1:ix2].astype(np.float32), 0.0, 255.0)
    else:
        ink = np.clip(bg - gray.astype(np.float32), 0.0, 255.0)

    ih, iw = ink.shape[:2]
    side = max(1, max(ih, iw))
    pad = max(1, round(side * 0.10))
    canvas_side = side + pad * 2
    canvas = np.zeros((canvas_side, canvas_side), dtype=np.float32)
    oy = (canvas_side - ih) // 2
    ox = (canvas_side - iw) // 2
    canvas[oy : oy + ih, ox : ox + iw] = ink

    small = cv2.resize(canvas, (size, size), interpolation=cv2.INTER_AREA).astype(np.float32).reshape(-1)
    norm = float(np.linalg.norm(small))
    if norm > 1e-6:
        small = small / norm
    return small.astype(np.float16).tobytes()


def _format_cached_label(label: str, shortcut: str) -> str:
    return f"{label} [{shortcut}]" if shortcut else label


class IconCache:
    """SQLite cache mapping (dhash, app_class) -> semantic icon label (+ optional shortcut & 16x16 vec)."""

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
                shortcut TEXT NOT NULL DEFAULT '',
                hits INTEGER NOT NULL DEFAULT 1,
                vec BLOB NOT NULL DEFAULT X'',
                PRIMARY KEY (dhash, app_class)
            )
            """
        )
        cols = {row[1] for row in self._conn.execute("PRAGMA table_info(icon_labels)").fetchall()}
        if "shortcut" not in cols:
            self._conn.execute("ALTER TABLE icon_labels ADD COLUMN shortcut TEXT NOT NULL DEFAULT ''")
        if "vec" not in cols:
            self._conn.execute("ALTER TABLE icon_labels ADD COLUMN vec BLOB NOT NULL DEFAULT X''")
        self._conn.commit()

    def lookup(
        self,
        dhash: str,
        app_class: str,
        *,
        vec: bytes | None = None,
        max_hamming: int = 4,
        min_cosine: float = DEFAULT_ICON_COSINE,
    ) -> str | None:
        row = self._conn.execute(
            "SELECT label, shortcut FROM icon_labels WHERE dhash = ? AND app_class = ?",
            (dhash, app_class),
        ).fetchone()
        matched_hash = dhash
        if row is None and vec:
            q = np.frombuffer(vec, dtype=np.float16).astype(np.float32)
            q_norm = float(np.linalg.norm(q))
            if q.size > 0 and q_norm > 1e-6:
                q = q / q_norm
                cands = self._conn.execute(
                    "SELECT dhash, label, shortcut, vec FROM icon_labels WHERE app_class = ? AND length(vec) = ?",
                    (app_class, len(vec)),
                ).fetchall()
                if cands:
                    mat = np.stack([np.frombuffer(c[3], dtype=np.float16).astype(np.float32) for c in cands])
                    sims = mat @ q
                    best_idx = int(np.argmax(sims))
                    if float(sims[best_idx]) >= min_cosine:
                        matched_hash = str(cands[best_idx][0])
                        row = (cands[best_idx][1], cands[best_idx][2])
        if row is None and max_hamming > 0:
            best_dist = max_hamming + 1
            for cand_hash, cand_label, cand_shortcut in self._conn.execute(
                "SELECT dhash, label, shortcut FROM icon_labels WHERE app_class = ?",
                (app_class,),
            ).fetchall():
                dist = hamming_distance(dhash, str(cand_hash))
                if dist < best_dist:
                    best_dist = dist
                    matched_hash = str(cand_hash)
                    row = (cand_label, cand_shortcut)
        if row is None:
            return None
        self._conn.execute(
            "UPDATE icon_labels SET hits = hits + 1 WHERE dhash = ? AND app_class = ?",
            (matched_hash, app_class),
        )
        self._conn.commit()
        return _format_cached_label(str(row[0]), str(row[1] or ""))

    def store(self, dhash: str, app_class: str, label: str, shortcut: str = "", vec: bytes = b"") -> None:
        if not label:
            return
        self._conn.execute(
            """
            INSERT INTO icon_labels (dhash, app_class, label, shortcut, hits, vec)
            VALUES (?, ?, ?, ?, 1, ?)
            ON CONFLICT(dhash, app_class) DO UPDATE SET
                label = excluded.label,
                shortcut = excluded.shortcut,
                hits = icon_labels.hits + 1,
                vec = CASE WHEN length(excluded.vec) > 0 THEN excluded.vec ELSE icon_labels.vec END
            """,
            (dhash, app_class, label, shortcut, vec),
        )
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()
