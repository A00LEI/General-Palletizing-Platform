"""Complete policy invariants and mandatory, frozen structural regressions."""
from collections import Counter
from dataclasses import replace
import hashlib
import itertools
import json
from pathlib import Path

import pytest

from palletizing_algorithm import packing as p,quality as q,assemblies
from palletizing_algorithm.models import PalletPlan
from palletizing_viewer.result_adapter import packing_result_from_contract

FIXTURES=Path(__file__).parent/'fixtures/strategy_v1'


@pytest.fixture
def field():
    return packing_result_from_contract(FIXTURES/'field78.json')


def test_contract_is_frozen_and_samples_are_mandatory():
    contract=json.loads((FIXTURES/'quality_contract.json').read_text(encoding='utf-8'))
    assert contract['height_resolution_mm']==q.HEIGHT_RESOLUTION_MM
    assert contract['max_unbraced_height_to_short_side']==q.MAX_UNBRACED_RATIO
    assert contract['upper_volume_offset_neutral_mm']==q.UPPER_NEUTRAL_MM
    manifest=json.loads((FIXTURES/'manifest.json').read_text(encoding='utf-8'))
    for name,entry in manifest['cases'].items():
        assert hashlib.sha256((FIXTURES/(name+'.json')).read_bytes()).hexdigest()==entry['sha256']
    historical=json.loads((FIXTURES/'history_manifest.json').read_text(encoding='utf-8'))
    for name,entry in historical['cases'].items():
        assert hashlib.sha256((FIXTURES/'history'/name).read_bytes()).hexdigest()==entry['sha256']


@pytest.mark.parametrize('name',['field78','strict36','normal14','field150','normal100'])
def test_floor_calibration_has_no_false_positives_in_accepted_shapes(name):
    assert not q.check_floor(packing_result_from_contract(FIXTURES/(name+'.json')))


def test_elevated_isolated_stack_is_not_admitted_because_it_is_hard_legal():
    r=packing_result_from_contract(FIXTURES/'field79.json')
    assert not p.validate_result(r)
    assert q.check_floor(r)
    from palletizing_algorithm.planning_windows import improve_windows
    repaired=improve_windows(r,lambda:None)
    assert not q.check_floor(repaired) and not p.validate_result(repaired)


def test_normalisation_is_idempotent_translation_equivariant_and_nonmutating(field):
    plan=field.pallets[0]
    original=[b.origin for b in plan.placements]
    first=q.normalize_plan(plan,field.pallet)
    shifted=PalletPlan(plan.pallet_id,[replace(b,x=b.x+20,
        transition_pose_value=(b.transition_pose[0]+20,*b.transition_pose[1:])) for b in plan.placements])
    second=q.normalize_plan(shifted,field.pallet)
    assert p._placement_geometry_key(first.placements)==p._placement_geometry_key(second.placements)
    assert q.normalize_plan(first,field.pallet) is first
    assert [b.origin for b in plan.placements]==original
    assert not p.validate_result(q.normalize_result(field))


def test_pre_normalisation_bias_cannot_reject_complete_lower_candidate(field):
    from palletizing_algorithm.planning_windows import _window_candidates
    from palletizing_algorithm.repacking import _accept_geometry
    plan=field.pallets[0]
    candidates=[c for c in _window_candidates(plan,field,lambda:None) if c.used_height<=1060]
    assert candidates
    accepted=[]
    for c in candidates:
        result=q.consider(field,[c,*field.pallets[1:]],'test')
        if result is not field:
            accepted.append(result)
    assert accepted
    assert min(r.pallets[0].used_height for r in accepted)<=1060
    assert all(not p.validate_result(r) for r in accepted)
    assert _accept_geometry(field,[candidates[0],*field.pallets[1:]]) is not None


def test_minimal_and_optional_upper_groups_are_both_expressed(field):
    before=field.pallets[2]
    generated=list(assemblies.candidates(before,field,lambda:None))
    old={b.box_index:b for b in before.placements}
    # Identity is SKU + index; sequence checks here are fixture assertions only.
    def moved(c):
        previous={(b.order_id,b.box_index):b for b in before.placements}
        return {previous[b.order_id,b.box_index].sequence for b in c.placements
            if b.origin!=previous[b.order_id,b.box_index].origin}
    assert any({4,6,7}<=moved(c) and not ({11,13}&moved(c)) for c in generated)
    assert any({4,6,7,11,13}<=moved(c) for c in generated)
    legal=[]
    for c in generated:
        candidate=q.consider(field,[*field.pallets[:2],c],'test_joint')
        if candidate is not field:
            legal.append(candidate)
    assert legal and all(not p.validate_result(r) for r in legal)


