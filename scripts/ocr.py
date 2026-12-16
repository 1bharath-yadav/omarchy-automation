"""OCR pipeline using privacy-masked captures and Tesseract TSV parsing."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import tempfile
from typing import Any, Optional

from _console import console
import screen


def parse_tesseract_tsv(tsv_text: str) -> list[dict[str, Any]]:
    """Parse ``tesseract ... tsv`` output preserving ``left = 0`` / ``top = 0``."""
    lines = tsv_text.splitlines()
    if len(lines) < 2:
        return []
    header = lines[0].split("\t")
    idx = {name: i for i, name in enumerate(header)}
    rows: list[dict[str, Any]] = []
    for line in lines[1:]:
        cols = line.split("\t")
        if len(cols) < len(header):
            continue
        word = cols[idx["text"]].strip() if "text" in idx else ""
        if not word:
            continue
        left = int(cols[idx["left"]]) if "left" in idx and cols[idx["left"]] != "" else None
        top = int(cols[idx["top"]]) if "top" in idx and cols[idx["top"]] != "" else None
        width = int(cols[idx["width"]]) if "width" in idx and cols[idx["width"]] != "" else None
        height = int(cols[idx["height"]]) if "height" in idx and cols[idx["height"]] != "" else None
        conf_raw = cols[idx["conf"]] if "conf" in idx else "0"
        conf = float(conf_raw) if conf_raw not in ("", "-1") else -1.0
        rows.append({
            "text": word,
            "conf": conf,
            "x": left if left is not None else 0,
            "y": top if top is not None else 0,
            "w": width if width is not None else 0,
            "h": height if height is not None else 0,
        })
    return rows


def _capture_ocr_source(
    source: str,
    tmp_dst: Path,
    file: str | None = None,
    window: str | None = None,
    region: str | None = None,
    window_epochs: dict[str, int] | None = None,
) -> tuple[Optional[Path], dict[str, Any]]:
    if source == "file":
        if not file:
            return None, {"ok": False, "code": "usage_error", "reason": "--file is required when source is 'file'"}
        return Path(file), {"ok": True}

    if source == "clipboard":
        res = subprocess.run(["wl-paste"], capture_output=True)
        if res.returncode != 0 or not res.stdout:
            return None, {"ok": False, "code": "clipboard_empty", "reason": "clipboard contains no image data"}
        return None, {"ok": True, "stdin_bytes": res.stdout}

    if source in ("region", "active", "monitor", "fullscreen"):
        cap = screen.capture_frame(
            mode=source,
            output=str(tmp_dst),
            window=window,
            region=region,
            window_epochs=window_epochs,
        )
        if not cap.get("ok"):
            return None, cap
        return Path(cap["path"]), cap

    return None, {"ok": False, "code": "usage_error", "reason": f"unknown OCR source: {source}"}


def run_ocr_structured(
    source: str = "region",
    file: str | None = None,
    boxes: bool = False,
    window: str | None = None,
    region: str | None = None,
    window_epochs: dict[str, int] | None = None,
) -> dict[str, Any]:
    """Run privacy-masked Tesseract OCR and return structured text or box rows."""
    with tempfile.TemporaryDirectory(prefix="linux-automation-ocr-") as tmpdir:
        os.chmod(tmpdir, 0o700)
        tmp_img = Path(tmpdir) / "capture.png"
        try:
            img, cap_meta = _capture_ocr_source(
                source, tmp_img, file=file, window=window, region=region, window_epochs=window_epochs
            )
        except Exception as e:
            return {"ok": False, "code": "capture_error", "reason": str(e)}

        stdin_bytes = cap_meta.get("stdin_bytes")
        if stdin_bytes is not None:
            cmd = ["tesseract", "stdin", "stdout", "--oem", "1", "tsv"] if boxes else ["tesseract", "stdin", "stdout", "--oem", "1"]
            raw_res = subprocess.run(cmd, input=stdin_bytes, capture_output=True)
            res = subprocess.CompletedProcess(
                cmd,
                raw_res.returncode,
                raw_res.stdout.decode("utf-8", errors="replace"),
                raw_res.stderr.decode("utf-8", errors="replace"),
            )
        else:
            if not img or not img.exists() or img.stat().st_size == 0:
                if not cap_meta.get("ok", True):
                    return cap_meta
                return {"ok": False, "code": "capture_error", "reason": "image source invalid or capture cancelled"}

            cmd = ["tesseract", str(img), "stdout", "--oem", "1", "tsv"] if boxes else ["tesseract", str(img), "stdout", "--oem", "1"]
            res = subprocess.run(cmd, capture_output=True, text=True)
        if res.returncode != 0:
            return {"ok": False, "code": "ocr_error", "reason": res.stderr.strip() or "tesseract failed"}

        if boxes:
            words = parse_tesseract_tsv(res.stdout)
            return {
                "ok": True,
                "boxes": words,
                "count": len(words),
                "redacted_count": cap_meta.get("redacted_count", 0),
                "logical_bounds": cap_meta.get("logical_bounds"),
            }

        return {
            "ok": True,
            "text": res.stdout.strip(),
            "redacted_count": cap_meta.get("redacted_count", 0),
            "logical_bounds": cap_meta.get("logical_bounds"),
        }


def run_ocr(source: str = "region", file: str | None = None, boxes: bool = False) -> str:
    """Backward-compatible wrapper returning plain/TSV string."""
    res = run_ocr_structured(source=source, file=file, boxes=boxes)
    if not res.get("ok"):
        console.print(res.get("reason", "OCR failed"))
        return ""
    if boxes:
        rows = res.get("boxes") or []
        return "\n".join(f"{r['x']},{r['y']},{r['w']},{r['h']}\t{r['conf']}\t{r['text']}" for r in rows)
    return str(res.get("text", ""))
