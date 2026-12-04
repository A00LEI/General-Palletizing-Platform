from __future__ import annotations  # 延迟解析类型注解，兼容Python 3.9中的前向类型引用。

from dataclasses import asdict, dataclass, field  # 从dataclasses导入当前模块需要的类型、函数或类。
from threading import RLock
from typing import Callable, Dict, List, Optional, Set  # 从typing导入当前模块需要的类型、函数或类。


@dataclass(frozen=True)  # 使用数据类自动生成初始化和比较等基础方法。
class AGVCommand:  # 定义AGVCommand类，集中封装这一组相关状态和行为。
    action: str  # 执行`action: str`，完成完成当前函数的既定步骤中的这一项明确操作。
    station_id: int  # 执行`station_id: int`，完成完成当前函数的既定步骤中的这一项明确操作。
    value: str  # 执行`value: str`，完成完成当前函数的既定步骤中的这一项明确操作。
    reason: str = ""  # 把`""`的结果写入失败、释放物料或阻塞的具体原因（`reason`），供完成当前函数的既定步骤后续使用。
    command_id: str = ""
    run_id: str = ""
    target_station_id: Optional[int] = None
    metadata: Dict[str, object] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, object]:  # 定义to_dict，负责把数据对象转换为可持久化字典。
        return asdict(self)  # 将`asdict(self)`作为把数据对象转换为可持久化字典的最终结果返回给调用方。


class AGVAdapter:  # 定义AGVAdapter类，集中封装这一组相关状态和行为。
    def request_source(
        self,
        station_id: int,
        spec_code: str,
        command_id: Optional[str] = None,
        run_id: str = "",
    ) -> bool:  # 定义request_source，负责请求AGV输送指定规格来料。
        raise NotImplementedError  # 检测到非法输入或状态时抛出异常，禁止错误流程继续。

    def release_source(self, station_id: int, spec_code: str, reason: str) -> None:  # 定义release_source，负责请求AGV运走当前拆垛位物料。
        raise NotImplementedError  # 检测到非法输入或状态时抛出异常，禁止错误流程继续。

    def request_output_pallet(self, station_id: int, pallet_no: int) -> None:  # 定义request_output_pallet，负责请求AGV输送空成品托盘。
        raise NotImplementedError  # 检测到非法输入或状态时抛出异常，禁止错误流程继续。

    def release_output_pallet(self, station_id: int, pallet_no: int, reason: str) -> None:  # 定义release_output_pallet，负责请求AGV运走当前成品垛。
        raise NotImplementedError  # 检测到非法输入或状态时抛出异常，禁止错误流程继续。

    def request_full_pallet(
        self,
        task_id: str,
        spec_code: str,
        quantity: int,
        run_id: str = "",
    ) -> bool:
        """提交仓库满垛直发任务；task_id是跨重启保持稳定的幂等键。"""

        raise NotImplementedError

    def transfer_source(
        self,
        from_station_id: int,
        to_station_id: int,
        spec_code: str,
        command_id: Optional[str] = None,
        run_id: str = "",
    ) -> bool:
        """把带余料的源托盘转移到另一个工位。"""

        raise NotImplementedError

    def reset(self) -> None:
        """清除仅属于上位机本地适配器的缓存；真实AGV实现可按需覆盖。"""

        return None


