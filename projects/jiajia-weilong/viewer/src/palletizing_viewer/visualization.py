from __future__ import annotations

import math
from typing import Any, Mapping, Sequence
from xml.etree import ElementTree

from palletizing_algorithm import PackingResult, Placement


BOX_PALETTE = (
    "#2473B6", "#D06C22", "#3D8460", "#8960B2", "#C24663",
    "#158D96", "#AD8625", "#4256A0", "#A04C2F", "#728D35",
    "#A84091", "#366E77", "#DF9853", "#6077C5", "#294F39",
    "#CD7099", "#65508B", "#319F81", "#87622E", "#754A58",
)

CARTON_BAND_INSTANCE_COUNT = 5  # Four side bands plus one top-corner marker.


def carton_band_height(height: float) -> float:
    """Readable SKU graphics while retaining predominantly kraft-paper faces."""
    return min(height * .28, max(12.0, min(60.0, height * .18)))


def build_order_colors(order_ids: Sequence[str]) -> dict[str, str]:
    """Return stable Qt-compatible colors without importing a plotting package."""
    unique = sorted(set(order_ids))
    return {
        order_id: BOX_PALETTE[index % len(BOX_PALETTE)]
        for index, order_id in enumerate(unique)
    }


def build_scene_payload(result: PackingResult, pallet_index: int = 0) -> dict[str, Any]:
    """Convert one pallet to Qt Quick 3D without mirroring its right-handed frame.

    The algorithm uses ``+X`` to the right, ``+Y`` from the pallet front to back,
    and ``+Z`` upwards. Qt Quick 3D is Y-up, so algorithm ``+Y`` maps to scene
    ``-Z`` while algorithm ``+Z`` maps to scene ``+Y``.
    """
    if not 0 <= pallet_index < len(result.pallets):
        raise IndexError("pallet_index超出码垛结果范围。")
    pallet = result.pallet
    plan = result.pallets[pallet_index]
    colors = build_order_colors([order.order_id for order in result.orders])
    placements = sorted(plan.placements, key=lambda item: item.sequence)
    boxes = [
        _box_payload(placement, pallet.length, pallet.width, colors, result)
        for placement in placements
    ]
    sku_indices = {sku: index for index, sku in enumerate(colors)}
    for box in boxes:
        box["skuIndex"] = sku_indices.get(box["orderId"], -1)
    return {
        "palletId": plan.pallet_id,
        "palletLength": float(pallet.length),
        "palletWidth": float(pallet.width),
        "palletHeight": float(pallet.max_height),
        "usedHeight": float(plan.used_height),
        "unit": pallet.unit,
        "boxes": boxes,
        "orderColors": colors,
        "orderLegend": [
            {"orderId": order_id, "color": color}
            for order_id, color in colors.items()
        ],
    }


def build_instance_xml(boxes: Sequence[Mapping[str, Any]], *, kraft: bool = False) -> str:
    """Build the FileInstancing XML uploaded by Qt Quick 3D in one GPU batch."""
    root = ElementTree.Element("InstanceTable")
    for box in boxes:
        ElementTree.SubElement(
            root,
            "Instance",
            {
                "position": _vector_text(
                    box["positionX"], box["positionY"], box["positionZ"]
                ),
                "scale": _vector_text(box["scaleX"], box["scaleY"], box["scaleZ"]),
                "color": "#FFFFFF" if kraft else str(box["color"]),
                "custom": _vector_text(
                    box["sequence"], box["boxIndex"], box["rotationZ"], box.get("skuIndex", -1)
                ),
            },
        )
    body = ElementTree.tostring(root, encoding="unicode", short_empty_elements=True)
    return '<?xml version="1.0" encoding="UTF-8"?>\n{}\n'.format(body)


