from __future__ import annotations

import math
from collections import OrderedDict
from contextvars import ContextVar
from dataclasses import dataclass, replace
from typing import Any, Iterable, Optional, Sequence

from .models import GripperSpec, PalletPlan, Placement, Pose6
from .construction import ConstructionFrontier


EPSILON = 1e-7
TRANSITION_CACHE_LIMIT = 4096
CLEARANCE_CACHE_LIMIT = 32768
_TRANSITION_CACHE = ContextVar('transition_selection_cache',default=None)


def begin_transition_cache():
    return _TRANSITION_CACHE.set(dict(values=OrderedDict(),hits=0,misses=0,
        clearance=OrderedDict(),clearance_hits=0,clearance_misses=0))


def end_transition_cache(token):
    _TRANSITION_CACHE.reset(token)


def transition_cache_summary():
    cache=_TRANSITION_CACHE.get()
    return (dict(model='exact_prefix_geometry_v1',hits=cache['hits'],misses=cache['misses'],
                 entries=len(cache['values']),limit=TRANSITION_CACHE_LIMIT,
                 clearance_model='exact_sweep_pair_v1',clearance_hits=cache['clearance_hits'],
                 clearance_misses=cache['clearance_misses'],clearance_entries=len(cache['clearance']),
                 clearance_limit=CLEARANCE_CACHE_LIMIT) if cache else None)


class ApproachPathError(RuntimeError):
    """固定垛型无法生成安全、连续的MoveL进入路径。"""


@dataclass(frozen=True)
class ApproachSettings:
    height_factor: float = 1.2
    horizontal_factor: float = 0.8
    vertical_clearance: float = 30.0
    squeeze_risk_clearance: float = 30.0
    strict_construction_height: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.strict_construction_height, bool):
            raise ValueError("严格施工高度模式必须是布尔值。")
        if self.height_factor <= 0.0:
            raise ValueError("过渡点高度系数必须大于0。")
        if self.horizontal_factor < 0.0:
            raise ValueError("过渡点水平偏移系数不能小于0。")
        if self.vertical_clearance < 0.0:
            raise ValueError("垂直落箱安全余量不能小于0。")
        if self.squeeze_risk_clearance < 0.0:
            raise ValueError("侧向挤压风险间距不能小于0。")


def transition_candidates(
    placement: Placement,
    settings: ApproachSettings = ApproachSettings(),
) -> tuple[Pose6, ...]:
    """按固定顺序生成垂直、四个轴向和四个对角过渡位姿。"""
    x, y, z, rx, ry, rz = (float(value) for value in placement.placement_pose)
    dx = settings.horizontal_factor * placement.length
    dy = settings.horizontal_factor * placement.width
    dz = settings.height_factor * placement.height
    offsets = (
        (0.0, 0.0),
        (-dx, 0.0),
        (dx, 0.0),
        (0.0, -dy),
        (0.0, dy),
        (-dx, -dy),
        (-dx, dy),
        (dx, -dy),
        (dx, dy),
    )
    return tuple((x + ox, y + oy, z + dz, rx, ry, rz) for ox, oy in offsets)


def find_transition_pose(
    placement: Placement,
    previous: Sequence[Placement],
    gripper: GripperSpec,
    settings: ApproachSettings = ApproachSettings(),
) -> Optional[Pose6]:
    cache=_TRANSITION_CACHE.get()
    if (cache is None or type(placement) is not Placement or type(gripper) is not GripperSpec
            or any(type(b) is not Placement for b in previous)):
        return _find_transition_pose_uncached(placement,previous,gripper,settings)
    # No rounding, translation assumptions or obstacle omission. Sequencing
    # metadata/old poses do not affect this selector; the ordered actual prefix
    # bounds, current geometry/pose, complete tool/settings and implementation
    # dependencies do. Independent hard replay never uses this cache.
    dependencies=(_find_transition_pose_uncached,transition_candidates,transition_path_is_clear,
        _squeeze_risk_constraints,_candidate_matches_squeeze_risks,_vertical_corridor_clearance,
        _transition_swept_clearance,_transition_start_clearance,_moving_parts,
        _swept_aabb_intersects,_minimum_swept_aabb_clearance,_minimum_swept_aabb_clearance_uncached,
        _is_direct_support,_interval_gap,
        GripperSpec.oriented_size,Placement.placement_pose)
    key=((placement.x,placement.y,placement.z,placement.length,placement.width,placement.height,
          placement.rotation_z_deg,tuple(placement.placement_pose)),
         tuple((b.x,b.right,b.y,b.front,b.z,b.top) for b in previous),gripper,settings,EPSILON,dependencies)
    values=cache['values']
    if key in values:
        cache['hits']+=1
        values.move_to_end(key)
        return values[key]
    cache['misses']+=1
    pose=_find_transition_pose_uncached(placement,previous,gripper,settings)
    if len(values)>=TRANSITION_CACHE_LIMIT:
        values.popitem(last=False)
    values[key]=pose
    return pose


