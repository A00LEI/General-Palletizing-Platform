"""Upper contacts must improve real geometry without weakening path/support gates."""
from collections import Counter
from dataclasses import replace
from pathlib import Path

import pytest

from palletizing_algorithm import packing as p
from palletizing_algorithm import repacking
from palletizing_algorithm import structural as s
from palletizing_algorithm.approach import (
    ApproachSettings, assign_transition_poses, transition_path_is_clear,
    transition_respects_squeeze_risks,
)
from palletizing_viewer.result_adapter import packing_result_from_contract


ROOT = Path(__file__).resolve().parents[1]


def _scheduled(result):
    settings = ApproachSettings(result.transition_height_factor,
        result.transition_horizontal_factor, result.vertical_approach_clearance,
        result.squeeze_risk_clearance)
    plans = []
    for plan in result.pallets:
        fresh = p._refresh_fixed_plan_geometry(plan.pallet_id, plan.placements,
            result.pallet, result.support_ratio_threshold, result.box_gap, result.gripper)
        assert fresh is not None, 'test fixture must have legal support and spacing'
        plans.extend(assign_transition_poses([fresh], support_threshold=result.support_ratio_threshold,
            gripper=result.gripper, settings=settings))
    result = replace(result, pallets=plans)
    assert p.validate_result(result) == []
    return result


def _field(squeeze=0):
    # The original whole order is a mandatory-height negative fixture now.
    # Preserve positive contact/rotation/identity/allowance invariants in an
    # independently constructed and certified scene, not a relabelled JSON.
    from strict_scenarios import contact_scene
    return contact_scene(squeeze)


def _synthetic(gap=0, columns=2, horizontal=.4, support_length=None,
               base_height=600, wall_on_floor=True, squeeze=30, offset=100):
    pallet = p.PalletSpec(1400, 800, 1500)
    base = p.Order('base', 1000-gap if support_length is None else support_length, 600, base_height, 1)
    wall = p.Order('wall', 200, 600, 1300 if wall_on_floor else 600, 1)
    target = p.Order('target', 200, 200, 200, columns * 2)
    boxes = [p.Placement(1, 1, base.order_id, 1, 0, 100, 0,
                         base.length, base.width, base.height, 0, 1),
             p.Placement(1, 2, wall.order_id, 1, 1000, 100,
                         0 if wall_on_floor else base_height,
                         wall.length, wall.width, wall.height, 0, 1)]
    for level in range(2):
        for column in range(columns):
            index = level * columns + column + 1
            boxes.append(p.Placement(1, len(boxes) + 1, 'target', index,
                800-offset, 150 + column * (200 + gap), base_height + level * 200,
                200, 200, 200, 0, 1))
    return _scheduled(p.PackingResult(pallet, [base, wall, target], [p.PalletPlan(1, boxes)],
        gripper=p.GripperSpec(100, 100, 0, 20, 20), box_gap=gap,
        transition_height_factor=.6, transition_horizontal_factor=horizontal,
        squeeze_risk_clearance=squeeze))


def _transform(result, mode):
    if mode == 'identity':
        return result
    pallet = result.pallet
    if mode == 'transpose':
        pallet = replace(pallet, length=pallet.width, width=pallet.length)
    square = {o.order_id for o in result.orders if o.length == o.width}
    plans = []
    for plan in result.pallets:
        boxes = []
        for box in plan.placements:
            if mode == 'mirror':
                box = replace(box, x=result.pallet.length-box.right, transition_pose_value=None)
            else:
                box = replace(box, x=box.y, y=box.x, length=box.width, width=box.length,
                    rotation_z_deg=0 if box.order_id in square else (box.rotation_z_deg+90)%180,
                    transition_pose_value=None)
            boxes.append(box)
        plans.append(p.PalletPlan(plan.pallet_id, boxes))
    return _scheduled(replace(result, pallet=pallet, pallets=plans))


def _by_id(plan):
    return {(b.order_id, b.box_index): b for b in plan.placements}


def _assert_paths(plan, result, squeeze=None):
    previous = []
    settings = ApproachSettings(result.transition_height_factor,
        result.transition_horizontal_factor, result.vertical_approach_clearance,
        result.squeeze_risk_clearance if squeeze is None else squeeze)
    for box in plan.placements:
        assert transition_path_is_clear(box.transition_pose, box, previous, result.gripper)
        assert transition_respects_squeeze_risks(box.transition_pose, box, previous, settings)
        _, center = p.calculate_support(box.x, box.y, box.z, box.length, box.width, previous)
        assert center
        assert box.transition_pose[3:] == box.placement_pose[3:]
        previous.append(box)
    assert s.open_entry_certificate(plan, result.gripper)


