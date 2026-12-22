import QtQuick
import Quickshell
import Quickshell.Hyprland
import Quickshell.Io
import Quickshell.Wayland
import qs.Commons
import qs.Commons as Commons
import "components"
import "components/HudHelpers.js" as Hud

// Fixed-size top-flush morphing notch overlay with P0..P3 priority queue & AXI IPC.
Item {
  id: root

  property var shell: null
  property var manifest: null

  // P0: Blocking Confirm state
  property bool opened: false
  property string requestId: ""
  property string subtitle: ""
  property string title: ""
  property var details: []
  property string customAllowLabel: ""
  property string customCancelLabel: ""
  property int timeoutMs: 30000
  property real countdownProgress: 1.0

  // P1: Blocking Option Selector state
  property bool selectOpen: false
  property string selectId: ""
  property string selectSubtitle: ""
  property string selectTitle: ""
  property var selectOptions: []
  property int selectTimeoutMs: 30000
  property real selectProgress: 1.0

  // P2: Hub Drawer + P3 Status / Checklist state
  property bool hubOpen: false
  property bool statusInputOpen: false
  property bool bannerVisible: false
  property real bannerOffsetX: 0
  property string bannerSource: ""
  property string bannerState: "idle"
  property string bannerTitle: ""
  property string bannerSubtitle: ""
  property string bannerKicker: ""
  property int bannerStep: 0
  property int bannerTotal: 0
  property real bannerProgress: -1
  property var bannerSteps: []
  property string bannerCtaLabel: ""
  property string bannerCtaId: ""
  property var bannerSeqBySource: ({})
  property var tasks: []

  // Shared lifecycle, focus tracking, lockout, and atomic write queue
  property int requestSerial: 0
  property string lastId: ""
  property string lastDecision: ""
  property var decisionsById: ({})
  property var pendingWrites: []
  property double lockoutUntil: 0
  property string lastWindowAddress: ""
  property string ctxApp: ""
  property string ctxSelection: ""
  property bool _prevNeedsKeyboard: false

  readonly property var focusedShellScreen: {
    var mon = Hyprland.focusedMonitor
    if (!mon) return null
    var screens = Quickshell.screens
    for (var i = 0; i < screens.length; i++) {
      if (screens[i].name === mon.name) return screens[i]
    }
    return null
  }

  readonly property string activeMode: {
    if (root.opened) return "confirm"
    if (root.selectOpen) return "select"
    if (root.hubOpen) return "hub"
    if (root.bannerVisible) return "status"
    return "hidden"
  }
  readonly property bool needsKeyboard: root.opened || root.selectOpen || root.hubOpen || root.statusInputOpen

  readonly property string runtimeDir: {
    var base = Quickshell.env("XDG_RUNTIME_DIR")
    return (base && base.length > 0) ? (base + "/omarchy-hud") : ("/tmp/omarchy-hud-" + (Quickshell.env("USER") || "user"))
  }

  onNeedsKeyboardChanged: {
    if (root.needsKeyboard && !root._prevNeedsKeyboard) {
      focusCaptureProc.running = true
      if (root.hubOpen || root.statusInputOpen) selectionCaptureProc.running = true
    } else if (!root.needsKeyboard && root._prevNeedsKeyboard) {
      focusRestoreTimer.restart()
    }
    root._prevNeedsKeyboard = root.needsKeyboard
  }

  Commons.Translations { id: strings; directory: Qt.resolvedUrl("i18n") }

  function nextId(raw) {
    root.requestSerial += 1
    return Hud.sanitizeId(raw, "req", root.requestSerial)
  }

  function resultPathFor(id) { return root.runtimeDir + "/prompt_" + id + ".json" }

  function recordDecision(id, decision) {
    var next = ({}), keys = Object.keys(root.decisionsById), start = Math.max(0, keys.length - 31)
    for (var i = start; i < keys.length; i++) next[keys[i]] = root.decisionsById[keys[i]]
    next[id] = decision
    root.decisionsById = next; root.lastId = id; root.lastDecision = decision
  }

  function enqueueWrite(id, extraObj) {
    var payload = ({ id: id, decidedAt: Date.now() })
    for (var k in extraObj) payload[k] = extraObj[k]
    var next = root.pendingWrites.slice()
    next.push({ dir: root.runtimeDir, path: resultPathFor(id), payload: JSON.stringify(payload) })
    root.pendingWrites = next
    drainWrites()
  }

  function drainWrites() {
    if (resultWriter.running || root.pendingWrites.length === 0) return
    var job = root.pendingWrites[0]
    root.pendingWrites = root.pendingWrites.slice(1)
    resultWriter.command = ["sh", "-c", 'mkdir -p "$1" && printf "%s\\n" "$3" > "$2.tmp" && mv -f "$2.tmp" "$2"', "omarchy-hud-write", job.dir, job.path, job.payload]
    resultWriter.running = true
  }

  Process { id: resultWriter; onExited: root.drainWrites() }
  Process { id: steerRunner }

  Process {
    id: focusCaptureProc
    command: ["sh", "-c", "hyprctl activewindow -j 2>/dev/null || true"]
    stdout: StdioCollector {
      onStreamFinished: {
        try {
          var obj = JSON.parse(text || "{}")
          if (obj && obj.address && obj.address !== "0x0") {
            root.lastWindowAddress = String(obj.address)
            root.ctxApp = Hud.sanitizeLine(obj["class"] || obj.initialClass || "", 32)
          }
        } catch (e) {}
      }
    }
  }

  Process {
    id: selectionCaptureProc
    command: ["sh", "-c", "timeout 0.2 wl-paste --primary --no-newline 2>/dev/null | head -c 180 || true"]
    stdout: StdioCollector {
      onStreamFinished: {
        root.ctxSelection = Hud.sanitizeLine(text || "", 120)
      }
    }
  }

  Process {
    id: focusRestoreProc
    property string addr: ""
    command: ["sh", "-c", 'cur=$(hyprctl activewindow -j 2>/dev/null | sed -n \'s/.*"address": "\\([^"]*\\)".*/\\1/p\'); [ -z "$cur" ] && hyprctl dispatch focuswindow "address:$1" >/dev/null 2>&1 || true', "restore", focusRestoreProc.addr]
  }

  Timer {
    id: focusRestoreTimer
    interval: 22; repeat: false
    onTriggered: {
      if (!root.needsKeyboard && root.lastWindowAddress !== "") {
        focusRestoreProc.addr = root.lastWindowAddress
        focusRestoreProc.running = true
      }
    }
  }

  function finalizeConfirm(decision) {
    if (!root.opened && root.requestId === "") return
    var id = root.requestId
    confirmExpiry.stop(); confirmAnim.stop()
    root.opened = false; root.requestId = ""
    if (id !== "") { root.recordDecision(id, decision); root.enqueueWrite(id, { decision: decision }) }
    if (root.selectOpen) root.lockoutUntil = Date.now() + 250
  }

  function finalizeSelect(decision, index, optionId, label) {
    if (!root.selectOpen && root.selectId === "") return
    var id = root.selectId
    selectExpiry.stop(); selectAnim.stop()
    root.selectOpen = false; root.selectId = ""
    if (id !== "") {
      root.recordDecision(id, decision)
      root.enqueueWrite(id, { decision: decision, index: index, optionId: optionId || "", label: label || "" })
    }
  }

  function openConfirm(payloadJson) {
    var p = ({}); try { p = JSON.parse(payloadJson || "{}") } catch (e) {}
    if (root.opened && root.requestId !== "") root.finalizeConfirm("cancel")
    var id = nextId(p.id), ms = Number(p.timeoutMs !== undefined ? p.timeoutMs : (p.timeoutSec !== undefined ? Number(p.timeoutSec) * 1000 : 30000))
    root.requestId = id
    root.subtitle = Hud.sanitizeLine(p.subtitle !== undefined ? p.subtitle : p.app, 120)
    root.title = Hud.sanitizeLine(p.title !== undefined ? p.title : (p.question !== undefined ? p.question : p.action), 220)
    root.details = Hud.parseDetails(p.details !== undefined ? p.details : (p.detail !== undefined ? p.detail : p.body))
    root.customAllowLabel = Hud.sanitizeLine(p.allowLabel, 40)
    root.customCancelLabel = Hud.sanitizeLine(p.cancelLabel, 40)
    root.timeoutMs = Math.max(1000, Math.min(300000, Math.round(isFinite(ms) && ms > 0 ? ms : 30000)))
    root.countdownProgress = 1.0; root.lockoutUntil = Date.now() + 250; root.opened = true
    confirmExpiry.interval = root.timeoutMs; confirmExpiry.restart(); confirmAnim.restart()
    Qt.callLater(function() { keyCatcher.forceActiveFocus() })
    return id
  }

  function openSelect(payloadJson) {
    var p = ({}); try { p = JSON.parse(payloadJson || "{}") } catch (e) {}
    if (root.selectOpen && root.selectId !== "") root.finalizeSelect("cancel", -1, "", "")
    var id = nextId(p.id), ms = Number(p.timeoutMs !== undefined ? p.timeoutMs : 30000)
    root.selectId = id
    root.selectSubtitle = Hud.sanitizeLine(p.subtitle !== undefined ? p.subtitle : p.app, 120)
    root.selectTitle = Hud.sanitizeLine(p.title || p.question || "Choose an option", 180)
    root.selectOptions = Hud.parseOptions(p.options)
    selectCard.selectedIndex = 0
    root.selectTimeoutMs = Math.max(1000, Math.min(300000, Math.round(isFinite(ms) && ms > 0 ? ms : 30000)))
    root.selectProgress = 1.0; root.lockoutUntil = Date.now() + 250; root.selectOpen = true
    selectExpiry.interval = root.selectTimeoutMs; selectExpiry.restart(); selectAnim.restart()
    Qt.callLater(function() { keyCatcher.forceActiveFocus() })
    return id
  }

  function showStatusOrChecklist(payloadJson) {
    var p = ({}); try { p = JSON.parse(payloadJson || "{}") } catch (e) {}
    var txt = Hud.sanitizeLine(p.title !== undefined ? p.title : p.text, 120)
    var src = Hud.sanitizeLine(p.source || "default", 40)
    if (txt === "" && (!Array.isArray(p.steps) || p.steps.length === 0)) { hideBanner(src); return "cleared" }
    if (root.bannerVisible && src === "automation" && root.bannerSource !== "" && root.bannerSource !== "automation" && Hud.sanitizeLine(p.state || "", 32) !== "waiting_confirm") return "busy"
    if (p.seq !== undefined && Number(p.seq) < (root.bannerSeqBySource[src] || 0)) return "stale"
    if (p.seq !== undefined) root.bannerSeqBySource[src] = Number(p.seq)
    root.bannerSource = src; root.bannerState = Hud.sanitizeLine(p.state || "acting", 32)
    root.bannerTitle = txt; root.bannerSubtitle = Hud.sanitizeLine(p.subtitle, 100)
    root.bannerKicker = Hud.sanitizeLine(p.kicker, 60)
    root.bannerStep = Math.max(0, Math.round(Number(p.step || 0))); root.bannerTotal = Math.max(0, Math.round(Number(p.total || 0)))
    root.bannerProgress = p.progress !== undefined ? Number(p.progress) : (root.bannerTotal > 0 ? root.bannerStep / root.bannerTotal : -1)
    root.bannerSteps = Hud.parseSteps(p.steps)
    root.bannerCtaLabel = Hud.sanitizeLine(p.ctaLabel, 32)
    root.bannerCtaId = root.bannerCtaLabel !== "" ? nextId(p.ctaId || ("cta-" + (root.requestSerial + 1))) : ""
    var ttl = Number(p.ttlMs !== undefined ? p.ttlMs : 5500)
    bannerExpiry.interval = Math.max(400, Math.min(120000, Math.round(isFinite(ttl) && ttl > 0 ? ttl : 5500)))
    root.bannerVisible = true; bannerExpiry.restart()
    return root.bannerCtaId !== "" ? JSON.stringify({ ok: true, id: root.bannerCtaId, resultFile: resultPathFor(root.bannerCtaId) }) : "ok"
  }

  function hideBanner(source) {
    if (source && source !== "" && root.bannerSource !== "" && source !== root.bannerSource) return "ignored"
    bannerExpiry.stop(); root.bannerVisible = false; root.statusInputOpen = false
    root.bannerState = "idle"; root.bannerSource = ""
    root.bannerTitle = ""; root.bannerSubtitle = ""; root.bannerKicker = ""
    root.bannerStep = 0; root.bannerTotal = 0; root.bannerProgress = -1; root.bannerSteps = []; root.bannerCtaLabel = ""
    return "ok"
  }

  Timer { id: confirmExpiry; repeat: false; onTriggered: root.finalizeConfirm("timeout") }
  Timer { id: selectExpiry; repeat: false; onTriggered: root.finalizeSelect("timeout", -1, "", "") }
  Timer { id: bannerExpiry; repeat: false; onTriggered: root.hideBanner("") }
  Timer { interval: 10000; running: root.tasks.length > 0; repeat: true; onTriggered: root.tasks = Hud.pruneTasks(root.tasks, Date.now()) }
  NumberAnimation { id: confirmAnim; target: root; property: "countdownProgress"; from: 1.0; to: 0.0; duration: root.timeoutMs }
  NumberAnimation { id: selectAnim; target: root; property: "selectProgress"; from: 1.0; to: 0.0; duration: root.selectTimeoutMs }

  ShellIpc {
    target: "hud"
    function prompt(payloadJson: string): string { var id = root.openConfirm(payloadJson); return JSON.stringify({ ok: true, id: id, resultFile: root.resultPathFor(id) }) }
    function select(payloadJson: string): string { var id = root.openSelect(payloadJson); return JSON.stringify({ ok: true, id: id, resultFile: root.resultPathFor(id) }) }
    function checklist(payloadJson: string): string { return root.showStatusOrChecklist(payloadJson) }
    function banner(payloadJson: string): string { var r = root.showStatusOrChecklist(payloadJson); return r.indexOf("{") === 0 ? "ok" : r }
    function clearBanner(source: string): string { return root.hideBanner(source) }
    function cancel(requestId: string): string {
      if (root.opened && (!requestId || requestId === root.requestId)) { root.finalizeConfirm("cancel"); return "ok" }
      if (root.selectOpen && (!requestId || requestId === root.selectId)) { root.finalizeSelect("cancel", -1, "", ""); return "ok" }
      return "idle"
    }
    function result(requestId: string): string {
      var id = String(requestId || "") || root.lastId
      if ((id === root.requestId && root.opened) || (id === root.selectId && root.selectOpen)) return JSON.stringify({ id: id, decision: "pending" })
      return JSON.stringify({ id: id, decision: root.decisionsById[id] || "unknown" })
    }
    function taskUpsert(payloadJson: string): string {
      var p = ({}); try { p = JSON.parse(payloadJson || "{}") } catch (e) { return "invalid" }
      root.tasks = Hud.upsertTaskList(root.tasks, p, Date.now()); return "ok"
    }
    function taskRemove(taskId: string): string {
      var id = Hud.sanitizeLine(taskId, 48), next = []
      for (var i = 0; i < root.tasks.length; i++) if (root.tasks[i].id !== id) next.push(root.tasks[i])
      root.tasks = next; return "ok"
    }
    function taskClear(): string { root.tasks = []; return "ok" }
    function openInput(): string {
      if (root.bannerVisible) { root.statusInputOpen = true; statusCard.focusInput() }
      else { root.hubOpen = true; hubView.focusCommand() }
      return "ok"
    }
    function closeInput(): string { root.statusInputOpen = false; root.hubOpen = false; return "ok" }
    function toggleInput(): string {
      if (root.bannerVisible && !root.hubOpen) {
        root.statusInputOpen = !root.statusInputOpen
        if (root.statusInputOpen) statusCard.focusInput()
        return root.statusInputOpen ? "open" : "closed"
      }
      root.hubOpen = !root.hubOpen
      if (root.hubOpen) hubView.focusCommand()
      return root.hubOpen ? "open" : "closed"
    }
    function openHub(): string { root.hubOpen = true; hubView.focusCommand(); return "ok" }
    function closeHub(): string { root.hubOpen = false; return "ok" }
    function toggleHub(): string { root.hubOpen = !root.hubOpen; if (root.hubOpen) hubView.focusCommand(); return root.hubOpen ? "open" : "closed" }
    function status(): string {
      root.tasks = Hud.pruneTasks(root.tasks, Date.now())
      return JSON.stringify({
        activeMode: root.activeMode, promptOpen: root.opened, selectOpen: root.selectOpen, hubOpen: root.hubOpen,
        bannerVisible: root.bannerVisible, inputOpen: root.statusInputOpen || root.hubOpen,
        id: root.opened ? root.requestId : (root.selectOpen ? root.selectId : root.lastId),
        lastDecision: root.lastDecision, bannerState: root.bannerState, bannerText: root.bannerTitle,
        bannerSource: root.bannerSource, bannerSteps: root.bannerSteps, tasksCount: root.tasks.length, tasks: root.tasks
      })
    }
    function ping(): string { return "ok" }
  }

  PanelWindow {
    id: hudWindow
    visible: root.activeMode !== "hidden"
    screen: root.focusedShellScreen || (Quickshell.screens.length > 0 ? Quickshell.screens[0] : null)
    WlrLayershell.layer: WlrLayer.Overlay
    WlrLayershell.keyboardFocus: root.needsKeyboard ? WlrKeyboardFocus.Exclusive : WlrKeyboardFocus.None
    WlrLayershell.exclusionMode: ExclusionMode.Ignore
    WlrLayershell.namespace: "omarchy-hud"
    anchors.top: true
    margins.top: 0
    color: "transparent"
    implicitWidth: Style.space(660)
    implicitHeight: Style.space(290)
    mask: Region { item: hitbox }

    Item {
      id: keyCatcher
      anchors.fill: parent
      focus: root.opened || root.selectOpen
      Keys.priority: Keys.BeforeItem
      Keys.onPressed: function(event) {
        if ((!root.opened && !root.selectOpen) || Date.now() < root.lockoutUntil) { event.accepted = true; return }
        if (root.opened) {
          if (event.key === Qt.Key_Escape) { root.finalizeConfirm("cancel"); event.accepted = true }
          else if (event.key === Qt.Key_Return || event.key === Qt.Key_Enter) { root.finalizeConfirm("allow"); event.accepted = true }
        } else if (root.selectOpen) {
          var opts = selectCard.visibleOptions
          if (event.key === Qt.Key_Escape) { root.finalizeSelect("cancel", -1, "", ""); event.accepted = true }
          else if (event.key === Qt.Key_Up && opts.length > 0) { selectCard.selectedIndex = (selectCard.selectedIndex + opts.length - 1) % opts.length; event.accepted = true }
          else if (event.key === Qt.Key_Down && opts.length > 0) { selectCard.selectedIndex = (selectCard.selectedIndex + 1) % opts.length; event.accepted = true }
          else if (event.key === Qt.Key_Return || event.key === Qt.Key_Enter) {
            var cur = opts[selectCard.selectedIndex]; if (cur) root.finalizeSelect("select", selectCard.selectedIndex, cur.id, cur.label); event.accepted = true
          } else if (event.key >= Qt.Key_1 && event.key <= Qt.Key_4) {
            var idx = event.key - Qt.Key_1; if (idx < opts.length) root.finalizeSelect("select", idx, opts[idx].id, opts[idx].label); event.accepted = true
          }
        }
      }
    }

    Item {
      id: hitbox
      readonly property Item activeTarget: root.activeMode === "hub" ? hubView : notchShell
      readonly property real padW: activeTarget.implicitWidth
      readonly property real padH: activeTarget.implicitHeight
      anchors.top: parent.top
      x: Math.max(0, activeTarget.x - Style.space(6))
      width: root.activeMode === "hidden" ? 0 : Math.max(activeTarget.width, padW) + Style.space(12)
      height: root.activeMode === "hidden" ? 0 : Math.max(activeTarget.height, padH) + Style.space(8)
    }

    NotchShell {
      id: notchShell
      visible: root.activeMode === "confirm" || root.activeMode === "select" || root.activeMode === "status"
      anchors.top: parent.top
      x: Math.max(8, Math.min(parent.width - width - 8, (parent.width - width) / 2 + root.bannerOffsetX))
      targetWidth: root.activeMode === "confirm" ? confirmCard.implicitWidth : (root.activeMode === "select" ? selectCard.implicitWidth : statusCard.implicitWidth)
      targetHeight: root.activeMode === "confirm" ? confirmCard.implicitHeight : (root.activeMode === "select" ? selectCard.implicitHeight : statusCard.implicitHeight)
      tone: root.activeMode === "confirm" ? "warning" : (root.bannerState === "error" || root.bannerState === "aborted" ? "urgent" : (root.activeMode === "select" || statusCard.isBusy ? "accent" : "neutral"))
      onDraggedDelta: function(dx) { var h = (hudWindow.width - notchShell.width) / 2 - 8; root.bannerOffsetX = Math.max(-h, Math.min(h, root.bannerOffsetX + dx)) }

      StatusCard {
        id: statusCard; visible: root.activeMode === "status"; width: notchShell.width
        modeState: root.bannerState; title: root.bannerTitle; subtitle: root.bannerSubtitle; kicker: root.bannerKicker
        step: root.bannerStep; total: root.bannerTotal; progress: root.bannerProgress; steps: root.bannerSteps
        ctaLabel: root.bannerCtaLabel; ctaId: root.bannerCtaId; inputOpen: root.statusInputOpen
        resumeLabel: strings.t("resumeLabel"); stopLabel: strings.t("stopLabel"); steerPlaceholder: strings.t("hubPlaceholder")
        onStopClicked: { steerRunner.command = ["omarchy-automation", "daemon", "interrupt"]; steerRunner.running = true }
        onResumeClicked: { steerRunner.command = ["omarchy-automation", "daemon", "steer", "--no-interrupt", "--text", "resume"]; steerRunner.running = true }
        onCtaClicked: function(cid) { if (cid !== "") { root.recordDecision(cid, "cta"); root.enqueueWrite(cid, { decision: "cta", ctaId: cid }) }; root.hideBanner("") }
        onToggleInputClicked: { root.statusInputOpen = !root.statusInputOpen; if (root.statusInputOpen) statusCard.focusInput() }
        onCloseInputRequested: root.statusInputOpen = false
        onSubmitSteer: function(m) { var c = Hud.sanitizeLine(m, 240); if (c !== "") { steerRunner.command = ["omarchy-automation", "daemon", "steer", "--interrupt", "--text", c]; steerRunner.running = true; root.statusInputOpen = false } }
      }

      ConfirmCard {
        id: confirmCard; visible: root.activeMode === "confirm"; width: notchShell.width
        subtitle: root.subtitle !== "" ? root.subtitle : strings.t("defaultSubtitle")
        title: root.title !== "" ? root.title : strings.t("defaultTitle"); details: root.details
        cancelLabel: root.customCancelLabel !== "" ? root.customCancelLabel : strings.t("action.cancel")
        allowLabel: root.customAllowLabel !== "" ? root.customAllowLabel : strings.t("action.allow")
        escKeyLabel: strings.t("keycap.esc"); enterKeyLabel: strings.t("keycap.enter"); progress: root.countdownProgress
        onCancelClicked: root.finalizeConfirm("cancel"); onAllowClicked: root.finalizeConfirm("allow")
      }

      SelectCard {
        id: selectCard; visible: root.activeMode === "select"; width: notchShell.width
        subtitle: root.selectSubtitle; title: root.selectTitle; options: root.selectOptions
        cancelLabel: strings.t("action.cancel"); selectHint: strings.t("selectHint"); progress: root.selectProgress
        onOptionChosen: function(idx, oid, lbl) { root.finalizeSelect("select", idx, oid, lbl) }
        onCancelClicked: root.finalizeSelect("cancel", -1, "", "")
      }
    }

    HubDrawer {
      id: hubView; visible: root.activeMode === "hub"; anchors.top: parent.top; anchors.horizontalCenter: parent.horizontalCenter
      tasks: root.tasks; placeholder: strings.t("hubPlaceholder"); emptyText: strings.t("emptyTasks")
      ctxApp: root.ctxApp; ctxSelection: root.ctxSelection
      onClearContextRequested: { root.ctxApp = ""; root.ctxSelection = "" }
      onCloseRequested: root.hubOpen = false
      onTaskActivated: function(tid) { root.hubOpen = false; if (root.opened || root.selectOpen) Qt.callLater(function() { keyCatcher.forceActiveFocus() }) }
      onSubmitCommand: function(cmd) {
        var c = Hud.sanitizeLine(cmd, 240); if (c === "") return
        var prefix = ""
        if (root.ctxApp !== "" || root.ctxSelection !== "") {
          prefix = "[ctx app=" + (root.ctxApp || "unknown") + (root.lastWindowAddress !== "" ? " win=" + root.lastWindowAddress : "") + (root.ctxSelection !== "" ? " sel=" + JSON.stringify(root.ctxSelection) : "") + "] "
        }
        steerRunner.command = ["omarchy-automation", "daemon", "steer", "--interrupt", "--text", prefix + c]
        steerRunner.running = true; root.hubOpen = false
      }
    }
  }
}
