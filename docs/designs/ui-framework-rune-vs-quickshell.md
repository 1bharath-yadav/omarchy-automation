# UI Framework Evaluation: `anomalyco/rune` vs. Quickshell (`omarchy-hud`)

*   **Author:** 1bharath-yadav
*   **Date:** 2026-12-22
*   **Decision:** Keep Quickshell (`omarchy-hud`) for the Omarchy/Hyprland desktop UI; defer `anomalyco/rune`.

## Summary

We evaluated replacing [omarchy-hud](/home/archer/projects/omarchy-hud) (Quickshell/Qt Quick QML plugin running inside the existing Omarchy shell) with [anomalyco/rune](https://github.com/anomalyco/rune) (MIT-licensed, pre-release Rust GPU-rendered UI framework on `dev`).

For a Hyprland/Omarchy-native HUD, voice status surface, and settings panel on this hardware (`i5-13500H`, Intel Iris Xe, `16 GB` shared RAM), **Quickshell provides stronger Wayland layer-shell control, lower idle memory cost, and faster iteration** than Rune. Rune is pre-release (`dev`-branch only) and only pays off if we later need a standalone cross-platform app, headless PNG agent self-verification, or custom high-throughput GPU views.

## Verified Evidence

*   **Existing `omarchy-hud`:** `1,484` QML lines across 6 files, already hosted inside running `quickshell` (`PID 1711`, `~411 MB` RSS shared with the Omarchy shell). `AgentHud.qml` already configures `PanelWindow`, `WlrLayer.Overlay`, `WlrKeyboardFocus`, `ExclusionMode.Ignore`, `WlrLayershell.namespace: "omarchy-hud"`, and dynamic `mask: Region { item: hitbox }`.
*   **`anomalyco/rune` repo state (checked 2026-12-22):** `13,575` stars, MIT license, active `dev` branch pushed `2026-12-21`, no stable release, PRs disabled (must pin an exact `dev` commit `rev`). Local toolchain has `rustc 1.100.1` + `cargo`.
*   **Sources:** GitHub API/README/`crates/rune-host/src/overlay.rs`, `omarchy-hud` source inspection, and Google AI Mode (`Neon • Deeper analysis`).

## Capability Comparison

| Capability | Quickshell (`omarchy-hud`) | `anomalyco/rune` (`dev` branch) | Better Fit |
| :--- | :--- | :--- | :--- |
| `wlr-layer-shell` (layer, anchors, margins, exclusion) | First-class `PanelWindow` + `WlrLayershell` | `App::overlay` (focused on floating pills rather than docked panels) | Quickshell |
| Dynamic click-through input masks | Live `mask: Region { item: hitbox }` bound to QML items | Outside-press catchers with subtracted holes; more boilerplate for per-widget dynamic masks | Quickshell |
| Keyboard interactivity (`None`/`OnDemand`/`Exclusive`) | `WlrKeyboardFocus` | `KeyPolicy` | Tie |
| Hyprland `layerrule` & IPC | Native namespace + built-in `Quickshell.Hyprland` IPC | Namespace only; no native Hyprland IPC; Linux backdrop materials fall back to tints | Quickshell |
| Out-of-the-box visual polish & motion | Qt RHI `ShaderEffect`, `MultiEffect`, `SpringAnimation`, `Behavior` (requires custom styling) | `rune-kit` components, layout-driven analytic springs, `rune-fx` shaders | Rune |
| Multi-window / settings panel | `FloatingWindow` / `Window` shares live in-process QML state | `App::run_windows` + `rune-kit` | Tie (Rune has more default polish) |
| Agent headless verification | Requires live compositor/screenshot | Built-in `--snap out.png`, element-tree dump, and scripted input replay | Rune |
| Iteration speed | Instant QML hot-reload on save | Rust compile/link cycles (`dev` API churns daily) | Quickshell |

## Disk Size vs. Runtime Memory (`16 GB` Shared Iris Xe)

*   **Disk binary size (Rune):** On macOS (Metal backend), Rune's `settings` example is `10.9 MB` (`9.3 MB` stripped, including `1.2 MB` fonts). On Linux (`wgpu`/Vulkan, HarfRust, skrifa, Taffy, `rune-kit`), a default `--release` build is likely `~15–25 MB`, plausibly `~10–15 MB` with `strip = true`, `lto = true`, `codegen-units = 1`, `opt-level = "z"` (excluding heavy crates like `rune-mermaid`/`rune-highlights`; full `opencode-rune` Linux bundles are `165–201 MB`). *(Linux exact size unmeasured.)*
*   **Runtime memory (the real constraint):**
    *   **Standalone Rune process:** Opens a separate Vulkan device, swapchain, and R8 glyph atlas on shared Iris Xe RAM (`~60–150 MB+` estimated combined RSS + `drm-resident` per persistent process; exact ANV figure unmeasured).
    *   **Quickshell plugin (`omarchy-hud`):** `0` extra daemons and `0` extra GPU/Vulkan driver contexts; incremental QML overhead is roughly `~5–25 MB` inside the already-running Omarchy shell.

## When to Revisit Rune

Re-evaluate `anomalyco/rune` (or Slint/Iced) only if one of these requirements becomes hard:

1.  Cross-platform distribution (macOS, Windows, or non-Hyprland Linux desktops) or zero dependency on Qt6/Quickshell.
2.  Autonomous coding-agent UI loops requiring headless `--snap` PNG and element-tree checks without a live display server.
3.  High-throughput custom GPU views (dense virtualized diffs/logs, zero-copy dmabuf video tiles, custom SDF canvases) that hit QML/JS binding limits.
