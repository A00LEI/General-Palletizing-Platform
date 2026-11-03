from __future__ import annotations

import math
from dataclasses import dataclass
from functools import lru_cache
from typing import Optional

from .models import Order, PalletSpec


EPSILON = 1e-7


@lru_cache(maxsize=4096)
def _template_axis(span, length, width, gap):
    """Largest equivalent 0/90 grid threshold, not physical rounding.

    All row/column/ring spans are a*L+b*W+(a+b-1)*gap. Slack between
    consecutive thresholds cannot change those templates. Near a tolerance
    boundary retain the original extent rather than guessing its topology.
    """
    best=0.
    for a in range(int((span+gap)/(length+gap))+2):
        for b in range(int((span+gap)/(width+gap))+2):
            if not a+b: continue
            value=a*length+b*width+(a+b-1)*gap
            if 0<value-span<=2*EPSILON: return span
            if value<=span: best=max(best,value)
    return best or span


def generate_region_layer_blocks(pallet,order,*,box_gap,max_boxes,limit):
    """Reuse equivalent region templates without changing returned patterns.

    This cache acts on template hints only. Real deck coordinates, actual
    support, carton poses and collision geometry are never snapped or merged.
    Coverage metadata is restored to the caller's real region area.
    """
    from dataclasses import replace
    local=PalletSpec(_template_axis(pallet.length,order.length,order.width,box_gap),
                     _template_axis(pallet.width,order.length,order.width,box_gap),pallet.max_height)
    patterns=generate_sku_layer_blocks(local,order,box_gap=box_gap,max_boxes=max_boxes,limit=limit)
    area=pallet.length*pallet.width
    return tuple(replace(p,pallet_coverage_ratio=p.box_count*order.length*order.width/area) for p in patterns)


@dataclass(frozen=True)
class SkuBlockSlot:
    """SKU层/块中的一个纸箱左后下角及绕Z轴旋转角。"""

    x: float
    y: float
    rotation_z_deg: int


@dataclass(frozen=True)
class SkuLayerBlock:
    """可整体平移到托盘或等高支撑平台上的确定性二维层块。"""

    kind: str
    slots: tuple[SkuBlockSlot, ...]
    span_length: float
    span_width: float
    box_count: int
    pallet_coverage_ratio: float
    block_fill_ratio: float
    is_full_layer: bool


def generate_sku_layer_blocks(
    pallet: PalletSpec,
    order: Order,
    *,
    box_gap: float = 10.0,
    max_boxes: Optional[int] = None,
    limit: int = 32,
) -> tuple[SkuLayerBlock, ...]:
    """生成统一方向、混合行和混合列的稠密SKU层/块。

    `max_boxes`用于订单尾数：模板会保留不超过该数量的最大稠密前缀，
    因而不仅能生成完整层，也能生成矩形块和最后一行/列不满的尾块。
    """
    if box_gap < 0.0:
        raise ValueError("箱间间隙不能小于0。")
    if max_boxes is not None and max_boxes <= 0:
        raise ValueError("层/块最大箱数必须是正整数。")
    if limit <= 0:
        raise ValueError("层/块候选上限必须是正整数。")
    geometric_upper_bound = max(
        1,
        math.floor(
            pallet.length
            * pallet.width
            / max(order.length * order.width, EPSILON)
        ),
    )
    active_max = geometric_upper_bound if max_boxes is None else max_boxes
    # Templates are 2D geometry, not SKU identities, requested quantities or
    # carton heights. Sharing an identical L/W template must not merge actual
    # orders: validation/placement still receives the original Order object.
    template_order = Order('__layer_geometry__', order.length, order.width, 1.0, 1)
    return _generate_sku_layer_blocks_cached(
        pallet,
        template_order,
        float(box_gap),
        int(active_max),
        int(limit),
    )


