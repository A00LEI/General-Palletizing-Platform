from __future__ import annotations

import json
import math
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from xml.etree import ElementTree

import pytest

from palletizing_algorithm.models import (
    CONTIGUOUS_MODE,
    GripperSpec,
    Order,
    PackingResult,
    PalletPlan,
    PalletSpec,
    Placement,
    export_result,
    generate_orders,
    load_problem,
    save_problem,
)
from palletizing_algorithm.packing import (
    OptimizationCancelled,
    ROBOT_ACCESS_SAFE_RISK,
    _SearchPallet,
    _SearchState,
    _candidate_positions,
    _center_plan_on_pallet,
    _compact_plans_for_wrap,
    _effective_support_ratio_with_gap,
    _final_state_score,
    _ground_layer_connectivity_score,
    _height_slab_volume_balance_score,
    _horizontal_volume_balance_score,
    _plan_directional_restraint_score,
    _place_sku_layer_block,
    _place_whole_order_task,
    _place_whole_order_greedily,
    _plans_construction_score,
    _refresh_fixed_plan_geometry,
    _reschedule_contiguous_plans_bottom_up,
    _robot_body_access_risk,
    _same_order_support_descendant_sequences,
    _state_lateral_isolation_score,
    _support_descendant_sequences,
    _tighten_ground_layer_components,
    _wrap_plan_score,
    calculate_load_path_support,
    calculate_support,
    gripper_path_is_clear,
    optimize_packing,
    validate_result,
)
from palletizing_viewer.visualization import build_instance_xml, build_scene_payload


def _optional_reported_result(name: str) -> Path:
    """历史客户结果属于可选回归样本，删除后不应阻断独立测试集。"""
    path = Path(__file__).parents[1] / name
    if not path.is_file():
        pytest.skip(f"可选历史回归样本不存在：{name}")
    return path


def test_generate_orders_is_deterministic_and_uses_ten_mm_steps() -> None:
    first = generate_orders(42, 6)
    second = generate_orders(42, 6)
    assert first == second
    assert len(first) == 6
    assert all(order.length % 10 == 0 for order in first)
    assert all(order.width % 10 == 0 for order in first)
    assert all(order.height % 10 == 0 for order in first)


def test_rotated_placement_pose_is_top_surface_center() -> None:
    placement = Placement(
        pallet_id=1,
        sequence=1,
        order_id="ROTATED",
        box_index=1,
        x=410.5,
        y=10,
        z=360,
        length=300,
        width=400,
        height=200,
        rotation_z_deg=90,
        support_ratio=1.0,
    )

    assert placement.origin == pytest.approx((410.5, 10, 360))
    assert placement.center == pytest.approx((560.5, 210, 460))
    assert placement.top_center == pytest.approx((560.5, 210, 560))
    assert placement.bottom_center == pytest.approx((560.5, 210, 360))
    assert placement.placement_pose == pytest.approx((560.5, 210, 560, 0, 0, 90))
    assert placement.suction_pose == placement.placement_pose


def test_problem_export_contains_only_order_geometry_and_quantity(tmp_path) -> None:
    path = tmp_path / "problem.json"
    pallet = PalletSpec(1200, 1000, 1800)
    orders = [Order("A", 400, 300, 250, 2)]
    save_problem(path, pallet, orders)
    _pallet, loaded = load_problem(path)
    assert loaded == orders
    exported = json.loads(path.read_text(encoding="utf-8"))
    assert set(exported["orders"][0]) == {
        "order_id",
        "length",
        "width",
        "height",
        "quantity",
    }


def test_exact_fill_uses_one_pallet_and_has_full_support() -> None:
    pallet = PalletSpec(400, 300, 200)
    result = optimize_packing(pallet, [Order("A", 200, 150, 100, 8)], box_gap=0)
    assert result.pallet_count == 1
    assert result.box_count == 8
    assert result.overall_utilization == pytest.approx(1.0)
    assert all(item.support_ratio == pytest.approx(1.0) for item in result.pallets[0].placements)
    assert validate_result(result) == []


def test_five_box_mixed_layer_template_alternates_adjacent_layers() -> None:
    pallet = PalletSpec(1220, 1010, 1000)
    result = optimize_packing(
        pallet,
        [Order("A", 600, 400, 200, 10)],
        box_gap=10,
        worker_count=1,
    )
    plan = result.pallets[0]
    layers = {
        z: [item for item in plan.placements if item.z == z]
        for z in sorted({item.z for item in plan.placements})
    }

    assert plan.used_height == 400
    assert [len(layer) for layer in layers.values()] == [5, 5]
    assert all({item.rotation_z_deg for item in layer} == {0, 90} for layer in layers.values())
    bottom_horizontal_y = {item.y for item in layers[0.0] if item.rotation_z_deg == 0}
    top_horizontal_y = {item.y for item in layers[200.0] if item.rotation_z_deg == 0}
    # Mirrored alternating templates are equally valid; orientation at the
    # front edge is a deterministic tie-break, not a production requirement.
    assert {frozenset(bottom_horizontal_y),frozenset(top_horizontal_y)} == {frozenset({0.0}),frozenset({610.0})}
    assert min(item.sequence for item in layers[200.0]) > max(
        item.sequence for item in layers[0.0]
    )
    assert plan.average_interlock_score > 0.6
    assert validate_result(result) == []


def test_mixed_orders_fill_available_lower_layer_before_rising() -> None:
    result = optimize_packing(
        PalletSpec(620, 410, 300),
        [
            Order("A", 300, 200, 100, 2),
            Order("B", 200, 200, 100, 3),
        ],
        box_gap=10,
        placement_mode=CONTIGUOUS_MODE,
    )

    assert result.pallet_count == 1
    assert result.pallets[0].used_height == 100
    assert {item.z for item in result.pallets[0].placements} == {0.0}
    assert validate_result(result) == []


def test_reported_box_29_keeps_same_order_low_level_hole_candidates() -> None:
    path = _optional_reported_result("packing_result.json")
    data = json.loads(path.read_text(encoding="utf-8"))
    pallet, orders, settings = load_problem(path, include_settings=True)
    prior = tuple(
        _placement_from_export(item, pallet_id=1)
        for item in data["pallets"][0]["placements"]
        if item["sequence"] <= 28
    )
    order = next(item for item in orders if item.order_id == "O004")
    candidates = []
    for length, width, height, rotation in order.orientations():
        candidates.extend(
            _candidate_positions(
                0,
                _SearchPallet(prior),
                pallet,
                length,
                width,
                height,
                rotation,
                0.8,
                settings["box_gap"],
                72,
                settings["gripper"],
                order.order_id,
            )
        )

    best = min(candidates, key=lambda item: item.local_score)
    assert (best.x, best.y, best.z) in {(550, 530, 790), (720, 530, 790)}
    assert best.support_ratio == pytest.approx(0.818181818)
    assert best.z < 930


