# Multi-Agent Voice Bridge

*   **Author:** 1bharath-yadav
*   **Status:** Approved
*   **Date:** 2026-12-22

--------------------------------------------------------------------------------

## Overview

This document defines a low-latency local voice bridge that connects **Hex dictation** (STT) and **Phonon TTS** (`ptts-server` WAV synthesis + `pw-play`) to a persistent, stripped-down CLI agent process over `stdio`. It supports multiple agent CLIs behind one small adapter interface — starting with **Oh My Pi (`omp` `19.8.2`, verified locally)** and **OpenAI Codex CLI (`codex-cli` `0.179.0`, installed locally)**, plus an adapter slot for **Claude Code (`claude`, not currently installed on this machine)**.

## The Problem

Running a CLI agent one-shot per voice turn (`omp -p "..."`, `codex exec`) pays runtime startup, context/skill scanning, tool-schema serialization, and reasoning tokens on every utterance, pushing time-to-first-audio (TTFA) into multiple seconds.

Two local audio constraints also shape the bridge:

1.  **`omarchy dictation` pastes into the focused window:** The configured backend is `hex`. `omarchy-dictation-hex stop` runs `hex dictation stop --print` and immediately pastes the transcript via `omarchy-clipboard-paste-text --universal "$text"`. Using that wrapper directly corrupts the user's clipboard or injects speech into an unrelated editor/terminal instead of routing text to the voice agent.
2.  **Phonon TTS streaming mode:** Older CLI `--stream` usage failed (see `~/.agents/memories/mistakes.md`), so `scripts/tts-say` uses WAV synthesis + `pw-play`. However, direct HTTP `POST /v1/audio/speech` with `response_format: "pcm"` on `ptts-openai-server` (`127.0.0.1:8880`) was live-verified returning `HTTP/1.1 200 OK`, `content-type: audio/pcm`, `transfer-encoding: chunked` (`3,840`-byte `80 ms` frames @ 24 kHz s16le mono), piping cleanly into `pw-play --raw --rate 24000 --format s16 --channels 1 -` (`pw_rc=0`, `pw_err=''`).

## Goals

*   Capture dictation transcripts straight to stdout via `hex dictation start` / `hex dictation stop --print` without touching the clipboard or pasting into focused windows.
*   Keep one chosen agent CLI subprocess warm across turns inside the shared `15`-minute session lease (`docs/designs/on-demand-warm-pool.md`), avoiding per-turn startup overhead.
*   Strip startup context, rules, skills, MCP servers, unused tool schemas, and reasoning effort on the voice profile to minimize TTFT.
*   Stream chunked `audio/pcm` (`24 kHz`, `s16le`, mono) from `127.0.0.1:8880` directly into a single persistent `pw-play` stdin per turn (pure `asyncio.open_connection`, zero `/dev/shm` WAVs, zero per-sentence pops).
*   Support barge-in interrupt (`< 50 ms` to silence `pw-play`, drain queued sentences, and cancel the in-flight agent turn) when the user starts speaking again.
*   Share one small `AgentBackend` interface (`start`, `send_user`, `interrupt`, `close`) across `omp`, `codex`, and `claude` without adding an ACP translation layer.

## Non-Goals

*   Continuous always-on microphone wake-word detection (push-to-talk hotkey only in v1).
*   Replacing `scripts/tts-say` or changing `ptts-openai-server` audio synthesis internals.
*   Adding MCP servers or ACP wrapper processes (`claude-agent-acp`, `codex-acp`).
*   Exposing unrestricted file-editing tools directly in the fast voice profile without explicit opt-in (`--tools=bash` or background handoff).
*   Full-duplex acoustic echo cancellation.

## Open Questions

