from dataclasses import replace
import json
from pathlib import Path

import pytest

from palletizing_algorithm import packing as p, repacking as r, validate_result
from palletizing_algorithm.residual_space import space_fitting_blocks


def reference():
    from palletizing_viewer.result_adapter import packing_result_from_contract
    path = Path(__file__).resolve().parent / "fixtures/strategy_v1/history/pallet_result09102026.json"
    return packing_result_from_contract(json.loads(path.read_text(encoding="utf-8-sig")))


def test_remaining_strip_retains_four_longitudinal_boxes():
    result = reference()
    fixed = result.pallets[2].placements[:4]
    order = next(o for o in result.orders if o.order_id == result.pallets[2].placements[4].order_id)
    options = space_fitting_blocks(result.pallet, order, fixed, 0, 10)
    assert any(b.box_count == 4 and b.span_length == 427 and b.span_width == 1052
               for b, x, y, z in options)
    state = p._SearchState((p._SearchPallet(tuple(fixed)),), (10,))
    next_state = p._place_sku_layer_block(state, (order,), 0, result.pallet, .9, 0, result.gripper, True)
    added = next_state.pallets[0].placements[4:]
    assert len(added) == 4 and all(b.z == 0 for b in added)


def test_terminal_batch_refill_is_safe_and_improves_field_result():
    result = reference()
    candidates = [new for plans in r._floor_refill_candidates(result, lambda: None)
                  if (new := r._accept_geometry(result, plans)) is not None]
    assert candidates
    best = min(candidates, key=r._score)
    assert best.pallets[:2] == result.pallets[:2]
    assert best.pallet_count == 3 and best.box_count == 75
    assert best.pallets[2].used_height == 443
    assert r._score(best) < r._score(result)
    assert not validate_result(best)
    assert sorted((b.order_id,b.box_index) for b in best.pallets[2].placements) == sorted(
        (b.order_id,b.box_index) for b in result.pallets[2].placements)


def test_refill_cancel_and_budget_propagate():
    def cancelled():
        raise p.OptimizationCancelled()
    with pytest.raises(p.OptimizationCancelled):
        list(r._floor_refill_candidates(reference(), cancelled))
    def budget():
        raise p.OptimizationBudgetExceeded("node_limit")
    with pytest.raises(p.OptimizationBudgetExceeded):
        list(r._floor_refill_candidates(reference(), budget))


def test_gap_and_transposed_strips():
    from palletizing_algorithm import PalletSpec, Order, Placement
    pallet = PalletSpec(1100,1300,1500)
    obstacle = Placement(1,1,"BASE",1,0,0,0,1100,840,100,0,1)
    order = Order("X",427,263,253,10)
    options = space_fitting_blocks(pallet,order,[obstacle],10,10)
    assert options
    for b,x,y,z in options:
        assert y >= 850-1e-7
        assert x+b.span_length <= 1100+1e-7 and y+b.span_width <= 1300+1e-7
    assert any(b.box_count == 4 and b.span_width == 427 for b,x,y,z in options)


def test_floor_regions_include_internal_channel_and_avoid_upper_obstacle():
    from palletizing_algorithm.residual_space import _floor_regions
    # The same two walls can be at any height: their XY projection stays blocked.
    regions = _floor_regions(1000, 1000, ((0,200,0,1000),(600,1000,0,1000)), 10)
    assert (210,0,380,1000) in regions
    assert regions == _floor_regions(1000,1000,((0,200,0,1000),(600,1000,0,1000)),10)


def test_refill_refuses_path_failure_and_preserves_original(monkeypatch):
    from palletizing_algorithm.approach import ApproachPathError
    result = reference()
    original = [list(p.placements) for p in result.pallets]
    def blocked(*args, **kwargs):
        raise ApproachPathError("blocked local refill")
    monkeypatch.setattr(r, "assign_transition_poses", blocked)
    for plans in r._floor_refill_candidates(result, lambda: None):
        assert r._accept_geometry(result, plans) is None
    assert [list(p.placements) for p in result.pallets] == original
