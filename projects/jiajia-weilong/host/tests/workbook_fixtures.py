from __future__ import annotations

from pathlib import Path
from typing import Tuple

from openpyxl import Workbook


def create_sample_workbooks(directory: Path) -> Tuple[Path, Path]:
    """生成稳定的36箱测试订单，避免测试依赖工作区根目录中的业务文件。"""

    directory.mkdir(parents=True, exist_ok=True)
    order = directory / "synthetic_order.xlsx"
    result = directory / "synthetic_order_码垛计算结果.xlsx"
    specifications = [
        ("O006", 550, 270, 220, 12),
        ("O003", 480, 320, 210, 6),
        ("O002", 450, 300, 200, 5),
        ("O005", 520, 260, 230, 5),
        ("O004", 500, 280, 240, 4),
        ("O001", 400, 300, 180, 4),
    ]

    order_book = Workbook()
    order_sheet = order_book.active
    order_sheet.append(["纸箱规格", "长", "宽", "高", "数量"])
    for row in specifications:
        order_sheet.append(list(row))
    order_book.save(order)
    order_book.close()

    result_book = Workbook()
    result_sheet = result_book.active
    result_sheet.append(
        ["垛位", "序号", "纸箱规格", "码放坐标(x,y,z,Rx,Ry,Rz)"]
    )
    sequence = 1
    for spec_code, _length, _width, height, quantity in specifications:
        for spec_index in range(quantity):
            x = 100 + (spec_index % 4) * 120
            y = 100 + ((spec_index // 4) % 3) * 100
            z = (sequence - 1) // 12 * height
            result_sheet.append(
                [
                    1,
                    sequence,
                    spec_code,
                    "({},{},{},0,0,0)".format(x, y, z),
                ]
            )
            sequence += 1
    result_book.save(result)
    result_book.close()
    return order, result