def test_reported_late_bottom_order_block_is_rescheduled_before_tall_blocks() -> None:
    path = _optional_reported_result("packing_result_1.json")
    data = json.loads(path.read_text(encoding="utf-8"))
    pallet, orders, settings = load_problem(path, include_settings=True)
    original = [
        PalletPlan(
            pallet_id=int(plan["pallet_id"]),
            placements=[
                    _placement_from_export(item, pallet_id=int(plan["pallet_id"]))
                for item in plan["placements"]
            ],
        )
        for plan in data["pallets"]
    ]
    reordered = _reschedule_contiguous_plans_bottom_up(
        original,
        float(data["settings"]["support_ratio_threshold"]),
        settings["gripper"],
    )
    first_pallet = reordered[0]
    o004 = [item for item in first_pallet.placements if item.order_id == "O004"]
    first_tall_order_sequence = min(
        item.sequence for item in first_pallet.placements if item.order_id == "O006"
    )

    assert _plans_construction_score(reordered) < _plans_construction_score(original)
    assert [item.sequence for item in o004] == [7, 8, 9, 10, 11]
    assert max(item.sequence for item in o004) < first_tall_order_sequence
    result = PackingResult(
        pallet=pallet,
        orders=orders,
        pallets=reordered,
        support_ratio_threshold=float(data["settings"]["support_ratio_threshold"]),
        beam_width=int(data["settings"]["beam_width"]),
        box_gap=settings["box_gap"],
        placement_mode=settings["placement_mode"],
        gripper=settings["gripper"],
        worker_count=1,
    )
    assert validate_result(result) == []


def test_reported_uniform_layer_keeps_gap_grid_and_recovers_sixth_slot() -> None:
    path = _optional_reported_result("packing_result_2.json")
    data = json.loads(path.read_text(encoding="utf-8"))
    pallet, orders, settings = load_problem(path, include_settings=True)
    order = next(item for item in orders if item.order_id == "O006")
    placements = [
        _placement_from_export(item, pallet_id=2)
        for item in data["pallets"][1]["placements"]
        if item["sequence"] <= 2
    ]

    selected_positions = []
    for sequence in range(3, 7):
        candidates = []
        for length, width, height, rotation in order.orientations():
            candidates.extend(
                _candidate_positions(
                    1,
                    _SearchPallet(tuple(placements)),
                    pallet,
                    length,
                    width,
                    height,
                    rotation,
                    0.8,
                    settings["box_gap"],
                    72,
                    settings["gripper"],
                    order.order_id,
                )
            )
        best = min(candidates, key=lambda item: item.local_score)
        selected_positions.append((best.x, best.y, best.z))
        placements.append(
            Placement(
                pallet_id=2,
                sequence=sequence,
                order_id=order.order_id,
                box_index=sequence,
                x=best.x,
                y=best.y,
                z=best.z,
                length=best.length,
                width=best.width,
                height=best.height,
                rotation_z_deg=best.rotation_z_deg,
                support_ratio=best.support_ratio,
                interlock_score=best.interlock_score,
            )
        )

    assert selected_positions == [
        (560, 280, 0),
        (0, 280, 0),
        (560, 560, 0),
        (0, 560, 0),
    ]


def test_uniform_layers_center_x_grid_and_inherit_full_support() -> None:
    pallet = PalletSpec(1200, 1000, 1800)
    result = optimize_packing(
        pallet,
        [Order("O006", 550, 270, 340, 12)],
        box_gap=10,
        gripper=GripperSpec(500, 400, 10, 50),
        worker_count=1,
    )
    plan = result.pallets[0]
    layers = {
        z: [item for item in plan.placements if item.z == z]
        for z in sorted({item.z for item in plan.placements})
    }

    assert plan.used_height == 680
    assert [len(layer) for layer in layers.values()] == [6, 6]
    assert all({item.x for item in layer} == {45, 605} for layer in layers.values())
    assert all({item.y for item in layer} == {85, 365, 645} for layer in layers.values())
    assert all(item.support_ratio == pytest.approx(1.0) for item in plan.placements)
    assert validate_result(result) == []


def test_terminal_ground_tightening_repairs_unused_future_strip() -> None:
    """回归09041159第二垛：兑现垛数后收回未使用的未来料带。"""
    pallet = PalletSpec(1300, 1100, 1500)
    orders = (
        Order("A", 320, 230, 170, 10),
        Order("B", 430, 280, 385, 10),
        Order("C", 540, 475, 275, 10),
    )
    first = Placement(
        pallet_id=1,
        sequence=1,
        order_id="A",
        box_index=1,
        x=55,
        y=60,
        z=0,
        length=230,
        width=320,
        height=170,
        rotation_z_deg=90,
        support_ratio=1.0,
    )
    state = _SearchState((_SearchPallet((first,)),), (9, 10, 10))

    completed = _place_sku_layer_block(
        state,
        orders,
        0,
        pallet,
        0.9,
        10,
        GripperSpec(300, 200, 10, 50, 60),
        True,
    )

    assert completed is not None
    added = completed.pallets[0].placements[1:]
    # 中间搜索确实为了后续B/C规格预留了左侧料带，重现原始305 mm断带。
    assert min(item.x for item in added) == pytest.approx(590.0)
    intermediate = PalletPlan(1, list(completed.pallets[0].placements))
    assert _ground_layer_connectivity_score(
        intermediate.placements, pallet, 10
    )[0] == 1

    tightened = _tighten_ground_layer_components(
        intermediate,
        pallet,
        0.9,
        10,
        GripperSpec(300, 200, 10, 50, 60),
    )

    assert len(tightened.placements) == 10
    assert _ground_layer_connectivity_score(
        tightened.placements, pallet, 10
    ) == (0, 0.0, 0.0)


def test_terminal_centering_balances_complete_plan_outer_margins() -> None:
    """回归09041159第三垛：最终未利用的单侧料带应平均分配。"""
    pallet = PalletSpec(1300, 1100, 1500)
    plan = PalletPlan(
        1,
        [
            _placement(1, 0, 5, 0, 500, 540, 275),
            _placement(2, 510, 5, 0, 500, 540, 275),
            _placement(3, 0, 555, 0, 500, 540, 275),
            _placement(4, 510, 555, 0, 500, 540, 275),
        ],
    )

    centered = _center_plan_on_pallet(
        plan,
        pallet,
        0.9,
        10,
        GripperSpec(300, 200, 10, 50, 60),
    )

    assert centered is not None
    left = min(item.x for item in centered.placements)
    right = pallet.length - max(item.right for item in centered.placements)
    back = min(item.y for item in centered.placements)
    front = pallet.width - max(item.front for item in centered.placements)
    assert (left, right) == pytest.approx((145.0, 145.0))
    assert (back, front) == pytest.approx((5.0, 5.0))
    assert centered.placements[1].x - centered.placements[0].x == pytest.approx(510.0)


def test_terminal_centering_uses_volume_center_for_one_sided_tower() -> None:
    pallet = PalletSpec(1000, 400, 800)
    plan = PalletPlan(
        1,
        [
            _placement(1, 200, 150, 0, 100, 100, 100),
            _placement(2, 500, 100, 0, 400, 200, 100),
            _placement(3, 500, 100, 100, 400, 200, 100),
            _placement(4, 500, 100, 200, 400, 200, 100),
        ],
    )
    before_delta = plan.placements[2].x - plan.placements[1].x

    centered = _center_plan_on_pallet(
        plan,
        pallet,
        0.9,
        10,
        GripperSpec(300, 200, 10, 50, 60),
    )

    assert centered is not None
    assert _horizontal_volume_balance_score(centered.placements, pallet) < 0.01
    assert _height_slab_volume_balance_score(centered.placements, pallet) < 0.1
    assert centered.placements[2].x - centered.placements[1].x == before_delta
    left = min(item.x for item in centered.placements)
    right = pallet.length - max(item.right for item in centered.placements)
    assert left != pytest.approx(right)


