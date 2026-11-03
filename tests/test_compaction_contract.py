"""Business invariants for compaction, not only named field-order coordinates."""
from dataclasses import replace
from pathlib import Path

import pytest

from palletizing_algorithm import GripperSpec, PalletPlan, PalletSpec, Placement
from palletizing_algorithm import packing as p
from palletizing_algorithm.approach import ApproachPathError
from palletizing_viewer.result_adapter import packing_result_from_contract


@pytest.fixture
def field_result():
    return packing_result_from_contract(Path(__file__).resolve().parent
        / 'fixtures/strategy_v1/history/pallet_result09221615.json')


def test_field_alignment_and_gap_closure_survive_final_commit(field_result):
    result = p._compact_result_transactionally(field_result)
    assert p.validate_result(result) == []
    assert result.pallet_count == field_result.pallet_count
    old = {b.sequence: b for b in field_result.pallets[0].placements}
    new = {(b.order_id, b.box_index): b for b in result.pallets[0].placements}
    def at(n):
        return new[old[n].order_id, old[n].box_index]
    for lower, upper in zip(range(6,10), range(10,14)):
        assert at(upper).x == pytest.approx(at(lower).x)
        assert at(upper).y == pytest.approx(at(lower).y)
        assert at(upper).support_ratio == pytest.approx(1)
    assert at(17).front == pytest.approx(at(14).y)
    assert at(18).front == pytest.approx(at(15).y)
    assert result.pallets[0].used_height <= field_result.pallets[0].used_height
    assert p._slab_internal_void_score(result.pallets[0].placements,result.pallet,0) < p._slab_internal_void_score(field_result.pallets[0].placements,result.pallet,0)


def test_later_failed_path_does_not_rollback_earlier_gap_closure(field_result, monkeypatch):
    from palletizing_algorithm import repacking
    real_assign = repacking.assign_transition_poses
    old = field_result.pallets[0].placements[9]
    lower_old=field_result.pallets[0].placements[5]
    def fail_alignment(plans, **kwargs):
        upper = next((b for b in plans[0].placements if (b.order_id,b.box_index)==(old.order_id,old.box_index)), None)
        lower=next(b for b in plans[0].placements if (b.order_id,b.box_index)==(lower_old.order_id,lower_old.box_index))
        if upper and abs((upper.y-lower.y)-(old.y-lower_old.y)) > p.EPSILON:
            raise ApproachPathError('forced later-stage failure')
        return real_assign(plans, **kwargs)
    monkeypatch.setattr(repacking,'assign_transition_poses',fail_alignment)
    result = p._compact_result_transactionally(field_result)
    by_id = {(b.order_id,b.box_index):b for b in result.pallets[0].placements}
    target = field_result.pallets[0].placements[16]
    neighbour=field_result.pallets[0].placements[13]
    assert by_id[target.order_id,target.box_index].front == pytest.approx(by_id[neighbour.order_id,neighbour.box_index].y)
    assert by_id[old.order_id,old.box_index].y-by_id[lower_old.order_id,lower_old.box_index].y == pytest.approx(old.y-lower_old.y)
    assert p.validate_result(result) == []


def box(seq,x,y,z=0,sku='A',index=None,length=100,width=100):
    return Placement(1,seq,sku,index or seq,x,y,z,length,width,100,0,1.0)


def test_only_internal_process_seams_are_neutral():
    pallet = PalletSpec(500,500,500)
    grid = [box(i+1,x,y) for i,(x,y) in enumerate(((0,0),(110,0),(0,110),(110,110)))]
    assert p._slab_internal_void_score(grid,pallet,10) == pytest.approx(0)
    assert p._slab_internal_void_score(grid,pallet,0) > 0
    assert p._slab_internal_void_score([grid[0],replace(grid[1],x=130)],pallet,10) > 0
    shifted = replace(box(5,-5,0,z=100),length=100)
    assert p._effective_support_ratio_with_gap(shifted,[grid[0]],10) == pytest.approx(.95)
    assert p._plan_support_quality_score([grid[0],shifted],pallet,10)[0] > 0
    # A normal seam is neutral for ranking, but cannot invent physical support.
    # The current contract permits centre-on-seam when direct area is sufficient.
    bridge = box(5,0,0,z=100,length=210,width=210)
    assert p.calculate_support(0,0,100,210,210,grid)[0] > .9
    assert not p.calculate_support(0,0,100,210,210,grid)[1]
    refreshed = p._refresh_fixed_plan_geometry(1,[*grid,bridge],pallet,.9,10,GripperSpec(50,50,0,20,20))
    assert refreshed.placements[-1].support_ratio == pytest.approx(40000/44100)


def test_small_real_gap_is_not_discarded_by_25mm_filter():
    pallet = PalletSpec(600,500,500)
    gripper = GripperSpec(50,50,0,20,20)
    placements = [box(1,0,0,length=500,width=400),box(2,100,100,100,sku='B'),box(3,220,100,100,sku='C')]
    before = p._refresh_fixed_plan_geometry(1,placements,pallet,.9,0,gripper)
    after = p._close_one_near_lateral_face_gap(before,pallet,.9,0,gripper)
    assert p._slab_internal_void_score(after.placements,pallet,0) < p._slab_internal_void_score(before.placements,pallet,0)
    assert all(b.support_ratio == 1 for b in after.placements)


