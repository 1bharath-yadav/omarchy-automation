# Harness Engineering Research: FreeHand, Competing Harnesses & Target Blueprint

**Status:** Research complete (no implementation yet)  
**Target:** `omarchy-automation` — Arch Linux + Hyprland/Wayland, Intel i5-13500H + Iris Xe (`16 GB` RAM), CLI-only AXI philosophy, non-AT-SPI vision perception, persistent `oa-voice` bridge + `archer.oa-hud` 3D tesseract/single-line pill, wrapping subscription-authenticated local CLI agents (`codex 0.179.0`, `omp 19.8.2`, future `claude`).

---

## Executive Conclusion

**Do NOT adopt `microsoft/FreeHand`, Goose, UFO2, or OpenHands as the runtime.**  
Keep our thin Python `asyncio` stdio bridge (~500L) delegating execution, compaction, auth, and tool loops to each CLI agent, and **steal four proven patterns**:

1. **From `microsoft/FreeHand`:** descriptive ~200-word runtime prompt + 1-line per-turn resource meter + single composable `bash`/CLI surface with model-set timeouts.
2. **From Block Goose:** 3-tier permission model (`Autonomous` / `Manual` / `Smart Approval`) + per-tool/command `Allow` / `Ask` / `Deny` policy mapped onto `rules.toml`.
3. **From Microsoft UFO2:** speculative multi-action batching (`oa act run` predicting 2–4 deterministic UI steps per turn to slash LLM round-trips).
4. **From ACP (Agent Client Protocol):** clean event/cancellation vocabulary (`session/new`, `session/load`, `cancel`, elicitation) inside our internal adapter `Protocol` without forcing ACP as a mandatory wire layer today.

---

## 1. Microsoft FreeHand (`https://github.com/microsoft/FreeHand`)

### What It Actually Is
An open-source minimalist agent harness from Microsoft Research (`AgentOpt`) built on Richard Sutton's *Bitter Lesson*: heavy workflows, 20+ specialized micro-tools, and rigid auto-compaction help weaker models but constrain frontier models.

### Architecture Summary
- **Prompt:** ~200-word purely descriptive runtime prompt (~0.35K tokens) stating environment facts only — zero step-by-step SOPs.
- **Tools:** **One** execution tool (`bash`). The model writes scripts dynamically, chooses per-command timeouts, and runs detached background jobs.
- **Perception / Grounding:** None built in. On GUI benchmarks, the model shells out to whatever OS/vision tools exist in the environment.
- **Sessions & Memory:** Automatic compaction off by default (last-resort fallback only). Exposes transcript/history as an editable file so the model prunes stale output itself. Injects a **per-turn resource meter** (context size, cache hit share, cost, elapsed time).
- **Protocols & Surfaces:** Clean internal provider adapter (`user()`, `tool_result()`, `pair_calls()`, `send()`), terminal CLI (`freehand`, `-c`, `-p`), web UI, Electron desktop app, ACP server (`freehand acp`), ChatGPT Plus/Pro OAuth (`freehand login`) + API keys.
- **Safety / HITL:** **Zero sandbox and zero approval prompts.** Runs directly as the launching user; security boundary is pushed outside the harness (VM/container). `AGENTS.md`/skills load only in explicitly trusted folders.

### Pros & Cons vs. `omarchy-automation`

| Dimension | Pros for Us | Cons / Hard Clashes |
| :--- | :--- | :--- |
| **CLI-only AXI** | Strongly validates our thesis: 1 `bash` tool + crisp composable CLIs (`oa`, `omarchy`) beats 20+ bloated JSON tool schemas. | Ships no Wayland input driver, no non-AT-SPI vision perception, and no structured `TOON` AXI contract. |
| **Footprint & Cost** | Lean Python stdlib core; reported substantial cost/round-trip savings on frontier models. | Gains appear primarily on **frontier models**; smaller/fast voice models still perform better with tighter guardrails. |
| **Safety & Handover** | Explicit trusted-folder rule for loading `AGENTS.md`/skills. | **Hard clash:** zero approval prompts. Incompatible with live desktop takeover where `P0` pill/verbal confirm and instant `Esc`×2 yield are mandatory. |
| **Multi-Agent Bridge** | Exposes `freehand acp` and supports ChatGPT OAuth (could plug in as a 4th backend later). | It *is* an agent harness, not a low-latency PipeWire voice/HUD orchestrator wrapping `codex` + `omp` + `claude`. |

