from __future__ import annotations

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from openpyxl import Workbook

from pallet_host.excel_io import load_order_plan
from .workbook_fixtures import create_sample_workbooks


class ExcelPlanTests(unittest.TestCase):
    def test_sample_workbooks_are_parsed_and_reconciled(self) -> None:
        with TemporaryDirectory() as temporary:
            order, result = create_sample_workbooks(Path(temporary))
            plan = load_order_plan(str(order), str(result), "T-SAMPLE")

            self.assertEqual(plan.total_boxes, 36)
            self.assertEqual(plan.total_pallets, 1)
            self.assertEqual(plan.delivery_sequence, ["O006", "O003", "O002", "O005", "O004", "O001"])
            self.assertEqual(plan.placements[0].placement_id, "T-SAMPLE:1:1")
            self.assertEqual(plan.placements[-1].placement_id, "T-SAMPLE:1:36")
            self.assertEqual(plan.specs["O006"].quantity, 12)

    def test_new_and_legacy_angle_headers_are_normalized_to_xyz_intrinsic_order(self) -> None:
        with TemporaryDirectory() as temporary:
            directory = Path(temporary)
            order = directory / "订单.xlsx"
            order_book = Workbook()
            order_sheet = order_book.active
            order_sheet.append(["纸箱规格", "长", "宽", "高", "数量"])
            order_sheet.append(["A", 400, 300, 200, 1])
            order_book.save(order)
            order_book.close()

            cases = (
                ("码放坐标(x,y,z,Rx,Ry,Rz)", "(1,2,3,10,20,30)", (1, 2, 3, 10, 20, 30)),
                ("码放坐标(x,y,z,Rz,Ry,Rx)", "(1,2,3,10,20,30)", (1, 2, 3, 30, 20, 10)),
            )
            for index, (pose_header, pose_text, expected) in enumerate(cases):
                with self.subTest(pose_header=pose_header):
                    result = directory / "结果{}.xlsx".format(index)
                    result_book = Workbook()
                    result_sheet = result_book.active
                    result_sheet.append(["垛位", "序号", "纸箱规格", pose_header])
                    result_sheet.append([1, 1, "A", pose_text])
                    result_book.save(result)
                    result_book.close()

                    plan = load_order_plan(str(order), str(result), "T-ANGLE")

                    self.assertEqual(plan.placements[0].pose, expected)


if __name__ == "__main__":
    unittest.main()