@pytest.mark.parametrize('squeeze', [0, 30])
@pytest.mark.parametrize('mode', ['identity', 'mirror', 'transpose'])
def test_field_contact_trade_uses_complete_policy_without_hidden_closed_holes(squeeze,mode):
    """A feasible historical move is not automatically better complete quality."""
    from palletizing_algorithm.quality import score
    before=_transform(_field(squeeze),mode)
    after=s.repair_support_assemblies(before,lambda:None)
    assert not p.validate_result(after)
    assert score(after)[:-1]<=score(before)[:-1]
    assert after.squeeze_risk_clearance==squeeze
    assert after.pallet_count==before.pallet_count
    assert after.pallets[0].used_height<=before.pallets[0].used_height
    assert Counter((b.order_id,b.box_index) for b in after.pallets[0].placements)==Counter(
        (b.order_id,b.box_index) for b in before.pallets[0].placements)
    _assert_paths(after.pallets[0],after)
    # A local contact benefit still must not buy a closed pocket under the
    # complete policy. Actual closed-pocket geometry has its own ring tests.
    old_mat,new_mat=(s.material_score(r.pallets[0].placements,r.pallet,r.box_gap) for r in (before,after))
    assert new_mat[0]<=old_mat[0]+1e-8


@pytest.mark.parametrize('mode', ['identity', 'mirror', 'transpose'])
@pytest.mark.parametrize('gap', [0, 10])
def test_full_support_upper_contacts_are_axis_independent_and_respect_gap(mode, gap):
    before = _transform(_synthetic(gap), mode)
    after = s.repair_support_assemblies(before, lambda: None)
    assert p.validate_result(after) == []
    assert after is not before
    old, new = _by_id(before.pallets[0]), _by_id(after.pallets[0])
    expected = (-(100-gap), 0) if mode == 'mirror' else ((0, 100-gap) if mode == 'transpose' else (100-gap, 0))
    from geometry_assertions import shift_of_static
    shift=shift_of_static(old,new,'target')
    for key, box in old.items():
        delta = (new[key].x-box.x-shift[0], new[key].y-box.y-shift[1])
        assert delta == pytest.approx(expected if box.order_id == 'target' else (0, 0),abs=2e-6)
        assert new[key].support_ratio == pytest.approx(1)
        assert new[key].load_path_support_ratio == pytest.approx(1)
    _assert_paths(after.pallets[0], after)


def test_field_candidate_exists_for_full_support_mixed_rotation_upper_group():
    before = _field()
    plan = before.pallets[0]
    old = _by_id(plan)
    sku = 'target'
    assert {b.rotation_z_deg for b in plan.placements if b.order_id == sku} == {0, 90}
    candidates = list(s._assembly_candidates(plan, before.pallet, before.box_gap))
    matches = [boxes for boxes in candidates if all(
        b.x-old[b.order_id, b.box_index].x == pytest.approx(120 if b.order_id == sku else 0)
        and (b.y, b.z) == (old[b.order_id, b.box_index].y, old[b.order_id, b.box_index].z)
        for b in boxes)]
    assert len(matches) == 1


def test_candidates_are_unique_and_fixed_bound_even_for_repeated_wall_levels():
    before = _field()
    boxes = list(s._assembly_candidates(before.pallets[0], before.pallet, before.box_gap))
    keys = [p._placement_geometry_key(items) for items in boxes]
    assert len(keys) == len(set(keys))
    assert len(keys) <= s.ASSEMBLY_CANDIDATE_LIMIT
    assert s.ASSEMBLY_CANDIDATE_LIMIT <= 24


def test_real_path_failure_rejects_contact_even_with_real_material_gain():
    before = _synthetic(columns=1, horizontal=0, wall_on_floor=False, support_length=1200)
    old = before.pallets[0]
    shifted = [replace(b, x=b.x+100, transition_pose_value=None) if b.order_id == 'target' else b
               for b in old.placements]
    geometry = p._refresh_fixed_plan_geometry(1, shifted, before.pallet, .9, 0, before.gripper)
    assert geometry is not None
    assert s.material_gain(old.placements, geometry.placements, before.pallet, 0)
    assert repacking._accept_geometry(before, [geometry]) is None
    after = s.repair_support_assemblies(before, lambda: None)
    assert after is before