### Steal vs. Ignore
- **Steal:**
  - **Per-turn 1-line meter** appended to tool/turn context (e.g., `[ctx: 18k | cache: 74% | 4.2s | lease: 11m]`).
  - **Model-chosen timeouts & `--bg`** on our shell/action CLI wrappers.
  - **Descriptive-over-prescriptive prompt** (<250 words covering voice formatting, AXI capabilities, and P0 safety gates).
  - **Trusted-folder gate** before auto-loading workspace instruction files.
  - Optional future `freehand acp` adapter backend.
- **Ignore:** zero-approval execution, Electron desktop UI, and re-implementing context pruning outside `codex`/`omp`/`claude`.

---

## 2. Other Harnesses & Pluggable Architectures Compared

| Harness / Protocol | Sessions & Memory | Tools (MCP vs CLI-AXI) | Permissions / HITL | Fit for `omarchy-automation` |
| :--- | :--- | :--- | :--- | :--- |
| **ACP** *(Zed / JetBrains)* | Standardized session create/load/list, titles, child subagent sessions, compaction hooks. | MCP-friendly; delegates tool execution to agent or client. | Structured elicitation forms + request cancellation. | **Medium–High (future adapter):** IDE-centric today, and Codex/Claude often need extra wrapper adapters vs zero-overhead native flags. Borrow its vocabulary now. |
| **Block Goose** (`aaif-goose/goose`) | Saved CLI/Desktop/API sessions (`goosed`) + Git-versioned YAML recipes. | MCP-first (70+ extensions); **warns to keep `<25` enabled tools** to avoid context bloat. | **Best-in-class 3-tier model:** Autonomous / Manual / Smart Approval + per-tool `Allow` / `Ask` / `Deny`. | **Low as runtime, High for design:** `goosed` + MCP-first clashes with lean CLI-AXI. Steal its 3-tier permission matrix for `rules.toml`. |
| **Microsoft UFO2** (`microsoft/UFO`) | HostAgent + AppAgent FSMs sharing a blackboard; RAG over docs/traces. | Hybrid GUI + Win32/WinCOM + MCP layer. | Picture-in-Picture (PiP) virtual desktop isolation. | **Zero as runtime** (Windows/UIA-bound). **Steal speculative multi-action batching** (predicting 2–4 UI steps per turn via `oa act run`). |
| **OpenHands** | Persistent sessions, scheduled automations, Python `ACPAgent`. | `AGENTS.md`, `SKILL.md`, hooks, MCP. | SDK confirmation policies + Docker/VM sandboxing. | **Low:** built for SWE/CI Docker canvases — too heavy for a `16 GB` Hyprland desktop daemon. |
| **Claude Agent SDK** | Query loop, isolated subagent windows, optional memory dirs. | Built-in file/bash/search + stdio MCP + hooks. | Granular `allow`/`ask`/`deny` + `bubblewrap`/`socat` sandbox. | **Partial (single-vendor):** Anthropic-only. Wrap `claude -p --output-format stream-json` behind our adapter instead of locking in. |
| **API-key frameworks** *(PydanticAI, OpenAI Agents SDK, LangGraph, smolagents, LiteLLM)* | Framework-owned message arrays/checkpointers. | Python function schemas / MCP. | Custom callbacks. | **Wrong layer:** assume HTTP API keys and want to own the tool loop; add `60–250 MB` RAM & `250–1200 ms` startup while duplicating what `codex`/`omp`/`claude` already provide with subscription auth. |

---

## 3. Harness Engineering Blueprint for `omarchy-automation`

### (a) Session Architecture — Two-Layer Pointer + Canonical Log
Never rewrite or duplicate the agent's internal message array (breaks prompt caching and native resume).
1. **Bridge Pointer Registry** (`voice_sessions.json` today → upgrade to tiny `sessions.db` SQLite only when multi-session switching/search is needed):
   - `oa_session_id → { backend, native_session_id, cwd, model, tools_profile, title, created_at, updated_at }`
   - Codex: `thread_id` (`ephemeral: false`, isolated `codex-voice-home/sessions/`, list with `useStateDbOnly: true`).
   - OMP: `--session-dir` + `--session-id` / `--resume` (or in-process `switch_session` RPC).
   - Claude Code: `--session-id <uuid>` / `-p --resume <id>` (always re-pass tool flags on resume).
2. **Optional Append-Only Canonical Event Log** (`~/.local/state/omarchy-automation/sessions/<oa_id>.jsonl`):
   - High-level turns only (`ts`, `role`, `text`, `backend`, `latency_ms`, `actions`, `interrupted`).
   - Enables instant **cross-agent handoff** (injecting a compact summary when switching `codex → omp`), HUD audit replay, and voice history without touching CLI internal rollouts.

