from __future__ import annotations

from palletizing_algorithm import Order, PalletSpec, generate_sku_layer_blocks


def _oriented_size(order: Order, rotation: int) -> tuple[float, float]:
    return (
        (order.length, order.width)
        if rotation == 0
        else (order.width, order.length)
    )


def test_layer_block_generator_emits_dense_full_and_tail_blocks() -> None:
    pallet = PalletSpec(1000, 800, 1600)
    order = Order("A", 300, 200, 180, 12)

    full = generate_sku_layer_blocks(pallet, order, box_gap=10)
    tail = generate_sku_layer_blocks(pallet, order, box_gap=10, max_boxes=5)

    assert full
    assert full[0].box_count >= 8
    assert full[0].is_full_layer
    assert tail
    assert tail[0].box_count == 5
    assert any(item.kind.startswith("block_") for item in tail)

    for pattern in (*full, *tail):
        assert 0 < pattern.block_fill_ratio <= 1
        assert 0 < pattern.pallet_coverage_ratio <= 1
        for slot in pattern.slots:
            length, width = _oriented_size(order, slot.rotation_z_deg)
            assert slot.x >= 0 and slot.y >= 0
            assert slot.x + length <= pallet.length
            assert slot.y + width <= pallet.width


def test_layer_block_generator_is_deterministic_and_gap_aware() -> None:
    pallet = PalletSpec(1200, 1000, 1800)
    order = Order("MIX", 600, 380, 200, 8)
    left = generate_sku_layer_blocks(pallet, order, box_gap=20)
    right = generate_sku_layer_blocks(pallet, order, box_gap=20)

    assert left == right
    for pattern in left:
        slots = pattern.slots
        for index, first in enumerate(slots):
            first_length, first_width = _oriented_size(order, first.rotation_z_deg)
            for second in slots[index + 1 :]:
                second_length, second_width = _oriented_size(
                    order, second.rotation_z_deg
                )
                x_gap = max(
                    second.x - (first.x + first_length),
                    first.x - (second.x + second_length),
                )
                y_gap = max(
                    second.y - (first.y + first_width),
                    first.y - (second.y + second_width),
                )
                assert x_gap >= 20 - 1e-7 or y_gap >= 20 - 1e-7