*   **Question 1 (Default Backend & Tool Scope):** *Decided by author:* keep tool subset and approval mode configurable (`tools`: e.g. `none` or `bash`, `auto_approve`: `true|false`) rather than hard-locking read-only mode.
*   **Question 2 (Codex `0.179.0` Schema Verification):** *Verified live + via `generate-json-schema`:* launch with `codex app-server --listen stdio://` and an isolated `CODEX_HOME` **outside `/tmp`** (e.g., `~/.local/share/omarchy-automation/codex_voice_home` with only `auth.json` symlinked; eliminates 7 external MCPs and config warnings). Verified methods: `initialize` (`94–133 ms`), `thread/start` (`58 ms`, `ephemeral: true`), `turn/start` (`input: [{"type":"text","text":"..."}]`, `effort: "low"`), `item/agentMessage/delta`, `turn/completed`, `turn/interrupt`, and `item/commandExecution/requestApproval`. Live TTFT measured `1.44 s` (cold `codex_apps`) / `0.85 s` warm.
*   **Question 3 (Claude Code Availability):** *Decided (Google AI Mode review):* ship a 15-line `ClaudeStreamJsonAdapter` stub raising `BackendNotInstalledError("claude CLI not found in PATH")` on `start()`. Validate `shutil.which(binary)` inside `AgentBackend.probe()` at startup/selection (warn + fall back to `omp` or fail fast) rather than failing after recording speech.
*   **Question 4 (Barge-In Trigger Source):** *Decided (Google AI Mode review):* hook both `voice.sock` `start` (PTT keydown) and `Esc`×2 via `AbortWatcher` (non-blocking fire-and-forget `{"cmd":"interrupt"}` if `voice.sock` exists). Make `interrupt` state-aware and idempotent: `SPEAKING`/`THINKING` aborts the turn, kills `pw-play`, closes the TTS socket, and unmutes; `LISTENING` cancels Hex dictation, unmutes, and returns to `IDLE`.
*   **Question 5 (Daemon Hosting Topology):** *Decided (Google AI Mode review):* run a separate `oa-voice.service` (`PartOf=oa-session.target`, `After=oa-lease.service`, `Slice=oa-warm.slice`) instead of embedding `voice.sock` inside `oa-lease.service`. Keeps the stdlib memory/OOM supervisor isolated from subprocess hangs and audio state. Do not combine `oa-voice.socket` activation with `PartOf=oa-session.target` without ordering; lazy-spawn the agent CLI on first `voice start`.
*   **Question 6 (TTS HTTP Client):** *Updated after Gemini Neon audit + live `pw-play` test:* replace `http.client` + `asyncio.to_thread` + `/dev/shm` WAVs with a ~35-line pure `asyncio.open_connection("127.0.0.1", 8880)` HTTP/1.1 chunked reader posting `response_format: "pcm"` directly into one `pw-play --raw --rate 24000 --format s16 --channels 1 -` stdin per turn (keeps `dependencies = []`). Eliminates the Linux `conn.sock.close()` fd-refcount hang, thread cancellation complexity, `/dev/shm` temp files, and per-sentence `pw-play` pops; barge-in is simply `tts_task.cancel()` + `pw_proc.terminate()` (`30 ms` → `SIGKILL`).

## Critical User Journeys (CUJs)

### CUJ 1: Push-to-Talk Voice Turn (Happy Path)

*   **Given**: The warm session lease is active with `omp` (`--profile voice`) running over stdio and `ptts-server` warm.
*   **When**: The user taps the voice hotkey to call `voice start` (runs `hex dictation start`), speaks a question, and taps again (`voice stop`).
*   **Then**: `hex dictation stop --print` returns the transcript on stdout (no clipboard paste). The bridge sends the transcript over stdio to `omp`, receives streaming text deltas, flushes the first complete sentence to Phonon TTS immediately while sentence `2` generates, and plays WAV `1` then WAV `2` via `pw-play`.

### CUJ 2: Barge-In Mid-Reply

