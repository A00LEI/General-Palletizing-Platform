from __future__ import annotations

from openpyxl import Workbook, load_workbook

from palletizing_algorithm import GripperSpec, Order, PalletSpec, PlanningSettings, plan_order
from palletizing_algorithm.io import (
    ORDER_HEADERS,
    RESULT_HEADERS,
    ExcelFormatError,
    export_result_excel,
    load_order_excel,
)


def test_customer_order_workbook_is_imported(tmp_path) -> None:
    source = tmp_path / "订单测试.xlsx"
    workbook = Workbook()
    sheet = workbook.active
    sheet.append(ORDER_HEADERS)
    sheet.append(("SKU-A", 390, 490, 200, 6))
    workbook.save(source)
    workbook.close()

    assert load_order_excel(source) == [Order("SKU-A", 390, 490, 200, 6)]


def test_invalid_order_headers_are_rejected(tmp_path) -> None:
    source = tmp_path / "错误订单.xlsx"
    workbook = Workbook()
    workbook.active.append(("型号", "长", "宽", "高", "数量"))
    workbook.save(source)
    workbook.close()

    try:
        load_order_excel(source)
    except ExcelFormatError as exc:
        assert "订单表头必须为" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("非法表头未被拒绝")


def test_result_excel_contains_transition_and_placement_pose(tmp_path) -> None:
    result = plan_order(
        PalletSpec(1200, 1000, 1800),
        [Order("SKU-A", 390, 490, 200, 2)],
        gripper=GripperSpec(300, 250, 10, 50, 60),
        settings=PlanningSettings(max_search_nodes=30),
    )
    target = export_result_excel(result, tmp_path / "结果.xlsx")

    workbook = load_workbook(target, read_only=True, data_only=True)
    rows = list(workbook.active.iter_rows(values_only=True))
    workbook.close()
    assert rows[0] == RESULT_HEADERS
    assert len(rows) == 3
    assert rows[1][3].startswith("(")
    assert rows[1][4].startswith("(")
