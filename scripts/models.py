"""Model provisioning, checksum verification, and OpenVINO IR export (omniparser_v2_icon default, icon_detect_v3 fallback)."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

HF_REPO = "microsoft/OmniParser-v2.0"
HF_REVISION = "refs/pr/37"
PT_SUBPATH = "icon_detect_v3/model.pt"
LICENSE_SUBPATH = "icon_detect_v3/LICENSE"
YOLO_REPO_URL = "https://github.com/MultimediaTechLab/YOLO.git"


class ModelError(RuntimeError):
    """Raised when model download, checksum verification, or export fails."""


def default_models_dir() -> Path:
    override = os.environ.get("OMARCHY_AUTOMATION_DETECTOR_DIR")
    if override:
        return Path(override).expanduser()
    data_home = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share"))
    models_root = data_home / "omarchy-automation" / "models"
    v2_dir = models_root / "omniparser_v2_icon"
    if (v2_dir / "manifest.json").is_file():
        return v2_dir
    return models_root / "icon_detect_v3"


def default_cache_dir() -> Path:
    cache_home = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache"))
    return cache_home / "omarchy-automation" / "ov_cache"


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def verify_manifest(model_dir: Path) -> dict[str, Any]:
    """Validate that required OpenVINO IR files and recorded SHA-256 digests match."""
    manifest_path = model_dir / "manifest.json"
    if not manifest_path.is_file():
        raise ModelError(f"missing model manifest: {manifest_path}")
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ModelError(f"corrupt model manifest: {manifest_path}") from exc

    hashes = manifest.get("sha256")
    if not isinstance(hashes, dict):
        raise ModelError("manifest missing sha256 map")

    for name in ("model.xml", "model.bin"):
        target = model_dir / name
        if not target.is_file():
            raise ModelError(f"missing OpenVINO artifact: {target}")
        expected = hashes.get(name)
        if not expected or sha256_file(target) != expected:
            raise ModelError(f"checksum mismatch for {target}")
    return manifest


def export_onnx_to_openvino(
    onnx_path: Path,
    out_dir: Path,
    *,
    compress_to_fp16: bool = True,
) -> tuple[Path, Path]:
    """Convert an ONNX graph to OpenVINO IR (model.xml + model.bin)."""
    try:
        import openvino as ov
    except ImportError as exc:
        raise ModelError("openvino is not installed; run `uv sync --group daemon`") from exc

    out_dir.mkdir(parents=True, exist_ok=True)
    xml_path = out_dir / "model.xml"
    bin_path = out_dir / "model.bin"
    model = ov.convert_model(str(onnx_path))
    ov.save_model(model, str(xml_path), compress_to_fp16=compress_to_fp16)
    return xml_path, bin_path


def _write_manifest(dest_dir: Path, source: str, extra: dict[str, Any] | None = None) -> dict[str, Any]:
    files = [name for name in ("model.xml", "model.bin", "model.onnx", "model.pt", "LICENSE") if (dest_dir / name).is_file()]
    manifest: dict[str, Any] = {
        "repo": HF_REPO,
        "revision": HF_REVISION,
        "source": source,
        "imgsz": 640,
        "sha256": {name: sha256_file(dest_dir / name) for name in files},
    }
    if extra:
        manifest.update(extra)
    (dest_dir / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest


def install_from_dir(src_dir: Path, dest_dir: Path | None = None) -> dict[str, Any]:
    """Install pre-exported OpenVINO IR or ONNX weights from a local directory."""
    target_dir = dest_dir or default_models_dir()
    if not src_dir.is_dir():
        raise ModelError(f"source model directory does not exist: {src_dir}")
    target_dir.mkdir(parents=True, exist_ok=True)

    if (src_dir / "model.xml").is_file() and (src_dir / "model.bin").is_file():
        for name in ("model.xml", "model.bin", "LICENSE"):
            src = src_dir / name
            if src.is_file():
                shutil.copy2(src, target_dir / name)
        return _write_manifest(target_dir, f"local-ir:{src_dir}")

    onnx_src = src_dir / "model.onnx"
    if onnx_src.is_file():
        shutil.copy2(onnx_src, target_dir / "model.onnx")
        if (src_dir / "LICENSE").is_file():
            shutil.copy2(src_dir / "LICENSE", target_dir / "LICENSE")
        export_onnx_to_openvino(target_dir / "model.onnx", target_dir, compress_to_fp16=True)
        return _write_manifest(target_dir, f"local-onnx:{src_dir}")

    raise ModelError(f"expected model.xml+model.bin or model.onnx in {src_dir}")


def _export_pt_to_openvino(pt_path: Path, out_dir: Path, imgsz: int = 640) -> None:
    """Convert TorchScript icon_detect_v3/model.pt directly to OpenVINO FP16 IR via CPU torch."""
    script = (
        "import sys, torch, openvino as ov\n"
        "pt, xml_out, size = sys.argv[1], sys.argv[2], int(sys.argv[3])\n"
        "m = torch.jit.load(pt, map_location='cpu').eval()\n"
        "ov_model = ov.convert_model(m, example_input=torch.zeros(1, 3, size, size))\n"
        "ov.save_model(ov_model, xml_out, compress_to_fp16=True)\n"
    )
    cmd = [
        "uv",
        "run",
        "--no-project",
        "--python",
        "3.12",
        "--index",
        "https://download.pytorch.org/whl/cpu",
        "--with",
        "torch==2.7.1",
        "--with",
        "openvino",
        "python",
        "-c",
        script,
        str(pt_path),
        str(out_dir / "model.xml"),
        str(imgsz),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0 or not (out_dir / "model.xml").is_file() or not (out_dir / "model.bin").is_file():
        raise ModelError(f"TorchScript -> OpenVINO export failed: {proc.stderr.strip() or proc.stdout.strip()}")


def provision_icon_detect_v3(
    dest_dir: Path | None = None,
    *,
    from_dir: Path | None = None,
    expected_pt_sha256: str | None = None,
    imgsz: int = 640,
) -> dict[str, Any]:
    """Download/verify icon_detect_v3 (PR #37) and export OpenVINO FP16 IR weights."""
    target_dir = dest_dir or default_models_dir()
    if from_dir is not None:
        return install_from_dir(from_dir, target_dir)

    try:
        from huggingface_hub import hf_hub_download
    except ImportError as exc:
        raise ModelError("huggingface-hub missing; run `uv sync --group daemon --group export`") from exc

    target_dir.mkdir(parents=True, exist_ok=True)
    pt_cached = Path(hf_hub_download(repo_id=HF_REPO, filename=PT_SUBPATH, revision=HF_REVISION))
    lic_cached = Path(hf_hub_download(repo_id=HF_REPO, filename=LICENSE_SUBPATH, revision=HF_REVISION))
    actual_sha = sha256_file(pt_cached)
    if expected_pt_sha256 and actual_sha != expected_pt_sha256:
        raise ModelError(f"checksum mismatch for {PT_SUBPATH}: got {actual_sha}, expected {expected_pt_sha256}")

    pt_dest = target_dir / "model.pt"
    shutil.copy2(pt_cached, pt_dest)
    shutil.copy2(lic_cached, target_dir / "LICENSE")
    _export_pt_to_openvino(pt_dest, target_dir, imgsz=imgsz)
    return _write_manifest(target_dir, f"hf:{HF_REPO}@{HF_REVISION}", {"pt_sha256": actual_sha})


def model_status(model_dir: Path | None = None) -> dict[str, Any]:
    target_dir = model_dir or default_models_dir()
    try:
        manifest = verify_manifest(target_dir)
        return {"ready": True, "dir": str(target_dir), "manifest": manifest}
    except ModelError as exc:
        return {"ready": False, "dir": str(target_dir), "reason": str(exc)}
