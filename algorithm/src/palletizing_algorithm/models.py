from __future__ import annotations

import json
import math
import random
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional, Union


Pose6 = tuple[float, float, float, float, float, float]


def require_strict_construction_height(value: bool) -> None:
    """New planning has one production rule; historical results keep their flag."""
    if not isinstance(value, bool):
        raise ValueError("严格施工高度模式必须是布尔值。")
    if not value:
        raise ValueError("当前算法仅支持严格施工高度，不能设置strict_construction_height=false。")


DEFAULT_ORDER_RANGES: dict[str, tuple[int, int]] = {
    "length": (200, 600),
    "width": (150, 500),
    "height": (120, 400),
    "quantity": (2, 12),
}

CONTIGUOUS_MODE = "order_contiguous"
# 客户现场只接受同一纸箱规格连续送料。旧值仅用于读取历史 JSON，全部迁移到连续模式。
LEGACY_PLACEMENT_MODES = {
    "limited_interleaved",
    "interleaved",
    "cross_pallet",
    "full_interleaved",
}
PLACEMENT_MODES = {CONTIGUOUS_MODE}


def normalize_placement_mode(value: str) -> str:
    return CONTIGUOUS_MODE if value in LEGACY_PLACEMENT_MODES else value


@dataclass(frozen=True)
class PalletSpec:
    length: float = 1200.0
    width: float = 1000.0
    max_height: float = 1800.0
    unit: str = "mm"

    def __post_init__(self) -> None:
        if self.length <= 0 or self.width <= 0 or self.max_height <= 0:
            raise ValueError("码垛长、宽和最大高度必须大于 0。")

    @property
    def volume(self) -> float:
        return self.length * self.width * self.max_height

    def to_dict(self) -> dict[str, Any]:
        return {
            "length": _number(self.length),
            "width": _number(self.width),
            "max_height": _number(self.max_height),
            "unit": self.unit,
        }


@dataclass(frozen=True)
class GripperSpec:
    """Fixed envelope, or a carton-cover envelope bounded below by reference dimensions."""

    length: float = 500.0
    width: float = 400.0
    clearance: float = 10.0
    contact_height: float = 50.0
    body_height: float = 60.0
    geometry_mode: str = "fixed"

    def __post_init__(self) -> None:
        if self.geometry_mode == "variable_minimum":  # Explicit legacy geometry alias; identical bounds.
            object.__setattr__(self, "geometry_mode", "carton_cover")
        if not isinstance(self.geometry_mode,str) or self.geometry_mode not in {"fixed", "carton_cover"}:
            raise ValueError("夹具模型必须是fixed或carton_cover。")
        if self.length <= 0 or self.width <= 0:
            raise ValueError("夹具长、宽必须大于 0。")
        if self.clearance < 0:
            raise ValueError("夹具水平安全余量不能小于 0。")
        if self.contact_height < 0:
            raise ValueError("吸盘伸出高度不能小于 0。")
        if self.body_height <= 0:
            raise ValueError("夹具模型高度必须大于 0。")

    def oriented_size(self, rotation_z_deg: int) -> tuple[float, float]:
        if rotation_z_deg % 180 == 90:
            return self.width, self.length
        return self.length, self.width

    def body_size(self, box_length: float, box_width: float, rotation_z_deg: int) -> tuple[float, float]:
        """Oriented body bounds, excluding horizontal clearance; box dimensions are oriented too."""
        length, width = self.oriented_size(rotation_z_deg)
        if self.geometry_mode == "carton_cover":
            return max(box_length, length), max(box_width, width)
        return length, width

    def safety_size(self, box_length: float, box_width: float, rotation_z_deg: int) -> tuple[float, float]:
        """Do not add tool clearance a second time around a larger carton."""
        length, width = self.oriented_size(rotation_z_deg)
        length += 2.0 * self.clearance
        width += 2.0 * self.clearance
        if self.geometry_mode == "carton_cover":
            return max(box_length, length), max(box_width, width)
        return length, width

    def tool_safety_envelope(
        self, placement: "Placement"
    ) -> tuple[float, float, float, float, float]:
        """夹具本体加水平余量的可视化外廓。"""
        # Preserve the hot fixed-model path; adaptive sizing is opt-in.
        if self.geometry_mode == 'fixed':
            tool_length, tool_width = self.oriented_size(placement.rotation_z_deg)
            envelope_length = tool_length + 2.0 * self.clearance
            envelope_width = tool_width + 2.0 * self.clearance
        else:
            envelope_length, envelope_width = self.safety_size(
                placement.length, placement.width, placement.rotation_z_deg)
        center_x, center_y, _center_z = placement.center
        return (
            center_x - envelope_length / 2.0,
            center_y - envelope_width / 2.0,
            placement.top + self.contact_height,
            envelope_length,
            envelope_width,
        )

    def approach_envelope(self, placement: "Placement") -> tuple[float, float, float, float, float]:
        _x, _y, minimum_z, tool_length, tool_width = self.tool_safety_envelope(
            placement
        )
        envelope_length = max(placement.length, tool_length)
        envelope_width = max(placement.width, tool_width)
        center_x, center_y, _center_z = placement.center
        return (
            center_x - envelope_length / 2.0,
            center_y - envelope_width / 2.0,
            minimum_z,
            envelope_length,
            envelope_width,
        )

    def to_dict(self) -> dict[str, Any]:
        value = {
            "length": _number(self.length),
            "width": _number(self.width),
            "horizontal_clearance": _number(self.clearance),
            "suction_cup_extension": _number(self.contact_height),
            "model_height": _number(self.body_height),
        }
        if self.geometry_mode != "fixed":
            value["geometry_mode"] = self.geometry_mode
        return value