@lru_cache(maxsize=2048)
def _generate_sku_layer_blocks_cached(
    pallet: PalletSpec,
    order: Order,
    box_gap: float,
    max_boxes: int,
    limit: int,
) -> tuple[SkuLayerBlock, ...]:
    raw: list[tuple[str, tuple[SkuBlockSlot, ...]]] = []
    geometric_upper_bound = max(
        max_boxes,
        math.floor(
            pallet.length
            * pallet.width
            / max(order.length * order.width, EPSILON)
        ),
    )

    for length, width, _height, rotation in order.orientations():
        columns = _axis_count(pallet.length, length, box_gap)
        rows = _axis_count(pallet.width, width, box_gap)
        capacity = columns * rows
        if capacity < 1:
            continue
        target = capacity
        # 行优先和列优先都保留；订单尾块可因此沿较短的一侧展开。
        raw.append(
            (
                f"uniform_{rotation}_rows",
                tuple(
                    SkuBlockSlot(
                        (index % columns) * (length + box_gap),
                        (index // columns) * (width + box_gap),
                        rotation,
                    )
                    for index in range(target)
                ),
            )
        )
        raw.append(
            (
                f"uniform_{rotation}_columns",
                tuple(
                    SkuBlockSlot(
                        (index // rows) * (length + box_gap),
                        (index % rows) * (width + box_gap),
                        rotation,
                    )
                    for index in range(target)
                ),
            )
        )

        # 为尾数生成若干更接近方形的稠密块，避免固定用整层宽度形成长条。
        for block_columns in range(1, columns + 1):
            block_rows = math.ceil(target / block_columns)
            if block_rows > rows:
                continue
            raw.append(
                (
                    f"block_{rotation}_{block_columns}x{block_rows}",
                    tuple(
                        SkuBlockSlot(
                            (index % block_columns) * (length + box_gap),
                            (index // block_columns) * (width + box_gap),
                            rotation,
                        )
                        for index in range(target)
                    ),
                )
            )

    if order.length != order.width:
        raw.extend(_ring_patterns(pallet, order, box_gap))
        raw.extend(
            _mixed_row_patterns(
                pallet, order, box_gap, geometric_upper_bound
            )
        )
        raw.extend(
            _mixed_column_patterns(
                pallet, order, box_gap, geometric_upper_bound
            )
        )

    if not raw:
        return ()

    maximum_capacity = max(len(slots) for _kind, slots in raw)
    unique: dict[tuple[tuple[float, float, int], ...], SkuLayerBlock] = {}
    for kind, full_slots in raw:
        target = min(len(full_slots), max_boxes)
        if target <= 12:
            counts = range(1, target + 1)
        else:
            counts = sorted(
                {1, 2, target // 2, math.ceil(target / 2), target - 1, target}
            )
        for count in counts:
            slots = full_slots[:count]
            if not slots:
                continue
            normalized_slots = tuple(
                SkuBlockSlot(round(slot.x, 6), round(slot.y, 6), slot.rotation_z_deg)
                for slot in slots
            )
            key = tuple((slot.x, slot.y, slot.rotation_z_deg) for slot in normalized_slots)
            span_length, span_width = _pattern_span(normalized_slots, order)
            occupied = len(normalized_slots) * order.length * order.width
            block_area = max(span_length * span_width, EPSILON)
            candidate = SkuLayerBlock(
                kind=f"{kind}_n{count}",
                slots=normalized_slots,
                span_length=round(span_length, 6),
                span_width=round(span_width, 6),
                box_count=len(normalized_slots),
                pallet_coverage_ratio=occupied / (pallet.length * pallet.width),
                block_fill_ratio=min(1.0, occupied / block_area),
                is_full_layer=len(normalized_slots) == maximum_capacity,
            )
            previous = unique.get(key)
            if previous is None or candidate.kind < previous.kind:
                unique[key] = candidate

    ranked = sorted(
        unique.values(),
        key=lambda item: (
            -item.box_count,
            -round(item.block_fill_ratio, 8),
            -round(item.pallet_coverage_ratio, 8),
            item.span_length * item.span_width,
            item.kind,
            tuple((slot.rotation_z_deg, slot.y, slot.x) for slot in item.slots),
        ),
    )
    # 不能让“最大整层”的相似变体占满上限；每个可用箱数和模板族至少
    # 保留一个代表，后续SKU才能利用窄余料带分块铺放。
    chosen: set[SkuLayerBlock] = set()
    for box_count in sorted({item.box_count for item in ranked}, reverse=True):
        chosen.add(next(item for item in ranked if item.box_count == box_count))
        if len(chosen) >= limit:
            break
    if len(chosen) < limit:
        for family in ("uniform", "block", "mixed_rows", "mixed_columns", "ring"):
            representative = next(
                (item for item in ranked if item.kind.startswith(family)), None
            )
            if representative is not None:
                chosen.add(representative)
            if len(chosen) >= limit:
                break
    for item in ranked:
        if len(chosen) >= limit:
            break
        chosen.add(item)
    return tuple(item for item in ranked if item in chosen)


def _ring_patterns(pallet, order, gap):
    """Four orthogonal arms leave a real central hole (not fictitious support).

    Tile the pinwheel when space allows; include its mirror. No zero-gap
    assumption: all four joins and adjacent tiles respect the configured gap.
    """
    length, width = max(order.length, order.width), min(order.length, order.width)
    extent = length + width + gap
    columns = _axis_count(pallet.length, extent, gap)
    rows = _axis_count(pallet.width, extent, gap)
    if not columns or not rows:
        return []
    rotation = 0 if order.length >= order.width else 90
    base = ((0, 0, rotation), (length + gap, 0, 90 - rotation),
            (width + gap, length + gap, rotation), (0, width + gap, 90 - rotation))
    patterns = []
    for mirror in (False, True):
        slots = []
        for row in range(rows):
            for col in range(columns):
                for x, y, angle in base:
                    size_x = order.length if angle == 0 else order.width
                    if mirror:
                        x = extent - x - size_x
                    slots.append(SkuBlockSlot(x + col * (extent + gap),
                                             y + row * (extent + gap), angle))
        patterns.append(("ring_mirror" if mirror else "ring_pinwheel", tuple(slots)))
    return patterns


def _mixed_row_patterns(
    pallet: PalletSpec,
    order: Order,
    gap: float,
    max_boxes: int,
) -> list[tuple[str, tuple[SkuBlockSlot, ...]]]:
    specs = (
        (0, order.length, order.width),
        (90, order.width, order.length),
    )
    row_capacity = {
        rotation: _axis_count(pallet.length, span, gap)
        for rotation, span, _depth in specs
    }
    maximum_rows = _axis_count(pallet.width, min(order.length, order.width), gap) + 1
    patterns: list[tuple[str, tuple[SkuBlockSlot, ...]]] = []
    for rows_0 in range(maximum_rows + 1):
        for rows_90 in range(maximum_rows + 1):
            if rows_0 + rows_90 < 2:
                continue
            for sequence_name, row_sequence in (
                ("0_90", (0,) * rows_0 + (90,) * rows_90),
                ("90_0", (90,) * rows_90 + (0,) * rows_0),
            ):
                slots: list[SkuBlockSlot] = []
                y = 0.0
                fits = True
                for row_index, rotation in enumerate(row_sequence):
                    span = order.length if rotation == 0 else order.width
                    depth = order.width if rotation == 0 else order.length
                    if y + depth > pallet.width + EPSILON:
                        fits = False
                        break
                    slots.extend(
                        SkuBlockSlot(index * (span + gap), y, rotation)
                        for index in range(row_capacity[rotation])
                    )
                    y += depth + (gap if row_index + 1 < len(row_sequence) else 0.0)
                if fits and len(slots) >= 2:
                    patterns.append(
                        (
                            f"mixed_rows_{sequence_name}_{rows_0}_{rows_90}",
                            tuple(slots[:max_boxes]),
                        )
                    )
    return patterns


def _mixed_column_patterns(
    pallet: PalletSpec,
    order: Order,
    gap: float,
    max_boxes: int,
) -> list[tuple[str, tuple[SkuBlockSlot, ...]]]:
    specs = (
        (0, order.length, order.width),
        (90, order.width, order.length),
    )
    column_capacity = {
        rotation: _axis_count(pallet.width, depth, gap)
        for rotation, _span, depth in specs
    }
    maximum_columns = _axis_count(pallet.length, min(order.length, order.width), gap) + 1
    patterns: list[tuple[str, tuple[SkuBlockSlot, ...]]] = []
    for columns_0 in range(maximum_columns + 1):
        for columns_90 in range(maximum_columns + 1):
            if columns_0 + columns_90 < 2:
                continue
            for sequence_name, column_sequence in (
                ("0_90", (0,) * columns_0 + (90,) * columns_90),
                ("90_0", (90,) * columns_90 + (0,) * columns_0),
            ):
                slots: list[SkuBlockSlot] = []
                x = 0.0
                fits = True
                for column_index, rotation in enumerate(column_sequence):
                    span = order.length if rotation == 0 else order.width
                    depth = order.width if rotation == 0 else order.length
                    if x + span > pallet.length + EPSILON:
                        fits = False
                        break
                    slots.extend(
                        SkuBlockSlot(x, index * (depth + gap), rotation)
                        for index in range(column_capacity[rotation])
                    )
                    x += span + (gap if column_index + 1 < len(column_sequence) else 0.0)
                if fits and len(slots) >= 2:
                    patterns.append(
                        (
                            f"mixed_columns_{sequence_name}_{columns_0}_{columns_90}",
                            tuple(slots[:max_boxes]),
                        )
                    )
    return patterns


def _pattern_span(slots: tuple[SkuBlockSlot, ...], order: Order) -> tuple[float, float]:
    return (
        max(
            slot.x + (order.length if slot.rotation_z_deg == 0 else order.width)
            for slot in slots
        ),
        max(
            slot.y + (order.width if slot.rotation_z_deg == 0 else order.length)
            for slot in slots
        ),
    )


def _axis_count(span: float, item: float, gap: float) -> int:
    return max(0, math.floor((span + gap + EPSILON) / (item + gap)))
