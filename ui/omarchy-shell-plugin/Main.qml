import QtQuick
import Quickshell
import Quickshell.Hyprland
import Quickshell.Wayland
import "." as OA
import "components"

// Single top-center PanelWindow hosting archer.oa-hud (fixed maxWidth, live Region mask).
Item {
  id: root

  property var shell: null
  property var manifest: null
  property var pinnedScreen: null

  HudState { id: hud }

  readonly property var focusedShellScreen: {
    var mon = Hyprland.focusedMonitor
    if (!mon) return null
    var screens = Quickshell.screens
    for (var i = 0; i < screens.length; i++) {
      if (screens[i].name === mon.name) return screens[i]
    }
    return null
  }

  Connections {
    target: hud
    function onSessionChanged() {
      if (hud.session === "ACTING") root.pinnedScreen = root.focusedShellScreen
      else if (hud.session === "STANDBY" || hud.session === "OFF") root.pinnedScreen = null
    }
  }

  // Keep PanelWindow & View3D permanently mounted to avoid Qt 6.12.1 QQuick3DViewport::reindex() SIGABRT.
  // When session is OFF, opacity=0, Timer stops (0 fps), and Region mask is empty.
  PanelWindow {
    id: win
    visible: true
    screen: (hud.session === "ACTING" && root.pinnedScreen) ? root.pinnedScreen : (root.focusedShellScreen || (Quickshell.screens.length > 0 ? Quickshell.screens[0] : null))
    WlrLayershell.layer: hud.tesseractVisible && hud.onOverlay ? WlrLayer.Overlay : WlrLayer.Top
    WlrLayershell.keyboardFocus: hud.isGuardrail ? WlrKeyboardFocus.Exclusive : (hud.isP1 ? WlrKeyboardFocus.OnDemand : WlrKeyboardFocus.None)
    WlrLayershell.exclusionMode: ExclusionMode.Ignore
    WlrLayershell.namespace: "oa-handover-pill"
    anchors.top: true
    margins.top: OA.Style.topMargin
    color: "transparent"
    implicitWidth: OA.Style.windowWidth
    implicitHeight: OA.Style.windowHeight
    mask: Region {
      regions: [
        Region { item: hud.tesseractVisible ? tesseract : null },
        Region { item: (hud.tesseractVisible && hud.pillVisible) ? pill : null; intersection: Intersection.Combine }
      ]
    }

    Item {
      anchors.fill: parent
      opacity: (!hud.tesseractVisible || hud.captureMasked) ? 0.0 : 1.0
      Behavior on opacity { NumberAnimation { duration: 180; easing.type: Easing.OutCubic } }
      focus: hud.isGuardrail || hud.isP1
      Keys.priority: Keys.BeforeItem
      Keys.onPressed: function(event) {
        if (hud.isGuardrail) {
          if (event.key === Qt.Key_Escape || event.key === Qt.Key_N) {
            hud.replyGate("deny")
            event.accepted = true
          } else if (event.key === Qt.Key_Space && pill.approveLocked) {
            pill.revealCmd()
            event.accepted = true
          } else if (event.key === Qt.Key_Return || event.key === Qt.Key_Enter || event.key === Qt.Key_Y) {
            if (!pill.approveLocked) hud.replyGate("approve")
            event.accepted = true
          }
        } else if (hud.isP1) {
          if (event.key === Qt.Key_Escape) {
            hud.replyGate("deny")
            event.accepted = true
          } else if (event.key >= Qt.Key_1 && event.key <= Qt.Key_4 && hud.gate && Array.isArray(hud.gate.options)) {
            var idx = event.key - Qt.Key_1
            if (idx < hud.gate.options.length) hud.replyGate(String(hud.gate.options[idx].id || (idx + 1)))
            event.accepted = true
          }
        }
      }

      Tesseract3D {
        id: tesseract
        hud: hud
        visible: true
        anchors.top: parent.top
        anchors.horizontalCenter: parent.horizontalCenter
      }

      SinglePill {
        id: pill
        hud: hud
        visible: opacity > 0.01
        opacity: hud.pillVisible ? 1.0 : 0.0
        anchors.top: tesseract.bottom
        anchors.topMargin: hud.pillVisible ? OA.Style.tesseractGap : 2
        anchors.horizontalCenter: parent.horizontalCenter
        Behavior on opacity { NumberAnimation { duration: 160; easing.type: Easing.OutCubic } }
        Behavior on anchors.topMargin { NumberAnimation { duration: 160; easing.type: Easing.OutCubic } }
      }
    }
  }
}
