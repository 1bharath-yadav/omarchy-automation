import QtQuick
import ".." as OA

// Flexible search-and-select OmniPanel (modes: "sessions" | "select") styled strictly with Omarchy tokens.
Item {
  id: root

  required property var hud
  property bool active: false
  property int selectedIndex: 0
  property string filterText: ""
  property string _activePanelId: ""

  readonly property var panelData: hud.panel
  readonly property int panelW: {
    var req = (panelData && Number(panelData.width) > 0) ? Number(panelData.width) : OA.Style.omniPanelWidth
    return Math.min(Math.max(280, req), Math.max(280, (parent ? parent.width : 1920) - OA.Style.omniScreenMargin * 2))
  }
  readonly property var filteredItems: {
    var raw = (panelData && Array.isArray(panelData.items)) ? panelData.items : []
    var needle = String(filterText || "").trim().toLowerCase()
    if (needle.length === 0) return raw
    var out = []
    for (var i = 0; i < raw.length; i++) {
      var it = raw[i] || {}
      var hay = (String(it.title || "") + " " + String(it.subtitle || "") + " " + String(it.snippet || "") + " " + String(it.id || "")).toLowerCase()
      if (hay.indexOf(needle) !== -1) out.push(it)
    }
    return out
  }
  readonly property int rowCount: Math.max(1, filteredItems.length)
  readonly property int panelH: Math.min(OA.Style.omniPanelMaxHeight, 92 + rowCount * OA.Style.omniRowHeight)

  // Clamped placement anchored by semantic name ("pill"|"center"|"top-left"|"top-right"|"bottom-center"|"cursor") or explicit x/y.
  readonly property int safeX: {
    var sw = parent ? parent.width : 1920
    var m = OA.Style.omniScreenMargin
    var anchor = panelData ? String(panelData.anchor || "pill") : "pill"
    var rawX = (sw - panelW) / 2
    if (panelData && panelData.x !== null && panelData.x !== undefined && !isNaN(Number(panelData.x))) {
      rawX = Number(panelData.x)
    } else if (anchor === "top-left") {
      rawX = m
    } else if (anchor === "top-right") {
      rawX = sw - panelW - m
    }
    return Math.round(Math.max(m, Math.min(sw - panelW - m, rawX)))
  }

  readonly property int safeY: {
    var sh = parent ? parent.height : 1080
    var m = OA.Style.omniScreenMargin
    var pillFloor = OA.Style.topMargin + OA.Style.tesseractSize + OA.Style.hVoice + 20
    var anchor = panelData ? String(panelData.anchor || "pill") : "pill"
    var rawY = pillFloor
    if (panelData && panelData.y !== null && panelData.y !== undefined && !isNaN(Number(panelData.y))) {
      rawY = Number(panelData.y)
    } else if (anchor === "center") {
      rawY = (sh - panelH) / 2
    } else if (anchor === "bottom-center") {
      rawY = sh - panelH - m
    } else if (anchor === "top-left" || anchor === "top-right") {
      rawY = OA.Style.topMargin + 8
    }
    var clamped = Math.max(OA.Style.topMargin + 8, Math.min(sh - panelH - m, rawY))
    // Avoid covering the top-center tesseract/pill when placed horizontally across the center lane.
    var sw = parent ? parent.width : 1920
    var centerLeft = (sw - OA.Style.windowWidth) / 2
    var centerRight = centerLeft + OA.Style.windowWidth
    var overlapsCenter = (safeX < centerRight && (safeX + panelW) > centerLeft)
    if (overlapsCenter && clamped < pillFloor) clamped = Math.min(sh - panelH - m, pillFloor)
    return Math.round(clamped)
  }

  x: safeX
  y: safeY
  width: panelW
  height: panelH

  onPanelDataChanged: {
    if (!panelData) {
      _activePanelId = ""
      selectedIndex = 0
      return
    }
    var pid = String(panelData.id || "")
    if (pid !== _activePanelId) {
      _activePanelId = pid
      filterText = String(panelData.query || "")
      searchInput.text = filterText
      selectedIndex = 0
    }
  }

  onActiveChanged: {
    if (active) {
      selectedIndex = Math.min(selectedIndex, Math.max(0, filteredItems.length - 1))
      Qt.callLater(function() { if (root.active) searchInput.forceActiveFocus() })
    } else {
      searchInput.focus = false
    }
  }

  function commitSelection(idx) {
    if (idx < 0 || idx >= filteredItems.length) return
    var it = filteredItems[idx]
    searchInput.focus = false
    hud.replyPanel("selected", String(it.id || ""), filterText)
  }

  function cancelPanel() {
    searchInput.focus = false
    hud.replyPanel("cancelled", "", filterText)
  }

  Rectangle {
    anchors.fill: parent
    radius: OA.Style.rDrawer
    color: OA.Style.bg
    border.width: 0

    Column {
      anchors.fill: parent
      anchors.margins: OA.Style.omniPanelPad
      spacing: 8

      Row {
        width: parent.width
        spacing: 8

        Text {
          text: root.panelData ? String(root.panelData.title || "Panel") : "Panel"
          color: OA.Style.text
          font.family: OA.Style.fontUi
          font.pixelSize: OA.Style.pxSmall
          font.weight: Font.DemiBold
        }

        Text {
          text: root.filteredItems.length + ""
          color: OA.Style.muted
          font.family: OA.Style.fontUi
          font.pixelSize: OA.Style.pxCaption
          anchors.verticalCenter: parent.verticalCenter
        }
      }

      Rectangle {
        width: parent.width
        height: 32
        radius: 8
        color: OA.Style.bgElevated
        border.width: 0

        TextInput {
          id: searchInput
          anchors.fill: parent
          anchors.leftMargin: 10
          anchors.rightMargin: 10
          verticalAlignment: TextInput.AlignVCenter
          color: OA.Style.text
          selectionColor: OA.Style.accent
          selectedTextColor: OA.Style.inkOn(OA.Style.accent)
          font.family: OA.Style.fontUi
          font.pixelSize: OA.Style.pxSmall
          clip: true
          onTextChanged: {
            root.filterText = text
            root.selectedIndex = 0
          }
          Keys.onPressed: function(event) {
            if (event.key === Qt.Key_Escape) {
              root.cancelPanel()
              event.accepted = true
            } else if (event.key === Qt.Key_Down) {
              if (root.filteredItems.length > 0) root.selectedIndex = (root.selectedIndex + 1) % root.filteredItems.length
              event.accepted = true
            } else if (event.key === Qt.Key_Up) {
              if (root.filteredItems.length > 0) root.selectedIndex = (root.selectedIndex - 1 + root.filteredItems.length) % root.filteredItems.length
              event.accepted = true
            } else if (event.key === Qt.Key_Return || event.key === Qt.Key_Enter) {
              root.commitSelection(root.selectedIndex)
              event.accepted = true
            }
          }

          Text {
            anchors.verticalCenter: parent.verticalCenter
            text: root.panelData ? String(root.panelData.placeholder || "Search...") : "Search..."
            color: OA.Style.muted
            font: searchInput.font
            visible: searchInput.text.length === 0
          }
        }
      }

      ListView {
        id: list
        width: parent.width
        height: Math.max(OA.Style.omniRowHeight, parent.height - 76)
        clip: true
        model: root.filteredItems
        currentIndex: root.selectedIndex
        spacing: 2

        delegate: Rectangle {
          required property int index
          required property var modelData
          width: list.width
          height: OA.Style.omniRowHeight
          radius: 8
          color: index === root.selectedIndex ? OA.Style.bgElevatedHover : (rowArea.containsMouse ? OA.Style.bgElevated : "transparent")
          border.width: 0

          Column {
            anchors.fill: parent
            anchors.leftMargin: 10
            anchors.rightMargin: 10
            anchors.topMargin: 6
            anchors.bottomMargin: 6
            spacing: 2

            Row {
              width: parent.width
              spacing: 8

              Text {
                width: Math.max(80, parent.width - subLabel.implicitWidth - 8)
                text: String(modelData.title || modelData.id || "")
                color: index === root.selectedIndex ? OA.Style.accent : OA.Style.text
                font.family: OA.Style.fontUi
                font.pixelSize: OA.Style.pxSmall
                font.weight: index === root.selectedIndex ? Font.DemiBold : Font.Normal
                elide: Text.ElideRight
              }

              Text {
                id: subLabel
                text: String(modelData.subtitle || "")
                color: OA.Style.muted
                font.family: OA.Style.fontUi
                font.pixelSize: OA.Style.pxCaption
              }
            }

            Text {
              width: parent.width
              text: String(modelData.snippet || "")
              color: OA.Style.textDim
              font.family: OA.Style.fontUi
              font.pixelSize: OA.Style.pxCaption
              elide: Text.ElideRight
              visible: text.length > 0
            }
          }

          MouseArea {
            id: rowArea
            anchors.fill: parent
            hoverEnabled: true
            cursorShape: Qt.PointingHandCursor
            onEntered: root.selectedIndex = index
            onClicked: root.commitSelection(index)
          }
        }

        Text {
          anchors.centerIn: parent
          visible: root.filteredItems.length === 0
          text: "No matching items"
          color: OA.Style.muted
          font.family: OA.Style.fontUi
          font.pixelSize: OA.Style.pxSmall
        }
      }
    }
  }
}