*   **Given**: The bridge is playing sentence `1` through `pw-play` and synthesizing sentence `2`.
*   **When**: The user triggers `voice start` again to interrupt.
*   **Then**: The bridge terminates the active `pw-play` process, cancels pending TTS synthesis, clears both sentence and WAV queues, sends the backend interrupt frame (`{"type":"abort"}` for `omp`, `turn/interrupt` for `codex`, `control_request/interrupt` for `claude`), and immediately starts `hex dictation start`.

### CUJ 3: Empty Speech / Hex Not Running

*   **Given**: `hex` is stopped (exit code `3`) or hears no speech (exit code `4`).
*   **When**: The user triggers `voice start` or `voice stop`.
*   **Then**: On `start` with exit code `3`, the bridge runs `hex start` and retries `hex dictation start`. On `stop` with exit code `4` (no speech), the bridge treats it as a clean no-op and sends nothing to the agent.

### CUJ 4: Switching Agent Backends

*   **Given**: The user switches config or CLI flag from `--agent omp` to `--agent codex` (or `--agent claude` once installed).
*   **When**: The bridge restarts or spawns a new session.
*   **Then**: The same Hex STT, sentence chunker, TTS WAV queue, barge-in handler, and lease heartbeat loop run unchanged; only the `AgentBackend` subclass changes.

## Technical Plan (Architecture)

```text
Push-to-talk hotkey (`voice start` / `voice stop` / `voice toggle`)
   |
   +-- start:  cancel active pw-play + drain queues + backend.interrupt()
   |           hex dictation start (if exit 3: hex start && retry)
   |
   +-- stop:   hex dictation stop --print  --> raw transcript stdout
                  |
                  v
           AgentBackend.send_user(text)  (persistent stdio subprocess)
             +-- OmpRpcAdapter         (`omp --profile voice --mode rpc --no-ui ...`)
             +-- CodexAppServerAdapter (`codex app-server ...` — verify schema first)
             +-- ClaudeStreamJsonAdapter (`claude -p --input-format stream-json ...`)
                  |  (text deltas)
                  v
           Sentence Chunker (code-fence/table filter, \x00 mask, 5-word floor, comma split 8/15)
                  |  (sentence_queue)
                  v
           TTS Stream Worker (asyncio HTTP/1.1 chunked audio/pcm)
                  |  (3840B / 80ms s16le @ 24kHz frames; no /dev/shm WAVs)
                  v
           Single pw-play --raw stdin per turn (SIGTERM 30ms -> SIGKILL + sink-ID mute restore)
```

### Decision Options for Author Selection

#### A. Unified Multi-Agent Transport

*   **Option 1: Thin Per-CLI Stdio Adapters (`AgentBackend` Protocol)**
    *   *Mechanism*: Define a small Python protocol (`start`, `send_user`, `interrupt`, `close`) with one `~50–70` line subclass per CLI speaking its native stdio JSONL protocol directly (`omp --mode rpc`, `codex app-server`, `claude stream-json`).
    *   *Trade-offs*: Zero extra wrapper processes, zero extra RAM, direct access to CLI-specific low-latency flags (`--thinking off`, `--no-tools`, `--no-judge`, `--effort low`, `PI_NO_TITLE=1`).
    *   *Failure conditions*: Upstream CLI protocol changes require updating that individual adapter.
*   **Option 2: ACP (Agent Client Protocol) Across All Backends**
    *   *Mechanism*: Run `omp acp` directly and third-party Node wrappers (`@agentclientprotocol/claude-agent-acp`, `@agentclientprotocol/codex-acp`) for Claude and Codex.
    *   *Trade-offs*: One wire schema across clients.
    *   *Failure conditions*: Extra Node wrapper processes (`~120+ MB` RSS each), extra serialization hop, and no uniform standard fields for disabling thinking/titles/context stripping.

#### B. Tool Access in the Voice Profile (Decided: Configurable)

*   **Chosen by author:** Make both tool access (`none` vs `bash`, etc.) and approval mode (`auto_approve`) configurable per voice profile/config instead of hard-locking read-only mode.
*   *Accepted trade-off:* Enabling `bash` + `auto_approve` relies on the prompt/user confirmation discipline for destructive shell commands outside `oa act` `rules.toml` gates.