def _find_transition_pose_uncached(
    placement: Placement,
    previous: Sequence[Placement],
    gripper: GripperSpec,
    settings: ApproachSettings = ApproachSettings(),
) -> Optional[Pose6]:
    candidates = transition_candidates(placement, settings)
    layer_first = not any(abs(item.z - placement.z) <= EPSILON for item in previous)
    squeeze_risks = _squeeze_risk_constraints(
        placement,
        previous,
        settings.squeeze_risk_clearance,
    )
    ranked: list[tuple[tuple[float, float, float, int], Pose6]] = []
    for index, candidate in enumerate(candidates):
        if not _candidate_matches_squeeze_risks(
            candidate,
            placement,
            squeeze_risks,
        ):
            continue
        vertical = (
            abs(candidate[0] - placement.placement_pose[0]) <= EPSILON
            and abs(candidate[1] - placement.placement_pose[1]) <= EPSILON
        )
        if vertical and previous and not layer_first:
            if _vertical_corridor_clearance(placement, previous, gripper) + EPSILON < settings.vertical_clearance:
                continue
        if not transition_path_is_clear(candidate, placement, previous, gripper):
            continue
        horizontal = math.hypot(
            candidate[0] - placement.placement_pose[0],
            candidate[1] - placement.placement_pose[1],
        )
        swept_clearance = _transition_swept_clearance(
            candidate, placement, previous, gripper
        )
        open_side_clearance = _transition_start_clearance(
            candidate, placement, previous, gripper
        )
        ranked.append(
            ((-swept_clearance, -open_side_clearance, horizontal, index), candidate)
        )
    return min(ranked, key=lambda item: item[0])[1] if ranked else None


def transition_respects_squeeze_risks(
    transition_pose: Sequence[float],
    placement: Placement,
    previous: Sequence[Placement],
    settings: ApproachSettings = ApproachSettings(),
) -> bool:
    """验证过渡点是否位于所有高侧邻箱的相反开放侧。"""
    if len(transition_pose) != 6:
        return False
    risks = _squeeze_risk_constraints(
        placement,
        previous,
        settings.squeeze_risk_clearance,
    )
    return _candidate_matches_squeeze_risks(transition_pose, placement, risks)


def transition_path_is_clear(
    transition_pose: Sequence[float],
    placement: Placement,
    previous: Sequence[Placement],
    gripper: GripperSpec,
) -> bool:
    if len(transition_pose) != 6:
        return False
    final = tuple(float(value) for value in placement.placement_pose)
    start = tuple(float(value) for value in transition_pose)
    if start[2] <= final[2] + EPSILON:
        return False
    if any(abs(start[index] - final[index]) > EPSILON for index in (3, 4, 5)):
        return False
    moving_parts = _moving_parts(placement, gripper)
    delta = (final[0] - start[0], final[1] - start[1], final[2] - start[2])
    for item in previous:
        obstacle = (item.x, item.right, item.y, item.front, item.z, item.top)
        for offset_z, length, width, height in moving_parts:
            center_start = (start[0], start[1], start[2] + offset_z)
            if _swept_aabb_intersects(center_start, delta, length, width, height, obstacle):
                return False
    return True


