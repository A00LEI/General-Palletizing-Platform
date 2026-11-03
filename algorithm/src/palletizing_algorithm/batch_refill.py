"""Bounded terminal-SKU rebuilding, retaining a certified complete fallback.

Low slots are alternatives, not a new construction rule. Every candidate is a
complete batch, uses the configured real support threshold, and is replayed
with its actual same-SKU order and continuous approach paths before commit.
"""
from __future__ import annotations

from dataclasses import replace
from functools import lru_cache

from .layer_blocks import generate_sku_layer_blocks, generate_region_layer_blocks
from .models import PalletPlan, PalletSpec
from .residual_space import support_deck_regions

EPS = 1e-7
SEED_LIMIT = 8
GEOMETRY_LIMIT = 16
PATH_LIMIT = 3
REGION_PATTERN_LIMIT = 12


@lru_cache(maxsize=1024)
def _regions(geometry, length, width, gap, minimum_z, shared_platforms=True):
    """Unobstructed support-deck rectangles, never assumed solid support.

    Upper obstacles are projected too, so these hints do not propose filling
    tunnels under an existing overhang. The geometric union support is checked
    for every real box, not inferred from these bounding rectangles.
    """
    return support_deck_regions(geometry,length,width,gap,minimum_z,
                                shared_platforms,shared_platforms)


def _options(state, order, reference, *, lower_than=None, shared_platforms=False):
    """Retain count/orientation/height diversity within a fixed seed budget."""
    search = state.pallets[0]
    floor = max(0.0, search._construction_floor-order.height) if reference.strict_construction_height else 0.0
    options = {}
    for z, x, y, w, h in _regions(search.geometry, reference.pallet.length,
                                 reference.pallet.width, reference.box_gap, floor,shared_platforms):
        if lower_than is not None and z >= lower_than-EPS:
            continue
        for scale in (1.0, 1.0/reference.support_ratio_threshold):
            local = PalletSpec(min(reference.pallet.length, w*scale),
                               min(reference.pallet.width, h*scale), reference.pallet.max_height)
            if shared_platforms and not any(l<=local.length+EPS and w<=local.width+EPS
                                             for l,w,_h,_r in order.orientations()):
                continue  # No single carton fits this hint, hence no template can.
            generator=generate_region_layer_blocks if shared_platforms else generate_sku_layer_blocks
            patterns = generator(local, order, box_gap=reference.box_gap,
                                                 max_boxes=state.remaining[0], limit=REGION_PATTERN_LIMIT)
            for pattern in patterns:
                ox = max(0.0, min(reference.pallet.length-pattern.span_length,
                                   x+(w-pattern.span_length)/2.0))
                oy = max(0.0, min(reference.pallet.width-pattern.span_width,
                                   y+(h-pattern.span_width)/2.0))
                offsets = {(ox, oy), (x, oy), (x+w-pattern.span_length, oy),
                           (ox, y), (ox, y+h-pattern.span_width)}
                if shared_platforms:
                    offsets.update(((x,y),(x+w-pattern.span_length,y),
                                    (x,y+h-pattern.span_width),
                                    (x+w-pattern.span_length,y+h-pattern.span_width)))
                for tx, ty in offsets:
                    if (tx < -EPS or ty < -EPS or tx+pattern.span_length > reference.pallet.length+EPS
                            or ty+pattern.span_width > reference.pallet.width+EPS):
                        continue
                    slots = tuple((s.x+tx, s.y+ty, s.rotation_z_deg) for s in pattern.slots)
                    key = (z, slots)
                    options[key] = (z, slots, pattern.box_count, pattern.block_fill_ratio)
    return sorted(options.values(), key=lambda v: (v[0], -v[2], -v[3], v[1]))


def _diverse_seeds(options):
    selected, seen = [], set()
    # One representative of each height first, then varying counts and poses.
    for option in options:
        signature = (option[0],)
        if signature not in seen:
            seen.add(signature)
            selected.append(option)
    selected = selected[:min(2, SEED_LIMIT)]
    signatures = {(o[0], o[2], tuple(sorted({s[2] for s in o[1]}))) for o in selected}
    for option in options:
        signature = (option[0], option[2], tuple(sorted({s[2] for s in option[1]})))
        if signature not in signatures:
            selected.append(option)
            signatures.add(signature)
        if len(selected) >= SEED_LIMIT:
            break
    return selected


def _place(state, order, option, reference):
    from . import packing as p
    z, slots, _count, _fill = option
    group = p._validate_group_pattern(0, state.pallets[0], reference.pallet, order, slots, 0, 0,
        reference.support_ratio_threshold, reference.box_gap, reference.gripper,
        state.pallets[0].geometry, reference.strict_construction_height)
    if not group or abs(group[0].z-z) > EPS:
        return None
    for candidate in group:
        state = p._place_candidate(state, candidate, (order,), 0)
    return state


def _fill_original_slots(state, order, original, reference):
    """Fill the original lower slots first and delete the now redundant tail."""
    for box in sorted(original, key=lambda b: (b.z, b.sequence)):
        if not state.remaining[0]:
            return state
        option = (box.z, ((box.x, box.y, box.rotation_z_deg),), 1, 1.0)
        candidate = _place(state, order, option, reference)
        if candidate is not None:
            state = candidate
    return state if not state.remaining[0] else None