def build_carton_detail_xml(boxes: Sequence[Mapping[str, Any]], kind: str) -> str:
    """GPU-instanced surface details, in carton order (no effect on true geometry).

    Each carton contributes 5 SKU markings, 3 sealing-tape pieces, or 12 edges.
    Counts stay fixed so playback can clip complete cartons without rebuilding.
    The highlight variant reuses the 12-edge geometry in a separate SKU batch.
    """
    if kind not in {"bands", "tape", "edges", "highlight"}:
        raise ValueError(kind)
    root = ElementTree.Element("InstanceTable")
    for box in boxes:
        x, y, z = (box["position" + axis] for axis in "XYZ")
        length, height, width = (float(box[k]) for k in ("length", "height", "width"))
        color = box["color"] if kind == "bands" else "#B9986E" if kind == "tape" else "#957650"
        if kind == "highlight":
            color = "#246BCE"
        pieces = []
        if kind == "bands":
            band_height = carton_band_height(height)
            for sign in (-1, 1):
                pieces.extend([
                    (x, y - height * .12, z + sign * (width / 2 + .7), length, band_height, .6),
                    (x + sign * (length / 2 + .7), y - height * .12, z, .6, band_height, width),
                ])
            # Keep clear of the central sealing tape; visible from overhead too.
            pieces.append((x + length * .31, y + height / 2 + .7,
                           z + width * .31, length * .26, .6, width * .16))
        elif kind == "tape":
            tape_width = min(42.0, min(length, width) * .13)
            # Respect the source carton's 0/90-degree rotation for its sealing seam.
            along_x = int(box["rotationZ"]) % 180 == 0
            pieces.append((x, y + height / 2 + .3, z,
                           length if along_x else tape_width, .5,
                           tape_width if along_x else width))
            for sign in (-1, 1):
                pieces.append((x + sign * (length / 2 + .3) if along_x else x,
                               y + height * .36,
                               z if along_x else z + sign * (width / 2 + .3),
                               .5 if along_x else tape_width, height * .28,
                               tape_width if along_x else .5))
        else:
            # Highlight shader expands only the two thin axes with camera distance.
            thickness = 1.0 if kind == "highlight" else 1.2
            for a in (-1, 1):
                for b in (-1, 1):
                    pieces.extend([
                        (x, y + a * height / 2, z + b * width / 2, length, thickness, thickness),
                        (x + a * length / 2, y, z + b * width / 2, thickness, height, thickness),
                        (x + a * length / 2, y + b * height / 2, z, thickness, thickness, width),
                    ])
        for piece_index, (px, py, pz, sx, sy, sz) in enumerate(pieces):
            ElementTree.SubElement(root, "Instance", {
                "position": _vector_text(px, py, pz),
                "scale": _vector_text(sx / 100, sy / 100, sz / 100),
                "color": color,
                "custom": _vector_text(
                    *(int(piece_index % 3 == axis) for axis in range(3)),
                    box.get("skuIndex", -1),
                ),
            })
    return ElementTree.tostring(root, encoding="unicode")


