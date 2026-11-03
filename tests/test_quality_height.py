"""Uniform geometry-quality contract: no order exceptions and no new safety gate."""
from dataclasses import replace
import hashlib
import itertools
import json
from pathlib import Path

import pytest

from palletizing_algorithm import quality as q,packing as p
from palletizing_algorithm.models import Placement,PalletSpec,PalletPlan,Order,PackingResult,GripperSpec
from palletizing_algorithm.repacking import _accept_geometry
from palletizing_viewer.result_adapter import packing_result_from_contract as load

FIXTURES=Path(__file__).parent/'fixtures/quality_v1_3'


def box(i,sku,x,y,z,l,w,h):
    return Placement(1,i,sku,i,x,y,z,l,w,h,0,1.)


def roof(plan,pallet,gap=0):
    return q._shape_metrics(tuple(plan.placements),pallet,gap)[5]


def marginal_pair():
    pallet=PalletSpec(1200,1000,1600)
    bases=[box(1,'PLATFORM',0,0,0,600,400,500),box(2,'OTHER',600,0,0,600,400,495)]
    together=PalletPlan(1,bases+[box(3,'TAIL',0,0,500,300,200,200),box(4,'TAIL',300,0,500,300,200,200)])
    isolated=PalletPlan(1,bases+[box(3,'TAIL',600,0,495,300,200,200),box(4,'TAIL',900,200,495,300,200,200)])
    return pallet,together,isolated


def test_policy_and_regression_assets_are_frozen():
    contract=json.loads((FIXTURES/'quality_contract.json').read_text(encoding='utf-8'))
    assert contract['policy_version']==q.VERSION
    # This is the immutable v4 calibration, not a claim that search strategy
    # cannot evolve. Its quality formula and all old assets remain unchanged.
    assert contract['strategy_version']=='structure_height_slot_open_v4'
    assert q.STRATEGY_VERSION=='completed_candidate_lifecycle_v7'
    assert contract['height_model']==q.HEIGHT_MODEL
    assert contract['formula']['rounding_mm']==q.HEIGHT_RESOLUTION_MM
    manifest=json.loads((FIXTURES/'manifest.json').read_text(encoding='utf-8'))
    for name,row in manifest['cases'].items():
        assert hashlib.sha256((FIXTURES/name).read_bytes()).hexdigest()==row['sha256']


@pytest.mark.parametrize('name',['field150','normal100'])
def test_customer_rejected_tail_trade_loses_uniform_complete_comparison(name):
    before=load(FIXTURES/(name+'_accepted.json'))
    rejected=load(FIXTURES/(name+'_rejected.json'))
    for historical in (before,rejected):
        errors=p.validate_result(historical)
        if historical.strict_construction_height:
            assert not errors
        else:
            # Retain the old merit calibration, but explicitly reject these
            # historically non-strict whole geometries under today's rule.
            assert errors and all('违反严格施工高度' in error for error in errors)
    assert rejected.pallet_count==before.pallet_count
    assert sum(x.used_height for x in rejected.pallets)<=sum(x.used_height for x in before.pallets)
    assert q.score(before)[:-1]<q.score(rejected)[:-1]
    assert q.consider(before,rejected.pallets,'rejected_trade') is before


def test_five_mm_lower_roof_does_not_buy_isolated_same_height_peers():
    pallet,before,after=marginal_pair()
    assert after.used_height==before.used_height-5
    assert q.improves_plan(after,before,pallet,0)
    assert roof(before,pallet)<roof(after,pallet)


def test_unrelated_ground_cartons_cannot_dilute_terminal_defect():
    pallet,before,after=marginal_pair()
    difference=roof(after,pallet)-roof(before,pallet)
    extra=[box(i+5,'EXTRA',i*100,800,0,90,90,50) for i in range(8)]
    a=PalletPlan(1,before.placements+extra)
    b=PalletPlan(1,after.placements+extra)
    assert roof(b,pallet)-roof(a,pallet)==pytest.approx(difference,abs=1e-7)


def test_missing_base_penalty_is_geometric_not_a_stored_annotation():
    pallet=PalletSpec(1600,800,1800)
    base=box(1,'BASE',0,0,0,800,600,500)
    supported=box(2,'CAP',400,0,500,400,300,200)
    overhang=replace(supported,x=440)
    full=PalletPlan(1,[base,supported])
    partial=PalletPlan(1,[base,overhang])
    assert p.calculate_support(overhang.x,overhang.y,overhang.z,400,300,[base])[0]==pytest.approx(.9)
    assert roof(partial,pallet)>roof(full,pallet)
    annotated=PalletPlan(1,[base,replace(overhang,support_ratio=.9,load_path_support_ratio=.81)])
    assert roof(annotated,pallet)==roof(partial,pallet)


def test_significant_lowering_may_win_at_configured_ninety_percent_support():
    orders=[Order('HIGH',800,600,600,1),Order('LOW',600,600,400,1),Order('CAP',400,300,200,1)]
    bases=[replace(box(1,'HIGH',0,0,0,800,600,600),box_index=1),
           replace(box(2,'LOW',800,0,0,600,600,400),box_index=1)]
    cap=replace(box(3,'CAP',0,0,600,400,300,200),box_index=1)
    plans=[PalletPlan(1,bases+[cap])]
    raw=PackingResult(PalletSpec(1600,800,1800),orders,plans,box_gap=0,support_ratio_threshold=.9,
        gripper=GripperSpec(100,80,0,20,30),strict_construction_height=True)
    before=_accept_geometry(raw,plans)
    assert before is not None and not p.validate_result(before)
    proposal=PalletPlan(1,bases+[replace(cap,x=1040,z=400,transition_pose_value=None)])
    after=q.consider(before,[proposal],'significant_lowering')
    assert after is not before and after.pallets[0].used_height<before.pallets[0].used_height
    assert after.pallets[0].placements[-1].support_ratio==pytest.approx(.9)
    assert not p.validate_result(after) and not q.check_floor(after)


def test_crown_policy_has_no_pairwise_fuzzy_comparison_or_identity_dependency():
    pallet,before,after=marginal_pair()
    middle=PalletPlan(1,[replace(b,x=b.x,y=b.y,z=b.z) for b in after.placements])
    pool=[before,after,middle]
    winner=min(pool,key=lambda plan:q.plan_key(plan,pallet,0))
    for perm in itertools.permutations(pool):
        assert q.plan_key(min(perm,key=lambda plan:q.plan_key(plan,pallet,0)),pallet,0)==q.plan_key(winner,pallet,0)
    renamed=PalletPlan(1,[replace(b,order_id='ANY_'+str(b.sequence)) for b in before.placements])
    assert q.plan_key(renamed,pallet,0)[:-1]==q.plan_key(before,pallet,0)[:-1]


def test_true_hole_reward_is_subordinate_to_the_terminal_structure():
    from palletizing_algorithm.structural import material_score
    before=load(FIXTURES/'normal100_accepted.json')
    rejected=load(FIXTURES/'normal100_rejected.json')
    void=lambda result:sum(material_score(plan.placements,result.pallet,result.box_gap)[0]
                           for plan in result.pallets)
    assert void(rejected)==0 < void(before)
    assert q.score(before)[:-1]<q.score(rejected)[:-1]