@dataclass(frozen=True)
class Order:
    """订单中的一种纸箱规格；类名为兼容既有算法和 JSON 接口而保留。"""

    order_id: str
    length: float
    width: float
    height: float
    quantity: int

    def __post_init__(self) -> None:
        if not self.order_id.strip():
            raise ValueError("纸箱规格不能为空。")
        if self.length <= 0 or self.width <= 0 or self.height <= 0:
            raise ValueError(f"纸箱规格 {self.order_id} 的长、宽、高必须大于 0。")
        if not isinstance(self.quantity, int) or isinstance(self.quantity, bool) or self.quantity <= 0:
            raise ValueError(f"纸箱规格 {self.order_id} 的数量必须是正整数。")

    @property
    def spec_id(self) -> str:
        return self.order_id

    @property
    def unit_volume(self) -> float:
        return self.length * self.width * self.height

    @property
    def total_volume(self) -> float:
        return self.unit_volume * self.quantity

    def orientations(self) -> tuple[tuple[float, float, float, int], ...]:
        original = (self.length, self.width, self.height, 0)
        rotated = (self.width, self.length, self.height, 90)
        return (original,) if self.length == self.width else (original, rotated)

    def to_dict(self) -> dict[str, Any]:
        return {
            "order_id": self.order_id,
            "length": _number(self.length),
            "width": _number(self.width),
            "height": _number(self.height),
            "quantity": self.quantity,
        }


# 新业务术语使用 BoxSpec；Order 保留为历史 API 的兼容名称。
BoxSpec = Order


@dataclass(frozen=True)
class MaterialMaster:
    """一种纸箱规格的仓库满垛主数据。"""

    order_id: str
    full_pallet_quantity: int
    active: bool = True

    def __post_init__(self) -> None:
        normalized_id = self.order_id.strip()
        if not normalized_id:
            raise ValueError("物料主数据中的纸箱规格不能为空。")
        object.__setattr__(self, "order_id", normalized_id)
        if (
            not isinstance(self.full_pallet_quantity, int)
            or isinstance(self.full_pallet_quantity, bool)
            or self.full_pallet_quantity <= 0
        ):
            raise ValueError(
                f"纸箱规格 {self.order_id} 的仓库满垛数量必须是正整数。"
            )
        if not isinstance(self.active, bool):
            raise ValueError(f"纸箱规格 {self.order_id} 的启用状态必须是布尔值。")

    @property
    def spec_id(self) -> str:
        return self.order_id

    def to_dict(self) -> dict[str, Any]:
        return {
            "order_id": self.order_id,
            "full_pallet_quantity": self.full_pallet_quantity,
            "active": self.active,
        }


