# Real-World Desktop Automation Use Cases (Skydive Benchmark Matrix)

Benchmarked real-world scenarios for `omarchy-automation` designed to match or beat OpenAI Skydive on local accuracy, privacy, visual intent (`Wayscriber`), and human takeover (`Esc`x2 / `omarchy-hud` steering)—especially where AT-SPI2 and browser DOM trees fail (Canvas, Electron, WebGL, Wayland quirks, multi-app workflows).

> Benchmark columns are filled only from verified local runs (`Time Taken`, `Perception p50`, `Peak RSS`, `Steps`, `Gates Triggered`). Scenarios marked `Pending` have not yet been benchmarked end-to-end.

## Summary Ledger

- **Total Scenarios:** 24 (`21` tested & verified passing across Batches 1–5 + polish re-verification: `21` Pass, `0` Partial; `3` Skipped due to missing optional apps)
- **Target Hardware Profile:** `Intel Core i5-13500H` + `Iris Xe` (`16 GB` RAM), `Arch Linux` + `Hyprland` (`1920x1080`, `scale = 1.25`), `OpenVINO AUTO:GPU,CPU`
- **Reference Harness:** [benchmarks/README.md](./benchmarks/README.md) | [docs/benchmarks.md](./docs/benchmarks.md)

---

## 1. Coding & Dev Workflows

| ID | Use Case | Why AT-SPI / DOM Fails | Key Primitives | Status | Time Taken | Perception p50 | Peak RSS | Steps | Gates Triggered |
| --- | --- | --- | --- | --- | ---: | ---: | ---: | ---: | --- |
| `UC-01` | **Visual CSS / Layout Regression Loop** — Open local dev server in Chrome, spot layout overlap, edit CSS in terminal/editor, reload, verify visually | Computed layout overlaps and visual clipping are absent from raw DOM nodes | `omarchy launch or focus`, `observe --ascii`, `dirty_crops`, `act press --key "Ctrl+r"` | Pass (battery) | `7.63s` | `1241–1347ms` (`159–163ms` cached; `6` tiles dirty) | `1126.4 MB` | 7 | None |
| `UC-02` | **Profiler & Flamegraph Inspection** — Read Chrome DevTools waterfall or `perf` flamegraph canvas and summarize top bottleneck | Flamegraphs and timeline waterfalls render onto `<canvas>` with zero accessible children | `observe --crop`, `act drag`, `act scroll` | Pass (AC, Canvas) | `37.57s` | `~3500ms` (`2682ms` click; `223ms` `--crop-only`) | `444.2 MiB` | 5 | None |
| `UC-03` | **GUI Dev-Tool Configuration** — Configure `Postman`, `DBeaver`, or `Wireshark` filters via UI without hunting undocumented config files | Electron/Qt toolbars and custom canvas tables expose incomplete or unlabeled nodes | `observe --find`, `act click`, `act type` | Skipped (app not installed) | — | — | — | — | — |
| `UC-04` | **Annotated PR Visual Review** — Open staging UI, circle bug with Wayscriber, capture screenshot, and attach to PR comment | Requires drawing visual intent directly over live rendered pixels | `annotate run --stdin`, `observe --crop-only --with-overlays`, `act paste` | Pass (AC, `--with-overlays`) | `44.79s` (`re-verified`) | `664–2370ms` (`59.1ms` daemon / `258ms` wall `--crop-only --with-overlays`) | `429.1 MiB` | 9 | None (Wayscriber excluded from default `observe`) |

---

## 2. Spreadsheets & Office

