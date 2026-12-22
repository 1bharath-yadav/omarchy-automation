"""Box merging, spatial neighbor tagging, alphanumeric grid, ASCII canvas, and crop helpers."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_CJK_OR_BOX_RE = re.compile(r"[\u2500-\u257f\u2580-\u259f\u3000-\u303f\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
_VALID_GLYPH_SET = frozenset({"T", "A", "B", "I", "U", "S", "?", "!", "+", "-", "×", "÷", "%", "#", "@", "100%", "AI"})
_VALID_GLYPH_RE = re.compile(r"^(?:[A-Z?+!%\-]{1,2}|\d{1,3}%)$")

from PIL import Image

GRID_COLS = 8
GRID_ROWS = 8
COL_LABELS = "ABCDEFGH"


@dataclass
class DetectedElement:
    id: int
    kind: str  # "clickable_text" | "icon"
    label: str
    box: tuple[int, int, int, int]  # (x1, y1, x2, y2) in image pixels
    confidence: float
    cell: str = ""
    neighbor: str = ""
    dhash: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind,
            "label": self.label,
            "cell": self.cell,
            "neighbor": self.neighbor,
            "box": list(self.box),
            "confidence": round(self.confidence, 3),
            "dhash": self.dhash,
        }


def _intersection_area(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> int:
    ix1 = max(a[0], b[0])
    iy1 = max(a[1], b[1])
    ix2 = min(a[2], b[2])
    iy2 = min(a[3], b[3])
    return max(0, ix2 - ix1) * max(0, iy2 - iy1)


def box_iou(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> float:
    inter = _intersection_area(a, b)
    if inter <= 0:
        return 0.0
    area_a = max(1, (a[2] - a[0]) * (a[3] - a[1]))
    area_b = max(1, (b[2] - b[0]) * (b[3] - b[1]))
    return inter / float(area_a + area_b - inter)


def box_containment(inner: tuple[int, int, int, int], outer: tuple[int, int, int, int]) -> float:
    inter = _intersection_area(inner, outer)
    if inter <= 0:
        return 0.0
    return inter / float(max(1, (inner[2] - inner[0]) * (inner[3] - inner[1])))


def _is_cjk_or_box_garbage(text: str) -> bool:
    return bool(_CJK_OR_BOX_RE.search(text))


def _is_valid_ui_glyph(text: str, conf: float) -> bool:
    if conf < 0.75:
        return False
    tok = text.strip()
    return tok in _VALID_GLYPH_SET or bool(_VALID_GLYPH_RE.match(tok))


def _is_square_icon_sized(box: tuple[int, int, int, int]) -> bool:
    bw = box[2] - box[0]
    bh = box[3] - box[1]
    if not (12 <= bw <= 48 and 12 <= bh <= 48):
        return False
    ratio = bw / max(1.0, float(bh))
    return 0.6 <= ratio <= 1.6


def _frame_is_cjk(ocr_items: list[tuple[tuple[int, int, int, int], str, float]]) -> bool:
    total_chars = 0
    cjk_chars = 0
    for box, text, _conf in ocr_items:
        s = "".join(text.split())
        if len(s) <= 2 and _is_square_icon_sized(box):
            continue
        total_chars += len(s)
        cjk_chars += len(_CJK_OR_BOX_RE.findall(s))
    return total_chars >= 8 and (cjk_chars / total_chars) > 0.15


def _center(box: tuple[int, int, int, int]) -> tuple[float, float]:
    return ((box[0] + box[2]) / 2.0, (box[1] + box[3]) / 2.0)


def assign_cell(box: tuple[int, int, int, int], img_w: int, img_h: int) -> str:
    cx, cy = _center(box)
    col = min(GRID_COLS - 1, max(0, int((cx / max(1, img_w)) * GRID_COLS)))
    row = min(GRID_ROWS - 1, max(0, int((cy / max(1, img_h)) * GRID_ROWS)))
    return f"{COL_LABELS[col]}{row + 1}"


def cell_bounds(cell: str, img_w: int, img_h: int) -> tuple[int, int, int, int]:
    code = cell.strip().upper()
    if len(code) < 2 or code[0] not in COL_LABELS or not code[1:].isdigit():
        raise ValueError(f"invalid cell {cell!r}; expected A1..H8")
    col = COL_LABELS.index(code[0])
    row = int(code[1:]) - 1
    if not (0 <= row < GRID_ROWS):
        raise ValueError(f"invalid cell {cell!r}; expected A1..H8")
    cw = img_w / GRID_COLS
    ch = img_h / GRID_ROWS
    return (int(col * cw), int(row * ch), int((col + 1) * cw), int((row + 1) * ch))


def merge_ocr_and_icons(
    ocr_items: list[tuple[tuple[int, int, int, int], str, float]],
    icon_boxes: list[tuple[tuple[int, int, int, int], float]],
    *,
    iou_thresh: float = 0.6,
) -> list[DetectedElement]:
    """Merge OCR text boxes and icon boxes, suppressing CJK garbage on monochrome icons."""
    cjk_frame = _frame_is_cjk(ocr_items)
    icon_labels: dict[int, str] = {}
    elements: list[DetectedElement] = []
    consumed_icons: set[int] = set()

    for box, text, conf in ocr_items:
        label = " ".join(text.split())
        if not label:
            continue
        cval = float(conf)
        hit_idx = next(
            (
                i
                for i, (ibox, _iconf) in enumerate(icon_boxes)
                if box_iou(box, ibox) >= 0.35 or box_containment(box, ibox) >= 0.60
            ),
            None,
        )
        if hit_idx is not None:
            if not cjk_frame and _is_cjk_or_box_garbage(label):
                # Drop CJK/box-drawing hallucinations (e.g. 口, 三, 八, 日) over YOLO icons.
                continue
            if _is_valid_ui_glyph(label, cval):
                # Promote clean icon glyphs ("T", "?", "100%") onto the icon element itself.
                icon_labels[hit_idx] = label
                continue
            if len(label) == 1 and cval < 0.75:
                # Drop low-confidence single-char icon hallucinations (e.g. 'O' on circle, '0' on arrow).
                continue
            if box_iou(box, icon_boxes[hit_idx][0]) > iou_thresh:
                consumed_icons.add(hit_idx)
        elif not cjk_frame and len(label) <= 2 and _is_cjk_or_box_garbage(label) and cval < 0.85 and _is_square_icon_sized(box):
            # Drop orphan icon-sized CJK hallucinations even if detector missed the icon.
            continue
        elements.append(DetectedElement(id=0, kind="clickable_text", label=label, box=box, confidence=cval))

    for i, (ibox, iconf) in enumerate(icon_boxes):
        if i in consumed_icons:
            continue
        if i not in icon_labels and any(box_iou(ibox, el.box) > iou_thresh for el in elements):
            continue
        elements.append(DetectedElement(id=0, kind="icon", label=icon_labels.get(i, ""), box=ibox, confidence=float(iconf)))
    return elements


def enrich_neighbors(elements: list[DetectedElement], max_dist: float = 260.0) -> None:
    """Attach nearest real text or labeled-icon neighbor hint to unlabeled icon elements."""
    texts = [el for el in elements if el.label and (el.kind == "clickable_text" or el.kind == "icon")]
    if not texts:
        return
    for el in elements:
        if el.kind != "icon":
            continue
        ex, ey = _center(el.box)
        best_dist = max_dist
        best_hint = ""
        for txt in texts:
            if txt is el:
                continue
            tx, ty = _center(txt.box)
            dx = tx - ex
            dy = ty - ey
            dist = (dx * dx + dy * dy) ** 0.5
            if dist >= best_dist:
                continue
            best_dist = dist
            if abs(dx) >= abs(dy):
                rel = "left of" if dx > 0 else "right of"
            else:
                rel = "above" if dy > 0 else "below"
            short = txt.label if len(txt.label) <= 24 else txt.label[:21] + "..."
            best_hint = f'{rel} "{short}"'
        el.neighbor = best_hint


def sort_reading_order(elements: list[DetectedElement], img_w: int, img_h: int, row_bucket_px: int = 12) -> list[DetectedElement]:
    """Sort top-to-bottom (bucketed rows) then left-to-right and assign 1-based IDs + cells."""
    ordered = sorted(
        elements,
        key=lambda el: (int(_center(el.box)[1] // max(1, row_bucket_px)), int(_center(el.box)[0])),
    )
    for idx, el in enumerate(ordered, start=1):
        el.id = idx
        el.cell = assign_cell(el.box, img_w, img_h)
    return ordered


def render_ascii_map(
    elements: list[DetectedElement],
    img_w: int,
    img_h: int,
    *,
    cols: int = 120,
    rows: int = 40,
) -> str:
    """Render a proportional monospace 2D spatial layout of detected targets."""
    canvas = [[" " for _ in range(cols)] for _ in range(rows)]
    for el in elements:
        cx, cy = _center(el.box)
        gx = min(cols - 1, max(0, int((cx / max(1, img_w)) * cols)))
        gy = min(rows - 1, max(0, int((cy / max(1, img_h)) * rows)))
        tag = f"[{el.id}]"
        if el.label:
            short = el.label if len(el.label) <= 14 else el.label[:11] + "..."
            token = f"{tag} {short}"
        else:
            token = tag
        if gx + len(token) > cols:
            token = tag[: max(1, cols - gx)]
        if all(canvas[gy][gx + offset] == " " for offset in range(len(token))):
            for offset, ch in enumerate(token):
                canvas[gy][gx + offset] = ch
        elif gx + len(tag) <= cols and all(canvas[gy][gx + offset] == " " for offset in range(len(tag))):
            for offset, ch in enumerate(tag):
                canvas[gy][gx + offset] = ch

    border = "+" + "-" * cols + "+"
    lines = [border] + ["|" + "".join(row) + "|" for row in canvas] + [border]
    return "\n".join(lines)


def default_crops_dir() -> Path:
    runtime = Path(os.environ.get("XDG_RUNTIME_DIR", "/tmp"))
    crops = runtime / "omarchy-automation" / "crops"
    crops.mkdir(parents=True, exist_ok=True, mode=0o700)
    return crops


def save_crop(
    image: Image.Image,
    center: tuple[int, int],
    *,
    size: int = 512,
    out_path: Path | None = None,
) -> Path:
    """Slice a native-resolution square crop (up to 512x512) around center."""
    img_w, img_h = image.size
    crop_w = min(size, img_w)
    crop_h = min(size, img_h)
    half_w = crop_w // 2
    half_h = crop_h // 2
    x1 = max(0, min(img_w - crop_w, int(center[0]) - half_w))
    y1 = max(0, min(img_h - crop_h, int(center[1]) - half_h))
    crop = image.crop((x1, y1, x1 + crop_w, y1 + crop_h))
    target = out_path or (default_crops_dir() / f"crop_{center[0]}_{center[1]}.png")
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    crop.save(target, format="PNG", compress_level=1)
    return target