@dataclass(frozen=True)
class OrderBreakdownLine:
    """订单中一种纸箱规格的满垛直发与散拣拆分结果。"""

    order: Order
    full_pallet_quantity: int
    full_pallet_count: int
    direct_quantity: int
    loose_quantity: int

    def __post_init__(self) -> None:
        integer_fields = (
            ("仓库满垛数量", self.full_pallet_quantity, True),
            ("满垛直发垛数", self.full_pallet_count, False),
            ("满垛直发数量", self.direct_quantity, False),
            ("散拣数量", self.loose_quantity, False),
        )
        for label, value, positive in integer_fields:
            minimum = 1 if positive else 0
            if (
                not isinstance(value, int)
                or isinstance(value, bool)
                or value < minimum
            ):
                qualifier = "正整数" if positive else "非负整数"
                raise ValueError(
                    f"纸箱规格 {self.order.order_id} 的{label}必须是{qualifier}。"
                )
        if self.direct_quantity != (
            self.full_pallet_count * self.full_pallet_quantity
        ):
            raise ValueError(
                f"纸箱规格 {self.order.order_id} 的满垛直发数量与垛数不一致。"
            )
        if self.direct_quantity + self.loose_quantity != self.order.quantity:
            raise ValueError(
                f"纸箱规格 {self.order.order_id} 的拆分数量与订单数量不一致。"
            )
        if self.loose_quantity >= self.full_pallet_quantity:
            raise ValueError(
                f"纸箱规格 {self.order.order_id} 的散拣数量必须小于仓库满垛数量。"
            )

    @property
    def order_id(self) -> str:
        return self.order.order_id

    @property
    def total_quantity(self) -> int:
        return self.order.quantity

    @property
    def loose_order(self) -> Optional[Order]:
        if self.loose_quantity == 0:
            return None
        return Order(
            order_id=self.order.order_id,
            length=self.order.length,
            width=self.order.width,
            height=self.order.height,
            quantity=self.loose_quantity,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "order": self.order.to_dict(),
            "full_pallet_quantity": self.full_pallet_quantity,
            "full_pallet_count": self.full_pallet_count,
            "direct_quantity": self.direct_quantity,
            "loose_quantity": self.loose_quantity,
        }


@dataclass(frozen=True)
class OrderBreakdown:
    """整张客户订单的履约拆分；全部行校验成功后才会创建。"""

    lines: tuple[OrderBreakdownLine, ...]

    def __post_init__(self) -> None:
        if not self.lines:
            raise ValueError("订单拆分结果中至少需要一种纸箱规格。")
        seen: set[str] = set()
        duplicates: set[str] = set()
        for line in self.lines:
            if line.order_id in seen:
                duplicates.add(line.order_id)
            seen.add(line.order_id)
        if duplicates:
            raise ValueError(
                f"订单拆分结果中的纸箱规格不能重复：{', '.join(sorted(duplicates))}"
            )

    @property
    def loose_orders(self) -> list[Order]:
        return [
            loose_order
            for line in self.lines
            for loose_order in [line.loose_order]
            if loose_order is not None
        ]

    @property
    def total_quantity(self) -> int:
        return sum(line.total_quantity for line in self.lines)

    @property
    def full_pallet_count(self) -> int:
        return sum(line.full_pallet_count for line in self.lines)

    @property
    def direct_quantity(self) -> int:
        return sum(line.direct_quantity for line in self.lines)

    @property
    def loose_quantity(self) -> int:
        return sum(line.loose_quantity for line in self.lines)

    def to_dict(self) -> dict[str, Any]:
        return {
            "summary": {
                "total_quantity": self.total_quantity,
                "full_pallet_count": self.full_pallet_count,
                "direct_quantity": self.direct_quantity,
                "loose_quantity": self.loose_quantity,
            },
            "lines": [line.to_dict() for line in self.lines],
        }