| ID | Use Case | Why AT-SPI / DOM Fails | Key Primitives | Status | Time Taken | Perception p50 | Peak RSS | Steps | Gates Triggered |
| --- | --- | --- | --- | --- | ---: | ---: | ---: | ---: | --- |
| `UC-05` | **PDF-to-Spreadsheet Reconciliation** — Tile invoice PDF (`Zathura`/`Evince`) beside `LibreOffice Calc`, match line items, highlight mismatches | Scanned/vector PDFs and Calc grid cells need visual row-to-row verification | `windows`, `observe --region`, `act paste`, `annotate box` | Pass (AC, GenOffice) | `70.69s` | `2647ms` (`168ms` cached; `169ms` `--crop-only`) | `440.0 MiB` | 10 | None (GenOffice unsaved modal) |
| `UC-06` | **Pivot Table & Formula Generation** — Clean CSV rows in `LibreOffice Calc`, insert `=SUM(...)` / pivot table, verify chart visually | Formula bar vs. cell focus requires `F2`/Name Box grounding and chart image checks | `act run --stdin`, `act paste`, `observe --wait-change` | Pass (AC, GenOffice) | `54.71s` | `1834ms` (`1` `dirty_crops`; `163ms` `--crop-only`) | `491.4 MiB` | 8 | None (GenOffice unsaved modal) |
| `UC-07` | **Slide Deck Alignment Cleanup** — Fix overlapping text boxes and misaligned graphics in `LibreOffice Impress` or `Figma` | Canvas slide editors render shapes visually without geometric overlap rules in AT-SPI | `observe --ascii`, `act drag --speed deliberate`, `observe --crop` | Pass (AC, GenOffice) | `58.22s` | `2587–3066ms` (`4` `dirty_crops`; `191ms` `--crop-only`) | `440.4 MiB` | 7 | None (GenOffice unsaved modal) |
| `UC-08` | **Gated Document Export** — Apply print layout, verify page breaks visually, pause at Safety Gate before overwriting final PDF | Overwriting/exporting deliverable files is destructive and must confirm with user | `observe --until-stable`, `act click` (Safety Gate confirm) | Pass (AC, fail-closed) | `42.14s` (`30.05s` timeout) | `2185ms` (`236ms` `--crop-only`) | `518.6 MiB` | 4 | Safety Gate (`delete` -> `cancelled_by_user`) |

---

## 3. Browser Research & Web Ops

| ID | Use Case | Why AT-SPI / DOM Fails | Key Primitives | Status | Time Taken | Perception p50 | Peak RSS | Steps | Gates Triggered |
| --- | --- | --- | --- | --- | ---: | ---: | ---: | ---: | --- |
| `UC-09` | **Multi-Tab Spec Comparison** — Extract pricing and specs from 5+ JS-heavy vendor tabs into a local Markdown comparison table | Dynamic tabs, collapsible pricing toggles, and cookie modals block simple scraping | `observe --find`, `act click`, `act scroll`, `omarchy clipboard` | Pass (AC) | `58.46s` | `1658–2207ms` (`219ms` `--crop-only`) | `476.1 MiB` | 14 | None |
| `UC-10` | **Canvas / WebGL App Interaction** — Navigate `Miro`, `Excalidraw`, `Grafana` panels, or interactive maps via pure vision | WebGL/Canvas surfaces emit opaque single `<canvas>` elements to DOM/AT-SPI | `observe --crop`, `act click --cell`, `act drag` | Pass (AC, HTML5 Canvas) | `32.87s` | `1363–1425ms` (`187ms` cached; `159ms` `--crop-only`) | `491.6 MiB` | 7 | None |
| `UC-11` | **Gated SaaS Admin Ops** — Rotate an API key, export billing CSV, or edit DNS records in a cloud console behind confirmation | Triggering `delete`/`send`/`submit` in live consoles requires hard execution-layer gates | `observe --find`, `act click` (Safety Gate + Wayscriber reticle) | Pass (AC, OCR-merged Gate) | `11s+` (`re-verified`) | `772.6ms` (`1` `dirty_crops`) | `429.1 MiB` | 3 | `Rotate/DeleteAPlKey` -> Safety Gate (`delete` -> `confirm_allow`) |
| `UC-12` | **Paginated Docs & Figure Extraction** — Browse multi-page PDF/web documentation, inspect diagrams, compile local cited notes | Diagrams and embedded tables inside PDFs are image regions requiring OCR + crop | `act scroll`, `observe --crop`, `observe --wait-text` | Pass (AC) | `30.66s` | `2289–3365ms` (`213ms` `--crop-only`) | `461.5 MiB` | 6 | None |

