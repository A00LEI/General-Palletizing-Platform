from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Iterable, Mapping, Optional

from .fulfillment import split_order_for_fulfillment
from .models import GripperSpec, MaterialMaster, Order, PackingResult, PalletSpec
from .models import require_strict_construction_height
from .packing import (
    optimize_packing,
    recommended_worker_count,
    validate_result as validate_geometry_result,
)


@dataclass(frozen=True)
class PlanningSettings:
    support_ratio: float = 0.9
    beam_width: int = 12
    box_gap: float = 10.0
    worker_count: int = field(default_factory=recommended_worker_count)
    full_layer_coverage_threshold: float = 0.9
    transition_height_factor: float = 0.6
    transition_horizontal_factor: float = 0.4
    vertical_approach_clearance: float = 30.0
    squeeze_risk_clearance: float = 30.0
    time_limit_seconds: Optional[float] = None
    max_search_nodes: Optional[int] = None
    compaction_mode: str = "adaptive"
    collect_diagnostics: bool = False
    search_strategy: str = "hybrid"
    strict_construction_height: bool = True

    def __post_init__(self) -> None:
        require_strict_construction_height(self.strict_construction_height)
        if not 0.0 < self.support_ratio <= 1.0:
            raise ValueError("最小支撑率必须在(0, 1]范围内。")
        if self.beam_width <= 0 or not 1 <= self.worker_count <= 4:
            raise ValueError("束宽必须为正整数，并行进程数必须在1到4之间。")
        if self.box_gap < 0.0:
            raise ValueError("箱间间隙不能小于0。")
        if not 0.0 < self.full_layer_coverage_threshold <= 1.0:
            raise ValueError("整层占用率阈值必须在(0, 1]范围内。")
        if self.transition_height_factor <= 0.0:
            raise ValueError("过渡点高度系数必须大于0。")
        if self.transition_horizontal_factor < 0.0:
            raise ValueError("过渡点水平系数不能小于0。")
        if self.vertical_approach_clearance < 0.0:
            raise ValueError("垂直安全余量不能小于0。")
        if self.squeeze_risk_clearance < 0.0:
            raise ValueError("侧向挤压风险间距不能小于0。")
        if self.time_limit_seconds is not None and self.time_limit_seconds <= 0.0:
            raise ValueError("计算时间上限必须大于0。")
        if self.max_search_nodes is not None and self.max_search_nodes <= 0:
            raise ValueError("搜索节点上限必须为正整数。")
        if self.compaction_mode not in {"adaptive", "deep", "off"}:
            raise ValueError("紧凑化模式必须是adaptive、deep或off。")
        if self.search_strategy not in {"hybrid", "legacy"}:
            raise ValueError("搜索策略必须是hybrid或legacy。")


def plan_order(
    pallet: PalletSpec,
    orders: Iterable[Order],
    *,
    settings: PlanningSettings = PlanningSettings(),
    gripper: Optional[GripperSpec] = None,
    material_master: Optional[Mapping[str, MaterialMaster]] = None,
    progress_callback: Optional[Callable[[int, int], None]] = None,
    cancel_check: Optional[Callable[[], bool]] = None,
) -> PackingResult:
    source_orders = list(orders)
    breakdown = (
        split_order_for_fulfillment(source_orders, material_master)
        if material_master is not None
        else None
    )
    loose_orders = breakdown.loose_orders if breakdown is not None else source_orders
    active_gripper = gripper or GripperSpec()
    if loose_orders:
        result = optimize_packing(
            pallet,
            loose_orders,
            support_ratio=settings.support_ratio,
            beam_width=settings.beam_width,
            box_gap=settings.box_gap,
            gripper=active_gripper,
            worker_count=settings.worker_count,
            progress_callback=progress_callback,
            cancel_check=cancel_check,
            full_layer_coverage_threshold=settings.full_layer_coverage_threshold,
            transition_height_factor=settings.transition_height_factor,
            transition_horizontal_factor=settings.transition_horizontal_factor,
            vertical_approach_clearance=settings.vertical_approach_clearance,
            squeeze_risk_clearance=settings.squeeze_risk_clearance,
            time_limit_seconds=settings.time_limit_seconds,
            max_search_nodes=settings.max_search_nodes,
            compaction_mode=settings.compaction_mode,
            collect_diagnostics=settings.collect_diagnostics,
            search_strategy=settings.search_strategy,
            strict_construction_height=settings.strict_construction_height,
        )
    else:
        result = PackingResult(
            pallet=pallet,
            orders=[],
            pallets=[],
            support_ratio_threshold=settings.support_ratio,
            beam_width=settings.beam_width,
            box_gap=settings.box_gap,
            gripper=active_gripper,
            worker_count=settings.worker_count,
            full_layer_coverage_threshold=settings.full_layer_coverage_threshold,
            transition_height_factor=settings.transition_height_factor,
            transition_horizontal_factor=settings.transition_horizontal_factor,
            vertical_approach_clearance=settings.vertical_approach_clearance,
            squeeze_risk_clearance=settings.squeeze_risk_clearance,
            time_limit_seconds=settings.time_limit_seconds,
            max_search_nodes=settings.max_search_nodes,
            compaction_mode=settings.compaction_mode,
            search_strategy=settings.search_strategy,
            strict_construction_height=settings.strict_construction_height,
        )
        if progress_callback is not None:
            progress_callback(1, 1)
    if breakdown is not None:
        result.fulfillment_breakdown = breakdown.to_dict()
    return result


def validate_result(result: PackingResult) -> list[str]:
    """独立重放数量、几何、支撑、连续送料与MoveL路径约束。"""
    return validate_geometry_result(result)
