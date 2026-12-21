"""Deterministic synthetic UI frames and optional local SHA256-verified screenshot pack."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from common import ensure_scripts_on_path
from PIL import Image, ImageDraw, ImageFont

ensure_scripts_on_path()
from models import sha256_file


@dataclass(frozen=True)
class GroundTruthTarget:
    label: str
    kind: str  # "clickable_text" | "icon"
    box: tuple[int, int, int, int]


@dataclass(frozen=True)
class GroundingCase:
    case_id: str
    source: str  # "synthetic" | "real_cache"
    image: Image.Image
    targets: list[GroundTruthTarget]


def _load_font(size: int) -> ImageFont.ImageFont | ImageFont.FreeTypeFont:
    for candidate in (
        "/usr/share/fonts/TTF/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    ):
        if Path(candidate).is_file():
            return ImageFont.truetype(candidate, size=size)
    return ImageFont.load_default()


def generate_synthetic_frames(
    resolutions: list[tuple[int, int]] | None = None,
) -> list[GroundingCase]:
    """Render deterministic UI frames with labeled buttons and icon tiles."""
    res_list = resolutions or [(1920, 1080), (2560, 1440)]
    font = _load_font(22)
    cases: list[GroundingCase] = []

    for idx, (width, height) in enumerate(res_list):
        img = Image.new("RGB", (width, height), (28, 32, 38))
        draw = ImageDraw.Draw(img)

        # Sidebar and header bars
        draw.rectangle((0, 0, 220, height), fill=(20, 23, 28))
        draw.rectangle((220, 0, width, 68), fill=(36, 41, 50))

        targets: list[GroundTruthTarget] = []
        buttons = [
            ("File", 260, 16, 350, 52),
            ("Edit", 370, 16, 460, 52),
            ("Run Benchmark", 490, 16, 690, 52),
            ("Save Report", 260, 140, 440, 192),
            ("Export CSV", 470, 140, 650, 192),
            ("Settings", 24, 120, 180, 164),
            ("History", 24, 186, 180, 230),
        ]
        for label, x1, y1, x2, y2 in buttons:
            draw.rounded_rectangle((x1, y1, x2, y2), radius=8, fill=(56, 74, 102), outline=(120, 150, 190), width=2)
            draw.text((x1 + 14, y1 + 10), label, fill=(242, 245, 250), font=font)
            targets.append(GroundTruthTarget(label=label, kind="clickable_text", box=(x1, y1, x2, y2)))

        # Simple icon-like toolbar glyphs (high-contrast shapes)
        icon_specs = [
            ("search_icon", width - 190, 16, width - 150, 52),
            ("close_icon", width - 80, 16, width - 44, 52),
        ]
        for label, x1, y1, x2, y2 in icon_specs:
            draw.rectangle((x1, y1, x2, y2), fill=(68, 82, 98), outline=(170, 190, 210), width=2)
            if label == "search_icon":
                draw.ellipse((x1 + 8, y1 + 6, x2 - 12, y2 - 12), outline=(245, 245, 245), width=3)
                draw.line((x2 - 14, y2 - 14, x2 - 6, y2 - 6), fill=(245, 245, 245), width=3)
            else:
                draw.line((x1 + 8, y1 + 8, x2 - 8, y2 - 8), fill=(245, 110, 110), width=3)
                draw.line((x1 + 8, y2 - 8, x2 - 8, y1 + 8), fill=(245, 110, 110), width=3)
            targets.append(GroundTruthTarget(label=label, kind="icon", box=(x1, y1, x2, y2)))

        cases.append(
            GroundingCase(
                case_id=f"synthetic_{idx}_{width}x{height}",
                source="synthetic",
                image=img,
                targets=targets,
            )
        )
    return cases


def generate_dirty_pair(base_img: Image.Image) -> Image.Image:
    """Return a copy of base_img with one small localized status badge updated (~1-3% area)."""
    updated = base_img.copy()
    draw = ImageDraw.Draw(updated)
    font = _load_font(20)
    w, h = updated.size
    box = (260, min(h - 90, 260), min(w - 20, 520), min(h - 20, 320))
    draw.rounded_rectangle(box, radius=8, fill=(42, 118, 76), outline=(140, 230, 175), width=2)
    draw.text((box[0] + 14, box[1] + 16), "Updated Status", fill=(250, 252, 250), font=font)
    return updated


def generate_scroll_pair(
    base_img: Image.Image,
    *,
    dy: int = -42,
    chrome_px: int = 68,
) -> tuple[Image.Image, Image.Image]:
    """Return (before, after) pair with repeating interior text scrolled vertically by dy."""
    import numpy as np

    _w, h = base_img.size
    before = base_img.copy()
    draw = ImageDraw.Draw(before)
    font = _load_font(20)
    for row in range(18):
        y = chrome_px + 24 + row * 40
        if y + 28 < h - 40:
            draw.text(
                (250, y),
                f"Row {row:02d} status: ready token=abc{row:02d}  path=/home/user/projects/omarchy-automation/file_{row:02d}.py",
                fill=(224, 230, 238),
                font=font,
            )

    prev_arr = np.asarray(before)
    curr_arr = prev_arr.copy()
    if dy < 0:
        curr_arr[chrome_px : h + dy, :] = prev_arr[chrome_px - dy : h, :]
        curr_arr[h + dy : h, :] = (28, 32, 38)
    else:
        curr_arr[chrome_px + dy : h, :] = prev_arr[chrome_px : h - dy, :]
        curr_arr[chrome_px : chrome_px + dy, :] = (28, 32, 38)
    after = Image.fromarray(curr_arr, mode="RGB")
    ImageDraw.Draw(after).text((250, h - 34 if dy < 0 else chrome_px + 8), "New scrolled line", fill=(240, 245, 250), font=font)
    return before, after


def load_local_cache_pack(manifest_path: Path, cache_dir: Path) -> list[GroundingCase]:
    """Load locally cached real screenshots verified against committed manifest.jsonl SHA256s."""
    if not manifest_path.is_file() or not cache_dir.is_dir():
        return []
    cases: list[GroundingCase] = []
    for raw_line in manifest_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        item: dict[str, Any] = json.loads(line)
        if item.get("template"):
            continue
        img_path = cache_dir / str(item["filename"])
        if not img_path.is_file():
            continue
        expected_sha = str(item.get("sha256", "")).strip().lower()
        if expected_sha and sha256_file(img_path).lower() != expected_sha:
            continue
        targets = [
            GroundTruthTarget(
                label=str(t.get("label", "")),
                kind=str(t.get("kind", "clickable_text")),
                box=tuple(int(v) for v in t["box"]),  # type: ignore[arg-type]
            )
            for t in item.get("targets", [])
        ]
        with Image.open(img_path) as handle:
            cases.append(
                GroundingCase(
                    case_id=str(item["id"]),
                    source="real_cache",
                    image=handle.convert("RGB"),
                    targets=targets,
                )
            )
    return cases
