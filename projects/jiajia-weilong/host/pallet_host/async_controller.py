from __future__ import annotations

import json
import threading
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

from .controller import ControllerError, MasterController
from .excel_io import (PlanValidationError, load_order_plan_json, validate_strict_result_payload,
                       validate_restored_strict_plan)
from .models import BoxSpec, OrderPlan, StationContext, StationState, TaskJob
from .persistence import JsonStateStore, StateStoreError


class AsyncMasterController(MasterController):
    """双工位控制器的V3整单异步算法客户端。"""

    PROTOCOL_VERSION = 3

    def __init__(
        self,
        *args: Any,
        viewer_status_path: Optional[Path] = None,
        **kwargs: Any,
    ) -> None:
        self._algorithm_poll_timer: Optional[threading.Timer] = None
        self._pending_pallet_plans: List[OrderPlan] = []
        self._plan_runs: Dict[str, Dict[str, Any]] = {}
        self._strict_restore_errors: Dict[str, str] = {}
        self._order_history_reset_pending = False
        super().__init__(*args, **kwargs)
        status_path = viewer_status_path or self.store.path.with_name(
            "viewer_status.json"
        )
        self._viewer_status_store = JsonStateStore(Path(status_path).resolve())
        self.algorithm_poll_seconds = max(
            0.1, float(self.config.get("algorithm_poll_seconds", 0.5))
        )
        with self.lock:
            self._publish_viewer_status_locked(host_online=True)

    def shutdown(self) -> None:
        with self.lock:
            self._cancel_algorithm_poll_locked()
            self._publish_viewer_status_locked(host_online=False)
        super().shutdown()

    def clear_all_state(self) -> None:
        """先尽力取消远端规划，再清除本地任务和恢复快照。"""

        with self.lock:
            operation = self.algorithm_operation
            remote_id = operation.get("service_task_id") if operation else None
            if remote_id and self.connections["algorithm"]:
                try:
                    self._send_algorithm_locked("cancel_task", task_id=str(remote_id))
                except ControllerError as exc:
                    self._log("清空前取消远端规划失败，将继续清理本地状态：{}".format(exc), "WARNING")
            self._cancel_algorithm_poll_locked()
            self._pending_pallet_plans = []
            self._plan_runs = {}
            self._strict_restore_errors = {}
            self._order_history_reset_pending = False
        super().clear_all_state()

    def reset_order_processing_state(self) -> None:
        """请求算法服务将目录中已完成的Excel重新标记为待处理。"""

        with self.lock:
            if not self.connections["algorithm"]:
                raise ControllerError("码垛算法服务尚未连接。")
            if self.algorithm_operation is not None:
                raise ControllerError("当前有整单正在排队或计算，请结束后再重置订单处理状态。")
            if self._order_history_reset_pending:
                raise ControllerError("订单处理状态重置请求正在等待算法服务确认。")
            message = {
                "protocol_version": self.PROTOCOL_VERSION,
                "type": "reset_order_history",
            }
            self._order_history_reset_pending = True
            if not self.algorithm_sender(
                json.dumps(message, ensure_ascii=False, separators=(",", ":"))
            ):
                self._order_history_reset_pending = False
                raise ControllerError("订单处理状态重置请求发送失败。")
            self._log("已请求算法服务重置订单处理状态。")

    def cancel_current_plan(self) -> None:
        with self.lock:
            operation = self.algorithm_operation
            if operation is None:
                raise ControllerError("当前没有可取消的整单规划任务。")
            task_id = operation.get("service_task_id")
            if not task_id:
                raise ControllerError("算法服务尚未返回任务号，暂时无法取消。")
            self._send_algorithm_locked("cancel_task", task_id=str(task_id))

    def set_connection(self, name: str, connected: bool, detail: str = "") -> None:
        super().set_connection(name, connected, detail)
        if name == "algorithm" and connected:
            with self.lock:
                operation = self.algorithm_operation
                if operation is not None:
                    remote_id = operation.get("service_task_id")
                    if remote_id:
                        self._send_algorithm_locked("get_task", task_id=str(remote_id))
                    else:
                        self._resubmit_locked(operation)

    def handle_algorithm_line(self, line: str) -> None:
        with self.lock:
            self._log("码垛算法 -> {}".format(line), "DEBUG")
            try:
                message = json.loads(line)
                if int(message.get("protocol_version", -1)) != self.PROTOCOL_VERSION:
                    raise ControllerError("算法线协议版本不是3。")
                self._handle_service_message_locked(message)
            except (json.JSONDecodeError, ControllerError, PlanValidationError, OSError, ValueError) as exc:
                self._fail_plan_locked(str(exc))
            self._pump_locked()
            self._save_and_emit_locked()

    def _handle_service_message_locked(self, message: Dict[str, Any]) -> None:
        message_type = str(message.get("type", ""))
        if message_type == "order_history_reset":
            if not self._order_history_reset_pending:
                raise ControllerError("收到未请求的订单处理状态重置回执。")
            self._order_history_reset_pending = False
            self._log(
                "订单处理状态已重置：{}个订单可重新计算（历史任务和结果文件未删除）。".format(
                    int(message.get("reset_order_count", 0))
                )
            )
            return
        operation = self.algorithm_operation
        if operation is None:
            if message_type == "error" and self._order_history_reset_pending:
                self._order_history_reset_pending = False
                error = message.get("error", {})
                raise ControllerError(
                    "重置订单处理状态失败：{}".format(
                        error.get("message", "算法服务返回未知错误")
                    )
                )
            raise ControllerError("收到算法消息时没有未完成的整单规划请求。")
        if message_type == "error":
            error = message.get("error", {})
            raise ControllerError(str(error.get("message", "算法服务返回未知错误")))
        task = message.get("task")
        if not isinstance(task, dict):
            raise ControllerError("算法服务消息缺少task对象。")
        remote_id = str(task.get("task_id", ""))
        if not remote_id:
            raise ControllerError("算法服务消息缺少任务号。")
        known_id = operation.get("service_task_id")
        if known_id and str(known_id) != remote_id:
            raise ControllerError("算法服务任务号与当前请求不一致。")
        operation["service_task_id"] = remote_id
        job = self._job(str(operation["task_id"]))
        order_path = task.get("order_path")
        if order_path:
            path = Path(str(order_path))
            job.order_path = str(path)
            operation["order_path"] = str(path)
            if path.is_file():
                job.order_mtime_ns = path.stat().st_mtime_ns
        state = str(task.get("state", ""))
        job.status = "WAIT_PLAN" if state in {"queued", "running"} else state.upper()
        if message_type == "task_result":
            if state != "succeeded":
                raise ControllerError("算法服务在非成功状态返回了结果。")
            self._accept_result_locked(task)
        elif state == "succeeded":
            self._send_algorithm_locked("get_result", task_id=remote_id)
        elif state in {"queued", "running"}:
            self._arm_algorithm_poll_locked(remote_id)
        elif state == "failed":
            error = task.get("error") or {}
            if error.get("code") == "interrupted":
                self._resubmit_locked(operation)
            else:
                raise ControllerError(str(error.get("message", "算法任务失败")))
        elif state == "cancelled":
            raise ControllerError("算法任务已取消，临时方案未进入生产。")
        else:
            raise ControllerError("未知算法任务状态：{}".format(state))

    def _accept_result_locked(self, task: Dict[str, Any]) -> None:
        operation = self.algorithm_operation
        if operation is None:
            raise ControllerError("当前没有等待结果的任务。")
        result_path = str(task.get("result_path", ""))
        if not result_path:
            raise ControllerError("算法成功任务缺少持久化结果路径。")
        local_task_id = str(operation["task_id"])
        job = self._job(local_task_id)
        reserved_station_ids = [
            int(value)
            for value in operation.get(
                "reserved_station_ids",
                [operation["station_id"]],
            )
        ]
        reserved_stations = [self._station(station_id) for station_id in reserved_station_ids]
        if any(
            station.plan is not None or station.state != StationState.WAIT_PLAN
            for station in reserved_stations
        ):
            raise ControllerError("码垛计算完成时预留工位不再处于WAIT_PLAN。")
        payload = json.loads(Path(result_path).read_text(encoding="utf-8"))
        # Admit before requesting any warehouse/AGV or station action.
        validate_strict_result_payload(payload)
        direct_count = 0
        for line in (payload.get("fulfillment") or {}).get("lines", []):
            full_pallet_count = int(line.get("full_pallet_count", 0))
            if full_pallet_count <= 0:
                continue
            spec_code = str(line["order"]["order_id"])
            quantity = int(line["full_pallet_quantity"])
            for pallet_index in range(1, full_pallet_count + 1):
                direct_id = "{}:full:{}:{}".format(local_task_id, spec_code, pallet_index)
                self.agv.request_full_pallet(
                    direct_id,
                    spec_code,
                    quantity,
                    run_id=local_task_id,
                )
                direct_count += 1
        if not payload.get("pallets"):
            self._cancel_algorithm_poll_locked()
            self.algorithm_operation = None
            self.auto_new_order_pending = True
            for station in reserved_stations:
                station.state = StationState.IDLE
            job.status = "COMPLETED"
            job.result_path = result_path
            job.station_id = None
            self._log("订单{}仅含{}个仓库满垛，已全部直发。".format(local_task_id, direct_count))
            return
        plan = load_order_plan_json(result_path, local_task_id, job.order_path)
        self._cancel_algorithm_poll_locked()
        self.algorithm_operation = None
        self.auto_new_order_pending = False
        for station in reserved_stations:
            station.state = StationState.IDLE
        split_plans = self._split_pallet_plans(plan)
        self._pending_pallet_plans.extend(split_plans)
        pallet_occurrences = Counter(
            code for pallet_plan in split_plans for code in pallet_plan.specs
        )
        shared_skus = sorted(
            code for code, count in pallet_occurrences.items() if count > 1
        )
        self._plan_runs[local_task_id] = {
            "total_pallets": plan.total_pallets,
            "completed_pallets": [],
            "result_path": plan.result_path,
            "order_path": plan.order_path,
            # 同一订单的多垛由两个工位共同分担；同SKU跨垛同时执行仍
            # 属于同一个连续送料批次。跨订单同SKU继续保持互斥。
            "serial_execution": False,
            "serial_skus": [],
            "shared_skus": shared_skus,
        }
        job.status = "RUNNING"
        job.result_path = plan.result_path
        job.station_id = None
        self._assign_queued_pallets_locked()
        self._log(
            "订单{}整单规划完成，{}垛、{}箱已进入双工位队列；仓库直发{}垛。".format(
                local_task_id, plan.total_pallets, plan.total_boxes, direct_count
            )
        )

    def _start_new_order_locked(self, manual: bool) -> Optional[str]:
        if self._pending_pallet_plans:
            if manual:
                raise ControllerError("当前整单仍有待分配垛位，不能提交下一订单。")
            return None
        if self.algorithm_operation is not None:
            if manual:
                raise ControllerError("已有一笔整单规划正在排队或计算。")
            return None
        idle = [
            station
            for station in self.stations.values()
            if station.state == StationState.IDLE and station.plan is None
        ]
        if not idle:
            if manual:
                raise ControllerError("两个工位都已有订单，不能开始第三个订单。")
            return None
        if not self.connections["algorithm"]:
            if manual:
                raise ControllerError("码垛算法服务尚未连接。")
            return None
        preferred = [item for item in idle if item.station_id == self.preferred_station_id]
        station = preferred[0] if preferred else min(idle, key=lambda item: item.station_id)
        local_task_id = self._new_task_id()
        operation: Dict[str, Any] = {
            "kind": "ASYNC_PLAN_V3",
            "task_id": local_task_id,
            "request_id": local_task_id,
            "station_id": station.station_id,
            "reserved_station_ids": [item.station_id for item in idle],
            "manual": manual,
        }
        if not self._send_submit_locked(operation):
            if manual:
                raise ControllerError("整单规划请求发送失败。")
            return None
        for reserved in idle:
            reserved.state = StationState.WAIT_PLAN
        self.jobs.append(
            TaskJob(
                task_id=local_task_id,
                order_path="",
                order_mtime_ns=0,
                status="WAIT_PLAN",
                station_id=station.station_id,
            )
        )
        self.algorithm_operation = operation
        self.auto_new_order_pending = False
        self._log(
            "已提前提交整单规划{}，预留工位{}进入WAIT_PLAN；首垛优先工位{}。".format(
                local_task_id,
                "/".join(str(item.station_id) for item in idle),
                station.station_id,
            )
        )
        return local_task_id

    def _send_submit_locked(self, operation: Dict[str, Any]) -> bool:
        message: Dict[str, Any] = {
            "protocol_version": self.PROTOCOL_VERSION,
            "type": "submit_plan",
            "request_id": operation["request_id"],
        }
        if operation.get("order_path"):
            message["order_path"] = operation["order_path"]
        return self.algorithm_sender(json.dumps(message, ensure_ascii=False, separators=(",", ":")))

    def _resubmit_locked(self, operation: Dict[str, Any]) -> None:
        if not self.connections["algorithm"]:
            return
        if not self._send_submit_locked(operation):
            raise ControllerError("算法服务中断任务重新提交失败。")

    def _send_algorithm_locked(self, message_type: str, *, task_id: str) -> None:
        message = {
            "protocol_version": self.PROTOCOL_VERSION,
            "type": message_type,
            "task_id": task_id,
        }
        if not self.algorithm_sender(json.dumps(message, ensure_ascii=False, separators=(",", ":"))):
            raise ControllerError("算法服务请求{}发送失败。".format(message_type))

    def _arm_algorithm_poll_locked(self, task_id: str) -> None:
        self._cancel_algorithm_poll_locked()
        timer = threading.Timer(self.algorithm_poll_seconds, self._poll_algorithm, args=(task_id,))
        timer.daemon = True
        self._algorithm_poll_timer = timer
        timer.start()

    def _cancel_algorithm_poll_locked(self) -> None:
        if self._algorithm_poll_timer is not None:
            self._algorithm_poll_timer.cancel()
        self._algorithm_poll_timer = None

    def _poll_algorithm(self, task_id: str) -> None:
        with self.lock:
            self._algorithm_poll_timer = None
            operation = self.algorithm_operation
            if operation is None or str(operation.get("service_task_id")) != task_id:
                return
            if not self.connections["algorithm"]:
                return
            try:
                self._send_algorithm_locked("get_task", task_id=task_id)
            except ControllerError as exc:
                self._log(str(exc), "WARNING")

    def _handle_algorithm_disconnect_locked(self) -> None:
        self._cancel_algorithm_poll_locked()
        if self.algorithm_operation is not None:
            self._log("算法服务连接中断；保留request_id，重连后继续查询或重提。", "WARNING")

    def _fail_plan_locked(self, reason: str) -> None:
        operation = self.algorithm_operation
        self._cancel_algorithm_poll_locked()
        self.algorithm_operation = None
        self.auto_new_order_pending = False
        if operation is None:
            self._log("码垛算法协议错误：{}".format(reason), "ERROR")
            return
        for station_id in operation.get(
            "reserved_station_ids",
            [operation["station_id"]],
        ):
            station = self._station(int(station_id))
            if station.plan is None and station.state == StationState.WAIT_PLAN:
                station.state = StationState.IDLE
        job = self._job(str(operation["task_id"]))
        job.status = "FAILED"
        job.error = reason
        job.station_id = None
        self._log("订单{}规划失败：{}".format(job.task_id, reason), "ERROR")

    def _split_pallet_plans(self, plan: OrderPlan) -> List[OrderPlan]:
        """把已经完整校验的整单结果拆成不可变的逐垛执行计划。"""

        plans: List[OrderPlan] = []
        pallet_numbers = sorted({item.pallet_no for item in plan.placements})
        for pallet_no in pallet_numbers:
            placements = [item for item in plan.placements if item.pallet_no == pallet_no]
            counts = Counter(item.spec_code for item in placements)
            specs: Dict[str, BoxSpec] = {}
            for code, quantity in counts.items():
                source = plan.specs[code]
                specs[code] = BoxSpec(
                    code=source.code,
                    length=source.length,
                    width=source.width,
                    height=source.height,
                    quantity=quantity,
                    weight_kg=source.weight_kg,
                )
            plans.append(
                OrderPlan(
                    task_id=plan.task_id,
                    order_path=plan.order_path,
                    result_path=plan.result_path,
                    order_sha256=plan.order_sha256,
                    result_sha256=plan.result_sha256,
                    specs=specs,
                    placements=placements,
                    delivery_sequence=[
                        code for code in plan.delivery_sequence if code in specs
                    ],
                    total_pallets=1,
                    execution_metadata=dict(plan.execution_metadata),
                )
            )
        return plans

    def _assign_queued_pallets_locked(self) -> None:
        """按垛号稳定分配空闲工位，并保持跨工位SKU全局互斥。"""

        if not self._pending_pallet_plans:
            return
        active_sku_owners: Dict[str, Set[str]] = {}
        for active in self.stations.values():
            if active.plan is not None:
                for code in active.plan.specs:
                    active_sku_owners.setdefault(code, set()).add(active.plan.task_id)
        idle = [
            item
            for item in self.stations.values()
            if item.plan is None and item.state in {StationState.IDLE, StationState.WAIT_PLAN}
        ]
        idle.sort(
            key=lambda item: (
                0 if item.station_id == self.preferred_station_id else 1,
                item.station_id,
            )
        )
        while idle:
            candidate_index = next(
                (
                    index
                    for index, candidate in enumerate(self._pending_pallet_plans)
                    if candidate.task_id not in self._strict_restore_errors and all(
                        not active_sku_owners.get(code)
                        or active_sku_owners[code] == {candidate.task_id}
                        for code in candidate.specs
                    )
                ),
                None,
            )
            if candidate_index is None:
                break
            plan = self._pending_pallet_plans.pop(candidate_index)
            target = idle.pop(0)
            pallet_no = plan.placements[0].pallet_no
            target.plan = plan
            target.cursor = 0
            target.spec_placed = {code: 0 for code in plan.specs}
            target.pallet_placed = {str(pallet_no): 0}
            target.order_run_id = plan.task_id
            target.current_chunk_id = "{}:pallet:{}".format(plan.task_id, pallet_no)
            target.state = StationState.WAIT_RESOURCES
            for code in plan.specs:
                active_sku_owners.setdefault(code, set()).add(plan.task_id)
            self._log(
                "订单{}第{}垛分配至工位{}（{}箱）。".format(
                    plan.task_id, pallet_no, target.station_id, plan.total_boxes
                )
            )
            self._sync_resources_locked(target)

    def _begin_clear_station_locked(self, station: StationContext) -> None:
        task_id = station.task_id
        super()._begin_clear_station_locked(station)
        if task_id in self._plan_runs:
            self._job(str(task_id)).status = "CLEARING_PALLET"

    def _finalize_station_locked(self, station: StationContext) -> None:
        task_id = station.task_id
        if task_id is None or task_id not in self._plan_runs:
            super()._finalize_station_locked(station)
            return
        pallet_no = station.plan.placements[0].pallet_no if station.plan else 0
        run = self._plan_runs[task_id]
        completed = run.setdefault("completed_pallets", [])
        if pallet_no not in completed:
            completed.append(pallet_no)
            completed.sort()
        station_id = station.station_id
        self.stations[station_id] = StationContext(station_id)
        if self.active_station_id == station_id:
            self.active_station_id = None
        self._log("订单{}第{}垛已完成并清场。".format(task_id, pallet_no))
        self._assign_queued_pallets_locked()
        active_for_run = any(
            item.plan is not None and item.plan.task_id == task_id
            for item in self.stations.values()
        )
        queued_for_run = any(item.task_id == task_id for item in self._pending_pallet_plans)
        job = self._job(task_id)
        if not active_for_run and not queued_for_run and len(completed) >= int(run["total_pallets"]):
            job.status = "DONE"
            job.station_id = None
            self._plan_runs.pop(task_id, None)
            self.auto_new_order_pending = True
            self._log("订单{}全部{}垛执行完成。".format(task_id, len(completed)))
        else:
            job.status = "RUNNING"
            job.station_id = None
            self.auto_new_order_pending = False

    def _snapshot_locked(self, include_transient: bool = False) -> Dict[str, Any]:
        payload = super()._snapshot_locked(include_transient=include_transient)
        payload["v3_pallet_queue"] = [item.to_dict() for item in self._pending_pallet_plans]
        payload["v3_plan_runs"] = self._plan_runs
        return payload

    def _save_and_emit_locked(self) -> None:
        super()._save_and_emit_locked()
        self._publish_viewer_status_locked(host_online=True)

    def _viewer_status_payload_locked(self, *, host_online: bool) -> Dict[str, Any]:
        """生成供Viewer读取的稳定轻量状态，不公开Host恢复快照内部结构。"""

        operation = self.algorithm_operation or {}
        reserved = {
            int(value)
            for value in operation.get(
                "reserved_station_ids",
                [operation["station_id"]] if operation.get("station_id") else [],
            )
        }
        stations: Dict[str, Dict[str, Any]] = {}
        for station_id in sorted(self.stations):
            station = self.stations[station_id]
            plan = station.plan
            pallet_no: Optional[int] = None
            total_boxes = 0
            task_id = station.task_id
            order_path = ""
            result_path = ""
            if plan is not None:
                total_boxes = len(plan.placements)
                if plan.placements:
                    pallet_no = int(plan.placements[0].pallet_no)
                task_id = plan.task_id
                order_path = plan.order_path
                result_path = plan.result_path
            elif station_id in reserved:
                task_id = str(operation.get("task_id") or "") or None
                order_path = str(operation.get("order_path") or "")
            placed_count = max(0, min(int(station.cursor), total_boxes))
            active_index = placed_count if placed_count < total_boxes else None
            stations[str(station_id)] = {
                "station_id": station_id,
                "state": station.state.value,
                "task_id": task_id,
                "order_name": Path(order_path).name if order_path else "",
                "result_path": result_path,
                "pallet_no": pallet_no,
                "placed_count": placed_count,
                "active_index": active_index,
                "total_boxes": total_boxes,
                "alarm": station.alarm,
            }
        planning = None
        if operation:
            task_id = str(operation.get("task_id") or "")
            job = next((item for item in self.jobs if item.task_id == task_id), None)
            planning = {
                "task_id": task_id,
                "state": job.status if job is not None else "WAIT_PLAN",
                "order_name": (
                    Path(job.order_path).name
                    if job is not None and job.order_path
                    else ""
                ),
                "reserved_station_ids": sorted(reserved),
            }
        return {
            "schema_version": "1.0",
            "updated_at": datetime.now().astimezone().isoformat(timespec="milliseconds"),
            "host_online": bool(host_online),
            "active_station_id": self.active_station_id,
            "preferred_station_id": self.preferred_station_id,
            "planning": planning,
            "stations": stations,
        }

    def _publish_viewer_status_locked(self, *, host_online: bool) -> None:
        store = getattr(self, "_viewer_status_store", None)
        if store is None:
            return
        try:
            store.save(
                self._viewer_status_payload_locked(host_online=host_online)
            )
        except StateStoreError as exc:
            self._log("Viewer联动状态写入失败：{}".format(exc), "WARNING")

    def _require_strict_recovery_locked(self, station_id: int) -> None:
        station=self._station(station_id)
        if station.plan is not None and station.plan.task_id in self._strict_restore_errors:
            raise ControllerError("旧任务不符合当前严格生产准入，请核对现场并清空旧任务后重新规划；不能直接恢复执行。")

    def recover_as_placed(self, station_id: int) -> None:
        with self.lock:
            self._require_strict_recovery_locked(station_id)
            super().recover_as_placed(station_id)

    def recover_as_cleared(self, station_id: int) -> None:
        with self.lock:
            self._require_strict_recovery_locked(station_id)
            super().recover_as_cleared(station_id)

    def _load_snapshot(self) -> None:
        super()._load_snapshot()
        payload = self.store.load() or {}
        self._pending_pallet_plans = [
            OrderPlan.from_dict(item) for item in payload.get("v3_pallet_queue", [])
        ]
        self._plan_runs = {
            str(key): dict(value) for key, value in payload.get("v3_plan_runs", {}).items()
        }
        cached=[*self._pending_pallet_plans,*[s.plan for s in self.stations.values() if s.plan is not None]]
        for plan in cached:
            try:
                validate_restored_strict_plan(plan)
            except (OSError,ValueError,KeyError,TypeError) as exc:
                self._strict_restore_errors[plan.task_id]=str(exc)
        for station in self.stations.values():
            if station.plan is not None and station.plan.task_id in self._strict_restore_errors:
                station.state=StationState.RECOVERY_REQUIRED
                code=('LEGACY_PLAN_RECOVERY' if (station.alarm or {}).get('code')=='LEGACY_PLAN_RECOVERY'
                      else 'STRICT_PLAN_RECOVERY')
                station.alarm=dict(code=code,
                    message='旧任务禁止自动/人工直接恢复执行：'+self._strict_restore_errors[station.plan.task_id])
        # 兼容早期V3开发快照：当快照尚未保存串行标志时，根据活动垛与
        # 待分配垛重新计算，重启后仍不能把跨垛SKU执行成 A-B-A。
        for task_id, run in self._plan_runs.items():
            if "serial_execution" in run:
                continue
            plans = [
                plan
                for plan in self._pending_pallet_plans
                if plan.task_id == task_id
            ]
            plans.extend(
                station.plan
                for station in self.stations.values()
                if station.plan is not None and station.plan.task_id == task_id
            )
            occurrences = Counter(code for plan in plans for code in plan.specs)
            serial_skus = sorted(
                code for code, count in occurrences.items() if count > 1
            )
            run["serial_execution"] = bool(serial_skus)
            run["serial_skus"] = serial_skus
