from __future__ import annotations

import pytest
from openpyxl import Workbook

from palletizing_algorithm import fulfillment
from palletizing_algorithm.models import MaterialMaster, Order


def _write_master(path, rows, include_active=False) -> None:
    workbook = Workbook()
    sheet = workbook.active
    headers = list(fulfillment.MATERIAL_MASTER_HEADERS)
    if include_active:
        headers.append("启用")
    sheet.append(headers)
    for row in rows:
        sheet.append(row)
    workbook.save(path)
    workbook.close()


def test_material_master_workbook_is_loaded(tmp_path) -> None:
    source = tmp_path / "物料主数据.xlsx"
    _write_master(
        source,
        [
            ["A", 30, "启用"],
            ["B", 24, "停用"],
        ],
        include_active=True,
    )

    master = fulfillment.load_material_master(source)

    assert master == {
        "A": MaterialMaster("A", 30, True),
        "B": MaterialMaster("B", 24, False),
    }


@pytest.mark.parametrize("quantity", [None, 0, -1, 1.5, "bad"])
def test_material_master_rejects_invalid_full_pallet_quantity(
    tmp_path,
    quantity,
) -> None:
    source = tmp_path / "物料主数据.xlsx"
    _write_master(source, [["A", quantity]])

    with pytest.raises(fulfillment.ExcelFormatError, match="必须是正整数"):
        fulfillment.load_material_master(source)


def test_material_master_rejects_duplicate_specifications(tmp_path) -> None:
    source = tmp_path / "物料主数据.xlsx"
    _write_master(source, [["A", 30], ["A", 40]])

    with pytest.raises(fulfillment.MaterialMasterError, match="不能重复.*A"):
        fulfillment.load_material_master(source)


def test_order_is_split_into_direct_pallets_and_loose_picks() -> None:
    orders = [
        Order("A", 500, 400, 300, 70),
        Order("B", 300, 200, 150, 12),
        Order("C", 250, 200, 100, 60),
    ]
    master = {
        "A": MaterialMaster("A", 30),
        "B": MaterialMaster("B", 24),
        "C": MaterialMaster("C", 30),
    }

    breakdown = fulfillment.split_order_for_fulfillment(orders, master)

    assert [
        (
            line.order_id,
            line.full_pallet_count,
            line.direct_quantity,
            line.loose_quantity,
        )
        for line in breakdown.lines
    ] == [
        ("A", 2, 60, 10),
        ("B", 0, 0, 12),
        ("C", 2, 60, 0),
    ]
    assert [(item.order_id, item.quantity) for item in breakdown.loose_orders] == [
        ("A", 10),
        ("B", 12),
    ]
    assert breakdown.total_quantity == 142
    assert breakdown.full_pallet_count == 4
    assert breakdown.direct_quantity == 120
    assert breakdown.loose_quantity == 22


def test_split_rejects_missing_or_inactive_material_before_returning_result() -> None:
    orders = [
        Order("A", 500, 400, 300, 10),
        Order("B", 300, 200, 150, 8),
    ]

    with pytest.raises(fulfillment.MaterialMasterError, match="B.*缺失"):
        fulfillment.split_order_for_fulfillment(
            orders,
            {"A": MaterialMaster("A", 30)},
        )

    with pytest.raises(fulfillment.MaterialMasterError, match="B.*停用"):
        fulfillment.split_order_for_fulfillment(
            orders,
            {
                "A": MaterialMaster("A", 30),
                "B": MaterialMaster("B", 20, active=False),
            },
        )
