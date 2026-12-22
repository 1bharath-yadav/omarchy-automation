import QtQuick
import QtQuick.Effects
import ".." as OA

// Single-line text with a subtle glyph-masked sliding sheen when active (0 fps / 0 FBO when idle).
Item {
  id: root

  property bool active: false
  property string text: ""
  property color textColor: OA.Style.text
  property int pixelSize: OA.Style.pxSmall
  property int fontWeight: Font.Medium
  property int elideMode: Text.ElideRight

  readonly property real naturalWidth: measureText.implicitWidth
  readonly property bool truncated: baseText.truncated

  implicitWidth: measureText.implicitWidth
  implicitHeight: baseText.implicitHeight
  clip: true

  // Unconstrained hidden measurer so eliding on baseText never shrinks naturalWidth.
  Text {
    id: measureText
    visible: false
    text: root.text
    font.family: OA.Style.fontUi
    font.pixelSize: root.pixelSize
    font.weight: root.fontWeight
    maximumLineCount: 1
    wrapMode: Text.NoWrap
  }

  Text {
    id: baseText
    anchors.verticalCenter: parent.verticalCenter
    anchors.left: parent.left
    width: root.width > 0 ? root.width : implicitWidth
    text: root.text
    color: root.active ? Qt.alpha(root.textColor, 0.72) : root.textColor
    font.family: OA.Style.fontUi
    font.pixelSize: root.pixelSize
    font.weight: root.fontWeight
    maximumLineCount: 1
    wrapMode: Text.NoWrap
    elide: root.elideMode
    layer.enabled: root.active
  }

  Item {
    id: sheenSource
    anchors.fill: baseText
    visible: false

    Rectangle {
      id: sheenBand
      height: parent.height * 2
      width: Math.max(48, parent.width * 0.34)
      anchors.verticalCenter: parent.verticalCenter
      rotation: 18
      x: -width
      gradient: Gradient {
        orientation: Gradient.Horizontal
        GradientStop { position: 0.0; color: "transparent" }
        GradientStop { position: 0.5; color: Qt.alpha(OA.Style.text, 0.92) }
        GradientStop { position: 1.0; color: "transparent" }
      }

      SequentialAnimation on x {
        running: root.active && baseText.width > 8
        loops: Animation.Infinite
        NumberAnimation {
          from: -sheenBand.width
          to: sheenSource.width + 24
          duration: 1600
          easing.type: Easing.InOutSine
        }
        PauseAnimation { duration: 450 }
      }
    }
  }

  MultiEffect {
    anchors.fill: baseText
    visible: root.active
    source: sheenSource
    maskEnabled: true
    maskSource: baseText
    maskThresholdMin: 0.45
    maskSpreadAtMin: 0.55
  }
}
