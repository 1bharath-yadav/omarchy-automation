import QtQuick
import qs.Commons
import qs.Commons as Commons

// Top-bezel-attached notch frame with OutCubic resize transitions and drag gesture.
Rectangle {
  id: shell

  property real targetWidth: Style.space(340)
  property real targetHeight: Style.space(64)
  property string tone: "neutral" // neutral | accent | warning | urgent
  property real contentAlpha: 1.0
  readonly property bool animating: widthAnim.running || heightAnim.running

  signal draggedDelta(real dx)

  readonly property color surfaceColor: Util.alpha(Commons.Color.popups.background, 0.96)
  readonly property color rimColor: {
    if (tone === "urgent") return Util.alpha(Commons.Color.urgent, 0.65)
    if (tone === "warning") return Util.alpha(Commons.Color.warning, 0.55)
    if (tone === "accent") return Util.alpha(Commons.Color.accent, 0.42)
    return Util.alpha(Commons.Color.popups.text, 0.14)
  }

  implicitWidth: targetWidth
  implicitHeight: targetHeight
  width: targetWidth
  height: targetHeight

  color: surfaceColor
  border.width: 1
  border.color: rimColor
  topLeftRadius: 0
  topRightRadius: 0
  bottomLeftRadius: Style.space(20)
  bottomRightRadius: Style.space(20)
  clip: true

  Behavior on width {
    NumberAnimation { id: widthAnim; duration: 190; easing.type: Easing.OutCubic }
  }
  Behavior on height {
    NumberAnimation { id: heightAnim; duration: 210; easing.type: Easing.OutCubic }
  }
  Behavior on border.color {
    ColorAnimation { duration: 140 }
  }

  // Swallow stray clicks inside notch surface & slide horizontally on drag.
  MouseArea {
    anchors.fill: parent
    property real startX: 0
    onPressed: function(mouse) { startX = mouse.x }
    onPositionChanged: function(mouse) {
      if (pressed && Math.abs(mouse.x - startX) > 1.5) {
        shell.draggedDelta(mouse.x - startX)
      }
    }
  }
}