def _box_payload(
    placement: Placement,
    pallet_length: float,
    pallet_width: float,
    colors: Mapping[str, str],
    result: PackingResult,
) -> dict[str, Any]:
    center_x, center_y, center_z = placement.center
    placement_pose = placement.placement_pose
    transition_pose = placement.transition_pose
    placement_top = _pose_position(placement_pose, pallet_length, pallet_width)
    transition_top = _pose_position(transition_pose, pallet_length, pallet_width)
    transition_center = (
        transition_top[0],
        transition_top[1] - placement.height / 2.0,
        transition_top[2],
    )
    path_vector = tuple(
        transition_top[index] - placement_top[index] for index in range(3)
    )
    path_length = math.sqrt(sum(component * component for component in path_vector))
    path_rotation = _y_axis_alignment_quaternion(path_vector, path_length)
    path_midpoint = tuple(
        (placement_top[index] + transition_top[index]) / 2.0 for index in range(3)
    )
    # The preview is a planning reference, independent of equipment actuation.
    # Keep the algorithm's per-carton safety envelope below unchanged.
    tool_length, tool_width = result.gripper.oriented_size(placement.rotation_z_deg)
    envelope_x, envelope_y, minimum_z, envelope_length, envelope_width = (
        result.gripper.tool_safety_envelope(placement)
    )
    cup_x = max(0.0, tool_length * 0.28)
    cup_y = max(0.0, tool_width * 0.28)
    return {
        "sequence": int(placement.sequence),
        "orderId": placement.order_id,
        "boxIndex": int(placement.box_index),
        "rotationZ": int(placement.rotation_z_deg),
        "supportRatio": float(placement.support_ratio),
        "loadPathSupportRatio": float(placement.load_path_support_ratio),
        "positionX": float(center_x - pallet_length / 2.0),
        "positionY": float(center_z),
        "positionZ": float(pallet_width / 2.0 - center_y),
        "placementPoseX": float(placement_top[0]),
        "placementPoseY": float(placement_top[1]),
        "placementPoseZ": float(placement_top[2]),
        "transitionPositionX": float(transition_center[0]),
        "transitionPositionY": float(transition_center[1]),
        "transitionPositionZ": float(transition_center[2]),
        "transitionPoseX": float(transition_top[0]),
        "transitionPoseY": float(transition_top[1]),
        "transitionPoseZ": float(transition_top[2]),
        "pathMidpointX": float(path_midpoint[0]),
        "pathMidpointY": float(path_midpoint[1]),
        "pathMidpointZ": float(path_midpoint[2]),
        "pathLength": float(path_length),
        "pathRotationScalar": float(path_rotation[0]),
        "pathRotationX": float(path_rotation[1]),
        "pathRotationY": float(path_rotation[2]),
        "pathRotationZ": float(path_rotation[3]),
        "hasTransitionPath": path_length > 1e-6,
        "scaleX": float(placement.length / 100.0),
        "scaleY": float(placement.height / 100.0),
        "scaleZ": float(placement.width / 100.0),
        "length": float(placement.length),
        "width": float(placement.width),
        "height": float(placement.height),
        "color": colors.get(placement.order_id, BOX_PALETTE[0]),
        "gripperPositionX": float(center_x - pallet_length / 2.0),
        "gripperPositionY": float(
            placement.top
            + result.gripper.contact_height
            + result.gripper.body_height / 2.0
        ),
        "gripperPositionZ": float(pallet_width / 2.0 - center_y),
        "gripperScaleX": float(tool_length / 100.0),
        "gripperScaleY": float(result.gripper.body_height / 100.0),
        "gripperScaleZ": float(tool_width / 100.0),
        "gripperBaselineLength": float(result.gripper.length),
        "gripperBaselineWidth": float(result.gripper.width),
        "contactHeight": float(result.gripper.contact_height),
        "cupOffsetX": float(cup_x),
        "cupOffsetZ": float(cup_y),
        "envelopePositionX": float(
            envelope_x + envelope_length / 2.0 - pallet_length / 2.0
        ),
        "envelopePositionY": float(minimum_z),
        "envelopePositionZ": float(
            pallet_width / 2.0 - (envelope_y + envelope_width / 2.0)
        ),
        "envelopeScaleX": float(envelope_length / 100.0),
        "envelopeScaleZ": float(envelope_width / 100.0),
    }


def _pose_position(
    pose: Sequence[float], pallet_length: float, pallet_width: float
) -> tuple[float, float, float]:
    """Map the right-handed algorithm frame to the right-handed Y-up scene."""
    return (
        float(pose[0]) - pallet_length / 2.0,
        float(pose[2]),
        pallet_width / 2.0 - float(pose[1]),
    )


def _y_axis_alignment_quaternion(
    vector: Sequence[float], length: float
) -> tuple[float, float, float, float]:
    """Return (scalar, x, y, z) rotating a cylinder's +Y axis onto vector."""
    if length <= 1e-6:
        return (1.0, 0.0, 0.0, 0.0)
    unit_x, unit_y, unit_z = (float(value) / length for value in vector)
    scalar = 1.0 + unit_y
    axis_x = unit_z
    axis_z = -unit_x
    norm = math.sqrt(scalar * scalar + axis_x * axis_x + axis_z * axis_z)
    if norm <= 1e-9:
        return (0.0, 1.0, 0.0, 0.0)
    return (scalar / norm, axis_x / norm, 0.0, axis_z / norm)


def _vector_text(*values: Any) -> str:
    return " ".join("{:.6g}".format(float(value)) for value in values)
