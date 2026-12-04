"""整单结果的逐垛双工位动态调度和全局物料锁。"""

from __future__ import annotations

from dataclasses import dataclass
from threading import RLock
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from .agv import AGVAdapter
from .models import (
    MaterialLease,
    MaterialLeaseState,
    OrderRun,
    OrderRunStatus,
    PalletChunk,
    PalletChunkStatus,
    StationContext,
    StationState,
)


@dataclass(frozen=True)
class PalletAssignment:
    run_id: str
    chunk_id: str
    pallet_no: int
    station_id: int
    box_count: int
    estimated_work: float


class SchedulingError(RuntimeError):
    pass


class DualStationScheduler:
    """按可执行工作保持FIFO、按完整垛动态分配两个工位。

    调度器不会拆分或改写PalletChunk。较早订单存在可执行垛时始终优先；
    较早订单所有垛均已分配或暂不可执行时，允许后续订单使用空闲工位。
    任一订单仍在规划且共享队列暂时为空时，空闲工位进入WAIT_PLAN。
    """

    def __init__(
        self,
        agv: AGVAdapter,
        stations: Optional[Dict[int, StationContext]] = None,
        preferred_station_id: int = 1,
    ) -> None:
        self.agv = agv
        self.stations = stations or {1: StationContext(1), 2: StationContext(2)}
        if set(self.stations) != {1, 2}:
            raise ValueError("双工位调度器必须配置工位1和工位2。")
        if preferred_station_id not in (1, 2):
            raise ValueError("优先工位只能是1或2。")
        self.preferred_station_id = preferred_station_id
        self.runs: Dict[str, OrderRun] = {}
        self.run_order: List[str] = []
        self.chunks: Dict[str, PalletChunk] = {}
        self.chunk_status: Dict[str, PalletChunkStatus] = {}
        self.chunk_station: Dict[str, int] = {}
        self.completed_chunks: Set[str] = set()
        self.completed_full_pallet_tasks: Set[str] = set()
        self.leases: Dict[str, MaterialLease] = {}
        self.station_work: Dict[int, float] = {1: 0.0, 2: 0.0}
        self.station_boxes: Dict[int, int] = {1: 0, 2: 0}
        self._command_sequence: Dict[str, int] = {}
        self._lock = RLock()

    @property
    def active_run(self) -> Optional[OrderRun]:
        """兼容旧调用方，返回FIFO顺序中的首个未结束订单。"""

        runs = self.active_runs
        return runs[0] if runs else None

    @property
    def active_runs(self) -> List[OrderRun]:
        """按接收顺序返回全部尚未完成或失败的订单。"""

        with self._lock:
            return [
                self.runs[run_id]
                for run_id in self.run_order
                if self.runs[run_id].status
                not in {OrderRunStatus.COMPLETED, OrderRunStatus.ERROR}
            ]

    def register_run(self, run: OrderRun) -> None:
        with self._lock:
            existing = self.runs.get(run.run_id)
            if existing is not None:
                if existing.to_dict() != run.to_dict():
                    raise SchedulingError("run_id重复且订单内容不一致：{}".format(run.run_id))
                return
            self.runs[run.run_id] = run
            self.run_order.append(run.run_id)
            if run.status == OrderRunStatus.ACCEPTED:
                run.status = OrderRunStatus.PLANNING
            for chunk in run.chunks:
                self._register_chunk_locked(chunk)
            self.submit_full_pallet_tasks(run.run_id)
            self._refresh_wait_states_locked()

    def publish_chunk(self, chunk: PalletChunk) -> List[PalletAssignment]:
        with self._lock:
            run = self._require_run_locked(chunk.run_id)
            run.publish_chunk(chunk)
            self._register_chunk_locked(chunk)
            return self._assign_available_locked()

    def mark_planning_done(self, run_id: str) -> List[PalletAssignment]:
        with self._lock:
            run = self._require_run_locked(run_id)
            run.planning_done = True
            if run.status == OrderRunStatus.PLANNING and not run.chunks:
                run.status = OrderRunStatus.EXECUTING
            assignments = self._assign_available_locked()
            self._finish_run_if_possible_locked(run)
            self._refresh_wait_states_locked()
            return assignments

    def mark_planning_error(self, run_id: str, message: str) -> None:
        with self._lock:
            run = self._require_run_locked(run_id)
            run.error = message
            run.status = OrderRunStatus.ERROR
            self._refresh_wait_states_locked()

    def assign_available(self) -> List[PalletAssignment]:
        with self._lock:
            return self._assign_available_locked()

    def set_preferred_station(self, station_id: int) -> None:
        """设置两个工位负载完全相同时的首选工位。"""

        if station_id not in (1, 2):
            raise SchedulingError("优先工位只能是1或2。")
        with self._lock:
            self.preferred_station_id = station_id

    def mark_chunk_started(self, station_id: int) -> PalletChunk:
        with self._lock:
            chunk = self._station_chunk_locked(station_id)
            if self.chunk_status[chunk.chunk_id] != PalletChunkStatus.ASSIGNED:
                raise SchedulingError("只有已分配的垛可以开始执行。")
            self.chunk_status[chunk.chunk_id] = PalletChunkStatus.RUNNING
            return chunk

    def mark_chunk_completed(self, station_id: int) -> List[PalletAssignment]:
        with self._lock:
            station = self._station_locked(station_id)
            chunk = self._station_chunk_locked(station_id)
            status = self.chunk_status[chunk.chunk_id]
            if status not in {PalletChunkStatus.ASSIGNED, PalletChunkStatus.RUNNING}:
                raise SchedulingError("当前垛不是可完成状态。")
            self.chunk_status[chunk.chunk_id] = PalletChunkStatus.COMPLETED
            self.completed_chunks.add(chunk.chunk_id)
            station.completed_chunk_ids.append(chunk.chunk_id)
            station.current_chunk_id = None
            station.order_run_id = None
            station.state = StationState.IDLE
            run = self.runs[chunk.run_id]
            self._finish_run_if_possible_locked(run)
            assignments = self._assign_available_locked()
            self._refresh_wait_states_locked()
            return assignments

    def submit_full_pallet_tasks(self, run_id: str) -> None:
        """把满垛任务交给适配器；稳定task_id使重复调用不会重复出库。"""

        with self._lock:
            run = self._require_run_locked(run_id)
            for task in run.full_pallet_tasks:
                self.agv.request_full_pallet(
                    task.task_id,
                    task.spec_code,
                    task.quantity,
                    run_id=task.run_id,
                )

    def mark_full_pallet_completed(self, run_id: str, task_id: str) -> None:
        with self._lock:
            run = self._require_run_locked(run_id)
            if task_id not in {task.task_id for task in run.full_pallet_tasks}:
                raise SchedulingError("订单中不存在满垛任务：{}".format(task_id))
            self.completed_full_pallet_tasks.add(task_id)
            self._finish_run_if_possible_locked(run)
            self._refresh_wait_states_locked()

    def request_material(
        self,
        run_id: str,
        station_id: int,
        spec_code: str,
        command_id: Optional[str] = None,
    ) -> MaterialLease:
        """取得规格全局锁并幂等提交源托盘请求。"""

        with self._lock:
            self._require_run_locked(run_id)
            self._station_locked(station_id)
            existing = self.leases.get(spec_code)
            if existing is not None and existing.state != MaterialLeaseState.RELEASED:
                if existing.station_id != station_id:
                    raise SchedulingError(
                        "规格{}已被工位{}占用。".format(spec_code, existing.station_id)
                    )
                return existing
            stable_id = command_id or self._next_command_id_locked(
                "{}:source:{}".format(run_id, spec_code)
            )
            lease = MaterialLease(
                spec_code=spec_code,
                station_id=station_id,
                run_id=run_id,
                command_id=stable_id,
            )
            self.leases[spec_code] = lease
            self.agv.request_source(
                station_id,
                spec_code,
                command_id=stable_id,
                run_id=run_id,
            )
            return lease

    def mark_material_in_transit(self, spec_code: str) -> None:
        with self._lock:
            self._lease_locked(spec_code).transition(MaterialLeaseState.IN_TRANSIT)

    def mark_material_ready(self, spec_code: str) -> None:
        with self._lock:
            self._lease_locked(spec_code).transition(MaterialLeaseState.READY)

    def mark_material_in_use(self, spec_code: str) -> None:
        with self._lock:
            self._lease_locked(spec_code).transition(MaterialLeaseState.IN_USE)

    def mark_material_idle(self, spec_code: str) -> None:
        with self._lock:
            self._lease_locked(spec_code).transition(MaterialLeaseState.READY)

    def request_material_transfer(
        self,
        spec_code: str,
        target_station_id: int,
        command_id: Optional[str] = None,
    ) -> MaterialLease:
        with self._lock:
            lease = self._lease_locked(spec_code)
            source_station_id = lease.station_id
            stable_id = command_id or self._next_command_id_locked(
                "{}:transfer:{}:{}:{}".format(
                    lease.run_id,
                    spec_code,
                    source_station_id,
                    target_station_id,
                )
            )
            lease.request_transfer(target_station_id)
            self.agv.transfer_source(
                source_station_id,
                target_station_id,
                spec_code,
                command_id=stable_id,
                run_id=lease.run_id,
            )
            lease.command_id = stable_id
            return lease

    def confirm_material_transfer(self, spec_code: str) -> MaterialLease:
        with self._lock:
            lease = self._lease_locked(spec_code)
            lease.confirm_transfer()
            return lease

    def release_material(self, spec_code: str, confirmed: bool = False) -> None:
        with self._lock:
            lease = self._lease_locked(spec_code)
            lease.release(confirmed=confirmed)

    def to_dict(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "runs": [self.runs[run_id].to_dict() for run_id in self.run_order],
                "chunk_status": {
                    key: value.value for key, value in self.chunk_status.items()
                },
                "chunk_station": dict(self.chunk_station),
                "completed_chunks": sorted(self.completed_chunks),
                "completed_full_pallet_tasks": sorted(self.completed_full_pallet_tasks),
                "leases": {
                    key: value.to_dict() for key, value in self.leases.items()
                },
                "station_work": dict(self.station_work),
                "station_boxes": dict(self.station_boxes),
                "command_sequence": dict(self._command_sequence),
                "preferred_station_id": self.preferred_station_id,
                "stations": {
                    str(key): value.to_dict() for key, value in self.stations.items()
                },
            }

    @classmethod
    def from_dict(
        cls,
        payload: Dict[str, Any],
        agv: AGVAdapter,
        preferred_station_id: int = 1,
    ) -> "DualStationScheduler":
        stations_payload = payload.get("stations", {})
        stations = {
            station_id: StationContext.from_dict(stations_payload[str(station_id)])
            for station_id in (1, 2)
            if str(station_id) in stations_payload
        }
        scheduler = cls(
            agv,
            stations=stations or None,
            preferred_station_id=int(
                payload.get("preferred_station_id", preferred_station_id)
            ),
        )
        for run_payload in payload.get("runs", []):
            run = OrderRun.from_dict(run_payload)
            scheduler.runs[run.run_id] = run
            scheduler.run_order.append(run.run_id)
            for chunk in run.chunks:
                scheduler.chunks[chunk.chunk_id] = chunk
                scheduler.chunk_status[chunk.chunk_id] = PalletChunkStatus.READY
        scheduler.chunk_status.update(
            {
                str(key): PalletChunkStatus(value)
                for key, value in payload.get("chunk_status", {}).items()
            }
        )
        scheduler.chunk_station = {
            str(key): int(value)
            for key, value in payload.get("chunk_station", {}).items()
        }
        scheduler.completed_chunks = {
            str(value) for value in payload.get("completed_chunks", [])
        }
        scheduler.completed_full_pallet_tasks = {
            str(value) for value in payload.get("completed_full_pallet_tasks", [])
        }
        scheduler.leases = {
            str(key): MaterialLease.from_dict(value)
            for key, value in payload.get("leases", {}).items()
        }
        scheduler.station_work.update(
            {int(key): float(value) for key, value in payload.get("station_work", {}).items()}
        )
        scheduler.station_boxes.update(
            {int(key): int(value) for key, value in payload.get("station_boxes", {}).items()}
        )
        scheduler._command_sequence = {
            str(key): int(value)
            for key, value in payload.get("command_sequence", {}).items()
        }
        scheduler._refresh_wait_states_locked()
        return scheduler

    def _assign_available_locked(self) -> List[PalletAssignment]:
        if not self.active_runs:
            self._refresh_wait_states_locked()
            return []
        assignments: List[PalletAssignment] = []
        while True:
            selected: Optional[Tuple[OrderRun, StationContext, PalletChunk]] = None
            for run in self.active_runs:
                choice = self._choose_assignment_locked(run)
                if choice is not None:
                    station, chunk = choice
                    selected = (run, station, chunk)
                    break
            if selected is None:
                break
            run, station, chunk = selected
            self.chunk_status[chunk.chunk_id] = PalletChunkStatus.ASSIGNED
            self.chunk_station[chunk.chunk_id] = station.station_id
            station.order_run_id = run.run_id
            station.current_chunk_id = chunk.chunk_id
            station.state = StationState.WAIT_RESOURCES
            self.station_work[station.station_id] += chunk.estimated_work
            self.station_boxes[station.station_id] += chunk.box_count
            assignments.append(
                PalletAssignment(
                    run_id=run.run_id,
                    chunk_id=chunk.chunk_id,
                    pallet_no=chunk.pallet_no,
                    station_id=station.station_id,
                    box_count=chunk.box_count,
                    estimated_work=chunk.estimated_work,
                )
            )
        self._refresh_wait_states_locked()
        return assignments

    def _choose_assignment_locked(
        self, run: OrderRun
    ) -> Optional[Tuple[StationContext, PalletChunk]]:
        stations = [
            station
            for station in self.stations.values()
            if station.current_chunk_id is None
            and station.state in {StationState.IDLE, StationState.WAIT_PLAN}
        ]
        if not stations:
            return None
        chunks = [
            chunk
            for chunk in run.chunks
            if self.chunk_status.get(chunk.chunk_id) == PalletChunkStatus.READY
            and (
                chunk.predecessor_chunk_id is None
                or chunk.predecessor_chunk_id in self.completed_chunks
            )
        ]
        choices: List[Tuple[Tuple[Any, ...], StationContext, PalletChunk]] = []
        for chunk in chunks:
            for station in stations:
                foreign_locks = sum(
                    1
                    for spec_code in chunk.spec_codes
                    if self._active_lease_for_other_station_locked(
                        spec_code, station.station_id
                    )
                )
                if foreign_locks:
                    continue
                affinity = sum(
                    1
                    for spec_code in chunk.spec_codes
                    if self._active_lease_for_station_locked(
                        spec_code, station.station_id
                    )
                )
                predicted_work = self.station_work[station.station_id] + chunk.estimated_work
                predicted_boxes = self.station_boxes[station.station_id] + chunk.box_count
                score = (
                    -affinity,
                    predicted_work,
                    predicted_boxes,
                    len(chunk.spec_codes),
                    chunk.pallet_no,
                    0
                    if station.station_id == self.preferred_station_id
                    else 1,
                    station.station_id,
                )
                choices.append((score, station, chunk))
        if not choices:
            return None
        choices.sort(key=lambda item: item[0])
        return choices[0][1], choices[0][2]

    def _active_lease_for_station_locked(self, spec_code: str, station_id: int) -> bool:
        lease = self.leases.get(spec_code)
        return (
            lease is not None
            and lease.state != MaterialLeaseState.RELEASED
            and lease.station_id == station_id
        )

    def _active_lease_for_other_station_locked(
        self, spec_code: str, station_id: int
    ) -> bool:
        lease = self.leases.get(spec_code)
        return (
            lease is not None
            and lease.state != MaterialLeaseState.RELEASED
            and lease.station_id != station_id
        )

    def _finish_run_if_possible_locked(self, run: OrderRun) -> None:
        chunk_ids = {chunk.chunk_id for chunk in run.chunks}
        full_task_ids = {task.task_id for task in run.full_pallet_tasks}
        if (
            run.planning_done
            and chunk_ids.issubset(self.completed_chunks)
            and full_task_ids.issubset(self.completed_full_pallet_tasks)
        ):
            run.status = OrderRunStatus.COMPLETED

    def _refresh_wait_states_locked(self) -> None:
        for run in self.active_runs:
            if run.planning_done:
                self._finish_run_if_possible_locked(run)
        active_runs = self.active_runs
        planning_run = next(
            (run for run in active_runs if not run.planning_done),
            None,
        )
        for station in self.stations.values():
            if station.current_chunk_id is not None:
                continue
            if planning_run is not None:
                station.state = StationState.WAIT_PLAN
                station.order_run_id = planning_run.run_id
            else:
                station.state = StationState.IDLE
                station.order_run_id = None

    def _register_chunk_locked(self, chunk: PalletChunk) -> None:
        existing = self.chunks.get(chunk.chunk_id)
        if existing is not None:
            if existing != chunk:
                raise SchedulingError("已经发布的垛不可修改。")
            return
        if not chunk.placements:
            raise SchedulingError("不能发布空垛。")
        self.chunks[chunk.chunk_id] = chunk
        self.chunk_status[chunk.chunk_id] = PalletChunkStatus.READY

    def _station_locked(self, station_id: int) -> StationContext:
        try:
            return self.stations[station_id]
        except KeyError as exc:
            raise SchedulingError("不存在工位{}。".format(station_id)) from exc

    def _station_chunk_locked(self, station_id: int) -> PalletChunk:
        station = self._station_locked(station_id)
        if station.current_chunk_id is None:
            raise SchedulingError("工位{}当前没有垛任务。".format(station_id))
        return self.chunks[station.current_chunk_id]

    def _require_run_locked(self, run_id: str) -> OrderRun:
        try:
            return self.runs[run_id]
        except KeyError as exc:
            raise SchedulingError("不存在订单运行：{}".format(run_id)) from exc

    def _lease_locked(self, spec_code: str) -> MaterialLease:
        lease = self.leases.get(spec_code)
        if lease is None or lease.state == MaterialLeaseState.RELEASED:
            raise SchedulingError("规格{}当前没有有效物料锁。".format(spec_code))
        return lease

    def _next_command_id_locked(self, prefix: str) -> str:
        sequence = self._command_sequence.get(prefix, 0) + 1
        self._command_sequence[prefix] = sequence
        return "{}:{}".format(prefix, sequence)


# 仅供读取旧快照和旧测试代码；V3生产代码使用中性名称。
StreamingPalletScheduler = DualStationScheduler
