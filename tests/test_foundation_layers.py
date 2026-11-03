from collections import Counter
from dataclasses import replace

import pytest

from palletizing_algorithm import (Order, PalletSpec, GripperSpec, PlanningSettings,
                                  analyze_order, generate_sku_layer_blocks,
                                  plan_order, validate_result, result_to_contract)
from palletizing_algorithm.analysis import foundation_rules
from palletizing_algorithm import packing as p
from palletizing_viewer.result_adapter import packing_result_from_contract

PALLET = PalletSpec(1300, 1100, 1500)
GRIPPER = GripperSpec(180, 150, 5, 30, 40)


@pytest.mark.parametrize("quantity,priority,layers,remainder", [
    (6, "none", 0, 6), (7, "full_layers", 1, 0), (14, "full_layers", 2, 0),
    (21, "full_layers", 3, 0), (10, "with_remainder", 1, 3),
    (20, "with_remainder", 2, 6), (12, "with_remainder", 1, 5),
])
def test_capacity_is_not_reduced_to_manufacture_divisibility(quantity, priority, layers, remainder):
    row = analyze_order(PALLET, [Order("A", 500, 330, 225, quantity)],
                        box_gap=0, coverage_threshold=.8)[0]
    assert (row.max_boxes_per_layer, row.foundation_priority, row.full_layers, row.remainder) == (
        7, priority, layers, remainder)
    assert row.coverage_ratio == pytest.approx(7*500*330/(1300*1100))


def test_group_analysis_uses_combined_quantity_but_keeps_original_skus():
    orders = [Order("A", 500, 330, 225, 6), Order("B", 500, 330, 225, 8),
              Order("C", 500, 330, 226, 3)]
    rows = analyze_order(PALLET, orders, coverage_threshold=.8)
    assert [x.quantity for x in rows] == [6, 8, 3]
    for row in rows[:2]:
        assert row.group_members == ("A", "B")
        assert row.group_quantity == 14
        assert row.foundation_priority == "full_layers"
        assert row.full_layers == 2 and row.remainder == 0
    assert rows[2].foundation_priority == "none"
    assert len(foundation_rules(rows)) == 1
    assert not any(x.eligible_foundation for x in analyze_order(PALLET, orders, coverage_threshold=.9))


@pytest.mark.parametrize("quantity,expected", [(14, [7,7]), (20, [7,7,6])])
def test_actual_maximum_layers_are_constructed_and_batch_safe(quantity, expected):
    orders = [Order("A", 500, 330, 225, 6), Order("B", 500, 330, 225, quantity-6)]
    result = plan_order(PALLET, orders, gripper=GRIPPER,
                        settings=PlanningSettings(worker_count=1, box_gap=0,
                                                  full_layer_coverage_threshold=.8))
    assert validate_result(result) == []
    assert result.pallet_count == 1
    assert list(Counter(x.z for x in result.pallets[0].placements).values()) == expected
    assert {x.rotation_z_deg for x in result.pallets[0].placements if x.z == 0} == {0,90}
    assert result.sku_layer_analysis[0]["realized_complete_layers"] == 2
    restored = packing_result_from_contract(result_to_contract(result))
    assert restored.sku_layer_analysis == result.sku_layer_analysis
    assert validate_result(restored) == []


def test_full_layers_can_start_on_another_sku_platform():
    orders = [Order("BASE", 650, 550, 150, 4), Order("UPPER", 500, 330, 225, 7)]
    result = plan_order(PALLET, orders, gripper=GRIPPER,
                        settings=PlanningSettings(worker_count=1, box_gap=0,
                                                  full_layer_coverage_threshold=.8))
    assert validate_result(result) == []
    assert result.pallet_count == 1
    upper = [x for x in result.pallets[0].placements if x.order_id == "UPPER"]
    assert len(upper) == 7 and {x.z for x in upper} == {150}
    assert min(x.support_ratio for x in upper) == 1


def test_ring_has_real_hole_and_increases_capacity_with_nonzero_gap():
    pallet = PalletSpec(1000,1000,1000)
    order = Order("R",600,390,200,8)
    row = analyze_order(pallet,[order],box_gap=10,coverage_threshold=.9)[0]
    assert row.max_boxes_per_layer == 4
    assert row.layout_kind.startswith("ring")
    assert row.coverage_ratio == pytest.approx(.936)
    result = plan_order(pallet,[order],gripper=GRIPPER,
                        settings=PlanningSettings(worker_count=1,box_gap=10))
    assert validate_result(result) == []
    assert result.pallet_count == 1 and result.pallets[0].used_height == 400
    bottom = p._SearchPallet(tuple(x for x in result.pallets[0].placements if x.z == 0))
    support, _ = p._calculate_support_from_geometry(450,450,200,100,100,bottom.geometry)
    assert support == 0  # Ring bounds are not a solid support rectangle.


def test_foundation_score_counts_actual_layers_not_just_first_sku():
    order = Order("A",500,330,225,14)
    rules = foundation_rules(analyze_order(PALLET,[order],box_gap=0,coverage_threshold=.8))
    patterns = generate_sku_layer_blocks(PALLET,order,box_gap=0)
    states = []
    for capacity in (7,6):
        pattern = next(x for x in patterns if x.box_count == capacity)
        placements = []
        for index in range(14):
            slot = pattern.slots[index % capacity]
            length,width = (500,330) if slot.rotation_z_deg == 0 else (330,500)
            placements.append(p.Placement(1,index+1,"A",index+1,slot.x,slot.y,
                                          index//capacity*225,length,width,225,
                                          slot.rotation_z_deg,1))
        states.append(p._SearchState((p._SearchPallet(tuple(placements)),),(0,)))
    assert p._foundation_priority_penalty(states[0],rules) < p._foundation_priority_penalty(states[1],rules)


def test_foundation_preference_cannot_force_an_extra_pallet():
    orders = [Order("A",500,330,225,7), Order("PLATFORM",800,1100,150,1)]
    result = plan_order(PalletSpec(1300,1100,500),orders,gripper=GRIPPER,
                        settings=PlanningSettings(worker_count=1,box_gap=0,
                                                  full_layer_coverage_threshold=.8))
    assert validate_result(result) == []
    assert result.pallet_count == 1


def test_complete_layers_split_across_pallets_without_sku_reentry():
    orders = [Order("A",500,330,225,6),Order("B",500,330,225,8)]
    result = plan_order(PalletSpec(1300,1100,300),orders,gripper=GRIPPER,
                        settings=PlanningSettings(worker_count=1,box_gap=0,
                                                  full_layer_coverage_threshold=.8))
    assert validate_result(result) == []
    assert [len(plan.placements) for plan in result.pallets] == [7,7]
    assert result.sku_layer_analysis[0]["realized_complete_layers"] == 2


def test_foundation_budget_does_not_publish_an_incomplete_layer():
    orders = [Order("A",500,330,225,6),Order("B",500,330,225,8)]
    result = plan_order(PALLET,orders,gripper=GRIPPER,
                        settings=PlanningSettings(worker_count=1,box_gap=0,max_search_nodes=1,
                                                  full_layer_coverage_threshold=.8))
    assert result.termination_reason == "node_limit"
    assert result.box_count == 14
    assert validate_result(result) == []
