# Omarchy Automation Benchmarks

Generated automatically from `benchmarks/results/baselines/*.json` via `uv run python benchmarks/compare.py --render-docs`. See [benchmarks/README.md](../benchmarks/README.md) for how to run benchmarks and promote baselines.

No committed baselines yet. Run Tier 1 or Tier 2 on AC power and promote with `compare.py --update-baseline`.

## SigLIP 2 Base Icon Classifier (`onnx-community/siglip2-base-patch16-224-ONNX`)

Measured on Intel Core i5-13500H / Intel Iris Xe (`OpenVINO AUTO:GPU,CPU`, static `batch_size=8`, 16 GenOffice Whiteboard left-toolbar icons):

| Variant | Compile | Batch-16 Inference | Peak RSS | Status |
| --- | --- | --- | --- | --- |
| `onnx/vision_model_fp16.onnx` | `1095.7 ms` | `1403.3 ms` cold (`87.7 ms/icon`); `~330.5 ms` warm (`20.6 ms/icon`) | `1748.3 MB` | Active default |
| `onnx/vision_model_int8.onnx` | `2010.7 ms` | Timed out at `300 s` on first OpenVINO inference | — | Deleted (`91 MB`) |
| `onnx/text_model_fp16.onnx` | Offline only | Used once to build `vocab_emb.npy` (`648 KB`, `216 × 768`) | — | Deleted (`539 MB`) |

Raw cosine top-1 margins on monochrome icons were `0.000–0.007`; vocab-mean-centered scoring (`l2(vocab - vocab.mean(0))`) widened median gap `~4×` (`0.003` → `0.011`) and is enabled in `scripts/icon_classifier.py`. Model directory size after cleanup: `211 MB`.
