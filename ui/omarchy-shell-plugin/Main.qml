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
    // Always Overlay so Hyprland never reconfigures zwlr_layer_surface_v1 mid-utterance.
    WlrLayershell.layer: WlrLayer.Overlay
    WlrLayershell.keyboardFocus: hud.isGuardrail ? WlrKeyboardFocus.Exclusive : (hud.isP1 ? WlrKeyboardFocus.OnDemand : WlrKeyboardFocus.None)
    WlrLayershell.exclusionMode: ExclusionMode.Ignore
    WlrLayershell.namespace: "oa-handover-pill"
    anchors.top: true
    margins.top: OA.Style.topMargin
    color: "transparent"
    implicitWidth: OA.Style.windowWidth
    implicitHeight: OA.Style.windowHeight
    // Static Region: tesseract is always clickthrough; only active gates receive pointer input.
    // Off-screen 1x1 rect avoids empty/null Region full-screen input grabs on Hyprland + Qt 6.12.
    readonly property bool pillInteractive: hud.tesseractVisible && (hud.isGuardrail || hud.isP1)
    mask: Region {
      x: win.pillInteractive ? Math.round((win.width - hud.targetPillWidth) / 2) : -10
      y: win.pillInteractive ? Math.round(pill.y) : -10
      width: win.pillInteractive ? Math.round(hud.targetPillWidth) : 1
      height: win.pillInteractive ? Math.round(pill.height) : 1
    }

    Item {
      anchors.fill: parent
      opacity: (!hud.tesseractVisible || hud.captureMasked) ? 0.0 : 1.0
      Behavior on opacity { NumberAnimation { duration: hud.tesseractVisible ? 90 : 220; easing.type: Easing.OutCubic } }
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

      SwarmGraph {
        id: swarmGraph
        hud: hud
        anchors.top: parent.top
        anchors.left: parent.left
        anchors.right: parent.right
      }

      ChakraCore {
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

  // Dedicated PanelWindow for OmniPanel (no View3D, so toggling visible avoids Qt 6.12.1 SIGABRT).
  PanelWindow {
    id: omniWin
    readonly property bool omniActive: !hud.hudHidden && hud.panelOpen && !hud.isGuardrail && !hud.isP1
    visible: omniActive
    screen: win.screen
    WlrLayershell.layer: WlrLayer.Overlay
    WlrLayershell.keyboardFocus: omniActive ? WlrKeyboardFocus.OnDemand : WlrKeyboardFocus.None
    WlrLayershell.exclusionMode: ExclusionMode.Ignore
    WlrLayershell.namespace: "oa-omni-panel"
    anchors { top: true; bottom: true; left: true; right: true }
    color: "transparent"
    mask: Region {
      x: omniWin.omniActive ? omniPanel.x : -10
      y: omniWin.omniActive ? omniPanel.y : -10
      width: omniWin.omniActive ? omniPanel.width : 1
      height: omniWin.omniActive ? omniPanel.height : 1
    }

    OmniPanel {
      id: omniPanel
      hud: hud
      active: omniWin.omniActive
    }
  }
}