---

## 4. Media, Design & Diagrams

| ID | Use Case | Why AT-SPI / DOM Fails | Key Primitives | Status | Time Taken | Perception p50 | Peak RSS | Steps | Gates Triggered |
| --- | --- | --- | --- | --- | ---: | ---: | ---: | ---: | --- |
| `UC-13` | **Excalidraw / draw.io Diagramming** — Sketch an architecture diagram by placing boxes, typing labels, and dragging connectors | Pure 2D canvas tools lack individual node handles in accessibility trees | `annotate run --stdin`, `act drag --speed balanced`, `act type` | Pass (AC, Canvas + Wayscriber) | `45.94s` (`re-verified`) | `842–4098ms` (`43.1ms` daemon / `240ms` wall `--crop-only --with-overlays`) | `429.1 MiB` | 10 | None (yellow style + `"RPC flow"` verified) |
| `UC-14` | **GIMP / Inkscape Quick Edits** — Crop a screenshot, draw callout arrows, and export compressed PNG for docs | Tool palettes and canvas handles rely on icon geometry (`YOLOv9-E` + `dHash`) | `observe --crop`, `icon_cache`, `act drag`, `act press` | Skipped (app not installed) | — | — | — | — | — |
| `UC-15` | **Kdenlive / Blender UI Navigation** — Adjust non-AT-SPI timeline trims, shader sliders, or render settings | Custom OpenGL/Qt viewports expose zero usable accessibility coordinates | `observe --ascii`, `act drag --speed deliberate`, `act scroll` | Pass (AC, Blender 5.3) | `29.87s` | `1188–3579ms` (`209ms` `--crop-only`) | `494.9 MiB` | 5 | None |
| `UC-16` | **OBS Studio Scene & Audio Check** — Switch scenes, verify live audio meter bars visually, and toggle sources | Live VU meter movement and preview framing can only be verified visually | `observe --wait-change`, `dirty_crops`, `act click` | Pass (AC, OBS) | `38.49s` | `2385–2735ms` (`3` `dirty_crops`; `231ms` `--crop-only`) | `471.2 MiB` | 6 | None |

---

## 5. Linux Sysadmin & Hyprland Control

| ID | Use Case | Why AT-SPI / DOM Fails | Key Primitives | Status | Time Taken | Perception p50 | Peak RSS | Steps | Gates Triggered |
| --- | --- | --- | --- | --- | ---: | ---: | ---: | ---: | --- |
| `UC-17` | **PipeWire Visual Patchbay Routing** — Drag audio node cables between sinks and sources in `qpwgraph` or `helvum` | Node graph patchbays are custom bezier canvases impossible to wire via AT-SPI | `observe --crop`, `act drag --from ... --to ...` | Skipped (app not installed) | — | — | — | — | — |
| `UC-18` | **Hyprland Workspace Orchestration** — Launch and tile a 4-window dev layout across monitors, verifying minimum readable bounds | Requires compositor window geometry + visual readability check across monitors | `omarchy hyprland focus app`, `windows`, `observe` | Pass (battery) | `9.69s` | `767–2691ms` | `700.6 MB` | 12 | None |
| `UC-19` | **GUI Firewall / Network Audit** — Inspect `gufw`, `nm-connection-editor`, or router UI, gating any destructive rule change | Password/auth windows trigger `[gate] deny_apps`; rule edits trigger Safety Gate | `safety status`, `deny_apps`, `act click` (Safety Gate) | Pass (AC, Privacy + CamelCase Gate) | `17.34s` (`re-verified`) | `774.0ms` (`157–179ms` denied; `1` `dirty_crops`) | `478.8 MiB` | 5 | `denied_privacy_zone` (`status: denied`); `DeleteRule` -> Safety Gate (`delete` -> `confirm_allow`) |
| `UC-20` | **Visual Disk & Process Triage** — Read `baobab` treemaps or `btop` graphs to identify disk/CPU hogs in read-only mode | Sunburst treemaps and terminal sparklines are graphical layouts | `observe --ascii`, `observe --crop` | Pass (battery) | `24.10s` | `4472ms` (`7801ms` `--crop F2`) | `1254.5 MB` | 8 | None |

