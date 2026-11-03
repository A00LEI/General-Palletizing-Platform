from __future__ import annotations

from dataclasses import replace
import json
from pathlib import Path

import pytest

from palletizing_algorithm.approach import ApproachSettings, assign_transition_poses
from palletizing_algorithm.analysis import foundation_rules
from palletizing_algorithm.packing import (
    _SearchPallet,
    _SearchState,
    _center_complete_ground_foundations,
    _close_one_near_lateral_face_gap,
    _compact_plans_adaptively,
    _refresh_fixed_plan_geometry,
    _select_independent_plan_improvements,
    _compaction_improvement_reason,
    _final_state_score,
    _slab_internal_void_score,
    _wrap_plan_score,
    validate_result,
)
from palletizing_viewer.result_adapter import packing_result_from_contract


FIELD_RESULT = (
    Path(__file__).resolve().parent
    / "fixtures" / "strategy_v1" / "history"
    / "pallet_result09102221.json"
)
CURRENT_FIELD_RESULT = (
    Path(__file__).resolve().parent
    / "fixtures" / "strategy_v1" / "history"
    / "pallet_result09110219.json"
)
LATEST_FIELD_RESULT = (
    Path(__file__).resolve().parent
    / "fixtures" / "strategy_v1" / "history"
    / "pallet_result09110855.json"
)
CORNER_FIELD_RESULT = Path(__file__).resolve().parent / "fixtures/strategy_v1/history/pallet_result09110945.json"


def _load_field_result():
    return packing_result_from_contract(
        json.loads(FIELD_RESULT.read_text(encoding="utf-8-sig"))
    )


def _load_current_field_result():
    return packing_result_from_contract(
        json.loads(CURRENT_FIELD_RESULT.read_text(encoding="utf-8-sig"))
    )


def _load_latest_field_result():
    return packing_result_from_contract(
        json.loads(LATEST_FIELD_RESULT.read_text(encoding="utf-8-sig"))
    )


def _load_corner_field_result():
    return packing_result_from_contract(
        json.loads(CORNER_FIELD_RESULT.read_text(encoding="utf-8-sig"))
    )


def test_adaptive_compaction_closes_two_coordinated_upper_gaps() -> None:
    """现场回归：用原有两步预算平移完整支撑链，而非单独挪动箱子。"""
    original = _load_field_result()
    compacted = _compact_plans_adaptively(
        original.pallets,
        original.pallet,
        original.support_ratio_threshold,
        original.box_gap,
        original.gripper,
    )
    before = {item.sequence: item for item in original.pallets[0].placements}
    after = {item.sequence: item for item in compacted[0].placements}

    positive_y_chain = (19, 20, 24, 25, 29, 30, 34, 35)
    negative_y_chain = (31, 32, 33, 36, 37)
    for sequence in positive_y_chain:
        assert after[sequence].y - before[sequence].y == pytest.approx(67.0)
    for sequence in negative_y_chain:
        assert after[sequence].y - before[sequence].y == pytest.approx(-70.0)

    # 19/20一组贴到13/14/17；31/32/33一组同时贴到29/30。
    assert after[19].front == pytest.approx(after[13].y)
    assert after[20].front == pytest.approx(after[14].y)
    assert after[29].front == pytest.approx(after[31].y)
    assert after[30].front == pytest.approx(after[32].y)

    for sequence in (*positive_y_chain, *negative_y_chain):
        assert after[sequence].support_ratio == pytest.approx(1.0)
        assert (
            after[sequence].load_path_support_ratio + 1e-7
            >= before[sequence].load_path_support_ratio
        )
    assert _wrap_plan_score(
        compacted[0], original.pallet, original.box_gap
    ) < _wrap_plan_score(original.pallets[0], original.pallet, original.box_gap)


def test_coordinated_compaction_replays_transition_paths_and_hard_constraints() -> None:
    original = _load_field_result()
    compacted = _compact_plans_adaptively(
        original.pallets,
        original.pallet,
        original.support_ratio_threshold,
        original.box_gap,
        original.gripper,
    )
    settings = ApproachSettings(
        height_factor=original.transition_height_factor,
        horizontal_factor=original.transition_horizontal_factor,
        vertical_clearance=original.vertical_approach_clearance,
        squeeze_risk_clearance=original.squeeze_risk_clearance,
    )
    with_paths = assign_transition_poses(
        compacted,
        support_threshold=original.support_ratio_threshold,
        gripper=original.gripper,
        settings=settings,
    )
    checked = replace(original, pallets=with_paths)

    assert validate_result(checked) == []