def assign_transition_poses(
    plans: Iterable[PalletPlan],
    *,
    support_threshold: float,
    gripper: GripperSpec,
    settings: ApproachSettings = ApproachSettings(),
) -> list[PalletPlan]:
    """在固定SKU块顺序内，以支撑就绪、低位、近原点顺序生成双位姿。"""
    from . import packing as geometry

    assigned_plans: list[PalletPlan] = []
    for plan in plans:
        source = sorted(plan.placements, key=lambda item: item.sequence)
        blocks: list[list[Placement]] = []
        for item in source:
            if not blocks or blocks[-1][0].order_id != item.order_id:
                blocks.append([item])
            else:
                blocks[-1].append(item)
        scheduled: list[Placement] = []
        for block in blocks:
            scheduled_block = _schedule_block(
                block,
                scheduled,
                support_threshold,
                gripper,
                settings,
                geometry,
            )
            if scheduled_block is None:
                # 快速贪心顺序走入死路时才启用完整前瞻；每次放箱前确保
                # 所有尚未执行的同SKU纸箱仍至少保留一条MoveL路径；若有
                # 多种可能则回溯换序，并按已码放集合记忆失败状态。
                scheduled_block = _search_block_order(
                    block,
                    scheduled,
                    support_threshold,
                    gripper,
                    settings,
                    geometry,
                )
            if scheduled_block is None:
                constraint = "、严格施工高度" if settings.strict_construction_height else ""
                raise ApproachPathError(
                    f"垛{plan.pallet_id}规格{block[0].order_id}没有满足支撑{constraint}和MoveL路径的下一箱。"
                )
            scheduled.extend(scheduled_block)
        assigned_plans.append(PalletPlan(plan.pallet_id, scheduled))
    return assigned_plans


def _schedule_block(
    block: Sequence[Placement],
    scheduled_prefix: Sequence[Placement],
    support_threshold: float,
    gripper: GripperSpec,
    settings: ApproachSettings,
    geometry: Any,
) -> Optional[list[Placement]]:
    """按正常优先级快速安排一个连续SKU块。"""
    scheduled = list(scheduled_prefix)
    remaining = list(block)
    scheduled_block: list[Placement] = []
    while remaining:
        ready = _ready_block_options(
            remaining,
            scheduled,
            support_threshold,
            gripper,
            settings,
            geometry,
            forward_check=False,
        )
        if not ready:
            return None
        _rank, item, support, load_path, transition = min(
            ready,
            key=lambda value: value[0],
        )
        updated = replace(
            item,
            sequence=len(scheduled) + 1,
            support_ratio=support,
            load_path_support_ratio=load_path,
            interlock_score=geometry._candidate_interlock_score(
                scheduled,
                item.order_id,
                item.x,
                item.y,
                item.z,
                item.length,
                item.width,
                item.rotation_z_deg,
            ),
            robot_access_risk=geometry._robot_body_access_risk(
                item,
                scheduled,
                gripper,
            ),
            transition_pose_value=transition,
        )
        scheduled.append(updated)
        scheduled_block.append(updated)
        remaining.remove(item)
    return scheduled_block


def _search_block_order(
    block: Sequence[Placement],
    scheduled_prefix: Sequence[Placement],
    support_threshold: float,
    gripper: GripperSpec,
    settings: ApproachSettings,
    geometry: Any,
) -> Optional[list[Placement]]:
    """在快速顺序失败后，以完整路径前瞻和记忆回溯寻找安全换序。"""
    failed_states: set[frozenset[int]] = set()

    def visit(
        scheduled: list[Placement],
        remaining: list[Placement],
        scheduled_block: list[Placement],
    ) -> Optional[list[Placement]]:
        if not remaining:
            return scheduled_block
        state = frozenset(id(item) for item in remaining)
        if state in failed_states:
            return None
        ready = _ready_block_options(
            remaining,
            scheduled,
            support_threshold,
            gripper,
            settings,
            geometry,
            forward_check=True,
        )
        for _rank, item, support, load_path, transition in sorted(
            ready,
            key=lambda value: value[0],
        ):
            updated = _updated_placement(
                item,
                scheduled,
                support,
                load_path,
                transition,
                gripper,
                geometry,
            )
            next_remaining = [pending for pending in remaining if pending is not item]
            result = visit(
                [*scheduled, updated],
                next_remaining,
                [*scheduled_block, updated],
            )
            if result is not None:
                return result
        failed_states.add(state)
        return None

    return visit(list(scheduled_prefix), list(block), [])