def test_failed_open_entry_certificate_cannot_commit_any_partial_change(monkeypatch):
    before = _synthetic()
    snapshot = before.to_dict()
    calls = []
    def reject(*args):
        calls.append(True)
        return False
    monkeypatch.setattr(s, 'open_entry_certificate', reject)
    assert s.repair_support_assemblies(before, lambda: None) is before
    assert calls
    assert before.to_dict() == snapshot


def test_support_trade_can_be_accepted_at_configured_90_percent_with_real_gain(monkeypatch):
    before = _synthetic(columns=1, support_length=990, wall_on_floor=True)
    plan = before.pallets[0]
    moved = [replace(b, x=b.x+100, transition_pose_value=None) if b.order_id == 'target' else b
             for b in plan.placements]
    geometry = p._refresh_fixed_plan_geometry(1, moved, before.pallet, .9, 0, before.gripper)
    assert geometry is not None
    assert min(b.support_ratio for b in geometry.placements) == pytest.approx(.95)
    assert s.material_gain(plan.placements, geometry.placements, before.pallet, 0)
    monkeypatch.setattr(s, '_assembly_candidates', lambda *args: iter([moved]))
    after=s.repair_support_assemblies(before, lambda: None)
    assert after is not before and not p.validate_result(after)
    assert min(b.support_ratio for b in after.pallets[0].placements)>=before.support_ratio_threshold


def test_high_wall_proxy_does_not_replace_actual_entry_and_path_certification():
    before = _synthetic(columns=1, support_length=1000, base_height=200, wall_on_floor=True)
    assert s.low_entry_score(before.pallets, before.pallet)[0] > 0
    after=s.repair_support_assemblies(before, lambda: None)
    assert not p.validate_result(after)
    _assert_paths(after.pallets[0],after)


def test_tight_result_is_idempotent_and_performs_no_new_path_replay(monkeypatch):
    before = _synthetic()
    after = s.repair_support_assemblies(before, lambda: None)
    assert after is not before
    def unexpected(*args, **kwargs):
        pytest.fail('a tight fully supported assembly needs no expensive path replay')
    monkeypatch.setattr(repacking, '_accept_geometry', unexpected)
    assert s.repair_support_assemblies(after, lambda: None) is after


def test_path_replay_and_candidate_work_are_bounded(monkeypatch):
    before = _field()
    counts = Counter()
    original = repacking._accept_geometry
    def accept(*args, **kwargs):
        counts['path_replays'] += 1
        return original(*args, **kwargs)
    def tick():
        counts['ticks'] += 1
    monkeypatch.setattr(repacking, '_accept_geometry', accept)
    result = s.repair_support_assemblies(before, tick)
    assert result is not before
    from palletizing_algorithm import assemblies
    assert counts['ticks'] <= (s.ASSEMBLY_CANDIDATE_LIMIT+assemblies.EVENT_LIMIT+assemblies.GEOMETRY_LIMIT)*s.ASSEMBLY_MOVE_LIMIT
    assert 0 < counts['path_replays'] <= 6


def test_cancel_propagates_and_budget_keeps_valid_original():
    before = _field()
    def cancel():
        raise p.OptimizationCancelled()
    with pytest.raises(p.OptimizationCancelled):
        s.repair_support_assemblies(before, cancel)
    def budget():
        raise p.OptimizationBudgetExceeded('node_limit')
    stopped = s.repair_support_assemblies(before, budget)
    assert stopped.termination_reason == 'node_limit'
    assert p.validate_result(stopped) == []
    assert p._placement_geometry_key(stopped.pallets[0].placements) == p._placement_geometry_key(before.pallets[0].placements)


def test_existing_support_alignment_with_no_material_change_still_gets_certified(monkeypatch):
    # Existing structural capability: a 5 mm correction improves support, not contact.
    orders = [p.Order('wall', 100, 100, 600, 1), p.Order('pair', 100, 100, 100, 2)]
    boxes = [p.Placement(1, 1, 'wall', 1, 210, 100, 0, 100, 100, 600, 0, 1),
             p.Placement(1, 2, 'pair', 1, 100, 100, 0, 100, 100, 100, 0, 1),
             p.Placement(1, 3, 'pair', 2, 95, 100, 100, 100, 100, 100, 0, .95)]
    before = _scheduled(p.PackingResult(p.PalletSpec(800, 400, 1500), orders,
        [p.PalletPlan(1, boxes)], gripper=p.GripperSpec(50, 50, 0, 20, 20), box_gap=0,
        squeeze_risk_clearance=30))
    def alignment_only(plan, pallet, gap):
        if plan.placements[2].x < 100:
            yield [replace(b, x=100, transition_pose_value=None) if b.sequence == 3 else b
                   for b in plan.placements]
    monkeypatch.setattr(s, '_assembly_candidates', alignment_only)
    monkeypatch.setattr('palletizing_algorithm.assemblies.candidates',lambda *a:iter(()))
    after = s.repair_support_assemblies(before, lambda: None)
    assert after.pallets[0].placements[2].support_ratio == pytest.approx(1)
    assert p.validate_result(after) == []
    assert s.material_score(before.pallets[0].placements, before.pallet, 0) == s.material_score(after.pallets[0].placements, after.pallet, 0)


