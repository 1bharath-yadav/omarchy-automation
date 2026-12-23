# `omarchy-automation` Launch Film — System 1 for Your OS (`105 s`)

* **Author:** 1bharath-yadav
* **Date:** 2026-12-23
* **Status:** Locked (ready for production in `~/projects/films/`)
* **Format:** `1920x1080@60`, `1:45` (`105 s`), fresh capture in `~/projects/films/` (no reuse of prior footage, renders, or audio)

---

## Core Thesis

> **Most AI agents treat your computer like a website to click through. That is the wrong layer.**
> If a CLI or MCP already exists for a task, use it directly. Do not drive a browser dashboard with pixel clicks when a direct tool can finish the job faster and with fewer failures.
>
> **`omarchy-automation` (`oa`) is System 1 for your OS.**
> * **Outer Layer (`oa` — System 1):** Local, reflexive OS orchestration — windows, Hyprland workspaces, Omarchy plugins, files, projects, local memory and preferences, and local OpenVINO + RapidOCR vision only when a GUI has no direct tool.
> * **Inner Layers (CLIs & MCPs):** Direct tools that do structured work underneath (local markdown notes via bash, website updates and deployments, calendar CLI/MCP).
> * **Memory & Preferences:** Save what you want once — preferences, project context, and per-app rules stay stored locally across sessions (`~/.agents/memories/`, `mem-log`/`mem-recall`, `~/.config/omarchy-automation/config.toml`).
> * **Window Rules & Local Privacy:** Controlling the desktop layer does not require streaming screenshots to cloud vision servers as the primary loop. Per-window privacy rules (`deny_apps`, `deny_titles`) and per-app rules (`[apps.*]`) define what `oa` can observe, how fast it acts, and which windows it ignores.

---

## Technical Addition (Implemented)