def test_reported_result_3_looks_ahead_before_fixing_three_box_row_phase() -> None:
    path = _optional_reported_result("packing_result_3.json")
    pallet, orders, settings = load_problem(path, include_settings=True)
    state = _SearchState((), tuple(order.quantity for order in orders))

    for order_id in ("O006", "O002"):
        order_index = next(
            index for index, order in enumerate(orders) if order.order_id == order_id
        )
        state = _place_whole_order_greedily(
            state,
            orders,
            order_index,
            pallet,
            0.8,
            settings["box_gap"],
            settings["gripper"],
            serial_pallets=True,
        )

    placements = state.pallets[0].placements
    o006 = [item for item in placements if item.order_id == "O006"]
    o002 = [item for item in placements if item.order_id == "O002"]

    assert {(item.x, item.y) for item in o006 if item.z == 0} == {
        (45, 0),
        (605, 0),
        (45, 280),
        (605, 280),
        (45, 560),
        (605, 560),
    }
    assert all(item.support_ratio == pytest.approx(1.0) for item in o006)
    assert {item.z for item in o002} == {680}
    assert min(item.support_ratio for item in o002) > 0.9


def test_reported_result_4_centers_base_to_unlock_three_supported_rows() -> None:
    path = _optional_reported_result("packing_result_4.json")
    pallet, orders, settings = load_problem(path, include_settings=True)
    state = _SearchState((), tuple(order.quantity for order in orders))
    o006_index = next(
        index for index, order in enumerate(orders) if order.order_id == "O006"
    )
    variants = _place_whole_order_task(
        (
            state,
            tuple(orders),
            o006_index,
            pallet,
            0.8,
            settings["box_gap"],
            settings["gripper"],
            True,
        )
    )
    state = next(
        variant
        for variant in variants
        if min(item.y for item in variant.pallets[0].placements) == 85
    )
    o002_index = next(
        index for index, order in enumerate(orders) if order.order_id == "O002"
    )
    state = _place_whole_order_greedily(
        state,
        orders,
        o002_index,
        pallet,
        0.8,
        settings["box_gap"],
        settings["gripper"],
        serial_pallets=True,
    )

    placements = state.pallets[0].placements
    o006 = [item for item in placements if item.order_id == "O006"]
    o002 = [item for item in placements if item.order_id == "O002"]
    assert {item.y for item in o006 if item.z == 0} == {85, 365, 645}
    assert all(item.support_ratio == pytest.approx(1.0) for item in o006)
    assert len([item for item in o002 if item.z == 680]) == 9
    assert {item.y for item in o002[:9]} == {55, 355, 655}
    assert min(item.support_ratio for item in o002[:9]) >= 0.8
    assert o002[9].z == 840


def test_horizontal_rotation_is_used_when_required() -> None:
    pallet = PalletSpec(300, 200, 100)
    result = optimize_packing(pallet, [Order("ROT", 200, 300, 100, 1)])
    placement = result.pallets[0].placements[0]
    assert (placement.length, placement.width) == (300, 200)
    assert placement.rotation_z_deg == 90


def test_overflow_automatically_creates_multiple_pallets() -> None:
    pallet = PalletSpec(200, 200, 100)
    result = optimize_packing(pallet, [Order("A", 200, 200, 100, 3)])
    assert result.pallet_count == 3
    assert [len(plan.placements) for plan in result.pallets] == [1, 1, 1]


def test_impossible_upright_box_is_rejected() -> None:
    with pytest.raises(ValueError, match="无法以正放姿态装入空垛"):
        optimize_packing(PalletSpec(200, 200, 200), [Order("TOO_BIG", 210, 210, 100, 1)])


def test_support_union_can_bridge_two_boxes() -> None:
    supports = [
        _placement(1, 0, 0, 0, 100, 100, 100),
        _placement(2, 100, 0, 0, 100, 100, 100),
    ]
    ratio, center_supported = calculate_support(0, 0, 100, 200, 100, supports)
    assert ratio == pytest.approx(1.0)
    assert center_supported


def test_eighty_percent_support_and_center_are_reported_separately() -> None:
    support = _placement(1, 0, 0, 0, 80, 100, 100)
    ratio, center_supported = calculate_support(0, 0, 100, 100, 100, [support])
    assert ratio == pytest.approx(0.8)
    assert center_supported


def test_horizontal_gap_is_enforced_between_boxes_on_the_same_level() -> None:
    result = optimize_packing(
        PalletSpec(410, 200, 100),
        [Order("A", 200, 200, 100, 2)],
        box_gap=10,
    )
    placements = sorted(result.pallets[0].placements, key=lambda item: item.x)
    assert result.pallet_count == 1
    assert placements[1].x - placements[0].right == pytest.approx(10)
    assert validate_result(result) == []


def test_gap_does_not_create_a_vertical_air_layer() -> None:
    result = optimize_packing(
        PalletSpec(200, 200, 200),
        [Order("A", 200, 200, 100, 2)],
        box_gap=10,
    )
    placements = sorted(result.pallets[0].placements, key=lambda item: item.z)
    assert [item.z for item in placements] == [0, 100]
    assert validate_result(result) == []


def test_gripper_vertical_approach_rejects_a_tall_neighbor() -> None:
    target = _placement(2, 0, 0, 0, 100, 100, 100)
    tall_neighbor = _placement(1, 110, 0, 0, 100, 100, 300)
    gripper = GripperSpec(300, 100, clearance=0, contact_height=50)
    assert not gripper_path_is_clear(target, [tall_neighbor], gripper)


def test_optimizer_places_small_box_before_tall_neighbor_for_gripper_access() -> None:
    result = optimize_packing(
        PalletSpec(210, 100, 300),
        [
            Order("SMALL", 100, 100, 100, 1),
            Order("TALL", 100, 100, 300, 1),
        ],
        box_gap=10,
        gripper=GripperSpec(300, 100, clearance=0, contact_height=50),
    )
    sequence = [item.order_id for item in result.pallets[0].placements]
    assert sequence == ["SMALL", "TALL"]
    assert validate_result(result) == []


def test_robot_access_risk_uses_local_height_and_multi_side_pressure() -> None:
    gripper = GripperSpec(100, 100, clearance=0, contact_height=0, body_height=60)
    target = _placement(5, 200, 200, 0, 100, 100, 100)
    mild_left = _placement(1, 90, 200, 0, 100, 100, 190)
    high_left = _placement(2, 90, 200, 0, 100, 100, 600)
    far_left = _placement(3, 0, 200, 0, 100, 100, 600)
    high_right = _placement(4, 310, 200, 0, 100, 100, 600)

    mild = _robot_body_access_risk(target, [mild_left], gripper)
    near = _robot_body_access_risk(target, [high_left], gripper)
    far = _robot_body_access_risk(target, [far_left], gripper)
    squeezed = _robot_body_access_risk(target, [high_left, high_right], gripper)

    assert mild < ROBOT_ACCESS_SAFE_RISK
    assert near > far > mild
    assert squeezed > near


