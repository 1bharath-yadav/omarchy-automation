import QtQuick
import qs.Commons
import qs.Commons as Commons

// Blocking 1-4 keyboard option selector card (Capability A, P1).
Item {
  id: card

  property string subtitle: ""
  property string title: ""
  property var options: [] // [{ id, label, hint }]
  property int selectedIndex: 0
  property string cancelLabel: "Cancel"
  property string selectHint: "1–4 select · ↵ confirm · esc cancel"
  property real progress: 1.0

  signal optionChosen(int index, string optionId, string label)
  signal cancelClicked()

  readonly property var visibleOptions: {
    if (!options || typeof options.length !== "number") return []
    var out = []
    for (var i = 0; i < Math.min(4, options.length); i++) {
      var item = options[i]
      if (typeof item === "string") {
        out.push({ id: String(i + 1), label: item, hint: "" })
      } else if (item && typeof item === "object") {
        out.push({
          id: String(item.id !== undefined ? item.id : (i + 1)),
          label: String(item.label || item.title || ("Option " + (i + 1))),
          hint: String(item.hint || "")
        })
      }
    }
    return out
  }

  implicitWidth: Style.space(420)
  implicitHeight: col.implicitHeight + Style.space(20)

  Column {
    id: col
    anchors.top: parent.top
    anchors.topMargin: Style.space(12)
    anchors.left: parent.left
    anchors.leftMargin: Style.space(18)
    anchors.right: parent.right
    anchors.rightMargin: Style.space(18)
    spacing: Style.space(8)

    Column {
      width: parent.width
      spacing: Style.space(2)

        Text {
          visible: card.subtitle !== ""
          width: parent.width
          text: card.subtitle
          textFormat: Text.PlainText
          color: Commons.Color.muted
          font.family: Style.font.menuFamily
          font.pixelSize: Style.font.caption
          elide: Text.ElideRight
          maximumLineCount: 1
        }

      Text {
        width: parent.width
        text: card.title !== "" ? card.title : "Choose an option"
        textFormat: Text.PlainText
        color: Commons.Color.popups.text
        font.family: Style.font.menuFamily
        font.pixelSize: Style.font.body
        font.bold: true
        wrapMode: Text.Wrap
        maximumLineCount: 2
        elide: Text.ElideRight
      }
    }

    Column {
      width: parent.width
      spacing: Style.space(5)

      Repeater {
        model: card.visibleOptions

        Rectangle {
          width: parent.width
          height: Style.space(32)
          radius: Style.space(10)
          readonly property bool isActive: optMouse.containsMouse || index === card.selectedIndex
          color: isActive ? Util.alpha(Commons.Color.accent, 0.22) : Util.alpha(Commons.Color.popups.text, 0.08)
          border.width: 1
          border.color: isActive ? Util.alpha(Commons.Color.accent, 0.72) : Util.alpha(Commons.Color.popups.text, 0.08)

          Row {
            anchors.fill: parent
            anchors.leftMargin: Style.space(8)
            anchors.rightMargin: Style.space(10)
            spacing: Style.space(8)

            Rectangle {
              anchors.verticalCenter: parent.verticalCenter
              width: Style.space(20)
              height: Style.space(20)
              radius: Style.space(6)
              color: isActive ? Commons.Color.accent : Util.alpha(Commons.Color.popups.text, 0.12)

              Text {
                anchors.centerIn: parent
                text: String(index + 1)
                color: isActive && Util.luminance(Commons.Color.accent) > 0.45 ? "#101010" : "#ffffff"
                font.family: Style.font.menuFamily
                font.pixelSize: Style.font.caption
                font.bold: true
              }
            }

            Text {
              anchors.verticalCenter: parent.verticalCenter
              width: parent.width - Style.space(28) - (hintTxt.visible ? hintTxt.width + Style.space(8) : 0)
              text: modelData.label
              textFormat: Text.PlainText
              color: Commons.Color.popups.text
              font.family: Style.font.menuFamily
              font.pixelSize: Style.font.bodySmall
              font.weight: Font.Medium
              elide: Text.ElideRight
              maximumLineCount: 1
            }

            Text {
              id: hintTxt
              visible: modelData.hint !== ""
              anchors.verticalCenter: parent.verticalCenter
              text: modelData.hint
              textFormat: Text.PlainText
              color: Commons.Color.muted
              font.family: Style.font.menuFamily
              font.pixelSize: Style.font.caption
            }
          }

          MouseArea {
            id: optMouse
            anchors.fill: parent
            hoverEnabled: true
            cursorShape: Qt.PointingHandCursor
            onEntered: card.selectedIndex = index
            onClicked: card.optionChosen(index, modelData.id, modelData.label)
          }
        }
      }
    }

    Item {
      width: parent.width
      height: Style.space(18)

      Text {
        anchors.left: parent.left
        anchors.verticalCenter: parent.verticalCenter
        text: card.selectHint
        color: Commons.Color.muted
        font.family: Style.font.menuFamily
        font.pixelSize: Style.font.caption
      }

      Text {
        anchors.right: parent.right
        anchors.verticalCenter: parent.verticalCenter
        text: card.cancelLabel + " [esc]"
        color: cancelTxtMouse.containsMouse ? Commons.Color.popups.text : Commons.Color.muted
        font.family: Style.font.menuFamily
        font.pixelSize: Style.font.caption

        MouseArea {
          id: cancelTxtMouse
          anchors.fill: parent
          hoverEnabled: true
          cursorShape: Qt.PointingHandCursor
          onClicked: card.cancelClicked()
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
        color: Commons.Color.accent
      }
    }
  }
}