def test_uniform_orientation_layer_aligns_and_no_benefit_sacrifice_is_rejected():
    pallet = PalletSpec(600,500,500)
    gripper = GripperSpec(50,50,0,20,20)
    placements = [box(1,50,50),box(2,150,50),box(3,45,50,100),box(4,145,50,100)]
    before = p._refresh_fixed_plan_geometry(1,placements,pallet,.9,0,gripper)
    after = p._align_mixed_orientation_layers(before,pallet,.9,0,gripper)
    assert all(b.support_ratio == 1 for b in after.placements)
    assert p._compaction_improvement_reason(after,before,pallet,0) is None
    # Rename and mirror the same geometry: the acceptance reason stays physical.
    def mirrored(plan):
        return PalletPlan(1,[replace(b,x=pallet.length-b.right,order_id='renamed') for b in plan.placements])
    assert p._compaction_improvement_reason(mirrored(after),mirrored(before),pallet,0) is None


def test_actual_contact_can_pay_for_configured_support_trade_not_a_proxy_veto():
    pallet = PalletSpec(400,300,500)
    gripper = GripperSpec(50,50,0,20,20)
    placements = [box(1,50,50),box(2,151,50),
                  box(3,50,50,100,sku='B'),box(4,151,50,100,sku='B')]
    before = p._refresh_fixed_plan_geometry(1,placements,pallet,.9,0,gripper)
    shifted = [replace(b,x=150) if b.sequence == 4 else b for b in before.placements]
    after = p._refresh_fixed_plan_geometry(1,shifted,pallet,.9,0,gripper)
    assert after.placements[-1].support_ratio == pytest.approx(.99)
    assert p._compaction_improvement_reason(before,after,pallet,0) == 'unified_complete_quality'
    # A normal 1 mm process seam cannot be counted as the benefit for that loss.
    assert p._compaction_improvement_reason(before,after,pallet,1) is None
    severe = PalletPlan(1,[replace(b,robot_access_risk=2.0) if b.sequence == 4 else b
                          for b in after.placements])
    assert p._compaction_improvement_reason(before,severe,pallet,0) == 'unified_complete_quality'


def test_layer_can_align_without_dragging_a_well_supported_descendant():
    pallet = PalletSpec(600,500,500)
    gripper = GripperSpec(50,50,0,20,20)
    placements = [box(1,50,50),box(2,150,50),
                  box(3,45,50,100),box(4,145,50,100),
                  box(5,100,50,200,sku='B')]
    before = p._refresh_fixed_plan_geometry(1,placements,pallet,.9,0,gripper)
    after = p._align_mixed_orientation_layers(before,pallet,.9,0,gripper,max_moves=1)
    assert all(b.support_ratio == 1 for b in after.placements)
    assert after.placements[-1].x == before.placements[-1].x


def test_support_trade_uses_configured_threshold_not_hidden_cumulative_budget(monkeypatch):
    pallet = PalletSpec(400,300,500)
    gripper = GripperSpec(50,50,0,20,20)
    # Use a truly enclosed hole: shrinking an open 2 mm aisle is no longer
    # sufficient to authorise even the first support sacrifice.
    placements = [box(1,50,50),box(2,152,50),
                  box(3,50,40,length=202,width=10),box(4,50,150,length=202,width=10),
                  box(5,50,50,100,sku='B',index=1),box(6,152,50,100,sku='B',index=2),
                  box(7,50,40,100,sku='C',index=1,length=202,width=10),
                  box(8,50,150,100,sku='C',index=2,length=202,width=10)]
    # Separate the support bars' SKU so independent result replay also checks
    # that each SKU retains its real dimensions.
    placements = [replace(b,order_id='D',box_index=b.sequence-2) if b.sequence in (3,4) else b for b in placements]
    before = p._refresh_fixed_plan_geometry(1,placements,pallet,.9,0,gripper)
    original = p.PackingResult(pallet,[p.Order('A',100,100,100,2),p.Order('B',100,100,100,2),
        p.Order('C',202,10,100,2),p.Order('D',202,10,100,2)],
                               [before],box_gap=0,gripper=gripper)
    proposals = []
    for x in (151.25,150.5):
        proposals.append(p._refresh_fixed_plan_geometry(1,
            [replace(b,x=x) if b.sequence==6 else b for b in before.placements],
            pallet,.9,0,gripper))
    assert p._compaction_improvement_reason(before,proposals[0],pallet,0)
    assert p._compaction_improvement_reason(proposals[0],proposals[1],pallet,0)
    def two_moves(plans,*args,accept_candidate,**kwargs):
        first = accept_candidate(plans[0],proposals[0])
        assert first is not plans[0]
        second = accept_candidate(first,proposals[1])
        assert second is not first
        invalid=PalletPlan(1,[replace(b,x=140.,transition_pose_value=None) if b.sequence==6 else b for b in proposals[1].placements])
        assert accept_candidate(second,invalid) is second
        return [second]
    monkeypatch.setattr(p,'_compact_plans_adaptively',two_moves)
    result = p._compact_result_transactionally(original)
    assert next(b for b in result.pallets[0].placements if b.order_id=='B' and b.box_index==2).support_ratio == pytest.approx(.985)
    assert p.validate_result(result) == []