* **Configurable `2 fps` screen stream / frame ring buffer:** See [live-screen-stream.md](file:///home/archer/projects/omarchy-automation/docs/designs/live-screen-stream.md) (Phase 1 + Phase 2 live-verified) for letting agents read the latest frame or inspect recent UI transitions across time without running a full OCR pass on every frame.

---

## Why `105 s` (`1:45`)

* `90 s` compresses six distinct beats (Thesis, Memory, Notes, Business Ops, Calendar, Privacy & Rules) into `10 s` each after the `20 s` OS opener and `10 s` bookends.
* `120 s` crosses into walkthrough pacing on X, Hacker News, and YouTube.
* `105 s` gives each beat `12–14 s` of calm pacing.

---

## Visual Signature: The "Z-Axis Peel" (`0:26–0:34`)

No architecture slides or boxes-and-arrows diagrams.
* At `0:26`, the live Hyprland desktop dims to `25%` opacity and tilts back slightly.
* **Outer edge (`oa · System 1`):** thin border around the desktop perimeter.
* **Three inner routes:** drop straight to `notes`, `deploy`, and `calendar`, bypassing a dimmed browser window behind them.
* Flattens back into the live desktop in under `0.5 s`.

---

## Privacy & Window Rules Framing

* **Spoken line:** *"Your screen stays on your machine. You decide which windows it can see, and no cloud vision servers watch you work."*
* **Visual cue:** Show a brief corner indicator **`LOCAL VISION · 0 KB/s SCREENSHOTS`** (accurate for zero screenshot egress even if a chosen agent backend uses cloud text reasoning) alongside a real `config.toml` privacy/window rule blocking a denied window (`deny_apps` / `deny_titles`) and applying a per-app rule (`[apps.*]`).

---

## 105-Second Storyboard (`0:00 → 1:45`)

Voice synthesis: **`gemini-3.8-flash-tts`**, verbatim text (`<short pause>` only, no bracketed stage directions; tone in `speech_metadata.style`). Individual `24 kHz` mono WAV per line (`GEMINI_API_KEY` loaded strictly at runtime from `~/.env`).

| Time | Beat | Visual Action (`1080p60` Hyprland / Omarchy) | Surfaces Used | Verbatim TTS Lines |
| :--- | :--- | :--- | :--- | :--- |
| `0:00–0:06` | **Cold Open** | Calm `#0B0D10` desktop, clean top bar, still cursor. No chat box, no spinner. | `archer.oa-hud` pill | **Narrator:** `"Most AI agents try to use your computer by clumsily clicking through websites. <short pause> That is the wrong layer."` |
| `0:06–0:26` | **Whole-OS Command (`20 s`)** | `1.0×` choreography: `Super+x` Spotlight, Hyprland tiles snap into place, Omarchy plugin toggle, file sorting, and `~/projects/` overview. | `oa workspace`, `oa window`, `Super+x` Spotlight, Omarchy bar/plugins, `yazi`/`filesort` | **Narrator:** `"Meet omarchy automation. <short pause> A fast, local layer that commands your entire operating system. <short pause> Windows, plugins, files, and projects, moving together as one calm reflex."` |
| `0:26–0:34` | **System 1 Thesis (`8 s`)** | **Z-Axis Peel:** Desktop dims & tilts; `oa · System 1` perimeter highlights while 3 routes drop to inner CLIs/MCPs underneath, bypassing a dimmed browser window. | Motion overlay over live desktop | **Narrator:** `"Think of it as System 1 for your desktop. <short pause> The outer layer handles your OS natively, while direct CLIs and MCPs handle the work underneath."` |
| `0:34–0:48` | **Memory & Preferences (`14 s`)** | User states preferences once. Toast confirms local write to `~/.agents/memories/` and `config.toml`. Next workspace action follows the saved rule. | `mem-log`, `mem-recall`, `~/.config/omarchy-automation/config.toml` | **User:** `"Remember my notes folder, and always deploy drafts to staging first."` <br> **Agent:** `"Saved."` <br> **Narrator:** `"Tell it once. <short pause> Your preferences and project context stay stored locally across every session."` |
| `0:48–1:02` | **Inner Layer 1: Notes (`14 s`)** | Source document open. No copy-pasting. Direct bash command writes a clean markdown note into a generic notes folder (no personal paths or vaults shown on screen). | Bash markdown write (`notes/`) | **User:** `"Add this to my notes."` <br> **Narrator:** `"Ideas go straight into a markdown note <short pause> without breaking focus."` |
| `1:02–1:16` | **Inner Layer 2: Website & Ops (`14 s`)** | No browser dashboard. Direct CLI/MCP updates site config and pushes a staging deploy; preview pane refreshes cleanly. | Local website repo CLI/MCP + preview pane | **User:** `"Push the pricing update to staging."` <br> **Agent:** `"Staging is live."` <br> **Narrator:** `"When a CLI or MCP already exists, it uses that directly <short pause> instead of clicking through a web dashboard."` |
| `1:16–1:28` | **Inner Layer 3: Calendar Event (`12 s`)** | User speaks while working. Calendar CLI/MCP creates the event cleanly without hijacking focus; brief confirmation holds. *(Personal capture uses user's local calendar skill; repo stays tool-agnostic.)* | Calendar CLI/MCP | **User:** `"Add a design review tomorrow at ten."` <br> **Agent:** `"Added for ten a.m. tomorrow."` <br> **Narrator:** `"Your schedule stays current through direct tools, <short pause> so nothing slips through."` |
| `1:28–1:38` | **Privacy & Window Rules (`10 s`)** | Local OpenVINO + OCR highlights a UI element in milliseconds. Show a quick split view of `config.toml` window rules (`deny_apps`, `deny_titles`, `[apps.*]`) denying capture on a password manager window. Corner cue holds: `LOCAL VISION · 0 KB/s SCREENSHOTS`. | `oa observe` + `config.toml` `[gate]` / `[apps.*]` | **Narrator:** `"When visual perception is needed, it runs locally. <short pause> Window rules control what it can see and touch. <short pause> No cloud vision servers watching your screen."` |
| `1:38–1:45` | **Quiet End Card (`7 s`)** | Fade to `#0B0D10`. Wordmark: `omarchy-automation` / subtitle: `System 1 for your OS.` / GitHub URL. | End card | **Narrator:** `"Fast. <short pause> Local. <short pause> Yours."` |

---

## Craft Rules

1. **No feature soup:** Every beat serves one thesis — *OS layer handles the reflex and rules; CLIs/MCPs handle the work.*
2. **No terminal walls:** Show the trigger and the clean outcome, not scrolling JSON or raw logs.
3. **No narrating the obvious:** Video shows the *what*; voiceover states the *why*.
4. **Honest about GUI vs CLI:** CLIs and MCPs come first; local OpenVINO vision covers windows that have no direct tool.
5. **Fresh captures only:** Record inside `~/projects/films/` with smooth Hyprland easing (`bezier = film, 0.16, 1, 0.3, 1`, `speed = 4.5–5.5`), zero safety-gate / `Esc × 2` interruptions inside the hero film.
6. **Keep repo tool-agnostic:** Personal skill paths (like calendar skills) stay in `~/.agents/memories/`, not in `omarchy-automation` source docs.

## Locked Choices

1. **Website/staging repo (`1:02–1:16`):** Clean generic demo site repo (no personal or client repo shown).
2. **Omarchy plugins (`0:06–0:26`):** `omacontrol`, `pomodoro`, `notification-center`, and `omarchy hyprland window transparency`.
3. **Notes beat (`0:48–1:02`):** Generic `"Add this to my notes."` writing a markdown file via bash — no personal paths or vaults shown.
