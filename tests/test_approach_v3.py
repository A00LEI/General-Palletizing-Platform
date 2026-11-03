from __future__ import annotations

from palletizing_algorithm import GripperSpec, Placement
from palletizing_algorithm.approach import (
    ApproachSettings,
    find_transition_pose,
    transition_respects_squeeze_risks,
    transition_path_is_clear,
)


def _placement(
    x: float,
    y: float,
    z: float = 0,
    *,
    sequence: int = 1,
    order_id: str = "A",
) -> Placement:
    return Placement(
        pallet_id=1,
        sequence=sequence,
        order_id=order_id,
        box_index=sequence - 1,
        x=x,
        y=y,
        z=z,
        length=100,
        width=100,
        height=100,
        rotation_z_deg=0,
        support_ratio=1.0,
    )


def test_empty_pallet_and_layer_first_allow_vertical() -> None:
    target = _placement(200, 200)
    gripper = GripperSpec(80, 80, 0, 20, 30)
    assert find_transition_pose(target, [], gripper) == (250.0, 250.0, 220.0, 0.0, 0.0, 0.0)
    lower_layer = _placement(0, 0, z=0)
    upper_target = _placement(200, 200, z=100)
    assert find_transition_pose(upper_target, [lower_layer], gripper)[:2] == (250.0, 250.0)


def test_vertical_clearance_under_30_selects_slanted_candidate() -> None:
    previous = _placement(0, 0)
    target = _placement(120, 0, sequence=2)
    transition = find_transition_pose(
        target,
        [previous],
        GripperSpec(80, 80, 0, 20, 30),
        ApproachSettings(vertical_clearance=30),
    )
    assert transition is not None
    assert transition[:2] != target.placement_pose[:2]
    assert transition[3:] == tuple(float(value) for value in target.placement_pose[3:])


def test_transition_uses_opposite_open_side_for_each_squeeze_risk() -> None:
    target = _placement(110, 110, sequence=2)
    gripper = GripperSpec(80, 80, 0, 20, 30)
    cases = (
        (_placement(0, 110), (1, 0)),
        (_placement(220, 110), (-1, 0)),
        (_placement(110, 0), (0, 1)),
        (_placement(110, 220), (0, -1)),
    )
    final_x, final_y = target.placement_pose[:2]
    for blocker, (expected_x, expected_y) in cases:
        transition = find_transition_pose(target, [blocker], gripper)
        assert transition is not None
        offset_x = transition[0] - final_x
        offset_y = transition[1] - final_y
        if expected_x:
            assert offset_x * expected_x > 0
        if expected_y:
            assert offset_y * expected_y > 0


def test_regression_box_24_uses_x_positive_y_negative_diagonal() -> None:
    target = Placement(
        pallet_id=1,
        sequence=24,
        order_id="O004",
        box_index=5,
        x=1013.080528,
        y=80,
        z=420,
        length=220,
        width=160,
        height=140,
        rotation_z_deg=0,
        support_ratio=1.0,
    )
    x_negative_box = Placement(
        pallet_id=1,
        sequence=23,
        order_id="O004",
        box_index=4,
        x=783.080528,
        y=80,
        z=420,
        length=220,
        width=160,
        height=140,
        rotation_z_deg=0,
        support_ratio=1.0,
    )
    y_positive_box = Placement(
        pallet_id=1,
        sequence=19,
        order_id="O002",
        box_index=3,
        x=813.080528,
        y=250,
        z=420,
        length=350,
        width=290,
        height=160,
        rotation_z_deg=0,
        support_ratio=1.0,
    )
    gripper = GripperSpec(300, 200, 10, 50, 60)

    transition = find_transition_pose(
        target,
        [y_positive_box, x_negative_box],
        gripper,
    )

    assert transition == (1299.080528, 32.0, 728.0, 0.0, 0.0, 0.0)
    assert transition_respects_squeeze_risks(
        transition,
        target,
        [y_positive_box, x_negative_box],
    )
    assert not transition_respects_squeeze_risks(
        (1123.080528, 32.0, 728.0, 0.0, 0.0, 0.0),
        target,
        [y_positive_box, x_negative_box],
    )


def test_squeeze_risk_uses_height_and_configured_clearance() -> None:
    target = _placement(130, 0, z=100, sequence=3)
    low_neighbor = _placement(0, 0, z=0)
    assert find_transition_pose(target, [low_neighbor], GripperSpec(80, 80, 0, 20, 30))[:2] == target.placement_pose[:2]

    high_neighbor = _placement(0, 0, z=20)
    strict = ApproachSettings(squeeze_risk_clearance=31)
    transition = find_transition_pose(
        target,
        [high_neighbor],
        GripperSpec(80, 80, 0, 20, 30),
        strict,
    )
    assert transition is not None
    assert transition[0] > target.placement_pose[0]

    boundary = ApproachSettings(squeeze_risk_clearance=30)
    assert transition_respects_squeeze_risks(
        target.placement_pose,
        target,
        [high_neighbor],
        boundary,
    )


def test_opposite_squeeze_risks_require_reordering_or_geometry_rejection() -> None:
    target = _placement(110, 0, sequence=3)
    left = _placement(0, 0)
    right = _placement(220, 0, sequence=2)

    assert find_transition_pose(
        target,
        [left, right],
        GripperSpec(80, 80, 0, 20, 30),
    ) is None


def test_two_diagonal_neighbors_share_one_open_y_direction() -> None:
    target = _placement(110, 110, sequence=3)
    lower_left = _placement(0, 0)
    lower_right = _placement(220, 0, sequence=2)
    gripper = GripperSpec(80, 80, 0, 20, 30)

    transition = find_transition_pose(
        target,
        [lower_left, lower_right],
        gripper,
    )

    assert transition is not None
    assert transition[1] > target.placement_pose[1]
    assert transition_respects_squeeze_risks(
        transition,
        target,
        [lower_left, lower_right],
    )


def test_continuous_sweep_checks_only_supplied_previous_boxes() -> None:
    target = _placement(200, 0, sequence=2)
    obstacle = _placement(90, 0)
    gripper = GripperSpec(80, 80, 0, 20, 30)
    slanted_from_left = (170, 50, 220, 0, 0, 0)
    assert transition_path_is_clear(slanted_from_left, target, [], gripper)
    assert not transition_path_is_clear(slanted_from_left, target, [obstacle], gripper)


def test_pose_mismatch_is_rejected() -> None:
    target = _placement(0, 0)
    assert not transition_path_is_clear(
        (50, 50, 220, 0, 0, 90),
        target,
        [],
        GripperSpec(80, 80, 0, 20, 30),
    )