def test_severe_robot_pressure_beats_small_height_saving_but_mild_risk_does_not() -> None:
    pallet = PalletSpec(400, 300, 1800)
    safe_box = replace(
        _placement(1, 0, 0, 800, 100, 100, 100), robot_access_risk=0.0
    )
    mild_lower_box = replace(
        _placement(1, 0, 0, 790, 100, 100, 100), robot_access_risk=1.4
    )
    severe_lower_box = replace(
        _placement(1, 0, 0, 790, 100, 100, 100), robot_access_risk=7.0
    )
    safe = _SearchState((_SearchPallet((safe_box,)),), ())
    mild_lower = _SearchState((_SearchPallet((mild_lower_box,)),), ())
    severe_lower = _SearchState((_SearchPallet((severe_lower_box,)),), ())

    assert _final_state_score(mild_lower, pallet) < _final_state_score(safe, pallet)
    assert _final_state_score(safe, pallet) < _final_state_score(severe_lower, pallet)


def test_compact_side_group_beats_weight_centered_but_fragmented_layer() -> None:
    pallet = PalletSpec(400, 200, 1000)
    compact = _SearchState(
        (_SearchPallet((_placement(1, 0, 0, 800, 100, 200, 100), _placement(2, 110, 0, 800, 100, 200, 100))),),
        (),
    )
    weight_centered = _SearchState(
        (_SearchPallet((_placement(1, 0, 0, 800, 100, 200, 100), _placement(2, 300, 0, 800, 100, 200, 100))),),
        (),
    )

    assert _final_state_score(compact, pallet) < _final_state_score(
        weight_centered, pallet
    )


def test_result_6_jointly_translates_six_box_layer_and_then_fills_low_void() -> None:
    pallet, orders, settings = load_problem(
        _optional_reported_result("packing_result_6.json"),
        include_settings=True,
    )
    state = _SearchState((), tuple(order.quantity for order in orders))
    o006_index = next(
        index for index, order in enumerate(orders) if order.order_id == "O006"
    )
    variants = _place_whole_order_task(
        (
            state,
            tuple(orders),
            o006_index,
            pallet,
            0.8,
            settings["box_gap"],
            settings["gripper"],
            True,
        )
    )
    state = next(
        variant
        for variant in variants
        if min(item.y for item in variant.pallets[0].placements) == 85
    )
    for order_id in ("O003", "O001", "O004"):
        order_index = next(
            index for index, order in enumerate(orders) if order.order_id == order_id
        )
        state = _place_whole_order_greedily(
            state,
            orders,
            order_index,
            pallet,
            0.8,
            settings["box_gap"],
            settings["gripper"],
            serial_pallets=True,
        )

    assert len(state.pallets) == 1
    plan = PalletPlan(1, list(state.pallets[0].placements))
    o001 = [item for item in plan.placements if item.order_id == "O001"]
    o004 = [item for item in plan.placements if item.order_id == "O004"]
    assert len(o001) == 6
    assert {item.z for item in o001} == {980}
    assert min(item.support_ratio for item in o001) >= 0.8
    assert max(item.top for item in o001) == 1100
    assert min(item.sequence for item in o004) == 27
    assert len([item for item in o004 if item.z == 980]) >= 2
    assert plan.maximum_backfill_depth >= 0
    assert plan.maximum_robot_access_risk < ROBOT_ACCESS_SAFE_RISK


def test_result_7_support_centred_low_anchor_survives_anchor_cap() -> None:
    path = _optional_reported_result("packing_result_7.json")
    data = json.loads(path.read_text(encoding="utf-8"))
    pallet, orders, settings = load_problem(path, include_settings=True)
    prior = tuple(
        _placement_from_export(item, pallet_id=1)
        for item in data["pallets"][0]["placements"]
        if item["sequence"] <= 18
    )
    order = next(item for item in orders if item.order_id == "O004")
    candidates = []
    for length, width, height, rotation in order.orientations():
        candidates.extend(
            _candidate_positions(
                0,
                _SearchPallet(prior),
                pallet,
                length,
                width,
                height,
                rotation,
                0.8,
                settings["box_gap"],
                48,
                settings["gripper"],
                order.order_id,
                order.quantity,
            )
        )

    best = min(candidates, key=lambda item: item.local_score)
    assert best.z == 360
    assert best.support_ratio == pytest.approx(1.0)
    assert best.x == pytest.approx(970)
    assert best.y == pytest.approx(390)


def test_result_7_wrap_compaction_moves_column_to_low_support_and_closes_gap() -> None:
    path = _optional_reported_result("packing_result_7.json")
    data = json.loads(path.read_text(encoding="utf-8"))
    pallet, orders, settings = load_problem(path, include_settings=True)
    original = [
        PalletPlan(
            int(plan["pallet_id"]),
            [
                _placement_from_export(item, pallet_id=int(plan["pallet_id"]))
                for item in plan["placements"]
            ],
        )
        for plan in data["pallets"]
    ]
    compacted = _compact_plans_for_wrap(
        original,
        pallet,
        0.8,
        settings["box_gap"],
        settings["gripper"],
    )
    before = {item.sequence: item for item in original[0].placements}
    after = {item.sequence: item for item in compacted[0].placements}

    assert all(after[index].origin == before[index].origin for index in range(1, 19))
    box4 = after[4]
    assert any(
        item.order_id == "O004"
        and item.z == box4.top
        and min(item.right, box4.right) - max(item.x, box4.x) > 0
        and min(item.front, box4.front) - max(item.y, box4.y) > 0
        for item in compacted[0].placements
    )
    assert max(
        item.robot_access_risk
        for item in compacted[0].placements
        if item.order_id == "O004"
    ) < ROBOT_ACCESS_SAFE_RISK
    second_after = {item.sequence: item for item in compacted[1].placements}
    assert second_after[29].x == pytest.approx(605)
    assert min(abs(second_after[29].y - value) for value in (225, 235)) <= 1e-6
    assert second_after[29].z == pytest.approx(1370)
    assert second_after[29].support_ratio == pytest.approx(0.9814814815)
    assert _plan_directional_restraint_score(
        compacted[0].placements, pallet, settings["box_gap"]
    ) < _plan_directional_restraint_score(
        original[0].placements, pallet, settings["box_gap"]
    )

    result = PackingResult(
        pallet=pallet,
        orders=orders,
        pallets=compacted,
        support_ratio_threshold=0.8,
        beam_width=12,
        box_gap=settings["box_gap"],
        placement_mode=settings["placement_mode"],
        gripper=settings["gripper"],
        worker_count=1,
    )
    assert validate_result(result) == []


def test_result_7_last_upper_box_bridges_two_supports_and_has_side_restraint() -> None:
    path = _optional_reported_result("packing_result_7.json")
    data = json.loads(path.read_text(encoding="utf-8"))
    pallet, orders, settings = load_problem(path, include_settings=True)
    prior = tuple(
        _placement_from_export(item, pallet_id=2)
        for item in data["pallets"][1]["placements"]
        if item["sequence"] <= 23
    )
    remaining = tuple(
        order.quantity - sum(item.order_id == order.order_id for item in prior)
        for order in orders
    )
    state = _SearchState((_SearchPallet(prior),), remaining)
    order_index = next(
        index for index, order in enumerate(orders) if order.order_id == "O003"
    )
    state = _place_whole_order_greedily(
        state,
        orders,
        order_index,
        pallet,
        0.8,
        settings["box_gap"],
        settings["gripper"],
        serial_pallets=True,
    )
    placement = state.pallets[0].placements[-1]
    assert placement.origin == pytest.approx((605, 225, 1370))
    assert (placement.length, placement.width) == (200, 540)
    assert placement.support_ratio == pytest.approx(0.9814814815)