### Verified vs Unverified CLI Details

| Detail | `omp` (`19.8.2`) | `codex` (`0.179.0`) | `claude` |
| :--- | :--- | :--- | :--- |
| Installed locally | **Yes** | **Yes** | **No** |
| Persistent stdio mode | `--mode rpc --no-ui` (live-verified: `ready` in `331–528 ms`) | `codex app-server --listen stdio://` (live-verified: `initialize` `94–133 ms`, `thread/start` `58 ms`) | Stub only (`BackendNotInstalledError`) |
| Verified context/tool stripping flags | `--thinking off --no-context-files --no-rules --no-skills --no-tools` (or `--tools=bash`) `--no-session --auto-approve --no-judge --no-spotlight --system-prompt ...` (note: separate `--profile voice` has empty `~/.omp/profiles/voice/agent/agent.db`; symlink auth or omit `--profile`) | Isolated `CODEX_HOME` outside `/tmp` (`auth.json` symlinked only; avoids external MCPs/warnings). No deprecated `-c` needed | Deferred until `claude` is installed locally |
| Streaming delta event | `{"type":"message_update","assistantMessageEvent":{"type":"text_delta","delta":"..."}}` (verified in binary) | `{"method":"item/agentMessage/delta","params":{"threadId","turnId","itemId","delta"}}` (live-verified) | Deferred |
| Terminal turn event | `agent_end` → `prompt_result` (`agentInvoked`, `status`, `sessionSettled`) → `session_settled` (live-verified) | `{"method":"turn/completed","params":{"threadId","turn":{"id","status"}}}` (live-verified) | Deferred |
| Interrupt mechanism | `{"id":"a1","type":"abort"}` → `{"id":"a1","type":"response","command":"abort","success":true}` (live-verified) | `{"id":N,"method":"turn/interrupt","params":{"threadId","turnId"}}` (schema-verified) | Deferred |

### Stress-Test & Blind Spots (After Browser Gemini Stress-Test)

