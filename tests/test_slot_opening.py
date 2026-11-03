"""Joint lower-slot opening must be generic, bounded and fully certified."""
from dataclasses import replace
from pathlib import Path

import pytest

from palletizing_algorithm import assemblies as a,packing as p,quality as q,structural as s
from palletizing_algorithm.models import PalletPlan
from palletizing_viewer.result_adapter import packing_result_from_contract as load

FIXTURES=Path(__file__).parent/'fixtures/quality_v1_3'


@pytest.fixture
def field():
    return load(FIXTURES/'slot_opening_regression.json')


def best_proposal(reference):
    best=reference
    for index,plan in enumerate(reference.pallets):
        for candidate in a.slot_opening_candidates(plan,reference,lambda:None):
            plans=list(best.pallets)
            plans[index]=candidate
            best=q.consider(best,plans,'slot_test')
    return best


def test_joint_slot_opening_recovers_the_better_complete_geometry(field):
    after=best_proposal(field)
    accepted=load(FIXTURES/'field150_accepted.json')
    assert after is not field
    assert q.score(after)[:-1]<=q.score(accepted)[:-1]<q.score(field)[:-1]
    assert after.pallet_count==field.pallet_count
    assert [plan.used_height for plan in after.pallets]==[plan.used_height for plan in field.pallets]
    assert not p.validate_result(after) and not q.check_floor(after)
    old={(b.order_id,b.box_index):b for plan in field.pallets for b in plan.placements}
    assert any(b.z<old[b.order_id,b.box_index].z for plan in after.pallets for b in plan.placements)
    assert min(b.support_ratio for plan in after.pallets for b in plan.placements)+1e-7>=field.support_ratio_threshold


def test_shared_controller_uses_joint_candidates_without_growing_limits(field):
    candidates=list(a.candidates(field.pallets[2],field,lambda:None))
    assert 0<len(candidates)<=a.GEOMETRY_LIMIT==16
    assert s.ASSEMBLY_PATH_BUDGET==6
    after=s.repair_support_assemblies(field,lambda:None)
    assert q.score(after)[:-1]<=q.score(load(FIXTURES/'field150_accepted.json'))[:-1]
    assert not p.validate_result(after)


def test_renaming_skus_cannot_select_the_opening_geometry(field):
    expected=best_proposal(field)
    names={o.order_id:'RENAMED_'+str(i) for i,o in enumerate(field.orders)}
    renamed=replace(field,orders=[replace(o,order_id=names[o.order_id]) for o in field.orders],
        pallets=[PalletPlan(plan.pallet_id,[replace(b,order_id=names[b.order_id]) for b in plan.placements]) for plan in field.pallets])
    after=best_proposal(renamed)
    geometry=lambda r:[[(b.origin,b.length,b.width,b.height,b.rotation_z_deg) for b in plan.placements] for plan in r.pallets]
    assert geometry(after)==geometry(expected)
    assert not p.validate_result(after)


def test_failed_path_cannot_publish_an_opening(field,monkeypatch):
    monkeypatch.setattr('palletizing_algorithm.repacking._accept_geometry',lambda *a:None)
    assert best_proposal(field) is field


def test_slot_generation_budget_and_cancel_propagate(field):
    def interrupt():
        raise p.OptimizationCancelled()
    with pytest.raises(p.OptimizationCancelled):
        list(a.slot_opening_candidates(field.pallets[2],field,interrupt))
    def budget():
        raise p.OptimizationBudgetExceeded('node_limit')
    with pytest.raises(p.OptimizationBudgetExceeded):
        list(a.slot_opening_candidates(field.pallets[2],field,budget))
