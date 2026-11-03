"""Generic structural transactions, physical trade guards and safe fallback."""
from collections import Counter
from dataclasses import replace
import json
from pathlib import Path

import pytest

from palletizing_algorithm import packing as p, structural as physical
from palletizing_algorithm import structure_refinement as s
from palletizing_algorithm.approach import ApproachSettings,assign_transition_poses
from palletizing_algorithm.models import Order,Placement,PalletPlan
from palletizing_viewer.result_adapter import packing_result_from_contract


@pytest.fixture
def field():
    return packing_result_from_contract(json.loads((Path(__file__).parent/
        'fixtures/structure_field79.json').read_text(encoding='utf-8')))


def geo(result):
    return [[(b.order_id,b.box_index,b.sequence,b.origin,b.rotation_z_deg,b.transition_pose)
             for b in q.placements] for q in result.pallets]


def test_complete_order_closes_both_interfaces_and_rebuilds_terminal_batch(field):
    before=geo(field)
    result=s.improve_structure(field,lambda:None)
    assert not p.validate_result(result)
    assert result.pallets[0].used_height == 1100 < field.pallets[0].used_height
    from palletizing_algorithm.quality import plan_key
    # Two-box tails are now valid proposals as well; unrelated healthy plans
    # may improve, but may not be degraded to obtain the first-pallet repair.
    for old,new in zip(field.pallets[1:],result.pallets[1:]):
        assert plan_key(new,result.pallet,result.box_gap)[:-1]<=plan_key(old,result.pallet,result.box_gap)[:-1]
        assert new.used_height<=old.used_height
    boxes=result.pallets[0].placements
    # Fixture-specific assertions belong in regression tests, never strategy.
    # A common legal whole-pallet translation may change the absolute X.
    assert boxes[24].x == boxes[27].x
    assert boxes[31].x == boxes[24].x
    assert Counter(b.z for b in boxes[-7:]) == {845:3,930:4}
    assert sorted(round(b.support_ratio,5) for b in boxes[-7:]) == [.95652,.95652,1,1,1,1,1]
    assert Counter((b.order_id,b.box_index) for q in result.pallets for b in q.placements)==Counter(
        (b.order_id,b.box_index) for q in field.pallets for b in q.placements)
    assert geo(field)==before
    assert physical.material_score(boxes,result.pallet,result.box_gap)<=physical.material_score(
        field.pallets[0].placements,field.pallet,field.box_gap)


def test_reseat_moves_descendants_different_distances_and_across_skus(field):
    plan=field.pallets[0]
    root=plan.placements[24]
    result=s._reseat(plan,root,-10,0,field)
    assert result is not None
    assert root.order_id != plan.placements[31].order_id
    assert [result.placements[i].x for i in (24,31,35)] == [465,465,465]
    assert [result.placements[i].support_ratio for i in (24,31,35)] == [1,1,1]


def test_sku_names_cannot_change_geometry_and_result_is_deterministic(field):
    first=s.improve_structure(field,lambda:None)
    mapping={o.order_id:f'IDENTITY_{i}' for i,o in enumerate(reversed(field.orders))}
    renamed=replace(field,sku_layer_analysis=[],orders=[replace(o,order_id=mapping[o.order_id]) for o in field.orders],
        pallets=[PalletPlan(q.pallet_id,[replace(b,order_id=mapping[b.order_id]) for b in q.placements]) for q in field.pallets])
    result=s.improve_structure(renamed,lambda:None)
    assert not p.validate_result(result)
    assert [[(b.origin,b.rotation_z_deg) for b in q.placements] for q in result.pallets]==[
        [(b.origin,b.rotation_z_deg) for b in q.placements] for q in first.pallets]
    assert geo(s.improve_structure(field,lambda:None)) == geo(first)


@pytest.mark.parametrize('transform',['transpose','mirror_y'])
def test_orientation_and_coordinate_system_are_not_order_specific(field,transform):
    if transform=='transpose':
        def box(b):
            pose=b.transition_pose
            return replace(b,x=b.y,y=b.x,length=b.width,width=b.length,
                transition_pose_value=(pose[1],pose[0],*pose[2:]))
        ref=replace(field,pallet=replace(field.pallet,length=field.pallet.width,width=field.pallet.length),
            orders=[replace(o,length=o.width,width=o.length) for o in field.orders],
            gripper=replace(field.gripper,length=field.gripper.width,width=field.gripper.length))
    else:
        def box(b):
            pose=b.transition_pose
            return replace(b,y=field.pallet.width-b.front,
                transition_pose_value=(pose[0],field.pallet.width-pose[1],*pose[2:]))
        ref=replace(field)
    ref=replace(ref,pallets=[PalletPlan(q.pallet_id,[box(b) for b in q.placements]) for q in field.pallets])
    assert not p.validate_result(ref)
    result=s.improve_structure(ref,lambda:None)
    assert not p.validate_result(result)
    assert result.pallets[0].used_height<=1100


