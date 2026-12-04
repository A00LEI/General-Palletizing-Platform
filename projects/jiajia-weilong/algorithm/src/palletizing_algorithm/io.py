from __future__ import annotations

import os
import tempfile
from pathlib import Path
from typing import Any, Iterable, Sequence, Union

from .models import Order, PackingResult, validate_orders


ORDER_HEADERS = ("纸箱规格", "长", "宽", "高", "数量")
RESULT_HEADERS = (
    "垛位",
    "序号",
    "纸箱规格",
    "过渡坐标(x,y,z,Rx,Ry,Rz)",
    "码放坐标(x,y,z,Rx,Ry,Rz)",
)


class ExcelFormatError(ValueError):
    """客户订单或结果工作簿不符合公开格式。"""


class SpreadsheetRuntimeError(RuntimeError):
    """离线环境缺少openpyxl。"""


def openpyxl_runtime() -> tuple[Any, ...]:
    try:
        from openpyxl import Workbook, load_workbook
        from openpyxl.styles import Alignment, Font
    except ImportError as exc:
        raise SpreadsheetRuntimeError(
            "缺少Excel运行依赖openpyxl，请使用离线wheelhouse安装algorithm配置。"
        ) from exc
    return Workbook, load_workbook, Alignment, Font


def load_order_excel(path: Union[str, Path]) -> list[Order]:
    source = Path(path).resolve()
    if not source.is_file():
        raise FileNotFoundError(f"订单文件不存在：{source}")
    if source.suffix.lower() != ".xlsx":
        raise ExcelFormatError("订单文件必须是.xlsx格式。")
    _workbook, load_workbook, _alignment, _font = openpyxl_runtime()
    try:
        workbook = load_workbook(str(source), read_only=True, data_only=True)
    except Exception as exc:
        raise ExcelFormatError(f"无法读取订单工作簿：{exc}") from exc
    try:
        if not workbook.worksheets:
            raise ExcelFormatError("订单工作簿中没有工作表。")
        rows = list(workbook.worksheets[0].iter_rows(values_only=True))
    finally:
        workbook.close()
    if not rows:
        raise ExcelFormatError("订单工作表为空。")
    headers = tuple(_text(value) for value in rows[0][: len(ORDER_HEADERS)])
    if headers != ORDER_HEADERS:
        raise ExcelFormatError(f"订单表头必须为：{'、'.join(ORDER_HEADERS)}。")
    result: list[Order] = []
    for row_number, raw in enumerate(rows[1:], start=2):
        row = list(raw) + [None] * len(ORDER_HEADERS)
        row = row[: len(ORDER_HEADERS)]
        if not any(_text(value) for value in row):
            continue
        try:
            quantity_number = float(row[4])
            quantity = int(quantity_number)
            if quantity_number != quantity:
                raise ValueError
            result.append(
                Order(
                    order_id=_text(row[0]),
                    length=float(row[1]),
                    width=float(row[2]),
                    height=float(row[3]),
                    quantity=quantity,
                )
            )
        except (TypeError, ValueError) as exc:
            raise ExcelFormatError(f"订单第{row_number}行包含非法尺寸或数量。") from exc
    if not result:
        raise ExcelFormatError("订单中没有纸箱规格数据。")
    try:
        return validate_orders(result)
    except ValueError as exc:
        raise ExcelFormatError(str(exc)) from exc


def export_result_excel(result: PackingResult, path: Union[str, Path]) -> Path:
    """保留既有四列含义并在码放坐标前增加过渡坐标列。"""
    target = Path(path).resolve()
    if target.suffix.lower() != ".xlsx":
        raise ExcelFormatError("码垛结果文件必须是.xlsx格式。")
    Workbook, _load_workbook, Alignment, Font = openpyxl_runtime()
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "码垛结果"
    sheet.append(RESULT_HEADERS)
    for cell in sheet[1]:
        cell.font = Font(bold=True)
        cell.alignment = Alignment(horizontal="center")
    for plan in result.pallets:
        for placement in sorted(plan.placements, key=lambda value: value.sequence):
            sheet.append(
                (
                    plan.pallet_id,
                    placement.sequence,
                    placement.order_id,
                    _pose_text(placement.transition_pose),
                    _pose_text(placement.placement_pose),
                )
            )
    for column, width in zip("ABCDE", (10, 10, 18, 42, 42)):
        sheet.column_dimensions[column].width = width
    target.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{target.stem}.", suffix=".xlsx", dir=str(target.parent)
    )
    os.close(descriptor)
    temporary = Path(temporary_name)
    try:
        workbook.save(str(temporary))
        workbook.close()
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)
    return target


def _pose_text(values: Sequence[float]) -> str:
    return "({})".format(",".join(f"{float(value):g}" for value in values))


def _text(value: object) -> str:
    return "" if value is None else str(value).strip()
