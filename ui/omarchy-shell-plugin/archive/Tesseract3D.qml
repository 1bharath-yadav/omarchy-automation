import QtQuick
import QtQuick3D
import ".." as OA

// Pure QtQuick3D 4D hypercube (tesseract) with transparent background, metallic/glass PBR finish,
// and Omarchy-style crisp monospace ASCII/braille micro-glyph motion underneath.
Item {
  id: root

  required property var hud

  readonly property string visualState: {
    if (hud.session === "ERROR" || hud.phase === "error") return "error"
    if (hud.session === "GUARDRAIL" || hud.session === "P1" || hud.session === "YIELDED") return "paused"
    if (hud.phase === "speaking" || hud.voice === "SPEAKING") return "speaking"
    if (hud.phase === "tool_running") return "acting"
    if (hud.phase === "transcribing" || hud.phase === "thinking" || hud.voice === "PROCESSING" || hud.voice === "THINKING" || hud.voice === "TRANSCRIBING") return "thinking"
    if (hud.phase === "recording" || hud.voice === "RECORDING") return "listening"
    if (hud.phase === "listening" || hud.voice === "LISTENING") return "listening"
    if (hud.session === "WAKING") return "waking"
    if (hud.session === "ACTING") return "acting"
    return "standby"
  }

  readonly property bool micSpeaking: (hud.phase === "recording" || hud.voice === "RECORDING") || (visualState === "listening" && root.smoothRms >= 0.06)

  readonly property color stateColor: {
    switch (visualState) {
      case "error": return OA.Style.urgent
      case "paused": return OA.Style.warning
      case "listening": return root.micSpeaking ? OA.Style.accentAlt : OA.Style.accent
      case "speaking":
      case "thinking":
      case "acting":
      case "waking": return hud.ducked ? OA.Style.warning : OA.Style.accent
      default: return OA.Style.accent
    }
  }

  readonly property bool micSpeakingLegacy: false

  readonly property int fpsCap: {
    switch (visualState) {
      case "thinking": return 30
      case "speaking": return 30
      case "listening": return micSpeaking ? 24 : 12
      case "waking": return 24
      case "acting": return 20
      case "standby": return 12
      default: return 0
    }
  }

  property real smoothRms: 0.0
  property real breathPhase: 0.0
  property int glyphFrame: 0
  property int glyphTick: 0

  readonly property var spinnerFrames: ["⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏"]
  readonly property var orbitFrames: ["◐", "◓", "◑", "◒"]
  readonly property var listenFrames: ["·  ·  ·", "· ○ ○ ·", "○ ◎ ◎ ○", "· ○ ○ ·"]
  readonly property var actingFrames: ["─▸   ", " ──▸ ", "  ──▸", " ──▸ "]
  readonly property var brailleBits: [0x01, 0x08, 0x02, 0x10, 0x04, 0x20, 0x40, 0x80]

  // Flowing 9-char Braille sine-wave ribbon for speaking (pure JS loop; Qt V4-safe).
  function buildSpeakWave() {
    var cols = 9
    var amp = 0.45 + Math.min(1.0, Math.max(0.15, root.smoothRms)) * 1.15
    var out = ""
    for (var c = 0; c < cols; c++) {
      var mask = 0
      var env = Math.sin((c + 0.5) / cols * Math.PI) // taper ends smoothly
      for (var sx = 0; sx < 2; sx++) {
        var x = c * 2 + sx
        var yFloat = 1.5 - Math.sin(x * 0.55 - root.breathPhase * 2.4) * amp * env
        var y = Math.max(0, Math.min(3, Math.round(yFloat)))
        mask |= brailleBits[(y << 1) | sx]
        if (Math.abs(yFloat - 1.5) > 0.65) {
          var yFill = y < 2 ? Math.min(3, y + 1) : Math.max(0, y - 1)
          mask |= brailleBits[(yFill << 1) | sx]
        }
      }
      out += String.fromCharCode(0x2800 | mask)
    }
    return out
  }

  readonly property string microGlyph: {
    switch (visualState) {
      case "standby": return ""
      case "waking": return spinnerFrames[glyphFrame % spinnerFrames.length]
      case "listening": return root.micSpeaking ? listenFrames[glyphFrame % listenFrames.length] : "·  ·  ·"
      case "thinking": return orbitFrames[glyphFrame % orbitFrames.length]
      case "acting": return actingFrames[glyphFrame % actingFrames.length]
      case "paused": return "⏸"
      case "error": return "×"
      case "speaking": return root.buildSpeakWave()
      default: return ""
    }
  }

  // Color of the center neon glow: Omarchy theme state color, lifted for strong contrast against dark scrim.
  readonly property color glowTint: {
    if (visualState === "error") return OA.Style.urgent
    if (visualState === "paused") return OA.Style.warning
    return Qt.lighter(root.stateColor, 1.32)
  }

  readonly property int backdropSize: OA.Style.tesseractSize + OA.Style.tesseractGlowPad * 2
  implicitWidth: backdropSize
  implicitHeight: OA.Style.tesseractSize + 8

  // Borderless dark inverse-vignette scrim + center neon glow centered directly behind the hypercube.
  TesseractBackdrop {
    id: backdrop
    width: root.backdropSize
    height: Math.min(root.backdropSize, OA.Style.tesseractSize + 18)
    anchors.centerIn: view3d
    glowTint: root.glowTint
    visualState: root.visualState
    smoothRms: root.smoothRms
    active: root.hud.tesseractVisible
    coreDiameter: OA.Style.tesseractSize
  }

  View3D {
    id: view3d
    anchors.top: parent.top
    anchors.topMargin: -10
    anchors.horizontalCenter: parent.horizontalCenter
    width: OA.Style.tesseractSize
    height: OA.Style.tesseractSize
    renderMode: View3D.Offscreen
    // Match physical pixels on eDP-1 (1.25x scale) so FBO stays crisp and compact.
    explicitTextureWidth: Math.round(OA.Style.tesseractSize * 1.25)
    explicitTextureHeight: Math.round(OA.Style.tesseractSize * 1.25)

    environment: SceneEnvironment {
      backgroundMode: SceneEnvironment.Transparent
      antialiasingMode: SceneEnvironment.MSAA
      antialiasingQuality: SceneEnvironment.Medium
      aoEnabled: false
      tonemapMode: SceneEnvironment.TonemapModeNone
    }

    PerspectiveCamera {
      position: Qt.vector3d(0, 0, 265)
      clipNear: 10
      clipFar: 600
    }

    // Bright studio 3-light rig (zero shadow maps, zero HDRI cubemap RAM).
    // Low metalness + strong clearcoat + controlled emissive keeps struts luminous without IBL.
    DirectionalLight {
      eulerRotation: Qt.vector3d(-25, 28, 0)
      brightness: 2.6
      ambientColor: Qt.rgba(0.62, 0.66, 0.72, 1.0)
      color: "#ffffff"
      castsShadow: false
    }
    DirectionalLight {
      eulerRotation: Qt.vector3d(28, -140, 0)
      brightness: 1.85
      ambientColor: Qt.rgba(0.28, 0.30, 0.36, 1.0)
      color: root.stateColor
      castsShadow: false
    }
    DirectionalLight {
      eulerRotation: Qt.vector3d(58, -12, 0)
      brightness: 1.25
      color: "#e6eeff"
      castsShadow: false
    }

    PrincipledMaterial {
      id: outerStrutMat
      property color tint: root.stateColor
      baseColor: Qt.lighter(tint, root.visualState === "standby" ? 1.42 : 1.52)
      metalness: 0.12
      roughness: 0.14
      specularAmount: 1.0
      clearcoatAmount: 1.0
      clearcoatRoughnessAmount: 0.05
      emissiveFactor: {
        var e = root.visualState === "standby" ? 0.62 : (root.visualState === "speaking" ? 0.86 + root.smoothRms * 0.40 : 0.74)
        return Qt.vector3d(tint.r * e, tint.g * e, tint.b * e)
      }
      alphaMode: PrincipledMaterial.Opaque
      Behavior on tint { ColorAnimation { duration: 180 } }
    }

    PrincipledMaterial {
      id: innerStrutMat
      property color tint: root.stateColor
      baseColor: Qt.lighter(tint, 1.18)
      metalness: 0.16
      roughness: 0.20
      specularAmount: 0.92
      clearcoatAmount: 0.90
      clearcoatRoughnessAmount: 0.08
      emissiveFactor: {
        var e = root.visualState === "standby" ? 0.42 : 0.56
        return Qt.vector3d(tint.r * e, tint.g * e, tint.b * e)
      }
      alphaMode: PrincipledMaterial.Opaque
      Behavior on tint { ColorAnimation { duration: 180 } }
    }

    PrincipledMaterial {
      id: nodeMat
      property color tint: root.stateColor
      baseColor: Qt.lighter(tint, 1.55)
      metalness: 0.20
      roughness: 0.08
      specularAmount: 1.0
      clearcoatAmount: 1.0
      clearcoatRoughnessAmount: 0.03
      emissiveFactor: {
        var e = root.visualState === "standby" ? 0.60 : (root.visualState === "speaking" ? 0.95 + root.smoothRms * 0.45 : 0.82)
        return Qt.vector3d(tint.r * e, tint.g * e, tint.b * e)
      }
      alphaMode: PrincipledMaterial.Opaque
      Behavior on tint { ColorAnimation { duration: 180 } }
    }

    PrincipledMaterial {
      id: coreMat
      property color tint: root.stateColor
      baseColor: Qt.lighter(tint, 1.45)
      metalness: 0.35
      roughness: 0.10
      specularAmount: 1.0
      clearcoatAmount: 1.0
      clearcoatRoughnessAmount: 0.03
      emissiveFactor: {
        var e = root.visualState === "standby" ? 0.46 : (root.visualState === "speaking" ? 0.88 + root.smoothRms * 0.60 : 0.68)
        return Qt.vector3d(tint.r * e, tint.g * e, tint.b * e)
      }
      alphaMode: PrincipledMaterial.Opaque
      Behavior on tint { ColorAnimation { duration: 180 } }
    }

    Node {
      id: rig

      property real angleXW: 0.48
      property real angleYW: 0.30
      property real angleXZ: 0.62
      property real wDist: 2.55
      property real scale3D: 94.0

      readonly property var baseVerts: {
        var v = []
        for (var i = 0; i < 16; i++) {
          v.push([(i & 1) ? 1 : -1, (i & 2) ? 1 : -1, (i & 4) ? 1 : -1, (i & 8) ? 1 : -1])
        }
        return v
      }

      readonly property var edges: {
        var e = []
        for (var i = 0; i < 16; i++) {
          for (var b = 0; b < 4; b++) {
            if (!(i & (1 << b))) e.push([i, i | (1 << b)])
          }
        }
        return e
      }

      property var projVerts: []
      property var projW: []

      function updateProjection() {
        var cXW = Math.cos(angleXW), sXW = Math.sin(angleXW)
        var cYW = Math.cos(angleYW), sYW = Math.sin(angleYW)
        var cXZ = Math.cos(angleXZ), sXZ = Math.sin(angleXZ)
        var pulse = 1.0
        if (root.visualState === "speaking") pulse = 1.0 + root.smoothRms * 0.14
        else if (root.visualState === "listening") pulse = root.micSpeaking ? (1.0 + root.smoothRms * 0.14) : 1.0
        else if (root.visualState === "acting") pulse = 1.0 + 0.025 * Math.sin(root.breathPhase)

        var outV = new Array(16)
        var outW = new Array(16)
        for (var i = 0; i < 16; i++) {
          var bv = baseVerts[i]
          var x = bv[0], y = bv[1], z = bv[2], w = bv[3]

          // XW 4D inside-out rotation
          var nx = x * cXW - w * sXW
          var nw = x * sXW + w * cXW
          x = nx; w = nw

          // YW 4D tilt
          var ny = y * cYW - w * sYW
          nw = y * sYW + w * cYW
          y = ny; w = nw

          // XZ 3D yaw
          nx = x * cXZ - z * sXZ
          var nz = x * sXZ + z * cXZ
          x = nx; z = nz

          // Gentle fixed X pitch so top/bottom faces show clearly
          var cP = 0.94, sP = 0.34
          ny = y * cP - z * sP
          nz = y * sP + z * cP
          y = ny; z = nz

          var f = (scale3D * pulse) / (wDist - w)
          outV[i] = Qt.vector3d(x * f, y * f, z * f)
          outW[i] = w
        }
        projVerts = outV
        projW = outW
      }

      function quatFromUp(dir) {
        var len = dir.length()
        if (len < 0.0001) return Qt.quaternion(1, 0, 0, 0)
        var nx = dir.x / len, ny = dir.y / len, nz = dir.z / len
        if (ny < -0.9999) return Qt.quaternion(0, 1, 0, 0)
        var w = 1.0 + ny
        var qLen = Math.hypot(w, nz, 0, -nx)
        return Qt.quaternion(w / qLen, nz / qLen, 0, -nx / qLen)
      }

      Component.onCompleted: updateProjection()

      // Subtle glossy octahedron-like inner core that reacts to speech/state.
      Model {
        id: coreCube
        source: "#Cube"
        materials: [coreMat]
        castsShadows: false
        receivesShadows: false
        eulerRotation: Qt.vector3d(
          rig.angleYW * 57.2958 + 35.0,
          rig.angleXZ * 57.2958 + 45.0,
          rig.angleXW * 57.2958
        )
        scale: {
          var s = root.visualState === "speaking" ? (0.20 + root.smoothRms * 0.11)
                : (root.visualState === "thinking" ? 0.22 : (root.visualState === "standby" ? 0.16 : 0.18))
          return Qt.vector3d(s, s, s)
        }
      }

      // 32 cylindrical hypercube edges with specular highlights.
      Repeater3D {
        model: rig.edges.length
        Model {
          source: "#Cylinder"
          castsShadows: false
          receivesShadows: false
          readonly property int idxA: rig.edges[index][0]
          readonly property int idxB: rig.edges[index][1]
          readonly property vector3d pA: rig.projVerts[idxA] || Qt.vector3d(0, 0, 0)
          readonly property vector3d pB: rig.projVerts[idxB] || Qt.vector3d(0, 0, 0)
          readonly property vector3d diff: pB.minus(pA)
          readonly property real wAvg: ((rig.projW[idxA] || 0) + (rig.projW[idxB] || 0)) * 0.5
          readonly property real thick: wAvg >= 0 ? 0.062 : 0.038
          materials: [wAvg >= 0 ? outerStrutMat : innerStrutMat]
          position: pA.plus(pB).times(0.5)
          rotation: rig.quatFromUp(diff)
          scale: Qt.vector3d(thick, Math.max(0.001, diff.length() / 100.0), thick)
        }
      }

      // 16 glossy vertex spheres.
      Repeater3D {
        model: 16
        Model {
          source: "#Sphere"
          materials: [nodeMat]
          castsShadows: false
          receivesShadows: false
          readonly property real wVal: rig.projW[index] || 0
          readonly property real r: wVal >= 0 ? 0.100 : 0.068
          position: rig.projVerts[index] || Qt.vector3d(0, 0, 0)
          scale: Qt.vector3d(r, r, r)
        }
      }
    }
  }

  // Borderless, crisp Omarchy-style monospace ASCII/braille micro-glyph state indicator.
  Text {
    id: glyphLabel
    visible: root.microGlyph.length > 0
    anchors.top: view3d.bottom
    anchors.topMargin: -10
    anchors.horizontalCenter: parent.horizontalCenter
    text: root.microGlyph
    color: Qt.lighter(root.stateColor, 1.25)
    font.family: "JetBrainsMono Nerd Font"
    font.pixelSize: 12
    font.kerning: false
    font.preferShaping: false
    renderType: Text.QtRendering
    textFormat: Text.PlainText
    wrapMode: Text.NoWrap
    Behavior on color { ColorAnimation { duration: 150 } }
  }

  Timer {
    interval: root.fpsCap > 0 ? Math.max(16, Math.round(1000 / root.fpsCap)) : 1000
    repeat: true
    running: root.hud.tesseractVisible && root.fpsCap > 0
    onTriggered: {
      var dt = interval / 1000.0
      var targetRms = root.hud.rmsLevel
      root.smoothRms = targetRms > root.smoothRms
        ? targetRms * 0.6 + root.smoothRms * 0.4
        : root.smoothRms * 0.84

      root.glyphTick += 1
      if (root.glyphTick % 2 === 0) root.glyphFrame += 1

      switch (root.visualState) {
        case "standby":
          rig.angleXW += 0.22 * dt
          rig.angleXZ += 0.16 * dt
          rig.angleYW += 0.08 * dt
          break
        case "waking":
          rig.angleXW += 1.05 * dt
          rig.angleXZ += 0.55 * dt
          rig.angleYW += 0.35 * dt
          break
        case "listening":
          if (root.micSpeaking) {
            rig.angleXW += 0.42 * dt
            rig.angleXZ += 0.56 * dt
            rig.angleYW += 0.20 * dt
            root.breathPhase += 3.2 * dt
          } else {
            rig.angleXW += 0.18 * dt
            rig.angleXZ += 0.12 * dt
            rig.angleYW += 0.06 * dt
          }
          break
        case "thinking":
          rig.angleXW += 1.45 * dt
          rig.angleXZ += 0.65 * dt
          rig.angleYW += 0.72 * dt
          break
        case "acting":
          rig.angleXW += 0.62 * dt
          rig.angleXZ += 0.78 * dt
          rig.angleYW += 0.22 * dt
          root.breathPhase += 2.6 * dt
          break
        case "speaking":
          rig.angleXW += 0.45 * dt
          rig.angleXZ += 0.85 * dt
          rig.angleYW += 0.24 * dt
          root.breathPhase += 4.5 * dt
          break
      }
      rig.updateProjection()
    }
  }
}