def test_result_8_compaction_centres_boxes_inside_available_support_surfaces() -> None:
    path = _optional_reported_result("packing_result_8.json")
    data = json.loads(path.read_text(encoding="utf-8"))
    pallet, orders, settings = load_problem(path, include_settings=True)
    original = [
        PalletPlan(
            int(plan["pallet_id"]),
            [
                _placement_from_export(item, pallet_id=int(plan["pallet_id"]))
                for item in plan["placements"]
            ],
        )
        for plan in data["pallets"]
    ]
    compacted = _compact_plans_for_wrap(
        original,
        pallet,
        0.8,
        settings["box_gap"],
        settings["gripper"],
    )
    first_before = {item.sequence: item for item in original[0].placements}
    first_after = {item.sequence: item for item in compacted[0].placements}
    second_before = {item.sequence: item for item in original[1].placements}
    second_after = {item.sequence: item for item in compacted[1].placements}

    assert first_after[32].x > first_before[32].x
    assert first_after[32].support_ratio > first_before[32].support_ratio + 0.05
    assert first_after[35].x - first_before[35].x == pytest.approx(
        first_after[32].x - first_before[32].x
    )
    assert first_after[36].x >= first_before[36].x
    assert first_after[36].y > first_before[36].y
    assert first_after[36].support_ratio == pytest.approx(1.0)
    for sequence in (10, 11):
        assert second_after[sequence].y > second_before[sequence].y
        assert second_after[sequence].support_ratio > second_before[sequence].support_ratio
        assert second_after[sequence].support_ratio >= 0.85

    result = PackingResult(
        pallet=pallet,
        orders=orders,
        pallets=compacted,
        support_ratio_threshold=0.8,
        beam_width=12,
        box_gap=settings["box_gap"],
        placement_mode=settings["placement_mode"],
        gripper=settings["gripper"],
        worker_count=1,
    )
    assert validate_result(result) == []


def test_result_9_directional_restraint_moves_coupled_groups_and_rotates_tail_box() -> None:
    path = _optional_reported_result("packing_result_9.json")
    data = json.loads(path.read_text(encoding="utf-8"))
    pallet, orders, settings = load_problem(path, include_settings=True)
    original = [
        PalletPlan(
            int(plan["pallet_id"]),
            [
                _placement_from_export(item, pallet_id=int(plan["pallet_id"]))
                for item in plan["placements"]
            ],
        )
        for plan in data["pallets"]
    ]
    compacted = _compact_plans_for_wrap(
        original,
        pallet,
        0.8,
        settings["box_gap"],
        settings["gripper"],
    )
    compacted = _reschedule_contiguous_plans_bottom_up(
        compacted,
        0.8,
        settings["gripper"],
        pallet,
        settings["box_gap"],
    )
    first = {item.sequence: item for item in compacted[0].placements}
    second = {item.sequence: item for item in compacted[1].placements}

    original_first = {item.sequence: item for item in original[0].placements}
    assert first[31].x > original_first[31].x
    assert first[29].x - first[31].right == pytest.approx(settings["box_gap"])
    assert first[34].x == pytest.approx(first[31].x)
    assert first[36].x > original_first[36].x
    assert (first[39].length, first[39].width, first[39].rotation_z_deg) == (
        220,
        160,
        0,
    )
    assert first[39].x - first[35].right == pytest.approx(settings["box_gap"])
    assert first[39].x == pytest.approx(first[38].x)
    assert first[39].y == pytest.approx(first[38].y)
    assert first[39].z == pytest.approx(first[38].top)
    for sequence in (10, 11):
        assert second[sequence].y == pytest.approx(180)
        assert second[sequence].support_ratio >= 0.85
    assert second[15].y - second[10].front == pytest.approx(settings["box_gap"])
    assert second[16].y - second[11].front == pytest.approx(settings["box_gap"])

    result = PackingResult(
        pallet=pallet,
        orders=orders,
        pallets=compacted,
        support_ratio_threshold=0.8,
        beam_width=12,
        box_gap=settings["box_gap"],
        placement_mode=settings["placement_mode"],
        gripper=settings["gripper"],
        worker_count=1,
    )
    assert validate_result(result) == []


def test_ten_mm_internal_support_seam_is_ignored_only_for_ranking() -> None:
    supports = [
        _placement(1, 0, 0, 0, 100, 100, 100),
        _placement(2, 110, 0, 0, 100, 100, 100),
    ]
    item = _placement(3, 0, 0, 100, 210, 100, 100)
    actual, center_supported = calculate_support(
        item.x,
        item.y,
        item.z,
        item.length,
        item.width,
        supports,
    )

    assert actual == pytest.approx(200 / 210)
    assert center_supported is False
    assert _effective_support_ratio_with_gap(item, supports, 10) == pytest.approx(1.0)


def test_internal_support_seam_does_not_require_bottom_center_contact() -> None:
    supports = [
        _placement(1, 0, 0, 0, 100, 100, 100),
        _placement(2, 110, 0, 0, 100, 100, 100),
    ]
    bridge = _placement(3, 0, 0, 100, 210, 100, 100)

    refreshed = _refresh_fixed_plan_geometry(
        1,
        [*supports, bridge],
        PalletSpec(210, 100, 300),
        0.90,
        10,
        GripperSpec(50, 50, 0, 0, 10),
    )

    assert refreshed is not None
    assert refreshed.placements[-1].support_ratio == pytest.approx(200 / 210)


def test_load_path_support_propagates_a_lower_overhang_to_upper_boxes() -> None:
    base = _placement(1, 0, 0, 0, 100, 100, 100)
    middle = replace(
        _placement(2, 0, 0, 100, 120, 100, 100),
        support_ratio=100 / 120,
        load_path_support_ratio=100 / 120,
    )

    direct, center_supported = calculate_support(
        0, 0, 200, 120, 100, [base, middle]
    )
    load_path = calculate_load_path_support(
        0, 0, 200, 120, 100, [base, middle]
    )

    assert center_supported is True
    assert direct == pytest.approx(1.0)
    assert load_path == pytest.approx(100 / 120)


def test_same_order_support_component_excludes_later_foreign_specification() -> None:
    base = replace(_placement(1, 0, 0, 0, 200, 100, 100), order_id="BASE")
    root = replace(_placement(2, 0, 0, 100, 200, 100, 100), order_id="A")
    same_order_child = replace(
        _placement(3, 0, 0, 200, 200, 100, 100), order_id="A"
    )
    foreign_child = replace(
        _placement(4, 0, 0, 300, 200, 100, 100), order_id="B"
    )

    component = _same_order_support_descendant_sequences(
        root,
        [base, root, same_order_child, foreign_child],
    )

    assert component == {2, 3}


