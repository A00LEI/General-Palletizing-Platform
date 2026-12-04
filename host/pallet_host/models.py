from __future__ import annotations  # 延迟解析类型注解，兼容Python 3.9中的前向类型引用。

from dataclasses import asdict, dataclass, field  # 从dataclasses导入当前模块需要的类型、函数或类。
from enum import Enum  # 从enum导入当前模块需要的类型、函数或类。
import math
from pathlib import Path  # 从pathlib导入当前模块需要的类型、函数或类。
from typing import Any, Dict, List, Optional, Sequence, Tuple  # 从typing导入当前模块需要的类型、函数或类。


Pose6 = Tuple[float, float, float, float, float, float]  # 把`Tuple[float, float, float, float, float, float]`的结果写入代码中名为Pose6的数据（`Pose6`），供完成当前函数的既定步骤后续使用。


class StationState(str, Enum):  # 定义StationState类，集中封装这一组相关状态和行为。
    WAIT_GRIPPER = "WAIT_GRIPPER"
    WAIT_PLC_ARM = "WAIT_PLC_ARM"
    WAIT_SCAN = "WAIT_SCAN"
    WAIT_SCAN_RELEASE = "WAIT_SCAN_RELEASE"
    WAIT_PLC_FINISH = "WAIT_PLC_FINISH"
    IDLE = "IDLE"  # 把`"IDLE"`的结果写入代码中名为IDLE的数据（`IDLE`），供完成当前函数的既定步骤后续使用。
    WAIT_PLAN = "WAIT_PLAN"  # 当前订单仍在规划，但暂时没有已经封存、可执行的成品垛。
    WAIT_RESOURCES = "WAIT_RESOURCES"  # 把`"WAIT_RESOURCES"`的结果写入代码中名为WAIT_RESOURCES的数据（`WAIT_RESOURCES`），供完成当前函数的既定步骤后续使用。
    READY = "READY"  # 把`"READY"`的结果写入代码中名为READY的数据（`READY`），供完成当前函数的既定步骤后续使用。
    WAIT_VISION = "WAIT_VISION"  # 把`"WAIT_VISION"`的结果写入代码中名为WAIT_VISION的数据（`WAIT_VISION`），供完成当前函数的既定步骤后续使用。
    WAIT_PICKED = "WAIT_PICKED"  # 把`"WAIT_PICKED"`的结果写入代码中名为WAIT_PICKED的数据（`WAIT_PICKED`），供完成当前函数的既定步骤后续使用。
    WAIT_PLACED = "WAIT_PLACED"  # 把`"WAIT_PLACED"`的结果写入代码中名为WAIT_PLACED的数据（`WAIT_PLACED`），供完成当前函数的既定步骤后续使用。
    CLEARING = "CLEARING"  # 把`"CLEARING"`的结果写入代码中名为CLEARING的数据（`CLEARING`），供完成当前函数的既定步骤后续使用。
    ALARM = "ALARM"  # 把`"ALARM"`的结果写入代码中名为ALARM的数据（`ALARM`），供完成当前函数的既定步骤后续使用。
    RECOVERY_REQUIRED = "RECOVERY_REQUIRED"  # 把`"RECOVERY_REQUIRED"`的结果写入代码中名为RECOVERY_REQUIRED的数据（`RECOVERY_REQUIRED`），供完成当前函数的既定步骤后续使用。


@dataclass(frozen=True)  # 使用数据类自动生成初始化和比较等基础方法。
class BoxSpec:  # 定义BoxSpec类，集中封装这一组相关状态和行为。
    code: str  # 执行`code: str`，完成完成当前函数的既定步骤中的这一项明确操作。
    length: float  # 执行`length: float`，完成完成当前函数的既定步骤中的这一项明确操作。
    width: float  # 执行`width: float`，完成完成当前函数的既定步骤中的这一项明确操作。
    height: float  # 执行`height: float`，完成完成当前函数的既定步骤中的这一项明确操作。
    quantity: int  # 执行`quantity: int`，完成完成当前函数的既定步骤中的这一项明确操作。
    weight_kg: float = 0.0

    def __post_init__(self) -> None:
        if (isinstance(self.weight_kg, bool) or not isinstance(self.weight_kg, (int, float))
                or not math.isfinite(self.weight_kg) or self.weight_kg < 0):
            raise ValueError('SKU {}单箱重量必须是有限非负数（kg）；0表示未知。'.format(self.code))
        object.__setattr__(self, 'weight_kg', float(self.weight_kg) if self.weight_kg else 0.0)

    def to_dict(self) -> Dict[str, Any]:  # 定义to_dict，负责把数据对象转换为可持久化字典。
        return asdict(self)  # 将`asdict(self)`作为把数据对象转换为可持久化字典的最终结果返回给调用方。

    @classmethod  # 把下方方法声明为类级反序列化构造入口。
    def from_dict(cls, payload: Dict[str, Any]) -> "BoxSpec":  # 定义from_dict，负责从状态快照字典恢复数据对象。
        return cls(  # 将`cls(`作为从状态快照字典恢复数据对象的最终结果返回给调用方。
            code=str(payload["code"]),  # 把`str(payload["code"]),`的结果写入代码中名为code的数据（`code`），供从状态快照字典恢复数据对象后续使用。
            length=float(payload["length"]),  # 把`float(payload["length"]),`的结果写入代码中名为length的数据（`length`），供从状态快照字典恢复数据对象后续使用。
            width=float(payload["width"]),  # 把`float(payload["width"]),`的结果写入代码中名为width的数据（`width`），供从状态快照字典恢复数据对象后续使用。
            height=float(payload["height"]),  # 把`float(payload["height"]),`的结果写入代码中名为height的数据（`height`），供从状态快照字典恢复数据对象后续使用。
            quantity=int(payload["quantity"]),  # 把`int(payload["quantity"]),`的结果写入代码中名为quantity的数据（`quantity`），供从状态快照字典恢复数据对象后续使用。
            weight_kg=payload.get('weight_kg', 0.0),
        )  # 结束当前多行参数、集合或表达式。