def test_bounded_face_gap_closure_pushes_vertically_overlapping_support_chains() -> None:
    """19号箱靠向13号时，实体相交的21号支撑链必须联动而非阻断候选。"""
    original = _load_field_result()
    plan = original.pallets[0]
    shifted = []
    for item in plan.placements:
        if 1 <= item.sequence <= 20:
            shifted.append(replace(item, y=item.y - 20.0, transition_pose_value=None))
        elif item.sequence in {21, 22, 23, 26, 27, 28, 31, 32, 33, 36, 37}:
            shifted.append(replace(item, y=380.0, transition_pose_value=None))
        else:
            shifted.append(item)
    base = _refresh_fixed_plan_geometry(
        plan.pallet_id,
        shifted,
        original.pallet,
        original.support_ratio_threshold,
        original.box_gap,
        original.gripper,
    )
    assert base is not None

    closed = _close_one_near_lateral_face_gap(
        base,
        original.pallet,
        original.support_ratio_threshold,
        original.box_gap,
        original.gripper,
    )
    after = {item.sequence: item for item in closed.placements}

    assert after[19].front == pytest.approx(after[13].y)
    assert after[21].y == pytest.approx(447.0)
    assert after[31].y == pytest.approx(after[26].y)
    assert after[29].front == pytest.approx(after[31].y)
    assert all(after[index].support_ratio >= 0.9 for index in range(19, 38))


def test_mixed_orientation_layers_align_as_one_rigid_group() -> None:
    """09110219回归：0/90度混排层必须作为完整层一起对齐。"""
    original = _load_current_field_result()
    compacted = _compact_plans_adaptively(
        original.pallets,
        original.pallet,
        original.support_ratio_threshold,
        original.box_gap,
        original.gripper,
    )
    before = {item.sequence: item for item in original.pallets[0].placements}
    after = {item.sequence: item for item in compacted[0].placements}

    for sequence in range(23, 28):
        assert after[sequence].x - before[sequence].x == pytest.approx(40.5)
        assert after[sequence].y == pytest.approx(before[sequence].y)
    for sequence in range(28, 33):
        # Smaller upper footprints have a range of fully supported rigid
        # anchors. Do not pin them to one historical 40.5/20mm choice.
        assert after[sequence].x-before[sequence].x == pytest.approx(after[28].x-before[28].x)
        assert after[sequence].y-before[sequence].y == pytest.approx(after[28].y-before[28].y)
    assert all(after[sequence].support_ratio == pytest.approx(1.0)
               for sequence in range(23, 33))


def test_complete_ground_foundations_are_finally_centered_and_valid() -> None:
    """完整打底层居中时整垛刚性平移，并重放过渡路径与硬约束。"""
    original = _load_current_field_result()
    compacted = _compact_plans_adaptively(
        original.pallets,
        original.pallet,
        original.support_ratio_threshold,
        original.box_gap,
        original.gripper,
    )
    centered = _center_complete_ground_foundations(
        compacted,
        original.pallet,
        original.support_ratio_threshold,
        original.box_gap,
        original.gripper,
        foundation_rules(original.sku_layer_analysis),
    )

    first_bottom = [item for item in centered[0].placements if item.z == 0]
    assert min(item.x for item in first_bottom) == pytest.approx(55.0)
    assert original.pallet.length - max(item.right for item in first_bottom) == pytest.approx(55.0)
    assert min(item.y for item in first_bottom) == pytest.approx(40.0)
    assert original.pallet.width - max(item.front for item in first_bottom) == pytest.approx(40.0)

    settings = ApproachSettings(
        height_factor=original.transition_height_factor,
        horizontal_factor=original.transition_horizontal_factor,
        vertical_clearance=original.vertical_approach_clearance,
        squeeze_risk_clearance=original.squeeze_risk_clearance,
    )
    with_paths = assign_transition_poses(
        centered,
        support_threshold=original.support_ratio_threshold,
        gripper=original.gripper,
        settings=settings,
    )
    assert validate_result(replace(original, pallets=with_paths)) == []


