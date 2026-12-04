from __future__ import annotations

import json
from pathlib import Path

from pallet_host.agv import SimulatedAGVAdapter
from pallet_host.async_controller import AsyncMasterController
from pallet_host.persistence import JsonStateStore


def _config(tmp_path: Path) -> dict:
    (tmp_path / "input").mkdir()
    (tmp_path / "output").mkdir()
    return {
        "dimension_tolerance": {"absolute_mm": 10, "relative": 0.02},
        "recognition_retry_limit": 3,
        "recognition_retry_delay_seconds": 0.01,
        "auto_start_on_blocked": False,
        "station_blocked_retry_seconds": 999,
        "algorithm_poll_seconds": 999,
        "timeouts": {"vision_seconds": 999, "robot_seconds": 999},
        "order_exchange": {
            "input_directory": str(tmp_path / "input"),
            "output_directory": str(tmp_path / "output"),
        },
    }


def _result(path: Path) -> None:
    path.write_text(
        json.dumps(
            {
                "schema_version": "1.0",
                "settings": {"strict_construction_height": True, "construction_height_rule": "top_ge_max_bottom_v2"},
                "orders": [{"order_id": "A", "length": 100, "width": 80, "height": 60, "quantity": 1}],
                "fulfillment": None,
                "pallets": [
                    {
                        "pallet_id": 1,
                        "placements": [
                            {
                                "sequence": 1,
                                "order_id": "A",
                                "origin": [0, 0, 0], "size": [100, 80, 60],
                                "transition_pose": [50, -20, 132, 0, 0, 0],
                                "placement_pose": [50, 40, 60, 0, 0, 0],
                            }
                        ],
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )


def _multi_result(path: Path, same_sku: bool = False) -> None:
    second = "A" if same_sku else "B"
    orders = [
        {"order_id": "A", "length": 100, "width": 80, "height": 60, "quantity": 2 if same_sku else 1}
    ]
    if not same_sku:
        orders.append({"order_id": "B", "length": 120, "width": 90, "height": 70, "quantity": 1})
    path.write_text(
        json.dumps(
            {
                "schema_version": "1.0",
                "settings": {"strict_construction_height": True, "construction_height_rule": "top_ge_max_bottom_v2"},
                "orders": orders,
                "fulfillment": None,
                "pallets": [
                    {
                        "pallet_id": 1,
                        "placements": [{
                            "sequence": 1,
                            "order_id": "A",
                            "origin": [0, 0, 0], "size": [100, 80, 60],
                            "transition_pose": [50, 40, 132, 0, 0, 0],
                            "placement_pose": [50, 40, 60, 0, 0, 0],
                        }],
                    },
                    {
                        "pallet_id": 2,
                        "placements": [{
                            "sequence": 1,
                            "order_id": second,
                            "origin": [10, 5, 0] if same_sku else [0, 0, 0],
                            "size": [100, 80, 60] if same_sku else [120, 90, 70],
                            "transition_pose": [60, 45, 144 if same_sku else 154, 0, 0, 0],
                            "placement_pose": [60, 45, 60 if same_sku else 70, 0, 0, 0],
                        }],
                    },
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )


def _submit_and_finish(controller: AsyncMasterController, sent: dict, result_path: Path) -> str:
    controller.set_connection("algorithm", True)
    local_id = controller.request_new_order()
    controller.handle_algorithm_line(
        json.dumps({
            "protocol_version": 3,
            "type": "task_accepted",
            "task": {"task_id": "remote-multi", "request_id": local_id, "state": "running"},
        })
    )
    controller.handle_algorithm_line(
        json.dumps({
            "protocol_version": 3,
            "type": "task_result",
            "task": {
                "task_id": "remote-multi",
                "request_id": local_id,
                "state": "succeeded",
                "result_path": str(result_path),
                "order_path": None,
            },
            "result": {},
        })
    )
    return local_id


def test_host_can_reset_algorithm_order_processing_state(tmp_path: Path) -> None:
    sent = {"vision": [], "robot": [], "algorithm": []}
    controller = AsyncMasterController(
        _config(tmp_path), JsonStateStore(tmp_path / "state.json"), SimulatedAGVAdapter()
    )
    controller.set_senders(
        lambda line: not sent["vision"].append(line),
        lambda line: not sent["robot"].append(line),
        lambda line: not sent["algorithm"].append(line),
    )
    controller.set_connection("algorithm", True)
    try:
        controller.reset_order_processing_state()
        assert json.loads(sent["algorithm"][-1]) == {
            "protocol_version": 3,
            "type": "reset_order_history",
        }
        controller.handle_algorithm_line(
            json.dumps(
                {
                    "protocol_version": 3,
                    "type": "order_history_reset",
                    "reset_task_count": 2,
                    "reset_order_count": 1,
                }
            )
        )
        assert controller._order_history_reset_pending is False
    finally:
        controller.shutdown()


def test_async_whole_order_to_23_field_robot_task(tmp_path: Path) -> None:
    sent = {"vision": [], "robot": [], "algorithm": []}
    controller = AsyncMasterController(
        _config(tmp_path), JsonStateStore(tmp_path / "state.json"), SimulatedAGVAdapter()
    )
    controller.set_senders(
        lambda line: not sent["vision"].append(line),
        lambda line: not sent["robot"].append(line),
        lambda line: not sent["algorithm"].append(line),
    )
    controller.set_connection("vision", True)
    controller.set_connection("robot", True)
    controller.set_connection("algorithm", True)
    try:
        local_id = controller.request_new_order()
        planning_snapshot = controller.snapshot()
        assert planning_snapshot["stations"]["1"]["state"] == "WAIT_PLAN"
        assert planning_snapshot["stations"]["2"]["state"] == "WAIT_PLAN"
        submit = json.loads(sent["algorithm"][-1])
        assert submit["type"] == "submit_plan"
        assert submit["request_id"] == local_id
        controller.handle_algorithm_line(
            json.dumps(
                {
                    "protocol_version": 3,
                    "type": "task_accepted",
                    "task": {
                        "task_id": "remote-1",
                        "request_id": local_id,
                        "state": "running",
                        "progress_current": 0,
                        "progress_total": 1,
                        "order_path": None,
                    },
                }
            )
        )
        result_path = tmp_path / "output" / "result.json"
        _result(result_path)
        controller.handle_algorithm_line(
            json.dumps(
                {
                    "protocol_version": 3,
                    "type": "task_result",
                    "task": {
                        "task_id": "remote-1",
                        "request_id": local_id,
                        "state": "succeeded",
                        "progress_current": 1,
                        "progress_total": 1,
                        "result_path": str(result_path),
                        "order_path": None,
                    },
                    "result": {},
                }
            )
        )
        assert controller.snapshot()["stations"]["1"]["state"] == "WAIT_RESOURCES"
        controller.mark_source_ready(1)
        controller.mark_output_ready(1)
        controller.handle_vision_line("1,10,20,30,0,0,0,100,80")
        fields = sent["robot"][-1].split(",")
        assert len(fields) == 24
        assert [float(value) for value in fields[1:4]] == [100, 80, 60]
        assert [float(value) for value in fields[5:11]] == [10, 20, 30, 0, 0, 0]
        assert [float(value) for value in fields[11:17]] == [50, -20, 132, 0, 0, 0]
        assert [float(value) for value in fields[17:23]] == [50, 40, 60, 0, 0, 0]
    finally:
        controller.shutdown()


def test_complete_result_splits_across_two_stations_with_sku_lease(tmp_path: Path) -> None:
    sent = {"vision": [], "robot": [], "algorithm": []}
    controller = AsyncMasterController(
        _config(tmp_path), JsonStateStore(tmp_path / "state.json"), SimulatedAGVAdapter()
    )
    controller.set_senders(
        lambda line: not sent["vision"].append(line),
        lambda line: not sent["robot"].append(line),
        lambda line: not sent["algorithm"].append(line),
    )
    try:
        result_path = tmp_path / "output" / "multi.json"
        _multi_result(result_path)
        _submit_and_finish(controller, sent, result_path)
        snapshot = controller.snapshot()
        assert snapshot["stations"]["1"]["state"] == "WAIT_RESOURCES"
        assert snapshot["stations"]["2"]["state"] == "WAIT_RESOURCES"
        assert snapshot["stations"]["1"]["current_chunk_id"].endswith("pallet:1")
        assert snapshot["stations"]["2"]["current_chunk_id"].endswith("pallet:2")
        assert snapshot["v3_pallet_queue"] == []
    finally:
        controller.shutdown()

    second_root = tmp_path / "same"
    second_root.mkdir()
    second = AsyncMasterController(
        _config(second_root), JsonStateStore(second_root / "state.json"), SimulatedAGVAdapter()
    )
    second_sent = {"vision": [], "robot": [], "algorithm": []}
    second.set_senders(
        lambda line: not second_sent["vision"].append(line),
        lambda line: not second_sent["robot"].append(line),
        lambda line: not second_sent["algorithm"].append(line),
    )
    try:
        same_path = second_root / "output" / "same.json"
        _multi_result(same_path, same_sku=True)
        _submit_and_finish(second, second_sent, same_path)
        snapshot = second.snapshot()
        assert snapshot["stations"]["1"]["state"] == "WAIT_RESOURCES"
        assert snapshot["stations"]["2"]["state"] == "WAIT_RESOURCES"
        assert snapshot["v3_pallet_queue"] == []
        run = snapshot["v3_plan_runs"][next(iter(snapshot["v3_plan_runs"]))]
        assert run["serial_execution"] is False
        assert run["serial_skus"] == []
        assert run["shared_skus"] == ["A"]
    finally:
        second.shutdown()


def test_host_publishes_lightweight_viewer_status(tmp_path: Path) -> None:
    sent = {"vision": [], "robot": [], "algorithm": []}
    viewer_status = tmp_path / "viewer_status.json"
    controller = AsyncMasterController(
        _config(tmp_path),
        JsonStateStore(tmp_path / "state.json"),
        SimulatedAGVAdapter(),
        viewer_status_path=viewer_status,
    )
    controller.set_senders(
        lambda line: not sent["vision"].append(line),
        lambda line: not sent["robot"].append(line),
        lambda line: not sent["algorithm"].append(line),
    )
    try:
        initial = json.loads(viewer_status.read_text(encoding="utf-8"))
        assert initial["schema_version"] == "1.0"
        assert initial["host_online"] is True
        assert set(initial["stations"]) == {"1", "2"}

        result_path = tmp_path / "output" / "multi.json"
        _multi_result(result_path)
        task_id = _submit_and_finish(controller, sent, result_path)
        published = json.loads(viewer_status.read_text(encoding="utf-8"))
        assert published["active_station_id"] is None
        assert published["planning"] is None
        assert published["stations"]["1"] == {
            "station_id": 1,
            "state": "WAIT_RESOURCES",
            "task_id": task_id,
            "order_name": "multi.json",
            "result_path": str(result_path),
            "pallet_no": 1,
            "placed_count": 0,
            "active_index": 0,
            "total_boxes": 1,
            "alarm": None,
        }
        assert published["stations"]["2"]["pallet_no"] == 2
        assert published["stations"]["2"]["active_index"] == 0
    finally:
        controller.shutdown()
    stopped = json.loads(viewer_status.read_text(encoding="utf-8"))
    assert stopped["host_online"] is False


def test_next_order_uses_only_idle_station_without_switching_preference(tmp_path: Path) -> None:
    sent = {"vision": [], "robot": [], "algorithm": []}
    controller = AsyncMasterController(
        _config(tmp_path), JsonStateStore(tmp_path / "state.json"), SimulatedAGVAdapter()
    )
    controller.set_senders(
        lambda line: not sent["vision"].append(line),
        lambda line: not sent["robot"].append(line),
        lambda line: not sent["algorithm"].append(line),
    )
    try:
        result_path = tmp_path / "output" / "first.json"
        _result(result_path)
        _submit_and_finish(controller, sent, result_path)
        snapshot = controller.snapshot()
        assert snapshot["preferred_station_id"] == 1
        assert snapshot["stations"]["1"]["state"] == "WAIT_RESOURCES"
        assert snapshot["stations"]["2"]["state"] == "IDLE"

        controller.set_connection("vision", True)
        controller.set_connection("robot", True)
        controller.mark_source_ready(1)
        controller.mark_output_ready(1)
        assert controller.snapshot()["stations"]["1"]["state"] == "WAIT_VISION"

        controller.request_new_order()
        snapshot = controller.snapshot()
        assert snapshot["stations"]["1"]["state"] == "WAIT_VISION"
        assert snapshot["stations"]["2"]["state"] == "WAIT_PLAN"
        assert controller.algorithm_operation is not None
        assert controller.algorithm_operation["station_id"] == 2
        assert controller.algorithm_operation["reserved_station_ids"] == [2]
    finally:
        controller.shutdown()
