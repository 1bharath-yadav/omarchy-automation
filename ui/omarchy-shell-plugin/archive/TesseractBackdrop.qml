import QtQuick
import QtQuick.Effects
import ".." as OA

// Borderless soft dark radial scrim ("inverse vignette") + centered neon core glow.
// Drawn strictly inside bounds so alpha reaches 0.0 well before any window edge (zero box/clip).
Item {
  id: backdrop

  required property color glowTint
  required property string visualState
  required property real smoothRms
  required property bool active
  required property real coreDiameter

  // Soft Gaussian dark radial halo painted once onto an offscreen canvas (0 fps idle cost).
  Canvas {
    id: vignette
    anchors.fill: parent
    antialiasing: true
    renderTarget: Canvas.Image
    property color base: OA.Style.scrimBase
    onBaseChanged: requestPaint()
    onWidthChanged: requestPaint()
    onHeightChanged: requestPaint()

    onPaint: {
      var ctx = getContext("2d")
      var w = width
      var h = height
      if (w <= 0 || h <= 0) return
      ctx.clearRect(0, 0, w, h)

      var cx = w * 0.5
      var cy = h * 0.5
      // Stay strictly inside half-min dimension so alpha hits 0.0 before any clipped edge.
      var rOuter = Math.min(cx, cy) - 1.0
      var grad = ctx.createRadialGradient(cx, cy, 0, cx, cy, rOuter)
      var r = Math.round(base.r * 255)
      var g = Math.round(base.g * 255)
      var b = Math.round(base.b * 255)

      grad.addColorStop(0.00, "rgba(" + r + "," + g + "," + b + ",0.76)")
      grad.addColorStop(0.28, "rgba(" + r + "," + g + "," + b + ",0.64)")
      grad.addColorStop(0.52, "rgba(" + r + "," + g + "," + b + ",0.38)")
      grad.addColorStop(0.74, "rgba(" + r + "," + g + "," + b + ",0.14)")
      grad.addColorStop(0.90, "rgba(" + r + "," + g + "," + b + ",0.03)")
      grad.addColorStop(1.00, "rgba(" + r + "," + g + "," + b + ",0.0)")

      ctx.fillStyle = grad
      ctx.fillRect(0, 0, w, h)
    }
  }

  // Subtle tinted ambient wash inside the dark pocket matching state color.
  Item {
    id: glowSource
    anchors.fill: parent
    visible: false

    Rectangle {
      width: backdrop.coreDiameter * 0.56
      height: width
      radius: width * 0.5
      anchors.centerIn: parent
      color: backdrop.glowTint
      opacity: backdrop.visualState === "speaking" ? (0.56 + backdrop.smoothRms * 0.30)
             : (backdrop.visualState === "thinking" || backdrop.visualState === "waking" ? 0.54
             : (backdrop.visualState === "listening" ? (backdrop.smoothRms >= 0.06 ? 0.48 + backdrop.smoothRms * 0.32 : 0.30) : 0.38))
    }

    Rectangle {
      width: backdrop.coreDiameter * 0.22
      height: width
      radius: width * 0.5
      anchors.centerIn: parent
      color: Qt.lighter(backdrop.glowTint, 1.55)
      opacity: backdrop.visualState === "standby" ? 0.72 : 0.96
    }
  }

  MultiEffect {
    anchors.fill: glowSource
    source: glowSource
    blurEnabled: true
    blur: 1.0
    blurMax: 36
    autoPaddingEnabled: false
    opacity: backdrop.active ? 1.0 : 0.0
    Behavior on opacity { NumberAnimation { duration: 200 } }
  }
}
