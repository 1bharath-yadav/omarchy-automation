# Omarchy Automation — Project Design Principles

## Core Goal: Maximum Capability, Minimum Agent Bandwidth
Increase what `omarchy-automation` can do on the desktop while shrinking the token, turn, and language overhead between the tool and the controlling AI agent.

1. **Absorb complexity into the tool, not the prompt:** Give agents high-leverage primitives (`oa` alias, target IDs, `A1..H8` cells, `oa workspace`/`oa window`, `--crop-only`, normalized batch scripts, SVG/shape drawing, automatic focus/rollback) instead of forcing them to emit raw `hyprctl` calls or raw screen coordinates.
2. **AXI-first, low-token communication:** Default to compact TOON output with minimal fields, pre-computed state (counts, neighbor context, next-step hints), definitive empty/no-op states, and self-correcting stdout errors (`exit 0` ok/no-op, `1` runtime error, `2` usage error). Never invoke raw `hyprctl` or leak compositor noise.
3. **Deterministic contracts over guesswork:** Prefer explicit coordinate anchors, window/bounds verification, reproducible trajectories, native `omarchy` routes, and atomic cleanup (`Escape` + `Ctrl+Z` rollback, clipboard save/restore) over brittle heuristics or probabilistic pixel clicking.
4. **CLI-only, modular scripts:** Keep the surface CLI-only (no MCP bloat), honor `< 200-500` line module limits and local hardware rules in `~/.agents/AGENTS.md`, and keep every non-trivial behavior covered by automated tests.
5. **Sync plugin updates:** Whenever `ui/omarchy-shell-plugin/` changes, run `./ui/omarchy-shell-plugin/sync.sh` so the `archer.oa-hud` symlink stays valid and `omarchy-shell` reloads QML code (`reloadConfig` alone does not reload QML).
