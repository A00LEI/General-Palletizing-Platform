"""Upper assembly balance must not be hidden by a centred ground footprint."""
from dataclasses import replace
from pathlib import Path

import pytest

from palletizing_algorithm import packing as p
from palletizing_viewer.result_adapter import packing_result_from_contract

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def centered_field():
    original = packing_result_from_contract(ROOT / 'tests/fixtures/strategy_v1/history/pallet_result09221811.json')
    plan = original.pallets[1]
    moved = [replace(b, y=b.y + 105, transition_pose_value=None) if b.sequence >= 23 else b
             for b in plan.placements]
    centered = p._refresh_fixed_plan_geometry(plan.pallet_id, moved, original.pallet,
        original.support_ratio_threshold, original.box_gap, original.gripper)
    scheduled = p.assign_transition_poses([centered],support_threshold=original.support_ratio_threshold,
        gripper=original.gripper, settings=p.ApproachSettings(original.transition_height_factor,
            original.transition_horizontal_factor, original.vertical_approach_clearance,
            original.squeeze_risk_clearance))[0]
    return original, replace(original, pallets=[original.pallets[0], scheduled])


def test_rejects_small_support_gain_that_decentres_an_entire_upper_group(centered_field):
    original, centered = centered_field
    assert p.validate_result(centered) == []
    before, after = centered.pallets[1], original.pallets[1]
    assert p._upper_balance_score(before.placements, original.pallet) == (0,0)
    assert p._upper_balance_score(after.placements, original.pallet)[0] > 0
    assert p._compaction_improvement_reason(before,after,original.pallet,original.box_gap) is None
    assert p._wrap_plan_score(before,original.pallet,0) < p._wrap_plan_score(after,original.pallet,0)
    a,b = [p._SearchState((p._SearchPallet(tuple(plan.placements)),),()) for plan in (before,after)]
    assert p._final_state_score(a,original.pallet) < p._final_state_score(b,original.pallet)
    assert p._partial_state_score(a,original.pallet,()) < p._partial_state_score(b,original.pallet,())


def test_transaction_preserves_already_centered_upper_group(centered_field):
    _, centered = centered_field
    after = p._compact_result_transactionally(centered)
    assert p.validate_result(after) == []
    group = [b for b in after.pallets[1].placements if b.z >= 440]
    assert min(b.y for b in group) == pytest.approx(115)
    assert max(b.front for b in group) == pytest.approx(985)
    assert after.pallet_count == centered.pallet_count
    assert [plan.used_height for plan in after.pallets] == [plan.used_height for plan in centered.pallets]


def test_balance_is_geometric_and_symmetric_not_sequence_or_sku_dependent(centered_field):
    original,_ = centered_field
    boxes = original.pallets[1].placements
    expected = p._upper_balance_score(boxes,original.pallet)
    mirrored = [replace(b,x=original.pallet.length-b.right,order_id='renamed',sequence=100-b.sequence)
                for b in reversed(boxes)]
    assert p._upper_balance_score(mirrored,original.pallet) == pytest.approx(expected)
    transposed = [replace(b,x=b.y,y=b.x,length=b.width,width=b.length) for b in boxes]
    assert p._upper_balance_score(transposed,p.PalletSpec(original.pallet.width,original.pallet.length,
                                                        original.pallet.max_height)) == pytest.approx(expected)


def box(seq,x,y,z,length=100,width=100):
    return p.Placement(1,seq,'A' if seq==1 else 'B',seq,x,y,z,length,width,100,0,1)


def test_analytical_group_centering_preserves_internal_geometry_and_support():
    pallet=p.PalletSpec(600,400,500)
    gripper=p.GripperSpec(50,50,0,20,20)
    before=p._refresh_fixed_plan_geometry(1,[box(1,0,0,0,600,400),box(2,60,150,100),box(3,160,150,100)],
                                         pallet,.9,0,gripper)
    after=p._center_upper_groups(before,pallet,.9,0,gripper)
    assert p._upper_balance_score(after.placements,pallet)==(0,0)
    assert after.placements[1].x==pytest.approx(200)
    assert after.placements[2].x-after.placements[1].x==pytest.approx(100)
    assert all(b.support_ratio==1 for b in after.placements)
    assert p._compaction_improvement_reason(before,after,pallet,0)=='unified_complete_quality'


def test_neutral_zone_does_not_force_exact_centres():
    pallet=p.PalletSpec(600,400,500)
    gripper=p.GripperSpec(50,50,0,20,20)
    before=p._refresh_fixed_plan_geometry(1,[box(1,0,0,0,600,400),box(2,210,150,100),box(3,310,150,100)],
                                         pallet,.9,0,gripper)
    assert p._upper_balance_score(before.placements,pallet)==(0,0)
    assert p._center_upper_groups(before,pallet,.9,0,gripper) is before


def test_meaningful_coherent_upper_balance_can_trade_support_within_threshold(centered_field):
    original, centered=centered_field
    # Reversing a published offset loses 2.29 pp of carton 29 chain support.
    # No hidden 1pp chain budget: actual configured direct support is the gate.
    assert min(b.support_ratio for b in centered.pallets[1].placements)>=original.support_ratio_threshold
    assert p._compaction_improvement_reason(original.pallets[1],centered.pallets[1],original.pallet,0)
    assert not p.validate_result(centered)


def test_raw_origin_balance_does_not_hide_whole_pallet_normalisation_or_support():
    pallet=p.PalletSpec(600,400,500)
    gripper=p.GripperSpec(50,50,0,20,20)
    before=p._refresh_fixed_plan_geometry(1,
        [box(1,0,0,0,399.5,400),box(2,170,150,100),box(3,270,150,100)],
        pallet,.9,0,gripper)
    after=p._refresh_fixed_plan_geometry(1,
        [before.placements[0],*[replace(b,x=b.x+30) for b in before.placements[1:]]],
        pallet,.9,0,gripper)
    assert after.placements[-1].support_ratio==pytest.approx(.995)
    assert p._upper_balance_score(after.placements,pallet)==(0,0)
    # The base is still against the left edge: centering only the upper boxes
    # at the raw origin is not an improvement after common pallet translation.
    assert p._compaction_improvement_reason(before,after,pallet,0) is None
    # The extra analytical pass is even more conservative than general search.
    assert p._center_upper_groups(before,pallet,.9,0,gripper) is before


def test_real_void_reduction_can_outweigh_centred_but_disconnected_boxes():
    pallet=p.PalletSpec(600,400,500)
    gripper=p.GripperSpec(50,50,0,20,20)
    before=p._refresh_fixed_plan_geometry(1,
        [box(1,0,0,0,600,400),box(2,100,150,100),box(3,400,150,100)],
        pallet,.9,0,gripper)
    after=p._refresh_fixed_plan_geometry(1,
        [replace(b,x=200) if b.sequence==3 else b for b in before.placements],
        pallet,.9,0,gripper)
    assert p._upper_balance_score(before.placements,pallet)==(0,0)
    assert p._upper_balance_score(after.placements,pallet)[0]>0
    assert p._compaction_improvement_reason(before,after,pallet,0)=='unified_complete_quality'
