"""Bounded supplementary searches, with original SKU batches and safety gates."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import replace

from .approach import ApproachPathError, ApproachSettings, assign_transition_poses
from .layer_blocks import generate_sku_layer_blocks
from .models import PalletPlan
from .analysis import foundation_rules

TAIL_BOX_LIMIT = 80
TAIL_GROUP_LIMIT = 5
LAYER_BEAM_WIDTH = 8
LAYER_PATTERN_LIMIT = 16


def dimension_groups(orders):
    """Exact L/W/H equality only; never merge identities in public results."""
    grouped = defaultdict(list)
    for order in orders:
        grouped[(order.length, order.width, order.height)].append(order)
    return [tuple(sorted(items, key=lambda item: item.order_id))
            for _key, items in sorted(grouped.items())]


def _virtual_orders(groups):
    return [replace(items[0], quantity=sum(item.quantity for item in items))
            for items in groups]


def _restore_identities(plans, groups, original_boxes=None):
    mapping = {}
    for members in groups:
        mapping[members[0].order_id] = [
            (item.order_id, index) for item in members
            for index in (original_boxes[item.order_id] if original_boxes else
                          range(1, item.quantity + 1))]
    restored = []
    for plan in plans:
        placements = []
        for item in plan.placements:
            sku, index = mapping[item.order_id][item.box_index - 1]
            placements.append(replace(item, order_id=sku, box_index=index,
                                      transition_pose_value=None))
        restored.append(PalletPlan(plan.pallet_id, placements))
    return restored


def _score(result):
    from .quality import score
    return score(result)


def _accept_geometry(reference, plans):
    from . import packing as p
    from .quality import normalize_plan, identity_matches
    if not identity_matches(reference,plans):
        return None
    scheduled = []
    for plan in plans:
        if (all(b.transition_pose_value is not None for b in plan.placements)
                and any(plan is old or plan.placements==old.placements for old in reference.pallets)):
            # Prefix pallets are immutable: keep their exact indices and poses.
            scheduled.append(plan)
            continue
        plan=normalize_plan(plan,reference.pallet)
        refreshed = p._refresh_fixed_plan_geometry(
            plan.pallet_id, plan.placements, reference.pallet,
            reference.support_ratio_threshold, reference.box_gap, reference.gripper)
        if refreshed is None:
            return None
        try:
            scheduled.extend(assign_transition_poses(
                [refreshed], support_threshold=reference.support_ratio_threshold,
                gripper=reference.gripper, settings=ApproachSettings(
                    reference.transition_height_factor, reference.transition_horizontal_factor,
                    reference.vertical_approach_clearance, reference.squeeze_risk_clearance,
                    reference.strict_construction_height)))
        except ApproachPathError:
            p._diagnostic_count("repack_rejected_transition")
            return None
    candidate = replace(reference, pallets=scheduled)
    if p.validate_result(candidate):
        p._diagnostic_count("repack_rejected_validation")
        return None
    return candidate


def _grouped_greedy(reference, groups, tick):
    from . import packing as p
    orders = _virtual_orders(groups)
    state = p._SearchState((), tuple(x.quantity for x in orders))
    # Shared partial layers across SKU boundaries; restore contiguous batches
    # only after the geometric sequence is fixed. No second global beam search.
    for index in sorted(range(len(orders)), key=lambda i: (
            -orders[i].length * orders[i].width, -orders[i].quantity,
            -orders[i].height, orders[i].order_id)):
        tick()
        state = p._place_whole_order_greedily(
            state, orders, index, reference.pallet, reference.support_ratio_threshold,
            reference.box_gap, reference.gripper, True, "hybrid", reference.strict_construction_height)
    plans = [PalletPlan(i + 1, list(x.placements)) for i, x in enumerate(state.pallets)]
    return _restore_identities(plans, groups)


def _templates(reference, order, placements):
    """Dense layers plus centered copies of the existing top support columns."""
    pallet, gap = reference.pallet, reference.box_gap
    patterns = generate_sku_layer_blocks(
        pallet, order, box_gap=gap, max_boxes=order.quantity, limit=LAYER_PATTERN_LIMIT)
    templates = []
    for pattern in patterns:
        ox = (pallet.length - pattern.span_length) / 2
        oy = (pallet.width - pattern.span_width) / 2
        templates.append(tuple((slot.x + ox, slot.y + oy, slot.rotation_z_deg)
                               for slot in pattern.slots))
    if placements:
        top = max(x.top for x in placements)
        inherited = []
        for box in sorted(placements, key=lambda x: (x.y, x.x)):
            if abs(box.top - top) > 1e-7:
                continue
            for length, width, _height, rotation in order.orientations():
                if length <= box.length + 1e-7 and width <= box.width + 1e-7:
                    inherited.append((box.x + (box.length - length) / 2,
                                      box.y + (box.width - width) / 2, rotation))
                    break
        if inherited:
            templates.append(tuple(inherited[:order.quantity]))
    return tuple(dict.fromkeys(templates))


def _stack_group(reference, state, orders, index, template):
    from . import packing as p
    current = state
    while current.remaining[index]:
        search_pallet = current.pallets[0] if current.pallets else p._SearchPallet()
        candidates = p._validate_group_pattern(
            0, search_pallet, reference.pallet, orders[index],
            template[:current.remaining[index]], 0, 0,
            reference.support_ratio_threshold, reference.box_gap, reference.gripper,
            search_pallet.geometry, reference.strict_construction_height)
        if not candidates:
            return None
        for candidate in candidates:
            current = p._place_candidate(current, candidate, orders, index)
    return current


def _tail_candidates(reference, tick):
    from . import packing as p
    tail = reference.pallets[-2:]
    boxes = [x for plan in tail for x in plan.placements]
    if len(tail) != 2 or len(boxes) > TAIL_BOX_LIMIT:
        return
    if sum(x.volume for x in boxes) > (
            reference.pallet.length * reference.pallet.width * reference.pallet.max_height):
        return
    original_boxes = defaultdict(list)
    for box in boxes:
        original_boxes[box.order_id].append(box.box_index)
    orders = [replace(x, quantity=len(original_boxes[x.order_id]))
              for x in reference.orders if original_boxes[x.order_id]]
    groups = dimension_groups(orders)
    if len(groups) > TAIL_GROUP_LIMIT:
        return
    virtual = _virtual_orders(groups)
    beam = [p._SearchState((), tuple(x.quantity for x in virtual))]
    for _stage in groups:
        expanded = []
        for state in beam:
            for index, order in enumerate(virtual):
                if not state.remaining[index]:
                    continue
                placements = state.pallets[0].placements if state.pallets else ()
                for template in _templates(reference, order, placements):
                    tick()
                    candidate = _stack_group(reference, state, virtual, index, template)
                    if candidate is not None:
                        expanded.append(candidate)
        if not expanded:
            return
        expanded = sorted(p._unique_states(expanded), key=lambda s: (
            s.pallets[0].used_height, -s.pallets[0].box_volume, p._state_key(s)))
        # Diversity preserves complete top layers as well as denser terraces.
        beam, seen = [], set()
        for state in expanded:
            signature = (state.remaining, state.pallets[0].used_height,
                         sum(abs(x.top - state.pallets[0].used_height) < 1e-7
                             for x in state.pallets[0].placements))
            if signature not in seen:
                seen.add(signature)
                beam.append(state)
            if len(beam) == LAYER_BEAM_WIDTH:
                break
        if len(beam) < LAYER_BEAM_WIDTH:
            beam.extend(x for x in expanded if x not in beam)
            beam = beam[:LAYER_BEAM_WIDTH]
    for state in beam:
        restored = _restore_identities(
            [PalletPlan(1, list(state.pallets[0].placements))], groups, original_boxes)[0]
        pallet_id = tail[0].pallet_id
        restored = PalletPlan(pallet_id, [replace(x, pallet_id=pallet_id)
                                          for x in restored.placements])
        yield reference.pallets[:-2] + [restored]


def _floor_refill_candidates(reference, tick):
    """Rebuild a pallet's terminal SKU as one batch, including its floor boxes.

    Earlier SKU geometry and all other pallets are immutable. Rebuilding the
    whole terminal batch avoids moving a support out from under a kept box.
    """
    from . import packing as p
    from .residual_space import space_fitting_blocks
    for plan_index in range(len(reference.pallets)-1, -1, -1):
        plan = reference.pallets[plan_index]
        if not plan.placements:
            continue
        sku = plan.placements[-1].order_id
        movable = [b for b in plan.placements if b.order_id == sku]
        fixed = [b for b in plan.placements if b.order_id != sku]
        if len(movable) < 2 or not fixed or not any(b.z > 0 for b in movable):
            continue
        order = replace(next(o for o in reference.orders if o.order_id == sku),
                        quantity=len(movable))
        floor_options = space_fitting_blocks(reference.pallet, order, fixed,
                                             reference.box_gap, order.quantity)
        if not floor_options:
            continue
        # Try both principal orientations, not a factorial/per-box global search.
        seeds = []
        for option in floor_options:
            orientation = option[0].slots[0].rotation_z_deg
            if orientation not in [x[0].slots[0].rotation_z_deg for x in seeds]:
                seeds.append(option)
        for seed in seeds:
            state = p._SearchState((p._SearchPallet(tuple(fixed)),), (order.quantity,))
            first = True
            while state.remaining[0]:
                tick()
                support = state.pallets[0]
                options = (seed,) if first else space_fitting_blocks(
                    reference.pallet, order, support.placements, reference.box_gap,
                    state.remaining[0], support_threshold=reference.support_ratio_threshold)
                choices = []
                for pattern, ox, oy, expected_z in options:
                    tick()
                    group = p._validate_group_pattern(
                        0, support, reference.pallet, order,
                        tuple((s.x, s.y, s.rotation_z_deg) for s in pattern.slots), ox, oy,
                        reference.support_ratio_threshold, reference.box_gap,
                        reference.gripper, support.geometry, reference.strict_construction_height)
                    if group and abs(group[0].z-expected_z) < 1e-7:
                        choices.append(((group[0].z, -len(group), oy, ox), group))
                if not choices:
                    # Retain existing single-box logic for the final odd remainder.
                    candidates = p._best_candidates_for_order(
                        state, order, reference.pallet, reference.support_ratio_threshold,
                        reference.box_gap, gripper=reference.gripper, search_strategy="hybrid",
                        strict_construction_height=reference.strict_construction_height)
                    candidates = [c for c in candidates if c.pallet_index == 0]
                    if not candidates or first:
                        break
                    group = [min(candidates, key=lambda c: (c.z, c.local_score))]
                else:
                    group = min(choices, key=lambda x: x[0])[1]
                for candidate in group:
                    state = p._place_candidate(state, candidate, (order,), 0)
                first = False
            if state.remaining[0]:
                continue
            indices = iter(sorted(b.box_index for b in movable))
            rebuilt = [replace(b, pallet_id=plan.pallet_id,
                               box_index=next(indices), transition_pose_value=None)
                       for b in state.pallets[0].placements[len(fixed):]]
            plans = list(reference.pallets)
            plans[plan_index] = PalletPlan(plan.pallet_id, fixed+rebuilt)
            yield plans


def improve_result(result, tick, *, include_foundations=True):
    """A heuristic may only replace a safe result after independent validation."""
    from . import packing as p
    from .quality import consider
    best = result
    try:
        from .foundation import foundation_candidates
        for plans in foundation_candidates(result, tick) if include_foundations else ():
            candidate = consider(best, plans, 'foundation',repair_seed=True)
            if candidate is not best:
                best = candidate
                p._diagnostic_count("complete_layer_foundation_improvements")
        groups = dimension_groups(result.orders)
        if len(groups) < len(result.orders):
            plans = _grouped_greedy(result, groups, tick)
            # Grouping can be an unfavourable intermediate geometry yet expose
            # a legal tail merge. Compose both operators BEFORE judging the
            # complete transaction; never require every intermediate to win.
            provisional=replace(result,pallets=plans)
            for combined in _tail_candidates(provisional,tick):
                tick()
                candidate=consider(best,combined,'grouped_tail_merge',repair_seed=True)
                if candidate is not best:
                    best=candidate
                    p._diagnostic_count('grouped_tail_merge_improvements')
            candidate = consider(best, plans, 'dimension_group',repair_seed=True)
            if candidate is not best:
                best = candidate
                p._diagnostic_count("dimension_group_improvements")
        for plans in _tail_candidates(best, tick):
            tick()
            candidate = consider(best, plans, 'tail_merge',repair_seed=True)
            if candidate is not best:
                best = candidate
                p._diagnostic_count("tail_merge_improvements")
        for plans in _floor_refill_candidates(best, tick):
            tick()
            candidate = consider(best, plans, 'floor_refill')
            if candidate is not best:
                best = candidate
                p._diagnostic_count("floor_refill_improvements")
        from .structural import repair_low_entry_batches
        best = repair_low_entry_batches(best, tick)
    except p.OptimizationBudgetExceeded as exc:
        best.termination_reason = exc.reason
    return best