---

## 6. Multi-App End-to-End Workflows

| ID | Use Case | Why AT-SPI / DOM Fails | Key Primitives | Status | Time Taken | Perception p50 | Peak RSS | Steps | Gates Triggered |
| --- | --- | --- | --- | --- | ---: | ---: | ---: | ---: | --- |
| `UC-21` | **Bug Repro -> Annotated Proof -> Issue** — Reproduce a GUI bug, highlight failure state with Wayscriber, draft GitHub issue with proof | Cross-window handoff + live screen markup + gated `submit` confirmation | `act run --observe --stdin`, `annotate box`, `act click` (Gate) | Pass (AC) | `23.96s` | `1352–3400ms` (`234ms` `--crop-only`) | `524.3 MiB` | 7 | Safety Gate (`submit` -> `confirm_allow` `6.50s`) |
| `UC-22` | **Receipt Inbox to Expense Ledger** — Read receipt attachments in mail/PDF, enter rows in Calc, pause at HUD Steering for sign-off | Requires privacy-zone awareness, multi-app bounds checks, and mid-flow steering | `act run --restore-focus`, `daemon steer`, `audit compile` | Pass (AC, GenOffice) | `67.31s` | `1243–2076ms` (`161ms` `--crop-only`) | `491.0 MiB` | 10 | None (`daemon steer`) |
| `UC-23` | **Research-to-Slide Pipeline** — Capture charts from browser tabs, crop diagrams locally, and place them into a slide deck | Cross-workspace copy/paste + visual slide alignment verification | `observe`, `annotate paste`, `act run --stdin` | Pass (AC, GenOffice) | `64.32s` | `1175–2162ms` (`1` `dirty_crops`; `164ms` `--crop-only`) | `523.8 MiB` | 8 | None |
| `UC-24` | **Narrated Interactive Onboarding** — Highlight UI controls with Wayscriber while speaking steps via Phonon TTS (`tts-say`) and waiting for user | Synchronizes transparent click-through drawing, local Vulkan TTS, and physical input pause | `annotate run --stdin`, `tts-say`, `observe --wait-change` | Pass (AC) | `22.14s` | `1333–2991ms` (`162ms` `--crop-only`; `tts-say` `3.88s`) | `475.5 MiB` | 10 | None |

---

## How to Run & Record Results

1. Run perception and microbenchmarks under AC power on the target hardware profile:
   ```sh
   uv run python benchmarks/micro/run_micro.py --iterations 60 --out .artifacts/benchmarks/micro-latest.json
   uv run python benchmarks/perception/run_perception.py --device AUTO:GPU,CPU --runs 30 --out .artifacts/benchmarks/perception-latest.json
   ```
2. Run live Hyprland E2E tasks via [benchmarks/e2e/run_e2e.py](./benchmarks/e2e/run_e2e.py) and inspect trace metrics in `$XDG_STATE_HOME/omarchy-automation/audit.jsonl` (`omarchy-automation audit tail`).
3. Update the `Pending` row for any verified scenario with exact observed `Time Taken`, `Perception p50`, `Peak RSS`, `Steps`, and `Gates Triggered`, and promote clean hardware baselines via [benchmarks/compare.py](./benchmarks/compare.py).
