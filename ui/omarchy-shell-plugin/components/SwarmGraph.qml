import QtQuick
import ".." as OA

// Minimal parent->child swarm node constellation around ChakraCore (0 FPS idle).
// Hidden automatically when no child workers exist; renders lightning pulses on swarm_link events.
Item {
  id: root

  required property var hud
  property real parentCenterX: width * 0.5
  property real parentCenterY: OA.Style.emblemSize * 0.5
  property var workers: hud ? hud.swarmWorkers : []
  property var pulses: []  // [{ fromId, toId, progress }]

  visible: (workers && workers.length > 0) && !hud.hudHidden
  height: OA.Style.emblemSize

  function nodePos(id) {
    if (!id || id === "parent") return { x: root.parentCenterX, y: root.parentCenterY }
    var list = root.workers || []
    for (var i = 0; i < list.length; i++) {
      if (String(list[i].id) === String(id)) {
        return childPos(i)
      }
    }
    return { x: root.parentCenterX, y: root.parentCenterY }
  }

  function childPos(idx) {
    // Alternate left/right symmetrically so ChakraCore stays centered and compact.
    var side = (idx % 2 === 0) ? 1 : -1
    var ring = Math.floor(idx / 2) + 1
    var offset = (OA.Style.emblemSize * 0.5) + 28 + (ring - 1) * 58
    return { x: root.parentCenterX + side * offset, y: root.parentCenterY }
  }

  function statusColor(status) {
    var s = String(status || "").toLowerCase()
    if (s === "working") return OA.Style.accent
    if (s === "blocked") return OA.Style.warning
    if (s === "done") return OA.Style.accentAlt
    return OA.Style.muted
  }

  function addPulse(fromId, toId) {
    if (!root.visible) return
    var next = root.pulses.slice()
    next.push({ fromId: String(fromId || "parent"), toId: String(toId || "parent"), t: 0.0, seed: Math.random() * 100.0 })
    if (next.length > 6) next.shift()
    root.pulses = next
    pulseTimer.start()
  }

  onWorkersChanged: linkCanvas.requestPaint()
  onWidthChanged: linkCanvas.requestPaint()

  Connections {
    target: hud
    function onSwarmPulse(fromId, toId) {
      root.addPulse(fromId, toId)
    }
  }

  Timer {
    id: pulseTimer
    interval: 16
    repeat: true
    running: false
    onTriggered: {
      var list = root.pulses
      var kept = []
      for (var i = 0; i < list.length; i++) {
        var p = list[i]
        var nt = p.t + 0.028
        if (nt < 1.0) kept.push({ fromId: p.fromId, toId: p.toId, t: nt, seed: p.seed })
      }
      root.pulses = kept
      linkCanvas.requestPaint()
      if (kept.length === 0) pulseTimer.stop()
    }
  }

  Canvas {
    id: linkCanvas
    anchors.fill: parent
    onPaint: {
      var ctx = getContext("2d")
      ctx.reset()
      var list = root.workers || []
      if (list.length === 0) return

      // 1. Subtle static tether lines from parent ChakraCore to each child node.
      ctx.lineWidth = 1.2
      ctx.strokeStyle = Qt.rgba(OA.Style.text.r, OA.Style.text.g, OA.Style.text.b, 0.18)
      for (var i = 0; i < list.length; i++) {
        var p0 = { x: root.parentCenterX, y: root.parentCenterY }
        var p1 = root.childPos(i)
        ctx.beginPath()
        ctx.moveTo(p0.x, p0.y)
        ctx.lineTo(p1.x, p1.y)
        ctx.stroke()
      }

      // 2. Animated lightning energy bolts between communicating nodes.
      var ps = root.pulses || []
      for (var j = 0; j < ps.length; j++) {
        var pl = ps[j]
        var a = root.nodePos(pl.fromId)
        var b = root.nodePos(pl.toId)
        var dx = b.x - a.x
        var dy = b.y - a.y
        var head = Math.min(1.0, pl.t * 1.25)
        var tail = Math.max(0.0, head - 0.42)
        var alpha = (1.0 - pl.t) * 0.95
        var segs = 5
        var len = Math.max(1.0, Math.hypot(dx, dy))
        var nx = -dy / len
        var ny = dx / len

        ctx.beginPath()
        for (var s = 0; s <= segs; s++) {
          var u = tail + (head - tail) * (s / segs)
          var jitter = (s === 0 || s === segs) ? 0.0 : Math.sin(pl.seed + s * 2.7 + pl.t * 28.0) * 5.0
          var px = a.x + dx * u + nx * jitter
          var py = a.y + dy * u + ny * jitter
          if (s === 0) ctx.moveTo(px, py)
          else ctx.lineTo(px, py)
        }
        ctx.lineWidth = 2.4
        ctx.strokeStyle = Qt.rgba(OA.Style.accent.r, OA.Style.accent.g, OA.Style.accent.b, alpha * 0.55)
        ctx.stroke()
        ctx.lineWidth = 1.2
        ctx.strokeStyle = Qt.rgba(1, 1, 1, alpha)
        ctx.stroke()

        // Leading spark dot.
        var hx = a.x + dx * head
        var hy = a.y + dy * head
        ctx.beginPath()
        ctx.arc(hx, hy, 2.8, 0, Math.PI * 2)
        ctx.fillStyle = Qt.rgba(1, 1, 1, alpha)
        ctx.fill()
      }
    }
  }

  Repeater {
    model: root.workers || []
    delegate: Item {
      required property var modelData
      required property int index
      readonly property var pt: root.childPos(index)
      x: pt.x - 18
      y: pt.y - 12
      width: 36
      height: 36

      Rectangle {
        width: 22
        height: 22
        radius: 11
        anchors.horizontalCenter: parent.horizontalCenter
        color: OA.Style.bg
        border.width: 1.5
        border.color: root.statusColor(modelData.status)

        Rectangle {
          width: 7
          height: 7
          radius: 3.5
          anchors.centerIn: parent
          color: root.statusColor(modelData.status)
        }
      }

      Text {
        anchors.horizontalCenter: parent.horizontalCenter
        anchors.top: parent.top
        anchors.topMargin: 23
        text: String(modelData.id || "").slice(0, 7)
        color: OA.Style.textDim
        font.family: OA.Style.fontUi
        font.pixelSize: 9
        maximumLineCount: 1
      }
    }
  }
}
