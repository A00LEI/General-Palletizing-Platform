from __future__ import annotations

import threading
import time

import pytest

from palletizing_algorithm.client import AlgorithmServiceClient
from palletizing_algorithm.service import (
    AlgorithmTCPServer,
    RequestConflictError,
    ServiceConfig,
    TaskManager,
)


def _plan(quantity: int = 2) -> dict:
    return {
        "pallet": {"length_mm": 600, "width_mm": 500, "max_height_mm": 800},
        "cartons": [
            {"sku": "A", "length_mm": 200, "width_mm": 150, "height_mm": 120, "quantity": quantity}
        ],
        "gripper": {
            "length_mm": 160,
            "width_mm": 120,
            "horizontal_clearance_mm": 5,
            "contact_height_mm": 30,
            "body_height_mm": 40,
        },
        "settings": {"max_search_nodes": 1},
    }


def _wait(manager: TaskManager, task_id: str, timeout: float = 30.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        task = manager.task(task_id)
        if task.state in {"succeeded", "failed", "cancelled"}:
            return task
        time.sleep(0.05)
    raise AssertionError("算法服务任务等待超时")


@pytest.mark.parametrize("strict_mode", [True])
def test_tcp_service_lifecycle_idempotency_and_restart(tmp_path, strict_mode) -> None:
    config = ServiceConfig(
        host="127.0.0.1",
        port=0,
        state_directory="state",
        input_directory="input",
        output_directory="output",
        material_master_path=None,
        max_workers=1,
    )
    manager = TaskManager(config, tmp_path)
    server = AlgorithmTCPServer(("127.0.0.1", 0), manager)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    client = AlgorithmServiceClient("127.0.0.1", server.server_address[1], timeout=10)
    try:
        assert client.ping()["type"] == "pong"
        strict_plan = _plan()
        strict_plan["settings"]["strict_construction_height"] = strict_mode
        accepted = client.submit_plan("request-1", strict_plan)
        task_id = accepted["task"]["task_id"]
        task = _wait(manager, task_id)
        assert task.state == "succeeded", task.error
        response = client.get_result(task_id)
        assert response["result"]["schema_version"] == "1.0"
        assert response["result"]["settings"]["strict_construction_height"] is strict_mode
        assert response["result"]["termination"]["reason"] in {"completed", "node_limit"}
        assert not list((tmp_path / "output").glob("*.tmp"))
        assert client.submit_plan("request-1", strict_plan)["task"]["task_id"] == task_id
        with pytest.raises(RequestConflictError):
            manager.submit(
                {
                    "protocol_version": 3,
                    "type": "submit_plan",
                    "request_id": "request-1",
                    "plan": _plan(quantity=3),
                }
            )
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)
        manager.shutdown()
    restored = TaskManager(config, tmp_path)
    try:
        assert restored.task(task_id).state == "succeeded"
        assert restored.result(task_id)["task_id"] == task_id
        assert restored.result(task_id)["settings"]["strict_construction_height"] is strict_mode
    finally:
        restored.shutdown()


def test_cancelled_task_has_no_result(tmp_path) -> None:
    config = ServiceConfig(
        state_directory="state",
        input_directory="input",
        output_directory="output",
        material_master_path=None,
        max_workers=1,
    )
    manager = TaskManager(config, tmp_path)
    try:
        task = manager.submit(
            {
                "protocol_version": 3,
                "type": "submit_plan",
                "request_id": "cancel-me",
                "plan": _plan(quantity=20),
            }
        )
        cancelled = manager.cancel(task.task_id)
        assert cancelled.state == "cancelled"
        with pytest.raises(ValueError, match="尚无可执行完整结果"):
            manager.result(task.task_id)
    finally:
        manager.shutdown()


def test_reset_order_history_makes_completed_excel_pending_again(tmp_path) -> None:
    input_directory = tmp_path / "input"
    input_directory.mkdir()
    order_path = input_directory / "重复测试订单.xlsx"
    order_path.write_bytes(b"test-order-content")
    config = ServiceConfig(
        state_directory="state",
        input_directory="input",
        output_directory="output",
        material_master_path=None,
        max_workers=0,
    )
    manager = TaskManager(config, tmp_path)
    task = manager.submit(
        {
            "protocol_version": 3,
            "type": "submit_plan",
            "request_id": "completed-order",
            "order_path": str(order_path),
        }
    )
    with manager._lock:
        task.state = "succeeded"
        manager._persist_locked()
    try:
        with pytest.raises(FileNotFoundError, match="没有未处理"):
            manager._select_pending_order()
        response = manager.reset_order_history()
        assert response == {"reset_task_count": 1, "reset_order_count": 1}
        assert manager._select_pending_order() == order_path.resolve()
        assert manager.reset_order_history() == {
            "reset_task_count": 0,
            "reset_order_count": 0,
        }
    finally:
        manager.shutdown()

    restored = TaskManager(config, tmp_path)
    try:
        assert restored._select_pending_order() == order_path.resolve()
    finally:
        restored.shutdown()


def test_service_worker_can_start_algorithm_subprocesses(tmp_path) -> None:
    """Windows服务任务进程必须能继续创建算法粗粒度工作进程。"""
    config = ServiceConfig(
        state_directory="state",
        input_directory="input",
        output_directory="output",
        material_master_path=None,
        max_workers=1,
    )
    manager = TaskManager(config, tmp_path)
    try:
        payload = _plan(quantity=30)
        payload["settings"]["worker_count"] = 2
        task = manager.submit(
            {
                "protocol_version": 3,
                "type": "submit_plan",
                "request_id": "nested-workers",
                "plan": payload,
            }
        )
        completed = _wait(manager, task.task_id, timeout=60.0)
        assert completed.state == "succeeded", completed.error
        result = manager.result(task.task_id)
        assert result["settings"]["worker_count"] == 2
        assert result["metrics"]["box_count"] == 30
    finally:
        manager.shutdown()
