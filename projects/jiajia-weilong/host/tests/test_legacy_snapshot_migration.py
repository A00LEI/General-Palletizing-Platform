from __future__ import annotations

from pathlib import Path

from pallet_host.agv import SimulatedAGVAdapter
from pallet_host.async_controller import AsyncMasterController
from pallet_host.models import BoxSpec, OrderPlan, Placement, StationContext, StationState, TaskJob
from pallet_host.persistence import JsonStateStore


def test_v2_snapshot_keeps_completed_records_and_gates_unfinished_plan(tmp_path: Path) -> None:
    plan = OrderPlan(
        task_id="active-request",
        order_path=str(tmp_path / "order.xlsx"),
        result_path=str(tmp_path / "result.xlsx"),
        order_sha256="order-hash",
        result_sha256="result-hash",
        specs={"A": BoxSpec("A", 100, 80, 60, 1)},
        placements=[Placement(1, 1, "A", (50, 40, 60, 0, 0, 0), "active:1")],
        delivery_sequence=["A"],
        total_pallets=1,
    )
    station1 = StationContext(1, state=StationState.WAIT_RESOURCES, plan=plan)
    station1.order_run_id = "active-run"
    station1.current_chunk_id = "active-run:pallet:1"
    station2 = StationContext(2)
    store = JsonStateStore(tmp_path / "state.json")
    store.save(
        {
            "version": 2,
            "jobs": [
                TaskJob("done-request", "done.xlsx", status="RUNNING", station_id=2).to_dict(),
                TaskJob("active-request", "order.xlsx", status="RUNNING", station_id=1).to_dict(),
            ],
            "stations": {"1": station1.to_dict(), "2": station2.to_dict()},
            "preferred_station_id": 1,
            "algorithm_operation": {"kind": "STREAM_ORDER"},
            "stream_scheduler": {
                "runs": [
                    {"run_id": "done-run", "request_id": "done-request", "status": "COMPLETED", "chunks": []},
                    {"run_id": "active-run", "request_id": "active-request", "status": "EXECUTING", "chunks": [{}]},
                ],
                "stations": {"1": station1.to_dict(), "2": station2.to_dict()},
                "chunk_status": {"active-run:pallet:1": "ASSIGNED", "queued:pallet:2": "READY"},
            },
        }
    )
    config = {
        "auto_start_on_blocked": False,
        "station_blocked_retry_seconds": 999,
        "algorithm_poll_seconds": 999,
        "order_exchange": {"input_directory": str(tmp_path), "output_directory": str(tmp_path)},
    }
    controller = AsyncMasterController(config, store, SimulatedAGVAdapter())
    try:
        snapshot = controller.snapshot()
        jobs = {item["task_id"]: item for item in snapshot["jobs"]}
        assert jobs["done-request"]["status"] == "DONE"
        assert jobs["active-request"]["status"] == "RECOVERY_REQUIRED"
        assert snapshot["stations"]["1"]["state"] == "RECOVERY_REQUIRED"
        assert snapshot["stations"]["1"]["alarm"]["code"] == "LEGACY_PLAN_RECOVERY"
        assert snapshot["algorithm_operation"] is None
        assert snapshot["legacy_migration_audit"]["source_version"] == 2
        assert snapshot["legacy_migration_audit"]["queued_chunks_discarded"] == 1
        migrated = store.load()
        assert migrated["version"] == 1
        assert "stream_scheduler" not in migrated
    finally:
        controller.shutdown()