*   **`SentenceChunker` LLM output traps:** Naive `[.!?]` splitting breaks on short preambles (`"Sure."`), decimals/semver (`3.14`, `19.8.2`), abbreviations (`Dr.`, `e.g.`, `vs.`), ellipses (`...`), file extensions (`.py`, `.service`), markdown (`**`, backticks, links), fenced code blocks, and tables. Use a stateful code-fence/table filter (replacing fenced code blocks with `"Check the screen for the code block."`), mask non-terminal periods with `\x00`, enforce a minimum `5`-word floor for Chunk 0 (merge `"Sure."` into the next sentence), allow Chunk-0 comma splits at `>= 8` words (`>= 15` thereafter), and strip markdown right before TTS POST.
*   **`pw-play` pop, mute leak & sink drift on barge-in:** `SIGKILL` alone can leave an audible HDA/SOF pop and does not mute speakers while Hex opens the mic. Send `SIGTERM`, wait `30 ms`, then `SIGKILL`. Capture the **numeric sink ID** from `wpctl inspect @DEFAULT_AUDIO_SINK@` and prior mute state from `wpctl get-volume <id>` at `voice start`; restore only if this bridge flipped unmuted → muted, inside both `try/finally` and the `SIGTERM` handler.
*   **`asyncio` 64 KiB `StreamReader` limit & unbounded stderr:** `create_subprocess_exec(..., stdout=PIPE)` defaults to `limit=65536` and crashes with `LimitOverrunError` on large JSONL lines from `omp`/`codex`. Pass `limit=4 * 1024 * 1024` (4 MiB), catch `asyncio.LimitOverrunError`, and drain `stderr` into a bounded `collections.deque(maxlen=200)`.
*   **`OmpRpcAdapter` abort vs next-turn race:** Gate `start_turn()` on awaiting the prior abort's `session_settled` (bounded by the `1.5 s` kill/respawn timeout) and tag turns with a monotonic `turn_id` so turn `N`'s late terminal event can never close turn `N+1`.
*   **Mid-turn lease expiry:** Call `touch_lease()` at turn start, at TTS start, and on a `60 s` heartbeat while in `THINKING`/`SPEAKING` so `oa-lease.service` never reaps `ptts-openai-server` mid-reply.
*   **Unix socket TOCTOU, stale socket & `RuntimeDirectoryPreserve`:** Set `RuntimeDirectory=oa`, `RuntimeDirectoryMode=0700`, and `RuntimeDirectoryPreserve=yes` in `oa-voice.service` (so stopping voice never wipes `lease.sock`), and `unlink(missing_ok=True)` `voice.sock` before `bind()`. Keep isolated `CODEX_HOME` at mode `0700` outside `/tmp`.
*   **Voice + `--auto-approve` + `--tools=bash` safety:** Keep `--no-tools` as default profile; when tools are enabled, log every executed command to journald/stderr.
*   **`omp --profile voice` auth & model availability:** Separate `--profile voice` uses its own `~/.omp/profiles/voice/agent/agent.db` (missing auth). Either symlink `~/.omp/agent/agent.db` or omit `--profile voice` while keeping isolation flags (`--no-context-files --no-rules --no-skills --no-tools --no-session`). Keep `--model` configurable (during testing, `github-copilot/gpt-6.1-sol` and `claude-haiku-4.5` returned HTTP 400 `model_not_supported`, `antigravity-cli/gemini-3.8-flash` returned unknown model, and `antigravity-cli/gemini-4-hydrogen` stalled on ACP startup).
*   **TTS model & `ptts-openai-server` local benchmark (`i5-13500H + Iris Xe`):** Google AI Mode selected `gradium/phonon-31m-en` (Apache 2.0, Elo `2,098` > Kokoro-82M `2,043`, streaming `80 ms` frames) as best fit for English CPU/Intel-iGPU voice agents (runner-ups: `Kokoro-82M-int8-ov` for tricky-text normalization/multilingual, `Pocket TTS` for CPU cloning, `KittenTTS 2` for `<50 MB` RAM). Local `ptts-openai-server` test (`5.20–5.36 s` audio):
    *   `--device vulkan` (f32): ready `1,219 ms`, TTFA **`47.7–49.5 ms`**, total `929.9–952.9 ms` (`0.178–0.179` RTF), `VmRSS` `48.7 MB` + `drm-resident-system0` `230.4 MB` = **`~279 MB` total** (winner on startup, TTFA, and total RAM).
    *   `--device cpu --quant q8_0`: ready `1,514 ms`, TTFA `63.4–71.8 ms`, total **`788.6–826.4 ms`** (`0.147–0.154` RTF), `VmRSS` `323.8 MB`.
    *   `--device cpu` (f32): ready `1,460 ms`, TTFA `67.1–129.2 ms`, total `859.0–1,026.7 ms` (`0.165–0.194` RTF), `VmRSS` `417.9 MB`.
    *   HTTP `response_format: "pcm"` returned `200 OK` with `content-type: audio/pcm`, `transfer-encoding: chunked` (`3,840`-byte `80 ms` chunks @ 24 kHz s16le mono, `48.7–157.0 ms` first chunk) and piped cleanly into `pw-play --raw --rate 24000 --format s16 --channels 1 -` (`pw_rc=0`, `pw_err=''`). Default to pure-`asyncio` chunked PCM streaming into one `pw-play` stdin per turn (no `/dev/shm` WAVs); do an audible ear-test on first live run to confirm no pops/underruns.
