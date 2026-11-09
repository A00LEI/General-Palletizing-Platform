"""Real deck events, complete branches and unchanged support/feeding rules."""
from dataclasses import replace
import json
from pathlib import Path

import pytest

from palletizing_algorithm import platform_completion as c,quality as q,packing as p
from palletizing_algorithm import load_result, parse_plan_request, plan_order, result_to_contract
from palletizing_algorithm.structural import open_entry_certificate
from palletizing_viewer.result_adapter import packing_result_from_contract as load

ROOT=Path(__file__).parents[1]


def field(): return load(ROOT/'tests/fixtures/evidence/platform_exchange_before.json')


def test_capped_foundation_automatically_merges_the_next_pallet():
    request = json.loads((ROOT/'tests/fixtures/evidence/deck_merge_input.json').read_text(encoding='utf-8'))
    pallet, orders, settings, gripper = parse_plan_request(request)
    result = plan_order(pallet, orders, settings=settings, gripper=gripper)
    replay = load_result(result_to_contract(result))

    assert replay.termination_reason == 'completed'
    assert replay.pallet_count == 1 and replay.box_count == 30
    assert replay.pallets[0].used_height <= 750
    assert replay.support_ratio_threshold == settings.support_ratio == .95
    assert not p.validate_result(replay)
    assert not q.check_floor(replay)
    assert open_entry_certificate(replay.pallets[0], gripper)


def test_single_level_lower_platform_is_a_missing_event_not_an_order_exception():
    before=field()
    assert 15 not in c.event_cuts(before.pallets[0])
    assert next(c.exchange_cuts(before.pallets[0],before,lambda:None))==15
    mapping={o.order_id:'ANONYMOUS-'+str(i) for i,o in enumerate(before.orders)}
    renamed=replace(before,orders=[replace(o,order_id=mapping[o.order_id]) for o in before.orders],
        pallets=[p.PalletPlan(plan.pallet_id,[replace(b,order_id=mapping[b.order_id])
            for b in plan.placements]) for plan in before.pallets])
    assert list(c.exchange_cuts(renamed.pallets[0],renamed,lambda:None))==list(
        c.exchange_cuts(before.pallets[0],before,lambda:None))


def test_healthy_ground_batch_is_not_forced_to_rebuild():
    from palletizing_algorithm.models import Order,Placement,PackingResult,PalletSpec
    orders=[Order('X',200,200,200,2),Order('Y',200,200,150,2)]
    boxes=[Placement(1,i+1,'X' if i<2 else 'Y',i%2+1,i*200,0,0,
                     200,200,200 if i<2 else 150,0,1.) for i in range(4)]
    r=PackingResult(PalletSpec(1000,800,1500),orders,[p.PalletPlan(1,boxes)])
    assert not list(c.exchange_cuts(r.pallets[0],r,lambda:None))


def test_two_small_supports_do_not_become_ninety_percent_by_rounding():
    from palletizing_algorithm.models import Order,Placement
    r=field()
    big=Order('FUTURE',500,330,225,1)
    # This is an area-upper-bound test only, not an executable floating plan.
    small=[Placement(1,i+1,'BASE',i+1,i*320,0,500,320,230,170,0,1.) for i in range(2)]
    plan=p.PalletPlan(1,small)
    assert sum(b.length*b.width for b in small)/(big.length*big.width)==pytest.approx(.8921212121)
    assert c._capacity_bound(plan,r,[big])==0


def test_failed_best_raw_branch_does_not_hide_another_complete_family(monkeypatch):
    from palletizing_algorithm.candidate_completion import finish
    before=finish(field(),lambda:None,plan_indices={0})
    proposals=list(c.suffix_candidates(before,0,15,lambda:None))
    assert len(proposals)>=2
    actual=q.consider
    attempts=[]
    boundaries=[]
    generator=c.suffix_candidates
    def record_suffix(reference,index,cut,tick,include_next=False):
        boundaries.append(include_next)
        yield from generator(reference,index,cut,tick,include_next)
    def one_source(plan,reference,tick):
        if plan.pallet_id==1: yield 15
    def try_branch(reference,plans,*args,**kwargs):
        attempts.append(plans)
        # Model one direction/path rejection; no support or sweep is relaxed.
        if len(attempts)==1: return reference
        return actual(reference,plans,*args,**kwargs)
    monkeypatch.setattr(c,'exchange_cuts',one_source)
    monkeypatch.setattr(c,'suffix_candidates',record_suffix)
    monkeypatch.setattr(q,'consider',try_branch)
    token=q.begin_session()
    try:
        after=c.improve_platform_exchanges(before,lambda:None)
        assert len(attempts)>=2 and after is not before
        assert boundaries==[True,False]
        assert not p.validate_result(after) and not q.check_floor(after)
        assert after.pallets[0].used_height<=1390
        assert q.identity_matches(before,after.pallets)
    finally: q.end_session(token)


def test_cancelled_new_lane_propagates_and_budget_keeps_certified_order():
    before=field()
    def cancelled(): raise p.OptimizationCancelled()
    with pytest.raises(p.OptimizationCancelled): c.improve_platform_exchanges(before,cancelled)
    def exhausted(): raise p.OptimizationBudgetExceeded('time_limit')
    after=c.improve_platform_exchanges(before,exhausted)
    assert after.pallets==before.pallets and after.termination_reason=='time_limit'
