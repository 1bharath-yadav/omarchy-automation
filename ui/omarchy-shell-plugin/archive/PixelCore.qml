import QtQuick
import ".." as OA

// Google Pixel / Assistant-style 4-capsule fluid emblem (pure Rectangle quads, zero Shape/Canvas/fonts).
// Follows active Omarchy theme tokens; zero contrasting borders; strict 0 FPS in off/standby/paused/error.
Item {
  id: root

  required property var hud

  readonly property int pillW: 68
  readonly property int pillH: 38
  readonly property int size: pillH

  readonly property string visualState: {
    if (hud.session === "OFF" && hud.voice === "IDLE") return "off"
    if (hud.session === "ERROR" || hud.phase === "error") return "error"
    if (hud.session === "GUARDRAIL" || hud.session === "P1" || hud.session === "YIELDED") return "paused"
    if (hud.phase === "speaking" || hud.voice === "SPEAKING") return "speaking"
    if (hud.phase === "tool_running" || hud.session === "ACTING") return "acting"
    if (hud.phase === "transcribing" || hud.phase === "thinking" || hud.voice === "PROCESSING" || hud.voice === "THINKING" || hud.voice === "TRANSCRIBING") return "thinking"
    if (hud.phase === "recording" || hud.voice === "RECORDING") return "listening_speech"
    if (hud.phase === "listening" || hud.voice === "LISTENING") return root.smoothRms >= 0.05 ? "listening_speech" : "listening"
    if (hud.session === "WAKING") return "waking"
    return "standby"
  }

  readonly property bool isActive: visualState !== "off" && visualState !== "standby" && visualState !== "paused" && visualState !== "error"
  readonly property bool isWave: visualState === "listening_speech" || visualState === "speaking"
  readonly property bool isBounce: visualState === "thinking" || visualState === "acting" || visualState === "listening" || visualState === "waking"

  // Omarchy theme palette mapped to Google Pixel's 4-tone rhythmic harmony.
  readonly property var dotColors: {
    if (visualState === "error") return [OA.Style.urgent, OA.Style.urgent, OA.Style.urgent, OA.Style.urgent]
    if (visualState === "paused" || hud.ducked) return [OA.Style.warning, OA.Style.warning, OA.Style.warning, OA.Style.warning]
    if (visualState === "standby") return [OA.Style.muted, OA.Style.muted, OA.Style.muted, OA.Style.muted]
    if (visualState === "listening_speech") return [OA.Style.accentAlt, OA.Style.accent, OA.Style.accentAlt, OA.Style.accent]
    return [OA.Style.accent, OA.Style.accentAlt, OA.Style.accent, Qt.lighter(OA.Style.accentAlt, 1.18)]
  }

  property real smoothRms: 0.0
  property real phase: 0.0
  property real wakePop: 1.0
  property real shakeX: 0.0
  property string _prevState: "off"

  // Wake bloom + error subtle horizontal shake.
  onVisualStateChanged: {
    var prev = _prevState
    _prevState = visualState
    if (prev === "off" && visualState !== "off") {
      wakePopAnim.restart()
    }
    if (visualState === "error") {
      errShake.restart()
    } else {
      shakeX = 0.0
    }
  }

  SequentialAnimation {
    id: wakePopAnim
    PropertyAction { target: root; property: "wakePop"; value: 0.55 }
    NumberAnimation { target: root; property: "wakePop"; to: 1.0; duration: 480; easing.type: Easing.OutBack; easing.overshoot: 1.35 }
  }

  SequentialAnimation {
    id: errShake
    NumberAnimation { target: root; property: "shakeX"; to: -5; duration: 55; easing.type: Easing.OutQuad }
    NumberAnimation { target: root; property: "shakeX"; to: 5; duration: 75; easing.type: Easing.InOutQuad }
    NumberAnimation { target: root; property: "shakeX"; to: -3; duration: 65; easing.type: Easing.InOutQuad }
    NumberAnimation { target: root; property: "shakeX"; to: 0; duration: 75; easing.type: Easing.OutQuad }
  }

  FrameAnimation {
    running: root.hud.tesseractVisible && root.isActive
    onTriggered: {
      var dt = Math.min(0.05, frameTime)
      var speed = (root.visualState === "thinking" || root.visualState === "acting") ? 6.2
                : (root.visualState === "waking" ? 5.2
                : (root.isWave ? 4.4 : 2.1))
      root.phase = (root.phase + dt * speed) % (Math.PI * 200)

      // Noise-floor gated EMA smoothing on real mic / TTS RMS.
      var gated = root.isWave ? (root.hud.rmsLevel < 0.04 ? 0.0 : root.hud.rmsLevel) : 0.0
      root.smoothRms = gated > root.smoothRms
        ? root.smoothRms * 0.35 + gated * 0.65
        : root.smoothRms * 0.85
      if (root.smoothRms < 0.01) root.smoothRms = 0.0
    }
  }

  function dotHeight(i) {
    if (visualState === "paused") return (i === 1 || i === 2) ? 18 : 0
    if (visualState === "error") return (i === 1 || i === 2) ? 8 : 6
    if (visualState === "standby" || visualState === "off") return 7
    if (isWave) {
      var weight = (i === 1 || i === 2) ? 1.0 : 0.68
      var sway = 0.62 + 0.38 * Math.sin(phase + i * 1.15)
      var level = Math.max(0.18, Math.min(1.0, (0.28 + smoothRms * 1.35) * weight * sway))
      return Math.round(7 + level * 18)
    }
    if (visualState === "thinking" || visualState === "acting") {
      // Smooth elastic capsule stretch as wave passes each dot.
      var b = Math.max(0.0, Math.sin(phase - i * 0.72))
      return Math.round(7 + b * 6)
    }
    return 7
  }

  function dotOffsetY(i) {
    if (visualState === "listening") {
      return Math.sin(phase - i * 0.65) * 2.5
    }
    if (visualState === "thinking" || visualState === "acting" || visualState === "waking") {
      var amp = visualState === "waking" ? 5.5 : 5.0
      return -Math.max(0.0, Math.sin(phase - i * 0.72)) * amp
    }
    return 0
  }

  implicitWidth: pillW
  implicitHeight: pillH
  width: pillW
  height: pillH

  Rectangle {
    id: capsule
    anchors.centerIn: parent
    width: root.pillW
    height: root.pillH
    radius: height * 0.5
    color: OA.Style.scrimBase
    border.width: 0
    scale: root.wakePop
    transform: Translate { x: root.shakeX }

    Row {
      anchors.centerIn: parent
      spacing: 6

      Repeater {
        model: 4
        Item {
          width: 7
          height: 28
          visible: root.visualState !== "paused" || index === 1 || index === 2

          Rectangle {
            anchors.centerIn: parent
            width: root.visualState === "paused" ? 5 : 7
            height: root.dotHeight(index)
            radius: Math.min(width, height) * 0.5
            color: root.dotColors[index]
            opacity: root.visualState === "standby" ? 0.68 : 1.0
            transform: Translate { y: root.dotOffsetY(index) }
            Behavior on color { ColorAnimation { duration: 180; easing.type: Easing.OutCubic } }
            Behavior on height { NumberAnimation { duration: root.isWave ? 55 : 90; easing.type: Easing.OutCubic } }
            Behavior on width { NumberAnimation { duration: 160; easing.type: Easing.OutCubic } }
          }
        }
      }
    }
  }
}