@dataclass(frozen=True)  # 使用数据类自动生成初始化和比较等基础方法。
class Placement:  # 定义Placement类，集中封装这一组相关状态和行为。
    pallet_no: int  # 执行`pallet_no: int`，完成完成当前函数的既定步骤中的这一项明确操作。
    sequence: int  # 执行`sequence: int`，完成完成当前函数的既定步骤中的这一项明确操作。
    spec_code: str  # 执行`spec_code: str`，完成完成当前函数的既定步骤中的这一项明确操作。
    pose: Pose6  # 执行`pose: Pose6`，完成完成当前函数的既定步骤中的这一项明确操作。
    placement_id: str  # 执行`placement_id: str`，完成完成当前函数的既定步骤中的这一项明确操作。
    transition_pose: Optional[Pose6] = None  # MoveL过渡位姿；旧结果缺失时仅用于导入兼容。

    @property
    def effective_transition_pose(self) -> Pose6:
        return self.transition_pose if self.transition_pose is not None else self.pose

    def to_dict(self) -> Dict[str, Any]:  # 定义to_dict，负责把数据对象转换为可持久化字典。
        return {  # 将`{`作为把数据对象转换为可持久化字典的最终结果返回给调用方。
            "pallet_no": self.pallet_no,  # 声明pallet_no字段的配置值或持久化状态。
            "sequence": self.sequence,  # 声明sequence字段的配置值或持久化状态。
            "spec_code": self.spec_code,  # 声明spec_code字段的配置值或持久化状态。
            "pose": list(self.pose),  # 声明pose字段的配置值或持久化状态。
            "placement_pose": list(self.pose),
            "transition_pose": list(self.effective_transition_pose),
            "placement_id": self.placement_id,  # 声明placement_id字段的配置值或持久化状态。
        }  # 结束当前多行参数、集合或表达式。

    @classmethod  # 把下方方法声明为类级反序列化构造入口。
    def from_dict(cls, payload: Dict[str, Any]) -> "Placement":  # 定义from_dict，负责从状态快照字典恢复数据对象。
        pose_raw = payload["placement_pose"] if "placement_pose" in payload else payload["pose"]
        pose = tuple(float(value) for value in pose_raw)  # 六维机器人姿态顺序为 x、y、z、Rx、Ry、Rz（XYZ 内旋）。
        if len(pose) != 6:  # 检查条件`len(pose) != 6`；成立时进入该保护或业务分支。
            raise ValueError("码放坐标必须包含6个数值。")  # 检测到非法输入或状态时抛出异常，禁止错误流程继续。
        transition_raw = payload.get("transition_pose")
        transition_pose = (
            tuple(float(value) for value in transition_raw)
            if transition_raw is not None
            else None
        )
        if transition_pose is not None and len(transition_pose) != 6:
            raise ValueError("过渡坐标必须包含6个数值。")
        return cls(  # 将`cls(`作为从状态快照字典恢复数据对象的最终结果返回给调用方。
            pallet_no=int(payload["pallet_no"]),  # 把`int(payload["pallet_no"]),`的结果写入成品托盘在本订单中的连续编号（`pallet_no`），供从状态快照字典恢复数据对象后续使用。
            sequence=int(payload["sequence"]),  # 把`int(payload["sequence"]),`的结果写入纸箱在当前成品托盘内的码放序号（`sequence`），供从状态快照字典恢复数据对象后续使用。
            spec_code=str(payload["spec_code"]),  # 把`str(payload["spec_code"]),`的结果写入纸箱规格名称/编码（`spec_code`），供从状态快照字典恢复数据对象后续使用。
            pose=pose,  # type: ignore[arg-type]；六维机器人姿态顺序为 x、y、z、Rx、Ry、Rz（XYZ 内旋）。
            placement_id=str(payload["placement_id"]),  # 把`str(payload["placement_id"]),`的结果写入单箱唯一编号，用于机器人消息幂等校验（`placement_id`），供从状态快照字典恢复数据对象后续使用。
            transition_pose=transition_pose,  # type: ignore[arg-type]
        )  # 结束当前多行参数、集合或表达式。