*   **GPU-serialized Phonon TTS cancellation:** Track `active_synth_task` and call `active_synth_task.cancel()` immediately on barge-in, closing the `asyncio` HTTP writer so `ptts-openai-server` stops streaming promptly, then terminate `pw-play` (`SIGTERM`, `30 ms`, `SIGKILL`, catching `BrokenPipeError`).
*   **Agent abort race & `omp` slash-command deadlock:**
    *   `abort` / `turn/interrupt` is asynchronous: trailing `text_delta` frames must be discarded while `_aborted=True` until the terminal event (`agent_end` / `turn/completed` / `result`) arrives (with a `1.5 s` timeout killing and respawning a hung subprocess).
    *   In `omp --mode rpc`, utterances starting with `/` return `agentInvoked: false` and never emit `agent_start`/`agent_end` — check that response field to avoid deadlock. Insert `\n` into `SentenceChunker` on `tool_execution_start`, and set `PI_NO_TITLE=1`.
    *   Always spawn CLIs with `stderr=PIPE` drained by a background logger (never `stderr=STDOUT`) so deprecation notices do not break `json.loads()`.
*   **`codex-cli 0.179.0` `CODEX_HOME` & lazy CLI warm-up:** `CODEX_HOME` must reside outside `/tmp` (otherwise Codex emits a helper-binary warning). Avoid blocking `oa-session.target` wake on `omp`/`codex` startup: lazy-spawn the CLI subprocess on `voice start` so it initializes while the user speaks (`2–4 s` into Hex STT).
*   **`hex dictation cancel`:** Verified in `hex dictation --help`: discards the active recording without transcribing, pasting, or saving (use this on `Esc`×2 when state is `LISTENING`).
*   **`claude` permission deadlock & unverified schema:** Not installed locally yet; ship a 15-line stub raising `BackendNotInstalledError` and gate selection with `shutil.which("claude")` inside `probe()` so voice recording never starts for an unavailable backend (remember `can_use_tool` `control_request` handling when `auto_approve=False` once implemented).
*   **`conn.sock.close()` Linux hang (avoided):** Eliminated by switching to pure `asyncio.open_connection("127.0.0.1", 8880)` HTTP/1.1 chunked streaming; cancellation closes the transport cleanly on the event loop thread with no blocked worker threads.
*   **Separate `oa-voice.service` ordering:** Avoid socket-activating `oa-voice.service` alongside `PartOf=oa-session.target` without explicit ordering. Start it with `PartOf=oa-session.target` + `After=oa-lease.service` (`~22 MB` RSS, `< 60 ms` boot) and lazy-spawn the agent CLI on first `voice start`.
*   **`Esc`×2 race with active dictation:** `AbortWatcher` sends non-blocking fire-and-forget `{"cmd":"interrupt"}` to `voice.sock` only when the socket exists. `interrupt` must handle `LISTENING` (cancel Hex dictation + unmute → `IDLE`) as well as `SPEAKING`/`THINKING`.
*   **Configurable `tools` + `auto_approve` risk:** Enabling `bash` + `auto_approve` relies on user caution for destructive shell commands outside `oa act` `rules.toml` gates.

## Alternatives Considered

### Alternative A: One-Shot `omp -p` / `codex exec` Per Utterance

*   **Pros**: Simplest wrapper (`subprocess.run` per turn); zero persistent state or interrupt framing.
*   **Cons**: Pays full runtime startup, auth check, and context/tool loading on every spoken turn.
*   **Reason for Rejection**: Violates real-time conversational latency goals.

### Alternative B: Call `omarchy dictation stop` Instead of `hex dictation stop --print`

*   **Pros**: Works with alternate dictation backends (`voxtype`, `superwhisper`).
*   **Cons**: `omarchy-dictation-hex` pastes the transcript into the focused window and overwrites clipboard flow instead of returning stdout to the bridge.
*   **Reason for Rejection**: Breaks routing transcripts directly to the voice agent.

### Alternative C: Raw PCM Streaming to `ptts-openai-server` (`--stream`)