def test_paths_cannot_be_bypassed_and_failed_transaction_keeps_original(field,monkeypatch):
    from palletizing_algorithm.planning_windows import _window_candidates
    candidate=next(c for c in _window_candidates(field.pallets[0],field,lambda:None) if c.used_height<=1060)
    monkeypatch.setattr('palletizing_algorithm.repacking._accept_geometry',lambda *a:None)
    assert q.consider(field,[candidate,*field.pallets[1:]]) is field


def test_comparator_is_transitive_and_fixed_pool_order_independent(field):
    from palletizing_algorithm.planning_windows import _window_candidates
    pool=[field]+[replace(field,pallets=[c,*field.pallets[1:]])
        for c in _window_candidates(field.pallets[0],field,lambda:None)]
    ordered=sorted(pool,key=q.score)
    for a,b,c in zip(ordered,ordered[1:],ordered[2:]):
        assert q.score(a)<=q.score(b)<=q.score(c)
    assert q.score(min(reversed(pool),key=q.score))==q.score(ordered[0])


def test_external_duplicate_identity_cannot_pass_set_based_validation(field):
    first=field.pallets[0]
    duplicate=replace(first.placements[-1],sequence=len(first.placements)+1)
    broken=replace(field,pallets=[PalletPlan(1,first.placements+[duplicate]),*field.pallets[1:]])
    assert any('箱号不完整' in e for e in p.validate_result(broken))
    assert not q.identity_matches(field,broken.pallets)


@pytest.fixture
def provisional():
    from palletizing_algorithm.models import Order,Placement,PalletSpec,GripperSpec,PackingResult
    from palletizing_algorithm.repacking import _accept_geometry
    pallet=PalletSpec(1000,800,1500)
    orders=[Order('BASE',300,200,100,4),Order('TAIL',200,200,200,2)]
    plans=[PalletPlan(i,[Placement(i,1,'BASE',i,0,0,0,300,200,100,0,1)]) for i in range(1,5)]
    plans[-1].placements.extend(Placement(4,i+2,'TAIL',i+1,400+200*i,0,0,200,200,200,0,1) for i in range(2))
    raw=PackingResult(pallet,orders,plans,box_gap=0,gripper=GripperSpec(100,100,0,20,20),
        strict_construction_height=True,transition_height_factor=.6,transition_horizontal_factor=.4)
    before=_accept_geometry(raw,plans)
    assert before is not None and not p.validate_result(before)
    boxes=[Placement(3,1,'BASE',3,0,0,0,300,200,100,0,1),
           Placement(3,2,'BASE',4,300,0,0,300,200,100,0,1),
           Placement(3,3,'TAIL',1,0,0,100,200,200,200,0,1),
           Placement(3,4,'TAIL',2,0,0,300,200,200,200,0,1)]
    proposal=[*before.pallets[:2],PalletPlan(3,boxes)]
    assert q.check_floor(replace(before,pallets=proposal))
    return before,proposal


def test_smaller_provisional_geometry_gets_repaired_before_structural_admission(provisional):
    before,plans=provisional
    after=q.consider(before,plans,'provisional_test',repair_seed=True)
    assert after.pallet_count==3<before.pallet_count
    assert not q.check_floor(after) and not p.validate_result(after)
    assert all(b.transition_pose_value is not None for pal in after.pallets for b in pal.placements)


def test_local_proposal_does_not_recursively_launch_full_repair(provisional,monkeypatch):
    before,plans=provisional
    def unexpected(_proposal):
        raise AssertionError('local proposals must not start a whole repair pipeline')
    monkeypatch.setattr(q,'_repair_provisional',unexpected)
    assert q.consider(before,plans,'local_neighbourhood') is before