def test_existing_candidate_order_and_allowance_survive_new_contact_category(monkeypatch):
    before = _synthetic()
    boxes = [replace(b, x=b.x-5, transition_pose_value=None) if b.order_id == 'target' and b.z == 800 else b
             for b in before.pallets[0].placements]
    before = _scheduled(replace(before, pallets=[p.PalletPlan(1, boxes)]))
    combined = list(s._assembly_candidates(before.pallets[0], before.pallet, before.box_gap))
    legacy = [p._placement_geometry_key(items) for items in combined if getattr(items, 'repair_kind', 'existing') == 'existing']
    assert legacy
    monkeypatch.setattr(s, 'UPPER_CONTACT_CANDIDATE_LIMIT', 0)
    only_existing = list(s._assembly_candidates(before.pallets[0], before.pallet, before.box_gap))
    assert [p._placement_geometry_key(items) for items in only_existing] == legacy
    assert s.LEGACY_ASSEMBLY_CANDIDATE_LIMIT == 16


def _two_independent_pallets():
    template = _synthetic()
    orders, plans = [], []
    for pallet_id in (1, 2):
        names = {o.order_id: f'{pallet_id}-{o.order_id}' for o in template.orders}
        orders.extend(replace(o, order_id=names[o.order_id]) for o in template.orders)
        plans.append(p.PalletPlan(pallet_id, [replace(b, pallet_id=pallet_id,
            order_id=names[b.order_id]) for b in template.pallets[0].placements]))
    return replace(template, orders=orders, pallets=plans)


def test_budget_after_a_committed_pallet_retains_it_and_leaves_other_exact(monkeypatch):
    before = _two_independent_pallets()
    commits = []
    record = s._record_change
    def committed(*args, **kwargs):
        commits.append(True)
        return record(*args, **kwargs)
    def tick():
        if commits:
            raise p.OptimizationBudgetExceeded('node_limit')
    monkeypatch.setattr(s, '_record_change', committed)
    after = s.repair_support_assemblies(before, tick)
    assert commits
    assert after.termination_reason == 'node_limit'
    assert after.pallets[0] is not before.pallets[0]
    assert after.pallets[1] is before.pallets[1]
    assert after.pallets[1].placements == before.pallets[1].placements
    assert p.validate_result(after) == []


@pytest.mark.parametrize('offset', [200, 300])
def test_supported_upper_closure_is_not_limited_to_historical_150mm_offset(offset):
    before = _synthetic(offset=offset)
    after = s.repair_support_assemblies(before, lambda: None)
    assert after is not before
    old = _by_id(before.pallets[0])
    from geometry_assertions import shift_of_static
    shift=shift_of_static(old,_by_id(after.pallets[0]),'target')
    for box in after.pallets[0].placements:
        assert box.x-old[box.order_id, box.box_index].x-shift[0] == pytest.approx(offset if box.order_id == 'target' else 0,abs=2e-6)
    assert p.validate_result(after) == []
    _assert_paths(after.pallets[0], after)


def test_strict_candidate_certificate_preserves_unrelated_pallets_and_settings():
    prefix = _two_independent_pallets()
    tail = _field()
    before = replace(tail,orders=[*prefix.orders,*tail.orders],pallets=[*prefix.pallets,*tail.pallets])
    assert not p.validate_result(before)
    source = before.pallets[2]
    sku = 'target'
    moved = [replace(b, x=b.x+120, transition_pose_value=None) if b.order_id == sku else b
             for b in source.placements]
    candidate = p._refresh_fixed_plan_geometry(3, moved, before.pallet,
        before.support_ratio_threshold, before.box_gap, before.gripper)
    assert candidate is not None
    checked, certificate_clearance = s._certify_assembly_candidate(before, 2, candidate, True)
    assert checked is not None
    assert certificate_clearance >= 30
    assert checked.squeeze_risk_clearance == before.squeeze_risk_clearance == 0
    assert checked.pallets[0] is before.pallets[0]
    assert checked.pallets[1] is before.pallets[1]
    assert p.validate_result(checked) == []
    _assert_paths(checked.pallets[2], checked, squeeze=30)


