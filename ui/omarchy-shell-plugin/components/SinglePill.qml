import QtQuick
import ".." as OA

// The single auto-sizing handover pill (always one line for every status/voice/guardrail state).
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

  Component.onCompleted: recomputeWidth(true)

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
    function onDisplayTextChanged() { pill.recomputeWidth(!pill.visible) }
    function onMeterTextChanged() { pill.recomputeWidth(!pill.visible) }
    function onTtlWarnChanged() { pill.recomputeWidth(true) }
  }

  Connections {
    target: lineText
    function onNaturalWidthChanged() {
      if (pill.visible && (pill.activeModeKey === "voice" || pill.activeModeKey === "acting")) {
        pill.recomputeWidth(false)
      }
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
    var leadW = (mode === "voice") ? 52 : 30
    var meterW = (hud.meterText.length > 0 && hud.voice !== "SPEAKING" && mode !== "acting") ? Math.min(320, meterMeasure.implicitWidth + 16) : 0
    var tailW = (mode === "acting") ? 50 : ((hud.voice === "SPEAKING") ? 36 : Math.max(16, meterW))
    var tw = Math.min(480, lineText.naturalWidth)
    hud.updateDesiredWidth(Math.min(740, leadW + tw + tailW + 28), mode === "voice" ? 164 : 132, immediate)
  }

  readonly property real targetHeight: {
    if (activeModeKey === "controls") return OA.Style.hControls
    if (activeModeKey === "guardrail" || activeModeKey === "p1" || activeModeKey === "error") return OA.Style.hGuard
    if (activeModeKey === "voice" || activeModeKey === "yielded") return OA.Style.hVoice
    return OA.Style.hCompact
  }

  width: hud.targetPillWidth
  height: targetHeight
  radius: (activeModeKey === "guardrail" || activeModeKey === "p1" || activeModeKey === "error") ? OA.Style.rRect
        : (activeModeKey === "controls" ? OA.Style.rDrawer : height / 2)
  color: OA.Style.bg
  border.width: 0
  clip: true

  Behavior on width { NumberAnimation { duration: 180; easing.type: Easing.OutCubic } }
  Behavior on height { NumberAnimation { duration: 180; easing.type: Easing.OutCubic } }
  Behavior on radius { NumberAnimation { duration: 180; easing.type: Easing.OutCubic } }

  // Hidden measurer for exact single-line width & overflow check.
  Text {
    id: cmdMeasure
    visible: false
    text: hud.gate ? String(hud.gate.body || hud.gate.title || "") : ""
    font.family: OA.Style.fontUi
    font.pixelSize: OA.Style.pxSmall
    maximumLineCount: 1
  }

  Text {
    id: meterMeasure
    visible: false
    text: hud.meterText
    font.family: OA.Style.fontUi
    font.pixelSize: OA.Style.pxCaption
    maximumLineCount: 1
  }

  // Click surface: clicking during ACTING yields immediately.
  MouseArea {
    anchors.fill: parent
    enabled: activeModeKey === "acting"
    onClicked: hud.sendCmd({ cmd: "yield" })
  }

  // 1. Default single-line state row (STANDBY, WAKING, ACTING, VOICE).
  Item {
    anchors.fill: parent
    anchors.leftMargin: 14
    anchors.rightMargin: 14
    visible: activeModeKey === "standby" || activeModeKey === "waking" || activeModeKey === "acting" || activeModeKey === "voice"

    Rectangle {
      id: statusDot
      width: 7; height: 7; radius: 3.5
      anchors.verticalCenter: parent.verticalCenter
      anchors.left: parent.left
      color: {
        if (hud.degradedDot && activeModeKey === "standby") return OA.Style.urgent
        if (hud.ttlWarn || hud.staleHeartbeat) return OA.Style.warning
        if (activeModeKey === "acting" || activeModeKey === "waking") return OA.Style.accent
        if (activeModeKey === "voice") return OA.Style.accent
        return OA.Style.muted
      }
      SequentialAnimation on opacity {
        running: pill.activeModeKey === "acting" && !hud.staleHeartbeat
        loops: Animation.Infinite
        NumberAnimation { from: 1.0; to: 0.42; duration: 1200; easing.type: Easing.InOutSine }
        NumberAnimation { from: 0.42; to: 1.0; duration: 1200; easing.type: Easing.InOutSine }
      }
    }

    // Minimal 4-bar waveform for voice (true PCM RMS on SPEAKING, calm dim pulse on LISTENING).
    Row {
      id: waveBars
      visible: activeModeKey === "voice" && (hud.voice === "SPEAKING" || hud.voice === "LISTENING")
      anchors.left: statusDot.right
      anchors.leftMargin: 6
      anchors.verticalCenter: parent.verticalCenter
      spacing: 2
      Repeater {
        model: [0.55, 1.0, 0.78, 0.48]
        Rectangle {
          width: 2.5; radius: 1.25
          anchors.verticalCenter: parent.verticalCenter
          color: OA.Style.accent
          height: {
            var base = hud.voice === "SPEAKING" ? Math.max(0.22, hud.rmsLevel) : 0.45
            return Math.max(3, Math.round(14 * base * modelData))
          }
        }
      }
    }

    ShimmerText {
      id: lineText
      visible: hud.displayText.length > 0 || hud.ttlWarn
      active: hud.shimmerActive
      anchors.verticalCenter: parent.verticalCenter
      anchors.left: waveBars.visible ? waveBars.right : statusDot.right
      anchors.leftMargin: 7
      anchors.right: tailSlot.left
      anchors.rightMargin: 6
      text: hud.displayText.length > 0 ? hud.displayText : (hud.ttlWarn ? hud.formatMmSs(hud.ttlSec) : "")
      textColor: hud.ttlWarn && hud.displayText.length === 0 ? OA.Style.warning : OA.Style.text
    }

    Item {
      id: tailSlot
      anchors.right: parent.right
      anchors.verticalCenter: parent.verticalCenter
      width: (activeModeKey === "acting") ? elapsedLbl.implicitWidth
           : (hud.voice === "SPEAKING" ? 20
           : (hud.meterText.length > 0 ? Math.min(320, meterMeasure.implicitWidth + 8) : 12))
      height: 20

      Text {
        id: elapsedLbl
        visible: activeModeKey === "acting"
        anchors.centerIn: parent
        text: hud.elapsedText
        color: OA.Style.muted
        font.family: OA.Style.fontUi
        font.pixelSize: OA.Style.pxCaption
      }
      Text {
        id: meterLbl
        visible: activeModeKey !== "acting" && hud.voice !== "SPEAKING" && hud.meterText.length > 0
        anchors.fill: parent
        verticalAlignment: Text.AlignVCenter
        horizontalAlignment: Text.AlignRight
        text: hud.meterText
        color: OA.Style.muted
        font.family: OA.Style.fontUi
        font.pixelSize: OA.Style.pxCaption
        elide: Text.ElideRight
        maximumLineCount: 1
      }
      Text {
        visible: activeModeKey === "standby" && !hud.ttlWarn
        anchors.centerIn: parent
        text: "▾"
        color: OA.Style.muted
        font.pixelSize: 10
      }
      Rectangle {
        visible: activeModeKey === "voice" && hud.voice === "SPEAKING"
        anchors.fill: parent; radius: 10; color: OA.Style.bgElevated
        Text { anchors.centerIn: parent; text: "×"; color: OA.Style.text; font.pixelSize: 11 }
        MouseArea { anchors.fill: parent; onClicked: hud.sendCmd({ cmd: "barge_in" }) }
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
      MouseArea { anchors.fill: parent; onClicked: hud.controlsOpen = true }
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
      MouseArea { anchors.fill: parent; onClicked: { hud.session = "STANDBY"; hud.degradedDot = true } }
    }
  }

}