*   **Pros**: Marginally lower TTFA than waiting for the first short sentence WAV.
*   **Cons**: Broken with `ptts-openai-server` (pinned local finding in `~/.agents/memories/mistakes.md`).
*   **Reason for Rejection**: Unreliable audio playback; sentence-level WAV pipelining is stable with the current backend.

### Alternative D: Unify Backends via ACP Wrappers

*   **Pros**: Single wire protocol.
*   **Cons**: Extra Node.js wrappers for `claude` and `codex`, `~120+ MB` extra RAM, double JSON serialization, and hides latency flags (`--thinking off`, `model_reasoning_effort`).
*   **Reason for Rejection**: Unnecessary overhead for a local voice bridge.

## Non-Functional Requirements

*   **Security & Privacy**: Isolate voice profiles (`omp --profile voice`, separate `CODEX_HOME` with only `auth.json` symlinked) so coding context files and MCP secrets never leak into voice prompts. Log transcripts only if explicitly opted in.
*   **Performance & Latency**: Track per-turn `stt_stop_ms`, `agent_ttft_ms`, `first_sentence_tts_ms`, and `barge_in_kill_ms`.
*   **Rollout & Rollback**: Run as an optional CLI / systemd service; existing `omarchy dictation` hotkey behavior stays untouched unless the user explicitly binds the new voice trigger.

### Additional Resources

*   `./scripts/tts-say`
*   `./systemd/ptts-server.service`
*   `./systemd/oa-session.target`
*   `./systemd/oa-lease.service`
*   `docs/designs/on-demand-warm-pool.md`
*   `~/.agents/memories/mistakes.md` (Phonon TTS `--stream` limitation)

### Future Improvements

*   **`voxtype` / `superwhisper` stdout adapters**: Support alternate `omarchy-default-dictation` backends if they expose non-pasting stdout flags.
*   **`oa observe` visual grounding hook**: Allow explicit voice queries like "what is on screen?" to attach a compact `oa observe` summary to the turn without loading all tools permanently.

--------------------------------------------------------------------------------

## Detailed Implementation Plan

### Target Files to Create/Modify

#### 1. `scripts/voice_backends.py` (Create)

*   **Type / Scope**: Python module (`< 260` lines, stdlib `asyncio`).
*   **Proposed Changes**: Define `AgentBackend` protocol (`probe()`, `start()`, `send_user(text) -> AsyncIterator[str]`, `interrupt()`, `close()`), `BackendNotInstalledError`, `OmpRpcAdapter` (with `PI_NO_TITLE=1`, `agentInvoked: false` slash-command guard, `\n` on `tool_execution_start`, `stderr=PIPE` drain), `CodexAppServerAdapter` (verified against `codex app-server generate-json-schema`, `--stdio` + isolated `CODEX_HOME`, no deprecated `-c`), and a 15-line `ClaudeStreamJsonAdapter` stub raising `BackendNotInstalledError` on `start()`. Factory checks `shutil.which()` via `probe()` at startup/selection.

#### 2. `scripts/voice_tts.py` (Create)

*   **Type / Scope**: Python module (`< 200` lines, stdlib).
*   **Proposed Changes**: Implement `SentenceChunker` (stateful code-fence/table filter, `\x00` masking for abbreviations/decimals/extensions, 5-word Chunk-0 floor, Chunk-0 comma split at `>= 8` words / `>= 15` thereafter, markdown strip before TTS), pure `asyncio.open_connection("127.0.0.1", 8880)` HTTP/1.1 chunked `response_format: "pcm"` reader (one retry on stale connection / disconnect), one `pw-play --raw --rate 24000 --format s16 --channels 1 -` process per turn fed sequentially, `active_synth_task.cancel()` + `SIGTERM` (`30 ms`) → `SIGKILL` (catching `BrokenPipeError`), and numeric-sink-ID `wpctl` echo guard (restored in `try/finally` and `SIGTERM`).

#### 3. `scripts/voice_bridge.py` (Create)