def _ready_block_options(
    remaining: Sequence[Placement],
    scheduled: Sequence[Placement],
    support_threshold: float,
    gripper: GripperSpec,
    settings: ApproachSettings,
    geometry: Any,
    *,
    forward_check: bool,
) -> list[tuple[tuple[float, ...], Placement, float, float, Pose6]]:
    ready: list[tuple[tuple[float, ...], Placement, float, float, Pose6]] = []
    frontier = ConstructionFrontier.from_placements(scheduled) if settings.strict_construction_height else None
    for item in remaining:
        if frontier is not None and not frontier.allows(item.top):
            continue
        support, _center_supported = geometry.calculate_support(
            item.x,
            item.y,
            item.z,
            item.length,
            item.width,
            scheduled,
        )
        if support + EPSILON < support_threshold:
            continue
        transition = find_transition_pose(item, scheduled, gripper, settings)
        if transition is None:
            continue
        if forward_check:
            future_previous = (*scheduled, item)
            if frontier is not None:
                future_frontier = ConstructionFrontier(frontier.highest_top, frontier.bottom)
                future_frontier.add(item.z, item.top)
                if any(not future_frontier.allows(pending.top) for pending in remaining if pending is not item):
                    continue
            if any(
                find_transition_pose(pending, future_previous, gripper, settings)
                is None
                for pending in remaining
                if pending is not item
            ):
                continue
        load_path = geometry.calculate_load_path_support(
            item.x,
            item.y,
            item.z,
            item.length,
            item.width,
            scheduled,
        )
        center_x, center_y, _ = item.top_center
        ready.append(
            (
                (
                    item.z,
                    math.hypot(center_x, center_y),
                    item.y,
                    item.x,
                    item.rotation_z_deg,
                    item.box_index,
                ),
                item,
                support,
                load_path,
                transition,
            )
        )
    return ready


def _updated_placement(
    item: Placement,
    scheduled: Sequence[Placement],
    support: float,
    load_path: float,
    transition: Pose6,
    gripper: GripperSpec,
    geometry: Any,
) -> Placement:
    return replace(
        item,
        sequence=len(scheduled) + 1,
        support_ratio=support,
        load_path_support_ratio=load_path,
        interlock_score=geometry._candidate_interlock_score(
            scheduled,
            item.order_id,
            item.x,
            item.y,
            item.z,
            item.length,
            item.width,
            item.rotation_z_deg,
        ),
        robot_access_risk=geometry._robot_body_access_risk(
            item,
            scheduled,
            gripper,
        ),
        transition_pose_value=transition,
    )


def _moving_parts(
    placement: Placement, gripper: GripperSpec
) -> tuple[tuple[float, float, float, float], ...]:
    if gripper.geometry_mode == 'fixed':
        tool_length, tool_width = gripper.oriented_size(placement.rotation_z_deg)
        tool_length += 2.0 * gripper.clearance
        tool_width += 2.0 * gripper.clearance
    else:
        tool_length, tool_width = gripper.safety_size(
            placement.length, placement.width, placement.rotation_z_deg)
    # offset_z均相对上表面中心位姿：纸箱中心在-H/2，夹具本体中心在吸盘伸出量之上。
    return (
        (-placement.height / 2.0, placement.length, placement.width, placement.height),
        (
            gripper.contact_height + gripper.body_height / 2.0,
            tool_length,
            tool_width,
            gripper.body_height,
        ),
    )


def _squeeze_risk_constraints(
    placement: Placement,
    previous: Sequence[Placement],
    clearance: float,
) -> tuple[frozenset[str], ...]:
    """逐障碍返回挤压风险方向；斜对角障碍可沿任一分量远离。"""
    if clearance <= EPSILON:
        return ()
    constraints: list[frozenset[str]] = []
    for item in previous:
        if item.top <= placement.z + EPSILON:
            continue
        x_gap = _interval_gap(placement.x, placement.right, item.x, item.right)
        y_gap = _interval_gap(placement.y, placement.front, item.y, item.front)
        if x_gap + EPSILON >= clearance or y_gap + EPSILON >= clearance:
            continue
        sides: set[str] = set()
        if item.right <= placement.x + EPSILON:
            sides.add("x-")
        elif item.x >= placement.right - EPSILON:
            sides.add("x+")
        if item.front <= placement.y + EPSILON:
            sides.add("y-")
        elif item.y >= placement.front - EPSILON:
            sides.add("y+")
        if sides:
            constraints.append(frozenset(sides))
    return tuple(constraints)


def _interval_gap(
    first_min: float,
    first_max: float,
    second_min: float,
    second_max: float,
) -> float:
    return max(0.0, first_min - second_max, second_min - first_max)


