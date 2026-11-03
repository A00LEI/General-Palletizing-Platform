"""Origin-independent completion, exact reuse and transactional rollback."""
from dataclasses import replace
from pathlib import Path

import pytest

from palletizing_algorithm import quality as q,packing as p,validate_result
from palletizing_algorithm import candidate_completion as c
from palletizing_viewer.result_adapter import packing_result_from_contract as load

ROOT=Path(__file__).parents[1]


def example():
    return load(ROOT/'tests/fixtures/evidence/platform_exchange_before.json')


def test_existing_neighbourhood_is_applied_once_to_the_final_geometry(monkeypatch):
    from palletizing_algorithm import structural as s
    before=example()
    calls=[]
    original=s.repair_support_assemblies
    def counted(*args,**kwargs):
        calls.append(kwargs['plan_indices'])
        return original(*args,**kwargs)
    monkeypatch.setattr(s,'repair_support_assemblies',counted)
    token=q.begin_session()
    try:
        after=c.finish(before,lambda:None,plan_indices={0})
        assert q.score(after)[:-1]<q.score(before)[:-1]
        assert after.pallets[1:]==before.pallets[1:]
        assert not validate_result(after)
        assert c.finish(after,lambda:None,plan_indices={0}) is after
        # An independently materialised same input reuses the old completion;
        # it does not restart the six-path allowance.
        replay=c.finish(example(),lambda:None,plan_indices={0})
        assert q.score(replay)==q.score(after)
        assert calls==[{0}]
    finally: q.end_session(token)


@pytest.mark.parametrize('source',['main_complete','platform_suffix','construction_archive'])
def test_macro_origin_does_not_change_completion_or_commit(source):
    before=example()
    proposed=load(ROOT/'tests/fixtures/evidence/platform_exchange_witness.json')
    token=q.begin_session()
    try:
        after=q.consider(before,proposed.pallets,source,complete=True)
        assert after is not before and not validate_result(after)
        assert q.score(after)[:-1]<q.score(before)[:-1]
        assert after.pallets[0].used_height==1390
        assert q.session_summary()['counts']['completion_changed_pallet']==1
    finally: q.end_session(token)


def test_completion_fingerprint_keeps_physical_settings_sequence_and_real_identity():
    before=example()
    plan=before.pallets[0]
    key=c._fingerprint(plan,before)
    for change in (dict(support_ratio_threshold=.91),dict(squeeze_risk_clearance=21),
                   dict(transition_height_factor=.7),dict(box_gap=10)):
        assert c._fingerprint(plan,replace(before,**change))!=key
    for change in (dict(x=plan.placements[0].x+1e-8),dict(order_id='OTHER_REAL_ID'),dict(sequence=99)):
        other=p.PalletPlan(plan.pallet_id,[replace(plan.placements[0],**change),*plan.placements[1:]])
        assert c._fingerprint(other,before)!=key


def test_local_commits_do_not_recursively_complete(monkeypatch):
    before=example()
    def unexpected(*args,**kwargs): raise AssertionError('unexpected recursive completion')
    monkeypatch.setattr(c,'prepare',unexpected)
    assert q.consider(before,before.pallets,'local') is before


def test_failed_macro_path_or_budget_never_commits(monkeypatch):
    from palletizing_algorithm import repacking
    before=example()
    proposed=load(ROOT/'tests/fixtures/evidence/platform_exchange_witness.json')
    monkeypatch.setattr(repacking,'_accept_geometry',lambda *a:None)
    assert q.consider(before,proposed.pallets,'failed_macro',complete=True) is before
    monkeypatch.undo()
    token=q.begin_session()
    try:
        def stop(): raise p.OptimizationBudgetExceeded('node_limit')
        q.set_tick(stop)
        after=q.consider(before,proposed.pallets,'budget_macro',complete=True)
        assert after.pallets==before.pallets and after.termination_reason=='node_limit'
        def cancel(): raise p.OptimizationCancelled()
        q.set_tick(cancel)
        with pytest.raises(p.OptimizationCancelled):
            q.consider(before,proposed.pallets,'cancel_macro',complete=True)
    finally: q.end_session(token)


def test_initial_completion_checkpoint_returns_budget_incumbent():
    before=example()
    def stop(): raise p.OptimizationBudgetExceeded('node_limit')
    after=c.finish(before,stop)
    assert after.pallets==before.pallets and after.termination_reason=='node_limit'