def test_shape_cache_ignores_annotations_but_not_actual_geometry(field):
    boxes=tuple(field.pallets[0].placements)
    q._shape_metrics_cached.cache_clear()
    original=q._shape_metrics(boxes,field.pallet,field.box_gap)
    annotated=tuple(replace(b,transition_pose_value=None,robot_access_risk=b.robot_access_risk+1,
        support_ratio=.95,load_path_support_ratio=.9,order_id='RENAMED') for b in boxes)
    before=q._shape_metrics_cached.cache_info()
    assert q._shape_metrics(annotated,field.pallet,field.box_gap)==original
    assert q._shape_metrics_cached.cache_info().hits==before.hits+1
    changed=(replace(boxes[0],x=boxes[0].x+1),*boxes[1:])
    q._shape_metrics(changed,field.pallet,field.box_gap)
    assert q._shape_metrics_cached.cache_info().misses==before.misses+1


def test_light_normalisation_matches_frozen_full_objects_exactly():
    golden=json.loads((FIXTURES/'normalization_golden.json').read_text(encoding='utf-8'))
    for name,row in golden['cases'].items():
        file=FIXTURES/name
        assert hashlib.sha256(file.read_bytes()).hexdigest()==row['input_sha256']
        result=packing_result_from_contract(file)
        actual=[[[b.order_id,b.box_index,list(b.origin),list(b.transition_pose)]
            for b in q.normalize_plan(plan,result.pallet).placements] for plan in result.pallets]
        assert actual==row['expected'],name


def test_assembly_successes_share_the_old_worst_case_path_allowance(field,monkeypatch):
    from palletizing_algorithm import structural
    calls=[]
    def candidates(plan,reference,tick):
        if plan.pallet_id==1:
            # Controller-only staged opportunity. The physical transaction
            # certificate itself is covered by the real-geometry tests.
            yield PalletPlan(plan.pallet_id,[replace(b,x=b.x+1,
                transition_pose_value=(b.transition_pose[0]+1,*b.transition_pose[1:]))
                for b in plan.placements])
    def commit(reference,plans,source):
        calls.append(source)
        return replace(reference,pallets=plans)
    monkeypatch.setattr(assemblies,'candidates',candidates)
    monkeypatch.setattr(structural,'_assembly_candidates',lambda *a:())
    monkeypatch.setattr(structural,'_record_change',lambda *a:None)
    monkeypatch.setattr(q,'improves_plan',lambda *a:True)
    monkeypatch.setattr(q,'plan_key',lambda *a:(0,))
    monkeypatch.setattr(q,'consider',commit)
    result=structural.repair_support_assemblies(field,lambda:None)
    assert len(calls)==structural.ASSEMBLY_PATH_BUDGET==6
    assert result.pallets[0].placements[0].x==field.pallets[0].placements[0].x+6


def test_remaining_certified_closure_is_not_a_pressure_or_support_veto():
    from palletizing_algorithm import structural
    result=packing_result_from_contract(FIXTURES/'limited_two_move_result.json')
    before=q.score(result)
    after=structural.repair_support_assemblies(result,lambda:None)
    assert q.score(after)[:-1]<before[:-1]
    assert not p.validate_result(after) and not q.check_floor(after)
    assert after.pallet_count==result.pallet_count
    assert min(b.support_ratio for p in after.pallets for b in p.placements)+1e-7>=result.support_ratio_threshold


@pytest.mark.parametrize('outcome',['budget','cancel'])
def test_provisional_repair_cannot_publish_partial_output_on_interrupt(provisional,outcome):
    before,plans=provisional
    token=q.begin_session()
    def interrupt():
        if outcome=='budget':
            raise p.OptimizationBudgetExceeded('node_limit')
        raise p.OptimizationCancelled()
    q.set_tick(interrupt)
    try:
        if outcome=='cancel':
            with pytest.raises(p.OptimizationCancelled):
                q.consider(before,plans,repair_seed=True)
        else:
            after=q.consider(before,plans,repair_seed=True)
            assert after.pallets==before.pallets and after.termination_reason=='node_limit'
            assert not p.validate_result(after)
    finally:
        q.end_session(token)