def _fill_dense(state, order, reference, tick):
    """Complete an alternative with supported mixed blocks, no factorial search."""
    while state.remaining[0]:
        tick()
        choices = []
        for option in _options(state, order, reference)[:REGION_PATTERN_LIMIT]:
            candidate = _place(state, order, option, reference)
            if candidate is not None:
                choices.append(((candidate.pallets[0].used_height, -option[2], option[0], option[1]), candidate))
        if not choices:
            return None
        state = min(choices, key=lambda pair: pair[0])[1]
    return state


def _quality(reference,plan):
    from .quality import plan_key
    return plan_key(plan,reference.pallet,reference.box_gap)


def _physical_nonregression(before,after,reference):
    from .quality import improves_plan
    return improves_plan(before,after,reference.pallet,reference.box_gap)


def improve_terminal_batches(reference, tick):
    """Compare complete alternatives; retain the original on any failed gate."""
    from . import packing as p
    from .repacking import _accept_geometry
    from .quality import consider, plan_key
    best = reference
    try:
        for index in range(len(reference.pallets)):
            before = best.pallets[index]
            if not before.placements:
                continue
            sku = before.placements[-1].order_id
            batch = [b for b in before.placements if b.order_id == sku]
            fixed = [b for b in before.placements if b.order_id != sku]
            if len(batch) < 2 or not fixed or len({b.z for b in batch}) < 2:
                continue
            # Only a terminal contiguous block is rebuilt. Future other-SKU
            # support descendants are never silently displaced.
            if before.placements[-len(batch):] != batch:
                continue
            order = replace(next(o for o in reference.orders if o.order_id == sku), quantity=len(batch))
            state = p._SearchState((p._SearchPallet(tuple(fixed)),), (len(batch),))
            options = _options(state, order, best, lower_than=max(b.z for b in batch))
            if not options:
                continue
            p._diagnostic_count('batch_refill_selected_pallets')
            candidates, seen = [], set()
            for option in _diverse_seeds(options):
                tick()
                seed = _place(state, order, option, best)
                if seed is None:
                    continue
                complete = _fill_original_slots(seed, order, batch, best)
                alternatives = [complete] if complete is not None else []
                minimum_top = max(b.top for b in fixed)+order.height
                if complete is None or complete.pallets[0].used_height > minimum_top+EPS:
                    dense = _fill_dense(seed, order, best, tick)
                    if dense is not None:
                        alternatives.append(dense)
                for completed in alternatives:
                    identities = iter(sorted(b.box_index for b in batch))
                    rebuilt = [replace(b, pallet_id=before.pallet_id, box_index=next(identities),
                                       transition_pose_value=None)
                               for b in completed.pallets[0].placements[len(fixed):]]
                    plan = p._refresh_fixed_plan_geometry(before.pallet_id, fixed+rebuilt, best.pallet,
                        best.support_ratio_threshold, best.box_gap, best.gripper)
                    if plan is None:
                        continue
                    key = p._placement_geometry_key(plan.placements)
                    if key in seen:
                        continue
                    seen.add(key)
                    if _physical_nonregression(before, plan, best):
                        candidates.append(plan)
            candidates.sort(key=lambda plan: plan_key(plan,best.pallet,best.box_gap))
            for plan in candidates[:min(GEOMETRY_LIMIT, PATH_LIMIT)]:
                tick()
                plans = list(best.pallets)
                plans[index] = plan
                candidate = consider(best, plans, 'batch_refill')
                if candidate is best:
                    continue
                checked = candidate.pallets[index]
                p._diagnostic_count('batch_refill_committed_pallets')
                diagnostics = p._ACTIVE_DIAGNOSTICS.get()
                if diagnostics is not None:
                    from .structural import material_score
                    old = {(b.order_id, b.box_index): b for b in before.placements}
                    diagnostics.compaction_moves.append(dict(
                        pallet_id=before.pallet_id, reason='terminal_sku_batch_refill',
                        access_certificate='continuous_final_segment_and_squeeze_direction',
                        support_ratio_threshold=best.support_ratio_threshold,
                        height_before=before.used_height, height_after=checked.used_height,
                        material_before=material_score(before.placements, best.pallet, best.box_gap),
                        material_after=material_score(checked.placements, best.pallet, best.box_gap),
                        moved_boxes=[dict(sku=b.order_id, box_index=b.box_index,
                            delta_mm=[round(getattr(b, axis)-getattr(old[b.order_id, b.box_index], axis), 6)
                                      for axis in ('x', 'y', 'z')],
                            old_sequence=old[b.order_id, b.box_index].sequence, new_sequence=b.sequence)
                            for b in checked.placements if (b.sequence,b.origin,b.rotation_z_deg) != (
                                old[b.order_id,b.box_index].sequence,old[b.order_id,b.box_index].origin,
                                old[b.order_id,b.box_index].rotation_z_deg)]))
                best = candidate
                break
    except p.OptimizationBudgetExceeded as exc:
        best = replace(best, termination_reason=exc.reason)
    return best
