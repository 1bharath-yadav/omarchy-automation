# Backlog

## In flight
## Queued
- [ ] launch-marketing - Run multi-platform launch marketing (Reddit video, YouTube, Show HN) with Google AI search & new marketing skills/agents blocked-by: usecase-iter-test blocked-by: hud-ui-ux-polish blocked-by: batch2-polish blocked-by: batch3-polish blocked-by: batch4-polish blocked-by: batch5-polish (repo: omarchy-automation) (kind: ops) (priority: 2) (since 2026-12-20)
  After usecases are stable, fast, and optimized: use Google AI Search (Neon) to discover proven open-source marketing/video tools and agent patterns; create reusable marketing skills/agents (e.g. marketing-agent); record demo videos and publish across Reddit (r/LocalLLaMA, r/hyprland, r/linux), YouTube, Show HN, and GitHub v0.1.0.
## Done
- [x] batch2-polish - Fix Batch 2 findings (SKILL --crop-only claim, Wayscriber toolbar bleed, omarchy-hud --json source/steps, RapidOCR spacing) (repo: omarchy-automation) (kind: ship) (priority: 1) (done 2026-12-20)
  Findings from Batch 2 (UC-06, UC-10, UC-15, UC-24):
  1. Update SKILL.md & README.md --crop-only timing comment from <30ms to ~160-210ms end-to-end (or optimize CLI startup).
  2. Auto-hide Wayscriber toolbar/chrome during annotate or exclude from grim capture so Board1/5:Overlay doesn't occlude target UI in oa observe.
  3. Expose banner_source and checklist steps in omarchy-hud --json home output so agents can verify checklist ownership.
  4. Fix RapidOCR horizontal word merging (Don'tSave, EditRenderWindow) / line splitting (SLIDER VALUE -> IDER + R VALUE).
  5. Add --fast pacing option for oa annotate run when paired with tts-say.
- [x] batch3-polish - Fix Batch 3 findings (crop-only stale overlay timing, dirty_crops edge clipping, audit tail -n, observe latency_ms) (repo: omarchy-automation) (kind: ship) (priority: 1) (done 2026-12-20)
  Findings from Batch 3 (UC-02, UC-04, UC-09, UC-12, UC-16):
  1. UC-04: oa observe --crop --crop-only returned stale frame_id / missed Wayscriber annotations drawn just prior; ensure --crop-only grabs live pixels cleanly and settles/includes Wayscriber layer (or add --fresh).
  2. UC-16: dirty_crops clipped edge OCR text ('Program: Scene' -> 'ne', '60.00/60.00 FPS' -> '60.00/60') and merged dB meter ticks; widen dirty-crop pad/snap or preserve overlapping edge words.
  3. UC-09: async browser reload showed changed_tiles=4 despite full viewport change; check tile diff / settle timing on click --observe.
  4. Add -n alias to oa audit tail (and fix subparser error printing root --help instead of audit tail --help), and emit internal latency_ms in oa observe --json.
  5. omarchy-hud SKILL.md: document default TTLs (status 6000ms, checklist 15000ms) and clarify clear --source vs task done/clear help text.
- [x] batch4-polish - Fix Batch 4 findings (annotate style/text, Wayscriber capture exclusion toggle, audit compile scoping, scroll changed_tiles, HUD source-scoped clear) (repo: omarchy-automation) (kind: ship) (priority: 1) (done 2026-12-20)
  Findings from Batch 4 (UC-05, UC-07, UC-13, UC-22, UC-23):
  1. UC-13: oa annotate run ignored style.color='yellow' (rendered red) and failed to render text op 'RPC flow'.
  2. UC-13: Wayscriber overlay leaked into oa observe / --crop-only captures; provide clean capture isolation toggle (no_screen_share by default or explicit include flag for UC-04 proof).
  3. UC-22: oa audit compile mixed acts from prior tasks/sessions because Hyprland recycles window hex addresses; scope audit entries by session/time (--since) + app/title.
  4. UC-22: oa act scroll --observe returned changed_tiles=0 despite visible scroll in GenOffice; add small settle delay before post-action hash check.
  5. UC-22: oa daemon/act cleared an unrelated omarchy-hud --source uc22 pill; scope daemon hud.clear() to its own source (e.g. 'oa').
  6. SKILL/CLI consistency: align --last on audit tail, document google-chrome-stable vs google-chrome, and fix omarchy clipboard --help.
- [x] batch5-polish - Fix Batch 5 critical safety gate bypass, privacy-zone ordering, audit status fields, and HUD confirm label (repo: omarchy-automation) (kind: ship) (priority: 0) (done 2026-12-20)
  Critical findings from Batch 5 (UC-08, UC-11, UC-19, UC-21):
  1. CRITICAL: Safety gate missed CamelCase/OCR-merged labels ('DeleteRule', 'Rotate/DeleteAPlKey'); split CamelCase boundaries before matching patterns in safety.py.
  2. Check [gate] deny_apps/deny_titles in oa act BEFORE resolving target/frame so private windows always return denied_privacy_zone instead of unknown_target.
  3. Populate status and matched_rule on confirm_* and privacy_block entries in audit.jsonl, and include target label + app in omarchy-hud confirm banner.
  4. Update SKILL.md prose (archer.hud -> omarchy-hud).
- [x] usecase-iter-test - Iteratively test all 24 usecases.md scenarios via fresh subagents (repo: omarchy-automation) (kind: scout) (priority: 1) (done 2026-12-20)
  Spawn fresh-context subagents acting as a new agent with only the documented tools/skills. Iteratively test UC-01..UC-24 in usecases.md to uncover bugs, CLI/UX inconsistencies, and latency/accuracy bottlenecks, and record verified Time Taken, Perception p50, Peak RSS, Steps, and Gates Triggered.
- [x] hud-ui-ux-polish - Fix bugs, optimize speed/accuracy, and polish omarchy-hud UI/UX (repo: omarchy-automation) (kind: ship) (priority: 1) (done 2026-12-20)
  Fix bugs and polish omarchy-hud + omarchy-automation from Batch 1 (UC-18, UC-01, UC-20):
  1. Exclude or hide omarchy-hud layer during window-targeted observe (currently bleeds into A1 OCR).
  2. Add --source to omarchy-hud checklist, reset banner_state to idle when hidden/expired, and document checklist statuses (done|active|pending|error) in SKILL.md/--help.
  3. Add fast --crop / crop-only path so --crop on live ticking windows (btop) does not re-run 4.6-7.8s full inference.
  4. Cap/evict daemon frame caches to keep RSS under 1.2 GB (hit 1254.5 MB after ~10 observes).
  5. Add clean Hyprland 0.57 workspace switch/move helper without raw Lua hl.dsp hacks, and expose dirty_crops count in observe output.
