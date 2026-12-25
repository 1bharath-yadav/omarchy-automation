import QtQuick
import QtQuick.Shapes
import ".." as OA

// Borderless scalloped 2D fluid-gradient emblem (zero QtQuick3D, zero Canvas, zero FBOs, zero block elements).
// Full 12-lobe wave-curved shape filled edge-to-edge with animated multi-layer Omarchy theme gradients.
Item {
  id: root

  required property var hud

  readonly property real size: OA.Style.emblemSize
  readonly property real vSize: 96.0
  readonly property real sc: size / vSize
  readonly property real cx: vSize * 0.5
  readonly property real cy: vSize * 0.5
  readonly property real rWaveBase: 41.2
  readonly property real rWaveAmp: 3.3

  readonly property string visualState: {
    if (hud.session === "OFF" && hud.voice === "IDLE") return "off"
    if (hud.session === "ERROR" || hud.phase === "error") return "error"
    if (hud.session === "GUARDRAIL" || hud.session === "P1" || hud.session === "YIELDED") return "paused"
    if (hud.phase === "speaking" || hud.voice === "SPEAKING") return "speaking"
    if (hud.phase === "tool_running" || hud.session === "ACTING") return "acting"
    if (hud.phase === "transcribing") return "listening"
    if (hud.phase === "thinking" || hud.voice === "PROCESSING" || hud.voice === "THINKING") return "thinking"
    if (hud.phase === "recording" || hud.voice === "RECORDING") return "listening_speech"
    if (hud.phase === "listening" || hud.voice === "LISTENING") return "listening"
    if (hud.session === "WAKING") return "waking"
    return "standby"
  }

  readonly property bool isActive: visualState !== "off" && visualState !== "standby" && visualState !== "paused" && visualState !== "error"
  readonly property bool isWave: visualState === "listening_speech" || visualState === "speaking"
  readonly property bool isPaused: visualState === "paused"
  readonly property bool isError: visualState === "error"
  readonly property bool isActing: visualState === "acting"
  readonly property bool isThinkingOrActing: visualState === "thinking" || isActing
  readonly property color workInk: OA.Style.inkOn(root.gradMid)

  // Omarchy theme tokens only (no hardcoded colors, no contrasting borders).
  readonly property color gradA: {
    if (isError) return OA.Style.urgent
    if (isPaused || hud.ducked) return OA.Style.warning
    if (visualState === "standby") return Qt.rgba(OA.Style.muted.r, OA.Style.muted.g, OA.Style.muted.b, 0.45)
    if (visualState === "listening_speech") return OA.Style.accentAlt
    return OA.Style.accent
  }
  readonly property color gradB: {
    if (isError) return Qt.darker(OA.Style.urgent, 1.38)
    if (isPaused || hud.ducked) return Qt.darker(OA.Style.warning, 1.30)
    if (visualState === "standby") return Qt.rgba(OA.Style.muted.r, OA.Style.muted.g, OA.Style.muted.b, 0.22)
    if (visualState === "listening_speech") return OA.Style.accent
    return OA.Style.accentAlt
  }
  readonly property color gradMid: {
    var blended = Qt.tint(gradA, Qt.rgba(gradB.r, gradB.g, gradB.b, 0.52))
    return (isError || isPaused || visualState === "standby") ? blended : Qt.lighter(blended, 1.16)
  }
  readonly property color bloomA: {
    var base = visualState === "speaking" ? OA.Style.accent : OA.Style.accentAlt
    if (isError) return Qt.lighter(OA.Style.urgent, 1.18)
    if (isPaused || hud.ducked) return Qt.lighter(OA.Style.warning, 1.15)
    if (visualState === "standby") return Qt.rgba(OA.Style.muted.r, OA.Style.muted.g, OA.Style.muted.b, 0.16)
    return Qt.lighter(base, 1.24)
  }
  readonly property color bloomB: {
    var base = visualState === "speaking" ? OA.Style.accentAlt : OA.Style.accent
    if (isError) return OA.Style.urgent
    if (isPaused || hud.ducked) return OA.Style.warning
    if (visualState === "standby") return Qt.rgba(OA.Style.muted.r, OA.Style.muted.g, OA.Style.muted.b, 0.10)
    return Qt.lighter(base, 1.18)
  }

  // Smooth open/close bloom on wake/off + gentle contraction on pause.
  readonly property real targetOpen: {
    if (visualState === "off" || wakeHolding) return 0.0
    if (isPaused) return 0.90
    return 1.0
  }

  property bool wakeHolding: false
  property bool wakeSlowOpen: false
  property string _prevVisualState: "off"
  property real openScale: 0.0
  Behavior on openScale {
    NumberAnimation {
      duration: root.visualState === "off" ? 300 : (root.wakeSlowOpen ? 760 : (root.isPaused ? 220 : 380))
      easing.type: root.visualState === "off" ? Easing.InOutCubic : (root.wakeSlowOpen ? Easing.OutBack : Easing.OutQuart)
    }
  }

  Timer {
    id: wakeHoldTimer
    interval: 120
    repeat: false
    onTriggered: {
      root.wakeHolding = false
      root.openScale = root.targetOpen
      wakeSlowClearTimer.restart()
    }
  }

  Timer {
    id: wakeSlowClearTimer
    interval: 820
    repeat: false
    onTriggered: root.wakeSlowOpen = false
  }

  property real smoothRms: 0.0
  property real phase: 0.0
  property real spinDeg: 0.0
  property real workDeg: 0.0
  property real errorAlpha: 1.0

  // Single procedural 12-lobe wave-curved boundary compiled once by Shape.CurveRenderer.
  readonly property string wavePathSvg: {
    var steps = 120
    var d = ""
    for (var i = 0; i < steps; i++) {
      var t = (Math.PI * 2 * i) / steps
      var r = root.rWaveBase + root.rWaveAmp * Math.cos(12 * t)
      var x = root.cx + r * Math.cos(t)
      var y = root.cy + r * Math.sin(t)
      d += (i === 0 ? "M " : " L ") + x.toFixed(2) + "," + y.toFixed(2)
    }
    return d + " Z"
  }

  // Fluid linear sweep coordinates (orbit continuously around the center during active states).
  readonly property real sweepRadius: 42.0
  readonly property real sweepAngle: phase * 0.85
  readonly property real gradX1: cx + sweepRadius * Math.cos(sweepAngle)
  readonly property real gradY1: cy + sweepRadius * Math.sin(sweepAngle)
  readonly property real gradX2: cx - sweepRadius * Math.cos(sweepAngle)
  readonly property real gradY2: cy - sweepRadius * Math.sin(sweepAngle)

  // Two counter-orbiting Lissajous fluid blooms for organic multi-color liquid motion.
  readonly property real orbitAmp: isWave ? (18.0 + smoothRms * 10.0) : (isThinkingOrActing ? 21.0 : 14.0)
  readonly property real blob1X: cx + orbitAmp * Math.cos(phase * 1.15)
  readonly property real blob1Y: cy + orbitAmp * Math.sin(phase * 1.55)
  readonly property real blob1R: (isWave ? (34.0 + smoothRms * 16.0) : (isThinkingOrActing ? 36.0 : 32.0)) + 4.0 * Math.sin(phase * 1.9)

  readonly property real blob2X: cx - orbitAmp * 0.92 * Math.sin(phase * 0.92 + 0.8)
  readonly property real blob2Y: cy + orbitAmp * 0.88 * Math.cos(phase * 1.28 + 0.4)
  readonly property real blob2R: (isWave ? (30.0 + smoothRms * 14.0) : (isThinkingOrActing ? 34.0 : 29.0)) + 4.5 * Math.cos(phase * 1.45)

  // Subtle RMS/state breathing on the scalloped silhouette (capped to stay strictly inside 96x96).
  readonly property real livePulse: {
    if (!isActive) return 1.0
    if (isWave) return 0.97 + smoothRms * 0.065 + 0.015 * Math.sin(phase * 2.2)
    if (isThinkingOrActing) return 0.97 + 0.032 * Math.sin(phase * 1.8)
    if (visualState === "waking") return 0.98 + 0.025 * Math.sin(phase * 2.0)
    return 0.985 + 0.018 * Math.sin(phase * 1.1)
  }

  onTargetOpenChanged: {
    if (!wakeHolding) openScale = targetOpen
  }
  Component.onCompleted: {
    _prevVisualState = visualState
    openScale = targetOpen
  }

  onVisualStateChanged: {
    var prev = _prevVisualState
    _prevVisualState = visualState
    if (prev === "off" && visualState !== "off") {
      wakeSlowClearTimer.stop()
      wakeHolding = true
      wakeSlowOpen = true
      openScale = 0.0
      wakeHoldTimer.restart()
    } else if (visualState === "off") {
      wakeHoldTimer.stop()
      wakeSlowClearTimer.stop()
      wakeHolding = false
      wakeSlowOpen = false
    }
    if (isError) {
      errorFlicker.restart()
    } else {
      errorAlpha = 1.0
    }
  }

  SequentialAnimation {
    id: errorFlicker
    NumberAnimation { target: root; property: "errorAlpha"; to: 0.25; duration: 50 }
    NumberAnimation { target: root; property: "errorAlpha"; to: 1.0; duration: 50 }
    NumberAnimation { target: root; property: "errorAlpha"; to: 0.25; duration: 50 }
    NumberAnimation { target: root; property: "errorAlpha"; to: 1.0; duration: 60 }
  }

  implicitWidth: size
  implicitHeight: size
  width: size
  height: size
  opacity: errorAlpha

  // Fixed 96x96 virtual scene scaled cleanly to emblemSize (CurveRenderer stays razor-sharp at 1.25x).
  Item {
    id: stage
    width: root.vSize
    height: root.vSize
    anchors.centerIn: parent
    scale: root.sc * Math.min(1.06, Math.max(0.0, root.openScale * root.livePulse))
    opacity: root.visualState === "off" ? 0.0 : (root.visualState === "standby" ? 0.86 : 1.0)
    Behavior on opacity { NumberAnimation { duration: 220; easing.type: Easing.OutCubic } }

    Shape {
      id: fluidShape
      anchors.fill: parent
      preferredRendererType: Shape.CurveRenderer
      transformOrigin: Item.Center
      rotation: root.spinDeg

      // Layer 1: Full borderless scalloped shape with rotating sweeping linear gradient.
      ShapePath {
        strokeWidth: 0
        fillColor: root.gradA
        fillGradient: LinearGradient {
          x1: root.gradX1; y1: root.gradY1
          x2: root.gradX2; y2: root.gradY2
          GradientStop {
            position: 0.0
            color: root.gradA
            Behavior on color { ColorAnimation { duration: 260; easing.type: Easing.OutCubic } }
          }
          GradientStop {
            position: 0.50 + 0.14 * Math.sin(root.phase * 1.1)
            color: root.gradMid
            Behavior on color { ColorAnimation { duration: 260; easing.type: Easing.OutCubic } }
          }
          GradientStop {
            position: 1.0
            color: root.gradB
            Behavior on color { ColorAnimation { duration: 260; easing.type: Easing.OutCubic } }
          }
        }
        PathSvg { path: root.wavePathSvg }
      }

      // Layer 2: Primary Lissajous radial fluid highlight (same exact scalloped silhouette, zero clipping).
      ShapePath {
        strokeWidth: 0
        fillColor: "transparent"
        fillGradient: RadialGradient {
          centerX: root.blob1X; centerY: root.blob1Y
          focalX: root.blob1X; focalY: root.blob1Y
          centerRadius: Math.max(12.0, root.blob1R)
          GradientStop {
            position: 0.0
            color: Qt.rgba(root.bloomA.r, root.bloomA.g, root.bloomA.b, root.isActive ? (0.58 + root.smoothRms * 0.24) : 0.22)
          }
          GradientStop {
            position: 0.58
            color: Qt.rgba(root.bloomA.r, root.bloomA.g, root.bloomA.b, root.isActive ? 0.20 : 0.06)
          }
          GradientStop {
            position: 1.0
            color: "transparent"
          }
        }
        PathSvg { path: root.wavePathSvg }
      }

      // Layer 3: Counter-orbiting radial fluid pocket for rich swirling motion.
      ShapePath {
        strokeWidth: 0
        fillColor: "transparent"
        fillGradient: RadialGradient {
          centerX: root.blob2X; centerY: root.blob2Y
          focalX: root.blob2X; focalY: root.blob2Y
          centerRadius: Math.max(10.0, root.blob2R)
          GradientStop {
            position: 0.0
            color: Qt.rgba(root.bloomB.r, root.bloomB.g, root.bloomB.b, root.isActive ? (0.50 + root.smoothRms * 0.22) : 0.16)
          }
          GradientStop {
            position: 0.62
            color: Qt.rgba(root.bloomB.r, root.bloomB.g, root.bloomB.b, root.isActive ? 0.14 : 0.04)
          }
          GradientStop {
            position: 1.0
            color: "transparent"
          }
        }
        PathSvg { path: root.wavePathSvg }
      }
    }

    // Working-state outer orbital comet (thinking + tool_running/acting). GPU transform only.
    Shape {
      id: outerWorkArc
      anchors.fill: parent
      preferredRendererType: Shape.CurveRenderer
      transformOrigin: Item.Center
      rotation: root.workDeg
      opacity: root.isThinkingOrActing ? 1.0 : 0.0
      visible: opacity > 0.01
      Behavior on opacity { NumberAnimation { duration: 220; easing.type: Easing.OutCubic } }

      ShapePath {
        strokeWidth: 3.0
        strokeColor: Qt.rgba(root.workInk.r, root.workInk.g, root.workInk.b, 0.18)
        fillColor: "transparent"
        PathAngleArc {
          centerX: root.cx; centerY: root.cy
          radiusX: 26.5; radiusY: 26.5
          startAngle: 0; sweepAngle: 360
        }
      }

      ShapePath {
        strokeWidth: 4.0
        strokeColor: Qt.rgba(root.workInk.r, root.workInk.g, root.workInk.b, 0.36)
        fillColor: "transparent"
        capStyle: ShapePath.RoundCap
        PathAngleArc {
          centerX: root.cx; centerY: root.cy
          radiusX: 26.5; radiusY: 26.5
          startAngle: -102; sweepAngle: 48
        }
      }

      ShapePath {
        strokeWidth: 4.8
        strokeColor: Qt.rgba(root.workInk.r, root.workInk.g, root.workInk.b, 0.90)
        fillColor: "transparent"
        capStyle: ShapePath.RoundCap
        PathAngleArc {
          centerX: root.cx; centerY: root.cy
          radiusX: 26.5; radiusY: 26.5
          startAngle: -56; sweepAngle: root.isActing ? 98 : 82
          Behavior on sweepAngle { NumberAnimation { duration: 180; easing.type: Easing.OutCubic } }
        }
      }
    }

    // Secondary counter-rotating arcs shown only while executing tools/actions.
    Shape {
      id: innerWorkArc
      anchors.fill: parent
      preferredRendererType: Shape.CurveRenderer
      transformOrigin: Item.Center
      rotation: -root.workDeg * 1.45
      opacity: root.isActing ? 1.0 : 0.0
      visible: opacity > 0.01
      Behavior on opacity { NumberAnimation { duration: 220; easing.type: Easing.OutCubic } }

      ShapePath {
        strokeWidth: 3.8
        strokeColor: Qt.rgba(root.workInk.r, root.workInk.g, root.workInk.b, 0.78)
        fillColor: "transparent"
        capStyle: ShapePath.RoundCap
        PathAngleArc {
          centerX: root.cx; centerY: root.cy
          radiusX: 16.5; radiusY: 16.5
          startAngle: 0; sweepAngle: 112
        }
      }

      ShapePath {
        strokeWidth: 3.8
        strokeColor: Qt.rgba(root.workInk.r, root.workInk.g, root.workInk.b, 0.50)
        fillColor: "transparent"
        capStyle: ShapePath.RoundCap
        PathAngleArc {
          centerX: root.cx; centerY: root.cy
          radiusX: 16.5; radiusY: 16.5
          startAngle: 180; sweepAngle: 72
        }
      }
    }

    // Soft breathing core dot while working so peripheral glances read "alive".
    Rectangle {
      id: workCore
      width: 11
      height: 11
      radius: 5.5
      anchors.centerIn: parent
      color: root.workInk
      scale: root.isThinkingOrActing ? (0.88 + 0.18 * Math.sin(root.phase * 2.4)) : 0.6
      opacity: root.isThinkingOrActing ? 0.85 : 0.0
      visible: opacity > 0.01
      Behavior on opacity { NumberAnimation { duration: 180; easing.type: Easing.OutCubic } }
    }
  }

  // Single smooth FrameAnimation driving fluid gradient orbits + gentle petal rotation (strict 0 FPS idle).
  FrameAnimation {
    running: root.hud.tesseractVisible && root.isActive
    onTriggered: {
      var dt = Math.min(0.05, frameTime)
      var gated = root.isWave ? (root.hud.rmsLevel < 0.04 ? 0.0 : root.hud.rmsLevel) : 0.0
      root.smoothRms = gated > root.smoothRms
        ? root.smoothRms * 0.32 + gated * 0.68
        : root.smoothRms * 0.84
      if (root.smoothRms < 0.01) root.smoothRms = 0.0

      var speed = root.isThinkingOrActing ? 3.8 : (root.visualState === "waking" ? 3.4 : (root.isWave ? (3.0 + root.smoothRms * 2.4) : 1.65))
      root.phase = (root.phase + dt * speed) % (Math.PI * 200)

      var spinSpeed = root.isThinkingOrActing ? 34.0 : (root.visualState === "waking" ? 28.0 : (root.isWave ? (18.0 + root.smoothRms * 26.0) : 9.0))
      root.spinDeg = (root.spinDeg + dt * spinSpeed) % 360.0

      if (root.isThinkingOrActing) {
        root.workDeg = (root.workDeg + dt * (root.isActing ? 290.0 : 210.0)) % 360.0
      }
    }
  }
}
