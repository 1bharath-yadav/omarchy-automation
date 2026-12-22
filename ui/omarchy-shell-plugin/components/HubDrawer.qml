import QtQuick
import QtQuick.Controls
import qs.Commons
import qs.Commons as Commons

// Expanded Command Bar + Horizontal Multi-Task Hub Drawer (Image 4, P2).
Item {
  id: hub

  property var tasks: [] // [{ id, source, title, state, statusText, waitingPrompt }]
  property string placeholder: "Type steer or command · Super+H to close…"
  property string emptyText: "No active background tasks"
  property string ctxApp: ""
  property string ctxSelection: ""

  signal submitCommand(string text)
  signal taskActivated(string taskId)
  signal closeRequested()
  signal clearContextRequested()

  function focusCommand() {
    Qt.callLater(function() { cmdField.forceActiveFocus() })
  }

  readonly property var visibleTasks: Array.isArray(tasks) ? tasks.slice(0, 5) : []

  implicitWidth: Math.max(Style.space(420), Math.min(Style.space(620), Math.max(cmdBar.width, taskRow.implicitWidth)))
  implicitHeight: col.implicitHeight

  Column {
    id: col
    anchors.top: parent.top
    anchors.topMargin: Style.space(10)
    anchors.horizontalCenter: parent.horizontalCenter
    spacing: Style.space(10)

    // Floating Command / Steer pill bar.
    Rectangle {
      id: cmdBar
      anchors.horizontalCenter: parent.horizontalCenter
      width: Style.space(390)
      height: Style.space(34)
      radius: height / 2
      color: Util.alpha(Commons.Color.popups.background, 0.94)
      border.width: 1
      border.color: cmdField.activeFocus ? Commons.Color.accent : Util.alpha(Commons.Color.popups.text, 0.16)

      Row {
        anchors.fill: parent
        anchors.leftMargin: Style.space(14)
        anchors.rightMargin: Style.space(10)
        spacing: Style.space(8)

        TextField {
          id: cmdField
          anchors.verticalCenter: parent.verticalCenter
          width: parent.width - hintBadge.width - Style.space(10)
          height: parent.height - Style.space(6)
          color: Commons.Color.popups.text
          font.family: Style.font.menuFamily
          font.pixelSize: Style.font.bodySmall
          placeholderText: hub.placeholder
          placeholderTextColor: Commons.Color.muted
          selectByMouse: true
          background: Item {}
          Keys.onEscapePressed: {
            cmdField.focus = false
            hub.closeRequested()
          }
          onAccepted: {
            var msg = String(cmdField.text || "").trim()
            if (msg.length > 0) {
              hub.submitCommand(msg)
              cmdField.clear()
            } else {
              cmdField.focus = false
              hub.closeRequested()
            }
          }
        }

        Rectangle {
          id: hintBadge
          anchors.verticalCenter: parent.verticalCenter
          width: hintLbl.implicitWidth + Style.space(10)
          height: Style.space(20)
          radius: Style.space(6)
          color: Util.alpha(Commons.Color.popups.text, 0.12)

          Text {
            id: hintLbl
            anchors.centerIn: parent
            text: "Super+H"
            color: Commons.Color.muted
            font.family: Style.font.menuFamily
            font.pixelSize: Style.font.caption
          }
        }
      }
    }

    // Optional ambient context chip (focused app + primary selection snippet).
    Rectangle {
      visible: hub.ctxApp !== "" || hub.ctxSelection !== ""
      anchors.horizontalCenter: parent.horizontalCenter
      width: Math.min(Style.space(390), ctxRow.implicitWidth + Style.space(18))
      height: Style.space(22)
      radius: height / 2
      color: Util.alpha(Commons.Color.accent, 0.16)
      border.width: 1
      border.color: Util.alpha(Commons.Color.accent, 0.35)

      Row {
        id: ctxRow
        anchors.centerIn: parent
        spacing: Style.space(6)

        Text {
          anchors.verticalCenter: parent.verticalCenter
          width: Math.min(implicitWidth, Style.space(330))
          text: (hub.ctxApp !== "" ? hub.ctxApp : "ctx") + (hub.ctxSelection !== "" ? (" · \"" + hub.ctxSelection + "\"") : "")
          textFormat: Text.PlainText
          color: Commons.Color.popups.text
          font.family: Style.font.menuFamily
          font.pixelSize: Style.font.caption
          elide: Text.ElideRight
          maximumLineCount: 1
        }

        Text {
          anchors.verticalCenter: parent.verticalCenter
          text: "×"
          color: Commons.Color.muted
          font.pixelSize: Style.font.caption
          MouseArea {
            anchors.fill: parent
            cursorShape: Qt.PointingHandCursor
            onClicked: hub.clearContextRequested()
          }
        }
      }
    }

    // Horizontal strip of 3-token task tiles.
    Row {
      id: taskRow
      anchors.horizontalCenter: parent.horizontalCenter
      spacing: Style.space(10)

      Repeater {
        model: hub.visibleTasks

        Rectangle {
          width: Style.space(126)
          height: Style.space(76)
          radius: Style.space(14)
          readonly property string st: String((modelData && modelData.state) || "working")
          readonly property color dotClr: st === "ready" || st === "done"
            ? "#4ade80"
            : (st === "warn" || st === "paused" ? Commons.Color.warning : (st === "error" ? Commons.Color.urgent : Commons.Color.accent))
          color: tileMouse.containsMouse ? Util.alpha(Commons.Color.popups.background, 0.98) : Util.alpha(Commons.Color.popups.background, 0.92)
          border.width: 1
          border.color: (modelData && modelData.waitingPrompt)
            ? Util.alpha(Commons.Color.warning, 0.72)
            : (tileMouse.containsMouse ? Util.alpha(Commons.Color.accent, 0.5) : Util.alpha(Commons.Color.popups.text, 0.12))

          Column {
            anchors.fill: parent
            anchors.margins: Style.space(10)
            spacing: Style.space(4)

            Row {
              width: parent.width
              spacing: Style.space(6)
              Rectangle {
                anchors.verticalCenter: parent.verticalCenter
                width: Style.space(7)
                height: Style.space(7)
                radius: width / 2
                color: dotClr
              }
              Text {
                anchors.verticalCenter: parent.verticalCenter
                width: parent.width - Style.space(13)
                text: String((modelData && modelData.source) || "task")
                textFormat: Text.PlainText
                color: Commons.Color.muted
                font.family: Style.font.menuFamily
                font.pixelSize: Style.font.caption
                elide: Text.ElideRight
                maximumLineCount: 1
              }
            }

            Text {
              width: parent.width
              text: String((modelData && modelData.title) || "")
              textFormat: Text.PlainText
              color: Commons.Color.popups.text
              font.family: Style.font.menuFamily
              font.pixelSize: Style.font.bodySmall
              font.bold: true
              wrapMode: Text.Wrap
              maximumLineCount: 2
              elide: Text.ElideRight
            }

            Text {
              width: parent.width
              text: String((modelData && (modelData.statusText || modelData.state)) || "")
              textFormat: Text.PlainText
              color: st === "ready" || st === "done" ? "#4ade80" : Commons.Color.muted
              font.family: Style.font.menuFamily
              font.pixelSize: Style.font.caption
              elide: Text.ElideRight
              maximumLineCount: 1
            }
          }

          MouseArea {
            id: tileMouse
            anchors.fill: parent
            hoverEnabled: true
            cursorShape: Qt.PointingHandCursor
            onClicked: hub.taskActivated(String(modelData.id || ""))
          }
        }
      }

      Rectangle {
        visible: hub.visibleTasks.length === 0
        width: Style.space(220)
        height: Style.space(34)
        radius: Style.space(10)
        color: Util.alpha(Commons.Color.popups.background, 0.85)
        border.width: 1
        border.color: Util.alpha(Commons.Color.popups.text, 0.10)

        Text {
          anchors.centerIn: parent
          text: hub.emptyText
          color: Commons.Color.muted
          font.family: Style.font.menuFamily
          font.pixelSize: Style.font.caption
        }
      }
    }
  }
}
