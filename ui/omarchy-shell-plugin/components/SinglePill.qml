import QtQuick
import ".." as OA

// Single-line flicker-free handover pill:
// - Opens compact at center and grows smoothly with text up to speakingMaxW (24 px buckets, zero jitter).
// - No STT/TTS timing metrics shown.
// - Distance-field Text.QtRendering with smooth horizontal playback scroll as sentences speak.
Rectangle {
  id: pill

  required property var hud
  property bool fullCmdViewed: false
  property real holdProgress: 0.0
  readonly property bool isDestructive: hud.isGuardrail && hud.isDestructiveCmd((hud.gate && hud.gate.body) || "")
  readonly property bool approveLocked: hud.isGuardrail && cmdMeasure.implicitWidth > cmdViewport.width && !fullCmdViewed
  readonly property string activeModeKey: {
    if (hud.isGuardrail) return "guardrail"
    if (hud.isP1) return "p1"
    if (hud.isError) return "error"
    if (hud.session === "YIELDED") return "yielded"
    if (hud.isVoiceActive) return "voice"
    if (hud.session === "ACTING") return "acting"
    if (hud.session === "WAKING") return "waking"
    return "standby"
  }

  readonly property real speakingMaxW: 440
  readonly property real textOverflow: Math.max(0, captionText.implicitWidth - captionViewport.width)
  readonly property bool isShining: (hud.voice === "PROCESSING" || hud.session === "ACTING") && hud.voice !== "SPEAKING" && hud.displayText.length > 0
  readonly property bool shineActive: isShining && visible
  // Single declarative scroll driver (0.0 -> 1.0 during SPEAKING) so x binding is never broken.
  property real speakProgress: 0.0
  property string _lastText: ""

  Component.onCompleted: {
    _lastText = hud.displayText
    recomputeWidth(true)
  }

  onActiveModeKeyChanged: {
    fullCmdViewed = false
    cmdFlick.contentX = 0
    recomputeWidth(true)
  }

  onVisibleChanged: {
    if (visible) recomputeWidth(true)
  }

  Connections {
    target: hud
    function onStateCommitted() {
      var cur = hud.displayText
      var prev = pill._lastText
      pill._lastText = cur
      var isAppend = prev.length > 0 && cur.length >= prev.length && cur.indexOf(prev) === 0
      pill.recomputeWidth(!pill.visible || !isAppend)
      pill.restartSpeakScroll()
    }
  }

  function revealCmd() {
    cmdFlick.contentX = Math.max(0, cmdFlick.contentWidth - cmdFlick.width)
    pill.fullCmdViewed = true
  }

  function recomputeWidth(immediate) {
    var mode = pill.activeModeKey
    if (mode === "standby" && hud.displayText.length === 0) { hud.updateDesiredWidth(64, 64, true); return }
    if (mode === "waking") { hud.updateDesiredWidth(148, 148, true); return }
    if (mode === "yielded") { hud.updateDesiredWidth(216, 216, true); return }
    if (mode === "guardrail") {
      var gw = 20 + 20 + Math.min(560, Math.max(140, cmdMeasure.implicitWidth + 18)) + 88
      hud.updateDesiredWidth(gw, 280, immediate); return
    }
    if (mode === "p1") { hud.updateDesiredWidth(520, 300, immediate); return }
    if (mode === "error") { hud.updateDesiredWidth(380, 260, immediate); return }
    // Open snug at center for short text and grow smoothly with incoming words up to speakingMaxW.
    var tailW = (hud.voice === "SPEAKING" || hud.queuedCount > 0) ? 28 : 0
    if (hud.displayText.length === 0) {
      hud.updateDesiredWidth(72, 72, true)
      return
    }
    var desired = Math.min(pill.speakingMaxW, Math.max(72, Math.ceil(captionMeasure.implicitWidth) + tailW + 28))
    hud.updateDesiredWidth(desired, 72, immediate)
  }

  function restartSpeakScroll() {
    speakScrollAnim.stop()
    speakProgress = 0.0
    var tailW = (hud.voice === "SPEAKING" || hud.queuedCount > 0) ? 28 : 0
    var finalOverflow = captionMeasure.implicitWidth - (pill.speakingMaxW - tailW - 28)
    if (hud.voice === "SPEAKING" && finalOverflow > 4) {
      speakScrollAnim.scrollMs = Math.max(1200, Math.round(hud.displayText.length * 66))
      speakScrollAnim.restart()
    }
  }

  readonly property real targetHeight: {
    if (activeModeKey === "guardrail" || activeModeKey === "p1" || activeModeKey === "error") return OA.Style.hGuard
    if (activeModeKey === "voice" || activeModeKey === "yielded") return OA.Style.hVoice
    return OA.Style.hCompact
  }

  width: hud.targetPillWidth
  height: targetHeight
  radius: (activeModeKey === "guardrail" || activeModeKey === "p1" || activeModeKey === "error") ? OA.Style.rRect : height / 2
  color: OA.Style.bg
  border.width: 0
  clip: true

  Behavior on width { NumberAnimation { duration: 180; easing.type: Easing.OutCubic } }
  Behavior on height { NumberAnimation { duration: 180; easing.type: Easing.OutCubic } }
  Behavior on radius { NumberAnimation { duration: 180; easing.type: Easing.OutCubic } }

  // Hidden single-line measurers.
  Text {
    id: cmdMeasure
    visible: false
    text: hud.gate ? String(hud.gate.body || hud.gate.title || "") : ""
    font.family: OA.Style.fontUi
    font.pixelSize: OA.Style.pxSmall
    maximumLineCount: 1
  }

  Text {
    id: captionMeasure
    visible: false
    text: hud.displayText
    font.family: OA.Style.fontUi
    font.pixelSize: OA.Style.pxSmall
    font.weight: Font.Medium
    maximumLineCount: 1
    wrapMode: Text.NoWrap
  }

  // Click surface: clicking during ACTING yields immediately.
  MouseArea {
    anchors.fill: parent
    enabled: activeModeKey === "acting"
    onClicked: hud.sendCmd({ cmd: "yield" })
  }

  // 1. Default single-line text-only row (no dots, no waveforms, no timings, zero FBO shimmer flicker).
  Item {
    anchors.fill: parent
    anchors.leftMargin: 14
    anchors.rightMargin: 14
    visible: activeModeKey === "standby" || activeModeKey === "waking" || activeModeKey === "acting" || activeModeKey === "voice"

    Item {
      id: captionViewport
      anchors.verticalCenter: parent.verticalCenter
      anchors.left: parent.left
      anchors.right: tailSlot.left
      anchors.rightMargin: tailSlot.width > 0 ? 8 : 0
      height: parent.height
      clip: true

      Text {
        id: captionText
        anchors.verticalCenter: parent.verticalCenter
        text: hud.displayText
        color: OA.Style.text
        font.family: OA.Style.fontUi
        font.pixelSize: OA.Style.pxSmall
        font.weight: Font.Medium
        renderType: Text.QtRendering // Crisp subpixel horizontal scroll at 1.25x fractional scaling.
        wrapMode: Text.NoWrap
        maximumLineCount: 1

        // Single pure declarative x binding: centered when short, smooth scroll/follow-tail on overflow.
        x: pill.textOverflow <= 0
             ? Math.round((captionViewport.width - captionText.implicitWidth) * 0.5)
             : (hud.voice === "SPEAKING"
                  ? -pill.textOverflow * pill.speakProgress
                  : -pill.textOverflow)

        // Direct text-only fragment shader (no overlay rectangle, no ShaderEffectSource; 0 FPS idle).
        layer.enabled: pill.shineActive && width > 0 && height > 0
        layer.smooth: true
        layer.effect: ShaderEffect {
          property real progress: -0.35
          property real bandWidth: 0.28
          property real baseAlpha: 0.42
          property color shimmerColor: OA.Style.text
          property color accentColor: OA.Style.accent

          fragmentShader: Qt.resolvedUrl("shimmer.frag.qsb")

          NumberAnimation on progress {
            running: pill.shineActive
            from: -0.35
            to: 1.35
            duration: 1350
            loops: Animation.Infinite
            easing.type: Easing.InOutSine
          }
        }
      }
    }

    SequentialAnimation {
      id: speakScrollAnim
      property int scrollMs: 2000
      PauseAnimation { duration: 380 }
      NumberAnimation {
        target: pill
        property: "speakProgress"
        from: 0.0
        to: 1.0
        duration: speakScrollAnim.scrollMs
        easing.type: Easing.Linear
      }
    }

    Item {
      id: tailSlot
      anchors.right: parent.right
      anchors.verticalCenter: parent.verticalCenter
      width: ((activeModeKey === "voice" && hud.voice === "SPEAKING") || hud.queuedCount > 0) ? 20 : 0
      height: 20

      Rectangle {
        visible: activeModeKey === "voice" && hud.voice === "SPEAKING"
        anchors.fill: parent; radius: 10; color: OA.Style.bgElevated
        Text { anchors.centerIn: parent; text: "×"; color: OA.Style.text; font.pixelSize: 11 }
        MouseArea { anchors.fill: parent; onClicked: hud.sendCmd({ cmd: "barge_in" }) }
      }

      Rectangle {
        visible: hud.voice !== "SPEAKING" && hud.queuedCount > 0
        anchors.fill: parent; radius: 10; color: OA.Style.bgElevated
        Text { anchors.centerIn: parent; text: "+" + hud.queuedCount; color: OA.Style.accent; font.family: OA.Style.fontUi; font.pixelSize: 10; font.weight: Font.DemiBold }
      }
    }
  }

  // 2. YIELDED single-line row.
  Row {
    visible: activeModeKey === "yielded"
    anchors.centerIn: parent
    spacing: 8
    Rectangle { width: 7; height: 7; radius: 3.5; color: OA.Style.warning; anchors.verticalCenter: parent.verticalCenter }
    Text { text: "Paused"; color: OA.Style.text; font.family: OA.Style.fontUi; font.pixelSize: OA.Style.pxSmall; font.weight: Font.Medium; anchors.verticalCenter: parent.verticalCenter }
    Rectangle {
      width: 60; height: 20; radius: 10; color: OA.Style.accent; anchors.verticalCenter: parent.verticalCenter
      Text { anchors.centerIn: parent; text: "Resume"; color: OA.Style.inkOn(OA.Style.accent); font.family: OA.Style.fontUi; font.pixelSize: OA.Style.pxCaption; font.weight: Font.DemiBold }
      MouseArea { anchors.fill: parent; onClicked: hud.sendCmd({ cmd: "resume" }) }
    }
    Rectangle {
      width: 20; height: 20; radius: 10; color: OA.Style.bgElevated; anchors.verticalCenter: parent.verticalCenter
      Text { anchors.centerIn: parent; text: "×"; color: OA.Style.urgent; font.pixelSize: 12 }
      MouseArea { anchors.fill: parent; onClicked: hud.sendCmd({ cmd: "stop_session" }) }
    }
  }

  // 3. GUARDRAIL single-line rectangular pill with [✗] and [✓] (+ h-scroll lockout).
  Item {
    visible: activeModeKey === "guardrail"
    anchors.fill: parent
    anchors.leftMargin: 14
    anchors.rightMargin: 10

    Rectangle {
      id: guardDot
      width: 7; height: 7; radius: 3.5
      anchors.left: parent.left; anchors.verticalCenter: parent.verticalCenter
      color: pill.isDestructive ? OA.Style.urgent : OA.Style.warning
    }

    Item {
      id: cmdViewport
      anchors.left: guardDot.right; anchors.leftMargin: 8
      anchors.right: guardBtns.left; anchors.rightMargin: 8
      anchors.verticalCenter: parent.verticalCenter
      height: 24; clip: true

      Flickable {
        id: cmdFlick
        anchors.fill: parent
        contentWidth: cmdText.implicitWidth
        contentHeight: height
        flickableDirection: Flickable.HorizontalFlick
        onContentXChanged: {
          if (contentWidth <= width || contentX + width >= contentWidth - 4) pill.fullCmdViewed = true
        }
        Text {
          id: cmdText
          anchors.verticalCenter: parent.verticalCenter
          text: hud.gate ? String(hud.gate.body || hud.gate.title || "") : ""
          color: OA.Style.text
          font.family: OA.Style.fontUi
          font.pixelSize: OA.Style.pxSmall
          maximumLineCount: 1
        }
      }
    }

    Row {
      id: guardBtns
      anchors.right: parent.right; anchors.verticalCenter: parent.verticalCenter
      spacing: 6
      Rectangle {
        width: 26; height: 24; radius: 7; color: OA.Style.bgElevated
        Text { anchors.centerIn: parent; text: "✗"; color: OA.Style.text; font.pixelSize: 13 }
        MouseArea { anchors.fill: parent; onClicked: hud.replyGate("deny") }
      }
      Rectangle {
        width: 26; height: 24; radius: 7
        color: pill.isDestructive ? OA.Style.urgent : OA.Style.warning
        opacity: pill.approveLocked ? 0.35 : 1.0
        Text { anchors.centerIn: parent; text: "✓"; color: OA.Style.inkOn(parent.color); font.pixelSize: 13; font.weight: Font.Bold }
        MouseArea {
          anchors.fill: parent
          onClicked: {
            if (pill.approveLocked) pill.revealCmd()
            else hud.replyGate("approve")
          }
        }
      }
    }
  }

  // 4. P1 single-line inline choice chips.
  Row {
    visible: activeModeKey === "p1"
    anchors.centerIn: parent
    spacing: 6
    Text { text: hud.gate ? String(hud.gate.title || "Pick") : ""; color: OA.Style.muted; font.family: OA.Style.fontUi; font.pixelSize: OA.Style.pxCaption; maximumLineCount: 1; anchors.verticalCenter: parent.verticalCenter }
    Repeater {
      model: (hud.gate && Array.isArray(hud.gate.options)) ? hud.gate.options.slice(0, 4) : []
      Rectangle {
        height: 22; width: Math.min(110, chipLbl.implicitWidth + 14); radius: 6
        color: OA.Style.bgElevated; anchors.verticalCenter: parent.verticalCenter
        Text { id: chipLbl; anchors.centerIn: parent; text: (index + 1) + " " + String(modelData.label || ""); color: OA.Style.text; font.family: OA.Style.fontUi; font.pixelSize: OA.Style.pxCaption; maximumLineCount: 1; elide: Text.ElideRight; width: Math.min(96, implicitWidth) }
        MouseArea { anchors.fill: parent; onClicked: hud.replyGate(String(modelData.id || (index + 1))) }
      }
    }
    Rectangle {
      width: 24; height: 22; radius: 6; color: OA.Style.bgElevated; anchors.verticalCenter: parent.verticalCenter
      Text { anchors.centerIn: parent; text: "✗"; color: OA.Style.text; font.pixelSize: 11 }
      MouseArea { anchors.fill: parent; onClicked: hud.replyGate("deny") }
    }
  }

  // 5. SERVICE ERROR single-line row.
  Row {
    visible: activeModeKey === "error"
    anchors.centerIn: parent
    spacing: 8
    Rectangle { width: 7; height: 7; radius: 3.5; color: OA.Style.urgent; anchors.verticalCenter: parent.verticalCenter }
    Text { text: hud.errorText || "Service unavailable"; color: OA.Style.text; font.family: OA.Style.fontUi; font.pixelSize: OA.Style.pxSmall; maximumLineCount: 1; elide: Text.ElideRight; width: Math.min(210, implicitWidth); anchors.verticalCenter: parent.verticalCenter }
    Rectangle {
      width: 24; height: 22; radius: 6; color: OA.Style.bgElevated; anchors.verticalCenter: parent.verticalCenter
      Text { anchors.centerIn: parent; text: "↻"; color: OA.Style.text; font.pixelSize: 12 }
      MouseArea { anchors.fill: parent; onClicked: hud.sendCmd({ cmd: "resume" }) }
    }
    Rectangle {
      width: 24; height: 22; radius: 6; color: OA.Style.bgElevated; anchors.verticalCenter: parent.verticalCenter
      Text { anchors.centerIn: parent; text: "✗"; color: OA.Style.text; font.pixelSize: 11 }
      MouseArea { anchors.fill: parent; onClicked: hud.sendCmd({ cmd: "dismiss_error" }) }
    }
  }
}
