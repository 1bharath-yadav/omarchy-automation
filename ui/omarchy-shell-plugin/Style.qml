pragma Singleton
import QtQuick
import qs.Commons
import qs.Commons as Commons

// Maps all visual tokens directly to Omarchy's active theme (zero hardcoded palettes).
QtObject {
  readonly property color bg: Util.alpha(Commons.Color.popups.background, 0.90)
  // Always keep the tesseract radial inverse-vignette dark, even if a light theme is active.
  readonly property color scrimBase: Util.luminance(Commons.Color.popups.background) < 0.35
    ? Qt.darker(Commons.Color.popups.background, 2.0)
    : "#06080c"
  readonly property color bgElevated: Util.alpha(Commons.Color.popups.text, 0.08)
  readonly property color bgElevatedHover: Util.alpha(Commons.Color.popups.text, 0.14)
  readonly property color text: Commons.Color.popups.text
  readonly property color textDim: Util.alpha(Commons.Color.popups.text, 0.72)
  readonly property color muted: Commons.Color.muted
  readonly property color rim: Util.alpha(Commons.Color.popups.text, 0.11)
  readonly property color accent: Commons.Color.accent
  readonly property color warning: Commons.Color.warning
  readonly property color urgent: Commons.Color.urgent

  readonly property string fontUi: Commons.Style.font.menuFamily
  readonly property int pxSmall: Math.max(13, Commons.Style.font.bodySmall + 1)
  readonly property int pxCaption: Math.max(11, Commons.Style.font.caption)

  readonly property int maxPillWidth: 740
  readonly property int windowWidth: 764
  readonly property int widthStep: 24
  readonly property int tesseractSize: 108
  readonly property int tesseractGlowPad: 28
  readonly property int hCompact: 36
  readonly property int hVoice: 38
  readonly property int hGuard: 42
  readonly property int topMargin: Math.max(30, Commons.Style.bar.sizeHorizontal)
  readonly property int tesseractGap: 4
  readonly property int windowHeight: 200
  readonly property int rRect: 11
  readonly property int rDrawer: 11

  function inkOn(c) {
    return Util.luminance(c) > 0.45 ? "#101010" : "#ffffff"
  }

  function rimFor(_session, _voice, _destructive) {
    return bg
  }
}
