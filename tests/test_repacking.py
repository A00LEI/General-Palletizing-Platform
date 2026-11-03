from collections import Counter
from dataclasses import replace
import json
from pathlib import Path

import pytest

from palletizing_algorithm import Order, PalletSpec, GripperSpec, validate_result
from palletizing_algorithm.models import PackingResult
from palletizing_algorithm import packing as p, repacking as r
from palletizing_algorithm.approach import ApproachPathError


def field_result():
    from palletizing_viewer.result_adapter import packing_result_from_contract
    # Frozen 54-box/3-pallet regression, not the user's replaceable field file.
    path = Path(__file__).resolve().parent / "fixtures/repacking_field_54.json"
    if not path.exists():
        pytest.skip("Field regression fixture not included in this checkout")
    return packing_result_from_contract(json.loads(path.read_text(encoding="utf-8-sig")))


def test_failed_block_does_not_open_pallet_when_last_pallet_has_single_slots():
    reference = field_result()
    orders = reference.orders
    index = next(i for i, x in enumerate(orders) if 'SKU-0024' == x.order_id)
    state = p._SearchState(tuple(p._SearchPallet(tuple(x.placements))
                                 for x in reference.pallets[:2]),
                           tuple(x.quantity if i == index else 0
                                 for i, x in enumerate(orders)))
    singles = p._best_candidates_for_order(
        state, orders[index], reference.pallet, reference.support_ratio_threshold,
        reference.box_gap, anchor_limit_override=p.BASELINE_ANCHORS,
        gripper=reference.gripper, search_strategy="hybrid")
    assert any(x.pallet_index == 1 for x in singles)
    assert p._place_sku_layer_block(
        state, orders, index, reference.pallet, reference.support_ratio_threshold,
        reference.box_gap, reference.gripper, True) is None


def small_reference():
    return PackingResult(
        pallet=PalletSpec(610, 410, 600),
        orders=[Order("A", 300, 200, 100, 2), Order("B", 300, 200, 100, 2)],
        pallets=[], support_ratio_threshold=.95, beam_width=12, box_gap=10,
        gripper=GripperSpec(100, 100, 0, 30, 40))


def test_same_size_skus_share_one_layer_without_changing_identities():
    reference = small_reference()
    groups = r.dimension_groups(reference.orders)
    assert len(groups) == 1
    plans = r._grouped_greedy(reference, groups, lambda: None)
    candidate = r._accept_geometry(reference, plans)
    assert candidate is not None
    assert validate_result(candidate) == []
    assert candidate.pallet_count == 1
    assert candidate.pallets[0].used_height == 100
    assert Counter(x.order_id for x in candidate.pallets[0].placements) == {"A": 2, "B": 2}
    assert [x.box_index for x in candidate.pallets[0].placements] == [1, 2, 1, 2]


def test_height_difference_does_not_join_dimension_group():
    assert len(r.dimension_groups([Order("A", 300, 200, 100, 2),
                                   Order("B", 300, 200, 101, 2)])) == 2


def test_field_tail_merge_is_safe_deterministic_and_preserves_prefix():
    reference = field_result()
    calls = []
    plans = list(r._tail_candidates(reference, lambda: calls.append(1)))
    assert 0 < len(calls) < 1000
    assert plans == list(r._tail_candidates(reference, lambda: None))
    accepted = [candidate for items in plans
                if (candidate := r._accept_geometry(reference, items)) is not None]
    assert accepted
    best = min(accepted, key=r._score)
    assert best.pallet_count == 2
    assert best.box_count == 54
    assert validate_result(best) == []
    assert best.pallets[0] == reference.pallets[0]
    assert r._score(best) < r._score(reference)


def test_repack_rejects_unsafe_transition(monkeypatch):
    reference = small_reference()
    plans = r._grouped_greedy(reference, r.dimension_groups(reference.orders), lambda: None)

    def blocked(*args, **kwargs):
        raise ApproachPathError("fixture")

    monkeypatch.setattr(r, "assign_transition_poses", blocked)
    assert r._accept_geometry(reference, plans) is None


def test_optional_repack_obeys_budget_and_cancel():
    reference = field_result()

    def budget():
        raise p.OptimizationBudgetExceeded("node_limit")

    result = r.improve_result(replace(reference), budget)
    assert result.pallets == reference.pallets
    assert result.termination_reason == "node_limit"

    def cancel():
        raise p.OptimizationCancelled()

    with pytest.raises(p.OptimizationCancelled):
        r.improve_result(reference, cancel)


def test_tail_volume_bound_skips_impossible_merge():
    reference = field_result()
    reference = replace(reference, pallet=replace(reference.pallet, max_height=100))
    assert list(r._tail_candidates(reference, lambda: pytest.fail("must prefilter"))) == []


def test_cached_xy_projection_is_identical_to_deployed_reference():
    import ast
    import random
    import zipfile
    from palletizing_algorithm import Placement
    wheel = Path(__file__).resolve().parents[1] / (
        "deployment/wheelhouse/palletizing_algorithm-3.0.0-py3-none-any.whl")
    if not wheel.exists():
        pytest.skip("Deployed reference wheel unavailable")
    with zipfile.ZipFile(wheel) as archive:
        tree = ast.parse(archive.read("palletizing_algorithm/packing.py").decode("utf-8"))
    node = next(x for x in tree.body if isinstance(x, ast.FunctionDef)
                and x.name == "_projection_extreme_points")
    namespace = dict(vars(p))
    exec(compile(ast.Module(body=[node], type_ignores=[]), "old_projection", "exec"), namespace)
    old_projection = namespace["_projection_extreme_points"]
    rng = random.Random(20260909)
    pallet = PalletSpec(1300, 1100, 1500)
    for trial in range(20):
        boxes = [Placement(1, i + 1, str(i), 1, rng.randrange(0, 800),
                           rng.randrange(0, 700), 0, 300, 200, 100, 0, 1)
                 for i in range(8)]
        boxes += [replace(box, z=100, order_id="UPPER") for box in boxes[:4]]
        length, width = rng.randrange(200, 600), rng.randrange(150, 450)
        assert p._projection_extreme_points(boxes, length, width, pallet, 10) == (
            old_projection(boxes, length, width, pallet, 10))
