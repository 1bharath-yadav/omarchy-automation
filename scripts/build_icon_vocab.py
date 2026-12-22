"""One-shot offline builder for SigLIP 2 zero-shot UI icon text embeddings (`vocab_emb.npy`).

Run with:
  uv run --no-project --python 3.13 --with 'tokenizers<1.0' --with onnxruntime --with numpy scripts/build_icon_vocab.py
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from icon_vocab import PROMPT_TEMPLATES, UI_ICON_LABELS


def default_siglip_dir() -> Path:
    data_home = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share"))
    return data_home / "omarchy-automation" / "models" / "siglip2_icon"


def _l2_normalize(arr: np.ndarray) -> np.ndarray:
    norms = np.linalg.norm(arr, axis=-1, keepdims=True)
    return arr / np.maximum(norms, 1e-8)


def _extract_text_embeds(outputs: list[np.ndarray]) -> np.ndarray:
    # SigLIP text ONNX exports return [text_embeds, last_hidden_state] or [pooler_output].
    for out in outputs:
        arr = np.asarray(out, dtype=np.float32)
        if arr.ndim == 2:
            return arr
    raise RuntimeError(f"no 2D text embedding output found; got {[np.asarray(o).shape for o in outputs]}")


def build_vocab_embeddings(
    model_dir: Path | None = None,
    *,
    text_onnx_name: str = "onnx/text_model_fp16.onnx",
    max_length: int = 64,
    batch_size: int = 32,
) -> tuple[Path, Path]:
    import onnxruntime as ort
    from tokenizers import Tokenizer

    target = model_dir or default_siglip_dir()
    tok_path = target / "tokenizer.json"
    text_path = target / text_onnx_name
    if not tok_path.is_file():
        raise FileNotFoundError(f"missing tokenizer: {tok_path}")
    if not text_path.is_file():
        raise FileNotFoundError(f"missing text ONNX: {text_path}")

    tok = Tokenizer.from_file(str(tok_path))
    sess = ort.InferenceSession(str(text_path), providers=["CPUExecutionProvider"])
    input_names = [inp.name for inp in sess.get_inputs()]
    expects_mask = "attention_mask" in input_names

    # Build flat list of (label_idx, prompt_text) across all templates.
    prompts: list[str] = []
    owners: list[int] = []
    for idx, label in enumerate(UI_ICON_LABELS):
        for tmpl in PROMPT_TEMPLATES:
            prompts.append(tmpl.format(label=label.lower()))
            owners.append(idx)

    all_vecs: list[np.ndarray] = []
    for start in range(0, len(prompts), batch_size):
        chunk = prompts[start : start + batch_size]
        encs = [tok.encode(text) for text in chunk]
        ids = np.zeros((len(encs), max_length), dtype=np.int64)
        masks = np.zeros((len(encs), max_length), dtype=np.int64)
        for row_i, enc in enumerate(encs):
            seq = enc.ids[:max_length]
            ids[row_i, : len(seq)] = seq
            masks[row_i, : len(seq)] = 1
        feed: dict[str, np.ndarray] = {"input_ids": ids}
        if expects_mask:
            feed["attention_mask"] = masks
        outs = sess.run(None, feed)
        all_vecs.append(_extract_text_embeds(outs))

    flat = _l2_normalize(np.concatenate(all_vecs, axis=0))
    dim = flat.shape[1]
    grouped = np.zeros((len(UI_ICON_LABELS), dim), dtype=np.float32)
    counts = np.zeros((len(UI_ICON_LABELS), 1), dtype=np.float32)
    for vec, owner in zip(flat, owners, strict=True):
        grouped[owner] += vec
        counts[owner, 0] += 1.0
    averaged = _l2_normalize(grouped / np.maximum(counts, 1.0)).astype(np.float32)

    emb_path = target / "vocab_emb.npy"
    meta_path = target / "vocab_meta.json"
    np.save(emb_path, averaged)
    meta = {
        "model": "onnx-community/siglip2-base-patch16-224-ONNX",
        "text_onnx": text_onnx_name,
        "labels": list(UI_ICON_LABELS),
        "templates": list(PROMPT_TEMPLATES),
        "embedding_dim": int(dim),
        "count": len(UI_ICON_LABELS),
    }
    meta_path.write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
    return emb_path, meta_path


def main() -> int:
    emb_path, meta_path = build_vocab_embeddings()
    arr = np.load(emb_path)
    print(f"wrote {emb_path} shape={arr.shape} dtype={arr.dtype} ({emb_path.stat().st_size // 1024} KB)")
    print(f"wrote {meta_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
