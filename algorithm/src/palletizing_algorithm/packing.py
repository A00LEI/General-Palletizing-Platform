from __future__ import annotations

import math
import os
import time
from collections import Counter
from concurrent.futures import Executor, ProcessPoolExecutor
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from functools import lru_cache
from multiprocessing import get_context
from typing import Callable, Iterable, Mapping, Optional, Sequence, Union

from .analysis import (analyze_order, FoundationRule, foundation_rules,
                       realized_foundation_layers)
from .approach import (
    ApproachPathError,
    ApproachSettings,
    assign_transition_poses,
    transition_path_is_clear,
    transition_respects_squeeze_risks,
)
from .layer_blocks import SkuLayerBlock, generate_sku_layer_blocks
from .construction import ConstructionFrontier, construction_height_errors, allows_landing, SeedPolicy
from .models import require_strict_construction_height
from .models import (
    CONTIGUOUS_MODE,
    PLACEMENT_MODES,
    GripperSpec,
    Order,
    PackingResult,
    PalletPlan,
    PalletSpec,
    Placement,
    normalize_placement_mode,
    validate_orders,
)


EPSILON = 1e-7
MAX_ANCHORS_SMALL = 72
MAX_ANCHORS_MEDIUM = 36
MAX_ANCHORS_LARGE = 18
BASELINE_ANCHORS = 48
EXISTING_CANDIDATES_PER_ORDER = 4
ROBOT_ACCESS_SAFE_RISK = 1.5
UPPER_LAYER_HEIGHT_TOLERANCE_MM = 25.0
UPPER_LAYER_START_RATIO = 0.7
WRAP_LATERAL_OVERLAP_RATIO = 0.25
# 只用于末端刚性支撑链平移候选。轻微低于常规侧邻阈值的箱体也可能在
# 夹具/纸箱误差下形成实际侧向约束；纳入其“贴边”位置不会扩大主搜索树。
WRAP_FACE_CANDIDATE_OVERLAP_RATIO = 0.20
WRAP_COHORT_GAP_MULTIPLIER = 3.0
WRAP_AVERAGE_GAP_BUCKET = 0.005
WRAP_MAXIMUM_GAP_BUCKET = 0.05
SUPPORT_MARGIN_IMBALANCE_BUCKET = 0.05
MIN_ALIGNMENT_ONLY_SHIFT_MM = 25.0
WRAP_ROBOT_RISK_BUCKET = 0.5
MAX_WRAP_COMPACTION_MOVES = 8
MAX_WRAP_SUPPORT_RELOCATIONS = 64
MAX_WRAP_LOAD_PATH_REGRESSION = 0.01
MAX_SUPPORT_INSET_CLEANUP_MOVES = 1
DIRECTIONAL_RESTRAINT_BUCKET = 1.0
SUPPORT_BRIDGE_IMBALANCE_BUCKET = 0.1
MAX_WRAP_VOID_TIGHTENING_MOVES = 1
MAX_WRAP_VOID_SUPPORT_REGRESSION = 0.02
MIN_WRAP_VOID_SUPPORT_MARGIN = 0.03
MIN_WRAP_VOID_TIGHTENING_GAIN = 0.03
MIN_WRAP_VOID_DIRECTIONAL_GAIN = 1.0
COMPACTION_MODES = {"adaptive", "deep", "off"}
SEARCH_STRATEGIES = {"hybrid", "legacy"}
ADAPTIVE_COMPACTION_MOVES = 2
# 仅当贯穿箱群的截面空带超过6%时，才在“上部间隙”之外触发同一套
# 两步末端紧凑化；普通紧凑垛不会因此增加候选校验。
ADAPTIVE_SLAB_VOID_TRIGGER = 0.06
ADAPTIVE_FACE_GAP_LIMIT_MM = 150.0
ADAPTIVE_FACE_CANDIDATE_LIMIT = 24
CORNER_POCKET_CANDIDATE_LIMIT = 48
MIN_CORNER_POCKET_VOID_GAIN = 0.01
MIXED_LAYER_ALIGNMENT_MOVES = 2
MIXED_LAYER_ALIGNMENT_CANDIDATE_LIMIT = 16
MIXED_LAYER_SUPPORT_COMPARE_TOLERANCE = 1e-6
SKU_BLOCK_PATTERN_LIMIT = 12
SKU_BLOCK_TRANSLATION_LIMIT = 24
# Small residual offsets are common when different carton footprints share one
# pallet. Only replace outer-envelope centering when the volume centre leaves
# this neutral zone, so established good pallets retain their coordinates.
HORIZONTAL_VOLUME_BALANCE_TOLERANCE = 0.12
# Upper slabs get a physical neutral zone; these are quality preferences,
# not mass-centre safety thresholds or a requirement to hit exact centres.
UPPER_BALANCE_NEUTRAL_MM = 25.0
MIN_UPPER_BALANCE_GAIN = 0.01
UPPER_CENTER_CANDIDATE_LIMIT = 12


@dataclass
class _OptimizationDiagnostics:
    counters: Counter[str] = field(default_factory=Counter)
    stage_seconds: Counter[str] = field(default_factory=Counter)
    compaction_moves: list[dict[str, object]] = field(default_factory=list)

    def to_dict(self) -> dict[str, object]:
        return {
            "counters": dict(sorted(self.counters.items())),
            "stage_seconds": {
                name: round(value, 6)
                for name, value in sorted(self.stage_seconds.items())
            },
            "compaction_moves": self.compaction_moves,
        }


_ACTIVE_DIAGNOSTICS: ContextVar[Optional[_OptimizationDiagnostics]] = ContextVar(
    "palletizing_diagnostics", default=None
)


@dataclass
class _LocalRefinementContext:
    """Strict-mode LOCAL policy only; never changes beam/final-order scores."""
    wrap_scores: dict = field(default_factory=dict)


_LOCAL_REFINEMENT: ContextVar[Optional[_LocalRefinementContext]] = ContextVar(
    "strict_local_refinement", default=None
)


@contextmanager
def _strict_local_refinement(enabled: bool):
    if not enabled:
        yield
        return
    token = _LOCAL_REFINEMENT.set(_LocalRefinementContext())
    try:
        yield
    finally:
        _LOCAL_REFINEMENT.reset(token)


def _strict_local_active() -> bool:
    return _LOCAL_REFINEMENT.get() is not None


def _local_pressure_increased(before: PalletPlan, after: PalletPlan) -> bool:
    from .structural import _pressure_increased
    return _pressure_increased(before, after)


def _diagnostic_count(name: str, amount: int = 1) -> None:
    diagnostics = _ACTIVE_DIAGNOSTICS.get()
    if diagnostics is not None:
        diagnostics.counters[name] += amount


@contextmanager
def _diagnostic_stage(name: str):
    diagnostics = _ACTIVE_DIAGNOSTICS.get()
    if diagnostics is None:
        yield
        return
    started_at = time.perf_counter()
    try:
        yield
    finally:
        diagnostics.stage_seconds[name] += time.perf_counter() - started_at


class OptimizationCancelled(RuntimeError):
    pass


class OptimizationBudgetExceeded(RuntimeError):
    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


@dataclass
class _SearchBudget:
    started_at: float
    time_limit_seconds: Optional[float]
    max_search_nodes: Optional[int]
    search_nodes: int = 0

    def check(self) -> None:
        if (
            self.time_limit_seconds is not None
            and time.perf_counter() - self.started_at >= self.time_limit_seconds
        ):
            raise OptimizationBudgetExceeded("time_limit")

    def consume(self, amount: int) -> None:
        self.check()
        if (
            self.max_search_nodes is not None
            and self.search_nodes + amount > self.max_search_nodes
        ):
            raise OptimizationBudgetExceeded("node_limit")
        self.search_nodes += amount


