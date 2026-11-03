from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import time
from typing import Callable, Iterable, List, Optional, Union
import uuid

from palletizing_algorithm import (
    GripperSpec,
    Order,
    PackingResult,
    PalletSpec,
    recommended_worker_count,
)
from palletizing_algorithm.client import AlgorithmServiceClient
from palletizing_algorithm.io import load_order_excel

from .result_adapter import packing_result_from_contract


ProgressCallback = Callable[[int, int], None]


@dataclass(frozen=True)
class PlanningConfig:
    """Runtime-neutral inputs for one production planning run."""

    pallet: PalletSpec = PalletSpec(1300.0, 1100.0, 1500.0)
    gripper: GripperSpec = GripperSpec(300.0, 200.0)
    support_ratio: float = 0.9
    box_gap: float = 10.0
    beam_width: int = 12
    full_layer_coverage_threshold: float = 0.9
    transition_height_factor: float = 1.2
    transition_horizontal_factor: float = 0.8
    vertical_approach_clearance: float = 30.0
    squeeze_risk_clearance: float = 30.0
    time_limit_seconds: Optional[float] = None
    max_search_nodes: Optional[int] = None
    worker_count: int = field(default_factory=recommended_worker_count)
    compaction_mode: str = "adaptive"
    search_strategy: str = "hybrid"
    strict_construction_height: bool = True

    def __post_init__(self) -> None:
        if not isinstance(self.strict_construction_height, bool):
            raise ValueError("严格施工高度模式必须是布尔值。")
        if not self.strict_construction_height:
            raise ValueError("当前算法仅支持严格施工高度，不能关闭。")
        if not 0.0 < self.support_ratio <= 1.0:
            raise ValueError("最小支撑率必须在 (0, 1] 范围内。")
        if self.box_gap < 0.0:
            raise ValueError("箱间间隙不能小于 0。")
        if self.beam_width <= 0:
            raise ValueError("束宽必须大于 0。")
        if self.squeeze_risk_clearance < 0.0:
            raise ValueError("侧向挤压风险间距不能小于 0。")
        if not 1 <= self.worker_count <= 4:
            raise ValueError("并行进程数必须在1到4之间。")
        if self.compaction_mode not in {"adaptive", "deep", "off"}:
            raise ValueError("紧凑化模式必须是adaptive、deep或off。")
        if self.search_strategy not in {"hybrid", "legacy"}:
            raise ValueError("搜索策略必须是hybrid或legacy。")


class PlanningEngine:
    """Viewer到V3异步算法服务的适配器。"""

    def __init__(self, host: str = "127.0.0.1", port: int = 19000) -> None:
        self.client = AlgorithmServiceClient(host, port)
        self._task_id: Optional[str] = None

    def load_order(self, path: Union[str, Path]) -> List[Order]:
        return load_order_excel(path)

    def optimize(
        self,
        orders: Iterable[Order],
        config: PlanningConfig,
        progress_callback: Optional[ProgressCallback] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> PackingResult:
        order_list = list(orders)
        request_id = "viewer-{}".format(uuid.uuid4().hex)
        response = self.client.submit_plan(
            request_id,
            {
                "pallet": config.pallet.to_dict(),
                "cartons": [item.to_dict() for item in order_list],
                "gripper": config.gripper.to_dict(),
                "settings": {
                    "support_ratio": config.support_ratio,
                    "box_gap": config.box_gap,
                    "beam_width": config.beam_width,
                    "full_layer_coverage_threshold": config.full_layer_coverage_threshold,
                    "transition_height_factor": config.transition_height_factor,
                    "transition_horizontal_factor": config.transition_horizontal_factor,
                    "vertical_approach_clearance": config.vertical_approach_clearance,
                    "squeeze_risk_clearance": config.squeeze_risk_clearance,
                    "time_limit_seconds": config.time_limit_seconds,
                    "max_search_nodes": config.max_search_nodes,
                    "worker_count": config.worker_count,
                    "compaction_mode": config.compaction_mode,
                    "search_strategy": config.search_strategy,
                    "strict_construction_height": config.strict_construction_height,
                },
            },
        )
        self._task_id = str(response["task"]["task_id"])
        while True:
            if cancel_check is not None and cancel_check():
                self.client.cancel_task(self._task_id)
                raise RuntimeError("规划已取消，临时方案未下发。")
            task = self.client.get_task(self._task_id)["task"]
            if progress_callback is not None:
                progress_callback(int(task["progress_current"]), int(task["progress_total"]))
            state = task["state"]
            if state == "succeeded":
                contract = self.client.get_result(self._task_id)["result"]
                self._task_id = None
                result = packing_result_from_contract(contract)
                if result.gripper.geometry_mode != config.gripper.geometry_mode:
                    raise RuntimeError("结果的夹具模型与请求不一致，请更新并重启算法服务后重新计算。")
                if result.strict_construction_height != config.strict_construction_height:
                    raise RuntimeError("结果的严格施工高度模式与本次请求不一致，请更新并重启算法服务后重新计算。")
                if config.strict_construction_height and result.construction_height_rule != "top_ge_max_bottom_v2":
                    raise RuntimeError("算法服务仍采用旧施工高度规则，请更新并重启算法服务后重新计算。")
                return result
            if state in {"failed", "cancelled"}:
                self._task_id = None
                raise RuntimeError(str((task.get("error") or {}).get("message", state)))
            time.sleep(0.2)

    def cancel(self) -> None:
        if self._task_id:
            self.client.cancel_task(self._task_id)
