"""Bounded complete-batch/platform windows, never order-specific exceptions."""
from collections import Counter
from dataclasses import replace
import math
from pathlib import Path

import pytest

from palletizing_algorithm import packing as p, planning_windows as w, structure_refinement as s
from palletizing_algorithm.approach import ApproachSettings, assign_transition_poses
from palletizing_algorithm.models import Order, Placement, PalletPlan, PalletSpec, PackingResult, GripperSpec
from palletizing_algorithm.repacking import _score, _accept_geometry
from palletizing_viewer.result_adapter import packing_result_from_contract


@pytest.fixture
def field():
    return packing_result_from_contract(Path(__file__).parent/'fixtures/structure_field79.json')


def identities(r):
    return Counter((b.order_id,b.box_index) for q in r.pallets for b in q.placements)


def geometry(r):
    return [[(b.order_id,b.box_index,b.origin,b.rotation_z_deg,b.transition_pose)
             for b in q.placements] for q in r.pallets]


def test_adjacent_sku_exchange_lowers_whole_pallet_and_preserves_next_foundation(field):
    before=geometry(field)
    result=w.improve_windows(field,lambda:None)
    assert result.pallets[1].used_height==905 < field.pallets[1].used_height
    from geometry_assertions import assert_rigid_translation
    # Preserve the complete next foundation; allow a certified improvement of
    # its later batches and the shared legal whole-pallet normalization.
    ground=[b for b in result.pallets[2].placements if b.z==0]
    assert_rigid_translation([b for b in field.pallets[2].placements if b.z==0],
        ground,preserve_sequence=False)
    # Geometry/identity are unchanged, but the legally translated foundation
    # must be re-ordered by its NEW distance to the fixed user origin.
    distances=[math.hypot(*b.placement_pose[:2]) for b in ground]
    assert distances==sorted(distances)
    assert result.pallets[2].used_height<=field.pallets[2].used_height
    assert result.pallet_count==field.pallet_count and _score(result)<_score(field)
    assert identities(result)==identities(field) and not p.validate_result(result)
    assert geometry(field)==before
    assert min(b.support_ratio for b in result.pallets[1].placements)>=field.support_ratio_threshold
    assert any(b.support_ratio<.999 for b in result.pallets[1].placements[-2:])
    # The geometry has changed but the actual global SKU delivery order has not.
    assert [b.order_id for q in result.pallets for b in q.placements]==[
        b.order_id for q in field.pallets for b in q.placements]


def test_two_box_terminal_batch_is_not_silently_skipped(field):
    plan=field.pallets[1]
    assert s._has_isolated_tail(plan,field)
    alternatives=list(s._rebuild(plan,field,lambda:None))
    safe=[_accept_geometry(field,[field.pallets[0],q,field.pallets[2]]) for q in alternatives]
    assert any(q is not None and q.pallets[1].used_height<plan.used_height for q in safe)


def test_shared_input_prevents_local_success_from_hiding_better_complete_repair(field):
    from palletizing_algorithm.batch_refill import improve_terminal_batches
    serial=s.improve_structure(improve_terminal_batches(field,lambda:None),lambda:None)
    result=w.compare_shared_base(field,serial,lambda:None)
    assert result.pallets[0].used_height==1100
    assert _score(result)<=_score(serial) and not p.validate_result(result)
    assert identities(result)==identities(field)


def test_names_do_not_select_special_geometry(field):
    expected=w.improve_windows(field,lambda:None)
    names={o.order_id:f'GENERIC_{i}' for i,o in enumerate(reversed(field.orders))}
    renamed=replace(field,orders=[replace(o,order_id=names[o.order_id]) for o in field.orders],
        sku_layer_analysis=[],pallets=[PalletPlan(q.pallet_id,[replace(b,order_id=names[b.order_id])
        for b in q.placements]) for q in field.pallets])
    result=w.improve_windows(renamed,lambda:None)
    assert [[(b.origin,b.rotation_z_deg) for b in q.placements] for q in result.pallets]==[
        [(b.origin,b.rotation_z_deg) for b in q.placements] for q in expected.pallets]
    assert not p.validate_result(result)