def test_one_pallet_risk_regression_does_not_rollback_another_pallet_alignment() -> None:
    """09110855回归：第三垛的候选不得连带回滚第一垛对齐。"""
    original = _load_latest_field_result()
    compacted = _compact_plans_adaptively(
        original.pallets,
        original.pallet,
        original.support_ratio_threshold,
        original.box_gap,
        original.gripper,
    )
    selected = _select_independent_plan_improvements(original, compacted)
    before = {item.sequence: item for item in original.pallets[0].placements}
    after = {item.sequence: item for item in selected[0].placements}

    for sequence in range(23, 28):
        assert after[sequence].x - before[sequence].x == pytest.approx(40.5)
        assert after[sequence].y == pytest.approx(before[sequence].y)
    for sequence in range(28, 33):
        assert after[sequence].x-before[sequence].x == pytest.approx(after[28].x-before[28].x)
        assert after[sequence].y-before[sequence].y == pytest.approx(after[28].y-before[28].y)
    assert all(after[sequence].support_ratio == pytest.approx(1.0)
               for sequence in range(23, 33))

    # 普通邻墙压力不再否决真实改善；严重风险仍受保护，实际路径在下方重放。
    if selected[2] is not original.pallets[2]:
        assert _compaction_improvement_reason(
            original.pallets[2], selected[2], original.pallet, original.box_gap
        ) is not None

    settings = ApproachSettings(
        height_factor=original.transition_height_factor,
        horizontal_factor=original.transition_horizontal_factor,
        vertical_clearance=original.vertical_approach_clearance,
        squeeze_risk_clearance=original.squeeze_risk_clearance,
    )
    with_paths = assign_transition_poses(
        selected,
        support_threshold=original.support_ratio_threshold,
        gripper=original.gripper,
        settings=settings,
    )
    assert validate_result(replace(original, pallets=with_paths)) == []


def test_corner_pocket_and_same_level_gap_are_closed_as_bounded_groups() -> None:
    """严格等价场景：正交底层缺口、跨SKU后代联动及上层同层闭缝。"""
    from strict_scenarios import corner_scene
    original = corner_scene()
    compacted = _compact_plans_adaptively(
        original.pallets,
        original.pallet,
        original.support_ratio_threshold,
        original.box_gap,
        original.gripper,
    )
    selected = _select_independent_plan_improvements(original, compacted)
    before = original.pallets[0].placements
    after = selected[0].placements

    corner_order = before[2].order_id
    foundation_order = before[0].order_id
    level_order = before[4].order_id
    corner = next(
        item for item in after
        if item.order_id == corner_order and item.box_index == before[2].box_index
    )
    back_neighbour = next(
        item for item in after
        if item.order_id == foundation_order and item.box_index == before[0].box_index
    )
    right_neighbour = next(
        item for item in after
        if item.order_id == before[1].order_id and item.box_index == before[1].box_index
    )
    eighth = next(
        item for item in after
        if item.order_id == level_order and item.box_index == before[4].box_index
    )
    ninth = next(
        item for item in after
        if item.order_id == level_order and item.box_index == before[5].box_index
    )

    assert corner.y == pytest.approx(back_neighbour.front)
    assert corner.right == pytest.approx(right_neighbour.x)
    assert eighth.right == pytest.approx(ninth.x)
    assert after[0].order_id == corner_order

    risk = max(item.robot_access_risk for item in after)
    assert risk <= 1.5 + 1e-7
    settings = ApproachSettings(
        height_factor=original.transition_height_factor,
        horizontal_factor=original.transition_horizontal_factor,
        vertical_clearance=original.vertical_approach_clearance,
        squeeze_risk_clearance=original.squeeze_risk_clearance,
    )
    with_paths = assign_transition_poses(
        selected,
        support_threshold=original.support_ratio_threshold,
        gripper=original.gripper,
        settings=settings,
    )
    assert validate_result(replace(original, pallets=with_paths)) == []


def test_multi_pallet_void_score_is_sum_of_independent_pallet_geometries() -> None:
    """不同托盘都从(0,0)起算，绝不能展平为一个虚构的重叠垛。"""
    result = _load_corner_field_result()
    state = _SearchState(
        tuple(_SearchPallet(tuple(plan.placements)) for plan in result.pallets),
        (),
    )
    score = _final_state_score(
        state,
        result.pallet,
        foundation_rules(result.sku_layer_analysis),
        result.box_gap,
    )
    expected = round(sum(
        _slab_internal_void_score(plan.placements, result.pallet, result.box_gap)
        for plan in result.pallets
    ), 8)
    assert score[7] == pytest.approx(expected)