def _candidate_matches_squeeze_risks(
    transition_pose: Sequence[float],
    placement: Placement,
    risks: Sequence[frozenset[str]],
) -> bool:
    final_x, final_y = placement.placement_pose[:2]
    offset_x = float(transition_pose[0]) - float(final_x)
    offset_y = float(transition_pose[1]) - float(final_y)
    satisfied_sides = frozenset(
        side
        for side, satisfied in (
            ("x-", offset_x > EPSILON),
            ("x+", offset_x < -EPSILON),
            ("y-", offset_y > EPSILON),
            ("y+", offset_y < -EPSILON),
        )
        if satisfied
    )
    return all(bool(constraint & satisfied_sides) for constraint in risks)


def _swept_aabb_intersects(
    center_start: tuple[float, float, float],
    delta: tuple[float, float, float],
    length: float,
    width: float,
    height: float,
    obstacle: tuple[float, float, float, float, float, float],
) -> bool:
    half = (length / 2.0, width / 2.0, height / 2.0)
    obstacle_axes = ((obstacle[0], obstacle[1]), (obstacle[2], obstacle[3]), (obstacle[4], obstacle[5]))
    entry, exit_ = 0.0, 1.0
    for axis in range(3):
        lower = obstacle_axes[axis][0] - half[axis] + EPSILON
        upper = obstacle_axes[axis][1] + half[axis] - EPSILON
        velocity = delta[axis]
        start = center_start[axis]
        if abs(velocity) <= EPSILON:
            if not lower < start < upper:
                return False
            continue
        first = (lower - start) / velocity
        second = (upper - start) / velocity
        axis_entry, axis_exit = min(first, second), max(first, second)
        entry = max(entry, axis_entry)
        exit_ = min(exit_, axis_exit)
        if entry >= exit_ - EPSILON:
            return False
    # t=1处与支撑顶面接触是合法终点；仅开区间内的体积穿透视为碰撞。
    return entry < exit_ - EPSILON and entry < 1.0 - EPSILON and exit_ > EPSILON


def _vertical_corridor_clearance(
    placement: Placement,
    previous: Sequence[Placement],
    gripper: GripperSpec,
) -> float:
    length = max(placement.length, gripper.oriented_size(placement.rotation_z_deg)[0] + 2.0 * gripper.clearance)
    width = max(placement.width, gripper.oriented_size(placement.rotation_z_deg)[1] + 2.0 * gripper.clearance)
    cx, cy, _ = placement.top_center
    left, right = cx - length / 2.0, cx + length / 2.0
    back, front = cy - width / 2.0, cy + width / 2.0
    relevant = [item for item in previous if item.top > placement.z + EPSILON]
    if not relevant:
        return math.inf
    return min(
        math.hypot(max(0.0, left - item.right, item.x - right), max(0.0, back - item.front, item.y - front))
        for item in relevant
    )


def _transition_start_clearance(
    transition: Pose6,
    placement: Placement,
    previous: Sequence[Placement],
    gripper: GripperSpec,
) -> float:
    if not previous:
        return math.inf
    parts = _moving_parts(placement, gripper)
    distances: list[float] = []
    for item in previous:
        for offset_z, length, width, height in parts:
            center_z = transition[2] + offset_z
            if center_z + height / 2.0 <= item.z + EPSILON or center_z - height / 2.0 >= item.top - EPSILON:
                continue
            left, right = transition[0] - length / 2.0, transition[0] + length / 2.0
            back, front = transition[1] - width / 2.0, transition[1] + width / 2.0
            distances.append(
                math.hypot(
                    max(0.0, left - item.right, item.x - right),
                    max(0.0, back - item.front, item.y - front),
                )
            )
    return min(distances, default=math.inf)


def _transition_swept_clearance(
    transition: Pose6,
    placement: Placement,
    previous: Sequence[Placement],
    gripper: GripperSpec,
) -> float:
    """精确计算纸箱/夹具沿MoveL线段对既有箱体的最小AABB间隙。

    目标箱的直接支撑面只在终点发生允许的面接触，不参与候选优先级；
    它仍由 ``transition_path_is_clear`` 检查，任何终点前的体积穿透都会被拒绝。
    """

    if not previous:
        return math.inf
    final = tuple(float(value) for value in placement.placement_pose)
    delta = (final[0] - transition[0], final[1] - transition[1], final[2] - transition[2])
    distances: list[float] = []
    for item in previous:
        if _is_direct_support(item, placement):
            continue
        obstacle = (item.x, item.right, item.y, item.front, item.z, item.top)
        for offset_z, length, width, height in _moving_parts(placement, gripper):
            center_start = (
                float(transition[0]),
                float(transition[1]),
                float(transition[2]) + offset_z,
            )
            distances.append(
                _minimum_swept_aabb_clearance(
                    center_start,
                    delta,
                    length,
                    width,
                    height,
                    obstacle,
                )
            )
    return min(distances, default=math.inf)


