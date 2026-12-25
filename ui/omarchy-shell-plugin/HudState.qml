import QtQuick
import Quickshell
import Quickshell.Io

// Single NDJSON Socket client connected to $XDG_RUNTIME_DIR/oa/hud.sock.
QtObject {
  id: state

  property string session: "OFF"       // OFF | WAKING | STANDBY | ACTING | YIELDED | GUARDRAIL | P1 | ERROR
  property string voice: "IDLE"        // IDLE | MUTED | LISTENING | TRANSCRIBING | THINKING | SPEAKING
  property string phase: "idle"        // idle | listening | recording | transcribing | thinking | tool_running | speaking | error
  property bool ducked: false
  property int turnId: 0
  property int queuedCount: 0
  property int lastHubSeq: 0
  property string displayText: ""
  property string meterText: ""
  property string errorText: ""
  property real sinceMs: 0
  property real heartbeatMs: 0
  property int ttlSec: 0
  property real rmsLevel: 0.0
  property string rmsSource: "tts"
  property bool captureMasked: false
  property bool hudHidden: false
  property bool controlsOpen: false
  property bool degradedDot: false
  property bool staleHeartbeat: false
  property string elapsedText: "0:00"
  property var swarmWorkers: []        // [{ id, agent, status }]
  signal swarmPulse(string fromId, string toId)

  property var gate: null              // { kind, id, title, body, destructive, options }
  property var panel: null             // { id, mode, title, query, placeholder, anchor, x, y, width, items }
  property real gateLockUntil: 0
  property var auditItems: []          // [{ ts, op, ctx }]
  property var health: ({ lease: "ok", voice: "ok", tts: "ok", oa: "ok" })
  property var config: ({ backend: "codex", model: "", tools: "none", auto_approve: "off" })

  // Asymmetric anti-jitter width target (24px buckets).
  property real targetPillWidth: 132
  property real _pendingShrinkWidth: 132
  signal stateCommitted()

  readonly property string sockPath: {
    var base = Quickshell.env("XDG_RUNTIME_DIR")
    return ((base && base.length > 0) ? base : "/run/user/1000") + "/oa/hud.sock"
  }

  // 4D tesseract + ASCII micro-glyphs show ALL session/loading/voice states (Super+H session, Super+Shift+H hide).
  readonly property bool tesseractVisible: !state.hudHidden && (state.session !== "OFF" || state.voice !== "IDLE" || state.swarmWorkers.length > 0)
  // Single-line pill opens ONLY for actual transcription/response text or interactive/error prompts.
  readonly property bool pillVisible: (
    state.displayText.length > 0
    || state.session === "GUARDRAIL"
    || state.session === "P1"
    || state.session === "YIELDED"
    || state.session === "ERROR"
  )
  readonly property bool isVisible: state.tesseractVisible
  readonly property bool isGuardrail: state.session === "GUARDRAIL" && state.gate !== null
  readonly property bool isP1: state.session === "P1" && state.gate !== null
  readonly property bool panelOpen: state.panel !== null
  readonly property bool isError: state.session === "ERROR"
  readonly property bool isVoiceActive: (
    state.voice === "LISTENING"
    || state.voice === "RECORDING"
    || state.voice === "PROCESSING"
    || state.voice === "SPEAKING"
    || state.voice === "TRANSCRIBING"
    || state.voice === "THINKING"
  )
  readonly property bool shimmerActive: state.displayText.length > 0 && (
    state.voice === "PROCESSING"
    || state.voice === "THINKING"
    || state.voice === "TRANSCRIBING"
    || state.session === "ACTING"
  )
  readonly property bool onOverlay: state.session === "ACTING" || state.session === "GUARDRAIL" || state.session === "P1" || state.session === "ERROR" || state.voice === "LISTENING" || state.voice === "SPEAKING"
  readonly property bool ttlWarn: state.session === "STANDBY" && state.ttlSec > 0 && state.ttlSec < 120

  function formatMmSs(sec) {
    var s = Math.max(0, Math.floor(sec))
    var m = Math.floor(s / 60)
    var r = s % 60
    return m + ":" + (r < 10 ? "0" : "") + r
  }

  function isDestructiveCmd(text) {
    var t = String(text || "").toLowerCase()
    return /\b(rm\s|sudo\s|dd\s|mkfs|chmod\s+-r|shutdown|reboot)\b|\|\s*sh\b/.test(t)
  }

  function updateDesiredWidth(rawPx, minPx, immediate) {
    var q = Math.min(740, Math.max(minPx, Math.ceil(rawPx / 24) * 24))
    if (immediate) {
      shrinkTimer.stop()
      growTimer.stop()
      state.targetPillWidth = q
      state._pendingShrinkWidth = q
      return
    }
    if (q > state.targetPillWidth) {
      shrinkTimer.stop()
      growTimer.pendingWidth = q
      if (!growTimer.running) growTimer.start()
    } else if (q < state.targetPillWidth - 48) {
      state._pendingShrinkWidth = q
      if (!shrinkTimer.running) shrinkTimer.start()
    } else {
      shrinkTimer.stop()
    }
  }

  function sendCmd(obj) {
    if (!sock.connected) return
    sock.write(JSON.stringify(obj) + "\n")
    sock.flush()
  }

  function replyGate(value) {
    if (!state.gate) return
    if (value === "approve" && Date.now() < state.gateLockUntil) return
    var gid = state.gate.id || ""
    state.sendCmd({ cmd: "gate_reply", id: gid, value: value })
    state.gate = null
    state.session = "STANDBY"
    state.controlsOpen = false
  }

  function replyPanel(status, value, query) {
    if (!state.panel) return
    var pid = String(state.panel.id || "")
    var mode = String(state.panel.mode || "sessions")
    state.sendCmd({ cmd: "panel_reply", id: pid, mode: mode, status: status, value: value || "", query: query || "" })
    if (status === "selected" || status === "cancelled") state.panel = null
  }

  function handleMessage(line) {
    var trimmed = String(line || "").trim()
    if (trimmed.length === 0) return
    var msg = null
    try { msg = JSON.parse(trimmed) } catch (e) { return }
    if (!msg || typeof msg !== "object") return
    var t = msg.t || ""
    if (t === "state") {
      if (msg.hub_seq !== undefined) {
        var hSeq = Number(msg.hub_seq) || 0
        if (hSeq > 0 && hSeq <= state.lastHubSeq) return
        if (hSeq > 0) state.lastHubSeq = hSeq
      }
      if (msg.session !== undefined) state.session = String(msg.session)
      if (msg.voice !== undefined) state.voice = String(msg.voice)
      if (msg.phase !== undefined) state.phase = String(msg.phase)
      if (msg.ducked !== undefined) state.ducked = !!msg.ducked
      if (msg.turn_id !== undefined) state.turnId = Number(msg.turn_id) || 0
      if (msg.queued_count !== undefined) state.queuedCount = Math.max(0, Number(msg.queued_count) || 0)
      if (msg.text !== undefined) state.displayText = String(msg.text).replace(/\s+/g, " ").trim()
      if (msg.ttl_sec !== undefined) state.ttlSec = Number(msg.ttl_sec) || 0
      if (msg.error !== undefined) state.errorText = String(msg.error)
      if (msg.since_ms !== undefined) state.sinceMs = Number(msg.since_ms) || 0
      if (msg.heartbeat_ms !== undefined) {
        state.heartbeatMs = Number(msg.heartbeat_ms) || 0
        state.staleHeartbeat = false
      }
      if (state.session === "OFF") {
        state.controlsOpen = false
        state.gate = null
        state.panel = null
        state.phase = "idle"
        state.ducked = false
        state.queuedCount = 0
        state.meterText = ""
      }
      if (state.voice === "IDLE") {
        state.rmsLevel = 0.0
        state.ducked = false
      }
      if (state.voice === "LISTENING" || state.voice === "RECORDING") state.meterText = ""
      state.stateCommitted()
    } else if (t === "panel") {
      var act = String(msg.action || "open")
      var pid = String(msg.id || "")
      if (act === "close") {
        if (pid.length === 0 || (state.panel && String(state.panel.id || "") === pid)) state.panel = null
      } else if (act === "update" && state.panel) {
        var merged = Object.assign({}, state.panel, msg)
        state.panel = merged
      } else {
        state.panel = msg
      }
    } else if (t === "rms") {
      state.rmsLevel = Math.max(0.0, Math.min(1.0, Number(msg.level) || 0.0))
      state.rmsSource = String(msg.source || "tts")
    } else if (t === "meter") {
      state.meterText = String(msg.text || "").trim()
    } else if (t === "gate") {
      if (msg.kind === "clear") {
        state.gate = null
        if (state.session === "GUARDRAIL" || state.session === "P1") state.session = "STANDBY"
      } else {
        state.gate = msg
        state.controlsOpen = false
        state.gateLockUntil = Date.now() + 300
        state.session = msg.kind === "p1_select" ? "P1" : "GUARDRAIL"
      }
    } else if (t === "audit" && Array.isArray(msg.items)) {
      state.auditItems = msg.items
    } else if (t === "health") {
      state.health = {
        lease: msg.lease || "ok",
        voice: msg.voice || "ok",
        tts: msg.tts || "ok",
        oa: msg.oa || "ok"
      }
      state.degradedDot = (state.health.tts !== "ok" || state.health.voice !== "ok" || state.health.oa !== "ok")
    } else if (t === "config") {
      state.config = {
        backend: msg.backend || "codex",
        model: msg.model || "",
        tools: msg.tools || "none",
        auto_approve: msg.auto_approve || "off"
      }
    } else if (t === "capture_mask") {
      state.captureMasked = !!msg.hide
    } else if (t === "hud_hidden") {
      state.hudHidden = !!msg.hide
    } else if (t === "swarm" && Array.isArray(msg.workers)) {
      state.swarmWorkers = msg.workers
    } else if (t === "swarm_link") {
      state.swarmPulse(String(msg.from || "parent"), String(msg.to || "parent"))
    }
  }

  property Timer growTimer: Timer {
    interval: 100
    repeat: false
    property real pendingWidth: 56
    onTriggered: state.targetPillWidth = Math.max(state.targetPillWidth, pendingWidth)
  }

  property Timer shrinkTimer: Timer {
    interval: 600
    repeat: false
    onTriggered: state.targetPillWidth = state._pendingShrinkWidth
  }

  // Runs ONLY while ACTING (strict 0 fps in STANDBY/YIELDED/GUARDRAIL/OFF).
  property Timer actingTick: Timer {
    interval: 1000
    repeat: true
    running: state.session === "ACTING"
    onTriggered: {
      var now = Date.now()
      state.elapsedText = state.formatMmSs((now - state.sinceMs) / 1000)
      state.staleHeartbeat = state.heartbeatMs > 0 && (now - state.heartbeatMs) > 8000
    }
  }

  property Timer reconnectTimer: Timer {
    interval: 1500
    repeat: false
    onTriggered: if (!sock.connected) sock.connected = true
  }

  property Socket sock: Socket {
    path: state.sockPath
    connected: true
    onConnectedChanged: {
      if (connected) {
        state.lastHubSeq = 0
        write('{"cmd":"subscribe"}\n')
        flush()
      } else {
        reconnectTimer.restart()
      }
    }
    parser: SplitParser {
      onRead: function(line) { state.handleMessage(line) }
    }
  }
}