def test_wrap_compaction_accepts_small_alignment_with_meaningful_support_gain() -> None:
    pallet = PalletSpec(1000, 1000, 1000)
    gripper = GripperSpec(200, 150, 0, 0)
    base = _placement(1, 0, 0, 0, 350, 290, 100)
    overhanging = _placement(2, 0, 20, 100, 350, 290, 100)
    original = PalletPlan(1, [base, overhanging])

    compacted = _compact_plans_for_wrap(
        [original], pallet, 0.8, 20, gripper
    )[0]
    moved = {item.sequence: item for item in compacted.placements}[2]

    assert moved.y == pytest.approx(0)
    assert moved.support_ratio == pytest.approx(1.0)


def test_wrap_compaction_closes_persistent_upper_aisle_as_rigid_group() -> None:
    """Regression for pallet 4 of order 20260803005."""
    pallet = PalletSpec(1350, 1150, 1000)
    gripper = GripperSpec(300, 200, 10, 50)
    placements: list[Placement] = []
    box_indices: dict[str, int] = {}

    def add(
        sequence: int,
        x: float,
        y: float,
        z: float,
        length: float,
        width: float,
        height: float,
        order_id: str,
    ) -> None:
        box_indices[order_id] = box_indices.get(order_id, 0) + 1
        placements.append(
            replace(
                _placement(sequence, x, y, z, length, width, height),
                order_id=order_id,
                box_index=box_indices[order_id],
            )
        )

    add(1, 0, 65, 0, 330, 500, 225, "LEFT_BASE")
    add(2, 0, 585, 0, 330, 500, 225, "LEFT_BASE")
    sequence = 3
    for y in (115, 585):
        for x in (350, 685, 1020):
            add(sequence, x, y, 0, 315, 450, 220, "RIGHT_BASE")
            sequence += 1
    for y in (65, 585):
        for x in (670, 1020):
            add(sequence, x, y, 220, 330, 500, 225, "RIGHT_STACK")
            sequence += 1
    for y in (65, 585):
        add(sequence, 0, y, 225, 330, 500, 225, "LEFT_STACK")
        sequence += 1
    for y in (65, 585):
        for x in (670, 1020):
            add(sequence, x, y, 445, 330, 500, 225, "RIGHT_TOP")
            sequence += 1
    for y in (65, 585):
        add(sequence, 0, y, 450, 330, 500, 225, "LEFT_TOP")
        sequence += 1

    original = _refresh_fixed_plan_geometry(
        1,
        placements,
        pallet,
        0.8,
        20,
        gripper,
    )
    assert original is not None
    compacted = _compact_plans_for_wrap(
        [original], pallet, 0.8, 20, gripper
    )[0]
    before = {item.sequence: item for item in original.placements}
    after = {item.sequence: item for item in compacted.placements}

    assert after[9].x - after[13].right == pytest.approx(20)
    assert after[9].x - before[9].x == pytest.approx(-320)
    for sequence in (9, 10, 11, 12, 15, 16, 17, 18):
        assert after[sequence].x - before[sequence].x == pytest.approx(-320)
        assert after[sequence].support_ratio >= 0.83
        assert after[sequence].load_path_support_ratio >= 0.83
    for sequence in (13, 14, 19, 20):
        assert after[sequence].origin == before[sequence].origin

    result = PackingResult(
        pallet=pallet,
        orders=[
            Order("LEFT_BASE", 330, 500, 225, 2),
            Order("RIGHT_BASE", 315, 450, 220, 6),
            Order("RIGHT_STACK", 330, 500, 225, 4),
            Order("LEFT_STACK", 330, 500, 225, 2),
            Order("RIGHT_TOP", 330, 500, 225, 4),
            Order("LEFT_TOP", 330, 500, 225, 2),
        ],
        pallets=[compacted],
        support_ratio_threshold=0.8,
        beam_width=12,
        box_gap=20,
        gripper=gripper,
        worker_count=1,
    )
    assert validate_result(result) == []


def test_wrap_score_uses_support_inside_same_robot_risk_band() -> None:
    pallet = PalletSpec(1000, 1000, 1000)
    base = _placement(1, 0, 0, 0, 300, 300, 100)
    overhanging = replace(
        _placement(2, 50, 0, 100, 300, 300, 100),
        robot_access_risk=2.1,
    )
    supported = replace(
        _placement(2, 0, 0, 100, 300, 300, 100),
        robot_access_risk=2.3,
    )

    current = PalletPlan(1, [base, overhanging])
    improved = PalletPlan(1, [base, supported])

    assert _wrap_plan_score(improved, pallet, 20) < _wrap_plan_score(
        current, pallet, 20
    )


def test_result_10_uses_safe_support_inset_without_shifting_pressured_group() -> None:
    path = _optional_reported_result("packing_result_10.json")
    data = json.loads(path.read_text(encoding="utf-8"))
    pallet, orders, settings = load_problem(path, include_settings=True)
    original = PalletPlan(
        1,
        [
            _placement_from_export(item, pallet_id=1)
            for item in data["pallets"][0]["placements"]
        ],
    )
    compacted = _compact_plans_for_wrap(
        [original], pallet, 0.8, settings["box_gap"], settings["gripper"]
    )
    before = {item.sequence: item for item in original.placements}
    after = {item.sequence: item for item in compacted[0].placements}

    assert [after[index].y for index in range(21, 26)] == [
        before[index].y for index in range(21, 26)
    ]
    assert after[27].y == pytest.approx(before[27].y - settings["box_gap"])
    assert after[27].support_ratio == pytest.approx(190 / 220)
    assert after[27].robot_access_risk < ROBOT_ACCESS_SAFE_RISK

    group: set[int] = set()
    for index in range(21, 26):
        group.update(
            _support_descendant_sequences(before[index], original.placements)
        )
    pressured = _refresh_fixed_plan_geometry(
        1,
        [
            replace(item, y=item.y + settings["box_gap"] + 1)
            if item.sequence in group
            else item
            for item in original.placements
        ],
        pallet,
        0.8,
        settings["box_gap"],
        settings["gripper"],
    )
    assert pressured is not None
    assert pressured.maximum_robot_access_risk > ROBOT_ACCESS_SAFE_RISK

    result = PackingResult(
        pallet=pallet,
        orders=orders,
        pallets=compacted,
        support_ratio_threshold=0.8,
        beam_width=12,
        box_gap=settings["box_gap"],
        placement_mode=settings["placement_mode"],
        gripper=settings["gripper"],
        worker_count=1,
    )
    assert validate_result(result) == []


def test_gripper_envelope_rotates_with_the_box() -> None:
    placement = _placement(1, 100, 200, 0, 200, 300, 100)
    rotated = Placement(**{**placement.__dict__, "rotation_z_deg": 90})
    envelope = GripperSpec(500, 300, clearance=10).approach_envelope(rotated)
    assert envelope[3:] == pytest.approx((320, 520))