@dataclass(frozen=True)
class Placement:
    pallet_id: int
    sequence: int
    order_id: str
    box_index: int
    x: float
    y: float
    z: float
    length: float
    width: float
    height: float
    rotation_z_deg: int
    support_ratio: float
    interlock_score: float = 0.0
    robot_access_risk: float = 0.0
    load_path_support_ratio: float = 1.0
    transition_pose_value: Optional[Pose6] = None

    def __post_init__(self) -> None:
        if not 0.0 <= self.interlock_score <= 1.0:
            raise ValueError("放置结果的交错评分必须在 [0, 1] 范围内。")
        if self.robot_access_risk < 0.0:
            raise ValueError("放置结果的机器人局部压迫风险不能小于 0。")
        if not 0.0 <= self.load_path_support_ratio <= 1.0:
            raise ValueError("放置结果的承载链支撑率必须在 [0, 1] 范围内。")

    @property
    def right(self) -> float:
        return self.x + self.length

    @property
    def front(self) -> float:
        return self.y + self.width

    @property
    def top(self) -> float:
        return self.z + self.height

    @property
    def volume(self) -> float:
        return self.length * self.width * self.height

    @property
    def origin(self) -> tuple[float, float, float]:
        return (self.x, self.y, self.z)

    @property
    def center(self) -> tuple[float, float, float]:
        return (
            self.x + self.length / 2.0,
            self.y + self.width / 2.0,
            self.z + self.height / 2.0,
        )

    @property
    def top_center(self) -> tuple[float, float, float]:
        """纸箱上表面中心点，仅用于几何描述。"""
        return (
            self.x + self.length / 2.0,
            self.y + self.width / 2.0,
            self.top,
        )

    @property
    def bottom_center(self) -> tuple[float, float, float]:
        """纸箱下表面中心点，仅用于几何描述。"""
        return (
            self.x + self.length / 2.0,
            self.y + self.width / 2.0,
            self.z,
        )

    @property
    def placement_pose(self) -> tuple[float, float, float, int, int, int]:
        """上表面中心码垛位姿，采用 XYZ 内旋，顺序为 x、y、z、Rx、Ry、Rz。"""
        center_x, center_y, center_z = self.top_center
        return (
            center_x,
            center_y,
            center_z,
            0,
            0,
            self.rotation_z_deg,
        )

    @property
    def suction_pose(self) -> tuple[float, float, float, int, int, int]:
        """兼容旧版 JSON 字段名；其值与上表面中心码垛位姿相同。"""
        return self.placement_pose

    @property
    def transition_pose(self) -> tuple[float, float, float, float, float, float]:
        """MoveL过渡位姿；旧结果未提供时退化为最终码放位姿。"""
        if self.transition_pose_value is not None:
            return self.transition_pose_value
        return tuple(float(value) for value in self.placement_pose)  # type: ignore[return-value]

    def to_dict(self, gripper: Optional[GripperSpec] = None) -> dict[str, Any]:
        data = {
            "sequence": self.sequence,
            "order_id": self.order_id,
            "box_index": self.box_index,
            "origin": [_number(value) for value in self.origin],
            "center": [_number(value) for value in self.center],
            "top_center": [_number(value) for value in self.top_center],
            "bottom_center": [_number(value) for value in self.bottom_center],
            "placement_pose": [_number(value) for value in self.placement_pose],
            "transition_pose": [_number(value) for value in self.transition_pose],
            "suction_pose": [_number(value) for value in self.suction_pose],
            "size": [_number(self.length), _number(self.width), _number(self.height)],
            "rotation_z_deg": self.rotation_z_deg,
            "support_ratio": round(self.support_ratio, 6),
            "load_path_support_ratio": round(
                self.load_path_support_ratio,
                6,
            ),
            "interlock_score": round(self.interlock_score, 6),
            "robot_access_risk": round(self.robot_access_risk, 6),
        }
        if gripper is not None:
            x, y, minimum_z, length, width = gripper.approach_envelope(self)
            data["gripper_approach_envelope"] = {
                "origin_xy": [_number(x), _number(y)],
                "size_xy": [_number(length), _number(width)],
                "minimum_tool_bottom_z": _number(minimum_z),
            }
        return data


