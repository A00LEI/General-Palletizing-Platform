import QtQuick
import QtQuick3D

CustomMaterial {
    // One GPU batch per detail type; selection updates only a uniform.
    property int focusedSku: -1
    property bool textured: false
    property TextureInput paperMap: TextureInput { enabled: false }
    property real surfaceRoughness: 1.0
    property real surfaceSpecular: 0.0
    vertexShader: "shaders/focus.vert"
    fragmentShader: shadingMode === CustomMaterial.Unshaded
                    ? "shaders/focus_unlit.frag" : "shaders/focus.frag"
}
