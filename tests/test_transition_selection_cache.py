"""Exact selector memoisation never bypasses final hard replay."""
from dataclasses import replace
import pytest

from palletizing_algorithm import approach as a
from palletizing_algorithm.models import Placement,GripperSpec


@pytest.fixture
def scene():
    return (Placement(1,2,'CURRENT',1,210,0,0,200,150,100,0,1),
        [Placement(1,1,'PREVIOUS',1,0,0,0,200,150,100,0,1)],GripperSpec(80,60,0,20,40),a.ApproachSettings())


def test_annotations_reuse_same_exact_physical_query_and_end_scope_drops_it(scene):
    box,previous,tool,settings=scene
    expected=a._find_transition_pose_uncached(box,previous,tool,settings)
    token=a.begin_transition_cache()
    try:
        assert a.find_transition_pose(box,previous,tool,settings)==expected
        annotated=[replace(previous[0],sequence=99,order_id='OTHER',support_ratio=.9,
            transition_pose_value=(1,2,3,0,0,0))]
        assert a.find_transition_pose(replace(box,box_index=99),annotated,tool,settings)==expected
        assert a.transition_cache_summary()['hits']==1
        assert a.transition_cache_summary()['misses']==1
    finally:
        a.end_transition_cache(token)
    assert a.transition_cache_summary() is None
    token=a.begin_transition_cache()
    try:
        assert a.find_transition_pose(box,previous,tool,settings)==expected
        assert a.transition_cache_summary()['hits']==0
    finally:
        a.end_transition_cache(token)


@pytest.mark.parametrize('change',['current','pose','obstacle','prefix','tool','height','horizontal','vertical','squeeze','strict'])
def test_every_physical_input_and_actual_execution_prefix_invalidates(scene,change):
    box,previous,tool,settings=scene
    token=a.begin_transition_cache()
    try:
        a.find_transition_pose(box,previous,tool,settings)
        if change=='current': box=replace(box,x=box.x+1e-8)
        elif change=='pose': box=replace(box,rotation_z_deg=90)
        elif change=='obstacle': previous=[replace(previous[0],height=101)]
        elif change=='prefix': previous=[*previous,replace(previous[0],x=500)]
        elif change=='tool': tool=replace(tool,body_height=41)
        else:
            fields=dict(height='height_factor',horizontal='horizontal_factor',vertical='vertical_clearance',
                squeeze='squeeze_risk_clearance',strict='strict_construction_height')
            field=fields[change]
            settings=replace(settings,**{field:True if change=='strict' else getattr(settings,field)+.1})
        assert a.find_transition_pose(box,previous,tool,settings)==a._find_transition_pose_uncached(box,previous,tool,settings)
        assert a.transition_cache_summary()['misses']==2
    finally:
        a.end_transition_cache(token)


def test_dependency_change_cannot_reuse_old_certificate(scene,monkeypatch):
    box,previous,tool,settings=scene
    token=a.begin_transition_cache()
    try:
        assert a.find_transition_pose(box,previous,tool,settings) is not None
        monkeypatch.setattr(a,'transition_path_is_clear',lambda *a:False)
        assert a.find_transition_pose(box,previous,tool,settings) is None
        assert a.transition_cache_summary()['misses']==2
    finally:
        a.end_transition_cache(token)


def test_cache_eviction_changes_only_cost_not_result(scene,monkeypatch):
    box,previous,tool,settings=scene
    monkeypatch.setattr(a,'TRANSITION_CACHE_LIMIT',2)
    token=a.begin_transition_cache()
    try:
        for offset in (0,1,2,0):
            current=replace(box,x=box.x+offset)
            assert a.find_transition_pose(current,previous,tool,settings)==a._find_transition_pose_uncached(current,previous,tool,settings)
        assert a.transition_cache_summary()['entries']==2
        assert a.transition_cache_summary()['misses']==4
    finally:
        a.end_transition_cache(token)


def test_result_hard_replay_cannot_use_selector_cache_to_approve_forged_pose(scene,monkeypatch):
    from palletizing_algorithm import packing as p
    from palletizing_algorithm.models import PalletSpec,Order,PalletPlan,PackingResult
    box,previous,tool,settings=scene
    token=a.begin_transition_cache()
    try:
        plans=a.assign_transition_poses([PalletPlan(1,[*previous,box])],support_threshold=.9,
            gripper=tool,settings=settings)
        result=PackingResult(PalletSpec(700,500,1000),
            [Order('PREVIOUS',200,150,100,1),Order('CURRENT',200,150,100,1)],plans,
            box_gap=10,gripper=tool)
        assert not p.validate_result(result)
        final=plans[0].placements[-1]
        forged=replace(final,transition_pose_value=final.placement_pose)
        broken=replace(result,pallets=[PalletPlan(1,[*plans[0].placements[:-1],forged])])
        def forbidden_selector(*args):
            raise AssertionError('Independent hard replay must not ask the memoised selector')
        monkeypatch.setattr(a,'find_transition_pose',forbidden_selector)
        assert p.validate_result(broken)
    finally:
        a.end_transition_cache(token)


def test_new_prefix_rechecks_new_obstacle_but_reuses_identical_old_pair(scene):
    box,previous,tool,settings=scene
    token=a.begin_transition_cache()
    try:
        first=a.find_transition_pose(box,previous,tool,settings)
        far=[*previous,replace(previous[0],x=10000,sequence=3)]
        actual=a.find_transition_pose(box,far,tool,settings)
        assert actual==a._find_transition_pose_uncached(box,far,tool,settings)
        assert a.transition_cache_summary()['misses']==2
        assert a.transition_cache_summary()['clearance_hits']>0
        close=[*previous,replace(previous[0],x=box.x,y=box.y,sequence=3)]
        assert a.find_transition_pose(box,close,tool,settings) is None
        assert a.transition_cache_summary()['misses']==3
    finally:
        a.end_transition_cache(token)


def test_exact_pair_cache_and_eviction_never_change_distance(monkeypatch):
    monkeypatch.setattr(a,'CLEARANCE_CACHE_LIMIT',2)
    token=a.begin_transition_cache()
    args=((100.,200.,300.),(-50.,20.,-100.),80.,60.,40.,(0.,50.,0.,50.,0.,50.))
    try:
        original=a._minimum_swept_aabb_clearance_uncached(*args)
        assert a._minimum_swept_aabb_clearance(*args)==original
        assert a._minimum_swept_aabb_clearance(*args)==original
        assert a.transition_cache_summary()['clearance_hits']==1
        for offset in (1e-8,2.,0.):
            changed=(*args[:-1],(offset,50.,0.,50.,0.,50.))
            assert a._minimum_swept_aabb_clearance(*changed)==a._minimum_swept_aabb_clearance_uncached(*changed)
        assert a.transition_cache_summary()['clearance_entries']==2
        assert a.transition_cache_summary()['clearance_misses']==4
    finally:
        a.end_transition_cache(token)