@dataclass(frozen=True)
class DeliveryBatch:
    order_id: str
    quantity: int

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class PalletPlan:
    pallet_id: int
    placements: list[Placement] = field(default_factory=list)

    @property
    def used_height(self) -> float:
        return max((placement.top for placement in self.placements), default=0.0)

    @property
    def box_volume(self) -> float:
        return sum(placement.volume for placement in self.placements)

    def fixed_utilization(self, pallet: PalletSpec) -> float:
        return self.box_volume / pallet.volume if pallet.volume else 0.0

    def occupied_height_utilization(self, pallet: PalletSpec) -> float:
        occupied_volume = pallet.length * pallet.width * self.used_height
        return self.box_volume / occupied_volume if occupied_volume else 0.0

    def volume_center_xy(self, pallet: PalletSpec) -> tuple[float, float]:
        """Return the carton-volume-weighted horizontal centre in millimetres."""
        if not self.placements or not self.box_volume:
            return pallet.length / 2.0, pallet.width / 2.0
        return (
            sum(
                (item.x + item.length / 2.0) * item.volume
                for item in self.placements
            )
            / self.box_volume,
            sum(
                (item.y + item.width / 2.0) * item.volume
                for item in self.placements
            )
            / self.box_volume,
        )

    def horizontal_volume_balance(self, pallet: PalletSpec) -> float:
        """Normalized distance from carton-volume centre to pallet centre."""
        center_x, center_y = self.volume_center_xy(pallet)
        return math.hypot(
            (center_x - pallet.length / 2.0) / max(pallet.length / 2.0, 1e-9),
            (center_y - pallet.width / 2.0) / max(pallet.width / 2.0, 1e-9),
        )

    @property
    def average_support_ratio(self) -> float:
        if not self.placements:
            return 0.0
        return sum(placement.support_ratio for placement in self.placements) / len(self.placements)

    @property
    def average_load_path_support_ratio(self) -> float:
        if not self.placements:
            return 0.0
        return sum(
            placement.load_path_support_ratio for placement in self.placements
        ) / len(self.placements)

    @property
    def maximum_backfill_depth(self) -> float:
        highest_base = 0.0
        maximum_descent = 0.0
        for placement in sorted(self.placements, key=lambda item: item.sequence):
            maximum_descent = max(maximum_descent, highest_base - placement.z)
            highest_base = max(highest_base, placement.z)
        return maximum_descent

    @property
    def average_interlock_score(self) -> float:
        upper = [placement.interlock_score for placement in self.placements if placement.z > 0]
        return sum(upper) / len(upper) if upper else 0.0

    @property
    def maximum_robot_access_risk(self) -> float:
        return max((item.robot_access_risk for item in self.placements), default=0.0)

    @property
    def average_robot_access_risk(self) -> float:
        if not self.placements:
            return 0.0
        return sum(item.robot_access_risk for item in self.placements) / len(
            self.placements
        )

    @property
    def delivery_batches(self) -> list[DeliveryBatch]:
        batches: list[DeliveryBatch] = []
        for placement in sorted(self.placements, key=lambda item: item.sequence):
            if batches and batches[-1].order_id == placement.order_id:
                previous = batches[-1]
                batches[-1] = DeliveryBatch(previous.order_id, previous.quantity + 1)
            else:
                batches.append(DeliveryBatch(placement.order_id, 1))
        return batches

    def to_dict(self, pallet: PalletSpec, gripper: Optional[GripperSpec] = None) -> dict[str, Any]:
        volume_center_x, volume_center_y = self.volume_center_xy(pallet)
        return {
            "pallet_id": self.pallet_id,
            "used_height": _number(self.used_height),
            "box_count": len(self.placements),
            "fixed_space_utilization": round(self.fixed_utilization(pallet), 6),
            "occupied_height_utilization": round(self.occupied_height_utilization(pallet), 6),
            "volume_center_xy": [
                _number(volume_center_x),
                _number(volume_center_y),
            ],
            "horizontal_volume_balance": round(
                self.horizontal_volume_balance(pallet), 6
            ),
            "average_support_ratio": round(self.average_support_ratio, 6),
            "average_load_path_support_ratio": round(
                self.average_load_path_support_ratio,
                6,
            ),
            "average_interlock_score": round(self.average_interlock_score, 6),
            "maximum_backfill_depth": _number(self.maximum_backfill_depth),
            "maximum_robot_access_risk": round(self.maximum_robot_access_risk, 6),
            "average_robot_access_risk": round(self.average_robot_access_risk, 6),
            "delivery_batches": [batch.to_dict() for batch in self.delivery_batches],
            "placements": [
                placement.to_dict(gripper)
                for placement in sorted(self.placements, key=lambda item: item.sequence)
            ],
        }


