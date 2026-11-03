from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest

from palletizing_algorithm import (
    GripperSpec,
    Order,
    PalletSpec,
    Placement,
    PlanningSettings,
    analyze_order,
    plan_order,
    result_to_contract,
    validate_result,
)
from palletizing_algorithm.approach import ApproachSettings, transition_candidates
from palletizing_algorithm.packing import _projection_extreme_points


def test_algorithm_package_has_no_gui_or_host_imports() -> None:
    package = Path(__file__).resolve().parents[1] / "algorithm" / "src" / "palletizing_algorithm"
    forbidden = {"PySide6", "matplotlib", "pallet_host", "palletizing_viewer"}
    for source in package.glob("*.py"):
        tree = ast.parse(source.read_text(encoding="utf-8"), filename=str(source))
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".")[0])
        assert forbidden.isdisjoint(imported), "{}导入了{}".format(source.name, forbidden & imported)


def test_v3_defaults_and_full_layer_analysis() -> None:
    settings = PlanningSettings()
    assert settings.support_ratio == 0.90
    assert settings.box_gap == 10.0
    assert settings.full_layer_coverage_threshold == 0.90
    assert settings.squeeze_risk_clearance == 30.0
    assert settings.time_limit_seconds is None
    assert settings.max_search_nodes is None
    assert 1 <= settings.worker_count <= 4
    assert settings.compaction_mode == "adaptive"
    assert settings.search_strategy == "hybrid"
    analysis = analyze_order(
        PalletSpec(1000, 1000, 1800),
        [Order("A", 500, 500, 200, 4)],
        box_gap=0,
    )[0]
    assert analysis.max_boxes_per_layer == 4
    assert analysis.coverage_ratio == 1.0
    assert analysis.eligible_foundation

    low_quantity = analyze_order(
        PalletSpec(1000, 800, 1800),
        [Order("TAIL", 300, 200, 180, 2)],
        box_gap=10,
    )[0]
    assert low_quantity.max_boxes_per_layer == 10
    assert not low_quantity.eligible_foundation


def test_diagnostics_report_candidate_rejection_and_stage_timings() -> None:
    result = plan_order(
        PalletSpec(600, 500, 800),
        [Order("A", 200, 150, 120, 4)],
        settings=PlanningSettings(
            worker_count=1,
            max_search_nodes=1,
            collect_diagnostics=True,
        ),
        gripper=GripperSpec(120, 100, 5, 20, 30),
    )

    diagnostics = result.planning_diagnostics
    assert diagnostics is not None
    counters = diagnostics["counters"]
    assert (
        counters.get("anchors_generated", 0)
        + counters.get("sku_block_patterns_generated", 0)
        > 0
    )
    assert counters.get("sku_blocks_committed", 0) > 0
    assert diagnostics["stage_seconds"]["baseline"] >= 0
    assert diagnostics["stage_seconds"]["final_validation"] >= 0


def test_projection_extreme_points_slide_edge_seeds_to_free_boundaries() -> None:
    placed = Placement(
        pallet_id=1,
        sequence=1,
        order_id="A",
        box_index=1,
        x=100,
        y=100,
        z=0,
        length=100,
        width=100,
        height=100,
        rotation_z_deg=0,
        support_ratio=1.0,
    )

    points = _projection_extreme_points(
        [placed], 80, 80, PalletSpec(500, 400, 800), 10
    )

    assert (210.0, 0.0) in points
    assert (0.0, 210.0) in points


def test_transition_candidate_formulas_and_orientation() -> None:
    placement = Placement(
        pallet_id=1,
        sequence=1,
        order_id="A",
        box_index=0,
        x=100,
        y=200,
        z=0,
        length=300,
        width=400,
        height=250,
        rotation_z_deg=90,
        support_ratio=1.0,
    )
    candidates = transition_candidates(placement, ApproachSettings())
    assert len(candidates) == 9
    placement_pose = placement.placement_pose
    assert candidates[0][:3] == (placement_pose[0], placement_pose[1], placement_pose[2] + 300)
    assert {round(item[0] - placement_pose[0]) for item in candidates} == {-240, 0, 240}
    assert {round(item[1] - placement_pose[1]) for item in candidates} == {-320, 0, 320}
    assert all(item[3:] == tuple(float(value) for value in placement_pose[3:]) for item in candidates)


def test_budget_returns_complete_valid_incumbent_and_public_contract() -> None:
    result = plan_order(
        PalletSpec(800, 600, 1200),
        [Order("B", 260, 180, 150, 3), Order("A", 300, 200, 180, 4)],
        settings=PlanningSettings(max_search_nodes=1, box_gap=10),
        gripper=GripperSpec(200, 160, 5, 30, 50),
    )
    assert result.termination_reason == "node_limit"
    assert result.box_count == 7
    assert validate_result(result) == []
    sku_runs = []
    for pallet in result.pallets:
        for placement in sorted(pallet.placements, key=lambda item: item.sequence):
            if not sku_runs or sku_runs[-1] != placement.order_id:
                sku_runs.append(placement.order_id)
    assert len(sku_runs) == len(set(sku_runs))
    payload = result_to_contract(result, request_id="r1", task_id="t1")
    assert payload["termination"]["budget_limited"] is True
    assert payload["request_id"] == "r1"
    assert all(
        "suction_pose" not in placement
        for pallet in payload["pallets"]
        for placement in pallet["placements"]
    )
    for pallet in payload["pallets"]:
        assert len(pallet["volume_center_xy"]) == 2
        assert pallet["horizontal_volume_balance"] >= 0
        for placement in pallet["placements"]:
            assert len(placement["transition_pose"]) == 6
            assert placement["transition_pose"][3:] == placement["placement_pose"][3:]


def test_time_budget_returns_complete_valid_incumbent() -> None:
    result = plan_order(
        PalletSpec(800, 600, 1200),
        [Order("A", 240, 180, 150, 8)],
        settings=PlanningSettings(time_limit_seconds=1e-9),
    )
    assert result.termination_reason == "time_limit"
    assert result.box_count == 8
    assert validate_result(result) == []


def test_public_contract_matches_json_schema() -> None:
    jsonschema = pytest.importorskip("jsonschema")
    if not hasattr(jsonschema, "Draft202012Validator"):
        pytest.skip("当前测试解释器的jsonschema版本不支持Draft 2020-12。")
    result = plan_order(
        PalletSpec(600, 500, 800),
        [Order("A", 200, 150, 120, 2)],
        settings=PlanningSettings(max_search_nodes=1),
    )
    payload = result_to_contract(result, request_id="schema-r", task_id="schema-t")
    schema_path = Path(__file__).resolve().parents[1] / "docs" / "schemas" / "plan-result.schema.json"
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    jsonschema.Draft202012Validator(schema).validate(payload)


def test_planning_is_deterministic_except_runtime() -> None:
    args = (
        PalletSpec(700, 500, 1000),
        [Order("A", 250, 180, 150, 4), Order("B", 200, 150, 120, 3)],
    )
    left = result_to_contract(plan_order(*args))
    right = result_to_contract(plan_order(*args))
    left["termination"].pop("runtime_seconds", None)
    right["termination"].pop("runtime_seconds", None)
    left["metrics"].pop("runtime_seconds", None)
    right["metrics"].pop("runtime_seconds", None)
    assert left == right