def test_transposed_pallet_uses_actual_platforms_not_fixed_axis_or_dimensions(field):
    def transpose(b):
        pose=b.transition_pose
        return replace(b,x=b.y,y=b.x,length=b.width,width=b.length,
                       transition_pose_value=(pose[1],pose[0],*pose[2:]))
    ref=replace(field,pallet=replace(field.pallet,length=field.pallet.width,width=field.pallet.length),
        orders=[replace(o,length=o.width,width=o.length) for o in field.orders],
        gripper=replace(field.gripper,length=field.gripper.width,width=field.gripper.length),
        pallets=[PalletPlan(q.pallet_id,[transpose(b) for b in q.placements]) for q in field.pallets])
    assert not p.validate_result(ref)
    result=w.improve_windows(ref,lambda:None)
    assert result.pallets[1].used_height<=905
    assert identities(result)==identities(ref) and not p.validate_result(result)


@pytest.fixture
def boundary():
    pallet=PalletSpec(600,400,1500)
    tool=GripperSpec(40,40,0,20,20)
    def box(pid,seq,idx,z):
        return Placement(pid,seq,'GENERIC',idx,0,0,z,600,400,500,0,1)
    plans=[PalletPlan(1,[box(1,1,1,0)]),PalletPlan(2,[box(2,1,2,0),box(2,2,3,500)])]
    plans=assign_transition_poses(plans,support_threshold=.9,gripper=tool,
        settings=ApproachSettings(strict_construction_height=True))
    return PackingResult(pallet,[Order('GENERIC',600,400,500,3)],plans,
        gripper=tool,box_gap=0,strict_construction_height=True)


def test_cross_pallet_continuation_compares_complete_order_and_can_save_pallet(boundary):
    assert not p.validate_result(boundary)
    result=w.improve_windows(boundary,lambda:None)
    assert result.pallet_count==1 and result.pallets[0].used_height==1500
    assert identities(result)==identities(boundary) and not p.validate_result(result)


def test_all_path_failures_retain_certified_fallback(boundary,monkeypatch):
    calls=[]
    monkeypatch.setattr('palletizing_algorithm.repacking._accept_geometry',lambda *a:calls.append(1))
    result=w.improve_windows(boundary,lambda:None)
    assert calls and geometry(result)==geometry(boundary)


def test_continuation_cannot_bypass_entry_certificate(boundary,monkeypatch):
    monkeypatch.setattr('palletizing_algorithm.structural.open_entry_certificate',lambda *a:False)
    result=w.improve_windows(boundary,lambda:None)
    assert geometry(result)==geometry(boundary)


def test_budget_keeps_last_completed_commit_and_cancellation_propagates(boundary,monkeypatch):
    completed=replace(boundary,search_nodes=42)
    def exchange(ref,tick):
        tick=w._checkpoint(tick,lambda:completed)
        tick()
    monkeypatch.setattr(w,'_exchange',exchange)
    def exhausted():
        raise p.OptimizationBudgetExceeded('node_limit')
    result=w.improve_windows(boundary,exhausted)
    assert result.search_nodes==42 and result.termination_reason=='node_limit'
    def cancelled():
        raise p.OptimizationCancelled()
    with pytest.raises(p.OptimizationCancelled):
        w.improve_windows(boundary,cancelled)


def test_empty_and_healthy_results_do_not_require_trials(monkeypatch):
    empty=PackingResult(PalletSpec(600,400,1500),[],[])
    def unexpected():
        pytest.fail('Empty plan must not consume geometric trials')
    assert not w.improve_windows(empty,unexpected).pallets


def test_new_strategy_is_part_of_service_identity():
    from palletizing_algorithm.runtime_identity import IDENTITY_FILES,service_identity
    assert 'planning_windows.py' in IDENTITY_FILES
    assert 'construction_top_ge_max_bottom_v2' in service_identity()['capabilities']
