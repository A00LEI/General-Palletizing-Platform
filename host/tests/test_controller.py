from __future__ import annotations

import os
import shutil
import tempfile
import time
import unittest
from pathlib import Path
from typing import List, Optional, Tuple

from openpyxl import Workbook

from pallet_host.agv import SimulatedAGVAdapter
from pallet_host.controller import ControllerError, MasterController
from pallet_host.persistence import JsonStateStore
from pallet_host.protocol import load_protocol_commands
from .workbook_fixtures import create_sample_workbooks


def config(input_directory: Path, output_directory: Path) -> dict:
    return {
        "dimension_tolerance": {"absolute_mm": 10, "relative": 0.02},
        "recognition_retry_limit": 3,
        "recognition_retry_delay_seconds": 0.01,
        "auto_start_on_blocked": False,
        "station_blocked_retry_seconds": 999,
        "timeouts": {"algorithm_seconds": 999, "vision_seconds": 999, "robot_seconds": 999},
        "order_exchange": {
            "input_directory": str(input_directory),
            "output_directory": str(output_directory),
        },
    }


class Harness:
    def __init__(self, directory: Path, install_sample: bool = True, protocol_commands: Optional[dict] = None) -> None:
        self.vision: List[str] = []
        self.robot: List[str] = []
        self.algorithm: List[str] = []
        self.input_directory = directory / "input"
        self.output_directory = directory / "output"
        self.input_directory.mkdir()
        self.output_directory.mkdir()
        self.sample_order, self.sample_result = create_sample_workbooks(
            directory / "fixtures"
        )
        if install_sample:
            shutil.copyfile(
                str(self.sample_order),
                str(self.input_directory / self.sample_order.name),
            )
        self.agv = SimulatedAGVAdapter()
        self.store = JsonStateStore(directory / "state.json")
        controller_config = config(self.input_directory, self.output_directory)
        if protocol_commands is not None:
            controller_config["protocol_commands"] = protocol_commands
        self.commands = load_protocol_commands(controller_config)
        self.controller = MasterController(controller_config, self.store, self.agv)
        self.controller.set_senders(self._vision_send, self._robot_send, self._algorithm_send)
        self.controller.set_connection("vision", True)
        self.controller.set_connection("robot", True)
        self.controller.set_connection("algorithm", True)

    def _vision_send(self, line: str) -> bool:
        self.vision.append(line)
        return True

    def _robot_send(self, line: str) -> bool:
        self.robot.append(line)
        return True

    def _algorithm_send(self, line: str) -> bool:
        self.algorithm.append(line)
        return True

    def put_order(self, source: Path, name: Optional[str] = None) -> Path:
        target = self.input_directory / (name or source.name)
        if source.resolve() != target.resolve():
            shutil.copyfile(str(source), str(target))
        os.utime(str(target), None)
        return target

    def publish_result(self, source: Path, order_path: Path) -> Path:
        target = self.output_directory / "{}_码垛计算结果.xlsx".format(order_path.stem)
        if source.resolve() != target.resolve():
            shutil.copyfile(str(source), str(target))
        os.utime(str(target), None)
        return target

    def plan_order(self, order_path: Optional[Path] = None, result_path: Optional[Path] = None) -> Tuple[str, int]:
        selected_order = (
            self.input_directory / self.sample_order.name
            if order_path is None
            else self.put_order(order_path)
        )
        task_id = self.controller.request_new_order()
        self.publish_result(result_path or self.sample_result, selected_order)
        operation = self.controller.algorithm_operation
        assert operation is not None and operation["kind"] == "NEW_ORDER"
        station_id = int(operation["station_id"])
        self.controller.handle_algorithm_line(self.commands["algorithm_success"])
        return task_id, station_id

    def make_ready(self, station_id: int) -> None:
        self.controller.mark_source_ready(station_id)
        self.controller.mark_output_ready(station_id)


