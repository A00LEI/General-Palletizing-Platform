"""Strict opt-in refinement must improve geometry, not relax physical checks."""
from dataclasses import replace
from pathlib import Path
import pytest

from palletizing_algorithm import packing as p, structural as s
from palletizing_algorithm.approach import ApproachPathError
from palletizing_viewer.result_adapter import packing_result_from_contract

FIXTURES=Path(__file__).resolve().parent/'fixtures'


def load(name='wall'):
    return packing_result_from_contract(FIXTURES/f'strict_pressure_{name}.json')


def geometry(result):
    return [[(b.order_id,b.box_index,b.x,b.y,b.z,b.rotation_z_deg,b.transition_pose)
             for b in q.placements] for q in result.pallets]


def test_strict_closes_certified_wall_gap_without_support_or_protocol_trade():
    before=load()
    after=p._compact_result_transactionally(before)
    assert p.validate_result(after)==[]
    assert after.pallet_count==before.pallet_count
    assert after.pallets[0].used_height==before.pallets[0].used_height
    assert s._support_nonregressive(before.pallets[0],after.pallets[0])
    wall=next(b for b in after.pallets[0].placements if b.order_id=='WALL')
    assert all(b.right==pytest.approx(wall.x) for b in after.pallets[0].placements if b.order_id=='TARGET')
    assert s._pressure_increased(before.pallets[0],after.pallets[0])
    assert s.material_gain(before.pallets[0].placements,after.pallets[0].placements,before.pallet,0)
    assert s.open_entry_certificate(after.pallets[0],after.gripper)
    assert s.pressure_direction_certificate(after.pallets[0],after)
    assert after.squeeze_risk_clearance==before.squeeze_risk_clearance
    assert after.strict_construction_height


def test_disabled_height_mode_uses_same_quality_policy_and_real_path_checks():
    before=replace(load(),strict_construction_height=False)
    after=p._compact_result_transactionally(before)
    from palletizing_algorithm.quality import score
    assert score(after)<=score(before)
    assert not p.validate_result(after)
    assert not p._strict_local_active()


def test_local_policy_cannot_change_global_search_quality_or_leak_after_exception():
    result=load()
    state=p._SearchState(tuple(p._SearchPallet(tuple(q.placements)) for q in result.pallets),())
    old=p._final_state_score(state,result.pallet,(),0)
    with pytest.raises(RuntimeError):
        with p._strict_local_refinement(True):
            assert p._final_state_score(state,result.pallet,(),0)==old
            raise RuntimeError('forced cancellation')
    assert not p._strict_local_active()
    assert p._final_state_score(state,result.pallet,(),0)==old


def test_strict_construction_soft_score_uses_same_frontier_as_hard_rule():
    result=load('nonmonotonic')
    boxes=result.pallets[0].placements
    assert p._wrap_construction_score(boxes,result.pallet)==(100,100)
    with p._strict_local_refinement(True):
        assert p._wrap_construction_score(boxes,result.pallet)==(0,0)
        broken=[replace(b,z=-10) if b.sequence==4 else b for b in boxes]
        assert p._wrap_construction_score(broken,result.pallet)[0]>0
    assert p._wrap_construction_score(boxes,result.pallet)==(100,100)


def test_remote_high_carton_cannot_create_strict_local_entry_event():
    local,remote=load('local'),load('remote')
    assert s.low_entry_score(local.pallets,local.pallet)[0]==0
    assert s.low_entry_score(remote.pallets,remote.pallet)[0]==1  # Legacy behavior unchanged.
    assert s._reference_low_entry(local)==s._reference_low_entry(remote)==(0,0,0)
    near=replace(remote,pallets=[p.PalletPlan(1,[replace(b,x=430) if b.order_id=='REMOTE' else b
                                                for b in remote.pallets[0].placements])])
    assert s._reference_low_entry(near)[0]>0  # Relevant near high walls still count.


