from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from typing import Iterable

from .models import Order, PalletSpec, validate_orders
from .layer_blocks import generate_sku_layer_blocks


EPSILON = 1e-7


@dataclass(frozen=True)
class LayerAnalysis:
    order_id: str
    quantity: int
    max_boxes_per_layer: int
    coverage_ratio: float
    eligible_foundation: bool
    layout_kind: str
    orientation_counts: dict[str, int]
    group_members: tuple[str, ...] = ()
    group_quantity: int = 0
    full_layers: int = 0
    remainder: int = 0
    foundation_priority: str = "none"
    coverage_threshold: float = 0.9
    foundation_reason: str = ""

    def to_dict(self) -> dict[str, object]:
        payload = asdict(self)
        payload["group_members"] = list(self.group_members)
        payload["coverage_ratio"] = round(self.coverage_ratio, 6)
        return payload


@dataclass(frozen=True)
class FoundationRule:
    members: tuple[str, ...]
    capacity: int
    full_layers: int
    priority: str


def foundation_rules(analyses) -> tuple[FoundationRule, ...]:
    """A group appears once, even though the public table has one row per SKU."""
    rules = {}
    for item in analyses:
        data = item.to_dict() if isinstance(item, LayerAnalysis) else item
        members = tuple(data.get("group_members") or (data["order_id"],))
        if data.get("eligible_foundation"):
            rules[members] = FoundationRule(
                members, int(data["max_boxes_per_layer"]),
                int(data.get("full_layers", 1)),
                str(data.get("foundation_priority", "full_layers")))
    return tuple(rules[key] for key in sorted(rules))


def realized_foundation_layers(placements, rule: FoundationRule):
    levels = {}
    for item in placements:
        if item.order_id in rule.members:
            key = (item.pallet_id, round(item.z, 6))
            levels[key] = levels.get(key, 0) + 1
    return tuple(sorted((pid, z, count // rule.capacity)
                        for (pid, z), count in levels.items() if count >= rule.capacity))


def analyze_order(
    pallet: PalletSpec,
    orders: Iterable[Order],
    *,
    box_gap: float = 10.0,
    coverage_threshold: float = 0.9,
) -> list[LayerAnalysis]:
    """计算每种SKU在空托盘单层上的确定性最大容量。"""
    if box_gap < 0.0:
        raise ValueError("箱间间隙不能小于0。")
    if not 0.0 < coverage_threshold <= 1.0:
        raise ValueError("整层占用率阈值必须在(0, 1]范围内。")
    order_list = sorted(validate_orders(orders), key=lambda item: item.order_id)
    groups = {}
    for order in order_list:
        groups.setdefault((order.length, order.width, order.height), []).append(order)
    result: list[LayerAnalysis] = []
    layouts = {}
    for order in order_list:
        dimension_key = (order.length, order.width, order.height)
        members = groups[dimension_key]
        quantity = sum(item.quantity for item in members)
        if dimension_key not in layouts:
            layouts[dimension_key] = _best_layer_layout(pallet, order, box_gap)
        capacity, layout_kind, counts = layouts[dimension_key]
        coverage = (
            capacity * order.length * order.width / (pallet.length * pallet.width)
            if capacity > 0
            else 0.0
        )
        layers, remainder = divmod(quantity, capacity) if capacity else (0, quantity)
        qualified = capacity > 0 and layers >= 1 and coverage + EPSILON >= coverage_threshold
        priority = ("full_layers" if remainder == 0 else "with_remainder") if qualified else "none"
        reason = ("coverage_below_threshold" if coverage + EPSILON < coverage_threshold
                  else "quantity_below_one_layer" if layers < 1
                  else "whole_layer_multiple" if remainder == 0 else "whole_layers_with_remainder")
        result.append(
            LayerAnalysis(
                order_id=order.order_id,
                quantity=order.quantity,
                max_boxes_per_layer=capacity,
                coverage_ratio=coverage,
                eligible_foundation=qualified,
                layout_kind=layout_kind,
                orientation_counts=dict(counts),
                group_members=tuple(item.order_id for item in members),
                group_quantity=quantity, full_layers=layers, remainder=remainder,
                foundation_priority=priority, coverage_threshold=coverage_threshold,
                foundation_reason=reason,
            )
        )
    return result


def _best_layer_layout(
    pallet: PalletSpec,
    order: Order,
    gap: float,
) -> tuple[int, str, dict[str, int]]:
    generated = generate_sku_layer_blocks(pallet, order, box_gap=gap)
    if generated:
        best = generated[0]
        count_0 = sum(slot.rotation_z_deg == 0 for slot in best.slots)
        count_90 = best.box_count - count_0
        return best.box_count, best.kind, {"0": count_0, "90": count_90}

    # 防御性兼容：正常输入至少能生成单箱模板。
    candidates: list[tuple[int, str, int, int]] = []

    def axis_count(span: float, item: float) -> int:
        return max(0, math.floor((span + gap + EPSILON) / (item + gap)))

    orientations = (
        (order.length, order.width, 0),
        (order.width, order.length, 90),
    )
    if order.length == order.width:
        orientations = orientations[:1]
    for length, width, rotation in orientations:
        count = axis_count(pallet.length, length) * axis_count(pallet.width, width)
        candidates.append((count, f"uniform_{rotation}", count if rotation == 0 else 0, count if rotation == 90 else 0))

    if order.length != order.width:
        # 横向条带：每一行只使用一种方向，行间及行内均应用配置间隙。
        row_specs = (
            (order.width, axis_count(pallet.length, order.length), 0),
            (order.length, axis_count(pallet.length, order.width), 90),
        )
        max_rows = axis_count(pallet.width, min(order.length, order.width)) + 1
        for rows_0 in range(max_rows + 1):
            for rows_90 in range(max_rows + 1):
                rows = rows_0 + rows_90
                if rows == 0:
                    continue
                used = rows_0 * row_specs[0][0] + rows_90 * row_specs[1][0] + gap * (rows - 1)
                if used <= pallet.width + EPSILON:
                    count_0 = rows_0 * row_specs[0][1]
                    count_90 = rows_90 * row_specs[1][1]
                    candidates.append((count_0 + count_90, "mixed_rows", count_0, count_90))

        # 纵向条带与横向条带互补，可发现另一轴上的混合方向优势。
        column_specs = (
            (order.length, axis_count(pallet.width, order.width), 0),
            (order.width, axis_count(pallet.width, order.length), 90),
        )
        max_columns = axis_count(pallet.length, min(order.length, order.width)) + 1
        for columns_0 in range(max_columns + 1):
            for columns_90 in range(max_columns + 1):
                columns = columns_0 + columns_90
                if columns == 0:
                    continue
                used = columns_0 * column_specs[0][0] + columns_90 * column_specs[1][0] + gap * (columns - 1)
                if used <= pallet.length + EPSILON:
                    count_0 = columns_0 * column_specs[0][1]
                    count_90 = columns_90 * column_specs[1][1]
                    candidates.append((count_0 + count_90, "mixed_columns", count_0, count_90))

    count, kind, count_0, count_90 = min(
        candidates,
        key=lambda value: (-value[0], value[1], -value[2], -value[3]),
    )
    return count, kind, {"0": count_0, "90": count_90}