@dataclass  # 使用数据类自动生成初始化和比较等基础方法。
class OrderPlan:  # 定义OrderPlan类，集中封装这一组相关状态和行为。
    task_id: str  # 执行`task_id: str`，完成完成当前函数的既定步骤中的这一项明确操作。
    order_path: str  # 执行`order_path: str`，完成完成当前函数的既定步骤中的这一项明确操作。
    result_path: str  # 执行`result_path: str`，完成完成当前函数的既定步骤中的这一项明确操作。
    order_sha256: str  # 执行`order_sha256: str`，完成完成当前函数的既定步骤中的这一项明确操作。
    result_sha256: str  # 执行`result_sha256: str`，完成完成当前函数的既定步骤中的这一项明确操作。
    specs: Dict[str, BoxSpec]  # 执行`specs: Dict[str, BoxSpec]`，完成完成当前函数的既定步骤中的这一项明确操作。
    placements: List[Placement]  # 执行`placements: List[Placement]`，完成完成当前函数的既定步骤中的这一项明确操作。
    delivery_sequence: List[str]  # 执行`delivery_sequence: List[str]`，完成完成当前函数的既定步骤中的这一项明确操作。
    total_pallets: int  # 执行`total_pallets: int`，完成完成当前函数的既定步骤中的这一项明确操作。
    execution_metadata: Dict[str, Any] = field(default_factory=dict)

    @property  # 把下方只读方法暴露为属性，便于界面和控制逻辑读取。
    def total_boxes(self) -> int:  # 定义total_boxes，负责返回订单规划包含的纸箱总数。
        return len(self.placements)  # 将`len(self.placements)`作为返回订单规划包含的纸箱总数的最终结果返回给调用方。

    def placement_at(self, index: int) -> Placement:  # 定义placement_at，负责按全局游标取得一条码放记录。
        return self.placements[index]  # 将`self.placements[index]`作为按全局游标取得一条码放记录的最终结果返回给调用方。

    def to_dict(self) -> Dict[str, Any]:  # 定义to_dict，负责把数据对象转换为可持久化字典。
        return {  # 将`{`作为把数据对象转换为可持久化字典的最终结果返回给调用方。
            "task_id": self.task_id,  # 声明task_id字段的配置值或持久化状态。
            "order_path": self.order_path,  # 声明order_path字段的配置值或持久化状态。
            "result_path": self.result_path,  # 声明result_path字段的配置值或持久化状态。
            "order_sha256": self.order_sha256,  # 声明order_sha256字段的配置值或持久化状态。
            "result_sha256": self.result_sha256,  # 声明result_sha256字段的配置值或持久化状态。
            "specs": {key: value.to_dict() for key, value in self.specs.items()},  # 声明specs字段的配置值或持久化状态。
            "placements": [placement.to_dict() for placement in self.placements],  # 声明placements字段的配置值或持久化状态。
            "delivery_sequence": list(self.delivery_sequence),  # 声明delivery_sequence字段的配置值或持久化状态。
            "total_pallets": self.total_pallets,  # 声明total_pallets字段的配置值或持久化状态。
            "execution_metadata": self.execution_metadata,
        }  # 结束当前多行参数、集合或表达式。

    @classmethod  # 把下方方法声明为类级反序列化构造入口。
    def from_dict(cls, payload: Dict[str, Any]) -> "OrderPlan":  # 定义from_dict，负责从状态快照字典恢复数据对象。
        return cls(  # 将`cls(`作为从状态快照字典恢复数据对象的最终结果返回给调用方。
            task_id=str(payload["task_id"]),  # 把`str(payload["task_id"]),`的结果写入一次订单任务的唯一编号（`task_id`），供从状态快照字典恢复数据对象后续使用。
            order_path=str(payload["order_path"]),  # 把`str(payload["order_path"]),`的结果写入原始订单Excel的绝对路径（`order_path`），供从状态快照字典恢复数据对象后续使用。
            result_path=str(payload["result_path"]),  # 把`str(payload["result_path"]),`的结果写入视觉生成的码垛结果Excel路径（`result_path`），供从状态快照字典恢复数据对象后续使用。
            order_sha256=str(payload["order_sha256"]),  # 把`str(payload["order_sha256"]),`的结果写入代码中名为order_sha256的数据（`order_sha256`），供从状态快照字典恢复数据对象后续使用。
            result_sha256=str(payload["result_sha256"]),  # 把`str(payload["result_sha256"]),`的结果写入代码中名为result_sha256的数据（`result_sha256`），供从状态快照字典恢复数据对象后续使用。
            specs={key: BoxSpec.from_dict(value) for key, value in payload["specs"].items()},  # 把`{key: BoxSpec.from_dict(value) for key, value in payload["specs"].items()},`的结果写入按规格编码索引的订单规格表（`specs`），供从状态快照字典恢复数据对象后续使用。
            placements=[Placement.from_dict(value) for value in payload["placements"]],  # 把`[Placement.from_dict(value) for value in payload["placements"]],`的结果写入按垛号和序号排列的逐箱码放记录（`placements`），供从状态快照字典恢复数据对象后续使用。
            delivery_sequence=[str(value) for value in payload["delivery_sequence"]],  # 把`[str(value) for value in payload["delivery_sequence"]],`的结果写入代码中名为delivery_sequence的数据（`delivery_sequence`），供从状态快照字典恢复数据对象后续使用。
            total_pallets=int(payload["total_pallets"]),  # 把`int(payload["total_pallets"]),`的结果写入代码中名为total_pallets的数据（`total_pallets`），供从状态快照字典恢复数据对象后续使用。
            execution_metadata=dict(payload.get("execution_metadata", {})),
        )  # 结束当前多行参数、集合或表达式。


class OrderRunStatus(str, Enum):
    """整单计划从接收到完成的持久化状态。"""

    ACCEPTED = "ACCEPTED"
    PLANNING = "PLANNING"
    EXECUTING = "EXECUTING"
    COMPLETED = "COMPLETED"
    ERROR = "ERROR"


class PalletChunkStatus(str, Enum):
    """一个已封存垛在上位机共享任务池中的状态。"""

    READY = "READY"
    ASSIGNED = "ASSIGNED"
    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"


@dataclass(frozen=True)
class FullPalletTask:
    """无需经过拆码垛站、直接由仓库发出的满垛任务。"""

    task_id: str
    run_id: str
    spec_code: str
    pallet_index: int
    quantity: int

    def __post_init__(self) -> None:
        if not self.task_id or not self.run_id or not self.spec_code:
            raise ValueError("满垛直发任务的task_id、run_id和spec_code不能为空。")
        if self.pallet_index < 1 or self.quantity < 1:
            raise ValueError("满垛序号和数量必须是正整数。")

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, payload: Dict[str, Any]) -> "FullPalletTask":
        return cls(
            task_id=str(payload["task_id"]),
            run_id=str(payload["run_id"]),
            spec_code=str(payload["spec_code"]),
            pallet_index=int(payload["pallet_index"]),
            quantity=int(payload["quantity"]),
        )


@dataclass(frozen=True)
class PalletChunk:
    """已经封存且坐标不可再修改的单垛规划。"""

    run_id: str
    pallet_no: int
    placements: Tuple[Placement, ...]
    result_path: str
    result_sha256: str
    revision: int
    chunk_id: str = ""
    predecessor_chunk_id: Optional[str] = None
    estimated_work: float = 0.0

    def __post_init__(self) -> None:
        if not self.run_id:
            raise ValueError("PalletChunk.run_id不能为空。")
        if self.pallet_no < 1 or self.revision < 1:
            raise ValueError("垛号和发布revision必须是正整数。")
        object.__setattr__(self, "placements", tuple(self.placements))
        if not self.chunk_id:
            object.__setattr__(self, "chunk_id", "{}:pallet:{}".format(self.run_id, self.pallet_no))
        if any(item.pallet_no != self.pallet_no for item in self.placements):
            raise ValueError("PalletChunk中所有纸箱必须属于同一个垛号。")
        if self.estimated_work <= 0:
            object.__setattr__(self, "estimated_work", float(len(self.placements)))

    @property
    def box_count(self) -> int:
        return len(self.placements)

    @property
    def spec_codes(self) -> Tuple[str, ...]:
        """按首次出现顺序返回本垛所需的规格。"""

        return tuple(dict.fromkeys(item.spec_code for item in self.placements))

    def to_dict(self) -> Dict[str, Any]:
        return {
            "run_id": self.run_id,
            "pallet_no": self.pallet_no,
            "placements": [item.to_dict() for item in self.placements],
            "result_path": self.result_path,
            "result_sha256": self.result_sha256,
            "revision": self.revision,
            "chunk_id": self.chunk_id,
            "predecessor_chunk_id": self.predecessor_chunk_id,
            "estimated_work": self.estimated_work,
        }

    @classmethod
    def from_dict(cls, payload: Dict[str, Any]) -> "PalletChunk":
        return cls(
            run_id=str(payload["run_id"]),
            pallet_no=int(payload["pallet_no"]),
            placements=tuple(Placement.from_dict(item) for item in payload.get("placements", [])),
            result_path=str(payload.get("result_path", "")),
            result_sha256=str(payload.get("result_sha256", "")),
            revision=int(payload["revision"]),
            chunk_id=str(payload.get("chunk_id", "")),
            predecessor_chunk_id=payload.get("predecessor_chunk_id"),
            estimated_work=float(payload.get("estimated_work", 0.0)),
        )