@pytest.fixture
def rows(field):
    orders=[Order('SUPPORT',380,450,930,2),Order('PRODUCT',320,230,170,4)]
    boxes=[Placement(1,i+1,'SUPPORT',i+1,85,y,0,380,450,930,0,1)
           for i,y in enumerate((50,500))]
    boxes += [Placement(1,i+3,'PRODUCT',i+1,145,y,z,320,230,170,0,1)
              for i,(y,z) in enumerate(((270,930),(500,930),(270,1100),(500,1100)))]
    plan=p._refresh_fixed_plan_geometry(1,boxes,field.pallet,1,0,field.gripper)
    plan=assign_transition_poses([plan],support_threshold=1,gripper=field.gripper,
        settings=ApproachSettings(.6,.4,30,20,True))[0]
    return replace(field,orders=orders,pallets=[plan],sku_layer_analysis=[])


@pytest.mark.parametrize('threshold',[.90,.96,1.0])
def test_requested_support_threshold_is_the_only_area_gate(rows,threshold):
    ref=replace(rows,support_ratio_threshold=threshold)
    assert not p.validate_result(ref)
    result=s.improve_structure(ref,lambda:None)
    assert not p.validate_result(result)
    assert min(b.support_ratio for b in result.pallets[0].placements)>=threshold-1e-7
    if threshold==.9:
        assert result.pallets[0].used_height==1100
        assert any(b.support_ratio<.999 for b in result.pallets[0].placements)


def test_final_strict_height_and_actual_path_replay_are_not_disabled(field,monkeypatch):
    import palletizing_algorithm.repacking as repack
    original=repack._accept_geometry
    flags=[]
    def accept(reference,plans):
        flags.append(reference.strict_construction_height)
        return original(reference,plans)
    monkeypatch.setattr(repack,'_accept_geometry',accept)
    result=s.improve_structure(field,lambda:None)
    assert flags and all(flags)
    assert not p.validate_result(result)


def test_path_failure_rolls_back_without_forcing_any_closure(field,monkeypatch):
    calls=[]
    monkeypatch.setattr('palletizing_algorithm.repacking._accept_geometry',
        lambda *args:calls.append(1))
    assert s.improve_structure(field,lambda:None) is field
    assert 0<len(calls)<=len(field.pallets)*s.PATH_LIMIT


def test_budget_and_cancel_keep_complete_transactional_fallback(field):
    def cancel():
        raise p.OptimizationCancelled()
    with pytest.raises(p.OptimizationCancelled):
        s.improve_structure(field,cancel)
    def budget():
        raise p.OptimizationBudgetExceeded('node_limit')
    result=s.improve_structure(field,budget)
    assert result.termination_reason=='node_limit'
    assert result.pallets==field.pallets
    assert field.termination_reason=='completed'
    assert not p.validate_result(result)


def test_thin_slice_proxy_is_not_a_second_complete_candidate_veto(field,monkeypatch):
    improved=s.improve_structure(field,lambda:None).pallets[0]
    before=field.pallets[0]
    assert s._physical(before,improved,field)
    old_key=p._placement_geometry_key(before.placements)
    monkeypatch.setattr(p,'_upper_balance_score',lambda boxes,pallet:
        (0.,0.) if p._placement_geometry_key(boxes)==old_key else (1.,1.))
    assert s._physical(before,improved,field)
    assert not p.validate_result(replace(field,pallets=[improved,*field.pallets[1:]]))


def test_true_closed_hole_is_not_rewarded_when_height_is_equal(field):
    def box(i,x,y,l,w):
        return Placement(1,i,'SHAPE',i,x,y,0,l,w,100,0,1)
    ring=PalletPlan(1,[box(1,0,0,400,100),box(2,0,300,400,100),
                       box(3,0,100,100,200),box(4,300,100,100,200)])
    tight=PalletPlan(1,[box(1,0,0,400,100),box(2,0,100,400,100),
                        box(3,400,0,100,200),box(4,500,0,100,200)])
    assert physical.material_score(ring.placements,field.pallet,0)[0]>0
    assert physical.material_score(tight.placements,field.pallet,0)[0]==0
    assert not s._physical(tight,ring,replace(field,box_gap=0))


def test_service_identity_tracks_the_strategy_module():
    from palletizing_algorithm.runtime_identity import IDENTITY_FILES
    assert 'structure_refinement.py' in IDENTITY_FILES


def test_non_strict_requests_still_receive_certified_safe_results(field):
    ref=replace(field,strict_construction_height=False)
    result=s.improve_structure(ref,lambda:None)
    assert not p.validate_result(result)
    assert not result.strict_construction_height


def test_normal_samples_keep_complete_quality_and_hard_constraints():
    from palletizing_algorithm.quality import score
    root=Path(__file__).parent/'fixtures/strategy_v1'
    for name in ('strict36','normal14','field150'):
        ref=packing_result_from_contract(root/(name+'.json'))
        result=s.improve_structure(ref,lambda:None)
        assert not p.validate_result(result),name
        assert score(result)<=score(ref),name
        assert sum(q.used_height for q in result.pallets)<=sum(q.used_height for q in ref.pallets),name