def test_tool_safety_envelope_tracks_gripper_inside_a_larger_box() -> None:
    placement = _placement(1, 0, 0, 0, 600, 500, 100)
    small = GripperSpec(300, 200, clearance=10)
    large = GripperSpec(400, 250, clearance=10)

    # 碰撞用联合包络仍由较大的纸箱外廓决定。
    assert small.approach_envelope(placement)[3:] == pytest.approx((600, 500))
    assert large.approach_envelope(placement)[3:] == pytest.approx((600, 500))
    # 红色虚线使用夹具自身安全外廓，因此长宽输入变化一定可见。
    assert small.tool_safety_envelope(placement)[3:] == pytest.approx((320, 220))
    assert large.tool_safety_envelope(placement)[3:] == pytest.approx((420, 270))


def test_contiguous_mode_keeps_every_order_in_one_global_uninterrupted_run() -> None:
    orders = [
        Order("A", 200, 200, 100, 3),
        Order("B", 100, 200, 100, 3),
        Order("C", 100, 100, 100, 3),
    ]
    result = optimize_packing(
        PalletSpec(500, 400, 400),
        orders,
        box_gap=10,
        placement_mode=CONTIGUOUS_MODE,
    )
    sequence = [
        item.order_id
        for plan in result.pallets
        for item in sorted(plan.placements, key=lambda value: value.sequence)
    ]
    compressed = [
        value
        for index, value in enumerate(sequence)
        if index == 0 or sequence[index - 1] != value
    ]
    assert len(compressed) == len(set(compressed))
    assert validate_result(result) == []


@pytest.mark.parametrize("seed", [1, 7, 19])
def test_randomized_results_satisfy_all_geometry_invariants(seed: int) -> None:
    ranges = {
        "length": (100, 240),
        "width": (100, 220),
        "height": (80, 180),
        "quantity": (1, 4),
    }
    orders = generate_orders(seed, 4, ranges)
    result = optimize_packing(PalletSpec(500, 400, 500), orders)
    assert result.box_count == sum(order.quantity for order in orders)
    assert validate_result(result) == []


def test_same_input_has_same_geometry_and_sequence() -> None:
    pallet = PalletSpec(500, 400, 400)
    orders = [Order("A", 250, 200, 100, 4), Order("B", 200, 150, 120, 3)]
    first = optimize_packing(pallet, orders).to_dict()
    second = optimize_packing(pallet, orders).to_dict()
    first["metrics"].pop("runtime_seconds")
    second["metrics"].pop("runtime_seconds")
    assert first == second


def test_optimization_can_be_cancelled_between_search_steps() -> None:
    with pytest.raises(OptimizationCancelled, match="已取消"):
        optimize_packing(
            PalletSpec(500, 400, 400),
            [Order("A", 200, 200, 100, 3)],
            cancel_check=lambda: True,
        )


def test_progress_is_monotonic_and_reaches_full_only_after_postprocessing() -> None:
    events: list[tuple[int, int]] = []
    result = optimize_packing(
        PalletSpec(500, 400, 400),
        [Order("A", 200, 200, 100, 3), Order("B", 100, 200, 100, 3)],
        progress_callback=lambda done, total: events.append((done, total)),
    )

    assert result.box_count == 6
    assert events[-1] == (6, 6)
    assert [done for done, _total in events] == sorted(
        done for done, _total in events
    )
    assert all(done < total for done, total in events[:-1])


def test_multi_process_search_is_safe_from_gui_style_worker_thread() -> None:
    ranges = {
        "length": (160, 300),
        "width": (120, 260),
        "height": (80, 180),
        "quantity": (6, 6),
    }
    orders = generate_orders(9, 5, ranges)
    with ThreadPoolExecutor(max_workers=1) as executor:
        result = executor.submit(
            optimize_packing,
            PalletSpec(700, 500, 700),
            orders,
            0.8,
            12,
            10,
            CONTIGUOUS_MODE,
            GripperSpec(400, 300, 10, 50),
            2,
        ).result(timeout=60)
    serial = optimize_packing(
        PalletSpec(700, 500, 700),
        orders,
        0.8,
        12,
        10,
        CONTIGUOUS_MODE,
        GripperSpec(400, 300, 10, 50),
        1,
    )
    parallel_geometry = result.to_dict()
    serial_geometry = serial.to_dict()
    for data in (parallel_geometry, serial_geometry):
        data["metrics"].pop("runtime_seconds")
        data["settings"].pop("worker_count")
        # Provenance intentionally includes the actual effective worker count.
        data["quality"].pop("effective_settings_sha256")
        data["quality"].pop("effective_input_sha256")
    assert result.worker_count == 2
    assert parallel_geometry == serial_geometry
    assert validate_result(result) == []


def test_problem_and_result_json_round_trip(tmp_path) -> None:
    pallet = PalletSpec(400, 300, 200)
    orders = [
        Order("A", 200, 150, 100, 4),
        Order("B", 100, 150, 100, 2),
    ]
    problem_path = tmp_path / "orders.json"
    save_problem(
        problem_path,
        pallet,
        orders,
        box_gap=12,
        placement_mode=CONTIGUOUS_MODE,
        gripper=GripperSpec(450, 320, 8, 40),
        worker_count=3,
    )
    loaded_pallet, loaded_orders = load_problem(problem_path)
    assert loaded_pallet == pallet
    assert loaded_orders == orders
    _loaded_pallet, _loaded_orders, settings = load_problem(problem_path, include_settings=True)
    assert settings == {
        "box_gap": 12.0,
        "placement_mode": CONTIGUOUS_MODE,
        "gripper": GripperSpec(450, 320, 8, 40),
        "worker_count": 3,
    }

    result = optimize_packing(loaded_pallet, loaded_orders)
    result_path = tmp_path / "result.json"
    export_result(result, result_path)
    exported = json.loads(result_path.read_text(encoding="utf-8"))
    assert exported["metrics"]["box_count"] == 6
    assert exported["settings"]["box_gap"] == 10
    assert exported["settings"]["placement_mode"] == CONTIGUOUS_MODE
    assert exported["settings"]["gripper"]["length"] == 500
    assert "gripper_approach_envelope" in exported["pallets"][0]["placements"][0]
    assert set(exported["orders"][0]) == {
        "order_id",
        "length",
        "width",
        "height",
        "quantity",
    }
    assert "maximum_backfill_depth" in exported["pallets"][0]
    assert "maximum_robot_access_risk" in exported["pallets"][0]
    assert "interlock_score" in exported["pallets"][0]["placements"][0]
    assert "robot_access_risk" in exported["pallets"][0]["placements"][0]
    assert exported["pallets"][0]["placements"][0]["origin"] == pytest.approx(
        result.pallets[0].placements[0].origin,abs=1e-6)
    first_placement = exported["pallets"][0]["placements"][0]
    assert first_placement["top_center"][2] == first_placement["size"][2]
    assert first_placement["bottom_center"][2] == first_placement["origin"][2]
    assert first_placement["placement_pose"][:3] == first_placement["top_center"]
    assert first_placement["placement_pose"][3:] == [
        0,
        0,
        first_placement["rotation_z_deg"],
    ]
    assert first_placement["suction_pose"] == first_placement["placement_pose"]