def test_grouping_and_tail_merge_are_compared_as_one_transaction(provisional,monkeypatch):
    from palletizing_algorithm import repacking
    from palletizing_algorithm.models import Order
    before,raw=provisional
    orders=[replace(o,quantity=3) if o.order_id=='BASE' else o for o in before.orders]
    orders.insert(1,Order('COPY',300,200,100,1))
    def convert(plans):
        return [PalletPlan(pal.pallet_id,[replace(b,order_id='COPY',box_index=1)
            if b.order_id=='BASE' and b.box_index==4 else b for b in pal.placements]) for pal in plans]
    before=replace(before,orders=orders,pallets=convert(before.pallets))
    combined=q.consider(before,convert(raw),'test_three',repair_seed=True)
    assert combined.pallet_count==3 and not p.validate_result(combined)
    last=before.pallets[-1]
    base=last.placements[0]
    bad=PalletPlan(4,[base,*[replace(b,x=base.x,y=base.y,z=100+200*i,transition_pose_value=None)
        for i,b in enumerate(last.placements[1:])]])
    intermediate=[*before.pallets[:3],bad]
    assert q.check_floor(replace(before,pallets=intermediate))
    monkeypatch.setattr(repacking,'_grouped_greedy',lambda *a:intermediate)
    def tails(reference,tick):
        if reference.pallets[-1] is bad:
            yield combined.pallets
    monkeypatch.setattr(repacking,'_tail_candidates',tails)
    after=repacking.improve_result(before,lambda:None,include_foundations=False)
    assert after.pallet_count==3 and not p.validate_result(after)


def test_same_count_lower_provisional_can_reach_later_boundary_repair(monkeypatch):
    from palletizing_algorithm import planning_windows,structure_refinement
    from palletizing_algorithm.models import Order,Placement,PalletSpec,GripperSpec,PackingResult
    from palletizing_algorithm.repacking import _accept_geometry
    def base(pid,seq,index,x=0,y=0,z=0):
        return Placement(pid,seq,'BASE',index,x,y,z,300,200,300,0,1)
    def tail(pid,seq,index,x,y,z):
        return Placement(pid,seq,'TAIL',index,x,y,z,200,200,200,0,1)
    def end(pid,seq):
        return Placement(pid,seq,'END',1,850,0,0,100,100,300,0,1)
    orders=[Order('BASE',300,200,300,6),Order('TAIL',200,200,200,2),Order('END',100,100,300,1)]
    plans=[PalletPlan(1,[base(1,i,i,z=(i-1)*300) for i in range(1,4)]),
           PalletPlan(2,[base(2,1,4)]),PalletPlan(3,[base(3,1,5)]),
           PalletPlan(4,[base(4,1,6),tail(4,2,1,400,0,0),tail(4,3,2,600,0,0),end(4,4)])]
    raw=PackingResult(PalletSpec(1000,800,1500),orders,plans,box_gap=0,
        gripper=GripperSpec(100,100,0,20,20),strict_construction_height=True,
        transition_height_factor=.6,transition_horizontal_factor=.4)
    before=_accept_geometry(raw,plans)
    assert before is not None and not q.check_floor(before)
    target_plans=[PalletPlan(1,[base(1,1,1)]),PalletPlan(2,[base(2,1,2)]),
        PalletPlan(3,[base(3,i+1,i+3,x=(i%2)*300,y=(i//2)*200) for i in range(4)]
            +[tail(3,5,1,0,0,300),tail(3,6,2,300,0,300),end(3,7)])]
    target=_accept_geometry(before,target_plans)
    assert target is not None and not q.check_floor(target)
    intermediate=[target_plans[0],target_plans[1],
        PalletPlan(3,[base(3,i+1,i+3,x=(i%2)*300,y=(i//2)*200) for i in range(4)]
            +[tail(3,5,1,0,0,300),tail(3,6,2,0,0,500)]),
        PalletPlan(4,[end(4,1)])]
    seed=replace(before,pallets=intermediate)
    assert seed.pallet_count==before.pallet_count and q.identity_matches(before,intermediate)
    assert q.construction_potential(seed)<q.construction_potential(before) and q.check_floor(seed)
    assert _accept_geometry(before,intermediate) is not None
    monkeypatch.setattr(structure_refinement,'improve_structure',lambda r,t:r)
    monkeypatch.setattr(planning_windows,'improve_windows',lambda r,t:target)
    after=q.consider(before,intermediate,'same_count_seed',repair_seed=True)
    assert after.pallet_count==3 and not q.check_floor(after)
    assert not p.validate_result(after)
