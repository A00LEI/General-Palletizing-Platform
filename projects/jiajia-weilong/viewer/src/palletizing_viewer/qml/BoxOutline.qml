import QtQuick
import QtQuick3D

Node {
    id: outline
    property real boxLength: 100
    property real boxHeight: 100
    property real boxWidth: 100
    property real thickness: 2.2
    property color lineColor: "#1677FF"
    // Twelve geometric edges. Dimensions follow real scene data, not a raster overlay.
    property var bars: {
        var values = []
        for (var a = -1; a <= 1; a += 2) {
            for (var b = -1; b <= 1; b += 2) {
                values.push([0, a * boxHeight / 2, b * boxWidth / 2, boxLength, thickness, thickness])
                values.push([a * boxLength / 2, 0, b * boxWidth / 2, thickness, boxHeight, thickness])
                values.push([a * boxLength / 2, b * boxHeight / 2, 0, thickness, thickness, boxWidth])
            }
        }
        return values
    }
    Repeater3D {
        model: outline.bars
        delegate: Model {
            required property var modelData
            source: "#Cube"
            position: Qt.vector3d(modelData[0], modelData[1], modelData[2])
            scale: Qt.vector3d(modelData[3] / 100, modelData[4] / 100, modelData[5] / 100)
            castsShadows: false
            receivesShadows: false
            pickable: false
            materials: PrincipledMaterial {
                baseColor: outline.lineColor
                lighting: PrincipledMaterial.NoLighting
            }
        }
    }
}