@pytest.mark.parametrize(
    "legacy_mode",
    ["limited_interleaved", "interleaved", "cross_pallet", "full_interleaved"],
)
def test_legacy_interleaved_json_value_is_migrated(tmp_path, legacy_mode: str) -> None:
    path = tmp_path / "legacy.json"
    path.write_text(
        json.dumps(
            {
                "pallet": {"length": 400, "width": 300, "max_height": 200},
                "orders": [
                    {
                        "order_id": "A",
                        "length": 200,
                        "width": 150,
                        "height": 100,
                        "quantity": 1,
                    }
                ],
                "settings": {"box_gap": 10, "placement_mode": legacy_mode},
            }
        ),
        encoding="utf-8",
    )
    _pallet, _orders, settings = load_problem(path, include_settings=True)
    assert settings["placement_mode"] == CONTIGUOUS_MODE


def test_delivery_batches_expand_to_placement_order() -> None:
    pallet = PalletSpec(500, 400, 300)
    orders = [Order("A", 250, 200, 100, 3), Order("B", 200, 200, 100, 3)]
    result = optimize_packing(pallet, orders)
    for plan in result.pallets:
        expanded = [
            batch.order_id
            for batch in plan.delivery_batches
            for _ in range(batch.quantity)
        ]
        expected = [
            placement.order_id
            for placement in sorted(plan.placements, key=lambda item: item.sequence)
        ]
        assert expanded == expected
    global_expanded = [
        batch.order_id
        for batch in result.delivery_batches
        for _ in range(batch.quantity)
    ]
    global_expected = [
        placement.order_id
        for plan in result.pallets
        for placement in sorted(plan.placements, key=lambda item: item.sequence)
    ]
    assert global_expanded == global_expected


def test_qtquick3d_scene_batches_all_boxes_into_one_instance_table() -> None:
    result = optimize_packing(PalletSpec(400, 300, 200), [Order("A", 200, 150, 100, 4)])
    payload = build_scene_payload(result)
    xml = build_instance_xml(payload["boxes"])
    instance_table = ElementTree.fromstring(xml)

    assert len(payload["boxes"]) == 4
    assert len(instance_table.findall("Instance")) == 4
    assert payload["boxes"][0]["positionY"] == pytest.approx(50)


def test_qtquick3d_payload_uses_parameterized_gripper_model() -> None:
    result = optimize_packing(
        PalletSpec(400, 300, 200),
        [Order("A", 200, 150, 100, 2)],
        gripper=GripperSpec(300, 240, 10, 40, 70),
    )
    box = build_scene_payload(result)["boxes"][0]
    placement = result.pallets[0].placements[0]
    tool_length, tool_width = result.gripper.oriented_size(placement.rotation_z_deg)

    assert box["gripperScaleX"] * 100 == pytest.approx(tool_length)
    assert box["gripperScaleZ"] * 100 == pytest.approx(tool_width)
    assert box["gripperScaleY"] * 100 == pytest.approx(result.gripper.body_height)
    assert box["contactHeight"] == pytest.approx(result.gripper.contact_height)


def test_qtquick3d_payload_maps_transition_pose_and_path() -> None:
    placement = Placement(
        pallet_id=1,
        sequence=1,
        order_id="A",
        box_index=1,
        x=100,
        y=120,
        z=0,
        length=200,
        width=150,
        height=100,
        rotation_z_deg=0,
        support_ratio=1.0,
        transition_pose_value=(260, 275, 300, 0, 0, 0),
    )
    result = PackingResult(
        pallet=PalletSpec(700, 500, 600),
        orders=[Order("A", 200, 150, 100, 1)],
        pallets=[PalletPlan(1, [placement])],
    )

    box = build_scene_payload(result)["boxes"][0]
    _, envelope_y, _, _, envelope_width = result.gripper.tool_safety_envelope(
        placement
    )

    # Algorithm +Y (front to back) must become scene -Z, otherwise the viewer
    # mirrors the right-handed pallet frame.
    assert box["positionZ"] == pytest.approx(55)
    assert box["gripperPositionZ"] == pytest.approx(55)
    assert box["envelopePositionZ"] == pytest.approx(
        250 - (envelope_y + envelope_width / 2)
    )
    assert (box["transitionPositionX"], box["transitionPositionY"],
            box["transitionPositionZ"]) == pytest.approx((-90, 250, -25))
    assert (box["transitionPoseX"], box["transitionPoseY"],
            box["transitionPoseZ"]) == pytest.approx((-90, 300, -25))
    assert (box["placementPoseX"], box["placementPoseY"],
            box["placementPoseZ"]) == pytest.approx((-150, 100, 55))
    assert (box["pathMidpointX"], box["pathMidpointY"],
            box["pathMidpointZ"]) == pytest.approx((-120, 200, 15))
    assert box["pathLength"] == pytest.approx(math.sqrt(50000))
    assert box["hasTransitionPath"] is True
    quaternion_norm = math.sqrt(
        box["pathRotationScalar"] ** 2
        + box["pathRotationX"] ** 2
        + box["pathRotationY"] ** 2
        + box["pathRotationZ"] ** 2
    )
    assert quaternion_norm == pytest.approx(1.0)


def test_qtquick3d_payload_hides_missing_transition_path() -> None:
    result = optimize_packing(
        PalletSpec(400, 300, 200), [Order("A", 200, 150, 100, 1)]
    )
    placement = result.pallets[0].placements[0]
    legacy = replace(placement, transition_pose_value=None)
    result.pallets[0].placements[0] = legacy

    box = build_scene_payload(result)["boxes"][0]

    assert box["hasTransitionPath"] is False
    assert box["pathLength"] == pytest.approx(0.0)


def test_qtquick3d_envelope_uses_live_gripper_dimensions() -> None:
    result = optimize_packing(
        PalletSpec(800, 700, 300),
        [Order("A", 600, 500, 100, 1)],
        gripper=GripperSpec(300, 200, 10, 40),
    )
    placement = result.pallets[0].placements[0]
    tool_length, tool_width = result.gripper.oriented_size(placement.rotation_z_deg)
    box = build_scene_payload(result)["boxes"][0]

    assert box["envelopeScaleX"] * 100 == pytest.approx(
        tool_length + 2 * result.gripper.clearance
    )
    assert box["envelopeScaleZ"] * 100 == pytest.approx(
        tool_width + 2 * result.gripper.clearance
    )


def _placement_from_export(item: dict, pallet_id: int) -> Placement:
    return Placement(
        pallet_id=pallet_id,
        sequence=int(item["sequence"]),
        order_id=str(item["order_id"]),
        box_index=int(item["box_index"]),
        x=float(item["origin"][0]),
        y=float(item["origin"][1]),
        z=float(item["origin"][2]),
        length=float(item["size"][0]),
        width=float(item["size"][1]),
        height=float(item["size"][2]),
        rotation_z_deg=int(item["rotation_z_deg"]),
        support_ratio=float(item["support_ratio"]),
        interlock_score=float(item.get("interlock_score", 0.0)),
        robot_access_risk=float(item.get("robot_access_risk", 0.0)),
        load_path_support_ratio=float(
            item.get("load_path_support_ratio", item["support_ratio"])
        ),
    )


def _placement(
    sequence: int,
    x: float,
    y: float,
    z: float,
    length: float,
    width: float,
    height: float,
) -> Placement:
    return Placement(
        pallet_id=1,
        sequence=sequence,
        order_id="S",
        box_index=sequence,
        x=x,
        y=y,
        z=z,
        length=length,
        width=width,
        height=height,
        rotation_z_deg=0,
        support_ratio=1.0,
    )