@dataclass
class OrderRun:
    """一个客户订单的整单规划与逐垛执行快照。"""

    run_id: str
    request_id: str
    order_path: str = ""
    status: OrderRunStatus = OrderRunStatus.ACCEPTED
    revision: int = 0
    acknowledged_revision: int = 0
    planning_done: bool = False
    chunks: List[PalletChunk] = field(default_factory=list)
    full_pallet_tasks: List[FullPalletTask] = field(default_factory=list)
    error: Optional[str] = None

    def publish_chunk(self, chunk: PalletChunk) -> None:
        if chunk.run_id != self.run_id:
            raise ValueError("不能把其他订单的垛加入当前OrderRun。")
        existing = next((item for item in self.chunks if item.chunk_id == chunk.chunk_id), None)
        if existing is not None:
            if existing != chunk:
                raise ValueError("已经发布的垛不可修改。")
            return
        if chunk.revision <= self.revision:
            raise ValueError("新垛的revision必须严格递增。")
        self.chunks.append(chunk)
        self.revision = chunk.revision
        if self.status in {OrderRunStatus.ACCEPTED, OrderRunStatus.PLANNING}:
            self.status = OrderRunStatus.EXECUTING

    def add_full_pallet_task(self, task: FullPalletTask) -> None:
        if task.run_id != self.run_id:
            raise ValueError("不能把其他订单的满垛任务加入当前OrderRun。")
        existing = next((item for item in self.full_pallet_tasks if item.task_id == task.task_id), None)
        if existing is not None:
            if existing != task:
                raise ValueError("满垛任务号重复且内容不一致。")
            return
        self.full_pallet_tasks.append(task)

    def acknowledge(self, revision: int) -> None:
        if revision < self.acknowledged_revision or revision > self.revision:
            raise ValueError("确认revision不在有效范围内。")
        self.acknowledged_revision = revision

    def to_dict(self) -> Dict[str, Any]:
        return {
            "run_id": self.run_id,
            "request_id": self.request_id,
            "order_path": self.order_path,
            "status": self.status.value,
            "revision": self.revision,
            "acknowledged_revision": self.acknowledged_revision,
            "planning_done": self.planning_done,
            "chunks": [item.to_dict() for item in self.chunks],
            "full_pallet_tasks": [item.to_dict() for item in self.full_pallet_tasks],
            "error": self.error,
        }

    @classmethod
    def from_dict(cls, payload: Dict[str, Any]) -> "OrderRun":
        return cls(
            run_id=str(payload["run_id"]),
            request_id=str(payload["request_id"]),
            order_path=str(payload.get("order_path", "")),
            status=OrderRunStatus(payload.get("status", OrderRunStatus.ACCEPTED.value)),
            revision=int(payload.get("revision", 0)),
            acknowledged_revision=int(payload.get("acknowledged_revision", 0)),
            planning_done=bool(payload.get("planning_done", False)),
            chunks=[PalletChunk.from_dict(item) for item in payload.get("chunks", [])],
            full_pallet_tasks=[
                FullPalletTask.from_dict(item) for item in payload.get("full_pallet_tasks", [])
            ],
            error=payload.get("error"),
        )


class MaterialLeaseState(str, Enum):
    """同一规格物料在两个工位间的全局互斥状态。"""

    REQUESTED = "REQUESTED"
    IN_TRANSIT = "IN_TRANSIT"
    READY = "READY"
    IN_USE = "IN_USE"
    TRANSFER_PENDING = "TRANSFER_PENDING"
    RELEASED = "RELEASED"


@dataclass
class MaterialLease:
    """物料占用权；报警、断线或超时都不会隐式释放它。"""

    spec_code: str
    station_id: int
    state: MaterialLeaseState = MaterialLeaseState.REQUESTED
    run_id: str = ""
    command_id: str = ""
    target_station_id: Optional[int] = None

    _TRANSITIONS = {
        MaterialLeaseState.REQUESTED: {
            MaterialLeaseState.IN_TRANSIT,
            MaterialLeaseState.READY,
        },
        MaterialLeaseState.IN_TRANSIT: {MaterialLeaseState.READY},
        MaterialLeaseState.READY: {
            MaterialLeaseState.IN_USE,
            MaterialLeaseState.TRANSFER_PENDING,
            MaterialLeaseState.RELEASED,
        },
        MaterialLeaseState.IN_USE: {
            MaterialLeaseState.READY,
            MaterialLeaseState.TRANSFER_PENDING,
        },
        MaterialLeaseState.TRANSFER_PENDING: set(),
        MaterialLeaseState.RELEASED: set(),
    }

    def __post_init__(self) -> None:
        if not self.spec_code:
            raise ValueError("物料规格不能为空。")
        if self.station_id not in (1, 2):
            raise ValueError("物料锁工位只能是1或2。")

    def transition(self, state: MaterialLeaseState) -> None:
        state = MaterialLeaseState(state)
        if state == self.state:
            return
        if state not in self._TRANSITIONS[self.state]:
            raise ValueError("非法物料锁状态迁移：{} -> {}。".format(self.state.value, state.value))
        self.state = state

    def request_transfer(self, target_station_id: int) -> None:
        if target_station_id not in (1, 2) or target_station_id == self.station_id:
            raise ValueError("转运目标必须是另一个有效工位。")
        self.transition(MaterialLeaseState.TRANSFER_PENDING)
        self.target_station_id = target_station_id

    def confirm_transfer(self) -> None:
        if self.state != MaterialLeaseState.TRANSFER_PENDING or self.target_station_id is None:
            raise ValueError("只有待转运物料锁可以确认转运。")
        self.station_id = self.target_station_id
        self.target_station_id = None
        self.state = MaterialLeaseState.READY

    def release(self, confirmed: bool = False) -> None:
        if not confirmed:
            raise ValueError("释放物料锁必须具有AGV回执或人工确认。")
        if self.state == MaterialLeaseState.TRANSFER_PENDING:
            raise ValueError("待转运物料必须先确认转运，不能直接释放。")
        if self.state == MaterialLeaseState.IN_USE:
            raise ValueError("使用中的物料不能释放。")
        self.state = MaterialLeaseState.RELEASED
        self.target_station_id = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "spec_code": self.spec_code,
            "station_id": self.station_id,
            "state": self.state.value,
            "run_id": self.run_id,
            "command_id": self.command_id,
            "target_station_id": self.target_station_id,
        }

    @classmethod
    def from_dict(cls, payload: Dict[str, Any]) -> "MaterialLease":
        return cls(
            spec_code=str(payload["spec_code"]),
            station_id=int(payload["station_id"]),
            state=MaterialLeaseState(payload.get("state", MaterialLeaseState.REQUESTED.value)),
            run_id=str(payload.get("run_id", "")),
            command_id=str(payload.get("command_id", "")),
            target_station_id=(
                None
                if payload.get("target_station_id") is None
                else int(payload["target_station_id"])
            ),
        )


