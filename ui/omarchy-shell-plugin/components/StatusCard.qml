import QtQuick
import QtQuick.Controls
import qs.Commons
import qs.Commons as Commons

// Unified Execution, Loading, Paused, and Checklist notch card (Images 1 & 3).
Item {
  id: card

  property string modeState: "acting" // idle | acting | observing | waiting | paused | done | error | aborted | interrupted | steered
  property string title: ""
  property string subtitle: ""
  property string kicker: ""
  property int step: 0
  property int total: 0
  property real progress: -1 // 0..1 linear progress, <0 indeterminate when busy
  property var steps: []
  property string ctaLabel: ""
  property string ctaId: ""
  property bool inputOpen: false
  property string resumeLabel: "Resume"
  property string stopLabel: "Stop"
  property string steerPlaceholder: "Type steer instruction (Enter sends, Esc closes)…"

  signal stopClicked()
  signal resumeClicked()
  signal ctaClicked(string id)
  signal toggleInputClicked()
  signal submitSteer(string message)
  signal closeInputRequested()

  readonly property bool isBusy: modeState === "acting" || modeState === "observing" || modeState === "waiting"
  readonly property bool isPaused: modeState === "paused" || modeState === "interrupted"
  readonly property bool hasSteps: Array.isArray(steps) && steps.length > 0
  readonly property bool hasCta: ctaLabel !== ""
  readonly property bool showBar: isBusy || progress >= 0

  readonly property color stateColor: {
    if (modeState === "error" || modeState === "aborted") return Commons.Color.urgent
    if (isPaused) return Commons.Color.warning
    if (modeState === "done") return "#4ade80"
    if (isBusy) return Commons.Color.accent
    return Util.alpha(Commons.Color.muted, 0.7)
  }

  readonly property string computedSub: {
    if (total > 0 && step > 0) {
      var prefix = "Step " + step + (total > 0 ? "/" + total : "")
      return subtitle !== "" ? (prefix + " · " + subtitle) : prefix
    }
    return subtitle
  }

  function focusInput() {
    Qt.callLater(function() {
      if (card.inputOpen) steerField.forceActiveFocus()
    })
  }

  implicitWidth: hasSteps || inputOpen ? Style.space(420) : Style.space(372)
  implicitHeight: col.implicitHeight + Style.space(22)

  Column {
    id: col
    anchors.top: parent.top
    anchors.topMargin: Style.space(11)
    anchors.left: parent.left
    anchors.leftMargin: Style.space(16)
    anchors.right: parent.right
    anchors.rightMargin: Style.space(16)
    spacing: Style.space(9)

    Row {
      width: parent.width
      spacing: Style.space(10)

      Rectangle {
        anchors.verticalCenter: parent.verticalCenter
        width: Style.space(8)
        height: Style.space(8)
        radius: width / 2
        color: card.stateColor

        SequentialAnimation on opacity {
          running: card.visible && card.isBusy
          loops: Animation.Infinite
          NumberAnimation { from: 1.0; to: 0.35; duration: 700; easing.type: Easing.InOutSine }
          NumberAnimation { from: 0.35; to: 1.0; duration: 700; easing.type: Easing.InOutSine }
        }
      }

      Column {
        anchors.verticalCenter: parent.verticalCenter
        width: parent.width - Style.space(18) - actionsRow.width - Style.space(10)
        spacing: Style.space(2)

        Text {
          visible: card.kicker !== ""
          width: parent.width
          text: card.kicker
          textFormat: Text.PlainText
          color: Commons.Color.muted
          font.family: Style.font.menuFamily
          font.pixelSize: Style.font.caption
          elide: Text.ElideRight
          maximumLineCount: 1
        }

        Text {
          width: parent.width
          text: card.title !== "" ? card.title : (card.isPaused ? "Paused" : "Agent active")
          textFormat: Text.PlainText
          color: Commons.Color.popups.text
          font.family: Style.font.menuFamily
          font.pixelSize: Style.font.body
          font.bold: true
          elide: Text.ElideRight
          maximumLineCount: 1
        }

        Text {
          visible: card.computedSub !== ""
          width: parent.width
          text: card.computedSub
          textFormat: Text.PlainText
          color: Commons.Color.muted
          font.family: Style.font.menuFamily
          font.pixelSize: Style.font.caption
          elide: Text.ElideRight
          maximumLineCount: 1
        }
      }

      Row {
        id: actionsRow
        anchors.verticalCenter: parent.verticalCenter
        spacing: Style.space(6)

        Rectangle {
          width: Style.space(24)
          height: Style.space(24)
          radius: height / 2
          color: editMouse.containsMouse ? Util.alpha(Commons.Color.popups.text, 0.16) : Util.alpha(Commons.Color.popups.text, 0.08)

          Text {
            anchors.centerIn: parent
            text: card.inputOpen ? "−" : "✎"
            color: Commons.Color.popups.text
            font.pixelSize: Style.font.caption
          }
          MouseArea {
            id: editMouse
            anchors.fill: parent
            hoverEnabled: true
            cursorShape: Qt.PointingHandCursor
            onClicked: card.toggleInputClicked()
          }
        }

        Rectangle {
          visible: card.isBusy || card.isPaused
          implicitWidth: actionLbl.implicitWidth + Style.space(18)
          height: Style.space(24)
          radius: height / 2
          color: card.isPaused
            ? (actMouse.containsMouse ? Commons.Color.accent : Util.alpha(Commons.Color.accent, 0.88))
            : (actMouse.containsMouse ? Util.alpha(Commons.Color.popups.text, 0.22) : Util.alpha(Commons.Color.popups.text, 0.12))

          Text {
            id: actionLbl
            anchors.centerIn: parent
            text: card.isPaused ? card.resumeLabel : card.stopLabel
            color: card.isPaused && Util.luminance(Commons.Color.accent) > 0.45 ? "#101010" : Commons.Color.popups.text
            font.family: Style.font.menuFamily
            font.pixelSize: Style.font.caption
            font.bold: true
          }
          MouseArea {
            id: actMouse
            anchors.fill: parent
            hoverEnabled: true
            cursorShape: Qt.PointingHandCursor
            onClicked: card.isPaused ? card.resumeClicked() : card.stopClicked()
          }
        }
      }
    }

    Column {
      visible: card.hasSteps
      width: parent.width
      leftPadding: Style.space(18)
      spacing: Style.space(5)

      Repeater {
        model: card.hasSteps ? card.steps.slice(0, 5) : []

        Row {
          width: parent.width - Style.space(18)
          spacing: Style.space(8)
          readonly property string st: String((modelData && modelData.status) || "pending")
          readonly property color ringClr: st === "done" ? "#4ade80" : (st === "active" ? Commons.Color.accent : (st === "error" ? Commons.Color.urgent : Commons.Color.warning))

          Rectangle {
            anchors.verticalCenter: parent.verticalCenter
            width: Style.space(12)
            height: Style.space(12)
            radius: width / 2
            color: "transparent"
            border.width: 1.8
            border.color: ringClr

            Rectangle {
              anchors.centerIn: parent
              visible: st === "done" || st === "active"
              width: Style.space(4)
              height: Style.space(4)
              radius: width / 2
              color: ringClr
            }
          }

          Text {
            anchors.verticalCenter: parent.verticalCenter
            width: parent.width - Style.space(22)
            text: String((modelData && (modelData.label || modelData.title)) || modelData || "")
            textFormat: Text.PlainText
            color: st === "pending" ? Commons.Color.muted : Commons.Color.popups.text
            font.family: Style.font.menuFamily
            font.pixelSize: Style.font.bodySmall
            elide: Text.ElideRight
            maximumLineCount: 1
          }
        }
      }
    }

    Item {
      visible: card.hasCta
      width: parent.width
      height: Style.space(28)

      Rectangle {
        anchors.right: parent.right
        implicitWidth: ctaText.implicitWidth + Style.space(24)
        height: Style.space(28)
        radius: height / 2
        color: ctaMouse.containsMouse ? Util.alpha(Commons.Color.accent, 0.9) : Commons.Color.accent

        Text {
          id: ctaText
          anchors.centerIn: parent
          text: card.ctaLabel
          color: Util.luminance(Commons.Color.accent) > 0.45 ? "#101010" : "#ffffff"
          font.family: Style.font.menuFamily
          font.pixelSize: Style.font.bodySmall
          font.bold: true
        }
        MouseArea {
          id: ctaMouse
          anchors.fill: parent
          hoverEnabled: true
          cursorShape: Qt.PointingHandCursor
          onClicked: card.ctaClicked(card.ctaId)
        }
      }
    }

    TextField {
      id: steerField
      visible: card.inputOpen
      width: parent.width
      height: Style.space(34)
      color: Commons.Color.popups.text
      font.family: Style.font.menuFamily
      font.pixelSize: Style.font.bodySmall
      placeholderText: card.steerPlaceholder
      placeholderTextColor: Commons.Color.muted
      selectByMouse: true
      background: Rectangle {
        radius: Style.space(8)
        color: Util.alpha(Commons.Color.background, 0.85)
        border.width: 1
        border.color: steerField.activeFocus ? Commons.Color.accent : Util.alpha(Commons.Color.popups.text, 0.16)
      }
      Keys.onEscapePressed: {
        steerField.focus = false
        card.closeInputRequested()
      }
      onAccepted: {
        var msg = String(steerField.text || "").trim()
        if (msg.length > 0) {
          card.submitSteer(msg)
          steerField.clear()
        } else {
          steerField.focus = false
          card.closeInputRequested()
        }
      }
    }

    Rectangle {
      visible: card.showBar
      width: parent.width
      height: Style.space(3)
      radius: height / 2
      color: Util.alpha(Commons.Color.popups.text, 0.12)
      clip: true

      Rectangle {
        height: parent.height
        radius: parent.radius
        color: card.modeState === "error" ? Commons.Color.urgent : Commons.Color.accent
        width: card.progress >= 0 ? Math.max(0, Math.min(1, card.progress)) * parent.width : parent.width * 0.34
        x: card.progress >= 0 ? 0 : sweepVal * (parent.width - width)
        property real sweepVal: 0

        SequentialAnimation on sweepVal {
          running: card.visible && card.showBar && card.progress < 0
          loops: Animation.Infinite
          NumberAnimation { from: 0.0; to: 1.0; duration: 950; easing.type: Easing.InOutQuad }
          NumberAnimation { from: 1.0; to: 0.0; duration: 950; easing.type: Easing.InOutQuad }
        }
      }
    }
  }
}