def create_single_box_files(directory: Path, stem: str, spec: str = "A") -> Tuple[Path, Path]:
    order = directory / "{}.xlsx".format(stem)
    result = directory / "{}_结果.xlsx".format(stem)
    order_book = Workbook()
    order_sheet = order_book.active
    order_sheet.append(["纸箱规格", "长", "宽", "高", "数量"])
    order_sheet.append([spec, 100, 80, 60, 1])
    order_book.save(str(order))
    result_book = Workbook()
    result_sheet = result_book.active
    result_sheet.append(["垛位", "序号", "纸箱规格", "码放坐标(x,y,z,Rx,Ry,Rz)"])
    result_sheet.append([1, 1, spec, "(1,2,3,0,0,0)"])
    result_book.save(str(result))
    return order, result


class ControllerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.directory = Path(self.temp.name)
        self.harness = Harness(self.directory)

    def tearDown(self) -> None:
        self.harness.controller.shutdown()
        self.temp.cleanup()

    def test_algorithm_connection_is_separate_from_vision(self) -> None:
        task_id = self.harness.controller.request_new_order()
        self.assertEqual(self.harness.algorithm, ["new_order"])
        self.assertEqual(self.harness.vision, [])
        operation = self.harness.controller.algorithm_operation
        self.assertIsNotNone(operation)
        self.assertEqual(operation["task_id"], task_id)
        self.harness.publish_result(
            self.harness.sample_result,
            self.harness.input_directory / self.harness.sample_order.name,
        )
        self.harness.controller.handle_algorithm_line("order_sort_ok")
        snapshot = self.harness.controller.snapshot()
        self.assertEqual(snapshot["jobs"][-1]["status"], "RUNNING")
        self.assertEqual(snapshot["jobs"][-1]["station_id"], 1)
        self.assertEqual(snapshot["stations"]["1"]["state"], "WAIT_RESOURCES")

    def test_single_order_can_be_preferred_to_station_two(self) -> None:
        self.harness.controller.set_preferred_station(2)

        _task_id, station_id = self.harness.plan_order()

        snapshot = self.harness.controller.snapshot()
        self.assertEqual(station_id, 2)
        self.assertEqual(snapshot["preferred_station_id"], 2)
        self.assertEqual(snapshot["stations"]["1"]["state"], "IDLE")
        self.assertEqual(snapshot["stations"]["2"]["state"], "WAIT_RESOURCES")
        self.assertEqual(snapshot["jobs"][-1]["station_id"], 2)

    def test_preferred_station_is_persisted_across_restart(self) -> None:
        self.harness.controller.set_preferred_station(2)

        restored = MasterController(
            config(self.harness.input_directory, self.harness.output_directory),
            self.harness.store,
            SimulatedAGVAdapter(),
        )
        try:
            self.assertEqual(restored.snapshot()["preferred_station_id"], 2)
        finally:
            restored.shutdown()

    def test_preferred_station_cannot_change_during_algorithm_request(self) -> None:
        self.harness.controller.request_new_order()

        with self.assertRaisesRegex(ControllerError, "正在计算"):
            self.harness.controller.set_preferred_station(2)

        self.assertEqual(self.harness.controller.snapshot()["preferred_station_id"], 1)

    def test_classified_algorithm_failure_is_recorded_as_job_alarm(self) -> None:
        self.harness.controller.request_new_order()

        self.harness.controller.handle_algorithm_line(
            "order_sort_fail|invalid_format"
        )

        job = self.harness.controller.snapshot()["jobs"][-1]
        self.assertEqual(job["status"], "FAILED")
        self.assertEqual(
            job["error"],
            "订单文件无法读取或格式不符合约定（invalid_format）",
        )
        self.assertIsNone(self.harness.controller.algorithm_operation)

    def test_algorithm_result_selects_order_instead_of_latest_input(self) -> None:
        selected_order, selected_result = create_single_box_files(self.directory, "算法选中订单", "A")
        newer_order, _ = create_single_box_files(self.directory, "时间更新但未选中", "B")
        selected_input = self.harness.put_order(selected_order)
        newer_input = self.harness.put_order(newer_order)
        future = time.time_ns() + 2_000_000_000
        os.utime(str(newer_input), ns=(future, future))
        self.harness.controller.request_new_order()
        planning_job = self.harness.controller.snapshot()["jobs"][-1]
        self.assertEqual(planning_job["order_path"], "")
        self.harness.publish_result(selected_result, selected_input)
        self.harness.controller.handle_algorithm_line("order_sort_ok")
        completed_job = self.harness.controller.snapshot()["jobs"][-1]
        self.assertEqual(Path(completed_job["order_path"]).name, "算法选中订单.xlsx")

    def test_robot_receives_station_dimensions_and_three_poses_in_one_message(self) -> None:
        order, result = create_single_box_files(self.directory, "双位姿协议订单", "A")
        _, station_id = self.harness.plan_order(order, result)
        self.harness.make_ready(station_id)
        self.harness.controller.handle_vision_line("1,10,20,30,40,50,60,100,80")
        self.assertEqual(
            self.harness.robot[-1],
            "1,100,80,60,0,10,20,30,40,50,60,1,2,3,0,0,0,1,2,3,0,0,0,0",
        )

    def test_all_fixed_protocol_commands_can_be_customized(self) -> None:
        custom_directory = self.directory / "custom_commands"
        custom_directory.mkdir()
        commands = {
            "algorithm_new_order": "开始新订单",
            "algorithm_success": "排序完成",
            "algorithm_failure": "排序失败",
            "vision_photo": "拍照",
            "vision_error": "视觉错误",
            "robot_ready": "机器人就绪",
            "robot_picked": "抓取完成",
            "robot_pick_failed": "抓取失败",
            "robot_placed": "码放完成",
            "robot_place_failed": "码放失败",
        }
        harness = Harness(custom_directory, protocol_commands=commands)
        try:
            harness.controller.request_new_order()
            self.assertEqual(harness.algorithm[-1], "开始新订单")
            harness.publish_result(
                harness.sample_result,
                harness.input_directory / harness.sample_order.name,
            )
            harness.controller.handle_algorithm_line("排序完成")
            harness.make_ready(1)
            self.assertEqual(harness.vision[-1], "拍照,1")
            harness.controller.handle_vision_line("1,10,20,30,180,0,0,550,270")
            self.assertEqual(len(harness.robot[-1].split(",")), 24)
            self.assertTrue(harness.robot[-1].startswith("1,550,270,220,0,10,20,30,180,0,0,"))
            harness.controller.handle_robot_line("抓取完成,1")
            self.assertEqual(len(harness.robot), 1)
            harness.controller.handle_robot_line("码放完成,1")
            snapshot = harness.controller.snapshot()
            self.assertEqual(snapshot["stations"]["1"]["cursor"], 1)
        finally:
            harness.controller.clear_all_state()

    def test_picked_is_inflight_and_placed_commits_once(self) -> None:
        _, station_id = self.harness.plan_order()
        self.harness.make_ready(station_id)
        self.assertEqual(self.harness.vision[-1], "d,1")
        self.harness.controller.handle_vision_line("1,10,20,30,180,0,0,550,270")
        task = self.harness.robot[-1]
        self.assertTrue(task.startswith("1,550,270,220,0,10,20,30,180,0,0,"))
        self.assertEqual(len(task.split(",")), 24)
        self.assertNotIn("订单", task)
        sent_count = len(self.harness.robot)
        self.harness.controller.handle_robot_line("PICKED,1")
        snapshot = self.harness.controller.snapshot()
        self.assertEqual(len(snapshot["stations"]["1"]["committed_ids"]), 0)
        self.assertEqual(len(self.harness.robot), sent_count)
        self.assertEqual(self.harness.vision[-1], "d,1")
        self.harness.controller.handle_robot_line("PLACED,1")
        snapshot = self.harness.controller.snapshot()
        self.assertEqual(snapshot["stations"]["1"]["cursor"], 1)
        self.assertEqual(snapshot["stations"]["1"]["spec_placed"]["O006"], 1)
        self.harness.controller.handle_robot_line("PLACED,1")
        self.assertEqual(self.harness.controller.snapshot()["stations"]["1"]["cursor"], 1)

    def test_swapped_length_width_is_accepted(self) -> None:
        _, station_id = self.harness.plan_order()
        self.harness.make_ready(station_id)
        self.harness.controller.handle_vision_line("1,10,20,30,180,0,0,270,550")
        self.assertEqual(len(self.harness.robot[-1].split(",")), 24)
        self.assertEqual(list(map(float, self.harness.robot[-1].split(",")[1:4])), [550, 270, 220])
        self.assertTrue(self.harness.robot[-1].startswith("1,"))

    def test_dimension_alarm_locks_current_station(self) -> None:
        _, station_id = self.harness.plan_order()
        self.harness.make_ready(station_id)
        self.harness.controller.handle_vision_line("1,10,20,30,180,0,0,999,999")
        snapshot = self.harness.controller.snapshot()
        self.assertEqual(snapshot["stations"]["1"]["state"], "ALARM")
        self.assertEqual(snapshot["stations"]["2"]["state"], "IDLE")

    def test_three_zero_results_release_source_and_keep_cursor(self) -> None:
        _, station_id = self.harness.plan_order()
        self.harness.make_ready(station_id)
        for attempt in range(3):
            self.harness.controller.handle_vision_line("0,0,0,0,0,0,0,0,0")
            if attempt < 2:
                deadline = time.time() + 1.0
                while time.time() < deadline:
                    operation = self.harness.controller.vision_operation
                    if operation is not None and operation.get("kind") == "PHOTO":
                        break
                    time.sleep(0.01)
                else:
                    self.fail("视觉重拍没有触发")
        station = self.harness.controller.snapshot()["stations"]["1"]
        self.assertEqual(station["cursor"], 0)
        self.assertTrue(station["source_clear_pending"])
        self.assertTrue(any(command.action == "RELEASE_SOURCE" for command in self.harness.agv.history))

    def test_restart_with_inflight_box_requires_manual_recovery(self) -> None:
        _, station_id = self.harness.plan_order()
        self.harness.make_ready(station_id)
        self.harness.controller.handle_vision_line("1,10,20,30,180,0,0,550,270")
        self.harness.controller.handle_robot_line("PICKED,1")
        restored = MasterController(config(self.harness.input_directory, self.harness.output_directory), self.harness.store, SimulatedAGVAdapter())
        snapshot = restored.snapshot()
        self.assertEqual(snapshot["stations"]["1"]["state"], "RECOVERY_REQUIRED")
        restored.recover_as_cleared(1)
        self.assertEqual(restored.snapshot()["stations"]["1"]["cursor"], 0)

    def test_pallet_change_keeps_same_spec_then_spec_change_releases_source(self) -> None:
        order = self.directory / "多垛订单.xlsx"
        result = self.directory / "多垛订单_结果.xlsx"
        order_book = Workbook()
        order_sheet = order_book.active
        order_sheet.append(["纸箱规格", "长", "宽", "高", "数量"])
        order_sheet.append(["A", 100, 80, 60, 2])
        order_sheet.append(["B", 200, 150, 90, 1])
        order_book.save(str(order))
        result_book = Workbook()
        result_sheet = result_book.active
        result_sheet.append(["垛位", "序号", "纸箱规格", "码放坐标(x,y,z,Rx,Ry,Rz)"])
        result_sheet.append([1, 1, "A", "(1,2,3,0,0,0)"])
        result_sheet.append([2, 1, "A", "(4,5,6,0,0,0)"])
        result_sheet.append([2, 2, "B", "(7,8,9,0,0,0)"])
        result_book.save(str(result))
        _, station_id = self.harness.plan_order(order, result)
        self.harness.make_ready(station_id)
        self.harness.controller.handle_vision_line("1,10,20,30,180,0,0,100,80")
        self.harness.controller.handle_robot_line("PICKED,1")
        self.assertIsNotNone(self.harness.controller.vision_operation)
        self.harness.controller.handle_vision_line("1,11,21,31,180,0,0,100,80")
        self.harness.controller.handle_robot_line("PLACED,1")
        station = self.harness.controller.snapshot()["stations"]["1"]
        self.assertTrue(station["output_clear_pending"])
        self.assertFalse(station["source_clear_pending"])
        self.harness.controller.mark_output_cleared(1)
        self.harness.controller.mark_output_ready(1)
        self.assertEqual(len(self.harness.robot[-1].split(",")), 24)
        self.assertTrue(self.harness.robot[-1].startswith("1,100,80,60,0,11,21,31,180,0,0,"))
        self.harness.controller.handle_robot_line("PICKED,1")
        self.harness.controller.handle_robot_line("PLACED,1")
        station = self.harness.controller.snapshot()["stations"]["1"]
        self.assertTrue(station["source_clear_pending"])
        self.assertFalse(station["output_clear_pending"])

    def test_robot_action_must_block_second_order_calculation(self) -> None:
        self.harness.plan_order()
        self.harness.make_ready(1)
        newer = self.directory / "下一订单.xlsx"
        shutil.copyfile(str(self.harness.sample_order), str(newer))
        self.harness.put_order(newer)
        with self.assertRaisesRegex(ControllerError, "机器人动作中"):
            self.harness.controller.request_new_order()
        self.assertEqual(self.harness.algorithm, ["new_order"])

    def test_alarm_on_station_one_allows_second_order_for_station_two(self) -> None:
        self.harness.plan_order()
        self.harness.make_ready(1)
        self.harness.controller.handle_vision_line("1,10,20,30,180,0,0,999,999")
        newer = self.directory / "第二订单.xlsx"
        shutil.copyfile(str(self.harness.sample_order), str(newer))
        second_input = self.harness.put_order(newer)
        future = time.time_ns() + 2_000_000_000
        os.utime(str(second_input), ns=(future, future))
        second_task = self.harness.controller.request_new_order()
        operation = self.harness.controller.algorithm_operation
        self.assertIsNotNone(operation)
        self.assertEqual(operation["task_id"], second_task)
        self.assertEqual(operation["station_id"], 2)
        self.assertEqual(self.harness.algorithm, ["new_order", "new_order"])
        self.harness.publish_result(self.harness.sample_result, second_input)
        self.harness.controller.handle_algorithm_line("order_sort_ok")
        snapshot = self.harness.controller.snapshot()
        self.assertEqual(snapshot["stations"]["1"]["state"], "ALARM")
        self.assertEqual(snapshot["stations"]["2"]["plan"]["task_id"], second_task)
        self.assertEqual(snapshot["jobs"][-1]["status"], "RUNNING")
        self.harness.make_ready(2)
        self.assertEqual(self.harness.vision[-1], "d,2")

    def test_blocked_station_automatically_opens_and_runs_other_station(self) -> None:
        self.harness.plan_order()
        self.harness.make_ready(1)
        self.harness.controller.auto_start_on_blocked = True
        self.harness.controller.handle_vision_line("1,10,20,30,180,0,0,999,999")
        operation = self.harness.controller.algorithm_operation
        self.assertIsNotNone(operation)
        self.assertEqual(operation["station_id"], 2)
        self.assertEqual(self.harness.algorithm, ["new_order", "new_order"])
        second_order, second_result = create_single_box_files(self.directory, "自动第二订单", "B")
        second_input = self.harness.put_order(second_order)
        self.harness.publish_result(second_result, second_input)
        self.harness.controller.handle_algorithm_line("order_sort_ok")
        self.assertEqual(self.harness.controller.snapshot()["stations"]["1"]["state"], "ALARM")
        self.harness.make_ready(2)
        self.assertEqual(self.harness.vision[-1], "d,2")

    def test_both_blocked_stations_wait_in_cycles_and_ready_station_resumes_immediately(self) -> None:
        self.harness.plan_order()
        self.harness.make_ready(1)
        self.harness.controller.handle_vision_line("1,10,20,30,180,0,0,999,999")
        second_order, second_result = create_single_box_files(self.directory, "等待循环订单", "B")
        second_input = self.harness.put_order(second_order)
        self.harness.controller.request_new_order()
        self.harness.publish_result(second_result, second_input)
        self.harness.controller.blocked_retry_seconds = 0.05
        self.harness.controller.handle_algorithm_line("order_sort_ok")
        self.assertTrue(self.harness.controller.snapshot()["blocked_retry_active"])
        time.sleep(0.12)
        self.assertTrue(self.harness.controller.snapshot()["blocked_retry_active"])
        self.harness.make_ready(2)
        snapshot = self.harness.controller.snapshot()
        self.assertFalse(snapshot["blocked_retry_active"])
        self.assertEqual(self.harness.vision[-1], "d,2")

    def test_completion_automatically_requests_newer_order(self) -> None:
        first_order, first_result = create_single_box_files(self.directory, "单箱订单1", "A")
        self.harness.plan_order(first_order, first_result)
        self.harness.make_ready(1)
        self.harness.controller.handle_vision_line("1,10,20,30,180,0,0,100,80")
        self.harness.controller.handle_robot_line("PICKED,1")
        self.harness.controller.handle_robot_line("PLACED,1")
        second_order, _ = create_single_box_files(self.directory, "单箱订单2", "B")
        second_input = self.harness.put_order(second_order)
        future = time.time_ns() + 2_000_000_000
        os.utime(str(second_input), ns=(future, future))
        self.harness.controller.mark_source_cleared(1)
        self.harness.controller.mark_output_cleared(1)
        self.assertEqual(self.harness.algorithm, ["new_order", "new_order"])
        operation = self.harness.controller.algorithm_operation
        self.assertIsNotNone(operation)
        newest_job = self.harness.controller.snapshot()["jobs"][-1]
        self.assertEqual(newest_job["order_path"], "")
        self.assertEqual(newest_job["status"], "PLANNING")

    def test_clear_all_state_keeps_connections_and_removes_tasks(self) -> None:
        self.harness.plan_order()
        self.harness.make_ready(1)
        self.harness.controller.handle_vision_line("1,10,20,30,180,0,0,550,270")
        self.assertTrue(self.harness.controller.snapshot()["jobs"])
        self.harness.controller.clear_all_state()
        snapshot = self.harness.controller.snapshot()
        self.assertEqual(snapshot["jobs"], [])
        self.assertEqual(snapshot["stations"]["1"]["state"], "IDLE")
        self.assertEqual(snapshot["stations"]["2"]["state"], "IDLE")
        self.assertIsNone(snapshot["stations"]["1"]["plan"])
        self.assertIsNone(snapshot["vision_operation"])
        self.assertIsNone(snapshot["algorithm_operation"])
        self.assertEqual(snapshot["connections"], {"vision": True, "robot": True, "algorithm": True})
        restored = MasterController(config(self.harness.input_directory, self.harness.output_directory), self.harness.store, SimulatedAGVAdapter())
        self.assertEqual(restored.snapshot()["jobs"], [])
        self.assertEqual(restored.snapshot()["stations"]["1"]["state"], "IDLE")


if __name__ == "__main__":
    unittest.main()
