from __future__ import annotations

from pathlib import Path
from typing import Any, Iterable, Mapping, Optional, Union

from .io import ExcelFormatError, openpyxl_runtime
from .models import (
    MaterialMaster,
    Order,
    OrderBreakdown,
    OrderBreakdownLine,
    validate_orders,
)


MATERIAL_MASTER_HEADERS = ("纸箱规格", "仓库满垛数量")
MATERIAL_ACTIVE_HEADERS = {"启用", "是否启用", "启用状态"}


class MaterialMasterError(ValueError):
    """物料主数据缺失、重复、停用或内容非法。"""


def load_material_master(path: Union[str, Path]) -> dict[str, MaterialMaster]:
    """读取物料主数据 Excel，并按纸箱规格返回唯一映射。"""
    source = Path(path).resolve()
    if not source.is_file():
        raise FileNotFoundError(f"物料主数据文件不存在：{source}")
    if source.suffix.lower() != ".xlsx":
        raise ExcelFormatError("物料主数据文件必须是 .xlsx 格式。")

    _, load_workbook, *_ = openpyxl_runtime()
    try:
        workbook = load_workbook(source, read_only=True, data_only=True)
    except Exception as exc:
        raise ExcelFormatError(f"无法读取物料主数据工作簿：{exc}") from exc
    try:
        if not workbook.worksheets:
            raise ExcelFormatError("物料主数据工作簿中没有工作表。")
        values = [
            list(row)
            for row in workbook.worksheets[0].iter_rows(values_only=True)
        ]
    finally:
        workbook.close()

    if not values:
        raise ExcelFormatError("物料主数据工作表为空。")
    headers = [_cell_text(value) for value in values[0]]
    if tuple(headers[:2]) != MATERIAL_MASTER_HEADERS:
        raise ExcelFormatError(
            f"物料主数据表头前两列必须为：{'、'.join(MATERIAL_MASTER_HEADERS)}。"
        )
    active_column = _active_column_index(headers)

    masters: dict[str, MaterialMaster] = {}
    duplicates: set[str] = set()
    for row_number, row in enumerate(values[1:], start=2):
        cells = list(row)
        if not any(_cell_text(value) for value in cells):
            continue
        spec_id = _cell_text(cells[0] if cells else None)
        if not spec_id:
            raise ExcelFormatError(f"物料主数据第 {row_number} 行纸箱规格为空。")
        full_pallet_value = cells[1] if len(cells) > 1 else None
        full_pallet_quantity = _positive_int(
            full_pallet_value,
            f"物料主数据第 {row_number} 行仓库满垛数量",
        )
        active = True
        if active_column is not None:
            active_value = (
                cells[active_column] if len(cells) > active_column else None
            )
            active = _active_value(active_value, row_number)
        try:
            master = MaterialMaster(
                order_id=spec_id,
                full_pallet_quantity=full_pallet_quantity,
                active=active,
            )
        except ValueError as exc:
            raise ExcelFormatError(str(exc)) from exc
        if master.order_id in masters:
            duplicates.add(master.order_id)
        else:
            masters[master.order_id] = master

    if duplicates:
        raise MaterialMasterError(
            f"物料主数据中的纸箱规格不能重复：{', '.join(sorted(duplicates))}"
        )
    if not masters:
        raise ExcelFormatError("物料主数据中没有纸箱规格数据。")
    return masters


def split_order_for_fulfillment(
    orders: Iterable[Order],
    master: Mapping[str, MaterialMaster],
) -> OrderBreakdown:
    """将整张订单拆为满垛直发数量和需要进入码垛站的散拣数量。"""
    order_list = validate_orders(orders)
    master_by_id = _validated_master_index(master)

    lines: list[OrderBreakdownLine] = []
    for order in order_list:
        item = master_by_id.get(order.order_id)
        if item is None:
            raise MaterialMasterError(
                f"纸箱规格 {order.order_id} 在物料主数据中缺失，整张订单不能计算。"
            )
        if not item.active:
            raise MaterialMasterError(
                f"纸箱规格 {order.order_id} 在物料主数据中已停用，整张订单不能计算。"
            )
        full_pallet_count, loose_quantity = divmod(
            order.quantity,
            item.full_pallet_quantity,
        )
        lines.append(
            OrderBreakdownLine(
                order=order,
                full_pallet_quantity=item.full_pallet_quantity,
                full_pallet_count=full_pallet_count,
                direct_quantity=full_pallet_count * item.full_pallet_quantity,
                loose_quantity=loose_quantity,
            )
        )
    return OrderBreakdown(tuple(lines))


def _validated_master_index(
    master: Mapping[str, MaterialMaster],
) -> dict[str, MaterialMaster]:
    if not isinstance(master, Mapping):
        raise MaterialMasterError("物料主数据必须是按纸箱规格索引的映射。")
    indexed: dict[str, MaterialMaster] = {}
    duplicates: set[str] = set()
    for item in master.values():
        if not isinstance(item, MaterialMaster):
            raise MaterialMasterError("物料主数据映射中包含无效的数据项。")
        if item.order_id in indexed:
            duplicates.add(item.order_id)
        indexed[item.order_id] = item
    if duplicates:
        raise MaterialMasterError(
            f"物料主数据中的纸箱规格不能重复：{', '.join(sorted(duplicates))}"
        )
    return indexed


def _active_column_index(headers: list[str]) -> Optional[int]:
    matches = [
        index for index, header in enumerate(headers) if header in MATERIAL_ACTIVE_HEADERS
    ]
    if len(matches) > 1:
        raise ExcelFormatError("物料主数据中只能有一个启用状态列。")
    return matches[0] if matches else None


def _active_value(value: Any, row_number: int) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if float(value) == 1.0:
            return True
        if float(value) == 0.0:
            return False
    text = _cell_text(value).lower()
    if text in {"1", "true", "yes", "y", "是", "启用", "有效"}:
        return True
    if text in {"0", "false", "no", "n", "否", "停用", "无效"}:
        return False
    raise ExcelFormatError(
        f"物料主数据第 {row_number} 行启用状态必须为启用/停用、是/否或 1/0。"
    )


def _positive_int(value: Any, label: str) -> int:
    if isinstance(value, bool):
        raise ExcelFormatError(f"{label}必须是正整数。")
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ExcelFormatError(f"{label}必须是正整数。") from exc
    integer = int(number)
    if number != integer or integer <= 0:
        raise ExcelFormatError(f"{label}必须是正整数。")
    return integer


def _cell_text(value: Any) -> str:
    return "" if value is None else str(value).strip()