### (b) Memory Tiers — Keep Each Fact in One Home
| Tier | Lifetime | Owner & Format | What Belongs Here |
| :--- | :--- | :--- | :--- |
| **1. Working Turn State** | Single turn (`turn_id`) | `voice_bridge.py` + `daemon.py` RAM | Active VAD buffer, live `oa observe` element IDs, `hud.sock` state, pending `P0` gate. |
| **2. Episodic Session History** | Multi-turn / across restarts | Native CLI rollout JSONL (`codex`/`omp`/`claude`) | Full conversation context, tool outputs, native compaction. |
| **3. Durable User/App Memory & Macros** | Permanent | Local files (`rules.toml`, `voice_prompt.txt`, `~/.agents/memories/`, compiled `audit` macros) | Preferences, `deny_apps`, app workflows, verified `oa act run` macros — retrieved on demand, **never** stuffed wholesale into every voice turn. |

### (c) Tool Surface — CLI-Only AXI vs. MCP
- **Default: CLI-only AXI (`bash` → `oa`, `omarchy`, `hex`, etc.)** — matches both `AGENTS.md` and FreeHand's empirical finding; zero JSON schema tax on every prompt; trivially testable and composable from shell.
- **When MCP is justified:** *Only* for long-lived stateful external streams/resources that CLI subprocesses cannot express cheaply, or read-only integrations already exposed by a third party (e.g., `hex mcp` meeting search) — keep enabled tools minimal (`< 10–15` max, echoing Goose's warning).

### (d) Unified Safety & Approval Contract (Single Gate Engine)
All three input surfaces feed **one** `gate_id` resolver in `rules.toml`:
- **3 modes (borrowed from Goose):**
  - `manual` (default for destructive/external actions): require explicit approve.
  - `smart`: auto-allow read-only/idempotent `oa` calls; gate risky actions (`rm`, `sudo`, `send`, `submit`, `publish`, `deny_apps`).
  - `autonomous`: allowed only for explicitly allow-listed macros/workspaces.
- **Unified Resolution:**
  - **Voice:** brief spoken `"confirm"` / `"yes"` or `"cancel"` / `"no"` (within gate window).
  - **Single-line pill:** `[✗]` / `[✓]` (`Enter`/`Y` lockout + `Space` reveal for truncated commands).
  - **Hard override:** `Esc`×2 (`evdev`) or physical mouse/keyboard yield always resolves as `deny` and interrupts immediately.

### (e) Minimal Pluggable Adapter Contract (`AgentBackend` Protocol)
Keep the Python `Protocol` tiny (~6 methods) so `codex`, `omp`, `claude`, and future `freehand acp` plug in without leaking wire quirks:
- `probe() -> (bool, str)` — fast PATH/binary availability check.
- `start(session_id: str | None, system_prompt: str, policy: ToolPolicy) -> str` — spawns/resumes and returns authoritative `native_session_id`.
- `send_user(text: str, *, turn_id: int) -> AsyncIterator[AgentEvent]` — yields normalized events (`text_delta`, `tool_start`, `approval_request`, `meter`, `done`, `error`).
- `resolve_approval(req_id: str, decision: Literal["allow", "deny"]) -> None`.
- `interrupt() -> None` — immediate cancellation fenced by `turn_id`.
- `close() -> None` — clean process teardown.

---

## Why We Chose This Harness Architecture

Our constraints are specific: **Arch Linux + Hyprland/Wayland, `16 GB` shared RAM (`i5-13500H` + Iris Xe), zero extra API keys (reuse local OAuth/subscriptions), sub-second voice barge-in, and mandatory desktop takeover safety.** That ruled out off-the-shelf frameworks and shaped every decision:

- **Thin stdlib `asyncio` bridge over Python agent frameworks:** Frameworks like PydanticAI, LangGraph, smolagents, LiteLLM, or OpenAI Agents SDK assume raw HTTP API keys and want to own the tool loop, adding `60–250 MB` RAM and `250–1200 ms` startup to duplicate what `codex`, `omp`, and `opencode` already do natively with existing subscriptions.
- **Native adapters for `codex` & `omp`, `AcpAdapter` only for native-ACP agents:** Only `omp` (`omp acp`) and `opencode` (`opencode acp`) ship native built-in ACP locally; `codex` and `claude` still require wrapper processes (`codex-acp` / `claude-agent-acp`). Keeping `codex` and `omp` native preserves append-style voice prompts (`developerInstructions` / `--append-system-prompt`), zero extra IPC hops, and immediate barge-in cancellation, while `AcpAdapter` adds native-ACP CLIs (`opencode acp` today) with ~258 lines of stdlib Python.
- **Native session persistence + tiny canonical JSONL pointer log:** Letting each CLI own its rollout keeps prompt caching and compaction intact; our `voice_sessions.json` scopes native thread IDs per `oa_session_id` (preventing cross-session leaks), while `sessions/<id>.jsonl` enables `<5 ms` stdlib search and compact cross-agent handoff summaries without SQLite migrations.
- **Shared 3-tier `evaluate_gate()` (`deny > ask > allow > mode`):** Desktop takeover requires hard non-overridable privacy/command denies even in `autonomous` mode (unlike FreeHand's zero-approval design), plus shell-chain/wrapper/subshell/ANSI hardening on `allow_commands`.
- **Zero-LLM local voice self-control:** Phrases like `"bye"`, `"close"`, `"pause"`, `"new chat"`, and `"switch to opencode"` plus active gate `"confirm"`/`"cancel"` resolve locally in milliseconds without burning an LLM round-trip, gated by strict `<= 5`-word matching and negation guards so normal prompts pass through untouched.

### Why We Avoided the Alternatives
- **Microsoft FreeHand (runtime):** Zero sandbox and zero approval gates clash directly with live desktop takeover (`P0` confirm + `Esc`×2 yield); ships no Wayland perception/input driver or `TOON` AXI contract; Electron desktop app adds unnecessary RAM; its benchmark gains skew toward frontier models rather than fast voice turns. (We stole its descriptive prompt, turn meter, and composable-CLI idea instead.)
- **Python API-key frameworks (`PydanticAI`, `OpenAI Agents SDK`, `LangGraph`, `smolagents`, `LiteLLM`):** Wrong layer — they expect HTTP API keys and own the tool loop, adding `60–250 MB` RAM and `250–1200 ms` startup while discarding our local CLI subscriptions (`codex`, `omp`, `opencode`) and forcing us to rebuild bash/sandbox/MCP tooling.
- **Heavy agent platforms (`Block Goose`, `OpenHands`, `Microsoft UFO2`):** `goosed` is MCP-first and heavy on schema context; OpenHands targets Docker/SWE canvases rather than a `16 GB` Hyprland daemon; UFO2 is Windows/UIA-bound. (We stole Goose's 3-tier permission model and UFO2's speculative batching idea.)
- **Single-vendor SDKs (`Claude Agent SDK`, `Pi/OMP Node SDK`):** Lock the architecture to one agent or force a Node/Bun bridge process when our core voice loop is stdlib Python.
- **Full ACP migration + `acpx` wrapper:** Only `omp` (`omp acp`) and `opencode` (`opencode acp`) ship native built-in ACP locally; `codex` and `claude` still require external wrappers (`codex-acp` / `claude-agent-acp`), and invoking `acpx` from Python would stack two extra hops (`Python → Node acpx → codex-acp → codex app-server`). Base ACP also lacks a universal append-style system prompt field and makes barge-in cancellation weaker than native `turn/interrupt` / `abort`.
- **Deferrals (avoiding premature complexity):**
  - **SQLite FTS5 `sessions.db`:** Deferred until `sessions/*.jsonl` grows past a few hundred files (current stdlib scan is `<5 ms` with zero migrations).
  - **`sherpa-onnx` STT:** Deferred because headless `hex transcribe` already reuses the warm Vulkan model with zero extra daemon RAM. *(TEN-VAD was promoted to active via pure stdlib `ctypes` around `libten_vad.so` (`313 KB`) once laptop fan noise overlapped adaptive RMS thresholds; RMS remains as the `OA_VOICE_VAD=rms` fallback.)*
  - **`sounddevice` (PortAudio + CFFI):** Avoided in favor of `pw-record --raw --latency 16ms -P '{ "node.name": "oa-voice-mic" }' -` because `pw-record` speaks native `libpipewire` (live mic/Bluetooth hot-swap), isolates crashes/EOF cleanly, avoids GIL callback threads and noisy ALSA/JACK stderr, and ships in official Arch `pipewire` (`python-sounddevice` moved to AUR and needs `python-cffi` rebuilds across Python minor bumps).
  - **Full-duplex software AEC (`module-echo-cancel`):** Avoided on laptops because PipeWire AEC drifts across speakers/headphones and triggers false barge-ins; half-duplex frame dropping + `300 ms` post-TTS cooldown is deterministic and never ducks system volume.

### Deterministic Fast Paths (Speed, Reliability & Ergonomics)
Our rule is simple: **never pay an LLM round-trip, token tax, or probabilistic failure rate for work a deterministic local function can execute in milliseconds.**

| Concern | Deterministic Mechanism | Why It Beats Calling the LLM |
| :--- | :--- | :--- |
| **Voice session & agent control** | `voice_self_control.py` (`"bye"`, `"close"`, `"pause"`, `"new chat"`, `"switch to omp / opencode / codex"`, with STT aliases like `"OmiPi"`) | Executes in `<1 ms` with zero API latency, zero hallucinated refusals (*"I can't switch modes"*), and strict `<= 5`-word + negation guards so normal prompts pass through untouched. |
| **Gate confirmation & abort** | `voice_hud_gate.py` (`"confirm"` / `"cancel"`), pill `[✗]`/`[✓]`, and `evdev` `Esc`×2 | Resolves safety gates locally without burning a turn; `Esc`×2 and physical input always override the agent unconditionally. |
| **Safety & privacy policy** | `evaluate_gate()` (`deny > ask > allow > mode`, ANSI stripping, shell-chain & wrapper rejection) | Enforces identical hard boundaries across both desktop `oa act` and voice tool approvals — the model can never talk itself past a `deny_app` or `deny_command`. |
| **Speech detection & audio capture** | `pw-record --raw --latency 16ms` + pure-`ctypes` `TEN-VAD` (`16 ms` hops, `320 ms` pre-roll, blip discard, `1.0 s` auto-submit) | Separates speech from laptop fan noise deterministically with zero GPU contention and zero global speaker muting/ducking. |
| **Desktop grounding & actions** | `oa` (`16×9 xxhash` tile diff, `dirty_crops`, scroll fast path, `A1..H8` cells, target IDs, `TOON`, `audit compile`) | Absorbs coordinate math, unchanged frames (`0 ms` cache), focus checks, and rollback into the tool instead of prompting the model for raw `hyprctl` or pixel guesses. |
| **Stale prompt & sandbox drift** | `sha256(system_prompt)[:16]` check before Codex `thread/resume` + `config.toml` `[sandbox_workspace_write]` `network_access = true` | Guarantees updated instructions actually reach the model (`openai/codex#19045`) and lets `oa` reach `omarchy-automation.sock` while keeping filesystem writes fenced to the workspace. |
| **Multi-turn continuity & observability** | Scoped `oa_session_id` thread pointers, canonical `sessions/*.jsonl` search/handoff, `format_meter()` pill tail | Keeps restarts, cross-agent handoffs, and latency debugging instant with zero SQLite migrations or bloated re-sent transcripts. |

---

## Rollout Status
1. **Done (`9bc9fbf`):** Persistent native sessions + `voice_sessions.json` pointer + descriptive `DEFAULT_VOICE_PROMPT` (`voice_prompt.txt` override) for `codex` & `omp`.
2. **Done (`c64f0b3`):** Normalized `AgentEvent` (`format_meter()` footer + `on_approval` callback).
3. **Done (`0c4ac03`):** Canonical `~/.local/state/omarchy-automation/sessions/<id>.jsonl` log + `voice_bridge.py new | switch <backend> | sessions`.
4. **Done (`6e93493`):** FIFO `HudGateClient` approval round-trip over `hud.sock`, `asyncio.timeout(30)` watchdog paused on approval, persistent `active_session_id` + interrupted turn logging, module splits, pruned legacy QML.
5. **Done (`ba6c192`):** Voice confirmation for active `p0_confirm` gates, inline single-line turn meter in `SinglePill.qml` (`PROCESSING`/`RECORDING` width fix), and 5-line session-payload section in `README.md`.
6. **Done (this series):**
   - Shared 3-tier `evaluate_gate()` policy engine (`scripts/gate_policy.py`, `scripts/safety.py`, `tests/test_gate_policy.py`).
   - Scoped per-`oa_session_id` thread pointers + `resume <id>` / `search <query>` (`scripts/voice_sessions.py`, `scripts/voice_backend_codex.py`, `scripts/voice_ipc.py`).
   - Native ACP v1 adapter for `opencode acp` (`scripts/voice_backend_acp.py`, `scripts/voice_backends.py`).
   - Local zero-LLM voice self-control commands (`scripts/voice_self_control.py`, `scripts/voice_bridge.py`, `tests/test_voice_self_control.py`).
7. **Done (this commit):** Curated `oa`/`omarchy` voice system prompt + `OA_VOICE_TOOLS=bash`, Codex `prompt_hash` thread-resume invalidation (`openai/codex#19045`), minimal `codex-voice-home/config.toml` (`[sandbox_workspace_write] network_access = true`), and `"omipi"`/`"omi pi"`/`"oh my pi"` STT aliases — verified live answering *"What is on my screen?"*.