*   **Type / Scope**: Daemon/CLI entrypoint (`< 260` lines, stdlib).
*   **Proposed Changes**: Listen on `$XDG_RUNTIME_DIR/oa/voice.sock` (mode `0600`) for `start`, `stop`, `toggle`, `interrupt`, and `status`. State-aware idempotent `interrupt` handles `SPEAKING`/`THINKING` (abort turn + kill `pw-play` + close TTS socket + restore prior mute state → `IDLE`) and `LISTENING` (`hex dictation cancel` + restore prior mute state → `IDLE`). Call `hex dictation start` (launching `hex start` on exit `3`) and `hex dictation stop --print` (ignoring exit `4`). Lazy-spawn the agent CLI on first `voice start`. Send `wake_lease()` / `touch_lease()` (`docs/designs/on-demand-warm-pool.md`) on turns.

#### 4. `systemd/oa-voice.service` (Create) & `systemd/oa-session.target` / `scripts/setup_integrations.py` (Modify)

*   **Type / Scope**: systemd user unit + integration wiring.
*   **Proposed Changes**: `PartOf=oa-session.target`, `After=oa-lease.service`, `Slice=oa-warm.slice`, `RuntimeDirectory=oa`, `RuntimeDirectoryMode=0700`, `RuntimeDirectoryPreserve=yes`, `TimeoutStopSec=5`, `Restart=on-failure` (no socket activation alongside `PartOf=oa-session.target`). Add `oa-voice.service` to `oa-session.target` `Wants=` and `setup_integrations.py`.

#### 5. `scripts/safety.py` / `scripts/daemon.py` (Modify)

*   **Type / Scope**: Minimal hook (`< 20` lines).
*   **Proposed Changes**: On `Esc`×2 in `AbortWatcher`, send a non-blocking fire-and-forget `{"cmd":"interrupt"}` to `$XDG_RUNTIME_DIR/oa/voice.sock` if it exists (swallow `FileNotFoundError`/`OSError` so desktop abort is never blocked).

#### 6. `tests/test_voice_bridge.py` (Create)

*   **Type / Scope**: Unit tests.
*   **Proposed Changes**: Cover `SentenceChunker` edge cases (preambles like `"Sure."`, abbreviations, `3.14`/`19.8.2`, ellipses, `.py`, fenced code blocks, tables, markdown stripping), chunked HTTP/1.1 PCM framing + stale-connection retry + cancel barge-in, `turn_id` stale-event rejection and abort-before-next-turn gating, `4 MiB` `StreamReader` line handling + bounded stderr deque, numeric-sink-ID `wpctl` mute/restore (including pre-muted sink no-op), state-aware `interrupt` for `SPEAKING`/`THINKING`/`LISTENING`, `hex` exit-code `3`/`4` handling, `probe()`/`BackendNotInstalledError` for `ClaudeStreamJsonAdapter`, and mocked stdio JSONL round-trips for `OmpRpcAdapter` and `CodexAppServerAdapter` (including `omp` `agentInvoked: false`).

### Verification Plan

*   **Unit Tests**: `uv run pytest -q`
*   **Static Analysis & Linting**: `uv run ruff check scripts/ tests/`
*   **Protocol Checks (before coding adapters)**:
    *   Smoke-test `omp --profile voice --mode rpc --no-ui --thinking off --no-context-files --no-rules --no-skills --no-tools --no-session --auto-approve` over stdio and confirm exact JSON event names.
    *   Run `codex app-server generate-json-schema --out <scratch_dir>` and confirm exact `initialize`, `thread/start`, `turn/start`, and `turn/interrupt` fields for `0.179.0`.
*   **Manual E2E**:
    *   Verify `voice start` → speak → `voice stop` plays spoken sentences without changing clipboard or pasting into the active terminal.
    *   Trigger `voice start` mid-sentence and verify playback stops within `< 50 ms`, no stale audio plays afterward, and temp WAVs are cleaned up.

--------------------------------------------------------------------------------

*Drafted with EGM*