@dataclass
class PackingResult:
    pallet: PalletSpec
    orders: list[Order]
    pallets: list[PalletPlan]
    support_ratio_threshold: float = 0.9
    beam_width: int = 12
    box_gap: float = 10.0
    placement_mode: str = CONTIGUOUS_MODE
    gripper: GripperSpec = field(default_factory=GripperSpec)
    worker_count: int = 1
    runtime_seconds: float = 0.0
    full_layer_coverage_threshold: float = 0.9
    transition_height_factor: float = 1.2
    transition_horizontal_factor: float = 0.8
    vertical_approach_clearance: float = 30.0
    squeeze_risk_clearance: float = 30.0
    time_limit_seconds: Optional[float] = None
    max_search_nodes: Optional[int] = None
    search_nodes: int = 0
    termination_reason: str = "completed"
    sku_layer_analysis: list[dict[str, Any]] = field(default_factory=list)
    fulfillment_breakdown: Optional[dict[str, Any]] = None
    compaction_mode: str = "adaptive"
    planning_diagnostics: Optional[dict[str, Any]] = None
    search_strategy: str = "hybrid"
    strict_construction_height: bool = True
    construction_height_rule: str = "top_ge_max_bottom_v2"
    quality_metadata: Optional[dict[str, Any]] = None

    def __post_init__(self) -> None:
        if not isinstance(self.strict_construction_height, bool):
            raise ValueError("严格施工高度模式必须是布尔值。")
        if self.box_gap < 0:
            raise ValueError("箱间间隙不能小于 0。")
        self.placement_mode = normalize_placement_mode(self.placement_mode)
        if self.placement_mode not in PLACEMENT_MODES:
            raise ValueError(f"未知摆放模式：{self.placement_mode}")
        if not 1 <= self.worker_count <= 4:
            raise ValueError("并行进程数必须在1到4之间。")
        if not 0.0 < self.support_ratio_threshold <= 1.0:
            raise ValueError("最小支撑率必须在 (0, 1] 范围内。")
        if not 0.0 < self.full_layer_coverage_threshold <= 1.0:
            raise ValueError("整层占用率阈值必须在 (0, 1] 范围内。")
        if self.transition_height_factor <= 0.0:
            raise ValueError("过渡点高度系数必须大于 0。")
        if self.transition_horizontal_factor < 0.0:
            raise ValueError("过渡点水平偏移系数不能小于 0。")
        if self.vertical_approach_clearance < 0.0:
            raise ValueError("垂直落箱安全余量不能小于 0。")
        if self.squeeze_risk_clearance < 0.0:
            raise ValueError("侧向挤压风险间距不能小于 0。")
        if self.time_limit_seconds is not None and self.time_limit_seconds <= 0.0:
            raise ValueError("计算时间上限必须大于 0。")
        if self.max_search_nodes is not None and self.max_search_nodes <= 0:
            raise ValueError("搜索节点上限必须是正整数。")
        if self.search_nodes < 0:
            raise ValueError("已搜索节点数不能小于 0。")
        if self.termination_reason not in {"completed", "time_limit", "node_limit"}:
            raise ValueError(f"未知规划终止原因：{self.termination_reason}")
        if self.compaction_mode not in {"adaptive", "deep", "off"}:
            raise ValueError("紧凑化模式必须是adaptive、deep或off。")
        if self.search_strategy not in {"hybrid", "legacy"}:
            raise ValueError("搜索策略必须是hybrid或legacy。")

    @property
    def pallet_count(self) -> int:
        return len(self.pallets)

    @property
    def box_count(self) -> int:
        return sum(len(plan.placements) for plan in self.pallets)

    @property
    def total_box_volume(self) -> float:
        return sum(order.total_volume for order in self.orders)

    @property
    def overall_utilization(self) -> float:
        capacity = self.pallet_count * self.pallet.volume
        return self.total_box_volume / capacity if capacity else 0.0

    @property
    def delivery_batches(self) -> list[DeliveryBatch]:
        batches: list[DeliveryBatch] = []
        for plan in sorted(self.pallets, key=lambda item: item.pallet_id):
            for placement in sorted(plan.placements, key=lambda item: item.sequence):
                if batches and batches[-1].order_id == placement.order_id:
                    previous = batches[-1]
                    batches[-1] = DeliveryBatch(previous.order_id, previous.quantity + 1)
                else:
                    batches.append(DeliveryBatch(placement.order_id, 1))
        return batches

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": "1.0",
            "coordinate_system": {
                "origin": "托盘左前上表面",
                "axes": {"x": "沿托盘长度", "y": "沿托盘宽度", "z": "竖直向上"},
                "unit": self.pallet.unit,
                "execution_pose": {
                    "fields": ["transition_pose", "placement_pose"],
                    "compatibility_alias": "suction_pose",
                    "order": ["x", "y", "z", "Rx", "Ry", "Rz"],
                    "position": "纸箱上表面中心点",
                    "angles": "度",
                    "euler_type": "XYZ内旋",
                },
            },
            "pallet": self.pallet.to_dict(),
            "orders": [order.to_dict() for order in self.orders],
            "settings": {
                "support_ratio_threshold": self.support_ratio_threshold,
                "beam_width": self.beam_width,
                "box_gap": _number(self.box_gap),
                "placement_mode": self.placement_mode,
                "gripper": self.gripper.to_dict(),
                "worker_count": self.worker_count,
                "allowed_rotations_z_deg": [0, 90],
                "full_layer_coverage_threshold": self.full_layer_coverage_threshold,
                "transition_height_factor": self.transition_height_factor,
                "transition_horizontal_factor": self.transition_horizontal_factor,
                "vertical_approach_clearance": _number(self.vertical_approach_clearance),
                "squeeze_risk_clearance": _number(self.squeeze_risk_clearance),
                "time_limit_seconds": self.time_limit_seconds,
                "max_search_nodes": self.max_search_nodes,
                "compaction_mode": self.compaction_mode,
                "search_strategy": self.search_strategy,
                "strict_construction_height": self.strict_construction_height,
                "construction_height_rule": self.construction_height_rule,
            },
            "termination": {
                "reason": self.termination_reason,
                "budget_limited": self.termination_reason != "completed",
                "search_nodes": self.search_nodes,
            },
            "sku_layer_analysis": list(self.sku_layer_analysis),
            "fulfillment": self.fulfillment_breakdown,
            "metrics": {
                "pallet_count": self.pallet_count,
                "box_count": self.box_count,
                "overall_space_utilization": round(self.overall_utilization, 6),
                "runtime_seconds": round(self.runtime_seconds, 6),
            },
            "diagnostics": self.planning_diagnostics,
            "quality": self.quality_metadata,
            "delivery_batches": [batch.to_dict() for batch in self.delivery_batches],
            "pallets": [plan.to_dict(self.pallet, self.gripper) for plan in self.pallets],
        }