class SimulatedAGVAdapter(AGVAdapter):  # 定义SimulatedAGVAdapter类，集中封装这一组相关状态和行为。
    def __init__(self, callback: Optional[Callable[[AGVCommand], None]] = None) -> None:  # 定义__init__，负责执行名称所描述的单一职责。
        self.callback = callback  # 把`callback`的结果写入AGV命令产生后用于通知界面的可选回调（`self.callback`），供完成当前函数的既定步骤后续使用。
        self.history: List[AGVCommand] = []  # 把`[]`的结果写入代码中名为history的数据（`self.history`），供完成当前函数的既定步骤后续使用。
        self._commands_by_id: Dict[str, AGVCommand] = {}
        self._acknowledged: Set[str] = set()
        self._lock = RLock()

    def _emit(self, command: AGVCommand) -> bool:  # 定义_emit，负责记录并发布一条AGV模拟命令。
        with self._lock:
            if command.command_id:
                existing = self._commands_by_id.get(command.command_id)
                if existing is not None:
                    if existing != command:
                        raise ValueError("AGV命令号重复且内容不一致：{}".format(command.command_id))
                    return False
                self._commands_by_id[command.command_id] = command
            self.history.append(command)  # 调用当前对象方法`history`，用于记录并发布一条AGV模拟命令。
        if self.callback is not None:  # 检查条件`self.callback is not None`；成立时进入该保护或业务分支。
            self.callback(command)  # 调用当前对象方法`callback`，用于记录并发布一条AGV模拟命令。
        return True

    def request_source(
        self,
        station_id: int,
        spec_code: str,
        command_id: Optional[str] = None,
        run_id: str = "",
    ) -> bool:  # 定义request_source，负责请求AGV输送指定规格来料。
        return self._emit(
            AGVCommand(
                "REQUEST_SOURCE",
                station_id,
                spec_code,
                command_id=command_id or "",
                run_id=run_id,
            )
        )

    def release_source(self, station_id: int, spec_code: str, reason: str) -> None:  # 定义release_source，负责请求AGV运走当前拆垛位物料。
        self._emit(AGVCommand("RELEASE_SOURCE", station_id, spec_code, reason))  # 调用当前对象方法`_emit`，用于记录并发布一条AGV模拟命令。

    def request_output_pallet(self, station_id: int, pallet_no: int) -> None:  # 定义request_output_pallet，负责请求AGV输送空成品托盘。
        self._emit(AGVCommand("REQUEST_OUTPUT", station_id, str(pallet_no)))  # 调用当前对象方法`_emit`，用于记录并发布一条AGV模拟命令。

    def release_output_pallet(self, station_id: int, pallet_no: int, reason: str) -> None:  # 定义release_output_pallet，负责请求AGV运走当前成品垛。
        self._emit(AGVCommand("RELEASE_OUTPUT", station_id, str(pallet_no), reason))  # 调用当前对象方法`_emit`，用于记录并发布一条AGV模拟命令。

    def request_full_pallet(
        self,
        task_id: str,
        spec_code: str,
        quantity: int,
        run_id: str = "",
    ) -> bool:
        if not task_id:
            raise ValueError("满垛直发任务必须提供稳定task_id。")
        if quantity < 1:
            raise ValueError("满垛直发数量必须大于0。")
        return self._emit(
            AGVCommand(
                "REQUEST_FULL_PALLET",
                0,
                spec_code,
                command_id=task_id,
                run_id=run_id,
                metadata={"quantity": int(quantity)},
            )
        )

    def transfer_source(
        self,
        from_station_id: int,
        to_station_id: int,
        spec_code: str,
        command_id: Optional[str] = None,
        run_id: str = "",
    ) -> bool:
        if from_station_id not in (1, 2) or to_station_id not in (1, 2):
            raise ValueError("转运工位只能是1或2。")
        if from_station_id == to_station_id:
            raise ValueError("源物料转运的起点和终点不能相同。")
        return self._emit(
            AGVCommand(
                "TRANSFER_SOURCE",
                from_station_id,
                spec_code,
                command_id=command_id or "",
                run_id=run_id,
                target_station_id=to_station_id,
            )
        )

    def acknowledge(self, command_id: str) -> None:
        """模拟AGV/WMS确认；重复确认是幂等操作。"""

        with self._lock:
            if command_id not in self._commands_by_id:
                raise KeyError("不存在AGV命令：{}".format(command_id))
            self._acknowledged.add(command_id)

    def is_acknowledged(self, command_id: str) -> bool:
        with self._lock:
            return command_id in self._acknowledged

    def pending_commands(self) -> List[AGVCommand]:
        with self._lock:
            return [
                command
                for command_id, command in self._commands_by_id.items()
                if command_id not in self._acknowledged
            ]

    def reset(self) -> None:
        """清除模拟命令、幂等键和回执，供人工清空全部任务后重新联调。"""

        with self._lock:
            self.history.clear()
            self._commands_by_id.clear()
            self._acknowledged.clear()