@pytest.mark.parametrize('outcome', ['budget', 'cancel'])
def test_checkpoint_after_real_path_preserves_completed_candidate_or_cancels(monkeypatch, outcome):
    before = _synthetic()
    snapshot = before.to_dict()
    certified = []
    original = repacking._accept_geometry
    def certify(*args, **kwargs):
        checked = original(*args, **kwargs)
        if checked is not None:
            certified.append(checked)
        return checked
    def checkpoint():
        if certified:
            if outcome == 'cancel':
                raise p.OptimizationCancelled()
            raise p.OptimizationBudgetExceeded('time_limit')
    monkeypatch.setattr(repacking, '_accept_geometry', certify)
    if outcome == 'cancel':
        with pytest.raises(p.OptimizationCancelled):
            s.repair_support_assemblies(before, lambda: None, checkpoint=checkpoint)
        assert before.to_dict() == snapshot
    else:
        after = s.repair_support_assemblies(before, lambda: None, checkpoint=checkpoint)
        assert after is not before
        assert after.termination_reason == 'time_limit'
        assert p.validate_result(after) == []
        _assert_paths(after.pallets[0], after)
    assert certified


def test_budget_during_proposal_collection_keeps_certified_incumbent(monkeypatch):
    """Budget during proposal collection cannot publish an uncertified prefix."""
    before=_synthetic()
    def candidates(plan,pallet,gap):
        yield [replace(b,x=b.x+100,transition_pose_value=None) if b.order_id=='target' else b
               for b in plan.placements]
        raise p.OptimizationBudgetExceeded('node_limit')
    monkeypatch.setattr(s,'_assembly_candidates',candidates)
    monkeypatch.setattr('palletizing_algorithm.assemblies.candidates',lambda *a:iter(()))
    after=s.repair_support_assemblies(before,lambda:None)
    assert after.termination_reason=='node_limit'
    assert after.pallets==before.pallets and not p.validate_result(after)


def test_diagnostics_record_actual_configured_certificate_and_moved_identities():
    before=_synthetic()
    diagnostics=p._OptimizationDiagnostics()
    token=p._ACTIVE_DIAGNOSTICS.set(diagnostics)
    try:
        after=s.repair_support_assemblies(before,lambda:None)
    finally:
        p._ACTIVE_DIAGNOSTICS.reset(token)
    record=next(row for row in diagnostics.to_dict()['compaction_moves']
                if row['reason']=='conditional_support_assembly')
    assert record['certificate_squeeze_clearance_mm']==before.squeeze_risk_clearance
    assert record['material_after']<record['material_before']
    assert record['moved_boxes']
    assert not p.validate_result(after)


def test_upper_prefilter_preserves_lateral_contact_across_different_base_heights():
    pallet = p.PalletSpec(700, 400, 600)
    gripper = p.GripperSpec(50, 50, 0, 20, 20)
    boxes = [p.Placement(1, 1, 'platform', 1, 100, 100, 0, 300, 100, 100, 0, 1),
             p.Placement(1, 2, 'step', 1, 400, 100, 0, 100, 50, 150, 0, 1),
             p.Placement(1, 3, 'upper', 1, 100, 100, 100, 100, 100, 100, 0, 1),
             p.Placement(1, 4, 'upper', 2, 300, 100, 100, 100, 100, 100, 0, 1),
             p.Placement(1, 5, 'stepped_upper', 1, 400, 100, 150, 100, 50, 100, 0, 1)]
    before = p._refresh_fixed_plan_geometry(1, boxes, pallet, .9, 0, gripper)
    shifted = [replace(b, x=b.x-100) if b.sequence == 4 else b for b in before.placements]
    after = p._refresh_fixed_plan_geometry(1, shifted, pallet, .9, 0, gripper)
    assert after is not None
    assert s._support_nonregressive(before, after)
    # A full left contact outweighs two half-width right contacts numerically.
    # Even a strict material gain cannot authorise breaking that existing group.
    assert s.material_gain(before.placements, after.placements, pallet, 0)
    assert before.placements[3].z != before.placements[4].z
    assert not s._upper_contact_prefilter(before.placements, shifted, pallet, 0)