def recommended_worker_count() -> int:
    """保留界面与视觉软件余量，默认最多使用四个独立 Python 进程。"""
    logical = os.cpu_count() or 2
    return max(1, min(4, logical // 2))


@dataclass(frozen=True)
class _SearchPallet:
    placements: tuple[Placement, ...] = ()
    _hash_value: Optional[int] = field(init=False, repr=False, compare=False)
    _used_height: float = field(init=False, repr=False, compare=False)
    _box_volume: float = field(init=False, repr=False, compare=False)
    _construction_floor: float = field(init=False, repr=False, compare=False)
    _layered_seed_floor: float = field(init=False, repr=False, compare=False)
    geometry: tuple[tuple[float, float, float, float, float, float], ...] = field(
        init=False, repr=False, compare=False
    )

    def __post_init__(self) -> None:
        object.__setattr__(self, "_hash_value", None)
        object.__setattr__(self, "_construction_floor",
                           ConstructionFrontier.from_placements(self.placements).bottom)
        object.__setattr__(
            self,
            "_used_height",
            max((placement.top for placement in self.placements), default=0.0),
        )
        object.__setattr__(
            self,
            "_box_volume",
            sum(placement.volume for placement in self.placements),
        )
        object.__setattr__(self, "_layered_seed_floor", max(
            (b.z for b in self.placements if b.top + EPSILON >= self._used_height), default=0.0))
        object.__setattr__(
            self,
            "geometry",
            tuple(
                (item.x, item.right, item.y, item.front, item.z, item.top)
                for item in self.placements
            ),
        )

    @property
    def used_height(self) -> float:
        return self._used_height

    def __hash__(self):
        value=self._hash_value
        if value is None:
            value=hash((self.placements,))
            object.__setattr__(self,'_hash_value',value)
        return value

    def __getstate__(self):
        # Python string hashes are process-local. Never pickle a cached hash
        # into spawn workers; equal restored/new states MUST hash equally.
        return {k:v for k,v in self.__dict__.items() if k!='_hash_value'}

    def __setstate__(self,state):
        for key,value in state.items(): object.__setattr__(self,key,value)
        object.__setattr__(self,'_hash_value',None)

    @property
    def box_volume(self) -> float:
        return self._box_volume

    def with_placement(self, placement: Placement) -> "_SearchPallet":
        """追加纸箱时增量更新高程、体积和碰撞几何缓存。"""
        updated = object.__new__(_SearchPallet)
        frontier = ConstructionFrontier(self._used_height, self._construction_floor)
        frontier.add(placement.z, placement.top)
        object.__setattr__(updated, "_construction_floor", frontier.bottom)
        if placement.top > self._used_height + EPSILON:
            seed_floor = placement.z
        elif placement.top + EPSILON >= self._used_height:
            seed_floor = max(self._layered_seed_floor, placement.z)
        else:
            seed_floor = self._layered_seed_floor
        object.__setattr__(updated, "_layered_seed_floor", seed_floor)
        object.__setattr__(updated, "placements", self.placements + (placement,))
        object.__setattr__(updated, "_hash_value", None)
        object.__setattr__(updated, "_used_height", max(self._used_height, placement.top))
        object.__setattr__(updated, "_box_volume", self._box_volume + placement.volume)
        object.__setattr__(
            updated,
            "geometry",
            self.geometry
            + ((placement.x, placement.right, placement.y, placement.front, placement.z, placement.top),),
        )
        return updated


@dataclass(frozen=True)
class _SearchState:
    pallets: tuple[_SearchPallet, ...]
    remaining: tuple[int, ...]
    _hash_value: Optional[int] = field(init=False, repr=False, compare=False)

    def __post_init__(self):
        object.__setattr__(self,'_hash_value',None)

    def __hash__(self):
        value=self._hash_value
        if value is None:
            value=hash((self.pallets,self.remaining))
            object.__setattr__(self,'_hash_value',value)
        return value

    def __getstate__(self):
        return {k:v for k,v in self.__dict__.items() if k!='_hash_value'}

    def __setstate__(self,state):
        for key,value in state.items(): object.__setattr__(self,key,value)
        object.__setattr__(self,'_hash_value',None)


@dataclass(frozen=True)
class _Candidate:
    pallet_index: int
    x: float
    y: float
    z: float
    length: float
    width: float
    height: float
    rotation_z_deg: int
    support_ratio: float
    interlock_score: float
    robot_access_risk: float
    local_score: tuple[Union[float, int], ...]


def optimize_packing(
    pallet: PalletSpec,
    orders: Iterable[Order],
    support_ratio: float = 0.9,
    beam_width: int = 12,
    box_gap: float = 10.0,
    placement_mode: str = CONTIGUOUS_MODE,
    gripper: Optional[GripperSpec] = None,
    worker_count: int = recommended_worker_count(),
    progress_callback: Optional[Callable[[int, int], None]] = None,
    cancel_check: Optional[Callable[[], bool]] = None,
    full_layer_coverage_threshold: float = 0.9,
    transition_height_factor: float = 1.2,
    transition_horizontal_factor: float = 0.8,
    vertical_approach_clearance: float = 30.0,
    squeeze_risk_clearance: float = 30.0,
    time_limit_seconds: Optional[float] = None,
    max_search_nodes: Optional[int] = None,
    compaction_mode: str = "adaptive",
    collect_diagnostics: bool = False,
    search_strategy: str = "hybrid",
    strict_construction_height: bool = True,
) -> PackingResult:
    """使用确定性候选点束搜索生成多垛逐箱放置方案。"""
    require_strict_construction_height(strict_construction_height)
    if not 0 < support_ratio <= 1:
        raise ValueError("最小支撑率必须在 (0, 1] 范围内。")
    if beam_width <= 0:
        raise ValueError("束搜索宽度必须大于 0。")
    if box_gap < 0:
        raise ValueError("箱间间隙不能小于 0。")
    placement_mode = normalize_placement_mode(placement_mode)
    if placement_mode not in PLACEMENT_MODES:
        raise ValueError(f"未知摆放模式：{placement_mode}")
    if not 1 <= worker_count <= 4:
        raise ValueError("并行进程数必须在1到4之间。")
    if not 0 < full_layer_coverage_threshold <= 1:
        raise ValueError("整层占用率阈值必须在 (0, 1] 范围内。")
    approach_settings = ApproachSettings(
        transition_height_factor,
        transition_horizontal_factor,
        vertical_approach_clearance,
        squeeze_risk_clearance,
        strict_construction_height,
    )
    if time_limit_seconds is not None and time_limit_seconds <= 0:
        raise ValueError("计算时间上限必须大于 0。")
    if max_search_nodes is not None and max_search_nodes <= 0:
        raise ValueError("搜索节点上限必须是正整数。")
    if compaction_mode not in COMPACTION_MODES:
        raise ValueError(
            "紧凑化模式必须是adaptive、deep或off。"
        )
    if search_strategy not in SEARCH_STRATEGIES:
        raise ValueError("搜索策略必须是hybrid或legacy。")

    order_list = sorted(validate_orders(orders), key=lambda item: item.order_id)
    active_gripper = gripper or GripperSpec()
    _validate_individual_fit(pallet, order_list)
    start_time = time.perf_counter()
    diagnostics = _OptimizationDiagnostics() if collect_diagnostics else None
    diagnostics_token = _ACTIVE_DIAGNOSTICS.set(diagnostics)
    from .quality import begin_session, end_session, session_summary, set_tick
    quality_token=begin_session()
    from .approach import begin_transition_cache,end_transition_cache,transition_cache_summary
    transition_cache_token=begin_transition_cache()
    if collect_diagnostics:
        # 诊断需要完整、可重复的接受/淘汰计数，不能复用上一订单留下的候选。
        _best_candidates_for_order_cached.cache_clear()
        _candidate_positions_cached.cache_clear()
        _projection_extreme_points_cached.cache_clear()
        _remaining_sku_strip_capacity_cached.cache_clear()
        _place_sku_layer_block_cached.cache_clear()
    budget = _SearchBudget(start_time, time_limit_seconds, max_search_nodes)
    def quality_tick():
        _raise_if_cancelled(cancel_check)
        budget.consume(1)
    set_tick(quality_tick)
    total_boxes = sum(order.quantity for order in order_list)
    try:
        with _diagnostic_stage("order_analysis"):
            layer_analysis = analyze_order(
                pallet,
                order_list,
                box_gap=box_gap,
                coverage_threshold=full_layer_coverage_threshold,
            )
    except Exception:
        _ACTIVE_DIAGNOSTICS.reset(diagnostics_token)
        end_session(quality_token)
        end_transition_cache(transition_cache_token)
        raise
    preferred_foundations = foundation_rules(layer_analysis)
    # A residual group's partial SKU prefix is not yet a complete foundation.
    # Keep the ordinary beam diversity for these groups; evaluate their actual
    # full layers on completed solutions and add explicit atomic layer branches.
    search_foundations = tuple(rule for rule in preferred_foundations
                               if rule.priority == "full_layers")
    executor: Optional[Executor] = None
    result: Optional[PackingResult] = None
    effective_workers = 1
    # 诊断模式保持单进程，确保所有候选淘汰计数完整、可重复。
    if not collect_diagnostics and worker_count > 1 and total_boxes >= 30:
        try:
            executor = ProcessPoolExecutor(
                max_workers=worker_count,
                mp_context=get_context("spawn"),
            )
            effective_workers = worker_count
        except (AssertionError, OSError, RuntimeError):
            executor = None
    try:
        # 先生成完整合法保底方案；时间/节点预算只限制其后的质量搜索。
        _raise_if_cancelled(cancel_check)
        with _diagnostic_stage("baseline"):
            baseline_states = _greedy_baseline_states(
                pallet,
                order_list,
                support_ratio,
                box_gap,
                active_gripper,
                serial_pallets=True,
                executor=executor,
                preferred_foundation_ids=search_foundations,
                search_strategy=search_strategy,
                strict_construction_height=strict_construction_height,
            )
        _raise_if_cancelled(cancel_check)
        _report_progress(progress_callback, total_boxes, 0.24)
        termination_reason = "completed"
        try:
            budget.check()
            with _diagnostic_stage("quality_search"):
                beam = _search_contiguous(
                    pallet,
                    order_list,
                    support_ratio,
                    box_gap,
                    active_gripper,
                    beam_width,
                    progress_callback,
                    cancel_check,
                    executor,
                    progress_scale=0.72,
                    budget=budget,
                    preferred_foundation_ids=search_foundations,
                    search_strategy=search_strategy,
                    strict_construction_height=strict_construction_height,
                )
        except OptimizationBudgetExceeded as exc:
            termination_reason = exc.reason
            beam = []

        candidates = [*baseline_states, *beam]
        safe_foundations = {}
        if search_strategy == "hybrid" and termination_reason == "completed" and preferred_foundations:
            from .foundation import foundation_candidates
            from .repacking import _accept_geometry

            reference = PackingResult(
                pallet=pallet, orders=order_list, pallets=[], support_ratio_threshold=support_ratio,
                box_gap=box_gap, gripper=active_gripper,
                full_layer_coverage_threshold=full_layer_coverage_threshold,
                transition_height_factor=transition_height_factor,
                transition_horizontal_factor=transition_horizontal_factor,
                vertical_approach_clearance=vertical_approach_clearance,
                squeeze_risk_clearance=squeeze_risk_clearance,
                strict_construction_height=strict_construction_height,
                sku_layer_analysis=[item.to_dict() for item in layer_analysis])

            def foundation_tick():
                _raise_if_cancelled(cancel_check)
                budget.consume(1)

            with _diagnostic_stage("foundation_branches"):
                try:
                    for proposed in foundation_candidates(reference, foundation_tick):
                        checked = _accept_geometry(reference, proposed)
                        if checked is not None:
                            state = _SearchState(tuple(_SearchPallet(tuple(plan.placements))
                                                       for plan in checked.pallets),
                                                 tuple(0 for _order in order_list))
                            candidates.append(state)
                            safe_foundations[state] = checked
                except OptimizationBudgetExceeded as exc:
                    termination_reason = exc.reason
        candidates = [state for state in candidates if _max_delivery_runs(state) <= 1]
        if not candidates:
            raise RuntimeError("未找到满足订单输送批次限制的码垛方案。")
        best = min(
            candidates,
            key=lambda state: _final_state_score(
                state, pallet, preferred_foundations, box_gap
            ),
        )
        plans = [
            PalletPlan(pallet_id=index + 1, placements=list(search_pallet.placements))
            for index, search_pallet in enumerate(best.pallets)
        ]
        with _diagnostic_stage("execution_reschedule"):
            plans = _reschedule_contiguous_plans_bottom_up(
                plans,
                support_ratio,
                active_gripper,
                pallet,
                box_gap,
                strict_construction_height,
            )
        _report_progress(progress_callback, total_boxes, 0.86)
        with _diagnostic_stage("compaction"):
            if compaction_mode == "deep":
                plans = _compact_plans_for_wrap(
                    plans,
                    pallet,
                    support_ratio,
                    box_gap,
                    active_gripper,
                    executor=executor,
                )
        _report_progress(progress_callback, total_boxes, 0.97)
        with _diagnostic_stage("execution_reschedule"):
            plans = _reschedule_contiguous_plans_bottom_up(
                plans,
                support_ratio,
                active_gripper,
                pallet,
                box_gap,
                strict_construction_height,
            )
        with _diagnostic_stage("ground_tightening"):
            plans = [
                _tighten_ground_layer_components(
                    plan,
                    pallet,
                    support_ratio,
                    box_gap,
                    active_gripper,
                )
                for plan in plans
            ]
        with _diagnostic_stage("terminal_centering"):
            centered_plans: list[PalletPlan] = []
            for plan in plans:
                centered = _center_plan_on_pallet(
                    plan,
                    pallet,
                    support_ratio,
                    box_gap,
                    active_gripper,
                )
                if centered is None:
                    raise RuntimeError(
                        f"垛 {plan.pallet_id} 在整垛居中时校验失败。"
                    )
                centered_plans.append(centered)
            plans = centered_plans
        with _diagnostic_stage("execution_reschedule_final"):
            plans = _reschedule_contiguous_plans_bottom_up(
                plans,
                support_ratio,
                active_gripper,
                pallet,
                box_gap,
                strict_construction_height,
            )
        normalized_plans: list[PalletPlan] = []
        for plan in plans:
            normalized = _refresh_fixed_plan_geometry(
                plan.pallet_id,
                plan.placements,
                pallet,
                support_ratio,
                box_gap,
                active_gripper,
            )
            if normalized is None:
                raise RuntimeError(
                    f"垛 {plan.pallet_id} 在最终几何刷新时校验失败。"
                )
            normalized_plans.append(normalized)
        plans = normalized_plans
        with _diagnostic_stage("transition_paths"):
            try:
                plans = assign_transition_poses(
                    plans, support_threshold=support_ratio,
                    gripper=active_gripper, settings=approach_settings,
                )
            except ApproachPathError:
                # Filling residual slots can expose a path trap after compaction.
                # Reuse complete search candidates, never an unsafe vertical pose.
                plans = []
                for fallback in sorted(candidates, key=lambda state: _final_state_score(
                        state, pallet, preferred_foundations, box_gap)):
                    _raise_if_cancelled(cancel_check)
                    refreshed = [
                        _refresh_fixed_plan_geometry(
                            index + 1, item.placements, pallet, support_ratio,
                            box_gap, active_gripper)
                        for index, item in enumerate(fallback.pallets)
                    ]
                    if any(item is None for item in refreshed):
                        continue
                    try:
                        plans = assign_transition_poses(
                            refreshed, support_threshold=support_ratio,
                            gripper=active_gripper, settings=approach_settings)
                        _diagnostic_count("transition_complete_candidate_fallback")
                        break
                    except ApproachPathError:
                        continue
                if not plans:
                    raise
        result = PackingResult(
            pallet=pallet,
            orders=order_list,
            pallets=plans,
            support_ratio_threshold=support_ratio,
            beam_width=beam_width,
            box_gap=box_gap,
            placement_mode=placement_mode,
            gripper=active_gripper,
            worker_count=effective_workers,
            runtime_seconds=time.perf_counter() - start_time,
            full_layer_coverage_threshold=full_layer_coverage_threshold,
            transition_height_factor=transition_height_factor,
            transition_horizontal_factor=transition_horizontal_factor,
            vertical_approach_clearance=vertical_approach_clearance,
            squeeze_risk_clearance=squeeze_risk_clearance,
            time_limit_seconds=time_limit_seconds,
            max_search_nodes=max_search_nodes,
            search_nodes=budget.search_nodes,
            termination_reason=termination_reason,
            sku_layer_analysis=[item.to_dict() for item in layer_analysis],
            compaction_mode=compaction_mode,
            search_strategy=search_strategy,
            strict_construction_height=strict_construction_height,
        )
        with _diagnostic_stage("final_validation"):
            errors = validate_result(result)
        if errors:
            raise RuntimeError("内部几何校验失败：\n" + "\n".join(errors[:10]))
        # Do not let later geometry cleanup undo an already certified complete
        # foundation. Reuse its paths instead of recomputing the same branch.
        if safe_foundations:
            from .repacking import _score
            from .quality import consider
            for checked in safe_foundations.values():
                result = consider(result, checked.pallets, 'certified_foundation',repair_seed=True)
        if search_strategy == "hybrid" and termination_reason == "completed":
            from .repacking import improve_result

            def repack_tick() -> None:
                _raise_if_cancelled(cancel_check)
                budget.consume(1)

            with _diagnostic_stage("group_and_tail_repack"):
                result = improve_result(result, repack_tick, include_foundations=False)
            result.search_nodes = budget.search_nodes
        if compaction_mode == "adaptive":
            # 补充重排和完整打底候选的替换都已结束后再做一次固定两步的
            # 末端紧凑化。这样不会重复计算，也不会让后续候选把贴边
            # 结果换回去；主束搜索和搜索节点数完全不受影响。
            with _diagnostic_stage("compaction"):
                result = _compact_result_transactionally(result, executor)
        with _diagnostic_stage("foundation_centering_final"):
            centered = _center_complete_ground_foundations(
                result.pallets,
                pallet,
                support_ratio,
                box_gap,
                active_gripper,
                preferred_foundations,
            )
            geometry_changed = any(
                _placement_geometry_key(before.placements)
                != _placement_geometry_key(after.placements)
                for before, after in zip(result.pallets, centered)
            )
            if geometry_changed:
                try:
                    centered_with_paths = assign_transition_poses(
                        centered,
                        support_threshold=support_ratio,
                        gripper=active_gripper,
                        settings=approach_settings,
                    )
                    candidate = replace(result, pallets=centered_with_paths)
                    if not validate_result(candidate):
                        from .quality import consider
                        result = consider(result, candidate.pallets, 'foundation_centering')
                    else:
                        _diagnostic_count(
                            "complete_foundation_centering_validation_rejected"
                        )
                except ApproachPathError:
                    _diagnostic_count(
                        "complete_foundation_centering_path_rejected"
                    )
        all_placements = [item for plan in result.pallets for item in plan.placements]
        if (search_strategy == "hybrid" and compaction_mode != "off"
                and result.termination_reason == "completed"):
            # Whole-SKU reconstruction is now one shared platform/suffix
            # transaction below, after all rigid/reseat proposals. Do not run
            # an overlapping terminal-only pass and then reconstruct it again.
            if result.termination_reason == "completed":
                from .structure_refinement import improve_structure
                with _diagnostic_stage("support_reseat_and_complete_batch"):
                    result = improve_structure(result, repack_tick)
            if result.termination_reason == "completed":
                from .planning_windows import improve_windows
                with _diagnostic_stage("adjacent_sku_and_boundary_windows"):
                    result = improve_windows(result, repack_tick)
            result.search_nodes = budget.search_nodes
            all_placements = [item for plan in result.pallets for item in plan.placements]
        # The main complete branch and later suffix/archive branches share
        # one bounded completion outlet. Exact unchanged pallets are reused.
        if compaction_mode == 'adaptive' and result.termination_reason == 'completed':
            from .candidate_completion import finish
            def structural_tick():
                _raise_if_cancelled(cancel_check)
                budget.consume(1)
            def structural_checkpoint():
                _raise_if_cancelled(cancel_check)
                budget.check()
            with _diagnostic_stage('structural_assembly_repair'):
                result=finish(result,structural_tick)
        if (search_strategy=='hybrid' and compaction_mode!='off'
                and result.termination_reason=='completed'):
            from .platform_completion import inspect_suffix_checks
            with _diagnostic_stage('shape_diverse_platform_suffix'):
                result=inspect_suffix_checks(result,repack_tick)
            result.search_nodes=budget.search_nodes
        # Search/beam merit ranks proposals, never decides the final commit.
        # Reconsider complete construction alternatives under the same policy
        # as repair candidates. No second global search is launched.
        from .quality import (normalize_result, score, score_plans, consider,
                              check_floor, QualityFloorError, VERSION, HEIGHT_MODEL, STRATEGY_VERSION, adjusted_heights)
        if result.termination_reason == 'completed':
            ranked = sorted(candidates, key=lambda state: score_plans(
                [PalletPlan(i+1,list(q.placements)) for i,q in enumerate(state.pallets)],pallet,box_gap))
            for alternate in ranked[:3]:
                _raise_if_cancelled(cancel_check)
                try:
                    budget.consume(1)
                except OptimizationBudgetExceeded as exc:
                    result=replace(result,termination_reason=exc.reason)
                    break
                proposed=[PalletPlan(i+1,list(q.placements)) for i,q in enumerate(alternate.pallets)]
                result=consider(result,proposed,'construction_archive',repair_seed=True,complete=True)
        # The new event lane consumes the final structurally completed source,
        # including archive replacements. Running it before those replacements
        # would inspect a different platform and miss a valid lower-deck event.
        if (search_strategy=='hybrid' and compaction_mode!='off'
                and result.termination_reason=='completed'):
            from .platform_completion import improve_platform_exchanges
            with _diagnostic_stage('cross_sku_platform_exchange'):
                result=improve_platform_exchanges(result,quality_tick)
            # Recheck only sources/boundaries actually invalidated by macro
            # replacement. Exact inspected scopes never rerun a full pass.
            if result.termination_reason=='completed':
                from .platform_completion import complete_pending_suffix_checks
                with _diagnostic_stage('invalidated_platform_suffix'):
                    result=complete_pending_suffix_checks(result,quality_tick)
            if result.termination_reason=='completed':
                from .platform_completion import improve_support_surfaces
                with _diagnostic_stage('independent_support_suffix'):
                    result=improve_support_surfaces(result,quality_tick)
            result.search_nodes=budget.search_nodes
        result=normalize_result(result)
        errors=validate_result(result)
        if errors:
            raise RuntimeError('统一候选最终重放失败：\n'+'\n'.join(errors[:10]))
        floor_errors=check_floor(result)
        if floor_errors:
            raise QualityFloorError('quality_floor_unmet：未找到达到结构底线的完整方案。'+str(floor_errors))
        from .runtime_identity import implementation_digest
        from pathlib import Path
        import hashlib,json
        effective=result.to_dict()
        result.quality_metadata=dict(policy_version=VERSION,admitted=True,
            strategy_version=STRATEGY_VERSION,
            geometry_metrology_version='bounded-axis-topology-v1',
            structure_height_model=HEIGHT_MODEL,
            structure_adjusted_heights_mm=adjusted_heights(result),
            decision_summary=session_summary(),
            execution_model='fixed_pose_carton_tool_transition_v1',
            floor_model='elevated_aligned_unbraced_column_v1',
            source_digest=implementation_digest(Path(__file__).resolve().parent),
            effective_settings_sha256=hashlib.sha256(json.dumps(effective['settings'],
                ensure_ascii=False,sort_keys=True,separators=(',',':')).encode('utf-8')).hexdigest(),
            effective_input_sha256=hashlib.sha256(json.dumps({k:effective[k] for k in ('pallet','orders','settings')},
                ensure_ascii=False,sort_keys=True,separators=(',',':')).encode('utf-8')).hexdigest(),
            complete_quality_key=score(result)[:-1],floor_errors=[])
        result.quality_metadata['used_height_utilization']=result.total_box_volume/max(
            EPSILON,pallet.length*pallet.width*sum(q.used_height for q in result.pallets))
        result.runtime_seconds=time.perf_counter()-start_time
        result.search_nodes=budget.search_nodes
        all_placements=[b for q in result.pallets for b in q.placements]
        realized = {rule.members: realized_foundation_layers(all_placements, rule)
                    for rule in preferred_foundations}
        for row in result.sku_layer_analysis:
            members = tuple(row.get("group_members", (row["order_id"],)))
            if members not in realized and row["max_boxes_per_layer"] > 0:
                realized[members] = realized_foundation_layers(all_placements, FoundationRule(
                    members, row["max_boxes_per_layer"], row.get("full_layers", 0),
                    row.get("foundation_priority", "none")))
            levels = realized.get(members, ())
            row["realized_complete_layers"] = sum(count for _pid, _z, count in levels)
            row["realized_levels"] = [
                {"pallet_id": pid, "z_mm": z, "complete_layers": count}
                for pid, z, count in levels]
        _raise_if_cancelled(cancel_check)
        if strict_construction_height:
            errors = validate_result(result)
            if errors:
                raise RuntimeError("严格施工高度方案最终重放失败：\n" + "\n".join(errors[:10]))
        _report_progress(progress_callback, total_boxes, 1.0)
        return result
    finally:
        if executor is not None:
            executor.shutdown(wait=True, cancel_futures=True)
        if result is not None:
            result.runtime_seconds = time.perf_counter() - start_time
            if result.quality_metadata is not None:
                result.quality_metadata['transition_selection_cache']=transition_cache_summary()
            if diagnostics is not None:
                result.planning_diagnostics = diagnostics.to_dict()
        _ACTIVE_DIAGNOSTICS.reset(diagnostics_token)
        end_session(quality_token)
        end_transition_cache(transition_cache_token)


def _search_contiguous(
    pallet: PalletSpec,
    orders: Sequence[Order],
    support_ratio: float,
    box_gap: float,
    gripper: GripperSpec,
    beam_width: int,
    progress_callback: Optional[Callable[[int, int], None]],
    cancel_check: Optional[Callable[[], bool]],
    executor: Optional[Executor],
    progress_scale: float = 1.0,
    budget: Optional[_SearchBudget] = None,
    preferred_foundation_ids: Sequence[str] = (),
    search_strategy: str = "hybrid",
    strict_construction_height: bool = False,
) -> list[_SearchState]:
    total_boxes = sum(order.quantity for order in orders)
    beam = [_SearchState((), tuple(order.quantity for order in orders))]
    for completed_order_count in range(len(orders)):
        _raise_if_cancelled(cancel_check)
        tasks = []
        for state in beam:
            for order_index, remaining in enumerate(state.remaining):
                if remaining <= 0:
                    continue
                tasks.append(
                    (
                        state,
                        tuple(orders),
                        order_index,
                        pallet,
                        support_ratio,
                        box_gap,
                        gripper,
                        True,
                        search_strategy,
                        # This beam retains regular platform templates. The
                        # independent complete baselines and transactional
                        # windows use the unrestricted top-height rule. Shape
                        # diversity stays bounded without a second beam run.
                        SeedPolicy.LAYERED if strict_construction_height else False,
                    )
                )
        if budget is not None:
            budget.consume(len(tasks))
        expanded = [
            next_state
            for states in _map_tasks(executor, _place_whole_order_task, tasks)
            for next_state in states
        ]
        if not expanded:
            raise RuntimeError("连续订单搜索未能继续，请检查输入尺寸、间隙和稳定性约束。")
        if budget is not None:
            budget.check()
        beam = _prune_beam(
            expanded,
            pallet,
            orders,
            beam_width,
            preferred_foundation_ids,
            box_gap,
        )
        _report_progress(
            progress_callback,
            total_boxes,
            progress_scale * (completed_order_count + 1) / len(orders),
        )
    return beam


def _place_whole_order_task(args) -> list[_SearchState]:
    strict_construction_height = args[9] if len(args) > 9 else False
    if len(args) == 8:
        (
            state,
            orders,
            order_index,
            pallet,
            support_ratio,
            box_gap,
            gripper,
            serial_pallets,
        ) = args
        # 私有函数旧调用约定用于既有结果回归，保持原候选行为。
        search_strategy = "legacy"
    else:
        (
            state,
            orders,
            order_index,
            pallet,
            support_ratio,
            box_gap,
            gripper,
            serial_pallets,
            search_strategy,
        ) = args[:9]

    block_completions: list[_SearchState] = []
    if search_strategy == "hybrid":
        # Existing two completion slots serve different shape families. Keep
        # the regular platform seed, and let the single/greedy slot explore
        # lower top-rule-legal landings. No additional beam or candidate slots.
        block_policy = SeedPolicy.LAYERED if strict_construction_height else False
        block_seed = _place_sku_layer_block(
            state,
            orders,
            order_index,
            pallet,
            support_ratio,
            box_gap,
            gripper,
            serial_pallets,
            block_policy,
        )
        if block_seed is not None:
            block_completions.append(
                _place_whole_order_greedily(
                    block_seed,
                    orders,
                    order_index,
                    pallet,
                    support_ratio,
                    box_gap,
                    gripper,
                    serial_pallets=serial_pallets,
                    search_strategy=search_strategy,
                    strict_construction_height=block_policy,
                )
            )
    candidates = _best_candidates_for_order(
        state,
        orders[order_index],
        pallet,
        support_ratio,
        box_gap,
        anchor_limit_override=BASELINE_ANCHORS,
        gripper=gripper,
        prefer_center_new=_prefer_center_new_pallet(state, orders, order_index),
        new_pallet_candidate_limit=2,
        search_strategy=search_strategy,
        strict_construction_height=strict_construction_height,
    )
    existing = [
        candidate
        for candidate in candidates
        if candidate.pallet_index < len(state.pallets)
        and (
            not serial_pallets
            or candidate.pallet_index == len(state.pallets) - 1
        )
    ]
    if existing:
        block_completions.append(
            _place_whole_order_greedily(
                state,
                orders,
                order_index,
                pallet,
                support_ratio,
                box_gap,
                gripper,
                serial_pallets=serial_pallets,
                search_strategy=search_strategy,
                strict_construction_height=strict_construction_height,
            )
        )
        return _unique_states(block_completions)

    variants: list[_SearchState] = list(block_completions)
    seen: set[tuple] = set()
    for first_candidate in (
        candidate
        for candidate in candidates
        if candidate.pallet_index == len(state.pallets)
    ):
        current = _place_candidate(state, first_candidate, orders, order_index)
        completed = _place_whole_order_greedily(
            current,
            orders,
            order_index,
            pallet,
            support_ratio,
            box_gap,
            gripper,
            serial_pallets=serial_pallets,
            search_strategy=search_strategy,
            strict_construction_height=strict_construction_height,
        )
        key = _state_key(completed)
        if key not in seen:
            seen.add(key)
            variants.append(completed)
    return _unique_states(variants)


def _unique_states(states: Sequence[_SearchState]) -> list[_SearchState]:
    unique: list[_SearchState] = []
    seen: set[tuple] = set()
    for state in states:
        key = _state_key(state)
        if key in seen:
            continue
        seen.add(key)
        unique.append(state)
    return unique


def _place_whole_order_greedily(
    state: _SearchState,
    orders: Sequence[Order],
    order_index: int,
    pallet: PalletSpec,
    support_ratio: float,
    box_gap: float,
    gripper: GripperSpec,
    serial_pallets: bool = False,
    search_strategy: str = "legacy",
    strict_construction_height: bool = False,
) -> _SearchState:
    current = state
    while current.remaining[order_index] > 0:
        grouped = (
            _place_sku_layer_block(
                current,
                orders,
                order_index,
                pallet,
                support_ratio,
                box_gap,
                gripper,
                serial_pallets,
                strict_construction_height,
            )
            if search_strategy == "hybrid"
            else _place_translated_mixed_layer(
                current,
                orders,
                order_index,
                pallet,
                support_ratio,
                box_gap,
                gripper,
                serial_pallets,
                strict_construction_height,
            )
        )
        if grouped is not None:
            current = grouped
            continue
        candidates = _best_candidates_for_order(
            current,
            orders[order_index],
            pallet,
            support_ratio,
            box_gap,
            anchor_limit_override=BASELINE_ANCHORS,
            gripper=gripper,
            prefer_center_new=_prefer_center_new_pallet(
                current, orders, order_index
            ),
            search_strategy=search_strategy,
            strict_construction_height=strict_construction_height,
        )
        existing = [
            candidate
            for candidate in candidates
            if candidate.pallet_index < len(current.pallets)
            and (
                not serial_pallets
                or candidate.pallet_index == len(current.pallets) - 1
            )
        ]
        chosen = min(existing, key=lambda item: item.local_score) if existing else candidates[-1]
        current = _place_candidate(current, chosen, orders, order_index)
    return current


def _place_sku_layer_block(
    state: _SearchState,
    orders: Sequence[Order],
    order_index: int,
    pallet: PalletSpec,
    support_threshold: float,
    box_gap: float,
    gripper: GripperSpec,
    serial_pallets: bool,
    strict_construction_height: bool = False,
) -> Optional[_SearchState]:
    hits_before = _place_sku_layer_block_cached.cache_info().hits
    result = _place_sku_layer_block_cached(
        state,
        tuple(orders),
        order_index,
        pallet,
        support_threshold,
        box_gap,
        gripper,
        serial_pallets,
        strict_construction_height,
    )
    if _place_sku_layer_block_cached.cache_info().hits > hits_before:
        _diagnostic_count("sku_block_cache_hits")
    return result


@lru_cache(maxsize=4096)
def _place_sku_layer_block_cached(
    state: _SearchState,
    orders: tuple[Order, ...],
    order_index: int,
    pallet: PalletSpec,
    support_threshold: float,
    box_gap: float,
    gripper: GripperSpec,
    serial_pallets: bool,
    strict_construction_height: bool = False,
) -> Optional[_SearchState]:
    """把同一SKU的稠密层/尾块作为一个候选整体校验和提交。"""
    remaining = state.remaining[order_index]
    if remaining < 2:
        return None
    order = orders[order_index]
    patterns = generate_sku_layer_blocks(
        pallet,
        order,
        box_gap=box_gap,
        max_boxes=remaining,
        limit=SKU_BLOCK_PATTERN_LIMIT,
    )
    _diagnostic_count("sku_block_patterns_generated", len(patterns))
    if not patterns:
        return None

    def collect_for_pallet(
        pallet_index: int,
        search_pallet: _SearchPallet,
    ) -> list[tuple[tuple, _SearchState]]:
        solutions: list[tuple[tuple, _SearchState]] = []
        from .residual_space import space_fitting_blocks
        positioned = [(pattern, None) for pattern in patterns]
        positioned.extend((pattern, (x, y)) for pattern, x, y, _z in
                          space_fitting_blocks(pallet, order, search_pallet.placements,
                                               box_gap, remaining))
        for pattern, fixed_offset in positioned:
            pattern_positions = tuple(
                (slot.x, slot.y, slot.rotation_z_deg) for slot in pattern.slots
            )
            translation_x = _layer_pattern_translations(
                pallet.length - pattern.span_length,
                (),
                box_gap,
            )
            translation_y = _layer_pattern_translations(
                pallet.width - pattern.span_width,
                (),
                box_gap,
            )
            translations = {
                (offset_x, offset_y)
                for offset_x in translation_x
                for offset_y in translation_y
            }
            if fixed_offset is None:
                translations.update(
                    _projection_extreme_points(
                        search_pallet.placements,
                        pattern.span_length,
                        pattern.span_width,
                        pallet,
                        box_gap,
                    )
                )
            else:
                translations = {fixed_offset}
            ranked_translations = sorted(
                translations,
                key=lambda item: (
                    -_remaining_sku_strip_capacity(
                        state,
                        orders,
                        order_index,
                        pallet,
                        item[0],
                        item[1],
                        pattern.span_length,
                        pattern.span_width,
                        box_gap,
                    ),
                    abs(
                        item[0]
                        + pattern.span_length / 2.0
                        - pallet.length / 2.0
                    )
                    + abs(
                        item[1]
                        + pattern.span_width / 2.0
                        - pallet.width / 2.0
                    ),
                    item[0] + item[1],
                    item[1],
                    item[0],
                ),
            )[:SKU_BLOCK_TRANSLATION_LIMIT]
            for offset_x, offset_y in ranked_translations:
                candidates = _validate_group_pattern(
                    pallet_index,
                    search_pallet,
                    pallet,
                    order,
                    pattern_positions,
                    offset_x,
                    offset_y,
                    support_threshold,
                    box_gap,
                    gripper,
                    search_pallet.geometry,
                    strict_construction_height,
                )
                if not candidates:
                    continue
                prospective = state
                for candidate in candidates:
                    prospective = _place_candidate(
                        prospective, candidate, orders, order_index
                    )
                placements = prospective.pallets[pallet_index].placements
                group_top = max(item.z + item.height for item in candidates)
                height_increase = max(
                    0.0, group_top - search_pallet.used_height
                )
                minimum_support = min(item.support_ratio for item in candidates)
                average_support = sum(
                    item.support_ratio for item in candidates
                ) / len(candidates)
                inherited_pattern = [
                    item
                    for item in search_pallet.placements
                    if item.order_id == order.order_id
                    and any(
                        abs(item.top - candidate.z) <= EPSILON
                        for candidate in candidates
                    )
                ]
                same_column_ratio = (
                    sum(
                        any(
                            abs(item.x - candidate.x) <= EPSILON
                            and abs(item.y - candidate.y) <= EPSILON
                            and item.rotation_z_deg == candidate.rotation_z_deg
                            for item in inherited_pattern
                        )
                        for candidate in candidates
                    )
                    / len(candidates)
                    if inherited_pattern
                    else 0.0
                )
                if len({item.rotation_z_deg for item in candidates}) <= 1:
                    same_column_ratio = 0.0
                severe_risk = max(
                    max(0.0, item.robot_access_risk - ROBOT_ACCESS_SAFE_RISK)
                    for item in candidates
                )
                future_strip_capacity = _remaining_sku_strip_capacity(
                    state,
                    orders,
                    order_index,
                    pallet,
                    offset_x,
                    offset_y,
                    pattern.span_length,
                    pattern.span_width,
                    box_gap,
                )
                score = (
                    _candidate_height_priority(
                        height_increase, search_pallet.used_height, pallet
                    ),
                    round(severe_risk, 6),
                    -len(candidates),
                    -future_strip_capacity,
                    round(same_column_ratio, 6),
                    round(
                        abs(
                            offset_x
                            - (pallet.length - pattern.span_length) / 2.0
                        )
                        / max(pallet.length, EPSILON)
                        + abs(
                            offset_y
                            - (pallet.width - pattern.span_width) / 2.0
                        )
                        / max(pallet.width, EPSILON),
                        8,
                    ),
                    round(_central_axis_void_score(placements, pallet), 8),
                    round(_slab_internal_void_score(placements, pallet, box_gap), 8),
                    -round(minimum_support, 6),
                    -round(average_support, 6),
                    -round(pattern.block_fill_ratio, 8),
                    round(offset_x + offset_y, 6),
                    round(offset_y, 6),
                    round(offset_x, 6),
                    pattern.kind,
                )
                solutions.append((score, prospective))
                _diagnostic_count("sku_block_candidates_accepted")
        return solutions

    if state.pallets:
        pallet_indexes: Iterable[int]
        if serial_pallets:
            pallet_indexes = range(len(state.pallets) - 1, len(state.pallets))
        else:
            pallet_indexes = range(len(state.pallets))
        existing_solutions = [
            solution
            for pallet_index in pallet_indexes
            for solution in collect_for_pallet(
                pallet_index, state.pallets[pallet_index]
            )
        ]
        if existing_solutions:
            _diagnostic_count("sku_blocks_committed")
            return min(existing_solutions, key=lambda item: item[0])[1]

        # A failed equal-height block is not evidence that the pallet is full.
        # Let the caller consume valid single positions before opening a pallet.
        singles = _best_candidates_for_order(
            state, order, pallet, support_threshold, box_gap,
            anchor_limit_override=BASELINE_ANCHORS, gripper=gripper,
            search_strategy="hybrid",
            strict_construction_height=strict_construction_height,
        )
        if any(
            item.pallet_index < len(state.pallets)
            and (not serial_pallets or item.pallet_index == len(state.pallets) - 1)
            for item in singles
        ):
            _diagnostic_count("new_pallet_deferred_for_single")
            return None

    new_pallet_index = len(state.pallets)
    new_solutions = collect_for_pallet(new_pallet_index, _SearchPallet())
    if not new_solutions:
        return None
    _diagnostic_count("sku_blocks_committed")
    return min(new_solutions, key=lambda item: item[0])[1]


def _remaining_sku_strip_capacity(
    state: _SearchState,
    orders: Sequence[Order],
    current_order_index: int,
    pallet: PalletSpec,
    offset_x: float,
    offset_y: float,
    span_length: float,
    span_width: float,
    box_gap: float,
) -> int:
    return _remaining_sku_strip_capacity_cached(
        state.remaining, tuple(orders), current_order_index, pallet,
        offset_x, offset_y, span_length, span_width, box_gap)


@lru_cache(maxsize=8192)
def _remaining_sku_strip_capacity_cached(
    remaining: tuple[int, ...],
    orders: tuple[Order, ...],
    current_order_index: int,
    pallet: PalletSpec,
    offset_x: float,
    offset_y: float,
    span_length: float,
    span_width: float,
    box_gap: float,
) -> int:
    """估计层块四周连续余料带可容纳的后续SKU箱数。"""
    strip_widths = (
        max(0.0, offset_x - box_gap),
        max(0.0, pallet.length - offset_x - span_length - box_gap),
    )
    strip_depths = (
        max(0.0, offset_y - box_gap),
        max(0.0, pallet.width - offset_y - span_width - box_gap),
    )
    total = 0
    for index, order in enumerate(orders):
        if index == current_order_index or remaining[index] <= 0:
            continue
        best = 0
        for length, width, _height, _rotation in order.orientations():
            for strip_width in strip_widths:
                if length <= strip_width + EPSILON:
                    best = max(
                        best,
                        math.floor(
                            (pallet.width + box_gap + EPSILON)
                            / (width + box_gap)
                        ),
                    )
            for strip_depth in strip_depths:
                if width <= strip_depth + EPSILON:
                    best = max(
                        best,
                        math.floor(
                            (pallet.length + box_gap + EPSILON)
                            / (length + box_gap)
                        ),
                    )
        total += min(remaining[index], best)
    return total


def _place_translated_mixed_layer(
    state: _SearchState,
    orders: Sequence[Order],
    order_index: int,
    pallet: PalletSpec,
    support_threshold: float,
    box_gap: float,
    gripper: GripperSpec,
    serial_pallets: bool,
    strict_construction_height: bool = False,
) -> Optional[_SearchState]:
    """Jointly place a complete dense mixed-orientation layer.

    The old heuristic only scored the first box against an origin-anchored
    template.  On an offset support deck that made the template invisible and
    four locally good boxes could leave a gap just smaller than the fifth box.
    This routine translates the *whole* template first, validates every box at
    one landing height, and only then commits any placement.
    """
    remaining = state.remaining[order_index]
    if remaining < 2 or not state.pallets:
        return None
    order = orders[order_index]
    if any(
        item.order_id == order.order_id
        for search_pallet in state.pallets
        for item in search_pallet.placements
    ):
        return None
    patterns = _mixed_layer_pattern_groups(
        pallet, order.length, order.width, box_gap
    )
    patterns = [pattern for pattern in patterns if len(pattern) == remaining]
    if not patterns:
        return None

    pallet_indexes = range(len(state.pallets))
    if serial_pallets:
        pallet_indexes = range(len(state.pallets) - 1, len(state.pallets))
    solutions: list[tuple[tuple, _SearchState]] = []
    for pallet_index in pallet_indexes:
        search_pallet = state.pallets[pallet_index]
        geometry = tuple(
            (item.x, item.right, item.y, item.front, item.z, item.top)
            for item in search_pallet.placements
        )
        for pattern in patterns:
            pattern_right = max(
                x + (order.length if rotation == 0 else order.width)
                for x, _y, rotation in pattern
            )
            pattern_front = max(
                y + (order.width if rotation == 0 else order.length)
                for _x, y, rotation in pattern
            )
            translation_x = _layer_pattern_translations(
                pallet.length - pattern_right,
                (item.x for item in search_pallet.placements),
                box_gap,
            )
            translation_y = _layer_pattern_translations(
                pallet.width - pattern_front,
                (item.y for item in search_pallet.placements),
                box_gap,
            )
            for offset_x in translation_x:
                for offset_y in translation_y:
                    candidates = _validate_group_pattern(
                        pallet_index,
                        search_pallet,
                        pallet,
                        order,
                        pattern,
                        offset_x,
                        offset_y,
                        support_threshold,
                        box_gap,
                        gripper,
                        geometry,
                        strict_construction_height,
                    )
                    if not candidates:
                        continue
                    prospective = state
                    for candidate in candidates:
                        prospective = _place_candidate(
                            prospective, candidate, orders, order_index
                        )
                    placements = prospective.pallets[pallet_index].placements
                    minimum_support = min(item.support_ratio for item in candidates)
                    average_support = sum(item.support_ratio for item in candidates) / len(
                        candidates
                    )
                    group_top = max(item.z + item.height for item in candidates)
                    height_increase = max(0.0, group_top - search_pallet.used_height)
                    inherited_pattern = [
                        item
                        for item in search_pallet.placements
                        if item.order_id == order.order_id
                        and any(abs(item.top - candidate.z) <= EPSILON for candidate in candidates)
                    ]
                    same_column_ratio = (
                        sum(
                            any(
                                abs(item.x - candidate.x) <= EPSILON
                                and abs(item.y - candidate.y) <= EPSILON
                                and item.rotation_z_deg == candidate.rotation_z_deg
                                for item in inherited_pattern
                            )
                            for candidate in candidates
                        )
                        / len(candidates)
                        if inherited_pattern
                        else 0.0
                    )
                    score = (
                        _candidate_height_priority(
                            height_increase, search_pallet.used_height, pallet
                        ),
                        round(
                            max(
                                max(0.0, item.robot_access_risk - ROBOT_ACCESS_SAFE_RISK)
                                for item in candidates
                            ),
                            6,
                        ),
                        round(same_column_ratio, 6),
                        round(_central_axis_void_score(placements, pallet), 8),
                        round(_slab_internal_void_score(placements, pallet, box_gap), 8),
                        -len(candidates),
                        -round(minimum_support, 6),
                        -round(average_support, 6),
                        round(offset_x + offset_y, 6),
                        round(offset_y, 6),
                        round(offset_x, 6),
                        tuple(rotation for _x, _y, rotation in pattern),
                    )
                    solutions.append((score, prospective))
    return min(solutions, key=lambda item: item[0])[1] if solutions else None


def _layer_pattern_translations(
    slack: float, support_edges: Iterable[float], box_gap: float
) -> list[float]:
    if slack < -EPSILON:
        return []
    center = max(0.0, slack) / 2.0
    values = {0.0, max(0.0, slack), center}
    for adjustment in (-box_gap, -box_gap / 2.0, box_gap / 2.0, box_gap):
        shifted = center + adjustment
        if -EPSILON <= shifted <= slack + EPSILON:
            values.add(min(max(0.0, shifted), max(0.0, slack)))
    # Support decks are commonly offset from the pallet edge.  Keeping their
    # phases available lets a dense layer trade a little support at both outer
    # boxes instead of losing an entire box in the middle.
    for edge in support_edges:
        if -EPSILON <= edge <= slack + EPSILON:
            values.add(min(max(0.0, edge), max(0.0, slack)))
    return sorted(round(value, 6) for value in values)


def _validate_group_pattern(
    pallet_index: int,
    search_pallet: _SearchPallet,
    pallet: PalletSpec,
    order: Order,
    pattern: Sequence[tuple[float, float, int]],
    offset_x: float,
    offset_y: float,
    support_threshold: float,
    box_gap: float,
    gripper: GripperSpec,
    geometry: Sequence[tuple[float, float, float, float, float, float]],
    strict_construction_height: bool = False,
) -> list[_Candidate]:
    positioned: list[tuple[float, float, float, float, int]] = []
    landing_levels: list[float] = []
    for pattern_x, pattern_y, rotation in pattern:
        length, width = (
            (order.length, order.width)
            if rotation == 0
            else (order.width, order.length)
        )
        x, y = pattern_x + offset_x, pattern_y + offset_y
        if x < -EPSILON or y < -EPSILON:
            _diagnostic_count("group_pattern_rejected_bounds")
            return []
        if x + length > pallet.length + EPSILON or y + width > pallet.width + EPSILON:
            _diagnostic_count("group_pattern_rejected_bounds")
            return []
        landing_levels.append(
            _landing_height(x, x + length, y, y + width, geometry)
        )
        positioned.append((x, y, length, width, rotation))
    if max(landing_levels) - min(landing_levels) > EPSILON:
        _diagnostic_count("group_pattern_rejected_uneven_landing")
        return []
    z = landing_levels[0]
    if not allows_landing(z, order.height, search_pallet, strict_construction_height):
        _diagnostic_count("group_pattern_rejected_construction_height")
        return []
    if z + order.height > pallet.max_height + EPSILON:
        _diagnostic_count("group_pattern_rejected_height")
        return []

    candidates: list[_Candidate] = []
    for x, y, length, width, rotation in positioned:
        right, front, top = x + length, y + width, z + order.height
        if any(
            z < placed_top - EPSILON
            and top > placed_z + EPSILON
            and not _horizontal_gap_ok(
                x,
                right,
                y,
                front,
                placed_x,
                placed_right,
                placed_y,
                placed_front,
                box_gap,
            )
            for placed_x, placed_right, placed_y, placed_front, placed_z, placed_top in geometry
        ):
            _diagnostic_count("group_pattern_rejected_collision")
            return []
        support, _center_supported = _calculate_support_from_geometry(
            x, y, z, length, width, geometry
        )
        if support + EPSILON < support_threshold:
            _diagnostic_count("group_pattern_rejected_support")
            return []
        tool_length, tool_width = gripper.oriented_size(rotation)
        envelope_length = max(length, tool_length + 2.0 * gripper.clearance)
        envelope_width = max(width, tool_width + 2.0 * gripper.clearance)
        envelope_x = x + length / 2.0 - envelope_length / 2.0
        envelope_y = y + width / 2.0 - envelope_width / 2.0
        minimum_tool_z = top + gripper.contact_height
        if any(
            placed_top > minimum_tool_z + EPSILON
            and envelope_x < placed_right - EPSILON
            and envelope_x + envelope_length > placed_x + EPSILON
            and envelope_y < placed_front - EPSILON
            and envelope_y + envelope_width > placed_y + EPSILON
            for placed_x, placed_right, placed_y, placed_front, _placed_z, placed_top in geometry
        ):
            _diagnostic_count("group_pattern_rejected_gripper")
            return []
        risk = _robot_body_access_risk_from_envelope(
            search_pallet.placements,
            envelope_x,
            envelope_y,
            envelope_length,
            envelope_width,
            minimum_tool_z,
            gripper,
        )
        candidates.append(
            _Candidate(
                pallet_index=pallet_index,
                x=x,
                y=y,
                z=z,
                length=length,
                width=width,
                height=order.height,
                rotation_z_deg=rotation,
                support_ratio=support,
                interlock_score=_candidate_interlock_score(
                    search_pallet.placements,
                    order.order_id,
                    x,
                    y,
                    z,
                    length,
                    width,
                    rotation,
                ),
                robot_access_risk=risk,
                local_score=(),
            )
        )
    _diagnostic_count("group_pattern_accepted")
    return sorted(candidates, key=lambda item: (item.y, item.x, item.rotation_z_deg))


def _prefer_center_new_pallet(
    state: _SearchState,
    orders: Sequence[Order],
    order_index: int,
) -> bool:
    return False


def _reschedule_contiguous_plans_bottom_up(
    plans: Sequence[PalletPlan],
    support_threshold: float,
    gripper: GripperSpec,
    pallet: Optional[PalletSpec] = None,
    box_gap: float = 10.0,
    strict_construction_height: bool = False,
) -> list[PalletPlan]:
    """固定几何不变，按支撑依赖把独立订单块尽量提前到较低层执行。"""
    original = [
        PalletPlan(plan.pallet_id, list(sorted(plan.placements, key=lambda item: item.sequence)))
        for plan in plans
    ]
    candidate: list[PalletPlan] = []
    for plan in original:
        reordered = _reschedule_pallet_order_blocks(
            plan,
            support_threshold,
            gripper,
            pallet,
            box_gap,
            strict_construction_height,
        )
        if reordered is None:
            return original
        candidate.append(reordered)

    if _max_delivery_runs(
        _SearchState(
            tuple(_SearchPallet(tuple(plan.placements)) for plan in candidate),
            (),
        )
    ) > 1:
        return original
    if _plans_construction_score(candidate) >= _plans_construction_score(original):
        return original
    return candidate


def _reschedule_pallet_order_blocks(
    plan: PalletPlan,
    support_threshold: float,
    gripper: GripperSpec,
    pallet: Optional[PalletSpec] = None,
    box_gap: float = 10.0,
    strict_construction_height: bool = False,
) -> Optional[PalletPlan]:
    groups: dict[str, list[Placement]] = {}
    for placement in sorted(plan.placements, key=lambda item: item.sequence):
        groups.setdefault(placement.order_id, []).append(placement)
    if len(groups) <= 1:
        refreshed = _schedule_order_block(
            [],
            next(iter(groups.values()), []),
            support_threshold,
            gripper,
            pallet,
            box_gap,
            strict_construction_height,
        )
        return PalletPlan(plan.pallet_id, refreshed) if refreshed is not None else None

    dependencies: dict[str, set[str]] = {order_id: set() for order_id in groups}
    all_placements = [placement for values in groups.values() for placement in values]
    for placement in all_placements:
        if placement.z <= EPSILON:
            continue
        for support in all_placements:
            if support.order_id == placement.order_id:
                continue
            if abs(support.top - placement.z) <= EPSILON and _footprints_overlap(
                support, placement
            ):
                dependencies[placement.order_id].add(support.order_id)

    original_first_sequence = {
        order_id: min(item.sequence for item in placements)
        for order_id, placements in groups.items()
    }

    def search(
        scheduled: list[Placement],
        remaining: frozenset[str],
    ) -> Optional[list[Placement]]:
        if not remaining:
            return scheduled
        ready = sorted(
            (
                order_id
                for order_id in remaining
                if not (dependencies[order_id] & remaining)
            ),
            key=lambda order_id: (
                min(item.z for item in groups[order_id]),
                max(item.top for item in groups[order_id]),
                original_first_sequence[order_id],
                order_id,
            ),
        )
        for order_id in ready:
            next_schedule = _schedule_order_block(
                scheduled,
                groups[order_id],
                support_threshold,
                gripper,
                pallet,
                box_gap,
                strict_construction_height,
            )
            if next_schedule is None:
                continue
            completed = search(next_schedule, remaining - {order_id})
            if completed is not None:
                return completed
        return None

    scheduled = search([], frozenset(groups))
    return PalletPlan(plan.pallet_id, scheduled) if scheduled is not None else None


def _schedule_order_block(
    already_scheduled: Sequence[Placement],
    block: Sequence[Placement],
    support_threshold: float,
    gripper: GripperSpec,
    pallet: Optional[PalletSpec] = None,
    box_gap: float = 10.0,
    strict_construction_height: bool = False,
) -> Optional[list[Placement]]:
    scheduled = list(already_scheduled)
    remaining = list(block)
    frontier = ConstructionFrontier.from_placements(scheduled) if strict_construction_height else None
    while remaining:
        viable: list[tuple[Placement, float]] = []
        for placement in remaining:
            if frontier is not None and not frontier.allows(placement.top):
                continue
            support, _center_supported = calculate_support(
                placement.x,
                placement.y,
                placement.z,
                placement.length,
                placement.width,
                scheduled,
            )
            if (
                support + EPSILON >= support_threshold
                and gripper_path_is_clear(placement, scheduled, gripper)
            ):
                viable.append((placement, support))
        if not viable:
            return None
        placement, support = min(
            viable,
            key=lambda item: (
                item[0].z,
                item[0].top,
                math.hypot(item[0].top_center[0], item[0].top_center[1]),
                _placement_insertion_restraint_score(
                    item[0], scheduled, pallet, box_gap
                )
                if len(remaining) <= 2
                else 0.0,
                item[0].y,
                item[0].x,
                item[0].rotation_z_deg,
                item[0].sequence,
            ),
        )
        refreshed = replace(
            placement,
            sequence=len(scheduled) + 1,
            support_ratio=support,
            load_path_support_ratio=calculate_load_path_support(
                placement.x,
                placement.y,
                placement.z,
                placement.length,
                placement.width,
                scheduled,
            ),
            interlock_score=_candidate_interlock_score(
                scheduled,
                placement.order_id,
                placement.x,
                placement.y,
                placement.z,
                placement.length,
                placement.width,
                placement.rotation_z_deg,
            ),
            robot_access_risk=_robot_body_access_risk(
                placement, scheduled, gripper
            ),
        )
        if frontier is not None:
            frontier.add(refreshed.z, refreshed.top)
        scheduled.append(refreshed)
        remaining.remove(placement)
    return scheduled


def _placement_insertion_restraint_score(
    placement: Placement,
    scheduled: Sequence[Placement],
    pallet: Optional[PalletSpec],
    box_gap: float,
) -> float:
    """Prefer the ready tail box that is already best laterally restrained."""
    if pallet is None or not scheduled:
        return 0.0
    return sum(
        (
            _directional_face_gap(
                placement, scheduled, "negative_x", pallet.length, box_gap
            ),
            _directional_face_gap(
                placement, scheduled, "positive_x", pallet.length, box_gap
            ),
            _directional_face_gap(
                placement, scheduled, "negative_y", pallet.width, box_gap
            ),
            _directional_face_gap(
                placement, scheduled, "positive_y", pallet.width, box_gap
            ),
        )
    )


def _footprints_overlap(first: Placement, second: Placement) -> bool:
    return (
        min(first.right, second.right) - max(first.x, second.x) > EPSILON
        and min(first.front, second.front) - max(first.y, second.y) > EPSILON
    )


def _compact_plans_adaptively(
    plans: Sequence[PalletPlan],
    pallet: PalletSpec,
    support_threshold: float,
    box_gap: float,
    gripper: GripperSpec,
    executor: Optional[Executor] = None,
    accept_candidate: Optional[Callable[[PalletPlan, PalletPlan], PalletPlan]] = None,
) -> list[PalletPlan]:
    """只对上部存在明显孤立间隙的垛执行少量刚性推靠。"""
    selected: list[PalletPlan] = []
    threshold = max(2.0 * box_gap, 25.0) / max(
        math.hypot(pallet.length, pallet.width), EPSILON
    )
    for plan in plans:
        def commit(before: PalletPlan, candidate: PalletPlan) -> PalletPlan:
            if _placement_geometry_key(before.placements) == _placement_geometry_key(candidate.placements):
                return before
            if _compaction_improvement_reason(before, candidate, pallet, box_gap) is None:
                return before
            return accept_candidate(before, candidate) if accept_candidate else candidate

        # Close an exact, already-visible face target before the two generic
        # moves are spent elsewhere.  Repeating this after the generic pass
        # keeps the established cleanup behaviour while removing its path
        # dependence (for example a neighbour moving 15 mm first).
        plan = commit(plan, _close_one_near_lateral_face_gap(
            plan,
            pallet,
            support_threshold,
            box_gap,
            gripper,
        ))
        before_corner = plan
        plan = commit(plan, _close_ground_corner_pocket(
            plan,
            pallet,
            support_threshold,
            box_gap,
            gripper,
        ))
        protected_corner = (
            plan
            if _ground_face_contact_count(plan.placements, box_gap)
            > _ground_face_contact_count(before_corner.placements, box_gap)
            else None
        )
        for _ in range(MIXED_LAYER_ALIGNMENT_MOVES):
            aligned = _align_mixed_orientation_layers(
                plan, pallet, support_threshold, box_gap, gripper, max_moves=1,
            )
            accepted = commit(plan, aligned)
            if accepted is plan:
                break
            plan = accepted
        plan = commit(plan, _center_upper_groups(
            plan, pallet, support_threshold, box_gap, gripper,
        ))
        state = _SearchState((_SearchPallet(tuple(plan.placements)),), ())
        maximum_upper_gap = _state_upper_cluster_score(state, pallet)[0]
        slab_internal_void = _slab_internal_void_score(plan.placements, pallet, box_gap)
        if (
            maximum_upper_gap <= threshold + EPSILON
            and slab_internal_void <= ADAPTIVE_SLAB_VOID_TRIGGER + EPSILON
        ):
            _diagnostic_count("compaction_skipped_pallets")
            selected.append(plan)
            continue
        _diagnostic_count("compaction_selected_pallets")
        for _ in range(ADAPTIVE_COMPACTION_MOVES):
            compacted = _compact_plans_for_wrap(
                [plan], pallet, support_threshold, box_gap, gripper,
                max_moves=1, run_cleanup=False, run_void_tightening=False,
            )[0]
            accepted = commit(plan, compacted)
            if accepted is plan:
                break
            plan = accepted
        final_plan = commit(plan, _close_one_near_lateral_face_gap(
            plan,
            pallet,
            support_threshold,
            box_gap,
            gripper,
        ))
        if protected_corner is not None:
            protected_risk = _state_robot_risk_score(
                _SearchState((_SearchPallet(tuple(protected_corner.placements)),), ())
            )
            final_risk = _state_robot_risk_score(
                _SearchState((_SearchPallet(tuple(final_plan.placements)),), ())
            )
            if not _strict_local_active() and final_risk[:2] > protected_risk[:2]:
                final_plan = protected_corner
                _diagnostic_count("corner_closure_protected_from_risk_regression")
        selected.append(final_plan)
    return selected


def _compaction_improvement_reason(before, after, pallet, box_gap):
    """Shared complete-plan merit; hard geometry/paths are certified at commit."""
    from .quality import improves_plan
    if Counter((b.order_id,b.box_index) for b in before.placements) != Counter(
            (b.order_id,b.box_index) for b in after.placements):
        return None
    return "unified_complete_quality" if improves_plan(before,after,pallet,box_gap) else None


def _compact_result_transactionally(
    reference: PackingResult, executor: Optional[Executor] = None,
) -> PackingResult:
    with _strict_local_refinement(reference.strict_construction_height):
        return _compact_result_transactionally_impl(reference, executor)


def _compact_result_transactionally_impl(reference, executor=None):
    from .quality import consider
    current=reference
    indices={q.pallet_id:i for i,q in enumerate(reference.pallets)}
    def accept(before,candidate):
        nonlocal current
        index=indices[before.pallet_id]
        plans=list(current.pallets)
        plans[index]=candidate
        updated=consider(current,plans,"compaction")
        if updated is current:
            return before
        current=updated
        _diagnostic_count("compaction_commit_unified_complete_quality")
        return current.pallets[index]
    _compact_plans_adaptively(reference.pallets,reference.pallet,
        reference.support_ratio_threshold,reference.box_gap,reference.gripper,
        executor=executor,accept_candidate=accept)
    return current


def _select_independent_plan_improvements(reference,candidates):
    """Cheap common merit screen, never a second physical/path certificate."""
    from .quality import score
    if len(candidates)!=len(reference.pallets):
        raise ValueError("自适应紧凑化返回的托盘数量不一致。")
    current=reference
    for index,plan in enumerate(candidates):
        plans=list(current.pallets)
        plans[index]=plan
        proposed=replace(current,pallets=plans)
        if score(proposed)<score(current):
            current=proposed
    return current.pallets


def _ground_face_contact_count(
    placements: Sequence[Placement], box_gap: float
) -> int:
    """Count real X/Y face contacts between distinct ground cartons."""
    bottom = [item for item in placements if item.z <= EPSILON]
    contacts = 0
    for index, first in enumerate(bottom):
        for second in bottom[index + 1 :]:
            overlap_x = min(first.right, second.right) - max(first.x, second.x)
            overlap_y = min(first.front, second.front) - max(first.y, second.y)
            x_gap = max(0.0, second.x - first.right, first.x - second.right)
            y_gap = max(0.0, second.y - first.front, first.y - second.front)
            contacts += int(x_gap <= box_gap + EPSILON and overlap_y > EPSILON)
            contacts += int(y_gap <= box_gap + EPSILON and overlap_x > EPSILON)
    return contacts


def _is_bounded_corner_improvement(
    reference: PalletPlan,
    candidate: PalletPlan,
    pallet: PalletSpec,
    box_gap: float,
) -> bool:
    """Allow a validated corner closure to cross a soft sequencing tie-break.

    A short ground stack may need to be placed before a taller neighbouring
    foundation so its oblique approach stays open.  That deliberate batch
    order has a backfill score, even though it removes two exposed ground gaps.
    This exception is deliberately narrow: no severe access risk, no height
    increase, at least one new ground face contact and a material slab-void
    reduction are all required.
    """
    before_risk = _state_robot_risk_score(
        _SearchState((_SearchPallet(tuple(reference.placements)),), ())
    )
    after_risk = _state_robot_risk_score(
        _SearchState((_SearchPallet(tuple(candidate.placements)),), ())
    )
    return (
        candidate.used_height <= reference.used_height + EPSILON
        and (_strict_local_active() or (
            after_risk[0] <= before_risk[0] + EPSILON
            and after_risk[1] <= before_risk[1] + EPSILON
            and after_risk[2] <= ROBOT_ACCESS_SAFE_RISK + EPSILON))
        and _ground_face_contact_count(candidate.placements, box_gap)
        > _ground_face_contact_count(reference.placements, box_gap)
        and _slab_internal_void_score(candidate.placements, pallet, box_gap)
        <= _slab_internal_void_score(reference.placements, pallet, box_gap)
        - MIN_CORNER_POCKET_VOID_GAIN
    )


def _center_upper_groups(
    plan: PalletPlan,
    pallet: PalletSpec,
    support_threshold: float,
    box_gap: float,
    gripper: GripperSpec,
) -> PalletPlan:
    """Try bounded analytical X/Y/XY centres of complete upper Z suffixes.

    Moving all boxes above a cut preserves their internal geometry, including
    cross-SKU descendants. Only the support interface and external obstacles
    can change. The normal commit callback still replays the whole real path.
    """
    original_balance = _upper_balance_score(plan.placements, pallet)
    if original_balance[0] <= EPSILON:
        return plan
    best = plan
    best_score = _wrap_plan_score(plan, pallet, box_gap)
    seen: set[tuple] = set()
    levels = sorted({item.z for item in plan.placements if item.z > EPSILON})
    for level in levels:
        members = [item for item in plan.placements if item.z >= level - EPSILON]
        if len(members) < 2:
            continue
        dx = round((pallet.length - min(b.x for b in members)
                    - max(b.right for b in members)) / 2.0, 6)
        dy = round((pallet.width - min(b.y for b in members)
                    - max(b.front for b in members)) / 2.0, 6)
        for offset_x, offset_y in ((dx, dy), (dx, 0.0), (0.0, dy)):
            if abs(offset_x) + abs(offset_y) <= EPSILON:
                continue
            key = (level, offset_x, offset_y)
            if key in seen:
                continue
            if len(seen) >= UPPER_CENTER_CANDIDATE_LIMIT:
                return best
            seen.add(key)
            shifted = [replace(item, x=round(item.x + offset_x, 6),
                               y=round(item.y + offset_y, 6), transition_pose_value=None)
                       if item.z >= level - EPSILON else item for item in plan.placements]
            if _upper_balance_score(shifted, pallet) >= original_balance:
                continue
            _diagnostic_count("upper_center_candidates_replayed")
            candidate = _refresh_fixed_plan_geometry(plan.pallet_id, shifted, pallet,
                support_threshold, box_gap, gripper)
            if candidate is None:
                continue
            # These additional centring candidates are deliberately conservative:
            # do not undo a just-established support alignment to chase a centre.
            old = {(b.order_id, b.box_index): b for b in plan.placements}
            if any(b.support_ratio < old[b.order_id, b.box_index].support_ratio - MIXED_LAYER_SUPPORT_COMPARE_TOLERANCE
                   or b.load_path_support_ratio < old[b.order_id, b.box_index].load_path_support_ratio - MIXED_LAYER_SUPPORT_COMPARE_TOLERANCE
                   for b in candidate.placements):
                continue
            reason = _compaction_improvement_reason(plan, candidate, pallet, box_gap)
            if reason is None:
                continue
            score = _wrap_plan_score(candidate, pallet, box_gap)
            if score < best_score:
                best, best_score = candidate, score
    return best


def _align_mixed_orientation_layers(
    plan: PalletPlan,
    pallet: PalletSpec,
    support_threshold: float,
    box_gap: float,
    gripper: GripperSpec,
    max_moves: int = MIXED_LAYER_ALIGNMENT_MOVES,
) -> PalletPlan:
    """Align bounded same-SKU layers, with either uniform or mixed rotations.

    Only analytical offsets already exposed by lower support faces are tried.
    Try moving the layer alone or together with its dependent cartons, sharing
    the same 16-candidate bound. Full geometry replay decides whether higher
    cartons actually need to follow; no branches are added to global search.
    """
    current = plan
    for _iteration in range(max_moves):
        placements = current.placements
        layers: dict[tuple[str, float], list[Placement]] = {}
        for item in placements:
            if item.z > EPSILON:
                layers.setdefault(
                    (item.order_id, round(item.z, 6)), []
                ).append(item)

        support_components = {
            item.sequence: _support_descendant_sequences(item, placements)
            for item in placements
        }
        current_risk = _state_robot_risk_score(
            _SearchState((_SearchPallet(tuple(placements)),), ())
        )
        current_score = _wrap_plan_score(current, pallet, box_gap)
        best: Optional[PalletPlan] = None
        best_score = current_score
        evaluated: set[tuple] = set()
        for layer in layers.values():
            if (
                len(layer) <= 1
                or all(item.support_ratio >= 1.0 - EPSILON for item in layer)
            ):
                continue
            component = set().union(
                *(support_components[item.sequence] for item in layer)
            )
            translations: set[tuple[float, float]] = set()
            for root in layer:
                shifts_x, shifts_y = _rigid_stack_shift_candidates(
                    root,
                    component,
                    placements,
                    pallet,
                    box_gap,
                )
                translations.update(
                    (round(dx, 6), 0.0)
                    for dx in shifts_x
                    if abs(dx) > EPSILON
                )
                translations.update(
                    (0.0, round(dy, 6))
                    for dy in shifts_y
                    if abs(dy) > EPSILON
                )
            # Exact support-face events cannot be crowded out by tiny offsets.
            for root in layer:
                for support in placements:
                    if abs(support.top - root.z) > EPSILON:
                        continue
                    if abs(root.length - support.length) < EPSILON and abs(root.width - support.width) < EPSILON:
                        translations.add((round(support.x-root.x, 6), round(support.y-root.y, 6)))
            ranked_translations = sorted(
                translations,
                key=lambda value: (
                    -sum(calculate_support(item.x+value[0], item.y+value[1], item.z,
                        item.length, item.width, placements)[0] for item in layer),
                    abs(value[0]) + abs(value[1]),
                    value[1],
                    value[0],
                ),
            )
            layer_sequences = {item.sequence for item in layer}
            components = [layer_sequences]
            if component != layer_sequences:
                components.append(component)
            bounded = [
                (dx, dy, moved)
                for dx, dy in ranked_translations
                if abs(dx) + abs(dy) > EPSILON
                for moved in components
            ][:MIXED_LAYER_ALIGNMENT_CANDIDATE_LIMIT]
            before = {item.sequence: item for item in placements}
            for dx, dy, moved_component in bounded:
                shifted = [
                    replace(
                        item,
                        x=round(item.x + dx, 6),
                        y=round(item.y + dy, 6),
                        transition_pose_value=None,
                    )
                    if item.sequence in moved_component
                    else item
                    for item in placements
                ]
                geometry_key = _placement_geometry_key(shifted)
                if geometry_key in evaluated:
                    continue
                evaluated.add(geometry_key)
                _diagnostic_count("layer_alignment_candidates_replayed")
                candidate = _refresh_fixed_plan_geometry(
                    plan.pallet_id,
                    shifted,
                    pallet,
                    support_threshold,
                    box_gap,
                    gripper,
                )
                if candidate is None or candidate.used_height > current.used_height + EPSILON:
                    continue
                after = {item.sequence: item for item in candidate.placements}
                if any(
                    after[sequence].support_ratio
                    < before[sequence].support_ratio
                    - MIXED_LAYER_SUPPORT_COMPARE_TOLERANCE
                    or after[sequence].load_path_support_ratio
                    < before[sequence].load_path_support_ratio
                    - MAX_WRAP_LOAD_PATH_REGRESSION
                    - MIXED_LAYER_SUPPORT_COMPARE_TOLERANCE
                    for sequence in component
                ):
                    continue
                if not any(
                    after[sequence].support_ratio
                    > before[sequence].support_ratio
                    + MIXED_LAYER_SUPPORT_COMPARE_TOLERANCE
                    or after[sequence].load_path_support_ratio
                    > before[sequence].load_path_support_ratio
                    + MIXED_LAYER_SUPPORT_COMPARE_TOLERANCE
                    for sequence in component
                ):
                    continue
                candidate_risk = _state_robot_risk_score(
                    _SearchState(
                        (_SearchPallet(tuple(candidate.placements)),), ()
                    )
                )
                if not _strict_local_active() and any(b > a + EPSILON for a, b in zip(current_risk[:2], candidate_risk[:2])):
                    continue
                score = _wrap_plan_score(candidate, pallet, box_gap)
                if score < best_score and _compaction_improvement_reason(current, candidate, pallet, box_gap):
                    best = candidate
                    best_score = score
        if best is None:
            break
        current = best
        _diagnostic_count("mixed_layer_alignment_moves")
    return current


def _close_one_near_lateral_face_gap(
    plan: PalletPlan,
    pallet: PalletSpec,
    support_threshold: float,
    box_gap: float,
    gripper: GripperSpec,
) -> PalletPlan:
    """用一次有界局部校验关闭仍残留的近距离侧向空带。

    常规两步紧凑化可能先用于对齐一条跨层支撑链。这里不再扫描所有
    支撑面居中/重定位候选，只检查与既有箱体相距不超过150mm的真实
    侧面缝隙，并最多重放24个刚性联动候选。
    """
    placements = plan.placements
    support_components = {
        item.sequence: _support_descendant_sequences(item, placements)
        for item in placements
    }
    proposals: set[tuple[float, int, float, float]] = set()
    for root in placements:
        if root.z <= EPSILON:
            continue
        for peer in placements:
            if peer.sequence == root.sequence or peer.z > root.z + EPSILON:
                continue
            overlap_z = min(root.top, peer.top) - max(root.z, peer.z)
            if overlap_z <= EPSILON:
                continue
            overlap_ratio = overlap_z / max(min(root.height, peer.height), EPSILON)
            if overlap_ratio + EPSILON < WRAP_FACE_CANDIDATE_OVERLAP_RATIO:
                continue
            overlap_x = min(root.right, peer.right) - max(root.x, peer.x)
            overlap_y = min(root.front, peer.front) - max(root.y, peer.y)
            dx = dy = 0.0
            if overlap_x > EPSILON:
                if root.front <= peer.y + EPSILON:
                    dy = peer.y - box_gap - root.front
                elif peer.front <= root.y + EPSILON:
                    dy = peer.front + box_gap - root.y
            elif overlap_y > EPSILON:
                if root.right <= peer.x + EPSILON:
                    dx = peer.x - box_gap - root.right
                elif peer.right <= root.x + EPSILON:
                    dx = peer.right + box_gap - root.x
            distance = max(abs(dx), abs(dy))
            if (
                distance <= EPSILON
                or distance > ADAPTIVE_FACE_GAP_LIMIT_MM + EPSILON
            ):
                continue
            proposals.add(
                (
                    round(distance, 6),
                    root.sequence,
                    round(dx, 6),
                    round(dy, 6),
                )
            )

    current_score = _wrap_plan_score(plan, pallet, box_gap)
    best = plan
    best_score = current_score
    by_sequence = {item.sequence: item for item in placements}
    evaluated: set[tuple] = set()
    for _distance, sequence, dx, dy in sorted(proposals):
        root = by_sequence[sequence]
        moved_component = _expand_lateral_translation_component(
            root,
            support_components[sequence],
            placements,
            dx,
            dy,
            0.0,
            box_gap,
            support_components,
            push_blockers=True,
        )
        # Several carton faces can propose the same rigid component move.
        # Deduplicate before the bound, so small/duplicate events cannot hide
        # useful larger closures. At most 24 distinct geometries are replayed.
        geometry_key = (tuple(sorted(moved_component)), dx, dy)
        if geometry_key in evaluated:
            continue
        if len(evaluated) >= ADAPTIVE_FACE_CANDIDATE_LIMIT:
            break
        evaluated.add(geometry_key)
        _diagnostic_count("face_closure_candidates_replayed")
        shifted = [
            replace(
                item,
                x=round(item.x + dx, 6),
                y=round(item.y + dy, 6),
                transition_pose_value=None,
            )
            if item.sequence in moved_component
            else item
            for item in placements
        ]
        candidate = _refresh_fixed_plan_geometry(
            plan.pallet_id,
            shifted,
            pallet,
            support_threshold,
            box_gap,
            gripper,
        )
        if candidate is None:
            continue
        if any(
            item.load_path_support_ratio
            < by_sequence[item.sequence].load_path_support_ratio
            - MAX_WRAP_LOAD_PATH_REGRESSION
            - EPSILON
            for item in candidate.placements
        ):
            continue
        score = _wrap_plan_score(candidate, pallet, box_gap)
        if score < best_score and _compaction_improvement_reason(plan, candidate, pallet, box_gap):
            best = candidate
            best_score = score
    if best is not plan:
        _diagnostic_count("adaptive_face_gap_closures")
    return best


def _close_ground_corner_pocket(
    plan: PalletPlan,
    pallet: PalletSpec,
    support_threshold: float,
    box_gap: float,
    gripper: GripperSpec,
) -> PalletPlan:
    """Close one orthogonal ground pocket with bounded descendant reflow.

    A ground carton can have useful neighbours on two sides but be unable to
    move by itself: later cartons rest on its column and one of those cartons
    may intersect another support chain after the move.  Enumerate only exact
    neighbour-face targets, re-seat the first heterogeneous descendant on the
    moved column, and move at most one colliding outside support chain.  The
    affected SKU batch is scheduled first so its oblique approach remains
    open.  Every candidate is then replayed by the normal hard validator.
    """
    placements = list(sorted(plan.placements, key=lambda item: item.sequence))
    if len(placements) < 3:
        return plan
    support_components = {
        item.sequence: _support_descendant_sequences(item, placements)
        for item in placements
    }
    same_order_components = {
        item.sequence: _same_order_support_descendant_sequences(item, placements)
        for item in placements
    }
    by_sequence = {item.sequence: item for item in placements}
    current_contacts = _ground_face_contact_count(placements, box_gap)
    best = plan
    best_rank: Optional[tuple] = None
    evaluated = 0

    def shifted_geometry(
        moves: Sequence[tuple[set[int], float, float]],
    ) -> list[Placement]:
        offsets: dict[int, tuple[float, float]] = {}
        for component, dx, dy in moves:
            for sequence in component:
                old_dx, old_dy = offsets.get(sequence, (0.0, 0.0))
                offsets[sequence] = (old_dx + dx, old_dy + dy)
        return [
            replace(
                item,
                x=round(item.x + offsets.get(item.sequence, (0.0, 0.0))[0], 6),
                y=round(item.y + offsets.get(item.sequence, (0.0, 0.0))[1], 6),
                transition_pose_value=None,
            )
            for item in placements
        ]

    def colliding_pairs(
        geometry: Sequence[Placement], moved: set[int]
    ) -> list[tuple[Placement, Placement]]:
        pairs: list[tuple[Placement, Placement]] = []
        for member in geometry:
            if member.sequence not in moved:
                continue
            for outside in geometry:
                if outside.sequence in moved:
                    continue
                if not _boxes_respect_gap(member, outside, box_gap):
                    pairs.append((member, outside))
        return pairs

    bottom = [item for item in placements if item.z <= EPSILON]
    for root in bottom:
        vertical = same_order_components[root.sequence]
        descendants = support_components[root.sequence]
        residual = descendants - vertical
        if not residual:
            continue

        x_shifts: set[float] = set()
        y_shifts: set[float] = set()
        for peer in bottom:
            if peer.sequence in vertical:
                continue
            overlap_x = min(root.right, peer.right) - max(root.x, peer.x)
            overlap_y = min(root.front, peer.front) - max(root.y, peer.y)
            if overlap_y > EPSILON:
                if root.right <= peer.x + EPSILON:
                    x_shifts.add(peer.x - box_gap - root.right)
                elif peer.right <= root.x + EPSILON:
                    x_shifts.add(peer.right + box_gap - root.x)
            if overlap_x > EPSILON:
                if root.front <= peer.y + EPSILON:
                    y_shifts.add(peer.y - box_gap - root.front)
                elif peer.front <= root.y + EPSILON:
                    y_shifts.add(peer.front + box_gap - root.y)
        x_shifts = {
            round(value, 6)
            for value in x_shifts
            if max(box_gap, MIN_ALIGNMENT_ONLY_SHIFT_MM) <= abs(value)
            <= ADAPTIVE_FACE_GAP_LIMIT_MM + EPSILON
        }
        y_shifts = {
            round(value, 6)
            for value in y_shifts
            if max(box_gap, MIN_ALIGNMENT_ONLY_SHIFT_MM) <= abs(value)
            <= ADAPTIVE_FACE_GAP_LIMIT_MM + EPSILON
        }
        if not x_shifts or not y_shifts:
            continue

        bridge_roots = [
            item
            for item in placements
            if item.sequence in residual
            and any(
                parent.sequence in vertical
                and abs(parent.top - item.z) <= EPSILON
                and _footprints_overlap(parent, item)
                for parent in placements
            )
        ]
        for dx in sorted(x_shifts, key=lambda value: (abs(value), value)):
            for dy in sorted(y_shifts, key=lambda value: (abs(value), value)):
                for bridge in bridge_roots:
                    carried = support_components[bridge.sequence]
                    if not carried <= residual:
                        continue
                    moved_supports = [
                        replace(item, x=item.x + dx, y=item.y + dy)
                        for item in placements
                        if item.sequence in vertical
                        and abs(item.top - bridge.z) <= EPSILON
                    ]
                    if not moved_supports:
                        continue
                    left = min(item.x for item in moved_supports)
                    right = max(item.right for item in moved_supports)
                    back = min(item.y for item in moved_supports)
                    front = max(item.front for item in moved_supports)
                    target_x = (left, right - bridge.length, (left + right - bridge.length) / 2.0)
                    target_y = (back, front - bridge.width, (back + front - bridge.width) / 2.0)
                    for bridge_x in target_x:
                        for bridge_y in target_y:
                            bdx = round(bridge_x - bridge.x, 6)
                            bdy = round(bridge_y - bridge.y, 6)
                            primary_moves = ((vertical, dx, dy), (carried, bdx, bdy))
                            primary_set = vertical | carried
                            provisional = shifted_geometry(primary_moves)
                            collisions = colliding_pairs(provisional, primary_set)
                            outside_options: list[tuple[set[int], float, float]] = []
                            if not collisions:
                                outside_options.append((set(), 0.0, 0.0))
                            else:
                                collision_sequences = {
                                    outside.sequence for _member, outside in collisions
                                }
                                provisional_by_sequence = {
                                    item.sequence: item for item in provisional
                                }
                                for outside_root in placements:
                                    component = support_components[outside_root.sequence]
                                    if component & primary_set or not collision_sequences <= component:
                                        continue
                                    translations: set[tuple[float, float]] = set()
                                    for member, outside in collisions:
                                        if outside.sequence not in component:
                                            continue
                                        moved_outside = provisional_by_sequence[outside.sequence]
                                        translations.update(
                                            {
                                                (member.x - box_gap - moved_outside.right, 0.0),
                                                (member.right + box_gap - moved_outside.x, 0.0),
                                                (0.0, member.y - box_gap - moved_outside.front),
                                                (0.0, member.front + box_gap - moved_outside.y),
                                            }
                                        )
                                    members = [
                                        provisional_by_sequence[sequence]
                                        for sequence in component
                                    ]
                                    for odx, ody in translations:
                                        if abs(odx) <= EPSILON and abs(ody) <= EPSILON:
                                            continue
                                        if (
                                            min(item.x + odx for item in members) < -EPSILON
                                            or max(item.right + odx for item in members)
                                            > pallet.length + EPSILON
                                            or min(item.y + ody for item in members) < -EPSILON
                                            or max(item.front + ody for item in members)
                                            > pallet.width + EPSILON
                                        ):
                                            continue
                                        outside_options.append(
                                            (component, round(odx, 6), round(ody, 6))
                                        )
                            for outside_move in sorted(
                                outside_options,
                                key=lambda value: (
                                    len(value[0]),
                                    abs(value[1]) + abs(value[2]),
                                    value[2],
                                    value[1],
                                ),
                            )[:12]:
                                if evaluated >= CORNER_POCKET_CANDIDATE_LIMIT:
                                    break
                                evaluated += 1
                                geometry = shifted_geometry((*primary_moves, outside_move))
                                # Preserve every contiguous material run, but
                                # place this short corner column while both
                                # approach sides are still open.
                                batches: list[list[Placement]] = []
                                for item in geometry:
                                    if not batches or batches[-1][0].order_id != item.order_id:
                                        batches.append([])
                                    batches[-1].append(item)
                                matching = [
                                    index
                                    for index, batch in enumerate(batches)
                                    if batch[0].order_id == root.order_id
                                ]
                                if len(matching) != 1:
                                    continue
                                batches.insert(0, batches.pop(matching[0]))
                                reordered = [
                                    replace(item, sequence=index + 1, transition_pose_value=None)
                                    for index, item in enumerate(
                                        item for batch in batches for item in batch
                                    )
                                ]
                                candidate = _refresh_fixed_plan_geometry(
                                    plan.pallet_id,
                                    reordered,
                                    pallet,
                                    support_threshold,
                                    box_gap,
                                    gripper,
                                )
                                if candidate is None:
                                    continue
                                if _ground_face_contact_count(
                                    candidate.placements, box_gap
                                ) <= current_contacts:
                                    continue
                                if not _is_bounded_corner_improvement(
                                    plan, candidate, pallet, box_gap
                                ):
                                    continue
                                risk = _state_robot_risk_score(
                                    _SearchState(
                                        (_SearchPallet(tuple(candidate.placements)),), ()
                                    )
                                )
                                rank = (
                                    round(_slab_internal_void_score(
                                        candidate.placements, pallet, box_gap
                                    ), 8),
                                    risk[2],
                                    _wrap_plan_score(candidate, pallet, box_gap),
                                    _placement_geometry_key(candidate.placements),
                                )
                                if best_rank is None or rank < best_rank:
                                    best = candidate
                                    best_rank = rank
                            if evaluated >= CORNER_POCKET_CANDIDATE_LIMIT:
                                break
                        if evaluated >= CORNER_POCKET_CANDIDATE_LIMIT:
                            break
                    if evaluated >= CORNER_POCKET_CANDIDATE_LIMIT:
                        break
                if evaluated >= CORNER_POCKET_CANDIDATE_LIMIT:
                    break
            if evaluated >= CORNER_POCKET_CANDIDATE_LIMIT:
                break
        if evaluated >= CORNER_POCKET_CANDIDATE_LIMIT:
            break
    if best is not plan:
        _diagnostic_count("ground_corner_pocket_closures")
    return best


def _ground_layer_connectivity_score(
    placements: Sequence[Placement],
    pallet: PalletSpec,
    box_gap: float,
) -> tuple[int, float, float]:
    """返回底层横向连通分量数及分量间净距。

    两箱在一个轴上不超过工艺间距、且另一轴有实际重叠时视为相连。
    该定义不会把仅在对角方向靠近的箱体误当成互相侧向约束。
    """
    bottom = [item for item in placements if item.z <= EPSILON]
    if len(bottom) <= 1:
        return (0, 0.0, 0.0)

    parents = list(range(len(bottom)))

    def find(index: int) -> int:
        while parents[index] != index:
            parents[index] = parents[parents[index]]
            index = parents[index]
        return index

    def union(first: int, second: int) -> None:
        first_root, second_root = find(first), find(second)
        if first_root != second_root:
            parents[second_root] = first_root

    for first_index, first in enumerate(bottom):
        for second_index in range(first_index + 1, len(bottom)):
            second = bottom[second_index]
            x_gap = max(0.0, second.x - first.right, first.x - second.right)
            y_gap = max(0.0, second.y - first.front, first.y - second.front)
            overlap_x = min(first.right, second.right) - max(first.x, second.x)
            overlap_y = min(first.front, second.front) - max(first.y, second.y)
            if (
                x_gap <= box_gap + EPSILON and overlap_y > EPSILON
            ) or (
                y_gap <= box_gap + EPSILON and overlap_x > EPSILON
            ):
                union(first_index, second_index)

    groups: dict[int, list[Placement]] = {}
    for index, item in enumerate(bottom):
        groups.setdefault(find(index), []).append(item)
    components = list(groups.values())
    if len(components) <= 1:
        return (0, 0.0, 0.0)

    nearest: list[float] = []
    for index, component in enumerate(components):
        outside = [
            item
            for other_index, other in enumerate(components)
            if other_index != index
            for item in other
        ]
        nearest.append(
            min(
                math.hypot(
                    max(0.0, item.x - peer.right, peer.x - item.right),
                    max(0.0, item.y - peer.front, peer.y - item.front),
                )
                for item in component
                for peer in outside
            )
        )
    normalizer = max(math.hypot(pallet.length, pallet.width), EPSILON)
    return (
        len(components) - 1,
        round(max(nearest) / normalizer, 8),
        round(sum(nearest) / normalizer, 8),
    )


def _tighten_ground_layer_components(
    plan: PalletPlan,
    pallet: PalletSpec,
    support_threshold: float,
    box_gap: float,
    gripper: GripperSpec,
) -> PalletPlan:
    """收紧最终仍分裂的底层组件，不改变垛数或组件内部支撑关系。"""
    current = plan
    maximum_moves = min(8, max(1, len(plan.placements)))
    for _iteration in range(maximum_moves):
        current_connectivity = _ground_layer_connectivity_score(
            current.placements, pallet, box_gap
        )
        if current_connectivity[0] == 0:
            break
        current_risk = _state_robot_risk_score(
            _SearchState((_SearchPallet(tuple(current.placements)),), ())
        )
        support_components = {
            item.sequence: _support_descendant_sequences(item, current.placements)
            for item in current.placements
        }
        best: Optional[PalletPlan] = None
        best_rank: Optional[tuple] = None
        evaluated: set[tuple] = set()
        for root in current.placements:
            if root.z > EPSILON:
                continue
            component = support_components[root.sequence]
            shifts_x, shifts_y = _rigid_stack_shift_candidates(
                root,
                component,
                current.placements,
                pallet,
                box_gap,
            )
            for dx, dy in (
                *((value, 0.0) for value in shifts_x if abs(value) > EPSILON),
                *((0.0, value) for value in shifts_y if abs(value) > EPSILON),
            ):
                shifted = [
                    replace(
                        item,
                        x=round(item.x + dx, 6),
                        y=round(item.y + dy, 6),
                        transition_pose_value=None,
                    )
                    if item.sequence in component
                    else item
                    for item in current.placements
                ]
                geometry_key = _placement_geometry_key(shifted)
                if geometry_key in evaluated:
                    continue
                evaluated.add(geometry_key)
                candidate = _refresh_fixed_plan_geometry(
                    plan.pallet_id,
                    shifted,
                    pallet,
                    support_threshold,
                    box_gap,
                    gripper,
                )
                if candidate is None or candidate.used_height > current.used_height + EPSILON:
                    continue
                # `_refresh_fixed_plan_geometry`已对当前真实执行顺序重放
                # 硬支撑率、碰撞和夹具包络。不能再拿此前阶段缓存的软
                # 支撑/承载链浮点值逐箱比较，否则重排造成的数值差异会
                # 把完全合法的刚性平移误当成质量回退。软质量继续由下方
                # `_wrap_plan_score`在所有连通改进候选之间择优。
                candidate_risk = _state_robot_risk_score(
                    _SearchState((_SearchPallet(tuple(candidate.placements)),), ())
                )
                if not _strict_local_active() and candidate_risk > current_risk:
                    continue
                connectivity = _ground_layer_connectivity_score(
                    candidate.placements, pallet, box_gap
                )
                if connectivity >= current_connectivity:
                    continue
                rank = (
                    *connectivity,
                    round(_plan_layer_fragmentation(candidate.placements), 8),
                    round(_slab_internal_void_score(candidate.placements, pallet, box_gap), 8),
                    _wrap_plan_score(candidate, pallet, box_gap),
                    geometry_key,
                )
                if best_rank is None or rank < best_rank:
                    best = candidate
                    best_rank = rank
        if best is None:
            break
        current = best
    return current


def _center_plan_on_pallet(
    plan: PalletPlan,
    pallet: PalletSpec,
    support_threshold: float,
    box_gap: float,
    gripper: GripperSpec,
) -> Optional[PalletPlan]:
    """在外包络居中与整垛体积居中之间选择更合理的刚性平移。

    整体平移不改变箱间关系、支撑链或码放高度；它只消除搜索阶段为了
    预留单侧料带而遗留、但最终没有被利用的托盘边缘余量。通常保持
    外包络居中；只有外包络居中后体积重心仍明显偏置时，才改用受托盘
    边界限制的体积重心平移，避免少数底箱掩盖整座上层箱群的偏置。
    """
    if not plan.placements:
        return PalletPlan(plan.pallet_id, [])

    left = min(item.x for item in plan.placements)
    right = max(item.right for item in plan.placements)
    back = min(item.y for item in plan.placements)
    front = max(item.front for item in plan.placements)
    envelope_offset_x = (pallet.length - (right - left)) / 2.0 - left
    envelope_offset_y = (pallet.width - (front - back)) / 2.0 - back

    def shifted_plan(offset_x: float, offset_y: float) -> Optional[PalletPlan]:
        shifted = [
            replace(
                item,
                x=round(item.x + offset_x, 6),
                y=round(item.y + offset_y, 6),
                transition_pose_value=None,
            )
            for item in plan.placements
        ]
        return _refresh_fixed_plan_geometry(
            plan.pallet_id,
            shifted,
            pallet,
            support_threshold,
            box_gap,
            gripper,
        )

    envelope_centered = shifted_plan(envelope_offset_x, envelope_offset_y)
    if envelope_centered is None:
        return None
    envelope_balance = _horizontal_volume_balance_score(
        envelope_centered.placements, pallet
    )
    if envelope_balance <= HORIZONTAL_VOLUME_BALANCE_TOLERANCE + EPSILON:
        return envelope_centered

    total_volume = sum(item.volume for item in plan.placements)
    volume_center_x = sum(
        (item.x + item.length / 2.0) * item.volume for item in plan.placements
    ) / max(total_volume, EPSILON)
    volume_center_y = sum(
        (item.y + item.width / 2.0) * item.volume for item in plan.placements
    ) / max(total_volume, EPSILON)
    volume_offset_x = min(
        pallet.length - right,
        max(-left, pallet.length / 2.0 - volume_center_x),
    )
    volume_offset_y = min(
        pallet.width - front,
        max(-back, pallet.width / 2.0 - volume_center_y),
    )
    volume_centered = shifted_plan(volume_offset_x, volume_offset_y)
    if volume_centered is None:
        return envelope_centered
    if _horizontal_volume_balance_score(
        volume_centered.placements, pallet
    ) + EPSILON < envelope_balance:
        _diagnostic_count("volume_centered_pallets")
        return volume_centered
    return envelope_centered


def _center_complete_ground_foundations(
    plans: Sequence[PalletPlan],
    pallet: PalletSpec,
    support_threshold: float,
    box_gap: float,
    gripper: GripperSpec,
    preferred_foundations: Sequence[FoundationRule],
) -> list[PalletPlan]:
    """Rigidly centre realized complete ground foundations when it is safe.

    The whole pallet is translated, never the foundation alone, so every
    support relationship remains unchanged.  Candidate offsets are derived
    only from complete-layer envelopes and are independently replayed.  This
    final normalization also protects centred foundation candidates from later
    bounded repacking/compaction replacements.
    """
    if not preferred_foundations:
        return list(plans)

    centered_plans: list[PalletPlan] = []
    for plan in plans:
        current = plan
        current_state = _SearchState(
            (_SearchPallet(tuple(current.placements)),), ()
        )
        current_alignment = _foundation_layer_alignment_penalty(
            current_state, pallet, preferred_foundations
        )
        if current_alignment <= EPSILON:
            centered_plans.append(current)
            continue

        offsets: set[tuple[float, float]] = set()
        for rule in preferred_foundations:
            layer = [
                item
                for item in current.placements
                if item.z <= EPSILON and item.order_id in rule.members
            ]
            if len(layer) < rule.capacity:
                continue
            left = min(item.x for item in layer)
            right = max(item.right for item in layer)
            back = min(item.y for item in layer)
            front = max(item.front for item in layer)
            dx = pallet.length / 2.0 - (left + right) / 2.0
            dy = pallet.width / 2.0 - (back + front) / 2.0
            offsets.update(
                {
                    (round(dx, 6), round(dy, 6)),
                    (round(dx, 6), 0.0),
                    (0.0, round(dy, 6)),
                }
            )

        best = current
        best_rank = (
            current_alignment,
            _wrap_plan_score(current, pallet, box_gap),
            _placement_geometry_key(current.placements),
        )
        for dx, dy in sorted(offsets):
            if abs(dx) <= EPSILON and abs(dy) <= EPSILON:
                continue
            shifted = [
                replace(
                    item,
                    x=round(item.x + dx, 6),
                    y=round(item.y + dy, 6),
                    transition_pose_value=None,
                )
                for item in current.placements
            ]
            candidate = _refresh_fixed_plan_geometry(
                current.pallet_id,
                shifted,
                pallet,
                support_threshold,
                box_gap,
                gripper,
            )
            if candidate is None:
                continue
            candidate_state = _SearchState(
                (_SearchPallet(tuple(candidate.placements)),), ()
            )
            alignment = _foundation_layer_alignment_penalty(
                candidate_state, pallet, preferred_foundations
            )
            rank = (
                alignment,
                _wrap_plan_score(candidate, pallet, box_gap),
                _placement_geometry_key(candidate.placements),
            )
            if rank < best_rank:
                best = candidate
                best_rank = rank
        if best is not current:
            _diagnostic_count("complete_foundation_centered_pallets")
        centered_plans.append(best)
    return centered_plans


def _compact_plans_for_wrap(
    plans: Sequence[PalletPlan],
    pallet: PalletSpec,
    support_threshold: float,
    box_gap: float,
    gripper: GripperSpec,
    executor: Optional[Executor] = None,
    max_moves: int = MAX_WRAP_COMPACTION_MOVES,
    run_cleanup: bool = True,
    run_void_tightening: bool = True,
) -> list[PalletPlan]:
    """Shift supported stacks as rigid groups toward meaningful side restraint.

    Search commits an order before later orders are known, so a perfectly valid
    column can end up a short distance from a later box group.  This final pass
    keeps rotation and execution order fixed, moves a support-connected stack
    only as a rigid group, and accepts the move only after replaying every
    collision, support and gripper check.  A root may move to an earlier,
    equally usable support surface within the upper-layer height tolerance.
    """
    if executor is not None and len(plans) > 1:
        tasks = [
            (
                plan,
                pallet,
                support_threshold,
                box_gap,
                gripper,
                max_moves,
                run_cleanup,
                run_void_tightening,
            )
            for plan in plans
        ]
        return _map_tasks(executor, _compact_plan_for_wrap_task, tasks)

    compacted: list[PalletPlan] = []
    for plan in plans:
        current = PalletPlan(
            plan.pallet_id,
            list(sorted(plan.placements, key=lambda item: item.sequence)),
        )
        refreshed_current = _refresh_fixed_plan_geometry(
            current.pallet_id,
            current.placements,
            pallet,
            support_threshold,
            box_gap,
            gripper,
        )
        if refreshed_current is not None:
            current = refreshed_current
        reference_load_paths = {
            item.sequence: item.load_path_support_ratio
            for item in current.placements
        }
        for _iteration in range(min(max_moves, len(current.placements))):
            improved: Optional[PalletPlan] = None
            improved_score = _wrap_plan_score(current, pallet, box_gap)
            placements = current.placements
            tail_sku = placements[-1].order_id if placements else None
            diverse_tail = tail_sku if len({b.z for b in placements if b.order_id == tail_sku}) > 1 else None
            support_components = {
                item.sequence: _support_descendant_sequences(item, placements)
                for item in placements
            }
            same_order_components = {
                item.sequence: _same_order_support_descendant_sequences(
                    item,
                    placements,
                )
                for item in placements
            }
            evaluated_geometries: set[tuple] = set()
            for root in placements:
                if root.z <= EPSILON:
                    continue
                full_component = support_components[root.sequence]
                component_variants = [
                    (full_component, support_components, True),
                ]
                same_order_component = same_order_components[root.sequence]
                if same_order_component != full_component:
                    component_variants.append(
                        (same_order_component, same_order_components, False)
                    )
                for component, component_map, allow_vertical in component_variants:
                    shifts_x, shifts_y = _rigid_stack_shift_candidates(
                        root,
                        component,
                        placements,
                        pallet,
                        box_gap,
                    )
                    translations = [
                        (dx, 0.0, 0.0) for dx in shifts_x
                    ] + [
                        (0.0, dy, 0.0) for dy in shifts_y
                    ]
                    if allow_vertical:
                        translations.extend(
                            translation
                            for translation in (
                                _select_support_relocations(
                                    _rigid_stack_support_relocations(
                                        root, component, placements, pallet, box_gap,
                                    ),
                                    MAX_WRAP_SUPPORT_RELOCATIONS,
                                    preserve_lower_levels=root.order_id == diverse_tail,
                                )
                            )
                            if abs(translation[2]) > EPSILON
                            or abs(translation[0]) <= EPSILON
                            or abs(translation[1]) <= EPSILON
                        )
                    for dx, dy, dz in translations:
                        if (
                            abs(dx) <= EPSILON
                            and abs(dy) <= EPSILON
                            and abs(dz) <= EPSILON
                        ):
                            continue
                        moved_component = _expand_lateral_translation_component(
                            root,
                            component,
                            placements,
                            dx,
                            dy,
                            dz,
                            box_gap,
                            component_map,
                            push_blockers=allow_vertical,
                        )
                        shifted = [
                            replace(
                                item,
                                x=item.x + dx,
                                y=item.y + dy,
                                z=item.z + dz,
                            )
                            for item in placements
                            if item.sequence in moved_component
                        ]
                        moved_by_sequence = {
                            item.sequence: item for item in shifted
                        }
                        shifted = [
                            moved_by_sequence.get(item.sequence, item)
                            for item in placements
                        ]
                        geometry_key = _placement_geometry_key(shifted)
                        if geometry_key in evaluated_geometries:
                            continue
                        evaluated_geometries.add(geometry_key)
                        candidate = _refresh_fixed_plan_geometry(
                            plan.pallet_id,
                            shifted,
                            pallet,
                            support_threshold,
                            box_gap,
                            gripper,
                        )
                        if candidate is None:
                            continue
                        if any(
                            item.load_path_support_ratio
                            < reference_load_paths[item.sequence]
                            - MAX_WRAP_LOAD_PATH_REGRESSION
                            - EPSILON
                            for item in candidate.placements
                        ):
                            continue
                        score = _wrap_plan_score(candidate, pallet, box_gap)
                        if score < improved_score and _compaction_improvement_reason(current, candidate, pallet, box_gap):
                            improved = candidate
                            improved_score = score
                if len(full_component) == 1:
                    for rotated_root in _rotated_singleton_candidates(
                        root,
                        placements,
                        pallet,
                        box_gap,
                    ):
                        rotated = [
                            rotated_root if item.sequence == root.sequence else item
                            for item in placements
                        ]
                        geometry_key = _placement_geometry_key(rotated)
                        if geometry_key in evaluated_geometries:
                            continue
                        evaluated_geometries.add(geometry_key)
                        candidate = _refresh_fixed_plan_geometry(
                            plan.pallet_id,
                            rotated,
                            pallet,
                            support_threshold,
                            box_gap,
                            gripper,
                        )
                        if candidate is None:
                            continue
                        score = _wrap_plan_score(candidate, pallet, box_gap)
                        if score < improved_score and _compaction_improvement_reason(current, candidate, pallet, box_gap):
                            improved = candidate
                            improved_score = score
            if improved is None:
                break
            current = improved
        if run_cleanup:
            current = _apply_support_inset_cleanup(
                current,
                pallet,
                support_threshold,
                box_gap,
                gripper,
            )
        if run_void_tightening:
            current = _apply_wrap_void_tightening(
                current,
                pallet,
                support_threshold,
                box_gap,
                gripper,
            )
        compacted.append(current)
    return compacted


def _apply_wrap_void_tightening(
    plan: PalletPlan,
    pallet: PalletSpec,
    support_threshold: float,
    box_gap: float,
    gripper: GripperSpec,
) -> PalletPlan:
    """Close a persistent upper-level aisle as one support-connected group.

    The ordinary wrap score deliberately prefers even small support gains.  A
    mixed pallet can nevertheless contain two safe towers separated by a wide
    vertical aisle: accepting a tiny support reduction above the configured
    safety threshold may give the wrapping film continuous side restraint over
    several layers.  This final, bounded pass only moves full support
    descendant groups, replays all geometry and gripper checks, and requires a
    material improvement in both the slab void and directional-restraint
    scores.  Published pallet geometry is still changed only before release.
    """
    current = plan
    for _iteration in range(MAX_WRAP_VOID_TIGHTENING_MOVES):
        placements = current.placements
        if len(placements) < 2:
            break
        support_components = {
            item.sequence: _support_descendant_sequences(item, placements)
            for item in placements
        }
        current_void = _slab_internal_void_score(placements, pallet, box_gap)
        current_directional = _plan_directional_restraint_score(
            placements, pallet, box_gap
        )
        current_outer_overhang = _plan_support_quality_score(
            placements, pallet, box_gap
        )[0]
        current_construction = _wrap_construction_score(placements, pallet)
        current_robot_risk = _state_robot_risk_score(
            _SearchState((_SearchPallet(tuple(placements)),), ())
        )
        before_by_sequence = {item.sequence: item for item in placements}
        evaluated_geometries: set[tuple] = set()
        best: Optional[PalletPlan] = None
        best_rank: Optional[tuple] = None

        for root in placements:
            if root.z <= EPSILON:
                continue
            component = support_components[root.sequence]
            shifts_x, shifts_y = _rigid_stack_shift_candidates(
                root,
                component,
                placements,
                pallet,
                box_gap,
            )
            translations = [
                (dx, 0.0) for dx in shifts_x if abs(dx) > EPSILON
            ] + [
                (0.0, dy) for dy in shifts_y if abs(dy) > EPSILON
            ]
            for dx, dy in translations:
                moved_component = _expand_lateral_translation_component(
                    root,
                    component,
                    placements,
                    dx,
                    dy,
                    0.0,
                    box_gap,
                    support_components,
                    push_blockers=True,
                )
                if len(moved_component) < 2:
                    continue
                shifted = [
                    replace(item, x=item.x + dx, y=item.y + dy)
                    if item.sequence in moved_component
                    else item
                    for item in placements
                ]
                geometry_key = _placement_geometry_key(shifted)
                if geometry_key in evaluated_geometries:
                    continue
                evaluated_geometries.add(geometry_key)
                candidate = _refresh_fixed_plan_geometry(
                    plan.pallet_id,
                    shifted,
                    pallet,
                    support_threshold,
                    box_gap,
                    gripper,
                )
                if candidate is None:
                    continue
                after_by_sequence = {
                    item.sequence: item for item in candidate.placements
                }
                safe_floor = min(
                    1.0,
                    support_threshold + MIN_WRAP_VOID_SUPPORT_MARGIN,
                )
                if any(
                    after_by_sequence[sequence].support_ratio
                    < safe_floor - EPSILON
                    or after_by_sequence[sequence].load_path_support_ratio
                    < safe_floor - EPSILON
                    or after_by_sequence[sequence].support_ratio
                    < before_by_sequence[sequence].support_ratio
                    - MAX_WRAP_VOID_SUPPORT_REGRESSION
                    - EPSILON
                    or after_by_sequence[sequence].load_path_support_ratio
                    < before_by_sequence[sequence].load_path_support_ratio
                    - MAX_WRAP_VOID_SUPPORT_REGRESSION
                    - EPSILON
                    for sequence in moved_component
                ):
                    continue
                if candidate.used_height > current.used_height + EPSILON:
                    continue
                if (
                    _wrap_construction_score(candidate.placements, pallet)
                    > current_construction
                ):
                    continue
                candidate_robot_risk = _state_robot_risk_score(
                    _SearchState(
                        (_SearchPallet(tuple(candidate.placements)),),
                        (),
                    )
                )
                if not _strict_local_active() and candidate_robot_risk > current_robot_risk:
                    continue
                candidate_outer_overhang = _plan_support_quality_score(
                    candidate.placements, pallet, box_gap
                )[0]
                if candidate_outer_overhang > current_outer_overhang + EPSILON:
                    continue

                candidate_void = _slab_internal_void_score(
                    candidate.placements, pallet, box_gap
                )
                void_gain = current_void - candidate_void
                if void_gain < MIN_WRAP_VOID_TIGHTENING_GAIN - EPSILON:
                    continue
                candidate_directional = _plan_directional_restraint_score(
                    candidate.placements, pallet, box_gap
                )
                directional_gain = current_directional - candidate_directional
                if (
                    directional_gain
                    < MIN_WRAP_VOID_DIRECTIONAL_GAIN - EPSILON
                ):
                    continue
                average_gap, maximum_gap = _state_lateral_isolation_score(
                    _SearchState(
                        (_SearchPallet(tuple(candidate.placements)),),
                        (),
                    ),
                    pallet,
                )
                rank = (
                    -round(void_gain, 8),
                    -round(directional_gain, 8),
                    round(candidate_void, 8),
                    round(candidate_directional, 8),
                    round(_central_axis_void_score(candidate.placements, pallet), 8),
                    round(average_gap, 8),
                    round(maximum_gap, 8),
                    round(sum(abs(value) for value in (dx, dy)), 6),
                    geometry_key,
                )
                if best_rank is None or rank < best_rank:
                    best = candidate
                    best_rank = rank
        if best is None:
            break
        current = best
    return current


def _apply_support_inset_cleanup(
    plan: PalletPlan,
    pallet: PalletSpec,
    support_threshold: float,
    box_gap: float,
    gripper: GripperSpec,
) -> PalletPlan:
    """Recover one gap-width support strip without disturbing stack groups."""
    if box_gap <= EPSILON:
        return plan
    current = plan
    for _iteration in range(MAX_SUPPORT_INSET_CLEANUP_MOVES):
        improved: Optional[PalletPlan] = None
        improved_score = _wrap_plan_score(current, pallet, box_gap)
        placements = current.placements
        for root in placements:
            if root.z <= EPSILON or root.support_ratio >= 1.0 - EPSILON:
                continue
            component = _support_descendant_sequences(root, placements)
            if len(component) != 1:
                continue
            supports = [
                item
                for item in placements
                if item.sequence < root.sequence
                and abs(item.top - root.z) <= EPSILON
                and _footprints_overlap(item, root)
            ]
            if not supports:
                continue
            left = min(item.x for item in supports)
            right = max(item.right for item in supports)
            back = min(item.y for item in supports)
            front = max(item.front for item in supports)
            translations = (
                (left + box_gap - root.x, 0.0, root.length),
                (right - box_gap - root.right, 0.0, root.length),
                (0.0, back + box_gap - root.y, root.width),
                (0.0, front - box_gap - root.front, root.width),
            )
            for dx, dy, moved_span in translations:
                distance = max(abs(dx), abs(dy))
                if distance <= EPSILON or distance > box_gap + EPSILON:
                    continue
                minimum_gain = box_gap / max(moved_span, EPSILON)
                support, _center_supported = calculate_support(
                    root.x + dx,
                    root.y + dy,
                    root.z,
                    root.length,
                    root.width,
                    [
                        item
                        for item in placements
                        if item.sequence < root.sequence
                    ],
                )
                if support - root.support_ratio < minimum_gain - 1e-6:
                    continue
                shifted = [
                    replace(item, x=item.x + dx, y=item.y + dy)
                    if item.sequence == root.sequence
                    else item
                    for item in placements
                ]
                candidate = _refresh_fixed_plan_geometry(
                    plan.pallet_id,
                    shifted,
                    pallet,
                    support_threshold,
                    box_gap,
                    gripper,
                )
                if candidate is None:
                    continue
                moved = next(
                    item
                    for item in candidate.placements
                    if item.sequence == root.sequence
                )
                if (
                    moved.support_ratio - root.support_ratio
                    < minimum_gain - 1e-6
                ):
                    continue
                score = _wrap_plan_score(candidate, pallet, box_gap)
                if score < improved_score:
                    improved = candidate
                    improved_score = score
        if improved is None:
            break
        current = improved
    return current


def _compact_plan_for_wrap_task(args) -> PalletPlan:
    (
        plan,
        pallet,
        support_threshold,
        box_gap,
        gripper,
        max_moves,
        run_cleanup,
        run_void_tightening,
    ) = args
    return _compact_plans_for_wrap(
        [plan],
        pallet,
        support_threshold,
        box_gap,
        gripper,
        max_moves=max_moves,
        run_cleanup=run_cleanup,
        run_void_tightening=run_void_tightening,
    )[0]


def _placement_geometry_key(placements: Sequence[Placement]) -> tuple:
    return tuple(
        (
            item.sequence,
            item.x,
            item.y,
            item.z,
            item.length,
            item.width,
            item.height,
            item.rotation_z_deg,
        )
        for item in placements
    )


def _support_descendant_sequences(
    root: Placement, placements: Sequence[Placement]
) -> set[int]:
    component = {root.sequence}
    changed = True
    while changed:
        changed = False
        supporters = [item for item in placements if item.sequence in component]
        for child in placements:
            if child.sequence in component:
                continue
            if any(
                abs(parent.top - child.z) <= EPSILON
                and _footprints_overlap(parent, child)
                for parent in supporters
            ):
                component.add(child.sequence)
                changed = True
    return component


def _same_order_support_descendant_sequences(
    root: Placement, placements: Sequence[Placement]
) -> set[int]:
    """Return only descendants from the root's material run.

    Later specifications may rest on this run without needing to follow every
    lateral tightening move.  Evaluating this smaller, production-meaningful
    component lets a completed row/column align with its supports while the
    later heterogeneous boxes keep their already validated coordinates.
    """
    component = {root.sequence}
    changed = True
    while changed:
        changed = False
        supporters = [item for item in placements if item.sequence in component]
        for child in placements:
            if (
                child.sequence in component
                or child.order_id != root.order_id
            ):
                continue
            if any(
                abs(parent.top - child.z) <= EPSILON
                and _footprints_overlap(parent, child)
                for parent in supporters
            ):
                component.add(child.sequence)
                changed = True
    return component


def _expand_lateral_translation_component(
    root: Placement,
    component: set[int],
    placements: Sequence[Placement],
    dx: float,
    dy: float,
    dz: float,
    box_gap: float,
    support_components: Optional[Mapping[int, set[int]]] = None,
    push_blockers: bool = True,
) -> set[int]:
    """Push same-base neighbouring stacks together during final tightening."""
    expanded = set(component)
    if abs(dz) > EPSILON or (abs(dx) <= EPSILON and abs(dy) <= EPSILON):
        return expanded

    cohort = {root.sequence: root}
    cohort_changed = True
    while cohort_changed:
        cohort_changed = False
        for peer in placements:
            if peer.sequence in cohort:
                continue
            if (
                peer.order_id != root.order_id
                or abs(peer.z - root.z) > EPSILON
            ):
                continue
            for member in cohort.values():
                cohort_gap = max(
                    box_gap,
                    box_gap * WRAP_COHORT_GAP_MULTIPLIER,
                )
                same_row = abs(peer.y - member.y) <= EPSILON
                row_separation = max(
                    0.0, peer.x - member.right, member.x - peer.right
                )
                same_column = abs(peer.x - member.x) <= EPSILON
                column_separation = max(
                    0.0, peer.y - member.front, member.y - peer.front
                )
                if (
                    same_row and row_separation <= cohort_gap + EPSILON
                ) or (
                    same_column
                    and column_separation <= cohort_gap + EPSILON
                ):
                    cohort[peer.sequence] = peer
                    cohort_changed = True
                    break
    for peer in cohort.values():
        expanded.update(
            support_components[peer.sequence]
            if support_components is not None
            else _support_descendant_sequences(peer, placements)
        )
    if not push_blockers:
        return expanded
    changed = True
    while changed:
        changed = False
        members = [item for item in placements if item.sequence in expanded]
        for member in members:
            shifted_member = replace(
                member,
                x=member.x + dx,
                y=member.y + dy,
            )
            for blocker in placements:
                if blocker.sequence in expanded:
                    continue
                # 横向推靠时，任何高度区间相交的箱体都会形成实体阻挡，
                # 不仅是箱底处于同一Z值的箱体。把其完整支撑链一并平移，
                # 才能在不碰撞、不拆散承载关系的前提下关闭贯穿多层的空带。
                if not _intervals_overlap(
                    member.z,
                    member.top,
                    blocker.z,
                    blocker.top,
                ):
                    continue
                if _boxes_respect_gap(shifted_member, blocker, box_gap):
                    continue
                ahead = (
                    (dx > EPSILON and blocker.x >= member.right - EPSILON)
                    or (dx < -EPSILON and blocker.right <= member.x + EPSILON)
                    or (dy > EPSILON and blocker.y >= member.front - EPSILON)
                    or (dy < -EPSILON and blocker.front <= member.y + EPSILON)
                )
                if not ahead:
                    continue
                expanded.update(
                    support_components[blocker.sequence]
                    if support_components is not None
                    else _support_descendant_sequences(blocker, placements)
                )
                changed = True
                break
            if changed:
                break
    return expanded


def _rotated_singleton_candidates(
    root: Placement,
    placements: Sequence[Placement],
    pallet: PalletSpec,
    box_gap: float,
) -> list[Placement]:
    minimum_upper_z = UPPER_LAYER_START_RATIO * pallet.max_height
    if (
        abs(root.length - root.width) <= EPSILON
        or root.z < minimum_upper_z - EPSILON
    ):
        return []
    length, width = root.width, root.length
    rotation = 90 if root.rotation_z_deg == 0 else 0
    earlier = [item for item in placements if item.sequence < root.sequence]
    target_heights = {
        round(root.z, 6),
        *(
            round(item.top, 6)
            for item in earlier
            if minimum_upper_z - EPSILON <= item.top
            <= root.z + UPPER_LAYER_HEIGHT_TOLERANCE_MM + EPSILON
        ),
    }
    positions: set[tuple[float, float, float]] = set()
    positions.add(
        (
            round(root.x + (root.length - length) / 2.0, 6),
            round(root.y + (root.width - width) / 2.0, 6),
            round(root.z, 6),
        )
    )
    for target_z in sorted(target_heights):
        supports = [item for item in earlier if abs(item.top - target_z) <= EPSILON]
        for support in supports:
            x_targets = (
                support.x,
                support.right - length,
                (support.x + support.right - length) / 2.0,
            )
            y_targets = (
                support.y,
                support.front - width,
                (support.y + support.front - width) / 2.0,
            )
            positions.update(
                (round(x, 6), round(y, 6), target_z)
                for x in x_targets
                for y in y_targets
            )
        if supports:
            left = min(item.x for item in supports)
            right = max(item.right for item in supports)
            back = min(item.y for item in supports)
            front = max(item.front for item in supports)
            x_targets = (left, right - length, (left + right - length) / 2.0)
            y_targets = (back, front - width, (back + front - width) / 2.0)
            positions.update(
                (round(x, 6), round(y, 6), target_z)
                for x in x_targets
                for y in y_targets
            )

        same_level = [item for item in earlier if abs(item.z - target_z) <= EPSILON]
        for neighbour in same_level:
            aligned_y = (
                neighbour.y,
                neighbour.front - width,
                (neighbour.y + neighbour.front - width) / 2.0,
            )
            for y in aligned_y:
                positions.add((round(neighbour.right + box_gap, 6), round(y, 6), target_z))
                positions.add((round(neighbour.x - box_gap - length, 6), round(y, 6), target_z))
            aligned_x = (
                neighbour.x,
                neighbour.right - length,
                (neighbour.x + neighbour.right - length) / 2.0,
            )
            for x in aligned_x:
                positions.add((round(x, 6), round(neighbour.front + box_gap, 6), target_z))
                positions.add((round(x, 6), round(neighbour.y - box_gap - width, 6), target_z))

    candidates = [
        replace(
            root,
            x=x,
            y=y,
            z=z,
            length=length,
            width=width,
            rotation_z_deg=rotation,
        )
        for x, y, z in positions
        if x >= -EPSILON
        and y >= -EPSILON
        and z >= -EPSILON
        and x + length <= pallet.length + EPSILON
        and y + width <= pallet.width + EPSILON
        and z + root.height <= pallet.max_height + EPSILON
    ]
    return sorted(
        candidates,
        key=lambda item: (
            abs(item.z - root.z),
            abs(item.x - root.x) + abs(item.y - root.y),
            item.z,
            item.y,
            item.x,
        ),
    )[:256]


def _rigid_stack_shift_candidates(
    root: Placement,
    component: set[int],
    placements: Sequence[Placement],
    pallet: PalletSpec,
    box_gap: float,
) -> tuple[list[float], list[float]]:
    members = [item for item in placements if item.sequence in component]
    outside = [item for item in placements if item.sequence not in component]
    shifts_x = {0.0}
    shifts_y = {0.0}
    for member in members:
        for item in outside:
            overlap_z = min(member.top, item.top) - max(member.z, item.z)
            if overlap_z <= EPSILON:
                continue
            ratio = overlap_z / max(min(member.height, item.height), EPSILON)
            if ratio + EPSILON < WRAP_FACE_CANDIDATE_OVERLAP_RATIO:
                continue
            if min(member.front, item.front) - max(member.y, item.y) > EPSILON:
                if item.right <= member.x + EPSILON:
                    shifts_x.add(item.right + box_gap - member.x)
                elif member.right <= item.x + EPSILON:
                    shifts_x.add(item.x - box_gap - member.right)
            if min(member.right, item.right) - max(member.x, item.x) > EPSILON:
                if item.front <= member.y + EPSILON:
                    shifts_y.add(item.front + box_gap - member.y)
                elif member.front <= item.y + EPSILON:
                    shifts_y.add(item.y - box_gap - member.front)

    supports = [
        item
        for item in outside
        if abs(item.top - root.z) <= EPSILON and _footprints_overlap(item, root)
    ]
    if supports:
        left, right = min(item.x for item in supports), max(item.right for item in supports)
        back, front = min(item.y for item in supports), max(item.front for item in supports)
        shifts_x.update(
            (left - root.x, right - root.right, (left + right - root.length) / 2.0 - root.x)
        )
        shifts_y.update(
            (back - root.y, front - root.front, (back + front - root.width) / 2.0 - root.y)
        )

    # Grow the currently touched support set through equal-height neighbours
    # separated by no more than the configured box gap.  Axis-only group
    # centres let a box bridge a complete support row/column without forcing an
    # unrelated shift on the other axis.
    same_top = [
        item for item in outside if abs(item.top - root.z) <= EPSILON
    ]
    x_group = _connected_support_axis_group(
        supports,
        same_top,
        axis="x",
        box_gap=box_gap,
    )
    if x_group:
        left = min(item.x for item in x_group)
        right = max(item.right for item in x_group)
        shifts_x.update(
            (
                left - root.x,
                right - root.right,
                (left + right - root.length) / 2.0 - root.x,
            )
        )
    y_group = _connected_support_axis_group(
        supports,
        same_top,
        axis="y",
        box_gap=box_gap,
    )
    if y_group:
        back = min(item.y for item in y_group)
        front = max(item.front for item in y_group)
        shifts_y.update(
            (
                back - root.y,
                front - root.front,
                (back + front - root.width) / 2.0 - root.y,
            )
        )

    # Exact face/support targets can be far away and invalid because of a
    # later obstacle.  Preserve deterministic small steps so the compactor can
    # still close part of a large void over successive validated iterations.
    for values in (shifts_x, shifts_y):
        for value in tuple(values):
            if abs(value) <= EPSILON:
                continue
            direction = 1.0 if value > 0.0 else -1.0
            values.add(direction * min(abs(value), box_gap))
            values.add(direction * min(abs(value), 2.0 * box_gap))
            values.add(direction * min(abs(value), 3.0 * box_gap))

    min_x = min(item.x for item in members)
    max_right = max(item.right for item in members)
    min_y = min(item.y for item in members)
    max_front = max(item.front for item in members)
    valid_x = [
        value
        for value in shifts_x
        if min_x + value >= -EPSILON and max_right + value <= pallet.length + EPSILON
    ]
    valid_y = [
        value
        for value in shifts_y
        if min_y + value >= -EPSILON and max_front + value <= pallet.width + EPSILON
    ]
    return (
        sorted(valid_x, key=lambda value: (abs(value), value))[:12],
        sorted(valid_y, key=lambda value: (abs(value), value))[:12],
    )


def _connected_support_axis_group(
    seeds: Sequence[Placement],
    candidates: Sequence[Placement],
    axis: str,
    box_gap: float,
) -> list[Placement]:
    if not seeds:
        return []
    group = {item.sequence: item for item in seeds}
    changed = True
    while changed:
        changed = False
        for candidate in candidates:
            if candidate.sequence in group:
                continue
            for item in group.values():
                if axis == "x":
                    cross_overlap = min(candidate.front, item.front) - max(
                        candidate.y, item.y
                    )
                    axis_gap = max(0.0, candidate.x - item.right, item.x - candidate.right)
                else:
                    cross_overlap = min(candidate.right, item.right) - max(
                        candidate.x, item.x
                    )
                    axis_gap = max(0.0, candidate.y - item.front, item.y - candidate.front)
                if cross_overlap > EPSILON and axis_gap <= box_gap + EPSILON:
                    group[candidate.sequence] = candidate
                    changed = True
                    break
    return list(group.values())


def _rigid_stack_support_relocations(
    root: Placement,
    component: set[int],
    placements: Sequence[Placement],
    pallet: PalletSpec,
    box_gap: float,
) -> list[tuple[float, float, float]]:
    members = [item for item in placements if item.sequence in component]
    outside = [item for item in placements if item.sequence not in component]
    translations: set[tuple[float, float, float]] = set()
    eligible_supports = [
        support for support in outside if support.sequence < root.sequence
    ]
    for support in eligible_supports:
        target_z = support.top
        if target_z > root.z + UPPER_LAYER_HEIGHT_TOLERANCE_MM + EPSILON:
            continue
        x_targets = (
            support.x,
            support.right - root.length,
            (support.x + support.right - root.length) / 2.0,
        )
        y_targets = (
            support.y,
            support.front - root.width,
            (support.y + support.front - root.width) / 2.0,
        )
        for target_x in x_targets:
            for target_y in y_targets:
                dx, dy, dz = target_x - root.x, target_y - root.y, target_z - root.z
                min_x = min(item.x + dx for item in members)
                max_right = max(item.right + dx for item in members)
                min_y = min(item.y + dy for item in members)
                max_front = max(item.front + dy for item in members)
                min_z = min(item.z + dz for item in members)
                max_top = max(item.top + dz for item in members)
                if (
                    min_x >= -EPSILON
                    and max_right <= pallet.length + EPSILON
                    and min_y >= -EPSILON
                    and max_front <= pallet.width + EPSILON
                    and min_z >= -EPSILON
                    and max_top <= pallet.max_height + EPSILON
                ):
                    translations.add(
                        (round(dx, 6), round(dy, 6), round(dz, 6))
                    )

    # A good wrapping position often bridges two adjacent, equal-height boxes.
    # Individual-support centres cannot express that position, so enumerate the
    # outer bounds and centre (including the two gap-edge offsets) of each
    # complete equal-top support group.  Geometry replay below rejects groups
    # whose union does not really provide enough support.
    supports_by_top: dict[float, list[Placement]] = {}
    for support in eligible_supports:
        supports_by_top.setdefault(round(support.top, 6), []).append(support)
    for target_z, support_group in supports_by_top.items():
        if target_z > root.z + UPPER_LAYER_HEIGHT_TOLERANCE_MM + EPSILON:
            continue
        left = min(item.x for item in support_group)
        right = max(item.right for item in support_group)
        back = min(item.y for item in support_group)
        front = max(item.front for item in support_group)
        center_x = (left + right - root.length) / 2.0
        center_y = (back + front - root.width) / 2.0
        x_targets = (left, right - root.length, center_x)
        y_targets = (
            back,
            front - root.width,
            center_y - box_gap / 2.0,
            center_y,
            center_y + box_gap / 2.0,
        )
        for target_x in x_targets:
            for target_y in y_targets:
                dx, dy, dz = target_x - root.x, target_y - root.y, target_z - root.z
                min_x = min(item.x + dx for item in members)
                max_right = max(item.right + dx for item in members)
                min_y = min(item.y + dy for item in members)
                max_front = max(item.front + dy for item in members)
                min_z = min(item.z + dz for item in members)
                max_top = max(item.top + dz for item in members)
                if (
                    min_x >= -EPSILON
                    and max_right <= pallet.length + EPSILON
                    and min_y >= -EPSILON
                    and max_front <= pallet.width + EPSILON
                    and min_z >= -EPSILON
                    and max_top <= pallet.max_height + EPSILON
                ):
                    translations.add(
                        (round(dx, 6), round(dy, 6), round(dz, 6))
                    )
    return sorted(
        translations,
        key=lambda value: (
            abs(value[2]),
            max(0.0, value[2]),
            abs(value[0]) + abs(value[1]),
            value,
        ),
    )[:192]


def _select_support_relocations(
    translations: Sequence[tuple[float, float, float]], limit: int, *, preserve_lower_levels: bool = True,
) -> list[tuple[float, float, float]]:
    """Reserve existing slots for descending levels, not extra path attempts.

    The strict local policy used to spend all slots on tiny same-height shifts.
    Keep most legacy candidates plus bounded X/Y representatives per lower deck.
    Outside this opt-in local policy the historical order is unchanged.
    """
    if not preserve_lower_levels or not _strict_local_active() or len(translations) <= limit:
        return list(translations[:limit])
    representatives = []
    seen = set()
    for value in translations:
        if value[2] >= -EPSILON:
            continue
        signature = (value[2], abs(value[0]) > abs(value[1]))
        if signature not in seen:
            seen.add(signature)
            representatives.append(value)
        if len(representatives) >= min(8, limit):
            break
    selected = list(translations[:max(0, limit-len(representatives))])
    for value in representatives:
        if value not in selected:
            selected.append(value)
    for value in translations:
        if len(selected) >= limit:
            break
        if value not in selected:
            selected.append(value)
    return selected[:limit]


def _refresh_fixed_plan_geometry(
    pallet_id: int,
    placements: Sequence[Placement],
    pallet: PalletSpec,
    support_threshold: float,
    box_gap: float,
    gripper: GripperSpec,
) -> Optional[PalletPlan]:
    ordered = sorted(placements, key=lambda value: value.sequence)
    geometry: list[tuple[float, float, float, float, float, float]] = []
    supports: list[float] = []
    load_path_supports: list[float] = []
    for item in ordered:
        right = item.x + item.length
        front = item.y + item.width
        top = item.z + item.height
        if (
            item.x < -EPSILON
            or item.y < -EPSILON
            or item.z < -EPSILON
            or right > pallet.length + EPSILON
            or front > pallet.width + EPSILON
            or top > pallet.max_height + EPSILON
        ):
            return None
        for (
            placed_x,
            placed_right,
            placed_y,
            placed_front,
            placed_z,
            placed_top,
        ) in geometry:
            if (
                _intervals_overlap(item.z, top, placed_z, placed_top)
                and not _horizontal_gap_ok(
                    item.x,
                    right,
                    item.y,
                    front,
                    placed_x,
                    placed_right,
                    placed_y,
                    placed_front,
                    box_gap,
                )
            ):
                return None
        support, _center_supported = _calculate_support_from_geometry(
            item.x,
            item.y,
            item.z,
            item.length,
            item.width,
            geometry,
        )
        if support + EPSILON < support_threshold:
            return None
        load_path_support = _calculate_load_path_support_from_geometry(
            item.x,
            item.y,
            item.z,
            item.length,
            item.width,
            geometry,
            load_path_supports,
        )
        tool_length, tool_width = gripper.oriented_size(item.rotation_z_deg)
        envelope_length = max(
            item.length, tool_length + 2.0 * gripper.clearance
        )
        envelope_width = max(
            item.width, tool_width + 2.0 * gripper.clearance
        )
        envelope_x = item.x + item.length / 2.0 - envelope_length / 2.0
        envelope_y = item.y + item.width / 2.0 - envelope_width / 2.0
        minimum_tool_z = top + gripper.contact_height
        if any(
            placed_top > minimum_tool_z + EPSILON
            and envelope_x < placed_right - EPSILON
            and envelope_x + envelope_length > placed_x + EPSILON
            and envelope_y < placed_front - EPSILON
            and envelope_y + envelope_width > placed_y + EPSILON
            for placed_x, placed_right, placed_y, placed_front, _placed_z, placed_top in geometry
        ):
            return None
        geometry.append((item.x, right, item.y, front, item.z, top))
        supports.append(support)
        load_path_supports.append(load_path_support)

    # Most translation candidates fail before the end of the replay.  Delay
    # derived interlock and robot-risk values until geometry is fully valid.
    refreshed: list[Placement] = []
    for item, support, load_path_support in zip(
        ordered,
        supports,
        load_path_supports,
    ):
        updated = replace(
            item,
            support_ratio=support,
            load_path_support_ratio=load_path_support,
            interlock_score=_candidate_interlock_score(
                refreshed,
                item.order_id,
                item.x,
                item.y,
                item.z,
                item.length,
                item.width,
                item.rotation_z_deg,
            ),
            robot_access_risk=_robot_body_access_risk(item, refreshed, gripper),
        )
        refreshed.append(updated)
    return PalletPlan(pallet_id, refreshed)


def _wrap_plan_score(
    plan: PalletPlan, pallet: PalletSpec, box_gap: float = 10.0
) -> tuple[float, ...]:
    context = _LOCAL_REFINEMENT.get()
    if context is None:
        return _compute_wrap_plan_score(plan, pallet, box_gap)
    # Full immutable placements include execution order, supports and risk.
    # No cache survives a transaction or is shared with the beam search.
    key = (tuple(plan.placements), pallet, box_gap)
    if key in context.wrap_scores:
        _diagnostic_count("strict_local_score_cache_hits")
        return context.wrap_scores[key]
    score = _compute_wrap_plan_score(plan, pallet, box_gap)
    if len(context.wrap_scores) < 512:
        context.wrap_scores[key] = score
    return score


def _compute_wrap_plan_score(plan,pallet,box_gap=10.0):
    """Complete local proposals use the same normalized merit as final commits."""
    from .quality import plan_key
    return plan_key(plan,pallet,box_gap)


def _wrap_construction_score(
    placements: Sequence[Placement], pallet: PalletSpec
) -> tuple[float, float]:
    if _strict_local_active():
        frontier = ConstructionFrontier()
        excesses = []
        for box in sorted(placements, key=lambda b: b.sequence):
            excesses.append(max(0.0, frontier.bottom - box.top))
            frontier.add(box.z, box.top)
        return round(max(excesses, default=0.0), 6), round(sum(excesses), 6)
    highest_base = 0.0
    maximum_excess = 0.0
    total_excess = 0.0
    upper_start = UPPER_LAYER_START_RATIO * pallet.max_height
    for placement in sorted(placements, key=lambda item: item.sequence):
        tolerance = (
            UPPER_LAYER_HEIGHT_TOLERANCE_MM
            if highest_base >= upper_start - EPSILON
            else 0.0
        )
        excess = max(0.0, highest_base - placement.z - tolerance)
        maximum_excess = max(maximum_excess, excess)
        total_excess += excess
        highest_base = max(highest_base, placement.z)
    return round(maximum_excess, 6), round(total_excess, 6)


def _plan_support_quality_score(
    placements: Sequence[Placement], pallet: PalletSpec, box_gap: float
) -> tuple[float, float, float, float, int]:
    deficits: list[float] = []
    outer_overhangs: list[float] = []
    margin_imbalance = 0.0
    previous: list[Placement] = []
    for item in sorted(placements, key=lambda value: value.sequence):
        if item.z <= EPSILON:
            previous.append(item)
            continue
        effective_support = _effective_support_ratio_with_gap(
            item, previous, box_gap
        )
        deficits.append(
            max(0.0, 1.0 - effective_support)
        )
        supporters = [
            support
            for support in previous
            if abs(support.top - item.z) <= EPSILON
            and _footprints_overlap(support, item)
        ]
        if supporters:
            left = min(support.x for support in supporters)
            right = max(support.right for support in supporters)
            back = min(support.y for support in supporters)
            front = max(support.front for support in supporters)
            x_overhang = max(0.0, left - item.x, item.right - right)
            y_overhang = max(0.0, back - item.y, item.front - front)
            normalized_overhang = max(
                x_overhang / max(pallet.length, EPSILON),
                y_overhang / max(pallet.width, EPSILON),
            )
            outer_overhangs.append(normalized_overhang)
            left_margin = item.x - left
            right_margin = right - item.right
            back_margin = item.y - back
            front_margin = front - item.front
            margin_imbalance += abs(left_margin - right_margin) / max(
                pallet.length, EPSILON
            )
            margin_imbalance += abs(back_margin - front_margin) / max(
                pallet.width, EPSILON
            )
        previous.append(item)
    return (
        round(max(outer_overhangs, default=0.0), 8),
        round(sum(outer_overhangs), 8),
        round(max(deficits, default=0.0), 8),
        round(sum(deficits), 8),
        math.floor(
            margin_imbalance / SUPPORT_MARGIN_IMBALANCE_BUCKET + EPSILON
        ),
    )


def _plan_load_path_support_score(
    placements: Sequence[Placement],
) -> tuple[float, float]:
    """Score support continuity all the way down to the pallet surface.

    A box can have 100% direct contact while resting on a box that itself has
    only 83% effective support.  Direct contact remains the hard geometric
    constraint; this propagated value is a conservative quality preference.
    """
    deficits: list[float] = []
    previous: list[Placement] = []
    for item in sorted(placements, key=lambda value: value.sequence):
        load_path_support = calculate_load_path_support(
            item.x,
            item.y,
            item.z,
            item.length,
            item.width,
            previous,
        )
        if item.z > EPSILON:
            deficits.append(max(0.0, 1.0 - load_path_support))
        previous.append(
            replace(item, load_path_support_ratio=load_path_support)
        )
    return (
        round(max(deficits, default=0.0), 2),
        round(sum(deficits), 2),
    )


def _effective_support_ratio_with_gap(
    item: Placement,
    previous: Sequence[Placement],
    box_gap: float,
) -> float:
    if item.z <= EPSILON:
        return 1.0
    supports = [
        support for support in previous if abs(support.top - item.z) <= EPSILON
    ]
    rectangles: list[tuple[float, float, float, float]] = []
    for support in supports:
        left = max(item.x, support.x)
        right = min(item.right, support.right)
        back = max(item.y, support.y)
        front = min(item.front, support.front)
        if right - left > EPSILON and front - back > EPSILON:
            rectangles.append((left, right, back, front))

    # Treat only internal seams between real, equal-height support boxes as
    # supported for ranking.  Outer overhang remains a real deficit and hard
    # validation continues to use the unadjusted geometric support ratio.
    for index, first in enumerate(supports):
        for second in supports[index + 1 :]:
            left_support, right_support = (
                (first, second) if first.x <= second.x else (second, first)
            )
            horizontal_gap = right_support.x - left_support.right
            overlap_back = max(item.y, first.y, second.y)
            overlap_front = min(item.front, first.front, second.front)
            if (
                horizontal_gap > EPSILON
                and horizontal_gap <= box_gap + EPSILON
                and overlap_front - overlap_back > EPSILON
            ):
                left = max(item.x, left_support.right)
                right = min(item.right, right_support.x)
                if right - left > EPSILON:
                    rectangles.append((left, right, overlap_back, overlap_front))

            back_support, front_support = (
                (first, second) if first.y <= second.y else (second, first)
            )
            vertical_gap = front_support.y - back_support.front
            overlap_left = max(item.x, first.x, second.x)
            overlap_right = min(item.right, first.right, second.right)
            if (
                vertical_gap > EPSILON
                and vertical_gap <= box_gap + EPSILON
                and overlap_right - overlap_left > EPSILON
            ):
                back = max(item.y, back_support.front)
                front = min(item.front, front_support.y)
                if front - back > EPSILON:
                    rectangles.append((overlap_left, overlap_right, back, front))
    if not rectangles:
        return 0.0
    area = _rectangle_union_area(rectangles)
    return min(1.0, area / max(item.length * item.width, EPSILON))


def _plan_directional_restraint_score(
    placements: Sequence[Placement],
    pallet: PalletSpec,
    box_gap: float,
) -> float:
    total = 0.0
    for item in placements:
        neighbours = [other for other in placements if other.sequence != item.sequence]
        total += _directional_face_gap(
            item, neighbours, "negative_x", pallet.length, box_gap
        )
        total += _directional_face_gap(
            item, neighbours, "positive_x", pallet.length, box_gap
        )
        total += _directional_face_gap(
            item, neighbours, "negative_y", pallet.width, box_gap
        )
        total += _directional_face_gap(
            item, neighbours, "positive_y", pallet.width, box_gap
        )
    return total


def _directional_face_gap(
    item: Placement,
    neighbours: Sequence[Placement],
    direction: str,
    axis_limit: float,
    box_gap: float,
) -> float:
    along_x = direction.endswith("x")
    cross_start = item.y if along_x else item.x
    cross_end = item.front if along_x else item.right
    intervals: list[tuple[float, float, float]] = []
    for other in neighbours:
        vertical_overlap = min(item.top, other.top) - max(item.z, other.z)
        if vertical_overlap <= EPSILON:
            continue
        overlap_ratio = vertical_overlap / max(
            min(item.height, other.height), EPSILON
        )
        if overlap_ratio + EPSILON < WRAP_LATERAL_OVERLAP_RATIO:
            continue
        if direction == "positive_x" and other.x >= item.right - EPSILON:
            gap = max(0.0, other.x - item.right)
            start, end = max(item.y, other.y), min(item.front, other.front)
        elif direction == "negative_x" and other.right <= item.x + EPSILON:
            gap = max(0.0, item.x - other.right)
            start, end = max(item.y, other.y), min(item.front, other.front)
        elif direction == "positive_y" and other.y >= item.front - EPSILON:
            gap = max(0.0, other.y - item.front)
            start, end = max(item.x, other.x), min(item.right, other.right)
        elif direction == "negative_y" and other.front <= item.y + EPSILON:
            gap = max(0.0, item.y - other.front)
            start, end = max(item.x, other.x), min(item.right, other.right)
        else:
            continue
        if end - start > EPSILON:
            intervals.append((start, end, gap))
    if not intervals:
        return 1.0
    endpoints = {cross_start, cross_end}
    for start, end, _gap in intervals:
        endpoints.add(max(cross_start, start))
        endpoints.add(min(cross_end, end))
    ordered = sorted(value for value in endpoints if cross_start <= value <= cross_end)
    weighted = 0.0
    for start, end in zip(ordered, ordered[1:]):
        if end - start <= EPSILON:
            continue
        midpoint = (start + end) / 2.0
        gaps = [
            gap
            for interval_start, interval_end, gap in intervals
            if interval_start - EPSILON <= midpoint <= interval_end + EPSILON
        ]
        effective_gap = min(gaps, default=axis_limit)
        excess = max(0.0, effective_gap - box_gap) / max(axis_limit, EPSILON)
        weighted += (end - start) * min(1.0, excess)
    return weighted / max(cross_end - cross_start, EPSILON)


def _plan_support_bridge_imbalance(placements: Sequence[Placement]) -> float:
    """Penalize boxes that bridge several supports mostly on one side."""
    total = 0.0
    previous: list[Placement] = []
    for item in sorted(placements, key=lambda value: value.sequence):
        support_count_priority, imbalance = _support_bridge_priority(
            previous,
            item.x,
            item.y,
            item.z,
            item.length,
            item.width,
        )
        if support_count_priority <= -2:
            total += imbalance
        previous.append(item)
    return total


def _sequence_construction_score(
    placement_groups: Iterable[Sequence[Placement]],
) -> tuple[float, float]:
    maximum_descent = 0.0
    total_descent = 0.0
    for placements in placement_groups:
        highest_base = 0.0
        for placement in sorted(placements, key=lambda item: item.sequence):
            descent = max(0.0, highest_base - placement.z)
            maximum_descent = max(maximum_descent, descent)
            total_descent += descent
            highest_base = max(highest_base, placement.z)
    return round(maximum_descent, 6), round(total_descent, 6)


def _plans_construction_score(plans: Sequence[PalletPlan]) -> tuple[float, float]:
    return _sequence_construction_score(plan.placements for plan in plans)


def calculate_support(
    x: float,
    y: float,
    z: float,
    length: float,
    width: float,
    placements: Sequence[Placement],
) -> tuple[float, bool]:
    """返回箱底支撑面积占比，以及箱底中心是否落在支撑区域。"""
    if z <= EPSILON:
        return 1.0, True

    support_rectangles: list[tuple[float, float, float, float]] = []
    for placement in placements:
        if abs(placement.top - z) > EPSILON:
            continue
        left = max(x, placement.x)
        right = min(x + length, placement.right)
        back = max(y, placement.y)
        front = min(y + width, placement.front)
        if right - left > EPSILON and front - back > EPSILON:
            support_rectangles.append((left, right, back, front))

    if not support_rectangles:
        return 0.0, False
    supported_area = _rectangle_union_area(support_rectangles)
    ratio = min(1.0, supported_area / (length * width))
    center_x = x + length / 2.0
    center_y = y + width / 2.0
    center_supported = any(
        left - EPSILON <= center_x <= right + EPSILON
        and back - EPSILON <= center_y <= front + EPSILON
        for left, right, back, front in support_rectangles
    )
    return ratio, center_supported


def calculate_load_path_support(
    x: float,
    y: float,
    z: float,
    length: float,
    width: float,
    placements: Sequence[Placement],
) -> float:
    """Return area-weighted support continuity down to the pallet surface."""
    if z <= EPSILON:
        return 1.0
    weighted_area = 0.0
    for placement in placements:
        if abs(placement.top - z) > EPSILON:
            continue
        overlap_x = max(
            0.0,
            min(x + length, placement.right) - max(x, placement.x),
        )
        overlap_y = max(
            0.0,
            min(y + width, placement.front) - max(y, placement.y),
        )
        weighted_area += (
            overlap_x
            * overlap_y
            * placement.load_path_support_ratio
        )
    return min(1.0, weighted_area / max(length * width, EPSILON))


def validate_result(result: PackingResult) -> list[str]:
    """检查数量、姿态、边界、碰撞、放置顺序和支撑约束。"""
    errors: list[str] = []
    pallet = result.pallet
    order_map = {order.order_id: order for order in result.orders}
    found_indices = {order_id: Counter() for order_id in order_map}
    approach_settings = ApproachSettings(
        result.transition_height_factor,
        result.transition_horizontal_factor,
        result.vertical_approach_clearance,
        result.squeeze_risk_clearance,
        True,
    )

    for plan in result.pallets:
        ordered = sorted(plan.placements, key=lambda item: item.sequence)
        # Do not let a missing/false historical flag bypass independent replay.
        errors.extend(construction_height_errors(ordered, plan.pallet_id))
        expected_sequences = list(range(1, len(ordered) + 1))
        if [item.sequence for item in ordered] != expected_sequences:
            errors.append(f"垛 {plan.pallet_id} 的码放序号不连续。")
        if result.placement_mode == CONTIGUOUS_MODE:
            compressed_orders: list[str] = []
            for item in ordered:
                if not compressed_orders or compressed_orders[-1] != item.order_id:
                    compressed_orders.append(item.order_id)
            if len(compressed_orders) != len(set(compressed_orders)):
                errors.append(f"垛 {plan.pallet_id} 中同一订单被其他订单打断。")

        previous: list[Placement] = []
        for placement in ordered:
            label = f"垛 {plan.pallet_id} 第 {placement.sequence} 箱"
            if placement.pallet_id != plan.pallet_id:
                errors.append(f"{label} 的 pallet_id 不一致。")
            order = order_map.get(placement.order_id)
            if order is None:
                errors.append(f"{label} 引用了未知订单 {placement.order_id}。")
            else:
                allowed = {
                    (round(length, 6), round(width, 6), round(height, 6), rotation)
                    for length, width, height, rotation in order.orientations()
                }
                actual = (
                    round(placement.length, 6),
                    round(placement.width, 6),
                    round(placement.height, 6),
                    placement.rotation_z_deg,
                )
                if actual not in allowed:
                    errors.append(f"{label} 的尺寸或旋转角与订单不一致。")
                found_indices[order.order_id][placement.box_index] += 1

            if not 0.0 <= placement.interlock_score <= 1.0 + EPSILON:
                errors.append(f"{label} 的交错评分超出 [0, 1]。")

            if placement.x < -EPSILON or placement.y < -EPSILON or placement.z < -EPSILON:
                errors.append(f"{label} 出现负坐标。")
            if placement.right > pallet.length + EPSILON:
                errors.append(f"{label} 超出托盘长度。")
            if placement.front > pallet.width + EPSILON:
                errors.append(f"{label} 超出托盘宽度。")
            if placement.top > pallet.max_height + EPSILON:
                errors.append(f"{label} 超出最大高度。")

            for prior in previous:
                if not _boxes_respect_gap(placement, prior, result.box_gap):
                    errors.append(
                        f"{label} 与第 {prior.sequence} 箱发生碰撞或小于"
                        f" {result.box_gap:g} mm 箱间间隙。"
                    )
            support, _center_supported = calculate_support(
                placement.x,
                placement.y,
                placement.z,
                placement.length,
                placement.width,
                previous,
            )
            if support + EPSILON < result.support_ratio_threshold:
                errors.append(f"{label} 的支撑不满足约束。")
            if abs(support - placement.support_ratio) > 1e-5:
                errors.append(f"{label} 记录的支撑率与几何计算不一致。")
            load_path_support = calculate_load_path_support(
                placement.x,
                placement.y,
                placement.z,
                placement.length,
                placement.width,
                previous,
            )
            if (
                abs(load_path_support - placement.load_path_support_ratio)
                > 1e-5
            ):
                errors.append(
                    f"{label} 记录的承载链支撑率与几何计算不一致。"
                )
            interlock = _candidate_interlock_score(
                previous,
                placement.order_id,
                placement.x,
                placement.y,
                placement.z,
                placement.length,
                placement.width,
                placement.rotation_z_deg,
            )
            if abs(interlock - placement.interlock_score) > 1e-5:
                errors.append(f"{label} 记录的交错评分与几何计算不一致。")
            if (
                placement.transition_pose_value is not None
                and not transition_respects_squeeze_risks(
                    placement.transition_pose,
                    placement,
                    previous,
                    approach_settings,
                )
            ):
                errors.append(f"{label} 的过渡点没有从挤压风险侧的相反方向靠入。")
            if placement.transition_pose_value is None:
                if not gripper_path_is_clear(placement, previous, result.gripper):
                    errors.append(f"{label} 的夹具垂直进场包络会碰到已码放纸箱。")
            elif not transition_path_is_clear(
                placement.transition_pose,
                placement,
                previous,
                result.gripper,
            ):
                errors.append(f"{label} 的过渡点到码放点MoveL扫掠路径不安全。")
            previous.append(placement)

    for order in result.orders:
        expected = Counter(range(1, order.quantity + 1))
        if found_indices[order.order_id] != expected:
            errors.append(
                f"订单 {order.order_id} 的箱号不完整："
                f"期望 {dict(expected)}，实际 {dict(found_indices[order.order_id])}。"
            )
    allowed_runs = 1 if result.placement_mode == CONTIGUOUS_MODE else 2
    run_counts = _result_delivery_run_counts(result.pallets)
    for order_id, run_count in run_counts.items():
        if run_count > allowed_runs:
            errors.append(
                f"订单 {order_id} 被拆成 {run_count} 个送料批次，超过模式上限 {allowed_runs}。"
            )
    return errors


def gripper_path_is_clear(
    placement: Placement,
    previous: Sequence[Placement],
    gripper: GripperSpec,
) -> bool:
    """检查夹具随纸箱从正上方垂直下降到目标位时是否碰到先放纸箱。"""
    x, y, minimum_tool_z, length, width = gripper.approach_envelope(placement)
    right = x + length
    front = y + width
    return not any(
        item.top > minimum_tool_z + EPSILON
        and x < item.right - EPSILON
        and right > item.x + EPSILON
        and y < item.front - EPSILON
        and front > item.y + EPSILON
        for item in previous
    )


def _robot_body_access_risk(
    placement: Placement,
    previous: Sequence[Placement],
    gripper: GripperSpec,
) -> float:
    envelope_x, envelope_y, minimum_tool_z, length, width = (
        gripper.approach_envelope(placement)
    )
    return _robot_body_access_risk_from_envelope(
        previous,
        envelope_x,
        envelope_y,
        length,
        width,
        minimum_tool_z,
        gripper,
    )


def _robot_body_access_risk_from_envelope(
    previous: Sequence[Placement],
    envelope_x: float,
    envelope_y: float,
    envelope_length: float,
    envelope_width: float,
    minimum_tool_z: float,
    gripper: GripperSpec,
) -> float:
    """估算目标周围局部高墙对六轴机器人本体形成的压迫感。

    分别计算左、右、后、前四个方向。高差越大、侧向净距越小、同时受压
    方向越多，风险越高；对角线或足够远的高箱不会因全垛高度而误伤补空。
    """
    envelope_right = envelope_x + envelope_length
    envelope_front = envelope_y + envelope_width
    influence_radius = max(
        envelope_length,
        envelope_width,
        gripper.length,
        gripper.width,
    ) / 2.0 + 150.0
    distance_cushion = max(60.0, gripper.body_height)
    directional = {"left": 0.0, "right": 0.0, "back": 0.0, "front": 0.0}

    for item in previous:
        vertical_excess = item.top - minimum_tool_z
        if vertical_excess <= EPSILON:
            continue
        overlaps_x = (
            envelope_x < item.right - EPSILON
            and envelope_right > item.x + EPSILON
        )
        overlaps_y = (
            envelope_y < item.front - EPSILON
            and envelope_front > item.y + EPSILON
        )
        if overlaps_x and overlaps_y:
            # 正常候选会先被夹具硬碰撞检查排除；保留大值防止重排后漏判。
            return 1_000_000.0

        direction: Optional[str] = None
        distance = math.inf
        if overlaps_y:
            if item.right <= envelope_x + EPSILON:
                direction = "left"
                distance = max(0.0, envelope_x - item.right)
            elif item.x >= envelope_right - EPSILON:
                direction = "right"
                distance = max(0.0, item.x - envelope_right)
        elif overlaps_x:
            if item.front <= envelope_y + EPSILON:
                direction = "back"
                distance = max(0.0, envelope_y - item.front)
            elif item.y >= envelope_front - EPSILON:
                direction = "front"
                distance = max(0.0, item.y - envelope_front)
        if direction is None or distance > influence_radius + EPSILON:
            continue
        pressure = vertical_excess / (distance + distance_cushion)
        directional[direction] = max(directional[direction], pressure)

    sides = sorted(directional.values(), reverse=True)
    weights = (1.0, 0.5, 0.25, 0.125)
    return sum(weight * value for weight, value in zip(weights, sides))


def _validate_individual_fit(pallet: PalletSpec, orders: Sequence[Order]) -> None:
    for order in orders:
        fits = any(
            length <= pallet.length + EPSILON
            and width <= pallet.width + EPSILON
            and height <= pallet.max_height + EPSILON
            for length, width, height, _rotation in order.orientations()
        )
        if not fits:
            raise ValueError(
                f"订单 {order.order_id} 的单箱 {order.length:g}×{order.width:g}×{order.height:g} mm "
                "无法以正放姿态装入空垛。"
            )


def _best_candidates_for_order(
    state: _SearchState,
    order: Order,
    pallet: PalletSpec,
    support_ratio: float,
    box_gap: float,
    anchor_limit_override: Optional[int] = None,
    gripper: Optional[GripperSpec] = None,
    prefer_center_new: bool = False,
    new_pallet_candidate_limit: int = 1,
    search_strategy: str = "legacy",
    strict_construction_height: bool = False,
) -> list[_Candidate]:
    hits_before = _best_candidates_for_order_cached.cache_info().hits
    cached = _best_candidates_for_order_cached(
        state,
        order,
        pallet,
        support_ratio,
        box_gap,
        anchor_limit_override,
        gripper or GripperSpec(),
        prefer_center_new,
        new_pallet_candidate_limit,
        search_strategy,
        strict_construction_height,
    )
    if _best_candidates_for_order_cached.cache_info().hits > hits_before:
        _diagnostic_count("candidate_cache_hits")
    return list(cached)


@lru_cache(maxsize=4096)
def _best_candidates_for_order_cached(
    state: _SearchState,
    order: Order,
    pallet: PalletSpec,
    support_ratio: float,
    box_gap: float,
    anchor_limit_override: Optional[int],
    active_gripper: GripperSpec,
    prefer_center_new: bool,
    new_pallet_candidate_limit: int,
    search_strategy: str,
    strict_construction_height: bool = False,
) -> tuple[_Candidate, ...]:
    _diagnostic_count("candidate_cache_misses")
    existing: list[_Candidate] = []
    remaining_count = max(
        1,
        order.quantity
        - sum(
            item.order_id == order.order_id
            for search_pallet in state.pallets
            for item in search_pallet.placements
        ),
    )
    placed_count = sum(len(item.placements) for item in state.pallets)
    if anchor_limit_override is not None:
        anchor_limit = anchor_limit_override
    elif placed_count <= 20:
        anchor_limit = MAX_ANCHORS_SMALL
    elif placed_count <= 50:
        anchor_limit = MAX_ANCHORS_MEDIUM
    else:
        anchor_limit = MAX_ANCHORS_LARGE
    for pallet_index, search_pallet in enumerate(state.pallets):
        for length, width, height, rotation in order.orientations():
            existing.extend(
                _candidate_positions(
                    pallet_index,
                    search_pallet,
                    pallet,
                    length,
                    width,
                    height,
                    rotation,
                    support_ratio,
                    box_gap,
                    anchor_limit,
                    active_gripper,
                    order.order_id,
                    remaining_count,
                    search_strategy,
                    strict_construction_height,
                )
            )
    existing.sort(key=lambda item: item.local_score)
    selected: list[_Candidate] = []
    seen_candidates: set[tuple] = set()

    def add_candidate(candidate: _Candidate) -> None:
        key = (
            candidate.pallet_index,
            candidate.x,
            candidate.y,
            candidate.z,
            candidate.rotation_z_deg,
        )
        if key not in seen_candidates and len(selected) < EXISTING_CANDIDATES_PER_ORDER:
            seen_candidates.add(key)
            selected.append(candidate)

    if existing:
        add_candidate(existing[0])
    # 除综合最优外，保留沿 X、沿 Y 扩展和另一旋转方向的代表，供全局束搜索组合。
    if existing:
        for rotation in sorted({item.rotation_z_deg for item in existing}):
            oriented = [item for item in existing if item.rotation_z_deg == rotation]
            for key_function in (
                lambda item: item.local_score,
                lambda item: (item.local_score[0], item.z, item.y, item.x),
                lambda item: (item.local_score[0], item.z, item.x, item.y),
            ):
                add_candidate(min(oriented, key=key_function))
        for key_function in (
            lambda item: (item.local_score[0], item.z, item.y, item.x, item.rotation_z_deg),
            lambda item: (item.local_score[0], item.z, item.x, item.y, item.rotation_z_deg),
            lambda item: (
                item.local_score[0],
                item.z,
                item.rotation_z_deg,
                item.local_score,
            ),
        ):
            if len(selected) >= EXISTING_CANDIDATES_PER_ORDER:
                break
            add_candidate(min(existing, key=key_function))
    for candidate in existing:
        if len(selected) >= EXISTING_CANDIDATES_PER_ORDER:
            break
        add_candidate(candidate)

    new_pallet_index = len(state.pallets)
    new_candidates = []
    for length, width, height, rotation in order.orientations():
        if (
            length > pallet.length + EPSILON
            or width > pallet.width + EPSILON
            or height > pallet.max_height + EPSILON
        ):
            continue
        mixed_template = _mixed_template_available(
            pallet, length, width, rotation, box_gap
        )
        if prefer_center_new:
            origins = (
                ((pallet.length - length) / 2.0, (pallet.width - width) / 2.0),
            )
        elif mixed_template:
            origins = ((0.0, 0.0),)
        else:
            origins = _uniform_grid_phase_origins(pallet, length, width, box_gap)
        for x, y in origins:
            if prefer_center_new:
                center_penalty = 0.0
                phase_pattern_penalty = 0
                split_slack = 0.0
            elif mixed_template:
                center_penalty = 0.0
                phase_pattern_penalty = 0
                split_slack = 0.0
            else:
                center_penalty = _grid_phase_center_penalty(
                    pallet, length, width, box_gap, x, y
                )
                phase_pattern_penalty, split_slack = _grid_phase_pattern_score(
                    pallet, length, width, box_gap, x, y
                )
            new_candidates.append(
                _Candidate(
                    pallet_index=new_pallet_index,
                    x=x,
                    y=y,
                    z=0.0,
                    length=length,
                    width=width,
                    height=height,
                    rotation_z_deg=rotation,
                    support_ratio=1.0,
                    interlock_score=0.0,
                    robot_access_risk=0.0,
                    local_score=(
                        height,
                        phase_pattern_penalty,
                        round(split_slack, 6),
                        round(center_penalty, 6),
                        rotation,
                        round(y, 6),
                        round(x, 6),
                    ),
                )
            )
    ranked_new = sorted(new_candidates, key=lambda item: item.local_score)
    selected_new = [ranked_new[0]]
    if new_pallet_candidate_limit > 1 and not prefer_center_new:
        centered_new = min(
            ranked_new,
            key=lambda item: (
                _grid_phase_center_penalty(
                    pallet,
                    item.length,
                    item.width,
                    box_gap,
                    item.x,
                    item.y,
                ),
                item.local_score,
            ),
        )
        if (
            centered_new.x,
            centered_new.y,
            centered_new.rotation_z_deg,
        ) != (
            selected_new[0].x,
            selected_new[0].y,
            selected_new[0].rotation_z_deg,
        ):
            selected_new.append(centered_new)
    selected_new = selected_new[: max(1, new_pallet_candidate_limit)]
    if not state.pallets:
        return tuple(selected_new)
    return tuple(selected + selected_new)


def _greedy_baseline_states(
    pallet: PalletSpec,
    orders: Sequence[Order],
    support_ratio: float,
    box_gap: float,
    gripper: GripperSpec,
    serial_pallets: bool,
    executor: Optional[Executor],
    preferred_foundation_ids: Sequence[str] = (),
    search_strategy: str = "hybrid",
    strict_construction_height: bool = False,
) -> list[_SearchState]:
    quantity_variant = sorted(
        orders,
        key=lambda item: (
            -item.quantity,
            -item.length * item.width,
            -item.height,
            item.order_id,
        ),
    )
    adjacent_quantity_variants: list[list[Order]] = []
    if len(quantity_variant) >= 2:
        adjacent = list(quantity_variant)
        adjacent[-2], adjacent[-1] = adjacent[-1], adjacent[-2]
        adjacent_quantity_variants.append(adjacent)
    preferred_ids = tuple(dict.fromkeys(
        member for rule in preferred_foundation_ids
        for member in (rule.members if isinstance(rule, FoundationRule) else (rule,))))
    preferred_variants = tuple(
        [
            next(order for order in orders if order.order_id == preferred_id),
            *[order for order in quantity_variant if order.order_id != preferred_id],
        ]
        for preferred_id in preferred_ids
        if any(order.order_id == preferred_id for order in orders)
    )
    variants = (
        *preferred_variants,
        quantity_variant,
        *adjacent_quantity_variants,
        sorted(orders, key=lambda item: (-item.length * item.width, -item.height, item.order_id)),
        sorted(orders, key=lambda item: (-item.unit_volume, -item.length * item.width, item.order_id)),
        sorted(orders, key=lambda item: (-item.height, -item.length * item.width, item.order_id)),
        list(orders),
        list(reversed(orders)),
    )
    unique_variants: list[list[Order]] = []
    seen: set[tuple[str, ...]] = set()
    for variant in variants:
        signature = tuple(order.order_id for order in variant)
        if signature not in seen:
            seen.add(signature)
            unique_variants.append(list(variant))

    tasks = [
        (
            tuple(variant),
            pallet,
            support_ratio,
            box_gap,
            gripper,
            serial_pallets,
            search_strategy,
            strict_construction_height,
        )
        for variant in unique_variants
    ]
    return _map_tasks(executor, _baseline_variant_task, tasks)


def _baseline_variant_task(args) -> _SearchState:
    strict_construction_height = args[7] if len(args) > 7 else False
    (
        variant,
        pallet,
        support_ratio,
        box_gap,
        gripper,
        serial_pallets,
        search_strategy,
    ) = args[:7]
    initial = _SearchState((), tuple(order.quantity for order in variant))
    first_variants = _place_whole_order_task(
        (
            initial,
            tuple(variant),
            0,
            pallet,
            support_ratio,
            box_gap,
            gripper,
            serial_pallets,
            search_strategy,
            strict_construction_height,
        )
    )
    completed: list[_SearchState] = []
    for state in first_variants:
        for order_index in range(1, len(variant)):
            state = _place_whole_order_greedily(
                state,
                variant,
                order_index,
                pallet,
                support_ratio,
                box_gap,
                gripper,
                serial_pallets=serial_pallets,
                search_strategy=search_strategy,
                strict_construction_height=strict_construction_height,
            )
        completed.append(state)
    return min(completed, key=lambda item: _final_state_score(item, pallet, box_gap=box_gap))


def _map_tasks(executor: Optional[Executor], function, tasks):
    if executor is None:
        return [function(task) for task in tasks]
    try:
        return list(executor.map(function, tasks, chunksize=1))
    except Exception:
        # Conda/打包环境若禁用子进程，自动退回单进程，避免应用直接失败。
        return [function(task) for task in tasks]






def _candidate_positions(*args, **kwargs) -> list[_Candidate]:
    # The same pallet/SKU geometry is queried by the block fallback, single
    # fallback and multiple order permutations. Reuse exact computations only;
    # this neither removes anchors nor changes ranking/search breadth.
    before = _candidate_positions_cached.cache_info().hits
    result = _candidate_positions_cached(*args, **kwargs)
    if _candidate_positions_cached.cache_info().hits > before:
        _diagnostic_count("pallet_geometry_cache_hits")
    return list(result)


@lru_cache(maxsize=4096)
def _candidate_positions_cached(
    pallet_index: int,
    search_pallet: _SearchPallet,
    pallet: PalletSpec,
    length: float,
    width: float,
    height: float,
    rotation: int,
    support_threshold: float,
    box_gap: float,
    anchor_limit: int,
    gripper: GripperSpec,
    order_id: str,
    remaining_count: int = 1,
    search_strategy: str = "legacy",
    strict_construction_height: bool = False,
) -> list[_Candidate]:
    _diagnostic_count("candidate_position_calls")
    placements = search_pallet.placements
    anchors = _generate_anchors(
        placements,
        length,
        width,
        pallet,
        box_gap,
        anchor_limit,
        order_id,
        remaining_count,
        search_strategy,
    )
    _diagnostic_count("anchors_generated", len(anchors))
    candidates: list[_Candidate] = []
    old_height = search_pallet.used_height
    geometry = search_pallet.geometry
    tool_length, tool_width = gripper.oriented_size(rotation)
    envelope_length = max(length, tool_length + 2.0 * gripper.clearance)
    envelope_width = max(width, tool_width + 2.0 * gripper.clearance)
    ranked_anchors: list[
        tuple[
            tuple[float, ...],
            float,
            float,
            float,
            float,
            float,
            tuple[int, float],
        ]
    ] = []
    for x, y in anchors:
        right = x + length
        front = y + width
        landing_z = _landing_height(x, right, y, front, geometry)
        if not allows_landing(landing_z, height, search_pallet, strict_construction_height):
            _diagnostic_count("candidate_rejected_construction_height")
            continue
        landing_top = landing_z + height
        normalized_center_distance = _anchor_group_center_distance(
            pallet,
            x,
            y,
            length,
            width,
            box_gap,
            remaining_count,
        )
        upper_cluster_gap = (
            _prospective_upper_cluster_gap(
                placements,
                pallet,
                x,
                y,
                landing_z,
                length,
                width,
                height,
            )
            if old_height >= UPPER_LAYER_START_RATIO * pallet.max_height
            else 0.0
        )
        lateral_side_gap = _prospective_lateral_side_gap(
            placements,
            pallet,
            x,
            y,
            landing_z,
            length,
            width,
            height,
        )
        early_lateral_side_gap = (
            lateral_side_gap
            if old_height >= UPPER_LAYER_START_RATIO * pallet.max_height
            and remaining_count <= 1
            else 0.0
        )
        support_bridge_priority = (
            _support_bridge_priority(
                placements, x, y, landing_z, length, width
            )
            if old_height >= UPPER_LAYER_START_RATIO * pallet.max_height
            and remaining_count <= 1
            else (0, 0.0)
        )
        inherited_column_anchor = any(
            item.order_id == order_id
            and item.rotation_z_deg == rotation
            and abs(item.length - length) <= EPSILON
            and abs(item.width - width) <= EPSILON
            and abs(item.x - x) <= EPSILON
            and abs(item.y - y) <= EPSILON
            and abs(item.top - landing_z) <= EPSILON
            for item in placements
        )
        ranked_anchors.append(
            (
                (
                    _candidate_height_priority(
                        max(0.0, landing_top - old_height), old_height, pallet
                    ),
                    int(not inherited_column_anchor),
                    round(upper_cluster_gap, 6),
                    round(early_lateral_side_gap, 6),
                    *support_bridge_priority,
                    round(landing_z, 6),
                    round(normalized_center_distance, 6),
                    round(x + y, 6),
                ),
                x,
                y,
                landing_z,
                upper_cluster_gap,
                lateral_side_gap,
                support_bridge_priority,
            )
        )
    ranked_anchors.sort(key=lambda item: item[0])

    # 先用便宜的落箱高度预筛选，再执行碰撞、支撑和夹具检查。
    _diagnostic_count("anchors_shortlisted", min(anchor_limit, len(ranked_anchors)))
    for (
        _rank,
        x,
        y,
        z,
        upper_cluster_gap,
        lateral_side_gap,
        support_bridge_priority,
    ) in ranked_anchors[:anchor_limit]:
        right = x + length
        front = y + width
        if z + height > pallet.max_height + EPSILON:
            _diagnostic_count("candidate_rejected_height")
            continue
        top = z + height
        collision = False
        for placed_x, placed_right, placed_y, placed_front, placed_z, placed_top in geometry:
            if (
                z < placed_top - EPSILON
                and top > placed_z + EPSILON
                and not _horizontal_gap_ok(
                    x,
                    right,
                    y,
                    front,
                    placed_x,
                    placed_right,
                    placed_y,
                    placed_front,
                    box_gap,
                )
            ):
                collision = True
                break
        if collision:
            _diagnostic_count("candidate_rejected_collision")
            continue
        support, center_supported = _calculate_support_from_geometry(
            x, y, z, length, width, geometry
        )
        if support + EPSILON < support_threshold:
            _diagnostic_count("candidate_rejected_support")
            continue
        if not center_supported:
            _diagnostic_count("candidate_center_gap_accepted")
        envelope_x = x + length / 2.0 - envelope_length / 2.0
        envelope_y = y + width / 2.0 - envelope_width / 2.0
        minimum_tool_z = top + gripper.contact_height
        if any(
            placed_top > minimum_tool_z + EPSILON
            and envelope_x < placed_right - EPSILON
            and envelope_x + envelope_length > placed_x + EPSILON
            and envelope_y < placed_front - EPSILON
            and envelope_y + envelope_width > placed_y + EPSILON
            for placed_x, placed_right, placed_y, placed_front, _placed_z, placed_top in geometry
        ):
            _diagnostic_count("candidate_rejected_gripper_envelope")
            continue
        new_height = max(old_height, top)
        height_increase = new_height - old_height
        robot_access_risk = _robot_body_access_risk_from_envelope(
            placements,
            envelope_x,
            envelope_y,
            envelope_length,
            envelope_width,
            minimum_tool_z,
            gripper,
        )
        severe_robot_risk = max(
            0.0, robot_access_risk - ROBOT_ACCESS_SAFE_RISK
        )
        height_priority = _candidate_height_priority(
            height_increase, old_height, pallet
        )
        meaningful_height_increase = (
            int(height_increase > EPSILON)
            if old_height < UPPER_LAYER_START_RATIO * pallet.max_height
            else int(height_priority > 0)
        )
        early_lateral_side_gap = (
            lateral_side_gap
            if old_height >= UPPER_LAYER_START_RATIO * pallet.max_height
            and remaining_count <= 1
            else 0.0
        )
        late_lateral_side_gap = 0.0
        layer_fragmentation = _prospective_layer_fragmentation(
            placements, x, y, z, length, width
        )
        platform_layer_coverage, platform_plan_coverage = (
            _support_platform_coverage_penalties(
                placements,
                pallet,
                x,
                y,
                z,
                length,
                width,
                height,
            )
            if z < UPPER_LAYER_START_RATIO * pallet.max_height
            else (0.0, 0.0)
        )
        orientation_diversity = _prospective_orientation_diversity(
            placements, order_id, z, rotation
        )
        if not _mixed_template_available(pallet, length, width, rotation, box_gap):
            orientation_diversity = 0.0
        orientation_penalty = _layer_orientation_consistency_penalty(
            placements,
            pallet,
            order_id,
            z,
            length,
            width,
            rotation,
            box_gap,
        )
        inherits_uniform_support = _inherits_uniform_support_layer(
            placements,
            pallet,
            order_id,
            z,
            length,
            width,
            rotation,
            box_gap,
        )
        group_support_priority = _prospective_group_support_priority(
            placements,
            geometry,
            pallet,
            order_id,
            x,
            y,
            z,
            length,
            width,
            height,
            rotation,
            box_gap,
            support_threshold,
            remaining_count,
        )
        layer_start_penalty = _layer_start_anchor_penalty(
            placements, pallet, order_id, z, x, y, length, width, box_gap
        )
        grid_alignment_penalty = _same_layer_grid_alignment_penalty(
            placements,
            pallet,
            order_id,
            z,
            length,
            width,
            rotation,
            x,
            y,
            box_gap,
        )
        template_priority = _layer_template_priority(
            placements,
            pallet,
            order_id,
            z,
            length,
            width,
            rotation,
            x,
            y,
            box_gap,
        )
        interlock_score = _candidate_interlock_score(
            placements,
            order_id,
            x,
            y,
            z,
            length,
            width,
            rotation,
        )
        candidates.append(
            _Candidate(
                pallet_index=pallet_index,
                x=x,
                y=y,
                z=z,
                length=length,
                width=width,
                height=height,
                rotation_z_deg=rotation,
                support_ratio=support,
                interlock_score=interlock_score,
                robot_access_risk=robot_access_risk,
                local_score=(
                    round(severe_robot_risk, 6),
                    height_priority,
                    meaningful_height_increase,
                    round(upper_cluster_gap, 6),
                    round(early_lateral_side_gap, 6),
                    *support_bridge_priority,
                    round(height_increase, 6),
                    round(z, 6),
                    round(late_lateral_side_gap, 6),
                    template_priority,
                    orientation_penalty,
                    -round(support, 6) if inherits_uniform_support else 0.0,
                    *group_support_priority,
                    round(grid_alignment_penalty, 6),
                    -round(orientation_diversity, 6),
                    round(layer_fragmentation, 6),
                    round(platform_layer_coverage, 6),
                    round(platform_plan_coverage, 6),
                    -round(support, 6),
                    round(robot_access_risk, 6),
                    layer_start_penalty,
                    round(new_height, 6),
                    round(x + y, 6),
                    round(y, 6),
                    round(x, 6),
                    rotation,
                    pallet_index,
                ),
            )
        )
        _diagnostic_count("candidate_accepted")
    return candidates


def _landing_height(
    x: float,
    right: float,
    y: float,
    front: float,
    geometry: Sequence[tuple[float, float, float, float, float, float]],
) -> float:
    return max(
        (
            placed_top
            for placed_x, placed_right, placed_y, placed_front, _placed_z, placed_top in geometry
            if x < placed_right - EPSILON
            and right > placed_x + EPSILON
            and y < placed_front - EPSILON
            and front > placed_y + EPSILON
        ),
        default=0.0,
    )


def _candidate_height_priority(
    height_increase: float,
    old_height: float,
    pallet: PalletSpec,
) -> float:
    """上部区域把 25 mm 内的小高度差视为同档，再比较可达性与紧凑度。"""
    if old_height < UPPER_LAYER_START_RATIO * pallet.max_height:
        return round(height_increase, 6)
    return float(
        math.floor(height_increase / UPPER_LAYER_HEIGHT_TOLERANCE_MM + EPSILON)
    )


def _prospective_upper_cluster_gap(
    placements: Sequence[Placement],
    pallet: PalletSpec,
    x: float,
    y: float,
    z: float,
    length: float,
    width: float,
    height: float,
) -> float:
    """测量候选与相近基础高度箱体的最短水平净距，不把正下方支撑箱算作同层伙伴。"""
    nearby = [
        item
        for item in placements
        if abs(item.z - z) <= max(height, item.height) + EPSILON
        and abs(item.top - z) > EPSILON
    ]
    if not nearby:
        return 0.0
    right = x + length
    front = y + width
    gap = min(
        math.hypot(
            max(0.0, item.x - right, x - item.right),
            max(0.0, item.y - front, y - item.front),
        )
        for item in nearby
    )
    return gap / max(math.hypot(pallet.length, pallet.width), EPSILON)


def _prospective_lateral_side_gap(
    placements: Sequence[Placement],
    pallet: PalletSpec,
    x: float,
    y: float,
    z: float,
    length: float,
    width: float,
    height: float,
) -> float:
    """Nearest meaningful side restraint for wrapping-film compactness.

    A box that only touches another box at its top/bottom edge has no useful
    lateral restraint.  Neighbours therefore count only when their vertical
    overlap covers at least a quarter of the shorter box.  The score is the
    normalized side gap; zero is direct side contact and one means isolated.
    """
    right, front, top = x + length, y + width, z + height
    side_gaps: list[float] = []
    for item in placements:
        vertical_overlap = min(top, item.top) - max(z, item.z)
        if vertical_overlap <= EPSILON:
            continue
        overlap_ratio = vertical_overlap / max(min(height, item.height), EPSILON)
        if overlap_ratio + EPSILON < WRAP_LATERAL_OVERLAP_RATIO:
            continue
        overlap_y = min(front, item.front) - max(y, item.y)
        if overlap_y > EPSILON:
            gap_x = max(0.0, item.x - right, x - item.right)
            side_gaps.append(gap_x / max(pallet.length, EPSILON))
        overlap_x = min(right, item.right) - max(x, item.x)
        if overlap_x > EPSILON:
            gap_y = max(0.0, item.y - front, y - item.front)
            side_gaps.append(gap_y / max(pallet.width, EPSILON))
    return min(1.0, min(side_gaps, default=1.0))


def _support_bridge_priority(
    placements: Sequence[Placement],
    x: float,
    y: float,
    z: float,
    length: float,
    width: float,
) -> tuple[int, float]:
    right, front = x + length, y + width
    areas: list[float] = []
    for item in placements:
        if abs(item.top - z) > EPSILON:
            continue
        overlap_x = min(right, item.right) - max(x, item.x)
        overlap_y = min(front, item.front) - max(y, item.y)
        if overlap_x > EPSILON and overlap_y > EPSILON:
            areas.append(overlap_x * overlap_y)
    if not areas:
        return (0, 0.0)
    total = sum(areas)
    imbalance = max(areas) / max(total, EPSILON) - 1.0 / len(areas)
    return (-min(len(areas), 3), round(imbalance, 6))


def _state_lateral_isolation_score(
    state: _SearchState, pallet: PalletSpec
) -> tuple[float, float]:
    values: list[float] = []
    for search_pallet in state.pallets:
        for index, item in enumerate(search_pallet.placements):
            others = (
                search_pallet.placements[:index]
                + search_pallet.placements[index + 1 :]
            )
            values.append(
                _prospective_lateral_side_gap(
                    others,
                    pallet,
                    item.x,
                    item.y,
                    item.z,
                    item.length,
                    item.width,
                    item.height,
                )
            )
    if not values:
        return (0.0, 0.0)
    return round(sum(values) / len(values), 8), round(max(values), 8)


def _support_platform_coverage_penalties(
    placements: Sequence[Placement],
    pallet: PalletSpec,
    x: float,
    y: float,
    z: float,
    length: float,
    width: float,
    height: float,
) -> tuple[float, float]:
    """下中部按几何体积展开支撑平台。

    在上部区域该项归零，避免为了“看起来居中”把少量尾箱放到孤立一侧。
    """
    candidate_center = (x + length / 2.0, y + width / 2.0)
    candidate_volume = length * width * height
    layer = [item for item in placements if abs(item.z - z) <= EPSILON]
    layer_penalty = _geometric_center_offset(
        [
            *((item.center[0], item.center[1], item.volume) for item in layer),
            (candidate_center[0], candidate_center[1], candidate_volume),
        ],
        pallet,
    )
    plan_penalty = _geometric_center_offset(
        [
            *((item.center[0], item.center[1], item.volume) for item in placements),
            (candidate_center[0], candidate_center[1], candidate_volume),
        ],
        pallet,
    )
    return layer_penalty, plan_penalty


def _prospective_layer_fragmentation(
    placements: Sequence[Placement],
    x: float,
    y: float,
    z: float,
    length: float,
    width: float,
) -> float:
    layer = [item for item in placements if abs(item.z - z) <= EPSILON]
    left = min([x, *(item.x for item in layer)])
    right = max([x + length, *(item.right for item in layer)])
    back = min([y, *(item.y for item in layer)])
    front = max([y + width, *(item.front for item in layer)])
    bounding_area = (right - left) * (front - back)
    occupied_area = length * width + sum(item.length * item.width for item in layer)
    return 1.0 - min(1.0, occupied_area / max(bounding_area, EPSILON))


def _prospective_orientation_diversity(
    placements: Sequence[Placement],
    order_id: str,
    z: float,
    rotation: int,
) -> float:
    rotations = [
        item.rotation_z_deg
        for item in placements
        if item.order_id == order_id and abs(item.z - z) <= EPSILON
    ]
    rotations.append(rotation)
    if len(rotations) < 2:
        return 0.0
    counts = [rotations.count(value) for value in set(rotations)]
    return 1.0 - max(counts) / len(rotations)


def _layer_template_priority(
    placements: Sequence[Placement],
    pallet: PalletSpec,
    order_id: str,
    z: float,
    length: float,
    width: float,
    rotation: int,
    x: float,
    y: float,
    box_gap: float,
) -> int:
    """为可提高单层容量的混合方向层型提供确定性交替优先级。"""
    original_length, original_width = (
        (length, width) if rotation % 180 == 0 else (width, length)
    )
    layer_levels = sorted(
        {
            round(item.z, 6)
            for item in placements
            if item.order_id == order_id
        }
        | {round(z, 6)}
    )
    layer_index = layer_levels.index(round(z, 6))
    preferred_swap = layer_index % 2 == 1
    preferred = _mixed_layer_templates(
        pallet, original_length, original_width, box_gap, preferred_swap
    )
    alternate = _mixed_layer_templates(
        pallet, original_length, original_width, box_gap, not preferred_swap
    )

    def matches(positions: Sequence[tuple[float, float, int]]) -> bool:
        return any(
            abs(px - x) <= EPSILON
            and abs(py - y) <= EPSILON
            and candidate_rotation == rotation
            for px, py, candidate_rotation in positions
        )

    if preferred and matches(preferred):
        return 0
    if alternate and matches(alternate):
        return 1
    return 2 if preferred or alternate else 0


def _mixed_template_available(
    pallet: PalletSpec,
    length: float,
    width: float,
    rotation: int,
    box_gap: float,
) -> bool:
    original_length, original_width = (
        (length, width) if rotation % 180 == 0 else (width, length)
    )
    return bool(
        _mixed_layer_templates(
            pallet, original_length, original_width, box_gap, False
        )
    )


def _layer_orientation_consistency_penalty(
    placements: Sequence[Placement],
    pallet: PalletSpec,
    order_id: str,
    z: float,
    length: float,
    width: float,
    rotation: int,
    box_gap: float,
) -> int:
    if _mixed_template_available(pallet, length, width, rotation, box_gap):
        return 0
    original_length, original_width = (
        (length, width) if rotation % 180 == 0 else (width, length)
    )
    capacity_0 = (
        math.floor((pallet.length + box_gap + EPSILON) / (original_length + box_gap))
        * math.floor((pallet.width + box_gap + EPSILON) / (original_width + box_gap))
    )
    capacity_90 = (
        math.floor((pallet.length + box_gap + EPSILON) / (original_width + box_gap))
        * math.floor((pallet.width + box_gap + EPSILON) / (original_length + box_gap))
    )
    candidate_capacity = capacity_90 if rotation % 180 == 90 else capacity_0
    if candidate_capacity < max(capacity_0, capacity_90):
        return 1
    rotations = [
        item.rotation_z_deg
        for item in placements
        if item.order_id == order_id and abs(item.z - z) <= EPSILON
    ]
    if not rotations:
        return 0
    dominant = min(set(rotations), key=lambda value: (-rotations.count(value), value))
    return int(rotation != dominant)


def _layer_start_anchor_penalty(
    placements: Sequence[Placement],
    pallet: PalletSpec,
    order_id: str,
    z: float,
    x: float,
    y: float,
    length: float,
    width: float,
    box_gap: float,
) -> int:
    if any(
        item.order_id == order_id and abs(item.z - z) <= EPSILON
        for item in placements
    ):
        return 0
    grid_x = _axis_grid_positions(pallet.length, length, box_gap)
    grid_y = _axis_grid_positions(pallet.width, width, box_gap)
    return int(
        not any(abs(x - value) <= EPSILON for value in grid_x)
        or not any(abs(y - value) <= EPSILON for value in grid_y)
    )


def _inherits_uniform_support_layer(
    placements: Sequence[Placement],
    pallet: PalletSpec,
    order_id: str,
    z: float,
    length: float,
    width: float,
    rotation: int,
    box_gap: float,
) -> bool:
    """同箱型新层优先继承正下方统一网格，避免无意义悬挑。"""
    if z <= EPSILON or _mixed_template_available(
        pallet, length, width, rotation, box_gap
    ):
        return False
    if any(
        item.order_id == order_id and abs(item.z - z) <= EPSILON
        for item in placements
    ):
        return False
    return any(
        item.order_id == order_id
        and item.rotation_z_deg == rotation
        and abs(item.length - length) <= EPSILON
        and abs(item.width - width) <= EPSILON
        and abs(item.top - z) <= EPSILON
        for item in placements
    )


@lru_cache(maxsize=65536)
def _anchor_group_center_distance(
    pallet: PalletSpec,
    x: float,
    y: float,
    length: float,
    width: float,
    box_gap: float,
    remaining_count: int,
) -> float:
    """候选预筛选按同相位二维整层中心，而不是只按首箱中心。"""
    if remaining_count <= 1:
        return math.hypot(
            (x + length / 2.0 - pallet.length / 2.0)
            / max(pallet.length, EPSILON),
            (y + width / 2.0 - pallet.width / 2.0)
            / max(pallet.width, EPSILON),
        )
    phase_x = _phase_axis_positions(pallet.length, length, box_gap, x)
    phase_y = _phase_axis_positions(pallet.width, width, box_gap, y)
    if phase_x and phase_y:
        return math.hypot(
            ((phase_x[0] + phase_x[-1] + length) / 2.0 - pallet.length / 2.0)
            / max(pallet.length, EPSILON),
            ((phase_y[0] + phase_y[-1] + width) / 2.0 - pallet.width / 2.0)
            / max(pallet.width, EPSILON),
        )
    distances: list[float] = []
    for row in _phase_line_windows(
        pallet.length, length, box_gap, x, remaining_count
    ):
        distances.append(
            math.hypot(
                ((row[0] + row[-1] + length) / 2.0 - pallet.length / 2.0)
                / max(pallet.length, EPSILON),
                (y + width / 2.0 - pallet.width / 2.0)
                / max(pallet.width, EPSILON),
            )
        )
    for column in _phase_line_windows(
        pallet.width, width, box_gap, y, remaining_count
    ):
        distances.append(
            math.hypot(
                (x + length / 2.0 - pallet.length / 2.0)
                / max(pallet.length, EPSILON),
                ((column[0] + column[-1] + width) / 2.0 - pallet.width / 2.0)
                / max(pallet.width, EPSILON),
            )
        )
    return min(distances, default=0.0)


def _prospective_group_support_priority(
    placements: Sequence[Placement],
    geometry: Sequence[tuple[float, float, float, float, float, float]],
    pallet: PalletSpec,
    order_id: str,
    x: float,
    y: float,
    z: float,
    length: float,
    width: float,
    height: float,
    rotation: int,
    box_gap: float,
    support_threshold: float,
    remaining_count: int,
) -> tuple[float, float, float, float, float]:
    """在新层首箱落位前，前瞻同相位二维整层及整排/整列。"""
    if (
        remaining_count <= 1
        or _mixed_template_available(pallet, length, width, rotation, box_gap)
        or any(
            item.order_id == order_id and abs(item.z - z) <= EPSILON
            for item in placements
        )
    ):
        return (0.0, 0.0, 0.0, 0.0, 0.0)

    rows = _phase_line_windows(
        pallet.length, length, box_gap, x, remaining_count
    )
    columns = _phase_line_windows(
        pallet.width, width, box_gap, y, remaining_count
    )
    group_metrics: list[tuple[int, float, float, float, float]] = []

    phase_x = _phase_axis_positions(pallet.length, length, box_gap, x)
    phase_y = _phase_axis_positions(pallet.width, width, box_gap, y)
    if phase_x and phase_y:
        feasible, minimum, average = _projected_group_support_metrics(
            ((grid_x, grid_y) for grid_y in phase_y for grid_x in phase_x),
            z,
            length,
            width,
            height,
            geometry,
            support_threshold,
            box_gap,
        )
        feasible = min(feasible, remaining_count)
        group_center_x = (phase_x[0] + phase_x[-1] + length) / 2.0
        group_center_y = (phase_y[0] + phase_y[-1] + width) / 2.0
        group_center_penalty = math.hypot(
            (group_center_x - pallet.length / 2.0)
            / max(pallet.length / 2.0, EPSILON),
            (group_center_y - pallet.width / 2.0)
            / max(pallet.width / 2.0, EPSILON),
        )
        group_metrics.append(
            (
                feasible,
                -group_center_penalty,
                minimum,
                average,
                -group_center_penalty,
            )
        )

    for row in rows:
        feasible, minimum, average = _projected_group_support_metrics(
            ((row_x, y) for row_x in row),
            z,
            length,
            width,
            height,
            geometry,
            support_threshold,
            box_gap,
        )
        group_center_x = (row[0] + row[-1] + length) / 2.0
        group_center_y = y + width / 2.0
        cross_axis_penalty = abs(group_center_y - pallet.width / 2.0) / max(
            pallet.width / 2.0, EPSILON
        )
        group_center_penalty = math.hypot(
            (group_center_x - pallet.length / 2.0)
            / max(pallet.length / 2.0, EPSILON),
            (group_center_y - pallet.width / 2.0)
            / max(pallet.width / 2.0, EPSILON),
        )
        group_metrics.append(
            (
                feasible,
                -cross_axis_penalty,
                minimum,
                average,
                -group_center_penalty,
            )
        )
    for column in columns:
        feasible, minimum, average = _projected_group_support_metrics(
            ((x, column_y) for column_y in column),
            z,
            length,
            width,
            height,
            geometry,
            support_threshold,
            box_gap,
        )
        group_center_x = x + length / 2.0
        group_center_y = (column[0] + column[-1] + width) / 2.0
        cross_axis_penalty = abs(group_center_x - pallet.length / 2.0) / max(
            pallet.length / 2.0, EPSILON
        )
        group_center_penalty = math.hypot(
            (group_center_x - pallet.length / 2.0)
            / max(pallet.length / 2.0, EPSILON),
            (group_center_y - pallet.width / 2.0)
            / max(pallet.width / 2.0, EPSILON),
        )
        group_metrics.append(
            (
                feasible,
                -cross_axis_penalty,
                minimum,
                average,
                -group_center_penalty,
            )
        )
    if not group_metrics:
        return (0.0, 0.0, 0.0, 0.0, 0.0)
    (
        feasible_count,
        negative_cross_axis_penalty,
        minimum_support,
        average_support,
        negative_group_center_penalty,
    ) = max(group_metrics)
    return (
        -float(feasible_count),
        -round(negative_cross_axis_penalty, 6),
        -round(minimum_support, 6),
        -round(average_support, 6),
        -round(negative_group_center_penalty, 6),
    )


@lru_cache(maxsize=8192)
def _phase_line_windows(
    container_size: float,
    item_size: float,
    box_gap: float,
    coordinate: float,
    remaining_count: int,
) -> tuple[tuple[float, ...], ...]:
    step = item_size + box_gap
    phase = coordinate % step if step > EPSILON else 0.0
    positions = tuple(
        round(phase + index * step, 6)
        for index in range(
            max(
                1,
                math.floor(
                    (container_size - phase + box_gap + EPSILON) / step
                ),
            )
        )
        if phase + index * step + item_size <= container_size + EPSILON
    )
    if not positions:
        return ()
    candidate_index = min(
        range(len(positions)), key=lambda index: abs(positions[index] - coordinate)
    )
    group_size = min(max(1, remaining_count), len(positions))
    starts = range(
        max(0, candidate_index - group_size + 1),
        min(candidate_index, len(positions) - group_size) + 1,
    )
    return tuple(
        positions[start : start + group_size]
        for start in starts
        if start <= candidate_index < start + group_size
    )


@lru_cache(maxsize=8192)
def _phase_axis_positions(
    container_size: float,
    item_size: float,
    box_gap: float,
    coordinate: float,
) -> tuple[float, ...]:
    """返回与候选坐标同网格相位、且完整落在托盘内的全部轴向位置。"""
    step = item_size + box_gap
    phase = coordinate % step if step > EPSILON else 0.0
    return tuple(
        round(phase + index * step, 6)
        for index in range(
            max(1, math.floor((container_size - phase + box_gap + EPSILON) / step))
        )
        if phase + index * step + item_size <= container_size + EPSILON
    )


def _projected_group_support_metrics(
    positions: Iterable[tuple[float, float]],
    z: float,
    length: float,
    width: float,
    height: float,
    geometry: Sequence[tuple[float, float, float, float, float, float]],
    support_threshold: float,
    box_gap: float,
) -> tuple[int, float, float]:
    ratios: list[float] = []
    feasible_count = 0
    for x, y in positions:
        right = x + length
        front = y + width
        top = z + height
        collision = any(
            z < placed_top - EPSILON
            and top > placed_z + EPSILON
            and not _horizontal_gap_ok(
                x,
                right,
                y,
                front,
                placed_x,
                placed_right,
                placed_y,
                placed_front,
                box_gap,
            )
            for placed_x, placed_right, placed_y, placed_front, placed_z, placed_top in geometry
        )
        if collision:
            ratios.append(0.0)
            continue
        ratio, _center_supported = _calculate_support_from_geometry(
            x, y, z, length, width, geometry
        )
        ratios.append(ratio)
        if ratio + EPSILON >= support_threshold:
            feasible_count += 1
    if not ratios:
        return (0, 0.0, 0.0)
    return (feasible_count, min(ratios), sum(ratios) / len(ratios))


@lru_cache(maxsize=512)
def _axis_grid_layout(
    container_size: float,
    item_size: float,
    box_gap: float,
) -> tuple[int, float, tuple[float, ...]]:
    """返回最大等距网格数量、占用跨度以及左/中/右三个相位。"""
    count = max(
        1,
        math.floor((container_size + box_gap + EPSILON) / (item_size + box_gap)),
    )
    span = count * item_size + max(0, count - 1) * box_gap
    slack = max(0.0, container_size - span)
    phases = tuple(sorted({round(0.0, 6), round(slack / 2.0, 6), round(slack, 6)}))
    return count, span, phases


def _axis_grid_positions(
    container_size: float,
    item_size: float,
    box_gap: float,
) -> tuple[float, ...]:
    count, _span, phases = _axis_grid_layout(container_size, item_size, box_gap)
    step = item_size + box_gap
    return tuple(
        sorted(
            {
                round(phase + index * step, 6)
                for phase in phases
                for index in range(count)
            }
        )
    )


def _uniform_grid_phase_origins(
    pallet: PalletSpec,
    length: float,
    width: float,
    box_gap: float,
) -> tuple[tuple[float, float], ...]:
    _count_x, _span_x, phases_x = _axis_grid_layout(
        pallet.length, length, box_gap
    )
    _count_y, _span_y, phases_y = _axis_grid_layout(
        pallet.width, width, box_gap
    )
    return tuple((x, y) for x in phases_x for y in phases_y)


def _grid_phase_center_penalty(
    pallet: PalletSpec,
    length: float,
    width: float,
    box_gap: float,
    origin_x: float,
    origin_y: float,
) -> float:
    _count_x, span_x, _phases_x = _axis_grid_layout(
        pallet.length, length, box_gap
    )
    _count_y, span_y, _phases_y = _axis_grid_layout(
        pallet.width, width, box_gap
    )
    return math.hypot(
        (origin_x + span_x / 2.0 - pallet.length / 2.0)
        / max(pallet.length / 2.0, EPSILON),
        (origin_y + span_y / 2.0 - pallet.width / 2.0)
        / max(pallet.width / 2.0, EPSILON),
    )


def _grid_phase_pattern_score(
    pallet: PalletSpec,
    length: float,
    width: float,
    box_gap: float,
    origin_x: float,
    origin_y: float,
) -> tuple[int, float]:
    """优先只居中剩余窄边，另一轴保留连续余料带供混码使用。"""
    _count_x, span_x, _phases_x = _axis_grid_layout(
        pallet.length, length, box_gap
    )
    _count_y, span_y, _phases_y = _axis_grid_layout(
        pallet.width, width, box_gap
    )
    slack_x = max(0.0, pallet.length - span_x)
    slack_y = max(0.0, pallet.width - span_y)
    centered_slacks = []
    if slack_x > EPSILON and abs(origin_x - slack_x / 2.0) <= EPSILON:
        centered_slacks.append(slack_x)
    if slack_y > EPSILON and abs(origin_y - slack_y / 2.0) <= EPSILON:
        centered_slacks.append(slack_y)
    positive_axes = int(slack_x > EPSILON) + int(slack_y > EPSILON)
    preferred_centered_axes = min(1, positive_axes)
    return (
        abs(len(centered_slacks) - preferred_centered_axes),
        sum(centered_slacks),
    )


def _same_layer_grid_alignment_penalty(
    placements: Sequence[Placement],
    pallet: PalletSpec,
    order_id: str,
    z: float,
    length: float,
    width: float,
    rotation: int,
    x: float,
    y: float,
    box_gap: float,
) -> float:
    """Keep a uniform layer on one gap-aware grid phase.

    The prescribed mixed-layer template has its own exact coordinates and is
    deliberately exempt.  For a uniform layer this prevents a small centre-of-
    mass improvement (for example x=550 instead of x=560) from consuming the
    clearance needed by a later box in the same row.
    """
    if _mixed_template_available(pallet, length, width, rotation, box_gap):
        return 0.0

    same_orientation = [
        item
        for item in placements
        if item.order_id == order_id
        and abs(item.z - z) <= EPSILON
        and item.rotation_z_deg == rotation
    ]
    if not same_orientation:
        return 0.0

    anchor = min(same_orientation, key=lambda item: item.sequence)

    def normalized_distance(delta: float, step: float) -> float:
        if step <= EPSILON:
            return 0.0
        remainder = abs(delta) % step
        distance = min(remainder, step - remainder)
        return distance / step

    return normalized_distance(x - anchor.x, length + box_gap) + normalized_distance(
        y - anchor.y, width + box_gap
    )


@lru_cache(maxsize=256)
def _mixed_layer_templates(
    pallet: PalletSpec,
    length: float,
    width: float,
    box_gap: float,
    swap: bool,
) -> list[tuple[float, float, int]]:
    patterns = _mixed_layer_pattern_groups_for_swap(
        pallet, length, width, box_gap, swap
    )
    return [position for pattern in patterns for position in pattern]


@lru_cache(maxsize=256)
def _mixed_layer_pattern_groups(
    pallet: PalletSpec,
    length: float,
    width: float,
    box_gap: float,
) -> tuple[tuple[tuple[float, float, int], ...], ...]:
    patterns = [
        *_mixed_layer_pattern_groups_for_swap(
            pallet, length, width, box_gap, False
        ),
        *_mixed_layer_pattern_groups_for_swap(
            pallet, length, width, box_gap, True
        ),
    ]
    unique: dict[tuple, tuple[tuple[float, float, int], ...]] = {}
    for pattern in patterns:
        key = tuple(pattern)
        unique[key] = pattern
    return tuple(
        sorted(
            unique.values(),
            key=lambda pattern: (
                -len(pattern),
                tuple((rotation, y, x) for x, y, rotation in pattern),
            ),
        )
    )


@lru_cache(maxsize=256)
def _mixed_layer_pattern_groups_for_swap(
    pallet: PalletSpec,
    length: float,
    width: float,
    box_gap: float,
    swap: bool,
) -> tuple[tuple[tuple[float, float, int], ...], ...]:
    patterns: list[list[tuple[float, float, int]]] = []
    if width + box_gap + length <= pallet.width + EPSILON:
        first_rotation, second_rotation = ((90, 0) if swap else (0, 90))
        first_depth = length if first_rotation == 90 else width
        second_depth = length if second_rotation == 90 else width
        first_span = width if first_rotation == 90 else length
        second_span = width if second_rotation == 90 else length
        first_count = max(0, math.floor((pallet.length + box_gap + EPSILON) / (first_span + box_gap)))
        second_count = max(0, math.floor((pallet.length + box_gap + EPSILON) / (second_span + box_gap)))
        pattern = [
            (index * (first_span + box_gap), 0.0, first_rotation)
            for index in range(first_count)
        ]
        second_y = first_depth + box_gap
        if second_y + second_depth <= pallet.width + EPSILON:
            pattern.extend(
                (index * (second_span + box_gap), second_y, second_rotation)
                for index in range(second_count)
            )
        patterns.append(pattern)

    if length + box_gap + width <= pallet.length + EPSILON:
        first_rotation, second_rotation = ((90, 0) if swap else (0, 90))
        first_span = length if first_rotation == 90 else width
        second_span = length if second_rotation == 90 else width
        first_depth = width if first_rotation == 90 else length
        second_depth = width if second_rotation == 90 else length
        first_count = max(0, math.floor((pallet.width + box_gap + EPSILON) / (first_span + box_gap)))
        second_count = max(0, math.floor((pallet.width + box_gap + EPSILON) / (second_span + box_gap)))
        pattern = [
            (0.0, index * (first_span + box_gap), first_rotation)
            for index in range(first_count)
        ]
        second_x = first_depth + box_gap
        if second_x + second_depth <= pallet.length + EPSILON:
            pattern.extend(
                (second_x, index * (second_span + box_gap), second_rotation)
                for index in range(second_count)
            )
        patterns.append(pattern)

    if not patterns:
        return []
    best_count = max(len(pattern) for pattern in patterns)
    uniform_capacity = max(
        math.floor((pallet.length + box_gap + EPSILON) / (length + box_gap))
        * math.floor((pallet.width + box_gap + EPSILON) / (width + box_gap)),
        math.floor((pallet.length + box_gap + EPSILON) / (width + box_gap))
        * math.floor((pallet.width + box_gap + EPSILON) / (length + box_gap)),
    )
    if best_count <= uniform_capacity:
        return ()
    return tuple(tuple(pattern) for pattern in patterns if len(pattern) == best_count)


def _plan_layer_fragmentation(placements: Sequence[Placement]) -> float:
    levels = sorted({round(item.z, 6) for item in placements})
    penalties: list[float] = []
    for level in levels:
        layer = [item for item in placements if abs(item.z - level) <= EPSILON]
        if not layer:
            continue
        left = min(item.x for item in layer)
        right = max(item.right for item in layer)
        back = min(item.y for item in layer)
        front = max(item.front for item in layer)
        occupied = sum(item.length * item.width for item in layer)
        penalties.append(
            1.0 - min(1.0, occupied / max((right - left) * (front - back), EPSILON))
        )
    return sum(penalties) / len(penalties) if penalties else 0.0


def _central_axis_void_score(
    placements: Sequence[Placement], pallet: PalletSpec
) -> float:
    """Height-weighted distance from the pallet's vertical centre axis to boxes.

    A score of zero means every occupied height band contains the X/Y centre
    point.  This is a geometric wrapping/compactness measure, not a mass-centre
    calculation.
    """
    if not placements:
        return 0.0
    levels = sorted(
        {round(item.z, 6) for item in placements}
        | {round(item.top, 6) for item in placements}
    )
    used_height = max(levels, default=0.0)
    if used_height <= EPSILON:
        return 0.0
    center_x, center_y = pallet.length / 2.0, pallet.width / 2.0
    normalizer = max(math.hypot(pallet.length, pallet.width) / 2.0, EPSILON)
    total = 0.0
    for low, high in zip(levels, levels[1:]):
        if high - low <= EPSILON:
            continue
        middle = (low + high) / 2.0
        active = [item for item in placements if item.z <= middle < item.top]
        if not active:
            continue
        distance = min(
            math.hypot(
                max(0.0, item.x - center_x, center_x - item.right),
                max(0.0, item.y - center_y, center_y - item.front),
            )
            for item in active
        )
        total += (high - low) * distance / normalizer
    return total / used_height


@lru_cache(maxsize=8192)
def _gap_neutral_occupied_area(
    rectangles: tuple[tuple[float, float, float, float], ...], box_gap: float,
) -> float:
    """Fill only bounded internal process seams, never dilate outer edges.

    A second pass closes the small crossing of two normal grid seams. No
    invented support is used by physical support/centre/collision validation.
    """
    filled = set(rectangles)
    if box_gap > EPSILON:
        for _ in range(2):
            source = sorted(filled)
            added = set()
            for i, first in enumerate(source):
                for second in source[i+1:]:
                    left, right = (first, second) if first[0] <= second[0] else (second, first)
                    back, front = max(first[2], second[2]), min(first[3], second[3])
                    if EPSILON < right[0]-left[1] <= box_gap+EPSILON and front-back > EPSILON:
                        added.add((left[1],right[0],back,front))
                    bottom, top = (first, second) if first[2] <= second[2] else (second, first)
                    x0,x1 = max(first[0],second[0]), min(first[1],second[1])
                    if EPSILON < top[2]-bottom[3] <= box_gap+EPSILON and x1-x0 > EPSILON:
                        added.add((x0,x1,bottom[3],top[2]))
            if not added-filled:
                break
            filled.update(added)
    return _rectangle_union_area(sorted(filled))


def _slab_internal_void_score(
    placements: Sequence[Placement], pallet: PalletSpec, box_gap: float = 0.0,
) -> float:
    """Height-weighted holes inside each occupied horizontal envelope."""
    if not placements:
        return 0.0
    levels = sorted(
        {round(item.z, 6) for item in placements}
        | {round(item.top, 6) for item in placements}
    )
    used_height = max(levels, default=0.0)
    if used_height <= EPSILON:
        return 0.0
    total = 0.0
    for low, high in zip(levels, levels[1:]):
        if high - low <= EPSILON:
            continue
        middle = (low + high) / 2.0
        active = [item for item in placements if item.z <= middle < item.top]
        if not active:
            continue
        left = min(item.x for item in active)
        right = max(item.right for item in active)
        back = min(item.y for item in active)
        front = max(item.front for item in active)
        envelope_area = max((right - left) * (front - back), EPSILON)
        occupied_area = _gap_neutral_occupied_area(tuple(sorted(
            (round(item.x-left,6), round(item.right-left,6),
             round(item.y-back,6), round(item.front-back,6)) for item in active)), box_gap)
        void_ratio = 1.0 - min(1.0, occupied_area / envelope_area)
        total += (high - low) * void_ratio
    return total / used_height


def _geometric_center_offset(
    weighted_points: Sequence[tuple[float, float, float]], pallet: PalletSpec
) -> float:
    total_volume = sum(volume for _x, _y, volume in weighted_points)
    if total_volume <= EPSILON:
        return 0.0
    center_x = sum(x * volume for x, _y, volume in weighted_points) / total_volume
    center_y = sum(y * volume for _x, y, volume in weighted_points) / total_volume
    normalized_x = (center_x - pallet.length / 2.0) / max(pallet.length / 2.0, EPSILON)
    normalized_y = (center_y - pallet.width / 2.0) / max(pallet.width / 2.0, EPSILON)
    return math.hypot(normalized_x, normalized_y)


def _horizontal_volume_balance_score(
    placements: Sequence[Placement], pallet: PalletSpec
) -> float:
    """Normalized XY offset of the complete carton-volume centre.

    Unlike the outer-envelope and centre-axis measures, a small ground carton
    cannot hide a tall one-sided tower in this score.
    """
    return _geometric_center_offset(
        [
            (
                item.x + item.length / 2.0,
                item.y + item.width / 2.0,
                item.volume,
            )
            for item in placements
        ],
        pallet,
    )


def _height_slab_volume_balance_score(
    placements: Sequence[Placement], pallet: PalletSpec
) -> float:
    """Height-weighted horizontal balance of every occupied Z slab."""
    return _height_slab_balance_statistics(_balance_geometry(placements), pallet)[0]


def _balance_geometry(placements: Sequence[Placement]) -> tuple:
    # Ignore sequence, identities, support annotations and poses in this cache.
    return tuple(sorted((b.x, b.y, b.z, b.length, b.width, b.height) for b in placements))


@lru_cache(maxsize=8192)
def _height_slab_balance_statistics(geometry: tuple, pallet: PalletSpec) -> tuple[float, float, float]:
    levels = sorted({round(b[2], 6) for b in geometry}
                    | {round(b[2] + b[5], 6) for b in geometry})
    used_height = max(levels, default=0.0)
    if used_height <= EPSILON:
        return 0.0, 0.0, 0.0
    total = 0.0
    maximum_excess = upper_excess = upper_height = 0.0
    for low, high in zip(levels, levels[1:]):
        if high - low <= EPSILON:
            continue
        middle = (low + high) / 2.0
        active = [b for b in geometry if b[2] <= middle < b[2] + b[5]]
        if not active:
            continue
        offset = _geometric_center_offset(
            [(x + length / 2.0, y + width / 2.0, length * width)
             for x, y, z, length, width, height in active], pallet,
        )
        total += (high - low) * offset
        if any(b[2] > EPSILON for b in active):
            area = sum(b[3] * b[4] for b in active)
            center_x = sum((b[0] + b[3] / 2.0) * b[3] * b[4] for b in active) / area
            center_y = sum((b[1] + b[4] / 2.0) * b[3] * b[4] for b in active) / area
            excess = math.hypot(
                max(0.0, abs(center_x - pallet.length / 2.0) - UPPER_BALANCE_NEUTRAL_MM) / (pallet.length / 2.0),
                max(0.0, abs(center_y - pallet.width / 2.0) - UPPER_BALANCE_NEUTRAL_MM) / (pallet.width / 2.0),
            )
            maximum_excess = max(maximum_excess, excess)
            upper_excess += (high - low) * excess
            upper_height += high - low
    return (total / used_height, round(maximum_excess, 8),
            round(upper_excess / upper_height, 8) if upper_height > EPSILON else 0.0)


def _upper_balance_score(placements: Sequence[Placement], pallet: PalletSpec) -> tuple[float, float]:
    """Worst and mean excess beyond the neutral zone, excluding ground-only slabs."""
    return _height_slab_balance_statistics(_balance_geometry(placements), pallet)[1:]


def _state_upper_balance_score(state: _SearchState, pallet: PalletSpec) -> tuple[float, float]:
    scores = [_upper_balance_score(plan.placements, pallet) for plan in state.pallets]
    return (max((score[0] for score in scores), default=0.0),
            round(sum(score[1] for score in scores), 8))


def _state_upper_balance_class(state: _SearchState, pallet: PalletSpec) -> int:
    return sum(_upper_balance_score(plan.placements, pallet)[0] > EPSILON for plan in state.pallets)


def _candidate_interlock_score(
    placements: Sequence[Placement],
    order_id: str,
    x: float,
    y: float,
    z: float,
    length: float,
    width: float,
    rotation: int,
) -> float:
    """评估相邻层错缝：跨越更多支撑箱、旋转方向不同且不完全对柱时得分更高。"""
    if z <= EPSILON:
        return 0.0
    right = x + length
    front = y + width
    supports: list[tuple[Placement, float]] = []
    for item in placements:
        if abs(item.top - z) > EPSILON:
            continue
        overlap_x = min(right, item.right) - max(x, item.x)
        overlap_y = min(front, item.front) - max(y, item.y)
        if overlap_x > EPSILON and overlap_y > EPSILON:
            supports.append((item, overlap_x * overlap_y))
    if not supports:
        return 0.0

    same_order = [(item, area) for item, area in supports if item.order_id == order_id]
    if same_order:
        same_area = sum(area for _item, area in same_order)
        alternating = sum(
            area for item, area in same_order if item.rotation_z_deg != rotation
        ) / max(same_area, EPSILON)
    else:
        alternating = 0.0
    bridge = min(1.0, max(0, len(supports) - 1) / 2.0)
    return min(1.0, 0.6 * alternating + 0.4 * bridge)


def _calculate_support_from_geometry(
    x: float,
    y: float,
    z: float,
    length: float,
    width: float,
    geometry: Sequence[tuple[float, float, float, float, float, float]],
) -> tuple[float, bool]:
    if z <= EPSILON:
        return 1.0, True
    right = x + length
    front = y + width
    support_rectangles: list[tuple[float, float, float, float]] = []
    center_x = x + length / 2.0
    center_y = y + width / 2.0
    center_supported = False
    for placed_x, placed_right, placed_y, placed_front, _placed_z, placed_top in geometry:
        if abs(placed_top - z) > EPSILON:
            continue
        left = max(x, placed_x)
        overlap_right = min(right, placed_right)
        back = max(y, placed_y)
        overlap_front = min(front, placed_front)
        if overlap_right - left <= EPSILON or overlap_front - back <= EPSILON:
            continue
        support_rectangles.append((left, overlap_right, back, overlap_front))
        if (
            left - EPSILON <= center_x <= overlap_right + EPSILON
            and back - EPSILON <= center_y <= overlap_front + EPSILON
        ):
            center_supported = True
    if not support_rectangles:
        return 0.0, False
    supported_area = _rectangle_union_area(support_rectangles)
    return min(1.0, supported_area / (length * width)), center_supported


def _calculate_load_path_support_from_geometry(
    x: float,
    y: float,
    z: float,
    length: float,
    width: float,
    geometry: Sequence[tuple[float, float, float, float, float, float]],
    load_path_supports: Sequence[float],
) -> float:
    """Propagate support quality through every supporting box to the pallet."""
    if z <= EPSILON:
        return 1.0
    weighted_area = 0.0
    for (
        placed_x,
        placed_right,
        placed_y,
        placed_front,
        _placed_z,
        placed_top,
    ), support_ratio in zip(geometry, load_path_supports):
        if abs(placed_top - z) > EPSILON:
            continue
        overlap_x = max(
            0.0,
            min(x + length, placed_right) - max(x, placed_x),
        )
        overlap_y = max(
            0.0,
            min(y + width, placed_front) - max(y, placed_y),
        )
        weighted_area += overlap_x * overlap_y * support_ratio
    return min(1.0, weighted_area / max(length * width, EPSILON))


def _generate_anchors(
    placements: Sequence[Placement],
    length: float,
    width: float,
    pallet: PalletSpec,
    box_gap: float,
    anchor_limit: int,
    order_id: str,
    remaining_count: int,
    search_strategy: str = "legacy",
) -> list[tuple[float, float]]:
    max_x = pallet.length - length
    max_y = pallet.width - width
    anchors: set[tuple[float, float]] = {
        (0.0, 0.0),
        (max_x, 0.0),
        (0.0, max_y),
        (max_x, max_y),
        (max_x / 2.0, max_y / 2.0),
    }
    grid_x = _axis_grid_positions(pallet.length, length, box_gap)
    grid_y = _axis_grid_positions(pallet.width, width, box_gap)
    priority_anchors: set[tuple[float, float]] = set()
    x_values: set[float] = {0.0}
    y_values: set[float] = {0.0}
    # 所有订单的首箱都需要看见左/中/右网格相位；否则大订单会因数量超过
    # 小组前瞻上限而遗漏“整层居中后可多铺一排”的关键候选。
    anchors.update((x, y) for x in grid_x for y in grid_y)
    x_values.update(grid_x)
    y_values.update(grid_y)

    for placed in placements:
        centered = (
            placed.x + (placed.length - length) / 2.0,
            placed.y + (placed.width - width) / 2.0,
        )
        x_options = (
            placed.x,
            placed.right,
            placed.right + box_gap,
            placed.x - length,
            placed.x - length - box_gap,
            placed.right - length,
        )
        y_options = (
            placed.y,
            placed.front,
            placed.front + box_gap,
            placed.y - width,
            placed.y - width - box_gap,
            placed.front - width,
        )
        x_values.update(x_options)
        y_values.update(y_options)
        direct = (
            (placed.x, placed.y),
            (placed.right, placed.y),
            (placed.right + box_gap, placed.y),
            (placed.x, placed.front),
            (placed.x, placed.front + box_gap),
            (placed.right, placed.front),
            (placed.x - length, placed.y),
            (placed.x - length - box_gap, placed.y),
            (placed.right - length, placed.y),
            (placed.x, placed.y - width),
            (placed.x, placed.y - width - box_gap),
            (placed.x, placed.front - width),
            (placed.right - length, placed.front - width),
            (placed.right + box_gap, placed.front + box_gap),
        )
        anchors.update(direct)
        # A small box centred on a larger support is often the safest low-level
        # placement, but it may not share any edge-derived phase.  Preserve the
        # exact support-centred anchor before the generic anchor pool is capped.
        if (
            placed.length + EPSILON >= length
            and placed.width + EPSILON >= width
        ):
            anchors.add(centered)
            priority_anchors.add(centered)
        if placed.order_id == order_id:
            priority_anchors.update(direct)

    top_groups: dict[float, list[Placement]] = {}
    for placed in placements:
        top_groups.setdefault(round(placed.top, 6), []).append(placed)
    for group in top_groups.values():
        if len(group) < 2:
            continue
        left = min(item.x for item in group)
        right = max(item.right for item in group)
        back = min(item.y for item in group)
        front = max(item.front for item in group)
        if right - left + EPSILON < length or front - back + EPSILON < width:
            continue
        center_x = (left + right - length) / 2.0
        center_y = (back + front - width) / 2.0
        group_x = (
            left,
            right - length,
            center_x - box_gap / 2.0,
            center_x,
            center_x + box_gap / 2.0,
        )
        group_y = (
            back,
            front - width,
            center_y - box_gap / 2.0,
            center_y,
            center_y + box_gap / 2.0,
        )
        for group_anchor in ((gx, gy) for gx in group_x for gy in group_y):
            anchors.add(group_anchor)
            priority_anchors.add(group_anchor)

    if search_strategy == "legacy":
        # 回归基线保留旧算法的边缘相位笛卡尔积，不改变候选集合。
        anchors.update((x, y) for x in x_values for y in grid_y)
        anchors.update((x, y) for x in grid_x for y in y_values)
        valid_x = sorted(
            value
            for value in x_values
            if -EPSILON <= value <= pallet.length - length + EPSILON
        )[:18]
        valid_y = sorted(
            value
            for value in y_values
            if -EPSILON <= value <= pallet.width - width + EPSILON
        )[:18]
        anchors.update((x, y) for x in valid_x for y in valid_y)
    else:
        projected = _projection_extreme_points(
            placements, length, width, pallet, box_gap
        )
        anchors.update(projected)
        priority_anchors.update(projected)
        _diagnostic_count("projection_extreme_points", len(projected))

    normalized = {
        (round(max(0.0, x), 6), round(max(0.0, y), 6))
        for x, y in anchors
        if -EPSILON <= x <= pallet.length - length + EPSILON
        and -EPSILON <= y <= pallet.width - width + EPSILON
    }
    normalized_priority = {
        (round(max(0.0, x), 6), round(max(0.0, y), 6))
        for x, y in priority_anchors
        if -EPSILON <= x <= pallet.length - length + EPSILON
        and -EPSILON <= y <= pallet.width - width + EPSILON
    }
    rankings = (
        sorted(normalized, key=lambda point: (point[0] + point[1], point[1], point[0])),
        sorted(normalized, key=lambda point: (-(point[0] + point[1]), -point[1], -point[0])),
        sorted(normalized, key=lambda point: (point[0] + max_y - point[1], point[0], -point[1])),
        sorted(normalized, key=lambda point: (max_x - point[0] + point[1], -point[0], point[1])),
        sorted(
            normalized,
            key=lambda point: (
                _anchor_group_center_distance(
                    pallet,
                    point[0],
                    point[1],
                    length,
                    width,
                    box_gap,
                    remaining_count,
                ),
                point[1],
                point[0],
            ),
        ),
    )
    base_pool_limit = max(anchor_limit, min(anchor_limit * 3, 96))
    pool_limit = min(
        len(normalized),
        max(base_pool_limit, len(normalized_priority) + anchor_limit),
    )
    selected = sorted(
        normalized_priority,
        key=lambda point: (point[0] + point[1], point[1], point[0]),
    )
    seen = set(selected)
    cursors = [0] * len(rankings)
    while len(selected) < pool_limit:
        added = False
        for index, ranking in enumerate(rankings):
            while cursors[index] < len(ranking) and ranking[cursors[index]] in seen:
                cursors[index] += 1
            if cursors[index] < len(ranking):
                point = ranking[cursors[index]]
                cursors[index] += 1
                seen.add(point)
                selected.append(point)
                added = True
                if len(selected) >= pool_limit:
                    break
        if not added:
            break
    return selected


def _projection_extreme_points(
    placements: Sequence[Placement],
    length: float,
    width: float,
    pallet: PalletSpec,
    box_gap: float,
) -> tuple[tuple[float, float], ...]:
    # Projection depends only on XY faces, not SKU, sequence or height. Stacked
    # columns contribute identical faces: deduplication is geometrically exact.
    rectangles = tuple(sorted({(x.x, x.y, x.right, x.front) for x in placements}))
    return _projection_extreme_points_cached(rectangles, length, width, pallet, box_gap)


@dataclass(frozen=True)
class _ProjectionRectangle:
    x: float
    y: float
    right: float
    front: float


@lru_cache(maxsize=4096)
def _projection_extreme_points_cached(
    rectangles: tuple[tuple[float, float, float, float], ...],
    length: float,
    width: float,
    pallet: PalletSpec,
    box_gap: float,
) -> tuple[tuple[float, float], ...]:
    """把箱体边缘种子沿X/Y投影到托盘边界或最近障碍面。

    投影只负责产生少量有希望的XY极值点；最终落箱高度、三维碰撞、
    支撑率和夹具包络仍由候选硬校验决定，因此这里不会替代安全判断。
    """
    placements = tuple(_ProjectionRectangle(*rect) for rect in rectangles)
    max_x = pallet.length - length
    max_y = pallet.width - width
    if max_x < -EPSILON or max_y < -EPSILON:
        return ()

    seeds: set[tuple[float, float]] = {
        (0.0, 0.0),
        (max_x, 0.0),
        (0.0, max_y),
        (max_x, max_y),
    }
    for item in placements:
        seeds.update(
            {
                (item.right + box_gap, item.y),
                (item.x - length - box_gap, item.y),
                (item.x, item.front + box_gap),
                (item.x, item.y - width - box_gap),
                (item.right - length, item.front + box_gap),
                (item.right + box_gap, item.front - width),
            }
        )

    normalized_seeds = {
        (
            round(min(max(0.0, x), max_x), 6),
            round(min(max(0.0, y), max_y), 6),
        )
        for x, y in seeds
    }
    projected: set[tuple[float, float]] = set(normalized_seeds)

    def y_conflicts(y: float, item: Placement) -> bool:
        separation = max(item.y - (y + width), y - item.front)
        return separation + EPSILON < box_gap

    def x_conflicts(x: float, item: Placement) -> bool:
        separation = max(item.x - (x + length), x - item.right)
        return separation + EPSILON < box_gap

    # 第二轮把第一次投影的结果继续投影到另一轴，可形成真正的二维极值角。
    frontier = set(normalized_seeds)
    for _pass in range(2):
        next_frontier: set[tuple[float, float]] = set()
        for seed_x, seed_y in frontier:
            left = 0.0
            right = max_x
            back = 0.0
            front = max_y
            for item in placements:
                if y_conflicts(seed_y, item):
                    left_face = item.right + box_gap
                    right_face = item.x - length - box_gap
                    if left_face <= seed_x + EPSILON:
                        left = max(left, left_face)
                    if right_face >= seed_x - EPSILON:
                        right = min(right, right_face)
                if x_conflicts(seed_x, item):
                    back_face = item.front + box_gap
                    front_face = item.y - width - box_gap
                    if back_face <= seed_y + EPSILON:
                        back = max(back, back_face)
                    if front_face >= seed_y - EPSILON:
                        front = min(front, front_face)
            for x, y in (
                (left, seed_y),
                (right, seed_y),
                (seed_x, back),
                (seed_x, front),
            ):
                if -EPSILON <= x <= max_x + EPSILON and -EPSILON <= y <= max_y + EPSILON:
                    point = (round(max(0.0, x), 6), round(max(0.0, y), 6))
                    if point not in projected:
                        next_frontier.add(point)
                    projected.add(point)
        frontier = next_frontier
        if not frontier:
            break

    rankings = (
        sorted(projected, key=lambda point: (point[0] + point[1], point[1], point[0])),
        sorted(projected, key=lambda point: (-(point[0] + point[1]), -point[1], -point[0])),
        sorted(projected, key=lambda point: (point[0], -point[1])),
        sorted(projected, key=lambda point: (point[1], -point[0])),
    )
    selected: list[tuple[float, float]] = []
    seen: set[tuple[float, float]] = set()
    cursors = [0] * len(rankings)
    while len(selected) < min(96, len(projected)):
        added = False
        for index, ranking in enumerate(rankings):
            while cursors[index] < len(ranking) and ranking[cursors[index]] in seen:
                cursors[index] += 1
            if cursors[index] < len(ranking):
                point = ranking[cursors[index]]
                cursors[index] += 1
                seen.add(point)
                selected.append(point)
                added = True
        if not added:
            break
    return tuple(selected)


def _place_candidate(
    state: _SearchState,
    candidate: _Candidate,
    orders: Sequence[Order],
    order_index: int,
) -> _SearchState:
    order = orders[order_index]
    box_index = order.quantity - state.remaining[order_index] + 1
    pallets = list(state.pallets)
    is_new_pallet = candidate.pallet_index == len(pallets)
    sequence = 1 if is_new_pallet else len(pallets[candidate.pallet_index].placements) + 1
    placement = Placement(
        pallet_id=candidate.pallet_index + 1,
        sequence=sequence,
        order_id=order.order_id,
        box_index=box_index,
        x=candidate.x,
        y=candidate.y,
        z=candidate.z,
        length=candidate.length,
        width=candidate.width,
        height=candidate.height,
        rotation_z_deg=candidate.rotation_z_deg,
        support_ratio=candidate.support_ratio,
        interlock_score=candidate.interlock_score,
        robot_access_risk=candidate.robot_access_risk,
    )
    if is_new_pallet:
        pallets.append(_SearchPallet((placement,)))
    else:
        current = pallets[candidate.pallet_index]
        pallets[candidate.pallet_index] = current.with_placement(placement)

    remaining = list(state.remaining)
    remaining[order_index] -= 1
    return _SearchState(tuple(pallets), tuple(remaining))


def _prune_beam(
    expanded: Sequence[_SearchState],
    pallet: PalletSpec,
    orders: Sequence[Order],
    beam_width: int,
    preferred_foundation_ids: Sequence[str] = (),
    box_gap: float = 0.0,
) -> list[_SearchState]:
    order_tuple = tuple(orders)
    ranked = sorted(
        expanded,
        key=lambda state: _partial_state_score(
            state, pallet, order_tuple, tuple(preferred_foundation_ids), box_gap
        ),
    )
    selected: list[_SearchState] = []
    seen: set[tuple] = set()
    seen_remaining: set[tuple[int, ...]] = set()

    # 先保留不同“各订单已放数量”组合，避免束宽被同一种箱型的相似几何布局占满。
    for state in ranked:
        key = _state_key(state)
        if key in seen or state.remaining in seen_remaining:
            continue
        seen.add(key)
        seen_remaining.add(state.remaining)
        selected.append(state)
        if len(selected) >= beam_width:
            return selected

    # 当不同订单组合不足束宽时，再用次优几何布局补满。
    for state in ranked:
        key = _state_key(state)
        if key in seen:
            continue
        seen.add(key)
        selected.append(state)
        if len(selected) >= beam_width:
            break
    return selected


@lru_cache(maxsize=4096)
def _partial_state_score(
    state: _SearchState,
    pallet: PalletSpec,
    orders: tuple[Order, ...],
    preferred_foundation_ids: Sequence[str] = (),
    box_gap: float = 0.0,
) -> tuple:
    remaining_volume = sum(
        remaining * orders[index].unit_volume
        for index, remaining in enumerate(state.remaining)
    )
    free_nominal = sum(max(0.0, pallet.volume - item.box_volume) for item in state.pallets)
    additional_volume = max(0.0, remaining_volume - free_nominal)
    lower_bound = len(state.pallets) + math.ceil((additional_volume - EPSILON) / pallet.volume)
    sum_heights = sum(item.used_height for item in state.pallets)
    placements = [placement for item in state.pallets for placement in item.placements]
    placed_volume = sum(placement.volume for placement in placements)
    normalized_vertical_moment = _normalized_vertical_moment(
        placements, pallet
    )
    # Pallet coordinates restart at (0, 0) for every pallet.  Flattening all
    # boxes into one fictitious geometry makes cartons on different pallets
    # overlap and can reverse an otherwise clear local improvement.
    central_axis_void = sum(
        _central_axis_void_score(item.placements, pallet)
        for item in state.pallets
    )
    slab_internal_void = sum(
        _slab_internal_void_score(item.placements, pallet, box_gap)
        for item in state.pallets
    )
    occupied_envelope = pallet.length * pallet.width * sum_heights
    compactness = placed_volume / occupied_envelope if occupied_envelope else 0.0
    average_support = (
        sum(placement.support_ratio for placement in placements) / len(placements)
        if placements
        else 1.0
    )
    layer_fragmentation = sum(
        _plan_layer_fragmentation(item.placements) for item in state.pallets
    )
    robot_risk_score = _state_robot_risk_score(state)
    upper_cluster_score = _state_upper_cluster_score(state, pallet)
    height_priority = _state_height_priority(state, pallet)
    lower_margin_imbalance = _lower_platform_margin_imbalance(state, pallet)
    max_height = max((item.used_height for item in state.pallets), default=0.0)
    return (
        lower_bound,
        len(state.pallets),
        robot_risk_score[0],
        robot_risk_score[1],
        _foundation_priority_penalty(state, preferred_foundation_ids),
        _foundation_layer_alignment_penalty(
            state, pallet, preferred_foundation_ids
        ),
        -round(compactness, 8),
        round(height_priority, 6),
        round(normalized_vertical_moment, 8),
        round(slab_internal_void, 8),
        *upper_cluster_score,
        _state_upper_balance_class(state, pallet),
        round(lower_margin_imbalance, 8),
        round(layer_fragmentation, 8),
        round(sum_heights, 6),
        -round(average_support, 6),
        -round(sum(item.load_path_support_ratio for item in placements) / len(placements), 6)
        if placements else -1.0,
        *_state_upper_balance_score(state, pallet),
        robot_risk_score[2],
        round(central_axis_void, 8),
        -round(placed_volume, 6),
        round(max_height, 6),
        _brief_signature(state),
    )


def _normalized_vertical_moment(
    placements: Sequence[Placement], pallet: PalletSpec
) -> float:
    """用体积加权的箱底平均高度衡量同等总高度下的低层填充程度。"""
    total_volume = sum(item.volume for item in placements)
    if total_volume <= EPSILON:
        return 0.0
    return sum(item.volume * item.z for item in placements) / (
        total_volume * max(pallet.max_height, EPSILON)
    )


def _state_height_priority(state: _SearchState, pallet: PalletSpec) -> float:
    total = 0.0
    for search_pallet in state.pallets:
        height = search_pallet.used_height
        if height < UPPER_LAYER_START_RATIO * pallet.max_height:
            total += height
        else:
            total += (
                math.floor(height / UPPER_LAYER_HEIGHT_TOLERANCE_MM + EPSILON)
                * UPPER_LAYER_HEIGHT_TOLERANCE_MM
            )
    return total


def _state_robot_risk_score(state: _SearchState) -> tuple[float, float, float]:
    risks = [
        item.robot_access_risk
        for search_pallet in state.pallets
        for item in search_pallet.placements
    ]
    severe = [max(0.0, value - ROBOT_ACCESS_SAFE_RISK) for value in risks]
    return (
        round(max(severe, default=0.0), 6),
        round(sum(severe), 6),
        round(max(risks, default=0.0), 6),
    )


def _state_upper_cluster_score(
    state: _SearchState, pallet: PalletSpec
) -> tuple[float, float]:
    gaps: list[float] = []
    for search_pallet in state.pallets:
        previous: list[Placement] = []
        for item in sorted(search_pallet.placements, key=lambda value: value.sequence):
            if item.z >= UPPER_LAYER_START_RATIO * pallet.max_height:
                gaps.append(
                    _prospective_upper_cluster_gap(
                        previous,
                        pallet,
                        item.x,
                        item.y,
                        item.z,
                        item.length,
                        item.width,
                        item.height,
                    )
                )
            previous.append(item)
    return round(max(gaps, default=0.0), 8), round(sum(gaps), 8)


def _lower_platform_margin_imbalance(
    state: _SearchState, pallet: PalletSpec
) -> float:
    """基础层若没有被其他箱型补满，优先保留两侧近似对称的作业余量。"""
    total = 0.0
    for search_pallet in state.pallets:
        bottom = [item for item in search_pallet.placements if item.z <= EPSILON]
        if not bottom:
            continue
        left = min(item.x for item in bottom)
        right_margin = pallet.length - max(item.right for item in bottom)
        back = min(item.y for item in bottom)
        front_margin = pallet.width - max(item.front for item in bottom)
        total += abs(left - right_margin) / max(pallet.length, EPSILON)
        total += abs(back - front_margin) / max(pallet.width, EPSILON)
    return total


@lru_cache(maxsize=4096)
def _final_state_score(
    state: _SearchState,
    pallet: PalletSpec,
    preferred_foundation_ids: Sequence[str] = (),
    box_gap: float = 0.0,
) -> tuple:
    placements = [placement for item in state.pallets for placement in item.placements]
    average_support = sum(item.support_ratio for item in placements) / len(placements)
    switches = sum(_count_switches(item.placements) for item in state.pallets)
    normalized_vertical_moment = _normalized_vertical_moment(placements, pallet)
    central_axis_void = sum(
        _central_axis_void_score(item.placements, pallet)
        for item in state.pallets
    )
    slab_internal_void = sum(
        _slab_internal_void_score(item.placements, pallet, box_gap)
        for item in state.pallets
    )
    sum_heights = sum(item.used_height for item in state.pallets)
    layer_fragmentation = sum(
        _plan_layer_fragmentation(item.placements) for item in state.pallets
    )
    robot_risk_score = _state_robot_risk_score(state)
    return (
        len(state.pallets),
        robot_risk_score[0],
        robot_risk_score[1],
        _foundation_priority_penalty(state, preferred_foundation_ids),
        _foundation_layer_alignment_penalty(
            state, pallet, preferred_foundation_ids
        ),
        round(_state_height_priority(state, pallet), 6),
        round(normalized_vertical_moment, 8),
        round(slab_internal_void, 8),
        *_state_upper_cluster_score(state, pallet),
        _state_upper_balance_class(state, pallet),
        round(_lower_platform_margin_imbalance(state, pallet), 8),
        round(layer_fragmentation, 8),
        round(sum_heights, 6),
        -round(average_support, 6),
        -round(sum(item.load_path_support_ratio for item in placements) / len(placements), 6),
        *_state_upper_balance_score(state, pallet),
        # End-point proximity and centre-axis coverage are useful tie-breaks,
        # not reasons to sacrifice true support or preserve a real empty aisle.
        robot_risk_score[2],
        round(central_axis_void, 8),
        switches,
        _brief_signature(state),
    )


def _foundation_priority_penalty(
    state: _SearchState,
    preferred_foundation_ids: Sequence[str],
) -> int:
    if preferred_foundation_ids and isinstance(preferred_foundation_ids[0], FoundationRule):
        placements = [item for plan in state.pallets for item in plan.placements]
        score = []
        for priority in ("full_layers", "with_remainder"):
            missing, height_cost = 0, 0.0
            for rule in preferred_foundation_ids:
                if rule.priority != priority:
                    continue
                levels = realized_foundation_layers(placements, rule)
                realized = sum(count for _pid, _z, count in levels)
                missing += max(0, rule.full_layers - realized)
                height_cost += sum(z * count for _pid, z, count in levels)
            score.append(missing)
            if priority == "full_layers":
                score.append(round(height_cost, 6))
            # Residual groups prefer complete layers, but not low Z at the
            # expense of taller unrelated towers or splitting across pallets.
            # Their elevation is ranked by the ordinary whole-plan metrics.
        return tuple(score)
    preferred = set(preferred_foundation_ids)
    if not preferred or not state.pallets or not state.pallets[0].placements:
        return 0
    first = min(state.pallets[0].placements, key=lambda item: item.sequence)
    return int(first.order_id not in preferred)


def _foundation_layer_alignment_penalty(
    state: _SearchState,
    pallet: PalletSpec,
    preferred_foundation_ids: Sequence[str],
) -> float:
    """Prefer a complete foundation centred on its actual support platform.

    Foundation priority previously certified only the layer count and height.
    Consequently an equally complete template could be kept against one pallet
    edge to counterbalance a later, already-offset upper stack.  Score the
    foundation as soon as it is complete so subsequent boxes are constructed
    around the stable anchor instead.  This is a deterministic tie-break inside
    an already safe pallet-count/risk/foundation band; it does not add search
    nodes or manufacture a partial layer.
    """
    if (
        not preferred_foundation_ids
        or not isinstance(preferred_foundation_ids[0], FoundationRule)
    ):
        return 0.0

    total = 0.0
    for search_pallet in state.pallets:
        placements = search_pallet.placements
        for rule in preferred_foundation_ids:
            levels: dict[float, list[Placement]] = {}
            for item in placements:
                if item.order_id in rule.members:
                    levels.setdefault(round(item.z, 6), []).append(item)
            for z, layer in levels.items():
                if len(layer) < rule.capacity:
                    continue
                if z <= EPSILON:
                    platform_left, platform_right = 0.0, pallet.length
                    platform_back, platform_front = 0.0, pallet.width
                else:
                    supports = [
                        item
                        for item in placements
                        if abs(item.top - z) <= EPSILON
                        and any(_footprints_overlap(item, box) for box in layer)
                    ]
                    if not supports:
                        continue
                    platform_left = min(item.x for item in supports)
                    platform_right = max(item.right for item in supports)
                    platform_back = min(item.y for item in supports)
                    platform_front = max(item.front for item in supports)

                layer_center_x = (
                    min(item.x for item in layer)
                    + max(item.right for item in layer)
                ) / 2.0
                layer_center_y = (
                    min(item.y for item in layer)
                    + max(item.front for item in layer)
                ) / 2.0
                platform_center_x = (platform_left + platform_right) / 2.0
                platform_center_y = (platform_back + platform_front) / 2.0
                complete_layers = len(layer) // rule.capacity
                total += complete_layers * (
                    abs(layer_center_x - platform_center_x)
                    / max(pallet.length, EPSILON)
                    + abs(layer_center_y - platform_center_y)
                    / max(pallet.width, EPSILON)
                )
    return round(total, 8)


def _count_switches(placements: Sequence[Placement]) -> int:
    return sum(
        previous.order_id != current.order_id
        for previous, current in zip(placements, placements[1:])
    )


def _max_delivery_runs(state: _SearchState) -> int:
    counts = _delivery_run_counts(
        item.order_id
        for pallet in state.pallets
        for item in pallet.placements
    )
    return max(counts.values(), default=0)


def _result_delivery_run_counts(plans: Sequence[PalletPlan]) -> dict[str, int]:
    return _delivery_run_counts(
        item.order_id
        for plan in sorted(plans, key=lambda value: value.pallet_id)
        for item in sorted(plan.placements, key=lambda value: value.sequence)
    )


def _delivery_run_counts(order_ids: Iterable[str]) -> dict[str, int]:
    counts: dict[str, int] = {}
    previous: Optional[str] = None
    for order_id in order_ids:
        if order_id != previous:
            counts[order_id] = counts.get(order_id, 0) + 1
        previous = order_id
    return counts


def _raise_if_cancelled(cancel_check: Optional[Callable[[], bool]]) -> None:
    if cancel_check is not None and cancel_check():
        raise OptimizationCancelled("优化已取消。")


def _report_progress(
    callback: Optional[Callable[[int, int], None]],
    total: int,
    fraction: float,
) -> None:
    if callback is None:
        return
    done = round(total * min(1.0, max(0.0, fraction)))
    if fraction < 1.0:
        done = min(done, max(0, total - 1))
    callback(done, total)


def _brief_signature(state: _SearchState) -> tuple:
    return tuple(
        tuple(
            (
                item.order_id,
                round(item.x, 3),
                round(item.y, 3),
                round(item.z, 3),
                item.rotation_z_deg,
            )
            for item in pallet.placements
        )
        for pallet in state.pallets
    )


def _state_key(state: _SearchState) -> tuple:
    return (state.remaining, _brief_signature(state))


def _rectangle_union_area(rectangles: Sequence[tuple[float, float, float, float]]) -> float:
    x_coordinates = sorted({value for rectangle in rectangles for value in rectangle[:2]})
    area = 0.0
    for left, right in zip(x_coordinates, x_coordinates[1:]):
        if right - left <= EPSILON:
            continue
        intervals = [
            (back, front)
            for rect_left, rect_right, back, front in rectangles
            if rect_left < right - EPSILON and rect_right > left + EPSILON
        ]
        intervals.sort()
        merged_length = 0.0
        if intervals:
            current_start, current_end = intervals[0]
            for start, end in intervals[1:]:
                if start <= current_end + EPSILON:
                    current_end = max(current_end, end)
                else:
                    merged_length += current_end - current_start
                    current_start, current_end = start, end
            merged_length += current_end - current_start
        area += (right - left) * merged_length
    return area


def _boxes_respect_gap(first: Placement, second: Placement, box_gap: float) -> bool:
    if not _intervals_overlap(first.z, first.top, second.z, second.top):
        return True
    return _horizontal_gap_ok(
        first.x,
        first.right,
        first.y,
        first.front,
        second.x,
        second.right,
        second.y,
        second.front,
        box_gap,
    )


def _horizontal_gap_ok(
    first_left: float,
    first_right: float,
    first_back: float,
    first_front: float,
    second_left: float,
    second_right: float,
    second_back: float,
    second_front: float,
    box_gap: float,
) -> bool:
    x_separation = max(second_left - first_right, first_left - second_right)
    y_separation = max(second_back - first_front, first_back - second_front)
    return x_separation + EPSILON >= box_gap or y_separation + EPSILON >= box_gap


def _intervals_overlap(first_start: float, first_end: float, second_start: float, second_end: float) -> bool:
    return min(first_end, second_end) - max(first_start, second_start) > EPSILON
