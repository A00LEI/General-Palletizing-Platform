"""Versioned, local pending checks; no order-specific production branches."""
from dataclasses import replace

import pytest

from palletizing_algorithm import packing as p,quality as q,platform_completion as c
from palletizing_algorithm.models import Order,Placement,PackingResult,PalletSpec,PalletPlan


def sample():
    orders=[Order('PLATFORM',200,200,100,2),Order('TAIL',200,200,80,1)]
    first=Placement(1,1,'PLATFORM',1,0,0,0,200,200,100,0,1.)
    second=replace(first,sequence=2,box_index=2,x=200)
    tail=Placement(2,1,'TAIL',1,0,0,0,200,200,80,0,1.)
    return PackingResult(PalletSpec(1000,800,1500),orders,
                         [PalletPlan(1,[first,second]),PalletPlan(2,[tail])])


def test_original_good_branch_is_preserved_and_replacement_is_rechecked(monkeypatch):
    before=sample()
    calls=[]
    def inspect(reference,tick,*,plan_indices=None):
        calls.append((reference,plan_indices)); return reference
    monkeypatch.setattr(c,'improve_suffixes',inspect)
    token=q.begin_session()
    try:
        assert c.inspect_suffix_checks(before,lambda:None) is before
        assert calls==[(before,None)]
        changed=replace(before,pallets=[before.pallets[0],PalletPlan(2,
            [replace(before.pallets[1].placements[0],x=17)])])
        assert c.complete_pending_suffix_checks(changed,lambda:None) is changed
        assert calls==[(before,None),(changed,{0,1})]
        assert q.session_summary()['counts']['suffix_check_invalidated_scopes']==2
        assert c.complete_pending_suffix_checks(changed,lambda:None) is changed
        assert len(calls)==2
    finally: q.end_session(token)


def test_later_change_only_invalidates_its_source_and_previous_boundary(monkeypatch):
    before=sample()
    third=PalletPlan(3,[replace(before.pallets[1].placements[0],pallet_id=3)])
    before=replace(before,pallets=before.pallets+[third])
    calls=[]
    def inspect(reference,tick,*,plan_indices=None):
        calls.append(plan_indices); return reference
    monkeypatch.setattr(c,'improve_suffixes',inspect)
    token=q.begin_session()
    try:
        c.inspect_suffix_checks(before,lambda:None)
        c.complete_pending_suffix_checks(before,lambda:None)
        changed=replace(before,pallets=before.pallets[:2]+[PalletPlan(3,
            [replace(third.placements[0],y=11)])])
        c.complete_pending_suffix_checks(changed,lambda:None)
        assert calls==[None,{1,2}]
    finally: q.end_session(token)


def test_completion_output_does_not_restart_allowance(monkeypatch):
    before=sample()
    after=replace(before,pallets=[PalletPlan(1,[replace(b,x=b.x+1)
        for b in before.pallets[0].placements]),before.pallets[1]])
    calls=[]
    def inspect(reference,tick,*,plan_indices=None):
        calls.append(plan_indices); return after
    monkeypatch.setattr(c,'improve_suffixes',inspect)
    token=q.begin_session()
    try:
        assert c.inspect_suffix_checks(before,lambda:None) is after
        assert c.complete_pending_suffix_checks(before,lambda:None) is before
        assert c.complete_pending_suffix_checks(after,lambda:None) is after
        assert len(calls)==1
    finally: q.end_session(token)


def test_scope_key_keeps_order_identity_sequence_and_physical_settings():
    before=sample()
    key=c._suffix_scope_keys(before)
    for change in (dict(support_ratio_threshold=.95),dict(squeeze_risk_clearance=21),
                   dict(transition_height_factor=.7),dict(box_gap=0)):
        assert c._suffix_scope_keys(replace(before,**change))!=key
    for change in (dict(order_id='ANONYMOUS'),dict(sequence=7),dict(x=1e-8)):
        plan=before.pallets[0]
        updated=replace(before,pallets=[PalletPlan(1,
            [replace(plan.placements[0],**change),*plan.placements[1:]]),before.pallets[1]])
        assert c._suffix_scope_keys(updated)!=key


def test_budget_and_cancel_do_not_mark_unfinished_source_as_inspected(monkeypatch):
    before=sample()
    token=q.begin_session()
    try:
        c.inspect_suffix_checks(before,lambda:None)
        before=replace(before,pallets=[before.pallets[0],PalletPlan(2,
            [replace(before.pallets[1].placements[0],x=7)])])
        seen=set(q._SESSION.get()['suffix_check_queue']['seen'])
        def exhausted(): raise p.OptimizationBudgetExceeded('node_limit')
        after=c.complete_pending_suffix_checks(before,exhausted)
        assert after.pallets==before.pallets and after.termination_reason=='node_limit'
        assert q._SESSION.get()['suffix_check_queue']['seen']==seen
        def cancelled(): raise p.OptimizationCancelled()
        with pytest.raises(p.OptimizationCancelled):
            c.complete_pending_suffix_checks(before,cancelled)
        assert q._SESSION.get()['suffix_check_queue']['seen']==seen
    finally: q.end_session(token)


def test_no_session_no_queue_and_failed_task_do_not_start_new_work(monkeypatch):
    before=sample()
    def forbidden(*args,**kwargs): pytest.fail('unexpected added full postprocessing')
    monkeypatch.setattr(c,'improve_suffixes',forbidden)
    assert c.complete_pending_suffix_checks(before,lambda:None) is before
    token=q.begin_session()
    try:
        assert c.complete_pending_suffix_checks(before,lambda:None) is before
        q._SESSION.get()['suffix_check_queue']={'initial':c._suffix_scope_keys(before),'seen':set()}
        failed=replace(before,termination_reason='node_limit')
        assert c.complete_pending_suffix_checks(failed,lambda:None) is failed
    finally: q.end_session(token)
