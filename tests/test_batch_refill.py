"""Complete same-SKU alternatives, threshold support, real gaps and rollback."""
from collections import Counter
from dataclasses import replace
import json
from pathlib import Path

import pytest

from palletizing_algorithm import packing as p, validate_result
from palletizing_algorithm import batch_refill as b
from palletizing_algorithm.models import PalletPlan
from palletizing_algorithm.structural import material_score
from palletizing_viewer.result_adapter import packing_result_from_contract


@pytest.fixture
def field():
    path = Path(__file__).parent / 'fixtures/batch_refill_field150.json'
    return packing_result_from_contract(json.loads(path.read_text(encoding='utf-8')))


@pytest.fixture
def single(field):
    plan = field.pallets[1]
    counts = Counter(x.order_id for x in plan.placements)
    plan = PalletPlan(1, [replace(x, pallet_id=1) for x in plan.placements])
    result = replace(field, pallets=[plan], orders=[replace(o, quantity=counts[o.order_id])
                     for o in field.orders if o.order_id in counts], sku_layer_analysis=[])
    assert not validate_result(result)
    return result


def test_whole_batch_rebuilds_low_strip_and_fills_following_slots(single):
    original = single.pallets[0]
    result = b.improve_terminal_batches(single, lambda: None)
    after = result.pallets[0]
    assert after.used_height == 900 < original.used_height
    from geometry_assertions import assert_rigid_translation
    assert_rigid_translation(original.placements[:20],after.placements[:20])
    assert Counter((x.order_id,x.box_index) for x in after.placements) == Counter(
        (x.order_id,x.box_index) for x in original.placements)
    sku = original.placements[-1].order_id
    assert sum(x.order_id == sku and x.z == 475 for x in after.placements) == 4
    assert len({x.order_id for x in after.placements[20:]}) == 1
    assert any(x.support_ratio < .999 for x in after.placements[20:])
    assert min(x.support_ratio for x in after.placements) >= single.support_ratio_threshold
    assert material_score(after.placements, single.pallet, single.box_gap) <= material_score(
        original.placements, single.pallet, single.box_gap)
    assert not validate_result(result)
    assert single.pallets[0] is original  # Never mutate the fallback.


@pytest.mark.parametrize('threshold', [.9, .98, 1.0])
def test_support_uses_request_threshold_not_an_extra_full_support_gate(single, threshold):
    reference = replace(single, support_ratio_threshold=threshold)
    result = b.improve_terminal_batches(reference, lambda: None)
    assert min(x.support_ratio for x in result.pallets[0].placements) >= threshold-1e-7
    assert not validate_result(result)
    if threshold == 1.0:
        assert sum(x.z == 475 and x.order_id == single.pallets[0].placements[-1].order_id
                   for x in result.pallets[0].placements) <= 3


def test_sequential_fill_removes_last_high_slot_instead_of_leaving_an_internal_hole(single):
    plan = single.pallets[0]
    batch, prefix = plan.placements[20:], plan.placements[:20]
    order = replace(next(o for o in single.orders if o.order_id == batch[0].order_id), quantity=10)
    state = p._SearchState((p._SearchPallet(tuple(prefix)),), (10,))
    for box in (batch[0], replace(batch[1], x=832.5, y=550, z=475)):
        state = b._place(state, order, (box.z, ((box.x,box.y,box.rotation_z_deg),), 1, 1), single)
        assert state is not None
    complete = b._fill_original_slots(state, order, batch, single)
    assert complete is not None and complete.remaining == (0,)
    remaining = complete.pallets[0].placements[22:]
    assert [(x.x,x.y,x.z) for x in remaining] == [(x.x,x.y,x.z) for x in batch[1:-1]]


def test_every_alternative_can_fail_paths_without_forcing_low_fill(single, monkeypatch):
    calls = []
    monkeypatch.setattr('palletizing_algorithm.repacking._accept_geometry',
                        lambda *args: calls.append(1))
    result = b.improve_terminal_batches(single, lambda: None)
    assert result is single
    assert 0 < len(calls) <= b.PATH_LIMIT


def test_no_structural_gain_keeps_the_original(single, monkeypatch):
    monkeypatch.setattr('palletizing_algorithm.quality.improves_plan', lambda *args: False)
    monkeypatch.setattr('palletizing_algorithm.repacking._accept_geometry',
                        lambda *args: pytest.fail('No worthwhile complete geometry: do not search paths'))
    assert b.improve_terminal_batches(single, lambda: None) is single


def test_cancel_propagates_and_budget_returns_a_complete_unchanged_plan(single):
    def cancel():
        raise p.OptimizationCancelled()
    with pytest.raises(p.OptimizationCancelled):
        b.improve_terminal_batches(single, cancel)
    def budget():
        raise p.OptimizationBudgetExceeded('node_limit')
    result = b.improve_terminal_batches(single, budget)
    assert result.termination_reason == 'node_limit'
    assert result.pallets == single.pallets
    assert single.termination_reason == 'completed'
    assert not validate_result(result)


def test_seed_and_path_limits_do_not_expand_with_number_of_offsets(single):
    before = single.pallets[0]
    batch = before.placements[20:]
    order = replace(next(o for o in single.orders if o.order_id == batch[0].order_id), quantity=10)
    state = p._SearchState((p._SearchPallet(tuple(before.placements[:20])),), (10,))
    options = b._options(state, order, single, lower_than=900)
    seeds = b._diverse_seeds(options)
    assert 1 < len(seeds) <= b.SEED_LIMIT
    assert any(o[2] < max(s[2] for s in seeds) for o in seeds)
    assert len({o[2] for o in seeds if o[0] == 475}) > 1