@dataclass  # 使用数据类自动生成初始化和比较等基础方法。
class DetectionResult:  # 定义DetectionResult类，集中封装这一组相关状态和行为。
    target_index: int  # 执行`target_index: int`，完成完成当前函数的既定步骤中的这一项明确操作。
    pick_pose: Pose6  # 执行`pick_pose: Pose6`，完成完成当前函数的既定步骤中的这一项明确操作。
    measured_length: float  # 执行`measured_length: float`，完成完成当前函数的既定步骤中的这一项明确操作。
    measured_width: float  # 执行`measured_width: float`，完成完成当前函数的既定步骤中的这一项明确操作。

    def to_dict(self) -> Dict[str, Any]:  # 定义to_dict，负责把数据对象转换为可持久化字典。
        return {  # 将`{`作为把数据对象转换为可持久化字典的最终结果返回给调用方。
            "target_index": self.target_index,  # 声明target_index字段的配置值或持久化状态。
            "pick_pose": list(self.pick_pose),  # 声明pick_pose字段的配置值或持久化状态。
            "measured_length": self.measured_length,  # 声明measured_length字段的配置值或持久化状态。
            "measured_width": self.measured_width,  # 声明measured_width字段的配置值或持久化状态。
        }  # 结束当前多行参数、集合或表达式。

    @classmethod  # 把下方方法声明为类级反序列化构造入口。
    def from_dict(cls, payload: Dict[str, Any]) -> "DetectionResult":  # 定义from_dict，负责从状态快照字典恢复数据对象。
        pose = tuple(float(value) for value in payload["pick_pose"])  # 六维机器人姿态顺序为 x、y、z、Rx、Ry、Rz（XYZ 内旋）。
        if len(pose) != 6:  # 检查条件`len(pose) != 6`；成立时进入该保护或业务分支。
            raise ValueError("抓取坐标必须包含6个数值。")  # 检测到非法输入或状态时抛出异常，禁止错误流程继续。
        return cls(  # 将`cls(`作为从状态快照字典恢复数据对象的最终结果返回给调用方。
            target_index=int(payload["target_index"]),  # 把`int(payload["target_index"]),`的结果写入本次识别所对应的全局码放游标（`target_index`），供从状态快照字典恢复数据对象后续使用。
            pick_pose=pose,  # type: ignore[arg-type]；把`pose,`的结果写入代码中名为pick_pose的数据（`pick_pose`），供从状态快照字典恢复数据对象后续使用。
            measured_length=float(payload["measured_length"]),  # 把`float(payload["measured_length"]),`的结果写入代码中名为measured_length的数据（`measured_length`），供从状态快照字典恢复数据对象后续使用。
            measured_width=float(payload["measured_width"]),  # 把`float(payload["measured_width"]),`的结果写入代码中名为measured_width的数据（`measured_width`），供从状态快照字典恢复数据对象后续使用。
        )  # 结束当前多行参数、集合或表达式。


@dataclass  # 使用数据类自动生成初始化和比较等基础方法。
class TaskJob:  # 定义TaskJob类，集中封装这一组相关状态和行为。
    task_id: str  # 执行`task_id: str`，完成完成当前函数的既定步骤中的这一项明确操作。
    order_path: str  # 执行`order_path: str`，完成完成当前函数的既定步骤中的这一项明确操作。
    order_mtime_ns: int = 0  # 保存上位机发送new_order时订单文件的纳秒时间戳，用于避免同一文件被重复执行。
    status: str = "QUEUED"  # 把`"QUEUED"`的结果写入代码中名为status的数据（`status`），供完成当前函数的既定步骤后续使用。
    station_id: Optional[int] = None  # 把`None`的结果写入工位编号，1对应工位1，2对应工位2（`station_id`），供完成当前函数的既定步骤后续使用。
    result_path: Optional[str] = None  # 把`None`的结果写入视觉生成的码垛结果Excel路径（`result_path`），供完成当前函数的既定步骤后续使用。
    error: Optional[str] = None  # 把`None`的结果写入代码中名为error的数据（`error`），供完成当前函数的既定步骤后续使用。

    def to_dict(self) -> Dict[str, Any]:  # 定义to_dict，负责把数据对象转换为可持久化字典。
        return asdict(self)  # 将`asdict(self)`作为把数据对象转换为可持久化字典的最终结果返回给调用方。

    @classmethod  # 把下方方法声明为类级反序列化构造入口。
    def from_dict(cls, payload: Dict[str, Any]) -> "TaskJob":  # 定义from_dict，负责从状态快照字典恢复数据对象。
        return cls(  # 将`cls(`作为从状态快照字典恢复数据对象的最终结果返回给调用方。
            task_id=str(payload["task_id"]),  # 把`str(payload["task_id"]),`的结果写入一次订单任务的唯一编号（`task_id`），供从状态快照字典恢复数据对象后续使用。
            order_path=str(payload["order_path"]),  # 把`str(payload["order_path"]),`的结果写入原始订单Excel的绝对路径（`order_path`），供从状态快照字典恢复数据对象后续使用。
            order_mtime_ns=int(payload.get("order_mtime_ns", 0)),  # 兼容旧快照；旧版本没有该字段时以0表示时间戳未知。
            status=str(payload.get("status", "QUEUED")),  # 把`str(payload.get("status", "QUEUED")),`的结果写入代码中名为status的数据（`status`），供从状态快照字典恢复数据对象后续使用。
            station_id=(None if payload.get("station_id") is None else int(payload["station_id"])),  # 把`(None if payload.get("station_id") is None else int(payload["station_id"])),`的结果写入工位编号，1对应工位1，2对应工位2（`station_id`），供从状态快照字典恢复数据对象后续使用。
            result_path=payload.get("result_path"),  # 把`payload.get("result_path"),`的结果写入视觉生成的码垛结果Excel路径（`result_path`），供从状态快照字典恢复数据对象后续使用。
            error=payload.get("error"),  # 把`payload.get("error"),`的结果写入代码中名为error的数据（`error`），供从状态快照字典恢复数据对象后续使用。
        )  # 结束当前多行参数、集合或表达式。