def generate_orders(
    seed: int,
    order_count: int,
    ranges: Optional[Mapping[str, tuple[int, int]]] = None,
) -> list[Order]:
    if order_count <= 0:
        raise ValueError("纸箱规格数必须大于 0。")
    active_ranges = dict(DEFAULT_ORDER_RANGES)
    if ranges:
        active_ranges.update(ranges)
    for key in DEFAULT_ORDER_RANGES:
        if key not in active_ranges:
            raise ValueError(f"随机范围缺少字段：{key}")
        low, high = active_ranges[key]
        if low <= 0 or high < low:
            raise ValueError(f"随机范围 {key} 无效：{(low, high)}")

    rng = random.Random(seed)

    def multiple_of_ten(key: str) -> int:
        low, high = active_ranges[key]
        low_step = (low + 9) // 10
        high_step = high // 10
        if low_step > high_step:
            raise ValueError(f"随机范围 {key} 中没有可用的 10 mm 整数尺寸。")
        return rng.randint(low_step, high_step) * 10

    quantity_low, quantity_high = active_ranges["quantity"]
    return [
        Order(
            order_id=f"O{index:03d}",
            length=multiple_of_ten("length"),
            width=multiple_of_ten("width"),
            height=multiple_of_ten("height"),
            quantity=rng.randint(quantity_low, quantity_high),
        )
        for index in range(1, order_count + 1)
    ]


generate_box_specs = generate_orders