def test_strict_entry_requires_real_gripper_and_never_ignores_a_local_wall():
    local=load('local')
    with pytest.raises(ValueError):
        s.low_entry_score(local.pallets,local.pallet,strict_construction_height=True)
    boxes=[replace(b,height=1000) if b.order_id=='LOCAL' else b for b in local.pallets[0].placements]
    local=replace(local,pallets=[p.PalletPlan(1,boxes)])
    assert s._reference_low_entry(local)[0]==1


def test_pressure_proxy_does_not_override_geometry_replayed_support_values():
    before=load()
    after=p._compact_result_transactionally(before)
    for field in ('support_ratio','load_path_support_ratio'):
        boxes=list(after.pallets[0].placements)
        boxes[-1]=replace(boxes[-1],**{field:.999})
        degraded=p.PalletPlan(1,boxes)
        with p._strict_local_refinement(True):
            assert any('记录的' in e for e in p.validate_result(replace(before,pallets=[degraded])))


@pytest.mark.parametrize('failure',('path','direction','open_entry'))
def test_no_unsafe_fallback_after_any_certificate_failure(monkeypatch,failure):
    before=load()
    if failure=='path':
        def reject(*args,**kwargs):
            raise ApproachPathError('blocked test path')
        monkeypatch.setattr('palletizing_algorithm.repacking.assign_transition_poses',reject)
    else:
        if failure=='direction':
            monkeypatch.setattr(p,'transition_respects_squeeze_risks',lambda *args,**kwargs:False)
        else:
            monkeypatch.setattr(s,'open_entry_certificate',lambda *args,**kwargs:False)
    after=p._compact_result_transactionally(before)
    assert geometry(after)==geometry(before)
    monkeypatch.undo()
    assert p.validate_result(after)==[]


def test_score_cache_scoped_to_full_placement_state_and_one_transaction(monkeypatch):
    result=load()
    plan=result.pallets[0]
    original=p._compute_wrap_plan_score
    calls=[]
    def counted(*args,**kwargs):
        calls.append(1)
        return original(*args,**kwargs)
    monkeypatch.setattr(p,'_compute_wrap_plan_score',counted)
    with p._strict_local_refinement(True):
        assert p._wrap_plan_score(plan,result.pallet,0)==p._wrap_plan_score(plan,result.pallet,0)
        assert len(calls)==1
        changed=p.PalletPlan(1,[replace(b,robot_access_risk=b.robot_access_risk+1) for b in plan.placements])
        p._wrap_plan_score(changed,result.pallet,0)
        p._wrap_plan_score(plan,result.pallet,10)
        assert len(calls)==3
    with p._strict_local_refinement(True):
        p._wrap_plan_score(plan,result.pallet,0)
    assert len(calls)==4


def test_more_path_candidates_can_find_safe_improvement_after_first_three_fail(monkeypatch):
    # Controlled certification failures isolate the candidate-count trade-off.
    # The fourth candidate still passes REAL geometry, support and path replay.
    before=load()
    checked=p._compact_result_transactionally(before)
    boxes=checked.pallets[0].placements
    def candidates(*args):
        for dy in (-10,10,20,0):
            yield s._AssemblyCandidate([replace(b,y=b.y+dy,transition_pose_value=None)
                if b.order_id=='TARGET' else b for b in boxes],'upper_contact')
    from palletizing_algorithm import repacking,assemblies
    original=repacking._accept_geometry
    attempts=[]
    def certify(*args,**kwargs):
        attempts.append(1)
        return None if len(attempts)<=3 else original(*args,**kwargs)
    monkeypatch.setattr(s,'_assembly_candidates',candidates)
    monkeypatch.setattr(assemblies,'candidates',lambda *args:iter(()))
    monkeypatch.setattr(repacking,'_accept_geometry',certify)
    monkeypatch.setattr(s,'UPPER_CONTACT_PATH_LIMIT',3)
    assert s.repair_support_assemblies(before,lambda:None) is before
    assert len(attempts)==3
    attempts.clear()
    monkeypatch.setattr(s,'UPPER_CONTACT_PATH_LIMIT',6)
    after=s.repair_support_assemblies(before,lambda:None)
    assert after is not before
    assert p.validate_result(after)==[]
    assert s._support_nonregressive(before.pallets[0],after.pallets[0])