@dataclass  # 使用数据类自动生成初始化和比较等基础方法。
class StationContext:  # 定义StationContext类，集中封装这一组相关状态和行为。
    station_id: int  # 执行`station_id: int`，完成完成当前函数的既定步骤中的这一项明确操作。
    state: StationState = StationState.IDLE  # 把`StationState.IDLE`的结果写入代码中名为state的数据（`state`），供完成当前函数的既定步骤后续使用。
    plan: Optional[OrderPlan] = None  # 把`None`的结果写入已校验并可执行的完整码垛规划（`plan`），供完成当前函数的既定步骤后续使用。
    cursor: int = 0  # 把`0`的结果写入代码中名为cursor的数据（`cursor`），供完成当前函数的既定步骤后续使用。
    spec_placed: Dict[str, int] = field(default_factory=dict)  # 把`field(default_factory=dict)`的结果写入代码中名为spec_placed的数据（`spec_placed`），供完成当前函数的既定步骤后续使用。
    pallet_placed: Dict[str, int] = field(default_factory=dict)  # 把`field(default_factory=dict)`的结果写入代码中名为pallet_placed的数据（`pallet_placed`），供完成当前函数的既定步骤后续使用。
    committed_ids: List[str] = field(default_factory=list)  # 把`field(default_factory=list)`的结果写入代码中名为committed_ids的数据（`committed_ids`），供完成当前函数的既定步骤后续使用。
    source_spec: Optional[str] = None  # 把`None`的结果写入代码中名为source_spec的数据（`source_spec`），供完成当前函数的既定步骤后续使用。
    requested_source_spec: Optional[str] = None  # 把`None`的结果写入代码中名为requested_source_spec的数据（`requested_source_spec`），供完成当前函数的既定步骤后续使用。
    source_ready: bool = False  # 把`False`的结果写入代码中名为source_ready的数据（`source_ready`），供完成当前函数的既定步骤后续使用。
    source_clear_pending: bool = False  # 把`False`的结果写入代码中名为source_clear_pending的数据（`source_clear_pending`），供完成当前函数的既定步骤后续使用。
    output_pallet: Optional[int] = None  # 把`None`的结果写入代码中名为output_pallet的数据（`output_pallet`），供完成当前函数的既定步骤后续使用。
    requested_output_pallet: Optional[int] = None  # 把`None`的结果写入代码中名为requested_output_pallet的数据（`requested_output_pallet`），供完成当前函数的既定步骤后续使用。
    output_ready: bool = False  # 把`False`的结果写入代码中名为output_ready的数据（`output_ready`），供完成当前函数的既定步骤后续使用。
    output_clear_pending: bool = False  # 把`False`的结果写入代码中名为output_clear_pending的数据（`output_clear_pending`），供完成当前函数的既定步骤后续使用。
    ready_since: Optional[float] = None  # 把`None`的结果写入代码中名为ready_since的数据（`ready_since`），供完成当前函数的既定步骤后续使用。
    vision_failures: int = 0  # 把`0`的结果写入代码中名为vision_failures的数据（`vision_failures`），供完成当前函数的既定步骤后续使用。
    pending_pick: Optional[DetectionResult] = None  # 把`None`的结果写入代码中名为pending_pick的数据（`pending_pick`），供完成当前函数的既定步骤后续使用。
    inflight_index: Optional[int] = None  # 把`None`的结果写入代码中名为inflight_index的数据（`inflight_index`），供完成当前函数的既定步骤后续使用。
    prefetch: Optional[DetectionResult] = None  # 把`None`的结果写入当前箱码放期间提前取得的下一箱识别结果或预拍标志（`prefetch`），供完成当前函数的既定步骤后续使用。
    pending_alarm: Optional[Dict[str, Any]] = None  # 把`None`的结果写入代码中名为pending_alarm的数据（`pending_alarm`），供完成当前函数的既定步骤后续使用。
    pending_source_empty: bool = False  # 把`False`的结果写入代码中名为pending_source_empty的数据（`pending_source_empty`），供完成当前函数的既定步骤后续使用。
    alarm: Optional[Dict[str, Any]] = None  # 把`None`的结果写入当前工位需要显示和人工处理的报警详情（`alarm`），供完成当前函数的既定步骤后续使用。
    order_run_id: Optional[str] = None  # 当前工位所属的整单任务号。
    current_chunk_id: Optional[str] = None  # 从完整结果队列分配给工位的垛编号。
    completed_chunk_ids: List[str] = field(default_factory=list)  # 工位已经完成的垛编号。

    @property  # 把下方只读方法暴露为属性，便于界面和控制逻辑读取。
    def total_placed(self) -> int:  # 定义total_placed，负责汇总当前工位已经确认码放的纸箱数。
        return len(self.committed_ids)  # 将`len(self.committed_ids)`作为汇总当前工位已经确认码放的纸箱数的最终结果返回给调用方。

    @property  # 把下方只读方法暴露为属性，便于界面和控制逻辑读取。
    def task_id(self) -> Optional[str]:  # 定义task_id，负责读取当前工位绑定的任务编号。
        return self.plan.task_id if self.plan else None  # 将`self.plan.task_id if self.plan else None`作为读取当前工位绑定的任务编号的最终结果返回给调用方。

    @property  # 把下方只读方法暴露为属性，便于界面和控制逻辑读取。
    def current_placement(self) -> Optional[Placement]:  # 定义current_placement，负责按当前游标读取下一只待码放纸箱。
        if self.plan is None or self.cursor >= len(self.plan.placements):  # 检查条件`self.plan is None or self.cursor >= len(self.plan.placements)`；成立时进入该保护或业务分支。
            return None  # 将`None`作为按当前游标读取下一只待码放纸箱的最终结果返回给调用方。
        return self.plan.placements[self.cursor]  # 将`self.plan.placements[self.cursor]`作为按当前游标读取下一只待码放纸箱的最终结果返回给调用方。

    def resources_ready(self) -> bool:  # 定义resources_ready，负责判断拆垛和码垛资源是否同时匹配游标。
        placement = self.current_placement  # 把`self.current_placement`的结果写入当前或指定游标对应的单箱码放记录（`placement`），供判断拆垛和码垛资源是否同时匹配游标后续使用。
        if placement is None:  # 检查条件`placement is None`；成立时进入该保护或业务分支。
            return False  # 返回False，明确告诉调用方当前校验或就绪条件尚未满足。
        return (  # 将`(`作为判断拆垛和码垛资源是否同时匹配游标的最终结果返回给调用方。
            self.source_ready  # 执行`self.source_ready`，完成判断拆垛和码垛资源是否同时匹配游标中的这一项明确操作。
            and self.source_spec == placement.spec_code  # 整体条件还要求`self.source_spec == placement.spec_code`同时成立。
            and self.output_ready  # 整体条件还要求`self.output_ready`同时成立。
            and self.output_pallet == placement.pallet_no  # 整体条件还要求`self.output_pallet == placement.pallet_no`同时成立。
            and not self.source_clear_pending  # 整体条件还要求`not self.source_clear_pending`同时成立。
            and not self.output_clear_pending  # 整体条件还要求`not self.output_clear_pending`同时成立。
        )  # 结束当前多行参数、集合或表达式。

    def to_dict(self) -> Dict[str, Any]:  # 定义to_dict，负责把数据对象转换为可持久化字典。
        return {  # 将`{`作为把数据对象转换为可持久化字典的最终结果返回给调用方。
            "station_id": self.station_id,  # 声明station_id字段的配置值或持久化状态。
            "state": self.state.value,  # 声明state字段的配置值或持久化状态。
            "plan": None if self.plan is None else self.plan.to_dict(),  # 声明plan字段的配置值或持久化状态。
            "cursor": self.cursor,  # 声明cursor字段的配置值或持久化状态。
            "spec_placed": dict(self.spec_placed),  # 声明spec_placed字段的配置值或持久化状态。
            "pallet_placed": dict(self.pallet_placed),  # 声明pallet_placed字段的配置值或持久化状态。
            "committed_ids": list(self.committed_ids),  # 声明committed_ids字段的配置值或持久化状态。
            "source_spec": self.source_spec,  # 声明source_spec字段的配置值或持久化状态。
            "requested_source_spec": self.requested_source_spec,  # 声明requested_source_spec字段的配置值或持久化状态。
            "source_ready": self.source_ready,  # 声明source_ready字段的配置值或持久化状态。
            "source_clear_pending": self.source_clear_pending,  # 声明source_clear_pending字段的配置值或持久化状态。
            "output_pallet": self.output_pallet,  # 声明output_pallet字段的配置值或持久化状态。
            "requested_output_pallet": self.requested_output_pallet,  # 声明requested_output_pallet字段的配置值或持久化状态。
            "output_ready": self.output_ready,  # 声明output_ready字段的配置值或持久化状态。
            "output_clear_pending": self.output_clear_pending,  # 声明output_clear_pending字段的配置值或持久化状态。
            "ready_since": self.ready_since,  # 声明ready_since字段的配置值或持久化状态。
            "vision_failures": self.vision_failures,  # 声明vision_failures字段的配置值或持久化状态。
            "pending_pick": None if self.pending_pick is None else self.pending_pick.to_dict(),  # 声明pending_pick字段的配置值或持久化状态。
            "inflight_index": self.inflight_index,  # 声明inflight_index字段的配置值或持久化状态。
            "prefetch": None if self.prefetch is None else self.prefetch.to_dict(),  # 声明prefetch字段的配置值或持久化状态。
            "pending_alarm": self.pending_alarm,  # 声明pending_alarm字段的配置值或持久化状态。
            "pending_source_empty": self.pending_source_empty,  # 声明pending_source_empty字段的配置值或持久化状态。
            "alarm": self.alarm,  # 声明alarm字段的配置值或持久化状态。
            "order_run_id": self.order_run_id,
            "current_chunk_id": self.current_chunk_id,
            "completed_chunk_ids": list(self.completed_chunk_ids),
        }  # 结束当前多行参数、集合或表达式。

    @classmethod  # 把下方方法声明为类级反序列化构造入口。
    def from_dict(cls, payload: Dict[str, Any]) -> "StationContext":  # 定义from_dict，负责从状态快照字典恢复数据对象。
        plan_payload = payload.get("plan")  # 把`payload.get("plan")`的结果写入代码中名为plan_payload的数据（`plan_payload`），供从状态快照字典恢复数据对象后续使用。
        pending_pick = payload.get("pending_pick")  # 把`payload.get("pending_pick")`的结果写入代码中名为pending_pick的数据（`pending_pick`），供从状态快照字典恢复数据对象后续使用。
        prefetch = payload.get("prefetch")  # 把`payload.get("prefetch")`的结果写入当前箱码放期间提前取得的下一箱识别结果或预拍标志（`prefetch`），供从状态快照字典恢复数据对象后续使用。
        return cls(  # 将`cls(`作为从状态快照字典恢复数据对象的最终结果返回给调用方。
            station_id=int(payload["station_id"]),  # 把`int(payload["station_id"]),`的结果写入工位编号，1对应工位1，2对应工位2（`station_id`），供从状态快照字典恢复数据对象后续使用。
            state=StationState(payload.get("state", StationState.IDLE.value)),  # 把`StationState(payload.get("state", StationState.IDLE.value)),`的结果写入代码中名为state的数据（`state`），供从状态快照字典恢复数据对象后续使用。
            plan=None if plan_payload is None else OrderPlan.from_dict(plan_payload),  # 把`None if plan_payload is None else OrderPlan.from_dict(plan_payload),`的结果写入已校验并可执行的完整码垛规划（`plan`），供从状态快照字典恢复数据对象后续使用。
            cursor=int(payload.get("cursor", 0)),  # 把`int(payload.get("cursor", 0)),`的结果写入代码中名为cursor的数据（`cursor`），供从状态快照字典恢复数据对象后续使用。
            spec_placed={str(k): int(v) for k, v in payload.get("spec_placed", {}).items()},  # 把`{str(k): int(v) for k, v in payload.get("spec_placed", {}).items()},`的结果写入代码中名为spec_placed的数据（`spec_placed`），供从状态快照字典恢复数据对象后续使用。
            pallet_placed={str(k): int(v) for k, v in payload.get("pallet_placed", {}).items()},  # 把`{str(k): int(v) for k, v in payload.get("pallet_placed", {}).items()},`的结果写入代码中名为pallet_placed的数据（`pallet_placed`），供从状态快照字典恢复数据对象后续使用。
            committed_ids=[str(value) for value in payload.get("committed_ids", [])],  # 把`[str(value) for value in payload.get("committed_ids", [])],`的结果写入代码中名为committed_ids的数据（`committed_ids`），供从状态快照字典恢复数据对象后续使用。
            source_spec=payload.get("source_spec"),  # 把`payload.get("source_spec"),`的结果写入代码中名为source_spec的数据（`source_spec`），供从状态快照字典恢复数据对象后续使用。
            requested_source_spec=payload.get("requested_source_spec"),  # 把`payload.get("requested_source_spec"),`的结果写入代码中名为requested_source_spec的数据（`requested_source_spec`），供从状态快照字典恢复数据对象后续使用。
            source_ready=bool(payload.get("source_ready", False)),  # 把`bool(payload.get("source_ready", False)),`的结果写入代码中名为source_ready的数据（`source_ready`），供从状态快照字典恢复数据对象后续使用。
            source_clear_pending=bool(payload.get("source_clear_pending", False)),  # 把`bool(payload.get("source_clear_pending", False)),`的结果写入代码中名为source_clear_pending的数据（`source_clear_pending`），供从状态快照字典恢复数据对象后续使用。
            output_pallet=(None if payload.get("output_pallet") is None else int(payload["output_pallet"])),  # 把`(None if payload.get("output_pallet") is None else int(payload["output_pallet"])),`的结果写入代码中名为output_pallet的数据（`output_pallet`），供从状态快照字典恢复数据对象后续使用。
            requested_output_pallet=(  # 把`(`的结果写入代码中名为requested_output_pallet的数据（`requested_output_pallet`），供从状态快照字典恢复数据对象后续使用。
                None  # 执行`None`，完成从状态快照字典恢复数据对象中的这一项明确操作。
                if payload.get("requested_output_pallet") is None  # 检查条件`payload.get("requested_output_pallet") is None`；成立时进入该保护或业务分支。
                else int(payload["requested_output_pallet"])  # 执行`else int(payload["requested_output_pallet"])`，完成从状态快照字典恢复数据对象中的这一项明确操作。
            ),  # 结束当前多行参数、集合或表达式。
            output_ready=bool(payload.get("output_ready", False)),  # 把`bool(payload.get("output_ready", False)),`的结果写入代码中名为output_ready的数据（`output_ready`），供从状态快照字典恢复数据对象后续使用。
            output_clear_pending=bool(payload.get("output_clear_pending", False)),  # 把`bool(payload.get("output_clear_pending", False)),`的结果写入代码中名为output_clear_pending的数据（`output_clear_pending`），供从状态快照字典恢复数据对象后续使用。
            ready_since=payload.get("ready_since"),  # 把`payload.get("ready_since"),`的结果写入代码中名为ready_since的数据（`ready_since`），供从状态快照字典恢复数据对象后续使用。
            vision_failures=int(payload.get("vision_failures", 0)),  # 把`int(payload.get("vision_failures", 0)),`的结果写入代码中名为vision_failures的数据（`vision_failures`），供从状态快照字典恢复数据对象后续使用。
            pending_pick=None if pending_pick is None else DetectionResult.from_dict(pending_pick),  # 把`None if pending_pick is None else DetectionResult.from_dict(pending_pick),`的结果写入代码中名为pending_pick的数据（`pending_pick`），供从状态快照字典恢复数据对象后续使用。
            inflight_index=(None if payload.get("inflight_index") is None else int(payload["inflight_index"])),  # 把`(None if payload.get("inflight_index") is None else int(payload["inflight_index"])),`的结果写入代码中名为inflight_index的数据（`inflight_index`），供从状态快照字典恢复数据对象后续使用。
            prefetch=None if prefetch is None else DetectionResult.from_dict(prefetch),  # 把`None if prefetch is None else DetectionResult.from_dict(prefetch),`的结果写入当前箱码放期间提前取得的下一箱识别结果或预拍标志（`prefetch`），供从状态快照字典恢复数据对象后续使用。
            pending_alarm=payload.get("pending_alarm"),  # 把`payload.get("pending_alarm"),`的结果写入代码中名为pending_alarm的数据（`pending_alarm`），供从状态快照字典恢复数据对象后续使用。
            pending_source_empty=bool(payload.get("pending_source_empty", False)),  # 把`bool(payload.get("pending_source_empty", False)),`的结果写入代码中名为pending_source_empty的数据（`pending_source_empty`），供从状态快照字典恢复数据对象后续使用。
            alarm=payload.get("alarm"),  # 把`payload.get("alarm"),`的结果写入当前工位需要显示和人工处理的报警详情（`alarm`），供从状态快照字典恢复数据对象后续使用。
            order_run_id=payload.get("order_run_id"),
            current_chunk_id=payload.get("current_chunk_id"),
            completed_chunk_ids=[
                str(value) for value in payload.get("completed_chunk_ids", [])
            ],
        )  # 结束当前多行参数、集合或表达式。


def ensure_pose(values: Sequence[Any]) -> Pose6:  # 定义ensure_pose，负责把任意六元素序列校验并转换为六维浮点坐标。
    pose = tuple(float(value) for value in values)  # 六维机器人姿态顺序为 x、y、z、Rx、Ry、Rz（XYZ 内旋）。
    if len(pose) != 6:  # 检查条件`len(pose) != 6`；成立时进入该保护或业务分支。
        raise ValueError("坐标必须包含6个数值。")  # 检测到非法输入或状态时抛出异常，禁止错误流程继续。
    return pose  # type: ignore[return-value]；将`pose`作为把任意六元素序列校验并转换为六维浮点坐标的最终结果返回给调用方。


def path_name(path: str) -> str:  # 定义path_name，负责从完整路径中提取便于界面显示的文件名。
    return Path(path).name  # 将`Path(path).name`作为从完整路径中提取便于界面显示的文件名的最终结果返回给调用方。