def _is_direct_support(item: Placement, placement: Placement) -> bool:
    if abs(item.top - placement.z) > EPSILON:
        return False
    overlap_x = min(item.right, placement.right) - max(item.x, placement.x)
    overlap_y = min(item.front, placement.front) - max(item.y, placement.y)
    return overlap_x > EPSILON and overlap_y > EPSILON


def _minimum_swept_aabb_clearance(
    center_start: tuple[float, float, float],
    delta: tuple[float, float, float],
    length: float,
    width: float,
    height: float,
    obstacle: tuple[float, float, float, float, float, float],
) -> float:
    cache=_TRANSITION_CACHE.get()
    if cache is None:
        return _minimum_swept_aabb_clearance_uncached(center_start,delta,length,width,height,obstacle)
    # This is ranking distance, not the independent Boolean collision replay.
    # Identical motion/obstacle pairs recur in different execution prefixes.
    key=(tuple(center_start),tuple(delta),length,width,height,tuple(obstacle),
         EPSILON,_minimum_swept_aabb_clearance_uncached)
    values=cache['clearance']
    if key in values:
        cache['clearance_hits']+=1
        values.move_to_end(key)
        return values[key]
    cache['clearance_misses']+=1
    distance=_minimum_swept_aabb_clearance_uncached(center_start,delta,length,width,height,obstacle)
    if len(values)>=CLEARANCE_CACHE_LIMIT:
        values.popitem(last=False)
    values[key]=distance
    return distance


def _minimum_swept_aabb_clearance_uncached(
    center_start: tuple[float, float, float],
    delta: tuple[float, float, float],
    length: float,
    width: float,
    height: float,
    obstacle: tuple[float, float, float, float, float, float],
) -> float:
    """求移动AABB与静止AABB在闭线段 t∈[0,1] 上的欧氏最小距离。"""

    half = (length / 2.0, width / 2.0, height / 2.0)
    obstacle_axes = (
        (obstacle[0], obstacle[1]),
        (obstacle[2], obstacle[3]),
        (obstacle[4], obstacle[5]),
    )
    # 每轴间距是 max(0, a*t+b, c*t+d)。其分段点是移动外廓与障碍
    # 外廓相接的时刻；每个分段内总距离平方为一元二次函数。
    points = {0.0, 1.0}
    axis_lines: list[tuple[tuple[float, float], tuple[float, float]]] = []
    for axis in range(3):
        start = center_start[axis]
        velocity = delta[axis]
        obstacle_min, obstacle_max = obstacle_axes[axis]
        before = (-velocity, obstacle_min - half[axis] - start)
        after = (velocity, start - half[axis] - obstacle_max)
        axis_lines.append((before, after))
        for slope, intercept in (before, after):
            if abs(slope) <= EPSILON:
                continue
            value = -intercept / slope
            if EPSILON < value < 1.0 - EPSILON:
                points.add(value)

    ordered = sorted(points)
    candidates = set(ordered)
    for left, right in zip(ordered, ordered[1:]):
        midpoint = (left + right) / 2.0
        active: list[tuple[float, float]] = []
        for before, after in axis_lines:
            options = ((0.0, 0.0), before, after)
            active.append(max(options, key=lambda line: line[0] * midpoint + line[1]))
        quadratic = sum(slope * slope for slope, _intercept in active)
        linear = sum(slope * intercept for slope, intercept in active)
        if quadratic > EPSILON:
            stationary = -linear / quadratic
            if left < stationary < right:
                candidates.add(stationary)

    minimum_squared = math.inf
    for value in candidates:
        squared = 0.0
        for before, after in axis_lines:
            separation = max(
                0.0,
                before[0] * value + before[1],
                after[0] * value + after[1],
            )
            squared += separation * separation
        minimum_squared = min(minimum_squared, squared)
    return math.sqrt(minimum_squared)
