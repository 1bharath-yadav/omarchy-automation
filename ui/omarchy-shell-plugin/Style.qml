pragma Singleton
import QtQuick
import Quickshell.Io
import qs.Commons
import qs.Commons as Commons

// Maps all visual tokens directly to Omarchy's active theme (zero hardcoded palettes).
QtObject {
  readonly property color bg: Util.alpha(Commons.Color.popups.background, 0.90)
  // Follow the active Omarchy theme background directly (dark or light).
  readonly property color scrimBase: Commons.Color.popups.background
  readonly property color bgElevated: Util.alpha(Commons.Color.popups.text, 0.08)
  readonly property color bgElevatedHover: Util.alpha(Commons.Color.popups.text, 0.14)
  readonly property color text: Commons.Color.popups.text
  readonly property color textDim: Util.alpha(Commons.Color.popups.text, 0.72)
  readonly property color muted: Commons.Color.muted
  readonly property color rim: Util.alpha(Commons.Color.popups.text, 0.11)
  readonly property color accent: Commons.Color.accent
  property color _parsedAccentAlt: Commons.Color.warning
  readonly property color accentAlt: _parsedAccentAlt
  readonly property color warning: Commons.Color.warning
  readonly property color urgent: Commons.Color.urgent

  property FileView _themeColorsFile: FileView {
    path: Commons.Color.currentThemePath + "/colors.toml"
    watchChanges: true
    onFileChanged: reload()
    onLoaded: {
      var raw = String(text() || "")
      var lines = raw.split("\n")
      var named = Object.create(null)
      for (var i = 0; i < lines.length; i++) {
        var m = lines[i].match(/^\s*([A-Za-z0-9_-]+)\s*=\s*(?:"(#[0-9A-Fa-f]{6})"|'(#[0-9A-Fa-f]{6})'|(#[0-9A-Fa-f]{6}))/)
        if (m) named[m[1]] = m[2] || m[3] || m[4]
      }
      // Pick a distinct secondary theme accent (magenta -> bright_magenta -> green -> cyan -> warning).
      var pick = named.magenta || named.color5 || named.bright_magenta || named.green || named.cyan || named.color6 || ""
      _parsedAccentAlt = pick ? pick : Commons.Color.warning
    }
  }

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