def test_strict_height_relocation_diversity_reuses_the_same_budget():
    moves = [(float(i),0.,0.) for i in range(90)] + [(700.,345.,-255.),(100.,400.,-255.)]
    assert p._select_support_relocations(moves,64) == moves[:64]
    with p._strict_local_refinement(True):
        assert p._select_support_relocations(moves,64,preserve_lower_levels=False) == moves[:64]
        selected = p._select_support_relocations(moves,64)
        assert len(selected) == 64
        assert (700.,345.,-255.) in selected and (100.,400.,-255.) in selected
        assert selected[:60] == moves[:60]


def test_closed_hole_never_becomes_solid_support(single):
    geometry = ((0.,100.,0.,100.,0.,100.), (300.,400.,0.,100.,0.,100.))
    # Bounding hints may span disconnected supports; actual placement may not.
    from palletizing_algorithm import Order, PalletSpec, GripperSpec, Placement
    boxes = tuple(Placement(1,i+1,'BASE',i+1,x,0,0,100,100,100,0,1)
                  for i,x in enumerate((0.,300.)))
    order = Order('X',400,100,50,2)
    ref = replace(single, pallet=PalletSpec(400,100,500), gripper=GripperSpec(20,20,0,20,20))
    state = p._SearchState((p._SearchPallet(boxes),),(2,))
    assert b._place(state,order,(100,((0.,0.,0),),1,1),ref) is None


def test_rebuild_is_deterministic_and_uses_sku_identity_not_display_name(single):
    first = b.improve_terminal_batches(single, lambda: None)
    second = b.improve_terminal_batches(single, lambda: None)
    assert first.pallets == second.pallets
    mapping = {o.order_id: 'SKU'+str(i) for i,o in enumerate(single.orders)}
    renamed = replace(single, orders=[replace(o,order_id=mapping[o.order_id]) for o in single.orders],
        pallets=[PalletPlan(1,[replace(x,order_id=mapping[x.order_id]) for x in single.pallets[0].placements])])
    result = b.improve_terminal_batches(renamed, lambda: None)
    assert not validate_result(result)
    assert [(x.origin,x.rotation_z_deg) for x in result.pallets[0].placements] == [
        (x.origin,x.rotation_z_deg) for x in first.pallets[0].placements]


def test_runtime_identity_includes_new_strategy_module():
    from palletizing_algorithm.runtime_identity import IDENTITY_FILES
    assert 'batch_refill.py' in IDENTITY_FILES


@pytest.mark.parametrize('transform', ['transpose', 'mirror_y'])
def test_space_strategy_handles_transposed_and_mirrored_orders(single, transform):
    def box(value):
        if transform == 'transpose':
            pose = value.transition_pose
            return replace(value, x=value.y, y=value.x, length=value.width, width=value.length,
                           transition_pose_value=(pose[1],pose[0],*pose[2:]))
        pose = value.transition_pose
        return replace(value, y=single.pallet.width-value.front,
                       transition_pose_value=(pose[0],single.pallet.width-pose[1],*pose[2:]))
    if transform == 'transpose':
        reference = replace(single,
            pallet=replace(single.pallet,length=single.pallet.width,width=single.pallet.length),
            gripper=replace(single.gripper,length=single.gripper.width,width=single.gripper.length),
            orders=[replace(o,length=o.width,width=o.length) for o in single.orders])
    else:
        reference = replace(single)
    reference = replace(reference,pallets=[PalletPlan(1,[box(v) for v in single.pallets[0].placements])])
    assert not validate_result(reference)
    result = b.improve_terminal_batches(reference,lambda:None)
    assert not validate_result(result)
    assert result.pallets[0].used_height <= reference.pallets[0].used_height
    assert material_score(result.pallets[0].placements,result.pallet,result.box_gap) <= material_score(
        reference.pallets[0].placements,reference.pallet,reference.box_gap)


def test_non_strict_mode_keeps_all_actual_safety_checks(single):
    reference = replace(single,strict_construction_height=False)
    result = b.improve_terminal_batches(reference,lambda:None)
    assert not validate_result(result)
    assert result.pallets[0].used_height <= reference.pallets[0].used_height
    assert all(v.support_ratio >= reference.support_ratio_threshold-1e-7 for v in result.pallets[0].placements)


def test_strategy_module_alone_changes_service_digest(tmp_path):
    from palletizing_algorithm.runtime_identity import implementation_digest
    path = tmp_path/'batch_refill.py'
    path.write_text('# before\n',encoding='utf-8')
    old = implementation_digest(tmp_path)
    path.write_text('# after\n',encoding='utf-8')
    assert implementation_digest(tmp_path) != old


def test_raw_thin_slice_proxy_cannot_reject_normalised_complete_lowering(single, monkeypatch):
    original = single.pallets[0]
    improved = b.improve_terminal_batches(single,lambda:None).pallets[0]
    assert improved.used_height < original.used_height
    key = p._placement_geometry_key(original.placements)
    monkeypatch.setattr(p,'_upper_balance_score',lambda boxes,pallet:
                        (0.,0.) if p._placement_geometry_key(boxes)==key else (1.,1.))
    assert b._physical_nonregression(original,improved,single)
    assert not validate_result(replace(single,pallets=[improved]))
