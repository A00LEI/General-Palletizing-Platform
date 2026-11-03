import QtQuick
import QtQuick3D
import QtQuick3D.Helpers

Rectangle {
    id: root
    color: "#F7F8FA"

    property url instanceSource: ""
    property url bandsSource: ""
    property int bandInstancesPerBox: 5
    property url tapeSource: ""
    property url edgesSource: ""
    property url skuOutlineSource: ""
    property string highlightedOrderId: ""
    property int highlightedSkuIndex: -1
    property int highlightedVisibleCount: 0
    // Do not wash out a pallet/replay step containing no visible target cartons.
    readonly property bool skuFocusActive: highlightedSkuIndex >= 0 && highlightedVisibleCount > 0
    readonly property color skuFocusColor: "#246BCE"
    // Approx. 2.6 logical pixels at the orbit focus plane; capped at extreme zoom.
    readonly property real outlineWidth: Math.max(1.6, Math.min(18,
        2.6 * 2 * cameraNode.z * Math.tan(cameraNode.fieldOfView * Math.PI / 360)
        / Math.max(1, viewport.height)))
    property var boxData: []
    property var orderLegend: []
    property real palletLength: 1300
    property real palletWidth: 1100
    property real palletHeight: 1500
    property real usedHeight: 0
    property int visibleCount: 0
    property int activeIndex: -1
    property bool showGripper: false
    property bool showLabels: true
    property bool showTransition: true
    property int selectedIndex: -1
    readonly property int rendererFps: viewport.renderStats.fps
    readonly property int rendererDrawCalls: viewport.renderStats.drawCallCount
    property var emptyBox: ({
        positionX: 0, positionY: -10000, positionZ: 0,
        scaleX: 0, scaleY: 0, scaleZ: 0,
        length: 0, width: 0, height: 0, sequence: 0, orderId: "",
        transitionPositionX: 0, transitionPositionY: -10000, transitionPositionZ: 0,
        transitionPoseX: 0, transitionPoseY: -10000, transitionPoseZ: 0,
        pathMidpointX: 0, pathMidpointY: -10000, pathMidpointZ: 0,
        pathLength: 0, pathRotationScalar: 1,
        pathRotationX: 0, pathRotationY: 0, pathRotationZ: 0,
        hasTransitionPath: false,
        gripperPositionX: 0, gripperPositionY: -10000, gripperPositionZ: 0,
        gripperScaleX: 0, gripperScaleY: 0, gripperScaleZ: 0,
        gripperBaselineLength: 0, gripperBaselineWidth: 0,
        envelopePositionX: 0, envelopePositionY: -10000, envelopePositionZ: 0,
        envelopeScaleX: 0, envelopeScaleZ: 0,
        contactHeight: 0, cupOffsetX: 0, cupOffsetZ: 0
    })
    readonly property var selectedBox: selectedIndex >= 0 && selectedIndex < boxData.length
                                       ? boxData[selectedIndex] : emptyBox
    readonly property bool hasCurrentBox: activeIndex >= 0 && activeIndex < boxData.length
    readonly property var currentBox: hasCurrentBox ? boxData[activeIndex] : emptyBox
    readonly property bool selectedBoxIsVisible: selectedIndex >= 0
                                                  && selectedIndex < visibleCount
                                                  && selectedIndex < boxData.length
    readonly property var sequenceLabelBox: selectedBoxIsVisible ? selectedBox : currentBox
    readonly property real sceneExtent: Math.max(palletLength, palletWidth, usedHeight + 260, 500)
    readonly property real axisLength: Math.min(280, Math.max(140,
                                            Math.min(palletLength, palletWidth) * 0.24))
    readonly property real originX: -palletLength / 2
    // Algorithm +Y points from the pallet front to back.  In Qt Quick 3D's
    // Y-up scene that direction is -Z, preserving the right-handed frame.
    readonly property real originZ: palletWidth / 2
    property var cupSigns: [
        { sx: -1, sz: -1 }, { sx: -1, sz: 1 },
        { sx: 1, sz: -1 }, { sx: 1, sz: 1 }
    ]
    property var frameBars: [
        { x: 0, y: 0, z: -palletWidth / 2, sx: palletLength / 100, sy: 0.035, sz: 0.035 },
        { x: 0, y: 0, z: palletWidth / 2, sx: palletLength / 100, sy: 0.035, sz: 0.035 },
        { x: -palletLength / 2, y: 0, z: 0, sx: 0.035, sy: 0.035, sz: palletWidth / 100 },
        { x: palletLength / 2, y: 0, z: 0, sx: 0.035, sy: 0.035, sz: palletWidth / 100 },
        { x: 0, y: palletHeight, z: -palletWidth / 2, sx: palletLength / 100, sy: 0.035, sz: 0.035 },
        { x: 0, y: palletHeight, z: palletWidth / 2, sx: palletLength / 100, sy: 0.035, sz: 0.035 },
        { x: -palletLength / 2, y: palletHeight, z: 0, sx: 0.035, sy: 0.035, sz: palletWidth / 100 },
        { x: palletLength / 2, y: palletHeight, z: 0, sx: 0.035, sy: 0.035, sz: palletWidth / 100 },
        { x: -palletLength / 2, y: palletHeight / 2, z: -palletWidth / 2, sx: 0.035, sy: palletHeight / 100, sz: 0.035 },
        { x: -palletLength / 2, y: palletHeight / 2, z: palletWidth / 2, sx: 0.035, sy: palletHeight / 100, sz: 0.035 },
        { x: palletLength / 2, y: palletHeight / 2, z: -palletWidth / 2, sx: 0.035, sy: palletHeight / 100, sz: 0.035 },
        { x: palletLength / 2, y: palletHeight / 2, z: palletWidth / 2, sx: 0.035, sy: palletHeight / 100, sz: 0.035 }
    ]
    property var axisRods: [
        { name: "axisX", x: originX + axisLength / 2, y: 6, z: originZ,
          rx: 0, rz: -90, color: "#DC2626" },
        { name: "axisY", x: originX, y: 6, z: originZ - axisLength / 2,
          rx: -90, rz: 0, color: "#16A34A" },
        { name: "axisZ", x: originX, y: axisLength / 2, z: originZ,
          rx: 0, rz: 0, color: "#2563EB" }
    ]
    property var axisTips: [
        { x: originX + axisLength, y: 6, z: originZ,
          rx: 0, rz: -90, color: "#DC2626" },
        { x: originX, y: 6, z: originZ - axisLength,
          rx: -90, rz: 0, color: "#16A34A" },
        { x: originX, y: axisLength, z: originZ,
          rx: 0, rz: 0, color: "#2563EB" }
    ]
    property var coordinateLabels: [
        { text: "O  (0, 0, 0)", x: originX - 18, y: 28, z: originZ + 18,
          color: "#111827" },
        { text: "X", x: originX + axisLength + 28, y: 18, z: originZ,
          color: "#DC2626" },
        { text: "Y", x: originX, y: 18, z: originZ - axisLength - 28,
          color: "#16A34A" },
        { text: "Z", x: originX, y: axisLength + 28, z: originZ,
          color: "#2563EB" }
    ]

    signal boxPicked(int instanceIndex)

    function resetCamera() {
        cameraOrigin.x = 0
        cameraOrigin.y = Math.max(usedHeight * 0.46, 140)
        cameraOrigin.z = 0
        cameraOrigin.eulerRotation = Qt.vector3d(-27, -36, 0)
        cameraNode.z = sceneExtent * 1.98 * Math.max(1, viewport.height / Math.max(1, viewport.width))
    }

    function projectPoint(x, y, z) {
        if (!viewport.camera)
            return Qt.vector3d(-10000, -10000, -1)
        var cameraDependency = cameraOrigin.eulerRotation.x
                             + cameraOrigin.eulerRotation.y
                             + cameraOrigin.x + cameraOrigin.y + cameraOrigin.z
                             + cameraNode.z + viewport.width + viewport.height
        var value = viewport.mapFrom3DScene(Qt.vector3d(x, y, z))
        return Qt.vector3d(value.x + cameraDependency * 0, value.y, value.z)
    }

    View3D {
        id: viewport
        objectName: "viewport"
        anchors.fill: parent
        camera: cameraNode
        environment: SceneEnvironment {
            backgroundMode: SceneEnvironment.Color
            clearColor: "#F7F8FA"
            antialiasingMode: SceneEnvironment.MSAA
            antialiasingQuality: SceneEnvironment.High
            aoEnabled: true
            aoStrength: 25
            aoDistance: 45
            aoSoftness: 50
        }

        Component.onCompleted: viewport.renderStats.extendedDataCollectionEnabled = true

        Node {
            id: cameraOrigin
            objectName: "cameraOrigin"
            PerspectiveCamera {
                id: cameraNode
                objectName: "cameraNode"
                clipNear: 10
                clipFar: 30000
                fieldOfView: 42
            }
        }

        DirectionalLight {
            eulerRotation.x: -48
            eulerRotation.y: -34
            brightness: 0.95
            castsShadow: true
            shadowMapQuality: Light.ShadowMapQualityHigh
            shadowFactor: 35
        }
        DirectionalLight {
            eulerRotation.x: 35
            eulerRotation.y: 145
            brightness: 0.6
            castsShadow: false
        }

        Texture {
            id: kraftTexture
            source: "textures/kraft.png"
            generateMipmaps: true
            minFilter: Texture.Linear
            mipFilter: Texture.Linear
        }

        Model {
            source: "#Cube"
            position: Qt.vector3d(0, -91, 0)
            scale: Qt.vector3d(220, 0.02, 220)
            castsShadows: false
            receivesShadows: true
            materials: PrincipledMaterial {
                baseColor: "#FFFFFF"
                emissiveFactor: Qt.vector3d(0.17, 0.17, 0.17)
                roughness: 1
                specularAmount: 0
            }
        }

        Model {
            source: "#Cube"
            position: Qt.vector3d(0, -12, 0)
            scale: Qt.vector3d(root.palletLength / 100, 0.24, root.palletWidth / 100)
            castsShadows: true
            receivesShadows: true
            materials: PrincipledMaterial {
                baseColor: "#D3BA94"
                roughness: 0.92
                metalness: 0.0
                specularAmount: 0.1
            }
        }

        Repeater3D {
            model: [-1, 0, 1]
            delegate: Model {
                required property real modelData
                source: "#Cube"
                position: Qt.vector3d(modelData * root.palletLength * 0.39, -56, 0)
                scale: Qt.vector3d(root.palletLength * 0.13 / 100, 0.64, root.palletWidth / 100)
                materials: PrincipledMaterial { baseColor: "#B99A72"; roughness: 0.96; specularAmount: 0.1 }
            }
        }

        Model {
            objectName: "userOriginMarker"
            source: "#Sphere"
            position: Qt.vector3d(root.originX, 8, root.originZ)
            scale: Qt.vector3d(0.16, 0.16, 0.16)
            castsShadows: false
            materials: PrincipledMaterial {
                baseColor: "#111827"
                roughness: 0.4
            }
        }

        Repeater3D {
            model: root.axisRods
            delegate: Model {
                required property var modelData
                objectName: modelData.name
                source: "#Cylinder"
                position: Qt.vector3d(modelData.x, modelData.y, modelData.z)
                eulerRotation: Qt.vector3d(modelData.rx, 0, modelData.rz)
                scale: Qt.vector3d(0.08, root.axisLength / 100, 0.08)
                castsShadows: false
                materials: PrincipledMaterial {
                    baseColor: modelData.color
                    roughness: 0.38
                    emissiveFactor: Qt.vector3d(0.08, 0.08, 0.08)
                }
            }
        }

        Repeater3D {
            model: root.axisTips
            delegate: Model {
                required property var modelData
                source: "#Cone"
                position: Qt.vector3d(modelData.x, modelData.y, modelData.z)
                eulerRotation: Qt.vector3d(modelData.rx, 0, modelData.rz)
                scale: Qt.vector3d(0.16, 0.24, 0.16)
                castsShadows: false
                materials: PrincipledMaterial {
                    baseColor: modelData.color
                    roughness: 0.35
                }
            }
        }

        Repeater3D {
            // Only the footprint: tall safety-cage lines obscured real carton gaps.
            model: root.frameBars.slice(0, 4)
            delegate: Model {
                required property var modelData
                source: "#Cube"
                position: Qt.vector3d(modelData.x, modelData.y, modelData.z)
                scale: Qt.vector3d(modelData.sx, modelData.sy, modelData.sz)
                castsShadows: false
                materials: PrincipledMaterial {
                    baseColor: "#64748B"
                    roughness: 0.5
                    opacity: 0.18
                    alphaMode: PrincipledMaterial.Blend
                }
            }
        }

        FileInstancing {
            id: cartonInstances
            objectName: "cartonInstances"
            source: root.instanceSource
            instanceCountOverride: Math.max(0, Math.min(root.visibleCount, root.boxData.length))
            hasTransparency: false
        }

        Model {
            id: cartonModel
            objectName: "cartonModel"
            source: "#Cube"
            instancing: cartonInstances
            pickable: true
            castsShadows: true
            receivesShadows: true
            PrincipledMaterial {
                id: normalCartonMaterial
                baseColor: "#FFFFFF"
                baseColorMap: kraftTexture
                roughness: 0.94
                metalness: 0.0
                specularAmount: 0.08
            }
            FocusMaterial {
                id: focusedCartonMaterial
                focusedSku: root.highlightedSkuIndex
                textured: true
                paperMap: TextureInput { texture: kraftTexture }
                surfaceRoughness: 0.94
                surfaceSpecular: 0.08
            }
            materials: root.skuFocusActive ? focusedCartonMaterial : normalCartonMaterial
        }

        FileInstancing {
            id: bandInstances
            objectName: "bandInstances"
            source: root.bandsSource
            instanceCountOverride: Math.min(root.visibleCount, root.boxData.length) * root.bandInstancesPerBox
        }
        FileInstancing {
            id: tapeInstances
            objectName: "tapeInstances"
            source: root.tapeSource
            instanceCountOverride: Math.min(root.visibleCount, root.boxData.length) * 3
        }
        FileInstancing {
            id: edgeInstances
            objectName: "edgeInstances"
            source: root.edgesSource
            instanceCountOverride: Math.min(root.visibleCount, root.boxData.length) * 12
        }
        Model {
            source: "#Cube"
            instancing: bandInstances
            castsShadows: false
            receivesShadows: false
            // Printed identification color stays legible on the shaded faces.
            // No lighting means no specular highlights or artificial glow.
            PrincipledMaterial {
                id: normalBandMaterial
                baseColor: "white"
                lighting: PrincipledMaterial.NoLighting
                roughness: 1
                specularAmount: 0
            }
            FocusMaterial {
                id: focusedBandMaterial
                focusedSku: root.highlightedSkuIndex
                shadingMode: CustomMaterial.Unshaded
            }
            materials: root.skuFocusActive ? focusedBandMaterial : normalBandMaterial
        }
        Model {
            source: "#Cube"
            instancing: tapeInstances
            castsShadows: false
            materials: PrincipledMaterial { baseColor: "white"; roughness: 0.8; specularAmount: 0.12 }
        }
        Model {
            source: "#Cube"
            instancing: edgeInstances
            castsShadows: false
            materials: PrincipledMaterial { baseColor: "white"; roughness: 1; specularAmount: 0 }
        }

        FileInstancing {
            id: skuOutlineInstances
            objectName: "skuOutlineInstances"
            source: root.skuOutlineSource
            instanceCountOverride: root.highlightedVisibleCount * 12
        }
        Model {
            objectName: "skuOutlineModel"
            visible: root.highlightedVisibleCount > 0
            source: "#Cube"
            instancing: skuOutlineInstances
            pickable: false
            castsShadows: false
            receivesShadows: false
            materials: CustomMaterial {
                shadingMode: CustomMaterial.Unshaded
                property real lineWidth: root.outlineWidth
                property color outlineColor: root.skuFocusColor
                vertexShader: "shaders/outline.vert"
                fragmentShader: "shaders/outline.frag"
            }
        }

        BoxOutline {
            id: selectionModel
            objectName: "selectionOutline"
            visible: root.selectedIndex >= 0 && root.selectedIndex < root.visibleCount
            position: Qt.vector3d(root.selectedBox.positionX,
                                  root.selectedBox.positionY,
                                  root.selectedBox.positionZ)
            boxLength: root.selectedBox.length
            boxHeight: root.selectedBox.height
            boxWidth: root.selectedBox.width
            lineColor: root.skuFocusColor
            thickness: root.outlineWidth * 1.15
        }

        Repeater3D {
            // White corner handles distinguish ONE inspected box from the SKU.
            // Normal depth testing still hides back/occluded corners.
            model: root.selectedBoxIsVisible ? 8 : 0
            delegate: Model {
                required property int index
                source: "#Cube"
                position: Qt.vector3d(
                    root.selectedBox.positionX + (index & 1 ? 1 : -1) * root.selectedBox.length / 2,
                    root.selectedBox.positionY + (index & 2 ? 1 : -1) * root.selectedBox.height / 2,
                    root.selectedBox.positionZ + (index & 4 ? 1 : -1) * root.selectedBox.width / 2)
                scale: Qt.vector3d(root.outlineWidth * 0.017, root.outlineWidth * 0.017, root.outlineWidth * 0.017)
                castsShadows: false
                receivesShadows: false
                pickable: false
                materials: PrincipledMaterial { baseColor: "#F8FBFF"; lighting: PrincipledMaterial.NoLighting }
            }
        }

        BoxOutline {
            objectName: "playbackOutline"
            visible: root.hasCurrentBox && root.activeIndex < root.visibleCount
                     && root.activeIndex !== root.selectedIndex
                     && !(root.skuFocusActive && root.currentBox.orderId === root.highlightedOrderId)
            position: Qt.vector3d(root.currentBox.positionX, root.currentBox.positionY, root.currentBox.positionZ)
            boxLength: root.currentBox.length
            boxHeight: root.currentBox.height
            boxWidth: root.currentBox.width
            lineColor: "#347562"
            thickness: 3.4
        }

        Model {
            id: activeTargetModel
            objectName: "activeTargetModel"
            visible: root.hasCurrentBox && root.activeIndex >= root.visibleCount
            source: "#Cube"
            position: Qt.vector3d(root.currentBox.positionX,
                                  root.currentBox.positionY,
                                  root.currentBox.positionZ)
            scale: Qt.vector3d(root.currentBox.scaleX * 1.012,
                               root.currentBox.scaleY * 1.012,
                               root.currentBox.scaleZ * 1.012)
            pickable: false
            castsShadows: false
            receivesShadows: false
            materials: PrincipledMaterial {
                baseColor: "#F59E0B"
                opacity: 0.24
                emissiveFactor: Qt.vector3d(0.32, 0.16, 0.02)
                roughness: 0.3
                alphaMode: PrincipledMaterial.Blend
            }
        }

        Model {
            id: transitionGhost
            objectName: "transitionGhost"
            visible: root.showTransition && root.hasCurrentBox
                     && root.currentBox.hasTransitionPath
            source: "#Cube"
            position: Qt.vector3d(root.currentBox.transitionPositionX,
                                  root.currentBox.transitionPositionY,
                                  root.currentBox.transitionPositionZ)
            scale: Qt.vector3d(root.currentBox.scaleX,
                               root.currentBox.scaleY,
                               root.currentBox.scaleZ)
            pickable: false
            castsShadows: false
            receivesShadows: false
            materials: PrincipledMaterial {
                baseColor: "#22D3EE"
                opacity: 0.18
                emissiveFactor: Qt.vector3d(0.04, 0.15, 0.18)
                roughness: 0.8
                alphaMode: PrincipledMaterial.Blend
            }
        }

        BoxOutline {
            visible: transitionGhost.visible
            position: transitionGhost.position
            boxLength: root.currentBox.length
            boxHeight: root.currentBox.height
            boxWidth: root.currentBox.width
            thickness: 1.5
            lineColor: "#5AB5C8"
        }

        Model {
            id: transitionPath
            objectName: "transitionPath"
            visible: root.showTransition && root.hasCurrentBox
                     && root.currentBox.hasTransitionPath
            source: "#Cylinder"
            position: Qt.vector3d(root.currentBox.pathMidpointX,
                                  root.currentBox.pathMidpointY,
                                  root.currentBox.pathMidpointZ)
            rotation: Qt.quaternion(root.currentBox.pathRotationScalar,
                                    root.currentBox.pathRotationX,
                                    root.currentBox.pathRotationY,
                                    root.currentBox.pathRotationZ)
            scale: Qt.vector3d(0.035, root.currentBox.pathLength / 100, 0.035)
            pickable: false
            castsShadows: false
            receivesShadows: false
            materials: PrincipledMaterial {
                baseColor: "#0891B2"
                emissiveFactor: Qt.vector3d(0.05, 0.36, 0.46)
                roughness: 0.3
            }
        }

        Model {
            visible: root.showGripper && root.hasCurrentBox
            objectName: "planningGripperModel"
            source: "#Cube"
            position: Qt.vector3d(root.currentBox.gripperPositionX,
                                  root.currentBox.gripperPositionY,
                                  root.currentBox.gripperPositionZ)
            scale: Qt.vector3d(root.currentBox.gripperScaleX,
                               root.currentBox.gripperScaleY,
                               root.currentBox.gripperScaleZ)
            castsShadows: false
            materials: PrincipledMaterial {
                baseColor: "#66F97316"
                emissiveFactor: Qt.vector3d(0.22, 0.06, 0.01)
                roughness: 0.4
                alphaMode: PrincipledMaterial.Blend
            }
        }

        Model {
            visible: root.showGripper && root.hasCurrentBox
            objectName: "gripperSafetyEnvelope"
            source: "#Cube"
            position: Qt.vector3d(root.currentBox.envelopePositionX,
                                  root.currentBox.envelopePositionY,
                                  root.currentBox.envelopePositionZ)
            scale: Qt.vector3d(root.currentBox.envelopeScaleX, 0.018,
                               root.currentBox.envelopeScaleZ)
            castsShadows: false
            materials: PrincipledMaterial {
                baseColor: "#40EF4444"
                emissiveFactor: Qt.vector3d(0.45, 0.03, 0.02)
                alphaMode: PrincipledMaterial.Blend
            }
        }

        Repeater3D {
            model: root.showGripper && root.hasCurrentBox
                   && root.currentBox.contactHeight > 0 ? root.cupSigns : []
            delegate: Model {
                required property var modelData
                source: "#Cylinder"
                position: Qt.vector3d(
                    root.currentBox.gripperPositionX + modelData.sx * root.currentBox.cupOffsetX,
                    root.currentBox.positionY + root.currentBox.height / 2
                        + root.currentBox.contactHeight / 2,
                    root.currentBox.gripperPositionZ + modelData.sz * root.currentBox.cupOffsetZ)
                scale: Qt.vector3d(0.16, root.currentBox.contactHeight / 100, 0.16)
                castsShadows: false
                materials: PrincipledMaterial {
                    baseColor: "#374151"
                    roughness: 0.38
                    metalness: 0.42
                }
            }
        }
    }

    OrbitCameraController {
        anchors.fill: parent
        origin: cameraOrigin
        camera: cameraNode
        panEnabled: true
        acceptedButtons: Qt.LeftButton
        automaticClipping: true
    }

    TapHandler {
        acceptedButtons: Qt.LeftButton
        gesturePolicy: TapHandler.ReleaseWithinBounds
        onTapped: function(eventPoint, button) {
            var hit = viewport.pick(eventPoint.position.x, eventPoint.position.y, cartonModel)
            if (hit.objectHit === cartonModel && hit.instanceIndex >= 0)
                root.boxPicked(hit.instanceIndex)
            else
                root.boxPicked(-1)
        }
    }

    Text {
        id: activeSequenceLabel
        objectName: "activeSequenceLabel"
        property vector3d projected: root.projectPoint(
            root.sequenceLabelBox.positionX,
            root.sequenceLabelBox.positionY + root.sequenceLabelBox.height / 2 + 12,
            root.sequenceLabelBox.positionZ)
        x: projected.x - width / 2
        y: projected.y - height / 2
        visible: root.showLabels && (root.selectedBoxIsVisible || root.hasCurrentBox)
                 && x >= -width && x <= root.width
                 && y >= -height && y <= root.height
        text: "#" + root.sequenceLabelBox.sequence
        color: "#111827"
        style: Text.Outline
        styleColor: "#F8FAFC"
        font.pixelSize: 15
        font.bold: true
    }

    Text {
        id: transitionLabel
        objectName: "transitionLabel"
        property vector3d projected: root.projectPoint(
            root.currentBox.transitionPoseX,
            root.currentBox.transitionPoseY + 14,
            root.currentBox.transitionPoseZ)
        x: projected.x - width / 2
        y: projected.y - height / 2
        visible: root.showTransition && root.hasCurrentBox
                 && root.currentBox.hasTransitionPath
                 && x >= -width && x <= root.width
                 && y >= -height && y <= root.height
        text: "过渡点 #" + root.currentBox.sequence
        color: "#0E7490"
        style: Text.Outline
        styleColor: "#F8FAFC"
        font.pixelSize: 14
        font.bold: true
    }

    Repeater {
        id: coordinateLabelRepeater
        objectName: "coordinateLabelRepeater"
        model: root.coordinateLabels
        delegate: Text {
            required property var modelData
            property vector3d projected: root.projectPoint(
                modelData.x, modelData.y, modelData.z)
            x: projected.x - width / 2
            y: projected.y - height / 2
            text: modelData.text
            color: modelData.color
            style: Text.Outline
            styleColor: "#FFFFFF"
            font.pixelSize: modelData.text === "O  (0, 0, 0)" ? 12 : 15
            font.bold: true
        }
    }

    Rectangle {
        objectName: "gripperBaselineNote"
        anchors.left: parent.left
        anchors.top: parent.top
        anchors.margins: 12
        visible: root.showGripper && root.hasCurrentBox
        width: Math.min(340, root.width - 24)
        height: gripperBaselineText.implicitHeight + 16
        radius: 8
        color: "#EAF8FAFC"
        border.color: "#CCD8E0EA"
        Text {
            id: gripperBaselineText
            objectName: "gripperBaselineText"
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.top: parent.top
            anchors.margins: 8
            wrapMode: Text.WordWrap
            text: "夹具规划基准：" + root.currentBox.gripperBaselineLength
                  + " × " + root.currentBox.gripperBaselineWidth + " mm\n"
                  + "红色：规划校验范围（非设备实时尺寸）"
            color: "#536273"
            font.pixelSize: 12
        }
    }

    Rectangle {
        anchors.right: parent.right
        anchors.top: parent.top
        anchors.margins: 12
        width: Math.min(legendColumn.implicitWidth + 20, 190)
        height: legendColumn.implicitHeight + 16
        radius: 8
        color: "#DDF8FAFC"
        border.color: "#CCD8E0EA"
        visible: root.orderLegend.length > 0
        Column {
            id: legendColumn
            anchors.centerIn: parent
            spacing: 2
            Repeater {
                model: root.orderLegend
                delegate: Rectangle {
                    required property var modelData
                    readonly property bool focused: root.highlightedOrderId === modelData.orderId
                    objectName: "skuLegend_" + modelData.orderId
                    width: 174
                    height: 18
                    radius: 4
                    color: focused ? "#E6F0FD" : "transparent"
                    border.color: focused ? "#BCD3F2" : "transparent"
                    Rectangle {
                        width: 11; height: 11; radius: 2
                        color: modelData.color
                        x: 5
                        anchors.verticalCenter: parent.verticalCenter
                    }
                    Text {
                        text: modelData.orderId
                        x: 23
                        anchors.verticalCenter: parent.verticalCenter
                        width: 146
                        elide: Text.ElideRight
                        color: parent.focused ? "#1E57A1" : "#536273"
                        font.pixelSize: 12
                        font.bold: parent.focused
                    }
                }
            }
        }
    }

    Rectangle {
        anchors.right: parent.right
        anchors.bottom: parent.bottom
        visible: false // Backend diagnostics live in the workbench footer.
        anchors.margins: 10
        width: statusText.implicitWidth + 16
        height: 26
        radius: 8
        color: "#CC0F172A"
        Text {
            id: statusText
            anchors.centerIn: parent
            text: viewport.renderStats.fps <= 5
                  ? "GPU场景  ·  静态按需渲染"
                  : "GPU场景  ·  " + Math.round(viewport.renderStats.fps) + " FPS"
            color: "#F8FAFC"
            font.pixelSize: 11
        }
    }

    Text {
        anchors.centerIn: parent
        visible: root.boxData.length === 0
        text: "导入订单并开始规划后\n此处显示GPU三维码垛结果"
        horizontalAlignment: Text.AlignHCenter
        color: "#64748B"
        font.pixelSize: 15
    }

    Component.onCompleted: resetCamera()
}