def load_problem(
    path: Union[str, Path],
    include_settings: bool = False,
) -> Union[tuple[PalletSpec, list[Order]], tuple[PalletSpec, list[Order], dict[str, Any]]]:
    source = Path(path)
    data = json.loads(source.read_text(encoding="utf-8"))
    pallet_data = data.get("pallet")
    order_data = data.get("orders")
    if not isinstance(pallet_data, dict) or not isinstance(order_data, list):
        raise ValueError("JSON 必须包含 pallet 对象和 orders 数组。")
    pallet = PalletSpec(
        length=float(pallet_data["length"]),
        width=float(pallet_data["width"]),
        max_height=float(pallet_data["max_height"]),
        unit=str(pallet_data.get("unit", "mm")),
    )
    settings_data = data.get("settings", {})
    if not isinstance(settings_data, dict):
        raise ValueError("settings 必须是对象。")
    orders = [
        Order(
            order_id=str(item["order_id"]),
            length=float(item["length"]),
            width=float(item["width"]),
            height=float(item["height"]),
            quantity=_positive_int(
                item["quantity"], f"纸箱规格 {item.get('order_id', '')} 数量"
            ),
        )
        for item in order_data
    ]
    _validate_unique_order_ids(orders)
    box_gap = float(settings_data.get("box_gap", 10.0))
    placement_mode = normalize_placement_mode(
        str(settings_data.get("placement_mode", CONTIGUOUS_MODE))
    )
    gripper_data = settings_data.get("gripper", {})
    if not isinstance(gripper_data, dict):
        raise ValueError("settings.gripper 必须是对象。")
    gripper = GripperSpec(
        length=float(gripper_data.get("length", 500.0)),
        width=float(gripper_data.get("width", 400.0)),
        clearance=float(gripper_data.get("horizontal_clearance", 10.0)),
        contact_height=float(gripper_data.get("suction_cup_extension", 50.0)),
        body_height=float(gripper_data.get("model_height", 60.0)),
        geometry_mode=gripper_data.get("geometry_mode", "fixed"),
    )
    worker_count = _positive_int(settings_data.get("worker_count", 1), "并行进程数")
    if worker_count > 4:
        raise ValueError("并行进程数必须在1到4之间。")
    if box_gap < 0:
        raise ValueError("箱间间隙不能小于 0。")
    if placement_mode not in PLACEMENT_MODES:
        raise ValueError(f"未知摆放模式：{placement_mode}")
    if include_settings:
        return pallet, orders, {
            "box_gap": box_gap,
            "placement_mode": placement_mode,
            "gripper": gripper,
            "worker_count": worker_count,
        }
    return pallet, orders


def save_problem(
    path: Union[str, Path],
    pallet: PalletSpec,
    orders: Iterable[Order],
    box_gap: float = 10.0,
    placement_mode: str = CONTIGUOUS_MODE,
    gripper: Optional[GripperSpec] = None,
    worker_count: int = 1,
) -> None:
    order_list = list(orders)
    _validate_unique_order_ids(order_list)
    placement_mode = normalize_placement_mode(placement_mode)
    if box_gap < 0:
        raise ValueError("箱间间隙不能小于 0。")
    if placement_mode not in PLACEMENT_MODES:
        raise ValueError(f"未知摆放模式：{placement_mode}")
    active_gripper = gripper or GripperSpec()
    if not 1 <= worker_count <= 4:
        raise ValueError("并行进程数必须在1到4之间。")
    data = {
        "pallet": pallet.to_dict(),
        "orders": [order.to_dict() for order in order_list],
        "settings": {
            "box_gap": _number(box_gap),
            "placement_mode": placement_mode,
            "gripper": active_gripper.to_dict(),
            "worker_count": worker_count,
        },
    }
    Path(path).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def export_result(result: PackingResult, path: Union[str, Path]) -> None:
    Path(path).write_text(
        json.dumps(result.to_dict(), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def validate_orders(orders: Iterable[Order]) -> list[Order]:
    order_list = list(orders)
    if not order_list:
        raise ValueError("订单中至少需要一种纸箱规格。")
    _validate_unique_order_ids(order_list)
    return order_list


def _validate_unique_order_ids(orders: Iterable[Order]) -> None:
    seen: set[str] = set()
    duplicate: set[str] = set()
    for order in orders:
        if order.order_id in seen:
            duplicate.add(order.order_id)
        seen.add(order.order_id)
    if duplicate:
        raise ValueError(f"纸箱规格不能重复：{', '.join(sorted(duplicate))}")


def _positive_int(value: Any, label: str) -> int:
    if isinstance(value, bool):
        raise ValueError(f"{label}必须是正整数。")
    number = int(value)
    if float(value) != number or number <= 0:
        raise ValueError(f"{label}必须是正整数。")
    return number


def _number(value: float) -> Union[int, float]:
    rounded = round(float(value), 6)
    return int(rounded) if rounded.is_integer() else rounded
