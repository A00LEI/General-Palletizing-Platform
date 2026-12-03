"""Independent support faces and downstream space, without orientation preferences."""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from palletizing_algorithm import load_result, parse_plan_request, plan_order, result_to_contract
from palletizing_algorithm import GripperSpec, Order, PalletPlan, PalletSpec, Placement
from palletizing_algorithm import packing as p, platform_completion as c, quality as q
from palletizing_algorithm.structural import open_entry_certificate


ROOT = Path(__file__).parents[1]


def test_independent_support_order_automatically_improves_complete_quality():
    request = json.loads((ROOT / 'tests/fixtures/evidence/independent_support_input.json').read_text(encoding='utf-8'))
    pallet, orders, settings, gripper = parse_plan_request(request)
    assert settings.time_limit_seconds is None and settings.max_search_nodes is None
    assert settings.strict_construction_height and settings.support_ratio == .8

    result = plan_order(pallet, orders, settings=settings, gripper=gripper)
    replay = load_result(result_to_contract(result))
    assert replay.termination_reason == 'completed'
    assert replay.box_count == 60 and replay.pallet_count <= 2
    assert not p.validate_result(replay)
    assert not q.check_floor(replay)
    assert all(open_entry_certificate(plan, gripper) for plan in replay.pallets)
    # The previous complete quality began (0, 2, 5300), with a 1450 mm first
    # pallet. Check actual improvement, not an exact orientation or witness.
    assert q.score(replay)[:3] < (0, 2, 5300)
    assert replay.pallets[0].used_height < 1450


def test_separate_faces_can_each_carry_a_larger_carton_at_configured_support():
    pallet = PalletSpec(1000, 800, 1000)
    order = Order('UPPER', 480, 280, 150, 2)
    bases = tuple(Placement(1, i+1, 'BASE', i+1, x, 0, 0,
                            400, 300, 200, 0, 1.) for i, x in enumerate((0, 600)))
    search = p._SearchPallet(bases)
    options = list(c._independent_support_options(search.geometry, pallet, order, .8, 10))
    groups = [option for option in options if option[2] == 2]
    assert groups
    for _z, slots, _count, _fill in groups:
        for x, y, rotation in slots:
            length, width = (480, 280) if rotation == 0 else (280, 480)
            # Each carton has one sufficient parent; the union of two distant
            # faces must not be mistaken for a single solid support rectangle.
            individual = [p.calculate_support(x, y, 200, length, width, [base])[0]
                          for base in bases]
            assert max(individual) == pytest.approx(5 / 6)
    state = p._SearchState((search,), (2,))
    assert any(c._resolve_group(state, order, pallet, .8, 10,
                               GripperSpec(100, 100, 0, 20, 40), (option,))
               is not None for option in groups)
    assert not list(c._independent_support_options(search.geometry, pallet, order, .9, 10))


def test_independent_overhang_must_fit_boundary_and_avoid_higher_neighbour():
    pallet = PalletSpec(1000, 800, 1000)
    order = Order('UPPER', 480, 280, 150, 1)
    face = (600., 1000., 300., 600., 0., 200.)
    options = list(c._independent_support_options((face,), pallet, order, .8, 10))
    assert options
    for _z, slots, _count, _fill in options:
        for x, y, rotation in slots:
            length, width = (480, 280) if rotation == 0 else (280, 480)
            assert 0 <= x <= pallet.length-length
            assert 0 <= y <= pallet.width-width
    assert any((520., 300., 0) in slots for _z, slots, _count, _fill in options)
    obstacle = (450., 590., 280., 620., 0., 300.)
    assert not list(c._independent_support_options((face, obstacle), pallet, order, .8, 10))


def test_independent_support_candidates_follow_geometry_when_axes_are_exchanged():
    pallet = PalletSpec(1000, 800, 1000)
    order = Order('UPPER', 480, 280, 150, 2)
    geometry = ((0., 400., 0., 300., 0., 200.),
                (600., 1000., 0., 300., 0., 200.))
    original = {(z, x, y, rotation)
                for z, slots, count, _fill in c._independent_support_options(
                    geometry, pallet, order, .8, 10) if count == 1
                for x, y, rotation in slots}
    swapped = tuple((y, front, x, right, bottom, top)
                    for x, right, y, front, bottom, top in geometry)
    actual = {(z, x, y, rotation)
              for z, slots, count, _fill in c._independent_support_options(
                  swapped, PalletSpec(800, 1000, 1000), order, .8, 10) if count == 1
              for x, y, rotation in slots}
    assert actual == {(z, y, x, 90-rotation) for z, x, y, rotation in original}


def test_future_capacity_counts_disjoint_actions_but_not_the_next_height():
    pallet = PalletSpec(1000, 800, 1000)
    order = Order('NEXT', 400, 200, 150, 12)
    # A broad deck holds five cartons. A separate 380 x 200 face holds one
    # at 95% support; higher neighbours prevent a single six-carton template.
    boxes = [Placement(1, i+1, 'FIXED-'+str(i), 1, x, y, z, length, width, height, 0, 1.)
             for i, (x, y, z, length, width, height) in enumerate((
                 (0, 0, 0, 1000, 800, 200),
                 (0, 0, 200, 1000, 400, 200),
                 (0, 400, 200, 1000, 200, 400),
                 (0, 600, 200, 380, 200, 200),
                 (400, 600, 200, 600, 200, 400)))]
    plan = PalletPlan(1, boxes)
    tool = GripperSpec(100, 100, 0, 20, 40)
    reference = SimpleNamespace(pallet=pallet, support_ratio_threshold=.9,
                                box_gap=0, gripper=tool)
    state = p._SearchState((p._SearchPallet(tuple(boxes)),), (order.quantity,))
    first = c._best_action(state, order, pallet, .9, 0, tool, 'height_cost', extended=True)
    assert first is not None and (first[0][0], first[0][2]) == (400, 5)
    second = c._best_action(first[1], order, pallet, .9, 0, tool, 'height_cost', extended=True)
    assert second is not None and (second[0][0], second[0][2]) == (400, 1)
    assert second[1].pallets[0].placements[-1].support_ratio == pytest.approx(.95)
    third = c._best_action(second[1], order, pallet, .9, 0, tool, 'height_cost', extended=True)
    assert third is not None and third[0][0] == 550
    capacity = -c._future_capacity(plan, reference, [order], extended=True)
    assert capacity == 6
    assert capacity <= c._capacity_bound(plan, reference, [order])
