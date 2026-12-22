import QtQuick
import qs.Commons
import qs.Commons as Commons

// Blocking safety / review confirm card (Image 2): amber countdown + Esc/Enter pills.
Item {
  id: card

  property string subtitle: ""
  property string title: ""
  property var details: []
  property string cancelLabel: "Cancel"
  property string allowLabel: "Allow"
  property string escKeyLabel: "esc"
  property string enterKeyLabel: "↵"
  property real progress: 1.0

  signal cancelClicked()
  signal allowClicked()

  readonly property color accentColor: Commons.Color.accent
  readonly property color amberColor: Commons.Color.warning
  readonly property color allowTextColor: Util.luminance(accentColor) > 0.45 ? "#101010" : "#ffffff"

  readonly property var detailList: {
    if (!details || typeof details === "string") return []
    var out = []
    if (typeof details.length === "number") {
      for (var i = 0; i < Math.min(4, details.length); i++) {
        var s = String(details[i] || "").trim()
        if (s !== "") out.push(s)
      }
    }
    return out
  }

  implicitWidth: Style.space(420)
  implicitHeight: col.implicitHeight + Style.space(22)

  Column {
    id: col
    anchors.top: parent.top
    anchors.topMargin: Style.space(12)
    anchors.left: parent.left
    anchors.leftMargin: Style.space(18)
    anchors.right: parent.right
    anchors.rightMargin: Style.space(18)
    spacing: Style.space(10)

    Column {
      width: parent.width
      spacing: Style.space(3)

        Text {
          visible: card.subtitle !== ""
          width: parent.width
          text: card.subtitle
          textFormat: Text.PlainText
          color: Commons.Color.muted
          font.family: Style.font.menuFamily
          font.pixelSize: Style.font.bodySmall
          elide: Text.ElideRight
          maximumLineCount: 1
        }

        Text {
          width: parent.width
          text: card.title
          textFormat: Text.PlainText
          color: Commons.Color.popups.text
          font.family: Style.font.menuFamily
          font.pixelSize: Style.font.heading
          font.bold: true
          wrapMode: Text.Wrap
          maximumLineCount: 3
          elide: Text.ElideRight
        }

      Repeater {
        model: card.detailList

        Text {
          width: col.width
          text: modelData
          textFormat: Text.PlainText
          color: Commons.Color.muted
          font.family: Style.font.menuFamily
          font.pixelSize: Style.font.caption
          elide: Text.ElideRight
          maximumLineCount: 1
        }
      }
    }

    Row {
      width: parent.width
      spacing: Style.space(10)
      readonly property real btnW: Math.floor((width - spacing) / 2)

      Rectangle {
        width: parent.btnW
        height: Style.space(34)
        radius: height / 2
        color: cancelMouse.containsMouse ? Util.alpha(Commons.Color.popups.text, 0.22) : Util.alpha(Commons.Color.popups.text, 0.13)
        border.width: 1
        border.color: Util.alpha(Commons.Color.popups.text, 0.08)

        Row {
          anchors.centerIn: parent
          spacing: Style.space(6)
          Text {
            anchors.verticalCenter: parent.verticalCenter
            text: card.cancelLabel
            color: Commons.Color.popups.text
            font.family: Style.font.menuFamily
            font.pixelSize: Style.font.bodySmall
            font.weight: Font.Medium
          }
          Rectangle {
            anchors.verticalCenter: parent.verticalCenter
            width: escText.implicitWidth + Style.space(10)
            height: Style.space(18)
            radius: Style.space(5)
            color: Util.alpha(Commons.Color.popups.text, 0.12)
            Text {
              id: escText
              anchors.centerIn: parent
              text: card.escKeyLabel
              color: Commons.Color.muted
              font.family: Style.font.menuFamily
              font.pixelSize: Style.font.caption
            }
          }
        }
        MouseArea {
          id: cancelMouse
          anchors.fill: parent
          hoverEnabled: true
          cursorShape: Qt.PointingHandCursor
          onClicked: card.cancelClicked()
        }
      }

      Rectangle {
        width: parent.btnW
        height: Style.space(34)
        radius: height / 2
        color: allowMouse.containsMouse ? Util.alpha(card.accentColor, 0.90) : card.accentColor

        Row {
          anchors.centerIn: parent
          spacing: Style.space(6)
          Text {
            anchors.verticalCenter: parent.verticalCenter
            text: card.allowLabel
            color: card.allowTextColor
            font.family: Style.font.menuFamily
            font.pixelSize: Style.font.bodySmall
            font.bold: true
          }
          Rectangle {
            anchors.verticalCenter: parent.verticalCenter
            width: enterText.implicitWidth + Style.space(10)
            height: Style.space(18)
            radius: Style.space(5)
            color: Util.alpha(card.allowTextColor, 0.18)
            Text {
              id: enterText
              anchors.centerIn: parent
              text: card.enterKeyLabel
              color: card.allowTextColor
              font.family: Style.font.menuFamily
              font.pixelSize: Style.font.caption
            }
          }
        }
        MouseArea {
          id: allowMouse
          anchors.fill: parent
          hoverEnabled: true
          cursorShape: Qt.PointingHandCursor
          onClicked: card.allowClicked()
        }
      }
    }

    Rectangle {
      width: parent.width
      height: Style.space(3)
      radius: height / 2
      color: Util.alpha(Commons.Color.popups.text, 0.10)
      clip: true

      Rectangle {
        height: parent.height
        radius: parent.radius
        width: Math.max(0, Math.min(1, card.progress)) * parent.width
        color: card.amberColor
      }
    }
  }
}
