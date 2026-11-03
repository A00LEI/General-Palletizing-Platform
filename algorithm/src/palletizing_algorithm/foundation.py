"""Construct complete-layer branches; safety and pallet-count gates stay global."""
from __future__ import annotations

from .analysis import analyze_order
from .layer_blocks import generate_sku_layer_blocks
from .models import PalletPlan


def _full_patterns(reference, order, capacity):
    patterns = generate_sku_layer_blocks(reference.pallet, order,
                                        box_gap=reference.box_gap, limit=32)
    full = [pattern for pattern in patterns if pattern.box_count == capacity]
    # Prefer distinct orientation families before near-identical translations.
    selected, seen = [], set()
    for pattern in full:
        rotations = tuple(slot.rotation_z_deg for slot in pattern.slots)
        key = (pattern.span_length, pattern.span_width, rotations)
        if key not in seen:
            selected.append(pattern)
            seen.add(key)
    return selected


def _place_full_layer(reference, state, orders, index, patterns, variant, tick):
    from . import packing as p
    # Existing support platforms are tried first. A layer is committed atomically:
    # all C boxes at one height, with real support under each footprint.
    indexes = ([len(state.pallets) - 1] if state.pallets else []) + [len(state.pallets)]
    for pallet_index in indexes:
        support = state.pallets[pallet_index] if pallet_index < len(state.pallets) else p._SearchPallet()
        choices = []
        for pattern_index, pattern in enumerate(patterns):
            tick()
            ox = (reference.pallet.length - pattern.span_length) / 2
            oy = (reference.pallet.width - pattern.span_width) / 2
            slots = tuple((slot.x, slot.y, slot.rotation_z_deg) for slot in pattern.slots)
            group = p._validate_group_pattern(
                pallet_index, support, reference.pallet, orders[index], slots, ox, oy,
                reference.support_ratio_threshold, reference.box_gap, reference.gripper,
                support.geometry, reference.strict_construction_height)
            if len(group) != pattern.box_count:
                continue
            repeated_columns = (sum(any(
                old.order_id == orders[index].order_id and abs(old.top - box.z) < 1e-7
                and abs(old.x - box.x) < 1e-7 and abs(old.y - box.y) < 1e-7
                and old.rotation_z_deg == box.rotation_z_deg
                for old in support.placements) for box in group) / len(group)
                if len({box.rotation_z_deg for box in group}) > 1 else 0)
            score = (max(x.z for x in group),
                     max(x.robot_access_risk for x in group),
                     repeated_columns,
                     (pattern_index - variant) % len(patterns))
            choices.append((score, group))
        if choices:
            current = state
            for candidate in min(choices, key=lambda value: value[0])[1]:
                current = p._place_candidate(current, candidate, orders, index)
            return current
    return None


def foundation_candidates(reference, tick):
    """Try each eligible group first; never run another full global beam search.

    Each selected eligible group uses maximum-capacity complete layers, followed
    by its own remainder. Original SKU runs are restored only after geometry.
    """
    from . import packing as p
    from .repacking import dimension_groups, _virtual_orders, _restore_identities
    groups = dimension_groups(reference.orders)
    orders = _virtual_orders(groups)
    analysis = {row.order_id: row for row in analyze_order(
        reference.pallet, orders, box_gap=reference.box_gap,
        coverage_threshold=reference.full_layer_coverage_threshold)}
    eligible = [i for i, order in enumerate(orders) if analysis[order.order_id].eligible_foundation]
    if not eligible:
        return
    patterns = {i: _full_patterns(reference, orders[i], analysis[orders[i].order_id].max_boxes_per_layer)
                for i in eligible}
    priority = lambda i: (
        {"full_layers": 0, "with_remainder": 1, "none": 2}[analysis[orders[i].order_id].foundation_priority],
        -analysis[orders[i].order_id].coverage_ratio,
        -orders[i].length * orders[i].width, orders[i].order_id)
    default = sorted(range(len(orders)), key=priority)
    sequences = [default]
    sequences.extend([first] + [i for i in default if i != first] for first in eligible)
    for first in eligible:
        # A box that fits a support column should be considered before a wider
        # SKU that fragments the platform. This is an extra complete candidate,
        # not a new hard ordering requirement or a second permutation search.
        base = orders[first]
        ordinary = [i for i in default if i not in eligible]
        ordinary.sort(key=lambda i: (
            not any(length <= base.length and width <= base.width
                    for length, width, _height, _angle in orders[i].orientations()),
            -orders[i].length * orders[i].width, orders[i].order_id))
        sequences.append([first] + [i for i in default if i in eligible and i != first] + ordinary)
    sequences = list(dict.fromkeys(tuple(items) for items in sequences))
    seen = set()
    # Two distinct max-capacity layouts per first group, including mixed/ring
    # alternatives. All templates remain available for supported upper layers.
    for sequence in sequences:
        first_patterns = patterns.get(sequence[0], ())
        for variant in range(min(2, len(first_patterns))):
            state = p._SearchState((), tuple(x.quantity for x in orders))
            for index in sequence:
                row = analysis[orders[index].order_id]
                if row.eligible_foundation:
                    for _layer in range(row.full_layers):
                        state = _place_full_layer(reference, state, orders, index,
                                                  patterns[index], variant, tick)
                        if state is None:
                            break
                    if state is None:
                        break
                if state.remaining[index]:
                    tick()
                    state = p._place_whole_order_greedily(
                        state, orders, index, reference.pallet, reference.support_ratio_threshold,
                        reference.box_gap, reference.gripper, True, "hybrid", reference.strict_construction_height)
            if state is None:
                continue
            key = p._state_key(state)
            if key in seen:
                continue
            seen.add(key)
            plans = [PalletPlan(i + 1, list(plan.placements)) for i, plan in enumerate(state.pallets)]
            yield _restore_identities(plans, groups)
