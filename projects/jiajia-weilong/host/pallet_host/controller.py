from __future__ import annotations  # 延迟解析类型注解，兼容Python 3.9中的前向类型引用。

import json  # 导入当前模块运行所需的标准库或第三方依赖。
import logging  # 导入当前模块运行所需的标准库或第三方依赖。
import threading  # 导入当前模块运行所需的标准库或第三方依赖。
import time  # 导入当前模块运行所需的标准库或第三方依赖。
import uuid  # 导入当前模块运行所需的标准库或第三方依赖。
from datetime import datetime  # 从datetime导入当前模块需要的类型、函数或类。
from decimal import Decimal
from pathlib import Path  # 从pathlib导入当前模块需要的类型、函数或类。
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple  # 从typing导入当前模块需要的类型、函数或类。

from .agv import AGVAdapter, SimulatedAGVAdapter  # 从.agv导入当前模块需要的类型、函数或类。
from .excel_io import PlanValidationError, load_order_plan, verify_plan_files  # 从.excel_io导入当前模块需要的类型、函数或类。
from .models import DetectionResult, StationContext, StationState, TaskJob  # 从.models导入当前模块需要的类型、函数或类。
from .persistence import JsonStateStore  # 从.persistence导入当前模块需要的类型、函数或类。
from .protocol import algorithm_failure_message, command_matches, load_protocol_commands  # 读取配置化三方通讯指令并执行大小写兼容比较。


Sender = Callable[[str], bool]  # 把`Callable[[str], bool]`的结果写入代码中名为Sender的数据（`Sender`），供完成当前函数的既定步骤后续使用。
Listener = Callable[[str, Dict[str, Any]], None]  # 把`Callable[[str, Dict[str, Any]], None]`的结果写入代码中名为Listener的数据（`Listener`），供完成当前函数的既定步骤后续使用。


class ControllerError(RuntimeError):  # 定义ControllerError类，集中封装这一组相关状态和行为。
    pass  # 保留语法占位，本分支无需执行额外动作。


class MasterController:  # 定义MasterController类，集中封装这一组相关状态和行为。
    SNAPSHOT_VERSION = 1  # 把`1`的结果写入代码中名为SNAPSHOT_VERSION的数据（`SNAPSHOT_VERSION`），供完成当前函数的既定步骤后续使用。
    BLOCKED_STATES = frozenset({StationState.WAIT_RESOURCES, StationState.ALARM, StationState.CLEARING, StationState.RECOVERY_REQUIRED})  # 集中定义允许机器人安全切换工位的阻塞状态。

    def __init__(  # 定义__init__，负责执行名称所描述的单一职责。
        self,  # 向上一行的函数调用或集合构造继续传入`self`。
        config: Dict[str, Any],  # 参数`config`：从config.json读取的运行配置；类型为`Dict[str, Any]`。
        store: JsonStateStore,  # 参数`store`：负责原子读写JSON快照的持久化对象；类型为`JsonStateStore`。
        agv: Optional[AGVAdapter] = None,  # 把`None,`的结果写入负责请求来料和托盘搬运的AGV适配器（`agv`），供完成当前函数的既定步骤后续使用。
        clock: Callable[[], float] = time.time,  # 把`time.time,`的结果写入可替换的时间函数，测试时可注入模拟时间（`clock`），供完成当前函数的既定步骤后续使用。
    ) -> None:  # 结束当前多行参数、集合或表达式。
        self.config = config  # 把`config`的结果写入从config.json读取的运行配置（`self.config`），供完成当前函数的既定步骤后续使用。
        self.store = store  # 把`store`的结果写入负责原子读写JSON快照的持久化对象（`self.store`），供完成当前函数的既定步骤后续使用。
        self.agv = agv or SimulatedAGVAdapter()  # 把`agv or SimulatedAGVAdapter()`的结果写入负责请求来料和托盘搬运的AGV适配器（`self.agv`），供完成当前函数的既定步骤后续使用。
        self.clock = clock  # 把`clock`的结果写入可替换的时间函数，测试时可注入模拟时间（`self.clock`），供完成当前函数的既定步骤后续使用。
        self.protocol_commands = load_protocol_commands(config)  # 加载全部可在config.json中修改的视觉、机器人和算法固定指令。
        tolerance = config.get("dimension_tolerance", {})  # 把`config.get("dimension_tolerance", {})`的结果写入当前边允许的最大尺寸误差（`tolerance`），供完成当前函数的既定步骤后续使用。
        timeouts = config.get("timeouts", {})  # 把`config.get("timeouts", {})`的结果写入代码中名为timeouts的数据（`timeouts`），供完成当前函数的既定步骤后续使用。
        self.absolute_tolerance = float(tolerance.get("absolute_mm", 10.0))  # 把`float(tolerance.get("absolute_mm", 10.0))`的结果写入代码中名为absolute_tolerance的数据（`self.absolute_tolerance`），供完成当前函数的既定步骤后续使用。
        self.relative_tolerance = float(tolerance.get("relative", 0.02))  # 把`float(tolerance.get("relative", 0.02))`的结果写入代码中名为relative_tolerance的数据（`self.relative_tolerance`），供完成当前函数的既定步骤后续使用。
        self.recognition_retry_limit = int(config.get("recognition_retry_limit", 3))  # 把`int(config.get("recognition_retry_limit", 3))`的结果写入代码中名为recognition_retry_limit的数据（`self.recognition_retry_limit`），供完成当前函数的既定步骤后续使用。
        self.recognition_retry_delay = float(config.get("recognition_retry_delay_seconds", 0.5))  # 把`float(config.get("recognition_retry_delay_seconds", 0.5))`的结果写入代码中名为recognition_retry_delay的数据（`self.recognition_retry_delay`），供完成当前函数的既定步骤后续使用。
        scheduling = config.get("scheduling", {})  # 读取双工位订单分配策略配置，允许现场指定仅有一个订单时优先测试哪个工位。
        self.preferred_station_id = int(scheduling.get("preferred_station_id", 1))  # 默认保持原有优先工位1行为，也允许配置为2。
        self.algorithm_timeout = float(timeouts.get("algorithm_seconds", timeouts.get("planning_seconds", 600.0)))  # 读取码垛算法计算超时，并兼容旧配置中的planning_seconds字段。
        self.vision_timeout = float(timeouts.get("vision_seconds", 15.0))  # 把`float(timeouts.get("vision_seconds", 15.0))`的结果写入代码中名为vision_timeout的数据（`self.vision_timeout`），供完成当前函数的既定步骤后续使用。
        self.robot_timeout = float(timeouts.get("robot_seconds", 120.0))  # 把`float(timeouts.get("robot_seconds", 120.0))`的结果写入代码中名为robot_timeout的数据（`self.robot_timeout`），供完成当前函数的既定步骤后续使用。
        self.blocked_retry_seconds = float(config.get("station_blocked_retry_seconds", 300.0))  # 读取两个工位均不可运行时的循环检查间隔，默认300秒。
        self.auto_start_on_blocked = bool(config.get("auto_start_on_blocked", True))  # 控制当前工位阻塞且另一工位空闲时是否自动向算法开启新任务。
        exchange = config.get("order_exchange", {})  # 读取上位机与码垛算法约定的固定输入、输出目录配置。
        self.result_filename_suffix = str(exchange.get("result_filename_suffix", "_码垛计算结果"))  # 读取结果文件名中用于反查算法所选订单的固定后缀。
        config_base = self.store.path.resolve().parent.parent  # 以状态文件上两级目录作为相对路径配置的项目基准目录。
        input_path = Path(str(exchange.get("input_directory", "../input")))  # 把输入目录配置转换为Path对象，供算法结果回包后反查其实际选择的订单。
        output_path = Path(str(exchange.get("output_directory", "../output")))  # 把输出目录配置转换为Path对象，便于扫描最新结果。
        self.input_directory = (input_path if input_path.is_absolute() else config_base / input_path).resolve()  # 得到码垛算法读取订单的固定绝对目录。
        self.output_directory = (output_path if output_path.is_absolute() else config_base / output_path).resolve()  # 得到码垛算法写入结果的固定绝对目录。
        if self.recognition_retry_limit < 1:  # 检查条件`self.recognition_retry_limit < 1`；成立时进入该保护或业务分支。
            raise ValueError("recognition_retry_limit必须大于等于1。")  # 检测到非法输入或状态时抛出异常，禁止错误流程继续。
        if self.preferred_station_id not in (1, 2):  # 工位优先级只能对应现场存在的两个工位。
            raise ValueError("scheduling.preferred_station_id只能是1或2。")  # 在程序启动时拒绝无法执行的工位编号配置。
        if self.blocked_retry_seconds <= 0:  # 循环检查间隔必须是正数，避免错误配置形成无间隔忙循环。
            raise ValueError("station_blocked_retry_seconds必须大于0。")  # 在程序启动阶段拒绝会持续占用CPU的配置。
        if not self.result_filename_suffix:  # 结果后缀为空时无法从算法输出反查它实际选中的订单文件。
            raise ValueError("order_exchange.result_filename_suffix不能为空。")  # 阻止任务成功回包后落入无法解析订单的状态。

        self.lock = threading.RLock()  # 把`threading.RLock()`的结果写入代码中名为lock的数据（`self.lock`），供完成当前函数的既定步骤后续使用。
        self.stations: Dict[int, StationContext] = {  # 把`{`的结果写入代码中名为stations的数据（`self.stations`），供完成当前函数的既定步骤后续使用。
            1: StationContext(1),  # 向上一行的函数调用或集合构造继续传入`1: StationContext(1)`。
            2: StationContext(2),  # 向上一行的函数调用或集合构造继续传入`2: StationContext(2)`。
        }  # 结束当前多行参数、集合或表达式。
        self.jobs: List[TaskJob] = []  # 把`[]`的结果写入代码中名为jobs的数据（`self.jobs`），供完成当前函数的既定步骤后续使用。
        self.active_station_id: Optional[int] = None  # 记录机器人当前服务的工位；工位阻塞后调度器才会切换。
        self.connections = {"vision": False, "robot": False, "algorithm": False}  # 分别记录视觉、机器人和码垛算法三条TCP连接状态。
        self.vision_sender: Sender = lambda _line: False  # 把`lambda _line: False`的结果写入向视觉TCP连接发送一行协议消息的函数（`self.vision_sender`），供完成当前函数的既定步骤后续使用。
        self.robot_sender: Sender = lambda _line: False  # 把`lambda _line: False`的结果写入向机器人TCP连接发送一行协议消息的函数（`self.robot_sender`），供完成当前函数的既定步骤后续使用。
        self.algorithm_sender: Sender = lambda _line: False  # 保存向码垛算法TCP连接发送new_order消息的函数。
        self.vision_operation: Optional[Dict[str, Any]] = None  # 登记或清除全系统唯一的视觉在途请求，防止无工位号的识别结果串线。
        self.algorithm_operation: Optional[Dict[str, Any]] = None  # 保存唯一在途码垛计算事务，使无任务号的order_sort_ok能正确归属。
        self.auto_new_order_pending = False  # 标记订单完成后是否还需要在算法恢复连接时尝试读取下一订单。
        self.listeners: List[Listener] = []  # 把`[]`的结果写入代码中名为listeners的数据（`self.listeners`），供完成当前函数的既定步骤后续使用。
        self._algorithm_timer: Optional[threading.Timer] = None  # 保存码垛算法计算超时定时器。
        self._algorithm_timer_token: Optional[str] = None  # 保存算法定时器令牌，避免旧回调影响新订单。
        self._vision_timer: Optional[threading.Timer] = None  # 保存或清除视觉请求/重拍延时定时器，便于取消过期回调。
        self._vision_timer_token: Optional[str] = None  # 把`None`的结果写入代码中名为_vision_timer_token的数据（`self._vision_timer_token`），供完成当前函数的既定步骤后续使用。
        self._robot_timer: Optional[threading.Timer] = None  # 保存或清除机器人动作超时定时器，避免旧动作影响新任务。
        self._robot_timer_token: Optional[str] = None  # 把`None`的结果写入代码中名为_robot_timer_token的数据（`self._robot_timer_token`），供完成当前函数的既定步骤后续使用。
        self._blocked_retry_timer: Optional[threading.Timer] = None  # 保存两个工位均阻塞时的300秒循环检查定时器。
        self._blocked_retry_token: Optional[str] = None  # 保存阻塞检查令牌，避免旧定时器回调影响已经变化的工位状态。
        self._blocked_wait_signature: Optional[Tuple[Tuple[int, str, bool], ...]] = None  # 记录启用等待时两个工位的状态组合，用于识别现场状态变化。
        self.legacy_migration_audit: Dict[str, Any] = {}  # 保存V2旧快照迁移摘要，不恢复已删除的发布协议。
        self._load_snapshot()  # 调用当前对象方法`_load_snapshot`，用于读取上次快照并识别异常退出任务。

    # ---------- public API ----------

    def set_senders(self, vision_sender: Sender, robot_sender: Sender, algorithm_sender: Sender) -> None:  # 注册视觉、机器人和码垛算法三条独立TCP发送函数。
        with self.lock:  # 使用上下文管理器确保文件、锁或网络资源按时释放。
            self.vision_sender = vision_sender  # 把`vision_sender`的结果写入向视觉TCP连接发送一行协议消息的函数（`self.vision_sender`），供注册视觉端和机器人端的TCP发送函数后续使用。
            self.robot_sender = robot_sender  # 把`robot_sender`的结果写入向机器人TCP连接发送一行协议消息的函数（`self.robot_sender`），供注册视觉端和机器人端的TCP发送函数后续使用。
            self.algorithm_sender = algorithm_sender  # 保存码垛算法发送函数，规划请求不再经过视觉连接。

    def subscribe(self, listener: Listener) -> None:  # 定义subscribe，负责注册一个接收状态、日志和报警事件的监听器。
        self.listeners.append(listener)  # 调用当前对象方法`listeners`，用于注册一个接收状态、日志和报警事件的监听器。

    def request_new_order(self) -> str:  # 由界面通知上位机向码垛算法发送开启任务指令，不预判算法将选择哪份订单。
        with self.lock:  # 使用控制器可重入锁，避免按钮和TCP回调同时创建重复任务。
            task_id = self._start_new_order_locked(manual=True)  # 向独立码垛算法连接发送配置的新任务指令并预留一个空闲工位。
            if task_id is None:  # 手动开启任务正常情况下必须获得一个本地事务号。
                raise ControllerError("任务开启指令未发送。")  # 防止界面把没有真实发送的操作显示为成功。
            self._save_and_emit_locked()  # 原子保存新建任务和在途算法事务，并刷新界面。
            return task_id  # 返回任务编号，供界面显示本次请求已经受理。

    def set_preferred_station(self, station_id: int) -> None:  # 由界面切换下一份订单在两个都空闲时应优先分配的工位。
        if station_id not in (1, 2):  # 防止界面或其他调用方传入不存在的工位编号。
            raise ControllerError("订单优先工位只能是1或2。")  # 向操作员返回可直接理解的输入限制。
        with self.lock:  # 将偏好切换与算法开单、快照保存和TCP回包串行化。
            if self.algorithm_operation is not None:  # 已经发送new_order后目标工位已经写入在途事务，不能中途改变归属。
                raise ControllerError("已有订单正在计算，需等待本次码垛计算结束后再切换优先工位。")  # 避免界面显示与实际预留工位不一致。
            self.preferred_station_id = station_id  # 保存后续新订单应优先使用的工位编号。
            self._log("下一份订单已设置为优先分配工位{}。".format(station_id))  # 在运行日志中保留操作员调度选择。
            self._save_and_emit_locked()  # 原子持久化优先工位并立即刷新界面选项。

    def shutdown(self) -> None:  # 停止控制器创建的全部后台定时器，供界面关闭和测试清理使用。
        with self.lock:  # 串行化程序关闭与正在到达的TCP回包或定时器回调。
            self._cancel_algorithm_timer_locked()  # 取消等待码垛算法结果的超时定时器。
            self._cancel_vision_timer_locked()  # 取消视觉超时或延时重拍定时器。
            self._cancel_robot_timer_locked()  # 取消等待PICKED或PLACED的机器人超时定时器。
            self._cancel_blocked_retry_locked()  # 取消两个工位均阻塞时的循环检查定时器。

    def clear_all_state(self) -> None:  # 清空上位机内存及快照中的全部订单、工位进度、缓存和报警信息。
        with self.lock:  # 串行化清空操作与TCP回包、定时器和界面按钮事件。
            self._cancel_algorithm_timer_locked()  # 取消尚在等待order_sort_ok的算法超时回调。
            self._cancel_vision_timer_locked()  # 取消拍照超时或连续失败重拍定时器。
            self._cancel_robot_timer_locked()  # 取消抓取或码放动作超时定时器。
            self._cancel_blocked_retry_locked()  # 取消可能正在等待两个工位恢复的循环检查定时器。
            self.algorithm_operation = None  # 丢弃当前new_order事务，后续延迟回包只会被记录为无归属消息。
            self.vision_operation = None  # 丢弃当前拍照或重拍事务及其目标工位关联。
            self.active_station_id = None  # 清除机器人当前服务工位的调度记录。
            self.auto_new_order_pending = False  # 清除订单完成后自动检查下一订单的待执行标志。
            self.jobs = []  # 清空已经计算、运行、完成或失败的全部订单历史。
            self.stations = {1: StationContext(1), 2: StationContext(2)}  # 将两个工位恢复为没有规划、计数、缓存和报警的IDLE上下文。
            reset_agv = getattr(self.agv, "reset", None)  # 优先使用适配器提供的完整本地缓存清理接口。
            if callable(reset_agv):  # 新版模拟适配器会同时清理历史、幂等命令和回执集合。
                reset_agv()  # 确保人工清空后旧AGV任务不会继续出现在待确认列表。
            else:  # 兼容尚未实现reset接口的旧版或客户自定义适配器。
                history = getattr(self.agv, "history", None)  # 获取模拟AGV适配器可选的界面命令历史。
                if isinstance(history, list):  # 真实AGV适配器可能没有可直接清空的history列表。
                    history.clear()  # 清除模拟送料、余料和托盘操作记录。
            self._log("已人工清空全部订单和工位信息；三条TCP连接保持不变。", "WARNING")  # 留下不可恢复清空操作的审计日志。
            self._save_and_emit_locked()  # 用空状态原子覆盖JSON快照并立即刷新整个界面。

    def set_connection(self, name: str, connected: bool, detail: str = "") -> None:  # 更新视觉、机器人或码垛算法其中一条TCP连接状态。
        if name not in self.connections:  # 检查条件`name not in self.connections`；成立时进入该保护或业务分支。
            raise ControllerError("未知连接：{}".format(name))  # 检测到非法输入或状态时抛出异常，禁止错误流程继续。
        with self.lock:  # 使用上下文管理器确保文件、锁或网络资源按时释放。
            old = self.connections[name]  # 把`self.connections[name]`的结果写入代码中名为old的数据（`old`），供更新视觉或机器人TCP连接状态后续使用。
            self.connections[name] = connected  # 把`connected`的结果写入代码中名为connections[name]的数据（`self.connections[name]`），供更新视觉或机器人TCP连接状态后续使用。
            if old != connected:  # 检查条件`old != connected`；成立时进入该保护或业务分支。
                connection_name = {"vision": "视觉", "robot": "机器人", "algorithm": "算法"}[name]
                self._log(
                    "{}连接{}{}".format(
                        connection_name,
                        "成功" if connected else "断开",
                        "：" + detail if detail else "",
                    ),
                    "INFO" if connected else "WARNING",
                )
                if not connected:  # 检查条件`not connected`；成立时进入该保护或业务分支。
                    if name == "vision":  # 检查条件`name == "vision"`；成立时进入该保护或业务分支。
                        self._handle_vision_disconnect_locked()  # 调用当前对象方法`_handle_vision_disconnect_locked`，用于处理视觉断线并废弃不安全缓存。
                    elif name == "robot":  # 只有机器人连接断开时才需要判断在途抓取或码放动作。
                        self._handle_robot_disconnect_locked()  # 调用当前对象方法`_handle_robot_disconnect_locked`，用于处理机器人断线和在途动作。
                    else:  # 剩余的algorithm名称表示码垛算法连接断开。
                        self._handle_algorithm_disconnect_locked()  # 终止结果不确定的码垛计算事务，等待人工重新发起。
                else:  # 处理前述条件均不成立时的默认分支。
                    self._pump_locked()  # 调用当前对象方法`_pump_locked`，用于驱动规划队列和机器人调度继续运行。
                self._save_and_emit_locked()  # 调用当前对象方法`_save_and_emit_locked`，用于原子保存快照并通知界面刷新。

    def handle_vision_line(self, line: str) -> None:  # 定义handle_vision_line，负责解析并处理视觉返回的一整行消息。
        with self.lock:  # 使用上下文管理器确保文件、锁或网络资源按时释放。
            self._log("视觉 -> {}".format(line), "INFO")  # 调用当前对象方法`_log`，用于同时写入日志文件和界面事件队列。
            try:  # 开始可能失败的操作，并在后续分支中统一处理异常。
                self._handle_detection_line_locked(line)  # 视觉连接现在只接收九字段纸箱识别结果，不再承担订单规划。
            except (ControllerError, ValueError) as exc:  # 捕获视觉字段、数值或当前请求归属错误。
                self._handle_vision_protocol_error_locked(str(exc))  # 调用当前对象方法`_handle_vision_protocol_error_locked`，用于隔离视觉格式错误并保护工位。
            self._pump_locked()  # 调用当前对象方法`_pump_locked`，用于驱动规划队列和机器人调度继续运行。
            self._save_and_emit_locked()  # 调用当前对象方法`_save_and_emit_locked`，用于原子保存快照并通知界面刷新。

    def handle_algorithm_line(self, line: str) -> None:  # 处理独立码垛算法TCP连接返回的一整行消息。
        with self.lock:  # 串行化算法回包与订单完成、TCP断线等并发状态变化。
            normalized = line.strip()  # 去掉回车和多余空白，具体指令使用统一大小写兼容函数比较。
            self._log("码垛算法 -> {}".format(line), "DEBUG")  # 把算法原始回包写入日志，方便现场排查协议问题。
            try:  # 将协议或Excel解析错误统一转成任务失败信息，而不是让TCP线程退出。
                if command_matches(normalized, self.protocol_commands["algorithm_success"]):  # 按配置识别码垛算法计算成功指令。
                    self._handle_order_sort_ok_locked()  # 从固定output目录选取最新结果并建立可执行规划。
                elif command_matches(normalized.split("|", 1)[0], self.protocol_commands["algorithm_failure"]):  # 按配置识别算法失败指令及其可选原因。
                    reason = line.split("|", 1)[1] if "|" in line else "码垛算法返回计算失败"  # 提取可显示的算法失败原因。
                    self._handle_algorithm_failure_locked(algorithm_failure_message(reason))  # 保留稳定原因码并转换成现场可读的中文报警。
                else:  # 任何其他字符串都不符合当前码垛算法协议。
                    raise ControllerError("未知码垛算法消息：{}".format(line))  # 阻止错误回包被误认为成功结果。
            except (ControllerError, PlanValidationError, OSError, ValueError) as exc:  # 捕获协议、目录和Excel规划校验异常。
                self._handle_algorithm_failure_locked(str(exc))  # 清理算法事务并在订单队列显示具体失败原因。
            self._pump_locked()  # 算法事务结束后继续尝试调度已经Ready的工位。
            self._save_and_emit_locked()  # 持久化算法回包处理后的任务、工位和报警状态。

    def handle_robot_line(self, line: str) -> None:  # 定义handle_robot_line，负责解析并处理机器人返回的一整行消息。
        with self.lock:  # 使用上下文管理器确保文件、锁或网络资源按时释放。
            self._log("机器人 -> {}".format(line), "INFO")  # 调用当前对象方法`_log`，用于同时写入日志文件和界面事件队列。
            fields = [field.strip() for field in line.split(",")]  # 把`[field.strip() for field in line.split(",")]`的结果写入按通讯分隔符切开的协议字段列表（`fields`），供解析并处理机器人返回的一整行消息后续使用。
            event = fields[0] if fields else ""  # 读取机器人回包的首字段，后续与配置指令进行大小写兼容比较。
            try:  # 开始可能失败的操作，并在后续分支中统一处理异常。
                if command_matches(event, self.protocol_commands["robot_picked"]):  # 按配置识别机器人抓取完成响应。
                    self._handle_picked_locked(fields)  # 调用当前对象方法`_handle_picked_locked`，用于处理抓取成功并发送码放目标。
                elif command_matches(event, self.protocol_commands["robot_pick_failed"]):  # 按配置识别机器人抓取失败响应。
                    self._handle_pick_failed_locked(fields)  # 调用当前对象方法`_handle_pick_failed_locked`，用于处理机器人抓取失败报警。
                elif command_matches(event, self.protocol_commands["robot_placed"]):  # 按配置识别机器人码放完成响应。
                    self._handle_placed_locked(fields)  # 调用当前对象方法`_handle_placed_locked`，用于在PLACED后幂等提交纸箱进度。
                elif command_matches(event, self.protocol_commands["robot_place_failed"]):  # 按配置识别机器人码放失败响应。
                    self._handle_place_failed_locked(fields)  # 调用当前对象方法`_handle_place_failed_locked`，用于处理码放失败并进入人工恢复。
                elif command_matches(event, self.protocol_commands["robot_ready"]):  # 按配置识别机器人主动上报的就绪响应。
                    self._log("机器人报告{}。".format(self.protocol_commands["robot_ready"]))  # 在日志中显示现场实际配置的就绪指令。
                else:  # 处理前述条件均不成立时的默认分支。
                    raise ControllerError("未知机器人消息：{}".format(line))  # 检测到非法输入或状态时抛出异常，禁止错误流程继续。
            except (ControllerError, ValueError) as exc:  # 捕获指定异常，阻止错误直接终止上位机进程。
                self._log("机器人协议错误：{}".format(exc), "ERROR")  # 调用当前对象方法`_log`，用于同时写入日志文件和界面事件队列。
            self._pump_locked()  # 调用当前对象方法`_pump_locked`，用于驱动规划队列和机器人调度继续运行。
            self._save_and_emit_locked()  # 调用当前对象方法`_save_and_emit_locked`，用于原子保存快照并通知界面刷新。

    def mark_source_ready(self, station_id: int) -> None:  # 定义mark_source_ready，负责确认指定工位的来料已经到位。
        with self.lock:  # 使用上下文管理器确保文件、锁或网络资源按时释放。
            station = self._station(station_id)  # 把`self._station(station_id)`的结果写入当前正在处理的独立工位上下文（`station`），供确认指定工位的来料已经到位后续使用。
            spec = station.requested_source_spec  # 把`station.requested_source_spec`的结果写入订单中的一种纸箱规格及其标称尺寸（`spec`），供确认指定工位的来料已经到位后续使用。
            if spec is None:  # 检查条件`spec is None`；成立时进入该保护或业务分支。
                if station.source_spec is None:  # 检查条件`station.source_spec is None`；成立时进入该保护或业务分支。
                    raise ControllerError("工位{}当前没有待到位的来料请求。".format(station_id))  # 检测到非法输入或状态时抛出异常，禁止错误流程继续。
                spec = station.source_spec  # 把`station.source_spec`的结果写入订单中的一种纸箱规格及其标称尺寸（`spec`），供确认指定工位的来料已经到位后续使用。
            station.source_spec = spec  # 记录拆垛位当前来料对应的纸箱规格。
            station.requested_source_spec = None  # 把`None`的结果写入代码中名为requested_source_spec的数据（`station.requested_source_spec`），供确认指定工位的来料已经到位后续使用。
            station.source_ready = True  # 记录拆垛位的来料是否已由现场确认到位。
            station.source_clear_pending = False  # 把`False`的结果写入代码中名为source_clear_pending的数据（`station.source_clear_pending`），供确认指定工位的来料已经到位后续使用。
            self._log("工位{}来料{}已到位。".format(station_id, spec))  # 调用当前对象方法`_log`，用于同时写入日志文件和界面事件队列。
            self._sync_resources_locked(station)  # 调用当前对象方法`_sync_resources_locked`，用于使来料和成品托盘匹配当前游标。
            self._pump_locked()  # 调用当前对象方法`_pump_locked`，用于驱动规划队列和机器人调度继续运行。
            self._save_and_emit_locked()  # 调用当前对象方法`_save_and_emit_locked`，用于原子保存快照并通知界面刷新。

    def mark_source_cleared(self, station_id: int) -> None:  # 定义mark_source_cleared，负责确认指定工位的来料垛已经运走。
        with self.lock:  # 使用上下文管理器确保文件、锁或网络资源按时释放。
            station = self._station(station_id)  # 把`self._station(station_id)`的结果写入当前正在处理的独立工位上下文（`station`），供确认指定工位的来料垛已经运走后续使用。
            if not station.source_clear_pending and station.source_spec is None:  # 检查条件`not station.source_clear_pending and station.source_spec is None`；成立时进入该保护或业务分支。
                raise ControllerError("工位{}没有待运走的来料。".format(station_id))  # 检测到非法输入或状态时抛出异常，禁止错误流程继续。
            old = station.source_spec  # 把`station.source_spec`的结果写入代码中名为old的数据（`old`），供确认指定工位的来料垛已经运走后续使用。
            station.source_spec = None  # 记录拆垛位当前来料对应的纸箱规格。
            station.source_ready = False  # 记录拆垛位的来料是否已由现场确认到位。
            station.source_clear_pending = False  # 把`False`的结果写入代码中名为source_clear_pending的数据（`station.source_clear_pending`），供确认指定工位的来料垛已经运走后续使用。
            self._log("工位{}来料{}已运走。".format(station_id, old or ""))  # 调用当前对象方法`_log`，用于同时写入日志文件和界面事件队列。
            self._after_resource_event_locked(station)  # 调用当前对象方法`_after_resource_event_locked`，用于在AGV模拟信号后继续状态机。

    def mark_output_ready(self, station_id: int) -> None:  # 定义mark_output_ready，负责确认指定工位的空成品托盘已经到位。
        with self.lock:  # 使用上下文管理器确保文件、锁或网络资源按时释放。
            station = self._station(station_id)  # 把`self._station(station_id)`的结果写入当前正在处理的独立工位上下文（`station`），供确认指定工位的空成品托盘已经到位后续使用。
            pallet_no = station.requested_output_pallet  # 把`station.requested_output_pallet`的结果写入成品托盘在本订单中的连续编号（`pallet_no`），供确认指定工位的空成品托盘已经到位后续使用。
            if pallet_no is None:  # 检查条件`pallet_no is None`；成立时进入该保护或业务分支。
                if station.output_pallet is None:  # 检查条件`station.output_pallet is None`；成立时进入该保护或业务分支。
                    raise ControllerError("工位{}当前没有待到位的空托盘请求。".format(station_id))  # 检测到非法输入或状态时抛出异常，禁止错误流程继续。
                pallet_no = station.output_pallet  # 把`station.output_pallet`的结果写入成品托盘在本订单中的连续编号（`pallet_no`），供确认指定工位的空成品托盘已经到位后续使用。
            station.output_pallet = pallet_no  # 把`pallet_no`的结果写入代码中名为output_pallet的数据（`station.output_pallet`），供确认指定工位的空成品托盘已经到位后续使用。
            station.requested_output_pallet = None  # 把`None`的结果写入代码中名为requested_output_pallet的数据（`station.requested_output_pallet`），供确认指定工位的空成品托盘已经到位后续使用。
            station.output_ready = True  # 记录码垛位的空托盘是否已由现场确认到位。
            station.output_clear_pending = False  # 把`False`的结果写入代码中名为output_clear_pending的数据（`station.output_clear_pending`），供确认指定工位的空成品托盘已经到位后续使用。
            self._log("工位{}第{}垛空托盘已到位。".format(station_id, pallet_no))  # 调用当前对象方法`_log`，用于同时写入日志文件和界面事件队列。
            self._sync_resources_locked(station)  # 调用当前对象方法`_sync_resources_locked`，用于使来料和成品托盘匹配当前游标。
            self._pump_locked()  # 调用当前对象方法`_pump_locked`，用于驱动规划队列和机器人调度继续运行。
            self._save_and_emit_locked()  # 调用当前对象方法`_save_and_emit_locked`，用于原子保存快照并通知界面刷新。

    def mark_output_cleared(self, station_id: int) -> None:  # 定义mark_output_cleared，负责确认指定工位的成品垛已经运走。
        with self.lock:  # 使用上下文管理器确保文件、锁或网络资源按时释放。
            station = self._station(station_id)  # 把`self._station(station_id)`的结果写入当前正在处理的独立工位上下文（`station`），供确认指定工位的成品垛已经运走后续使用。
            if not station.output_clear_pending and station.output_pallet is None:  # 检查条件`not station.output_clear_pending and station.output_pallet is None`；成立时进入该保护或业务分支。
                raise ControllerError("工位{}没有待运走的成品垛。".format(station_id))  # 检测到非法输入或状态时抛出异常，禁止错误流程继续。
            old = station.output_pallet  # 把`station.output_pallet`的结果写入代码中名为old的数据（`old`），供确认指定工位的成品垛已经运走后续使用。
            station.output_pallet = None  # 把`None`的结果写入代码中名为output_pallet的数据（`station.output_pallet`），供确认指定工位的成品垛已经运走后续使用。
            station.output_ready = False  # 记录码垛位的空托盘是否已由现场确认到位。
            station.output_clear_pending = False  # 把`False`的结果写入代码中名为output_clear_pending的数据（`station.output_clear_pending`），供确认指定工位的成品垛已经运走后续使用。
            self._log("工位{}第{}成品垛已运走。".format(station_id, old or ""))  # 调用当前对象方法`_log`，用于同时写入日志文件和界面事件队列。
            self._after_resource_event_locked(station)  # 调用当前对象方法`_after_resource_event_locked`，用于在AGV模拟信号后继续状态机。

    def retry_alarm(self, station_id: int) -> None:  # 定义retry_alarm，负责解除工位报警并重新执行当前纸箱识别。
        with self.lock:  # 使用上下文管理器确保文件、锁或网络资源按时释放。
            station = self._station(station_id)  # 把`self._station(station_id)`的结果写入当前正在处理的独立工位上下文（`station`），供解除工位报警并重新执行当前纸箱识别后续使用。
            if station.state != StationState.ALARM:  # 检查条件`station.state != StationState.ALARM`；成立时进入该保护或业务分支。
                raise ControllerError("工位{}当前不在报警状态。".format(station_id))  # 检测到非法输入或状态时抛出异常，禁止错误流程继续。
            if station.inflight_index is not None:  # 检查条件`station.inflight_index is not None`；成立时进入该保护或业务分支。
                raise ControllerError("工位{}仍有在途箱，不能重新拍照。".format(station_id))  # 检测到非法输入或状态时抛出异常，禁止错误流程继续。
            station.alarm = None  # 保存该工位尚未解除的报警详情。
            station.pending_alarm = None  # 把`None`的结果写入代码中名为pending_alarm的数据（`station.pending_alarm`），供解除工位报警并重新执行当前纸箱识别后续使用。
            station.vision_failures = 0  # 更新该工位连续未识别计数；识别成功时清零，失败时加一。
            self._sync_resources_locked(station)  # 调用当前对象方法`_sync_resources_locked`，用于使来料和成品托盘匹配当前游标。
            self._log("工位{}报警已解除，准备重新拍照。".format(station_id))  # 调用当前对象方法`_log`，用于同时写入日志文件和界面事件队列。
            self._pump_locked()  # 调用当前对象方法`_pump_locked`，用于驱动规划队列和机器人调度继续运行。
            self._save_and_emit_locked()  # 调用当前对象方法`_save_and_emit_locked`，用于原子保存快照并通知界面刷新。

    def resume_after_restart(self, station_id: int) -> None:  # 定义resume_after_restart，负责在核对现场后恢复无在途箱任务。
        with self.lock:  # 使用上下文管理器确保文件、锁或网络资源按时释放。
            station = self._station(station_id)  # 把`self._station(station_id)`的结果写入当前正在处理的独立工位上下文（`station`），供在核对现场后恢复无在途箱任务后续使用。
            if station.state != StationState.RECOVERY_REQUIRED:  # 检查条件`station.state != StationState.RECOVERY_REQUIRED`；成立时进入该保护或业务分支。
                raise ControllerError("工位{}不需要断点恢复。".format(station_id))  # 检测到非法输入或状态时抛出异常，禁止错误流程继续。
            if station.pending_pick is not None or station.inflight_index is not None:  # 检查条件`station.pending_pick is not None or station.inflight_index is not None`；成立时进入该保护或业务分支。
                raise ControllerError("工位{}动作结果不确定，请选择已码放或已清离。".format(station_id))  # 检测到非法输入或状态时抛出异常，禁止错误流程继续。
            if station.plan is None or not verify_plan_files(station.plan):  # 检查条件`station.plan is None or not verify_plan_files(station.plan)`；成立时进入该保护或业务分支。
                raise ControllerError("工位{}订单或结果文件哈希不一致，禁止续作。".format(station_id))  # 检测到非法输入或状态时抛出异常，禁止错误流程继续。
            station.alarm = None  # 保存该工位尚未解除的报警详情。
            station.prefetch = None  # 保存或清除按工位和目标游标隔离的下一箱预识别缓存。
            self._sync_resources_locked(station)  # 调用当前对象方法`_sync_resources_locked`，用于使来料和成品托盘匹配当前游标。
            self._log("工位{}已确认现场状态，恢复任务。".format(station_id))  # 调用当前对象方法`_log`，用于同时写入日志文件和界面事件队列。
            self._pump_locked()  # 调用当前对象方法`_pump_locked`，用于驱动规划队列和机器人调度继续运行。
            self._save_and_emit_locked()  # 调用当前对象方法`_save_and_emit_locked`，用于原子保存快照并通知界面刷新。

    def recover_as_placed(self, station_id: int) -> None:  # 定义recover_as_placed，负责人工确认不确定纸箱已经正确码放。
        with self.lock:  # 使用上下文管理器确保文件、锁或网络资源按时释放。
            station = self._station(station_id)  # 把`self._station(station_id)`的结果写入当前正在处理的独立工位上下文（`station`），供人工确认不确定纸箱已经正确码放后续使用。
            if station.state != StationState.RECOVERY_REQUIRED or station.plan is None:  # 检查条件`station.state != StationState.RECOVERY_REQUIRED or station.plan is None`；成立时进入该保护或业务分支。
                raise ControllerError("工位{}不处于动作恢复状态。".format(station_id))  # 检测到非法输入或状态时抛出异常，禁止错误流程继续。
            if not verify_plan_files(station.plan):  # 检查条件`not verify_plan_files(station.plan)`；成立时进入该保护或业务分支。
                raise ControllerError("工位{}订单或结果文件哈希不一致，禁止续作。".format(station_id))  # 检测到非法输入或状态时抛出异常，禁止错误流程继续。
            index = station.inflight_index  # 把`station.inflight_index`的结果写入列表或码放规划中的零基游标（`index`），供人工确认不确定纸箱已经正确码放后续使用。
            if index is None and station.pending_pick is not None:  # 检查条件`index is None and station.pending_pick is not None`；成立时进入该保护或业务分支。
                index = station.pending_pick.target_index  # 把`station.pending_pick.target_index`的结果写入列表或码放规划中的零基游标（`index`），供人工确认不确定纸箱已经正确码放后续使用。
            if index is None:  # 检查条件`index is None`；成立时进入该保护或业务分支。
                raise ControllerError("工位{}没有可人工提交的纸箱。".format(station_id))  # 检测到非法输入或状态时抛出异常，禁止错误流程继续。
            if index != station.cursor:  # 检查条件`index != station.cursor`；成立时进入该保护或业务分支。
                raise ControllerError("工位{}恢复游标不一致。".format(station_id))  # 检测到非法输入或状态时抛出异常，禁止错误流程继续。
            station.pending_pick = None  # 把`None`的结果写入代码中名为pending_pick的数据（`station.pending_pick`），供人工确认不确定纸箱已经正确码放后续使用。
            station.inflight_index = None  # 记录机器人当前抓取/码放中的唯一纸箱游标；置空表示夹具侧没有在途箱。
            station.alarm = None  # 保存该工位尚未解除的报警详情。
            self._commit_locked(station, index)  # 调用当前对象方法`_commit_locked`，用于原子增加三个进度计数并推进游标。
            self._post_commit_locked(station)  # 调用当前对象方法`_post_commit_locked`，用于根据新游标判断换料、换托盘或继续。
            self._log("工位{}人工确认当前箱已正确码放。".format(station_id))  # 调用当前对象方法`_log`，用于同时写入日志文件和界面事件队列。
            self._pump_locked()  # 调用当前对象方法`_pump_locked`，用于驱动规划队列和机器人调度继续运行。
            self._save_and_emit_locked()  # 调用当前对象方法`_save_and_emit_locked`，用于原子保存快照并通知界面刷新。

    def recover_as_cleared(self, station_id: int) -> None:  # 定义recover_as_cleared，负责人工确认不确定纸箱已从夹具清离。
        with self.lock:  # 使用上下文管理器确保文件、锁或网络资源按时释放。
            station = self._station(station_id)  # 把`self._station(station_id)`的结果写入当前正在处理的独立工位上下文（`station`），供人工确认不确定纸箱已从夹具清离后续使用。
            if station.state != StationState.RECOVERY_REQUIRED:  # 检查条件`station.state != StationState.RECOVERY_REQUIRED`；成立时进入该保护或业务分支。
                raise ControllerError("工位{}不处于动作恢复状态。".format(station_id))  # 检测到非法输入或状态时抛出异常，禁止错误流程继续。
            if station.plan is None or not verify_plan_files(station.plan):  # 检查条件`station.plan is None or not verify_plan_files(station.plan)`；成立时进入该保护或业务分支。
                raise ControllerError("工位{}订单或结果文件哈希不一致，禁止续作。".format(station_id))  # 检测到非法输入或状态时抛出异常，禁止错误流程继续。
            station.pending_pick = None  # 把`None`的结果写入代码中名为pending_pick的数据（`station.pending_pick`），供人工确认不确定纸箱已从夹具清离后续使用。
            station.inflight_index = None  # 记录机器人当前抓取/码放中的唯一纸箱游标；置空表示夹具侧没有在途箱。
            station.prefetch = None  # 保存或清除按工位和目标游标隔离的下一箱预识别缓存。
            station.pending_alarm = None  # 把`None`的结果写入代码中名为pending_alarm的数据（`station.pending_alarm`），供人工确认不确定纸箱已从夹具清离后续使用。
            station.pending_source_empty = False  # 标记当前来料垛已判空；若机器人仍有在途箱，将在该箱提交后再换料。
            station.alarm = None  # 保存该工位尚未解除的报警详情。
            station.vision_failures = 0  # 更新该工位连续未识别计数；识别成功时清零，失败时加一。
            self.active_station_id = None  # 记录机器人当前服务的工位；工位阻塞后调度器才会切换。
            self._sync_resources_locked(station)  # 调用当前对象方法`_sync_resources_locked`，用于使来料和成品托盘匹配当前游标。
            self._log("工位{}已确认夹具清空，重新执行当前纸箱。".format(station_id))  # 调用当前对象方法`_log`，用于同时写入日志文件和界面事件队列。
            self._pump_locked()  # 调用当前对象方法`_pump_locked`，用于驱动规划队列和机器人调度继续运行。
            self._save_and_emit_locked()  # 调用当前对象方法`_save_and_emit_locked`，用于原子保存快照并通知界面刷新。

    def snapshot(self) -> Dict[str, Any]:  # 定义snapshot，负责生成供界面显示的线程安全状态副本。
        with self.lock:  # 使用上下文管理器确保文件、锁或网络资源按时释放。
            payload = self._snapshot_locked(include_transient=True)  # 把`self._snapshot_locked(include_transient=True)`的结果写入需要持久化、恢复或发送给界面的字典数据（`payload`），供生成供界面显示的线程安全状态副本后续使用。
            return json.loads(json.dumps(payload, ensure_ascii=False))  # 将`json.loads(json.dumps(payload, ensure_ascii=False))`作为生成供界面显示的线程安全状态副本的最终结果返回给调用方。

    # ---------- vision ----------

    def _handle_order_sort_ok_locked(self) -> None:  # 处理码垛算法成功回包并从固定输出目录解析最新结果文件。
        operation = self.algorithm_operation  # 读取当前唯一算法事务，以确定无任务号回包所属的任务和目标工位。
        if operation is None or operation.get("kind") != "NEW_ORDER":  # 成功回包必须对应一笔尚未完成的new_order请求。
            raise ControllerError("收到order_sort_ok时没有未完成的new_order请求。")  # 拒绝重复、延迟或无归属的算法回包。
        task_id = str(operation["task_id"])  # 读取发送new_order前由上位机生成的任务唯一编号。
        job = self._job(task_id)  # 在订单历史中取得需要填充规划结果的任务对象。
        station = self._station(int(operation["station_id"]))  # 取得请求发起时预留的空闲工位。
        if station.plan is not None or station.state != StationState.IDLE:  # 防止算法计算期间目标工位被其他流程占用。
            raise ControllerError("码垛计算完成时目标工位已被占用。")  # 禁止把结果覆盖到正在生产的工位上下文。
        result_path = self._latest_result_file_locked(int(operation["request_started_ns"]))  # 按修改时间选取算法本次输出的最新xlsx结果。
        order_path = self._order_file_for_result_locked(result_path)  # 根据算法实际输出的结果文件名反查它本次选中的订单，而不是由上位机预判最新订单。
        job.order_path = str(order_path)  # 在算法选单确定后补写任务对应的真实订单绝对路径。
        job.order_mtime_ns = order_path.stat().st_mtime_ns  # 保存算法实际选择订单的时间戳供快照和现场追溯。
        plan = load_order_plan(str(order_path), str(result_path), task_id)  # 解析算法实际选中的订单规格、垛数和逐箱坐标。
        self._cancel_algorithm_timer_locked()  # 规划已经成功解析，取消本次算法超时定时器。
        self.algorithm_operation = None  # 清除算法在途事务，允许订单完成后再发送下一次new_order。
        self.auto_new_order_pending = False  # 本次自动或手动新订单请求已经成功受理。
        station.plan = plan  # 把完整可执行规划绑定到该工位的独立上下文。
        station.cursor = 0  # 新任务从规划中的第一只纸箱开始执行。
        station.spec_placed = {code: 0 for code in plan.specs}  # 为每个纸箱规格建立已确认码放数量计数器。
        station.pallet_placed = {str(index): 0 for index in range(1, plan.total_pallets + 1)}  # 为每个成品垛建立已确认码放数量计数器。
        station.state = StationState.WAIT_RESOURCES  # 规划完成后等待对应来料和空托盘现场到位。
        job.status = "RUNNING"  # 任务从算法计算阶段正式进入生产执行阶段。
        job.result_path = plan.result_path  # 记录实际解析的最新码垛结果绝对路径，用于恢复时做哈希校验。
        job.station_id = station.station_id  # 固化本订单与工位编号的绑定关系。
        self._log(  # 写入包含垛数和箱数的规划完成摘要。
            "订单{}码垛计算完成，分配工位{}：{}垛、{}箱。".format(  # 组织便于现场核对的中文日志。
                task_id, station.station_id, plan.total_pallets, plan.total_boxes  # 填入任务号、工位号、总垛数和总箱数。
            )  # 结束日志文本格式化调用。
        )  # 结束控制器日志调用。
        self._sync_resources_locked(station)  # 根据第一只纸箱规格请求AGV来料和第一只空托盘。

    def _handle_algorithm_failure_locked(self, reason: str) -> None:  # 统一处理算法协议、超时、断线和结果解析失败。
        operation = self.algorithm_operation  # 保存清理前的事务内容，以便找到对应任务。
        self._cancel_algorithm_timer_locked()  # 无论失败发生在哪个阶段都取消算法超时回调。
        self.algorithm_operation = None  # 清除失败事务，允许操作员修正文件后重新请求。
        self.auto_new_order_pending = False  # 本轮自动尝试已经结束，避免失败后无限重复发送。
        if operation is not None:  # 只有存在实际new_order请求时才有需要标记的任务。
            job = self._job(str(operation["task_id"]))  # 取得本次算法请求对应的订单任务。
            job.status = "FAILED"  # 将规划失败显示在订单队列中，不进入任何工位生产。
            job.error = reason  # 保存具体协议、文件或Excel校验错误供操作员处理。
            job.station_id = None  # 释放之前预留的工位，使下一次请求可以重新选择。
            self._log("订单{}码垛计算失败：{}".format(job.task_id, reason), "ERROR")  # 记录带任务号的算法失败日志。
        else:  # 无在途事务时收到陌生回包属于连接级协议错误。
            self._log("码垛算法协议错误：{}".format(reason), "ERROR")  # 记录错误但不破坏已经运行的工位。
        self._arm_blocked_retry_locked(self._blocked_signature_locked())  # 自动开单失败时等待一个固定周期再重试，避免立即连续发送。

    def _handle_detection_line_locked(self, line: str) -> None:  # 定义_handle_detection_line_locked，负责处理单箱识别结果及尺寸校验。
        operation = self.vision_operation  # 把`self.vision_operation`的结果写入当前唯一未完成的视觉请求描述（`operation`），供处理单箱识别结果及尺寸校验后续使用。
        if operation is None or operation.get("kind") != "PHOTO":  # 检查条件`operation is None or operation.get("kind") != "PHOTO"`；成立时进入该保护或业务分支。
            raise ControllerError("收到识别结果时没有未完成的拍照请求。")  # 检测到非法输入或状态时抛出异常，禁止错误流程继续。
        fields = [field.strip() for field in line.split(",")]  # 把`[field.strip() for field in line.split(",")]`的结果写入按通讯分隔符切开的协议字段列表（`fields`），供处理单箱识别结果及尺寸校验后续使用。
        if len(fields) != 9:  # 检查条件`len(fields) != 9`；成立时进入该保护或业务分支。
            raise ControllerError("识别结果必须包含9个字段。")  # 检测到非法输入或状态时抛出异常，禁止错误流程继续。
        try:  # 开始可能失败的操作，并在后续分支中统一处理异常。
            values = [float(field) for field in fields]  # 把`[float(field) for field in fields]`的结果写入当前行解析或格式化得到的一组数值（`values`），供处理单箱识别结果及尺寸校验后续使用。
        except ValueError as exc:  # 捕获指定异常，阻止错误直接终止上位机进程。
            raise ControllerError("识别结果含非数值字段。") from exc  # 检测到非法输入或状态时抛出异常，禁止错误流程继续。
        self._cancel_vision_timer_locked()  # 调用当前对象方法`_cancel_vision_timer_locked`，用于取消当前视觉定时器。
        station = self._station(int(operation["station_id"]))  # 把`self._station(int(operation["station_id"]))`的结果写入当前正在处理的独立工位上下文（`station`），供处理单箱识别结果及尺寸校验后续使用。
        target_index = int(operation["target_index"])  # 把`int(operation["target_index"])`的结果写入本次识别所对应的全局码放游标（`target_index`），供处理单箱识别结果及尺寸校验后续使用。
        prefetch = bool(operation.get("prefetch", False))  # 把`bool(operation.get("prefetch", False))`的结果写入当前箱码放期间提前取得的下一箱识别结果或预拍标志（`prefetch`），供处理单箱识别结果及尺寸校验后续使用。
        self.vision_operation = None  # 登记或清除全系统唯一的视觉在途请求，防止无工位号的识别结果串线。
        if values[0] == 0:  # 检查条件`values[0] == 0`；成立时进入该保护或业务分支。
            if any(abs(value) > 1e-9 for value in values):  # 检查条件`any(abs(value) > 1e-9 for value in values)`；成立时进入该保护或业务分支。
                raise ControllerError("未识别结果必须是9个零。")  # 检测到非法输入或状态时抛出异常，禁止错误流程继续。
            self._handle_no_detection_locked(station, target_index, prefetch)  # 调用当前对象方法`_handle_no_detection_locked`，用于累计未识别次数并触发空垛处理。
            return  # 立即结束当前函数，不再执行本函数后续语句。
        if values[0] != 1:  # 检查条件`values[0] != 1`；成立时进入该保护或业务分支。
            raise ControllerError("识别实例数只允许0或1。")  # 检测到非法输入或状态时抛出异常，禁止错误流程继续。
        station.vision_failures = 0  # 更新该工位连续未识别计数；识别成功时清零，失败时加一。
        detection = DetectionResult(  # 把`DetectionResult(`的结果写入包含抓取姿态和实测长宽的视觉识别结果（`detection`），供处理单箱识别结果及尺寸校验后续使用。
            target_index=target_index,  # 把`target_index,`的结果写入本次识别所对应的全局码放游标（`target_index`），供处理单箱识别结果及尺寸校验后续使用。
            pick_pose=tuple(values[1:7]),  # type: ignore[arg-type]；把`tuple(values[1:7]),`的结果写入代码中名为pick_pose的数据（`pick_pose`），供处理单箱识别结果及尺寸校验后续使用。
            measured_length=values[7],  # 把`values[7],`的结果写入代码中名为measured_length的数据（`measured_length`），供处理单箱识别结果及尺寸校验后续使用。
            measured_width=values[8],  # 把`values[8],`的结果写入代码中名为measured_width的数据（`measured_width`），供处理单箱识别结果及尺寸校验后续使用。
        )  # 结束当前多行参数、集合或表达式。
        if station.plan is None or target_index >= len(station.plan.placements):  # 检查条件`station.plan is None or target_index >= len(station.plan.placements)`；成立时进入该保护或业务分支。
            raise ControllerError("识别目标游标越界。")  # 检测到非法输入或状态时抛出异常，禁止错误流程继续。
        placement = station.plan.placements[target_index]  # 把`station.plan.placements[target_index]`的结果写入当前或指定游标对应的单箱码放记录（`placement`），供处理单箱识别结果及尺寸校验后续使用。
        spec = station.plan.specs[placement.spec_code]  # 把`station.plan.specs[placement.spec_code]`的结果写入订单中的一种纸箱规格及其标称尺寸（`spec`），供处理单箱识别结果及尺寸校验后续使用。
        if not self._dimensions_match(spec.length, spec.width, detection.measured_length, detection.measured_width):  # 检查条件`not self._dimensions_match(spec.length, spec.width, detection.measured_length, detection.measured_w…`；成立时进入该保护或业务分支。
            alarm = {  # 把`{`的结果写入当前工位需要显示和人工处理的报警详情（`alarm`），供处理单箱识别结果及尺寸校验后续使用。
                "code": "DIMENSION_MISMATCH",  # 声明code字段的配置值或持久化状态。
                "message": "尺寸不符：期望{}×{}，实测{}×{}".format(  # 声明message字段的配置值或持久化状态。
                    spec.length, spec.width, detection.measured_length, detection.measured_width  # 执行`spec.length, spec.width, detection.measured_length, detection.measured_width`，完成处理单箱识别结果及尺寸校验中的这一项明确操作。
                ),  # 结束当前多行参数、集合或表达式。
                "expected": [spec.length, spec.width],  # 声明expected字段的配置值或持久化状态。
                "measured": [detection.measured_length, detection.measured_width],  # 声明measured字段的配置值或持久化状态。
            }  # 结束当前多行参数、集合或表达式。
            if station.inflight_index is not None:  # 检查条件`station.inflight_index is not None`；成立时进入该保护或业务分支。
                station.pending_alarm = alarm  # 把`alarm`的结果写入代码中名为pending_alarm的数据（`station.pending_alarm`），供处理单箱识别结果及尺寸校验后续使用。
                self._log("工位{}下一箱尺寸不符，当前在途箱码放后锁定。".format(station.station_id), "ERROR")  # 调用当前对象方法`_log`，用于同时写入日志文件和界面事件队列。
            else:  # 处理前述条件均不成立时的默认分支。
                self._set_alarm_locked(station, alarm)  # 调用当前对象方法`_set_alarm_locked`，用于锁定单个工位并记录可见报警。
            return  # 立即结束当前函数，不再执行本函数后续语句。
        self._log(  # 开始调用或构造多行表达式，后续各行继续提供参数。
            "工位{}纸箱{}尺寸校验通过：{}×{}。".format(  # 开始调用或构造多行表达式，后续各行继续提供参数。
                station.station_id, placement.placement_id, detection.measured_length, detection.measured_width  # 执行`station.station_id, placement.placement_id, detection.measured_length, detection.measured_width`，完成处理单箱识别结果及尺寸校验中的这一项明确操作。
            ),  # 结束当前多行参数、集合或表达式。
            "DEBUG",
        )  # 结束当前多行参数、集合或表达式。
        if prefetch:  # PICKED触发的下一箱识别结果必须先进入缓存，不能越过当前箱的PLACED提交。
            station.prefetch = detection  # 按工位和目标游标保存下一箱已校验的抓取结果。
            if station.inflight_index is not None:  # 当前箱尚未收到PLACED时只能缓存，不能下发下一箱机器人任务。
                return  # 等待当前箱码放提交后再消费缓存。
            if target_index != station.cursor:  # 当前箱已提交后，预识别目标必须正好成为新的当前游标。
                raise ControllerError("预识别结果目标与当前码放游标不一致。")  # 拒绝过期或串线缓存。
            self._sync_resources_locked(station)  # 检查下一箱码放托盘是否已到位；Ready后由调度器消费缓存。
            return  # 资源同步和后续pump负责决定立即下发或等待换托盘。
        if target_index != station.cursor:  # 检查条件`target_index != station.cursor`；成立时进入该保护或业务分支。
            raise ControllerError("识别结果目标与当前码放游标不一致。")  # 检测到非法输入或状态时抛出异常，禁止错误流程继续。
        self._send_box_task_locked(station, detection)  # 一次性向机器人发送当前纸箱的拆垛和码垛两个位姿。

    def _handle_no_detection_locked(self, station: StationContext, target_index: int, prefetch: bool) -> None:  # 定义_handle_no_detection_locked，负责累计未识别次数并触发空垛处理。
        station.vision_failures += 1  # 将代码中名为vision_failures的数据（`station.vision_failures`）增加`1`，原地更新累计状态。
        self._log(  # 开始调用或构造多行表达式，后续各行继续提供参数。
            "工位{}视觉未识别，第{}/{}次。".format(  # 开始调用或构造多行表达式，后续各行继续提供参数。
                station.station_id, station.vision_failures, self.recognition_retry_limit  # 执行`station.station_id, station.vision_failures, self.recognition_retry_limit`，完成累计未识别次数并触发空垛处理中的这一项明确操作。
            ),  # 结束当前多行参数、集合或表达式。
            "WARNING",  # 向上一行的函数调用或集合构造继续传入`"WARNING"`。
        )  # 结束当前多行参数、集合或表达式。
        if station.vision_failures < self.recognition_retry_limit:  # 检查条件`station.vision_failures < self.recognition_retry_limit`；成立时进入该保护或业务分支。
            operation = {  # 把`{`的结果写入当前唯一未完成的视觉请求描述（`operation`），供累计未识别次数并触发空垛处理后续使用。
                "kind": "RETRY_WAIT",  # 声明kind字段的配置值或持久化状态。
                "station_id": station.station_id,  # 声明station_id字段的配置值或持久化状态。
                "target_index": target_index,  # 声明target_index字段的配置值或持久化状态。
                "prefetch": prefetch,  # 声明prefetch字段的配置值或持久化状态。
            }  # 结束当前多行参数、集合或表达式。
            self.vision_operation = operation  # 登记或清除全系统唯一的视觉在途请求，防止无工位号的识别结果串线。
            timer = threading.Timer(self.recognition_retry_delay, self._retry_photo, args=(operation.copy(),))  # 把`threading.Timer(self.recognition_retry_delay, self._retry_photo, args=(operation.copy(),))`的结果写入负责请求超时或延时重试的后台定时器（`timer`），供累计未识别次数并触发空垛处理后续使用。
            timer.daemon = True  # 把`True`的结果写入代码中名为daemon的数据（`timer.daemon`），供累计未识别次数并触发空垛处理后续使用。
            self._vision_timer = timer  # 保存或清除视觉请求/重拍延时定时器，便于取消过期回调。
            self._vision_timer_token = "retry"  # 把`"retry"`的结果写入代码中名为_vision_timer_token的数据（`self._vision_timer_token`），供累计未识别次数并触发空垛处理后续使用。
            timer.start()  # 调用`timer.start`并传入所列参数，用于累计未识别次数并触发空垛处理。
            return  # 立即结束当前函数，不再执行本函数后续语句。
        station.pending_source_empty = True  # 标记当前来料垛已判空；若机器人仍有在途箱，将在该箱提交后再换料。
        self._log("工位{}连续识别失败，当前来料垛按空垛处理。".format(station.station_id), "WARNING")  # 调用当前对象方法`_log`，用于同时写入日志文件和界面事件队列。
        if station.inflight_index is None:  # 检查条件`station.inflight_index is None`；成立时进入该保护或业务分支。
            self._release_source_for_replenish_locked(station)  # 调用当前对象方法`_release_source_for_replenish_locked`，用于释放空来料垛并准备补同规格。

    def _retry_photo(self, operation: Dict[str, Any]) -> None:  # 定义_retry_photo，负责在重试延时结束后重新发送拍照请求。
        with self.lock:  # 使用上下文管理器确保文件、锁或网络资源按时释放。
            if self.vision_operation is None or self.vision_operation.get("kind") != "RETRY_WAIT":  # 检查条件`self.vision_operation is None or self.vision_operation.get("kind") != "RETRY_WAIT"`；成立时进入该保护或业务分支。
                return  # 立即结束当前函数，不再执行本函数后续语句。
            self._vision_timer = None  # 保存或清除视觉请求/重拍延时定时器，便于取消过期回调。
            self._vision_timer_token = None  # 把`None`的结果写入代码中名为_vision_timer_token的数据（`self._vision_timer_token`），供在重试延时结束后重新发送拍照请求后续使用。
            self.vision_operation = None  # 登记或清除全系统唯一的视觉在途请求，防止无工位号的识别结果串线。
            station = self._station(int(operation["station_id"]))  # 把`self._station(int(operation["station_id"]))`的结果写入当前正在处理的独立工位上下文（`station`），供在重试延时结束后重新发送拍照请求后续使用。
            self._send_photo_locked(  # 开始调用或构造多行表达式，后续各行继续提供参数。
                station,  # 向上一行的函数调用或集合构造继续传入`station`。
                int(operation["target_index"]),  # 向上一行的函数调用或集合构造继续传入`int(operation["target_index"])`。
                bool(operation.get("prefetch", False)),  # 向上一行的函数调用或集合构造继续传入`bool(operation.get("prefetch", False))`。
            )  # 结束当前多行参数、集合或表达式。
            self._save_and_emit_locked()  # 调用当前对象方法`_save_and_emit_locked`，用于原子保存快照并通知界面刷新。

    # ---------- robot ----------

    def _handle_picked_locked(self, fields: List[str]) -> None:  # 处理抓取完成信号并在机器人自行码放期间触发下一箱预拍照。
        if len(fields) != 2:  # 简化协议只允许PICKED和工位号两个字段。
            command = self.protocol_commands["robot_picked"]  # 读取现场配置的抓取完成响应指令用于错误提示。
            raise ControllerError("{}格式应为{},station_id。".format(command, command))  # 按实际配置说明机器人正确回包格式。
        station = self._station(int(fields[1]))  # 把`self._station(int(fields[1]))`的结果写入当前正在处理的独立工位上下文（`station`），供处理抓取成功并发送码放目标后续使用。
        if station.inflight_index is not None:  # 检查条件`station.inflight_index is not None`；成立时进入该保护或业务分支。
            self._log("忽略工位{}重复PICKED。".format(station.station_id), "WARNING")  # 同一箱已进入码放阶段时幂等忽略重复抓取完成信号。
            return  # 不重复触发下一箱预拍照，避免视觉请求串线。
        if station.pending_pick is None or station.plan is None:  # 检查条件`station.pending_pick is None or station.plan is None`；成立时进入该保护或业务分支。
            raise ControllerError("工位{}没有等待确认的抓取命令。".format(station.station_id))  # 检测到非法输入或状态时抛出异常，禁止错误流程继续。
        placement = station.plan.placements[station.pending_pick.target_index]  # 取得已经随双位姿任务发给机器人的当前纸箱记录。
        self._cancel_robot_timer_locked()  # 调用当前对象方法`_cancel_robot_timer_locked`，用于取消当前机器人定时器。
        station.inflight_index = station.pending_pick.target_index  # 记录机器人当前抓取/码放中的唯一纸箱游标；置空表示夹具侧没有在途箱。
        station.pending_pick = None  # 把`None`的结果写入代码中名为pending_pick的数据（`station.pending_pick`），供处理抓取成功并发送码放目标后续使用。
        station.state = StationState.WAIT_PLACED  # 切换该工位状态，调度器和界面将据此决定是否可继续运行。
        self._arm_robot_timeout_locked(station.station_id, placement.placement_id, "等待PLACED")  # 机器人已持有完整码放位姿，只需等待其自行放置完成。
        if self._should_prefetch_locked(station) and self.vision_operation is None and self.connections["vision"]:  # 检查条件`self._should_prefetch_locked(station) and self.vision_operation is None and self.connections["visio…`；成立时进入该保护或业务分支。
            self._send_photo_locked(station, station.cursor + 1, True)  # 调用当前对象方法`_send_photo_locked`，用于向视觉发送指定工位拍照请求。

    def _handle_pick_failed_locked(self, fields: List[str]) -> None:  # 定义_handle_pick_failed_locked，负责处理机器人抓取失败报警。
        if len(fields) < 2:  # 失败扩展协议至少需要事件名和工位号。
            raise ControllerError("PICK_FAILED字段不足。")  # 检测到非法输入或状态时抛出异常，禁止错误流程继续。
        station = self._station(int(fields[1]))  # 把`self._station(int(fields[1]))`的结果写入当前正在处理的独立工位上下文（`station`），供处理机器人抓取失败报警后续使用。
        self._cancel_robot_timer_locked()  # 调用当前对象方法`_cancel_robot_timer_locked`，用于取消当前机器人定时器。
        station.pending_pick = None  # 把`None`的结果写入代码中名为pending_pick的数据（`station.pending_pick`），供处理机器人抓取失败报警后续使用。
        reason = ",".join(fields[2:]) if len(fields) > 2 else "机器人抓取失败"  # 从工位号后的第三字段开始读取可选失败原因。
        self._set_alarm_locked(station, {"code": "PICK_FAILED", "message": reason})  # 调用当前对象方法`_set_alarm_locked`，用于锁定单个工位并记录可见报警。

    def _handle_placed_locked(self, fields: List[str]) -> None:  # 定义_handle_placed_locked，负责在PLACED后幂等提交纸箱进度。
        if len(fields) != 2:  # 简化协议只允许PLACED和工位号两个字段。
            command = self.protocol_commands["robot_placed"]  # 读取现场配置的码放完成响应指令用于错误提示。
            raise ControllerError("{}格式应为{},station_id。".format(command, command))  # 按实际配置说明机器人正确回包格式。
        station = self._station(int(fields[1]))  # 把`self._station(int(fields[1]))`的结果写入当前正在处理的独立工位上下文（`station`），供在PLACED后幂等提交纸箱进度后续使用。
        if station.plan is None or station.inflight_index is None:  # 检查条件`station.plan is None or station.inflight_index is None`；成立时进入该保护或业务分支。
            self._log("忽略工位{}无在途箱的重复PLACED。".format(station.station_id), "WARNING")  # 没有在途箱时幂等忽略重复放置完成信号。
            return  # 不推进游标，确保重复PLACED不会增加完成数量。
        self._cancel_robot_timer_locked()  # 调用当前对象方法`_cancel_robot_timer_locked`，用于取消当前机器人定时器。
        index = station.inflight_index  # 把`station.inflight_index`的结果写入列表或码放规划中的零基游标（`index`），供在PLACED后幂等提交纸箱进度后续使用。
        station.inflight_index = None  # 记录机器人当前抓取/码放中的唯一纸箱游标；置空表示夹具侧没有在途箱。
        self._commit_locked(station, index)  # 调用当前对象方法`_commit_locked`，用于原子增加三个进度计数并推进游标。
        self._post_commit_locked(station)  # 调用当前对象方法`_post_commit_locked`，用于根据新游标判断换料、换托盘或继续。

    def _handle_place_failed_locked(self, fields: List[str]) -> None:  # 定义_handle_place_failed_locked，负责处理码放失败并进入人工恢复。
        if len(fields) < 2:  # 失败扩展协议至少需要事件名和工位号。
            raise ControllerError("PLACE_FAILED字段不足。")  # 检测到非法输入或状态时抛出异常，禁止错误流程继续。
        station = self._station(int(fields[1]))  # 把`self._station(int(fields[1]))`的结果写入当前正在处理的独立工位上下文（`station`），供处理码放失败并进入人工恢复后续使用。
        self._cancel_robot_timer_locked()  # 调用当前对象方法`_cancel_robot_timer_locked`，用于取消当前机器人定时器。
        reason = ",".join(fields[2:]) if len(fields) > 2 else "机器人码放失败"  # 从工位号后的第三字段开始读取可选失败原因。
        self._set_recovery_locked(station, reason)  # 调用当前对象方法`_set_recovery_locked`，用于把动作结果不确定的工位置为人工恢复。

    def _send_box_task_locked(self, station: StationContext, detection: DetectionResult) -> None:  # 一次发送工位、标称箱尺寸及抓取/过渡/码放位姿。
        if station.plan is None:  # 检查条件`station.plan is None`；成立时进入该保护或业务分支。
            raise ControllerError("工位没有任务规划。")  # 检测到非法输入或状态时抛出异常，禁止错误流程继续。
        placement = station.plan.placements[detection.target_index]  # 把`station.plan.placements[detection.target_index]`的结果写入当前或指定游标对应的单箱码放记录（`placement`），供向机器人发送当前纸箱抓取坐标后续使用。
        spec = station.plan.specs[placement.spec_code]
        weight = format(Decimal(str(spec.weight_kg)), 'f')
        if '.' in weight:
            weight = weight.rstrip('0').rstrip('.')
        # Poses use carton top-face centers. Only committed boxes on this pallet count.
        pallet_top_z = max((box.pose[2] for box in station.plan.placements[:station.cursor]
                            if box.pallet_no == placement.pallet_no), default=0.0)
        message = "{},{},{},{},{},{},{}".format(  # 24字段：原23项加当前垛已码放最高上表面Z，mm。
            station.station_id,  # 首字段直接发送工作区编号1或2，不再发送PICK或PLACE固定字符。
            ",".join(self._format_numbers((spec.length, spec.width, spec.height))),  # 2–4：原始SKU标称尺寸，mm，不随码放旋转互换。
            weight,  # 5：当前SKU单箱重量kg；0表示未知，由机器人保守处理。
            ",".join(self._format_numbers(detection.pick_pose)),  # 6–11：视觉抓取位姿。
            ",".join(self._format_numbers(placement.effective_transition_pose)),  # 12–17：过渡位姿。
            ",".join(self._format_numbers(placement.pose)),  # 18–23：最终码放位姿。
            self._format_numbers((pallet_top_z,))[0],  # 24：本箱放置前，当前垛已完成码放的最高上表面Z。
        )  # 结束当前多行参数、集合或表达式。
        if not self.connections["robot"] or not self.robot_sender(message):  # 检查条件`not self.connections["robot"] or not self.robot_sender(message)`；成立时进入该保护或业务分支。
            station.state = StationState.READY  # 切换该工位状态，调度器和界面将据此决定是否可继续运行。
            self.active_station_id = None  # 记录机器人当前服务的工位；工位阻塞后调度器才会切换。
            self._log("机器人未连接，未发送抓取、过渡与码放三位姿任务。", "ERROR")  # 明确记录新协议整条任务均未发送。
            return  # 立即结束当前函数，不再执行本函数后续语句。
        station.pending_pick = detection  # 把`detection`的结果写入代码中名为pending_pick的数据（`station.pending_pick`），供向机器人发送当前纸箱抓取坐标后续使用。
        station.prefetch = None  # 保存或清除按工位和目标游标隔离的下一箱预识别缓存。
        station.state = StationState.WAIT_PICKED  # 切换该工位状态，调度器和界面将据此决定是否可继续运行。
        self._log("上位机 -> 机器人：{}".format(message), "INFO")  # 调用当前对象方法`_log`，用于同时写入日志文件和界面事件队列。
        self._arm_robot_timeout_locked(station.station_id, placement.placement_id, "等待PICKED")  # 双位姿任务发出后首先等待机器人抓取完成信号。

    # ---------- logistics and scheduling ----------

    def _pump_locked(self) -> None:  # 定义_pump_locked，负责驱动规划队列和机器人调度继续运行。
        if self.vision_operation is not None:  # 检查条件`self.vision_operation is not None`；成立时进入该保护或业务分支。
            return  # 立即结束当前函数，不再执行本函数后续语句。
        self._schedule_robot_locked()  # 调用当前对象方法`_schedule_robot_locked`，用于选择可运行工位并启动识别。
        if self.vision_operation is not None or self._robot_action_in_progress_locked():  # 已启动拍照或机器人仍在执行当前箱时不得创建或切换其他任务。
            self._cancel_blocked_retry_locked()  # 系统已有实际工作在推进，不再保留“两个工位均阻塞”的循环检查。
            return  # 等待视觉或机器人回包再次驱动状态机。
        if self.auto_new_order_pending and self.algorithm_operation is None:  # 正常完单或阻塞调度已提出自动开启另一任务请求。
            task_id = self._start_new_order_locked(manual=False)  # 直接向算法发送开启任务指令，不预判其选择的订单。
            if task_id is not None:  # 已成功启动新算法事务时等待算法回包。
                self._cancel_blocked_retry_locked()  # 算法超时定时器已经负责本次等待，无需同时进行阻塞轮询。
                return  # 算法回包会再次调用状态机驱动。
        self._manage_blocked_stations_locked()  # 没有可执行机器人动作时处理空闲工位自动开单或300秒循环等待。

    def _robot_action_in_progress_locked(self) -> bool:  # 判断机器人是否仍绑定某工位执行拍照、抓取或码放流程。
        if self.active_station_id is None:  # 没有活动工位表示机器人当前未被业务状态机占用。
            return False  # 返回无在途机器人工作。
        state = self.stations[self.active_station_id].state  # 读取活动工位的当前状态用于判断是否仍在动作链内。
        return state in {StationState.WAIT_VISION, StationState.WAIT_PICKED, StationState.WAIT_PLACED}  # 三种等待状态都禁止常规切站和新任务抢占。

    def _manage_blocked_stations_locked(self) -> None:  # 处理当前工位阻塞后的另一工位续作、自动开单和定时循环检查。
        blocked = [station for station in self.stations.values() if station.plan is not None and station.state in self.BLOCKED_STATES]  # 收集已经分配任务但暂时无法继续的工位。
        if not blocked:  # 没有已分配任务处于阻塞状态时无需自动补充另一工位任务。
            self._cancel_blocked_retry_locked()  # 清除此前阻塞状态留下的循环检查定时器。
            return  # 保持系统空闲或等待操作员首次开启任务。
        signature = self._blocked_signature_locked()  # 记录本轮两个工位的状态组合，用于识别等待期间的状态变化。
        if self._blocked_retry_timer is not None and signature != self._blocked_wait_signature:  # 工位状态已经变化时旧等待周期不再适用。
            self._cancel_blocked_retry_locked()  # 取消旧周期并立即按新状态重新决策。
        idle = [station for station in self.stations.values() if station.state == StationState.IDLE and station.plan is None]  # 查找尚未分配订单的另一工位。
        if idle and self.auto_start_on_blocked and self.algorithm_operation is None and self._blocked_retry_timer is None:  # 当前工位阻塞且另一工位空闲时立即自动开启任务。
            self.auto_new_order_pending = True  # 记录自动开单意图，使算法断线时可在重连后继续发送。
            task_id = self._start_new_order_locked(manual=False)  # 向码垛算法自动发送配置的新任务指令。
            if task_id is not None:  # 指令发送成功后等待算法计算并给空闲工位分配规划。
                self._log("工位{}阻塞，已自动为工位{}开启任务{}。".format(blocked[0].station_id, idle[0].station_id, task_id))  # 记录自动切换准备动作。
                return  # 算法事务已有独立超时保护，无需启动阻塞轮询。
        if self.algorithm_operation is None:  # 没有算法计算可等待时，两个工位当前均没有可执行机器人任务。
            self._arm_blocked_retry_locked(signature)  # 按配置的300秒周期循环检查任一工位是否恢复Ready。

    def _start_new_order_locked(self, manual: bool) -> Optional[str]:  # 向码垛算法开启唯一任务事务，由算法自行决定选择哪份订单。
        if self.algorithm_operation is not None:  # 无任务号的order_sort_ok协议要求任一时刻最多一笔算法请求。
            if manual:  # 手动点击需要把不能执行的原因直接反馈给操作员。
                raise ControllerError("已有一笔new_order正在等待码垛算法返回。")  # 禁止重复发送导致回包无法区分。
            return None  # 自动触发时静默等待现有算法事务结束。
        idle = [station for station in self.stations.values() if station.state == StationState.IDLE]  # 只要求至少存在一个没有订单规划的空闲工位。
        if not idle:  # 两个工位都已分配订单时没有位置承接新的码垛结果。
            if manual:  # 手动请求需要直接反馈资源限制。
                raise ControllerError("两个工位都已有订单，不能开始第三个订单。")  # 阻止规划结果到达后无工位可绑定。
            return None  # 自动请求等待任一工位恢复IDLE。
        occupied = [station for station in self.stations.values() if station.plan is not None]  # 收集已经分配订单的其他工位。
        if occupied and any(station.state not in self.BLOCKED_STATES for station in occupied):  # 正在拍照、抓取或码放时不启动第二订单。
            if manual:  # 操作员点击时显示不能切换的当前原因。
                raise ControllerError("当前订单仍在机器人动作中；只有补料、换托盘、报警或清场阻塞时才能计算第二订单。")  # 保持一台机器人同一时刻只服务一个安全工位。
            return None  # 自动请求保留pending标志，待当前工位进入阻塞状态后再尝试。
        if not self.connections["algorithm"]:  # new_order只能经第三条码垛算法TCP连接发送。
            if manual:  # 手动请求在连接断开时立即给出可操作提示。
                raise ControllerError("码垛算法尚未连接，无法发送new_order。")  # 提醒操作员先检查9103端口和算法服务。
            return None  # 自动请求保留pending标志，待算法重连后由pump再次尝试。
        preferred = [station for station in idle if station.station_id == self.preferred_station_id]  # 查找操作员指定的优先工位是否仍处于空闲状态。
        station_id = (preferred[0] if preferred else min(idle, key=lambda value: value.station_id)).station_id  # 优先工位可用时使用它，否则回退到编号最小的实际空闲工位。
        task_id = self._new_task_id()  # 在算法尚未选单时生成不依赖订单文件名的本地唯一任务号。
        request_started_ns = time.time_ns()  # 记录发送时刻，用来排除output目录中的历史旧结果。
        new_order_command = self.protocol_commands["algorithm_new_order"]  # 读取现场配置的码垛算法新订单固定指令。
        if not self.algorithm_sender(new_order_command):  # 通过独立码垛算法TCP连接发送配置指定的新订单字符串。
            if manual:  # 发送失败时手动请求需要立即反馈。
                raise ControllerError("new_order发送失败，请检查码垛算法TCP连接。")  # 不创建没有真实发送过的虚假任务。
            return None  # 自动请求保留pending状态，等待下一次连接事件。
        job = TaskJob(  # 创建处于算法计算阶段的任务历史记录。
            task_id=task_id,  # 保存上位机生成的本次任务唯一编号。
            order_path="",  # 算法回包前订单未知，收到结果文件后再反查并补写真实路径。
            order_mtime_ns=0,  # 算法回包前没有可确认的订单文件时间戳。
            status="PLANNING",  # 在收到order_sort_ok并成功解析Excel前保持计算中状态。
            station_id=station_id,  # 预留算法完成后将要绑定的目标工位。
        )  # 结束任务对象构造。
        self.jobs.append(job)  # 将新任务加入可持久化的订单历史队列。
        self.algorithm_operation = {  # 建立无任务号算法回包与本地任务之间的唯一关联。
            "kind": "NEW_ORDER",  # 标记事务类型为固定目录新订单计算。
            "task_id": task_id,  # 保存回包到达后需要更新的任务编号。
            "station_id": station_id,  # 保存回包到达后需要绑定的工位编号。
            "request_started_ns": request_started_ns,  # 保存筛选本次新输出结果文件的最早时间。
            "manual": manual,  # 记录本次任务由操作员还是阻塞调度自动触发，便于失败后控制重试节拍。
        }  # 结束算法事务字典。
        self.auto_new_order_pending = False  # new_order已经成功发出，本轮自动触发无需再次执行。
        self._log("上位机 -> 码垛算法：{}（订单由算法选择，预分配工位{}）".format(new_order_command, station_id), "DEBUG")  # 记录实际发送指令并明确上位机不预判订单。
        self._arm_algorithm_timeout_locked(self.algorithm_timeout)  # 启动独立算法超时，不占用视觉拍照定时器。
        return task_id  # 把已创建任务号返回给手动界面或自动调度器。

    def _latest_result_file_locked(self, request_started_ns: int) -> Path:  # 在固定output目录中选取本次算法刚输出的最新xlsx结果。
        if not self.output_directory.is_dir():  # 结果目录必须存在且能被上位机读取。
            raise ControllerError("码垛结果目录不存在：{}".format(self.output_directory))  # 阻止使用项目旧目录中的样例结果。
        candidates = [  # 收集算法输出目录中的有效xlsx文件。
            path  # 保留候选结果的完整Path对象。
            for path in self.output_directory.glob("*.xlsx")  # 只检查固定output目录第一层。
            if path.is_file() and not path.name.startswith("~$")  # 排除Excel打开时产生的临时锁文件。
        ]  # 结束结果候选列表推导式。
        if not candidates:  # 收到order_sort_ok却没有任何结果文件属于协议异常。
            raise ControllerError("收到order_sort_ok，但output目录中没有xlsx结果文件。")  # 阻止任务带空规划进入工位。
        result = max(candidates, key=lambda path: (path.stat().st_mtime_ns, path.name))  # 严格按最新时间戳选择算法结果。
        if result.stat().st_mtime_ns + 2_000_000_000 < request_started_ns:  # 允许两秒文件系统时钟误差，但拒绝明显早于请求的历史结果。
            raise ControllerError("output目录最新结果早于本次new_order请求：{}".format(result.name))  # 要求算法确认写盘顺序和回包时机。
        return result.resolve()  # 返回规范化绝对路径供Excel解析和哈希持久化。

    def _order_file_for_result_locked(self, result_path: Path) -> Path:  # 根据算法结果文件名确定本次实际选择的订单文件。
        result_stem = result_path.stem  # 取得不含xlsx扩展名的算法结果文件名。
        if not result_stem.endswith(self.result_filename_suffix):  # 结果文件必须遵循“订单名+配置后缀”的双方约定。
            raise ControllerError(  # 构造包含实际文件名和期望后缀的可操作错误。
                "无法从结果文件{}确定订单；文件名必须以{}结尾。".format(result_path.name, self.result_filename_suffix)  # 说明现场应修正的命名规则。
            )  # 结束无法反查订单的异常构造。
        order_stem = result_stem[: -len(self.result_filename_suffix)]  # 去掉结果后缀得到算法实际选择的订单基础名称。
        order_path = (self.input_directory / "{}.xlsx".format(order_stem)).resolve()  # 按约定在固定input目录组成对应订单绝对路径。
        if not order_path.is_file():  # 订单文件必须仍然存在，才能读取规格尺寸和数量进行规划核对。
            raise ControllerError("算法结果{}对应的订单文件不存在：{}".format(result_path.name, order_path))  # 禁止在缺少原始订单时执行坐标。
        return order_path  # 返回算法实际选择且已确认存在的订单文件。

    def _schedule_robot_locked(self) -> None:  # 定义_schedule_robot_locked，负责选择可运行工位并启动识别。
        if not (self.connections["vision"] and self.connections["robot"]):  # 检查条件`not (self.connections["vision"] and self.connections["robot"])`；成立时进入该保护或业务分支。
            return  # 立即结束当前函数，不再执行本函数后续语句。
        if self.active_station_id is not None:  # 检查条件`self.active_station_id is not None`；成立时进入该保护或业务分支。
            active = self.stations[self.active_station_id]  # 把`self.stations[self.active_station_id]`的结果写入代码中名为active的数据（`active`），供选择可运行工位并启动识别后续使用。
            if active.state == StationState.READY:  # 检查条件`active.state == StationState.READY`；成立时进入该保护或业务分支。
                self._start_ready_station_locked(active)  # 优先使用PICKED期间的预识别缓存，否则向视觉发送拍照请求。
            elif active.state in {  # 前一分支未执行时再检查`active.state in {`，保证互斥处理。
                StationState.WAIT_VISION,  # 向上一行的函数调用或集合构造继续传入`StationState.WAIT_VISION`。
                StationState.WAIT_PICKED,  # 向上一行的函数调用或集合构造继续传入`StationState.WAIT_PICKED`。
                StationState.WAIT_PLACED,  # 向上一行的函数调用或集合构造继续传入`StationState.WAIT_PLACED`。
            }:  # 结束当前多行参数、集合或表达式。
                return  # 立即结束当前函数，不再执行本函数后续语句。
            else:  # 处理前述条件均不成立时的默认分支。
                self.active_station_id = None  # 记录机器人当前服务的工位；工位阻塞后调度器才会切换。
        if self.active_station_id is None:  # 检查条件`self.active_station_id is None`；成立时进入该保护或业务分支。
            candidates = [station for station in self.stations.values() if station.state == StationState.READY]  # 执行`candidates = [station for station in self.stations.values() if station.state == StationState.READY]`，完成选择可运行工位并启动识别中的这一项明确操作。
            if not candidates:  # 检查条件`not candidates`；成立时进入该保护或业务分支。
                return  # 立即结束当前函数，不再执行本函数后续语句。
            candidates.sort(key=lambda station: (station.ready_since or self.clock(), station.station_id))  # 调用`candidates.sort`并传入所列参数，用于选择可运行工位并启动识别。
            station = candidates[0]  # 把`candidates[0]`的结果写入当前正在处理的独立工位上下文（`station`），供选择可运行工位并启动识别后续使用。
            self.active_station_id = station.station_id  # 记录机器人当前服务的工位；工位阻塞后调度器才会切换。
            self._log("机器人切换至工位{}。".format(station.station_id))  # 调用当前对象方法`_log`，用于同时写入日志文件和界面事件队列。
            self._start_ready_station_locked(station)  # 使用缓存或拍照启动所选工位的下一箱任务。

    def _start_ready_station_locked(self, station: StationContext) -> None:  # 从Ready工位的缓存或新拍照结果启动下一只纸箱。
        self._cancel_blocked_retry_locked()  # 任一工位已经Ready时立即结束300秒循环等待。
        if station.prefetch is not None and station.prefetch.target_index == station.cursor:  # 检查是否已有PICKED阶段取得且对应当前游标的识别结果。
            detection = station.prefetch  # 取出下一箱已完成尺寸校验的抓取结果。
            station.prefetch = None  # 缓存只允许消费一次，防止重复下发同一箱任务。
            self._send_box_task_locked(station, detection)  # 一次性下发该箱拆垛与码垛两个位姿。
            return  # 已经启动机器人任务，无需再次拍照。
        self._send_photo_locked(station, station.cursor, False)  # 没有有效缓存时向视觉请求当前游标纸箱坐标。

    def _send_photo_locked(self, station: StationContext, target_index: int, prefetch: bool) -> None:  # 定义_send_photo_locked，负责向视觉发送指定工位拍照请求。
        if self.vision_operation is not None or station.plan is None:  # 检查条件`self.vision_operation is not None or station.plan is None`；成立时进入该保护或业务分支。
            return  # 立即结束当前函数，不再执行本函数后续语句。
        if target_index >= len(station.plan.placements):  # 检查条件`target_index >= len(station.plan.placements)`；成立时进入该保护或业务分支。
            return  # 立即结束当前函数，不再执行本函数后续语句。
        message = "{},{}".format(self.protocol_commands["vision_photo"], station.station_id)  # 使用配置的视觉拍照指令并追加动态工位号。
        if not self.vision_sender(message):  # 检查条件`not self.vision_sender(message)`；成立时进入该保护或业务分支。
            self._log("视觉未连接，拍照请求未发送。", "ERROR")  # 调用当前对象方法`_log`，用于同时写入日志文件和界面事件队列。
            if station.inflight_index is None:  # 检查条件`station.inflight_index is None`；成立时进入该保护或业务分支。
                station.state = StationState.READY  # 切换该工位状态，调度器和界面将据此决定是否可继续运行。
            return  # 立即结束当前函数，不再执行本函数后续语句。
        self.vision_operation = {  # 登记或清除全系统唯一的视觉在途请求，防止无工位号的识别结果串线。
            "kind": "PHOTO",  # 声明kind字段的配置值或持久化状态。
            "station_id": station.station_id,  # 声明station_id字段的配置值或持久化状态。
            "target_index": target_index,  # 声明target_index字段的配置值或持久化状态。
            "prefetch": prefetch,  # 声明prefetch字段的配置值或持久化状态。
        }  # 结束当前多行参数、集合或表达式。
        if station.inflight_index is None:  # 检查条件`station.inflight_index is None`；成立时进入该保护或业务分支。
            station.state = StationState.WAIT_VISION  # 切换该工位状态，调度器和界面将据此决定是否可继续运行。
        self._log("上位机 -> 视觉：{}{}".format(message, "（预拍照）" if prefetch else ""), "INFO")  # 调用当前对象方法`_log`，用于同时写入日志文件和界面事件队列。
        self._arm_vision_timeout_locked(self.vision_timeout)  # 调用当前对象方法`_arm_vision_timeout_locked`，用于启动视觉请求超时定时器。

    def _sync_resources_locked(self, station: StationContext) -> None:  # 定义_sync_resources_locked，负责使来料和成品托盘匹配当前游标。
        placement = station.current_placement  # 把`station.current_placement`的结果写入当前或指定游标对应的单箱码放记录（`placement`），供使来料和成品托盘匹配当前游标后续使用。
        if placement is None:  # 检查条件`placement is None`；成立时进入该保护或业务分支。
            self._begin_clear_station_locked(station)  # 调用当前对象方法`_begin_clear_station_locked`，用于订单完成后请求清空工位资源。
            return  # 立即结束当前函数，不再执行本函数后续语句。
        if station.source_spec != placement.spec_code:  # 检查条件`station.source_spec != placement.spec_code`；成立时进入该保护或业务分支。
            if station.source_spec is not None and not station.source_clear_pending:  # 检查条件`station.source_spec is not None and not station.source_clear_pending`；成立时进入该保护或业务分支。
                station.source_ready = False  # 记录拆垛位的来料是否已由现场确认到位。
                station.source_clear_pending = True  # 把`True`的结果写入代码中名为source_clear_pending的数据（`station.source_clear_pending`），供使来料和成品托盘匹配当前游标后续使用。
                self.agv.release_source(station.station_id, station.source_spec, "切换规格")  # 调用当前对象方法`agv`，用于使来料和成品托盘匹配当前游标。
                self._log("请求AGV运走工位{}规格{}来料。".format(station.station_id, station.source_spec))  # 调用当前对象方法`_log`，用于同时写入日志文件和界面事件队列。
            elif station.source_spec is None and not station.source_clear_pending:  # 前一分支未执行时再检查`station.source_spec is None and not station.source_clear_pending`，保证互斥处理。
                if station.requested_source_spec != placement.spec_code:  # 检查条件`station.requested_source_spec != placement.spec_code`；成立时进入该保护或业务分支。
                    station.requested_source_spec = placement.spec_code  # 把`placement.spec_code`的结果写入代码中名为requested_source_spec的数据（`station.requested_source_spec`），供使来料和成品托盘匹配当前游标后续使用。
                    self.agv.request_source(station.station_id, placement.spec_code)  # 调用当前对象方法`agv`，用于使来料和成品托盘匹配当前游标。
                    self._log("请求AGV向工位{}输送规格{}。".format(station.station_id, placement.spec_code))  # 调用当前对象方法`_log`，用于同时写入日志文件和界面事件队列。
        if station.output_pallet != placement.pallet_no:  # 检查条件`station.output_pallet != placement.pallet_no`；成立时进入该保护或业务分支。
            if station.output_pallet is not None and not station.output_clear_pending:  # 检查条件`station.output_pallet is not None and not station.output_clear_pending`；成立时进入该保护或业务分支。
                station.output_ready = False  # 记录码垛位的空托盘是否已由现场确认到位。
                station.output_clear_pending = True  # 把`True`的结果写入代码中名为output_clear_pending的数据（`station.output_clear_pending`），供使来料和成品托盘匹配当前游标后续使用。
                self.agv.release_output_pallet(station.station_id, station.output_pallet, "当前成品垛完成")  # 调用当前对象方法`agv`，用于使来料和成品托盘匹配当前游标。
                self._log("请求AGV运走工位{}第{}成品垛。".format(station.station_id, station.output_pallet))  # 调用当前对象方法`_log`，用于同时写入日志文件和界面事件队列。
            elif station.output_pallet is None and not station.output_clear_pending:  # 前一分支未执行时再检查`station.output_pallet is None and not station.output_clear_pending`，保证互斥处理。
                if station.requested_output_pallet != placement.pallet_no:  # 检查条件`station.requested_output_pallet != placement.pallet_no`；成立时进入该保护或业务分支。
                    station.requested_output_pallet = placement.pallet_no  # 把`placement.pallet_no`的结果写入代码中名为requested_output_pallet的数据（`station.requested_output_pallet`），供使来料和成品托盘匹配当前游标后续使用。
                    self.agv.request_output_pallet(station.station_id, placement.pallet_no)  # 调用当前对象方法`agv`，用于使来料和成品托盘匹配当前游标。
                    self._log("请求AGV向工位{}输送第{}垛空托盘。".format(station.station_id, placement.pallet_no))  # 调用当前对象方法`_log`，用于同时写入日志文件和界面事件队列。
        if station.resources_ready():  # 检查条件`station.resources_ready()`；成立时进入该保护或业务分支。
            station.state = StationState.READY  # 切换该工位状态，调度器和界面将据此决定是否可继续运行。
            if station.ready_since is None:  # 检查条件`station.ready_since is None`；成立时进入该保护或业务分支。
                station.ready_since = self.clock()  # 把`self.clock()`的结果写入代码中名为ready_since的数据（`station.ready_since`），供使来料和成品托盘匹配当前游标后续使用。
        else:  # 处理前述条件均不成立时的默认分支。
            station.state = StationState.WAIT_RESOURCES  # 切换该工位状态，调度器和界面将据此决定是否可继续运行。
            station.ready_since = None  # 把`None`的结果写入代码中名为ready_since的数据（`station.ready_since`），供使来料和成品托盘匹配当前游标后续使用。
            if self.active_station_id == station.station_id and station.inflight_index is None:  # 检查条件`self.active_station_id == station.station_id and station.inflight_index is None`；成立时进入该保护或业务分支。
                self.active_station_id = None  # 记录机器人当前服务的工位；工位阻塞后调度器才会切换。

    def _after_resource_event_locked(self, station: StationContext) -> None:  # 定义_after_resource_event_locked，负责在AGV模拟信号后继续状态机。
        if station.state == StationState.CLEARING or station.current_placement is None:  # 检查条件`station.state == StationState.CLEARING or station.current_placement is None`；成立时进入该保护或业务分支。
            self._begin_clear_station_locked(station)  # 调用当前对象方法`_begin_clear_station_locked`，用于订单完成后请求清空工位资源。
        else:  # 处理前述条件均不成立时的默认分支。
            self._sync_resources_locked(station)  # 调用当前对象方法`_sync_resources_locked`，用于使来料和成品托盘匹配当前游标。
        self._pump_locked()  # 调用当前对象方法`_pump_locked`，用于驱动规划队列和机器人调度继续运行。
        self._save_and_emit_locked()  # 调用当前对象方法`_save_and_emit_locked`，用于原子保存快照并通知界面刷新。

    def _release_source_for_replenish_locked(self, station: StationContext) -> None:  # 定义_release_source_for_replenish_locked，负责释放空来料垛并准备补同规格。
        station.pending_source_empty = False  # 标记当前来料垛已判空；若机器人仍有在途箱，将在该箱提交后再换料。
        station.prefetch = None  # 保存或清除按工位和目标游标隔离的下一箱预识别缓存。
        station.pending_pick = None  # 把`None`的结果写入代码中名为pending_pick的数据（`station.pending_pick`），供释放空来料垛并准备补同规格后续使用。
        if station.source_spec is not None and not station.source_clear_pending:  # 检查条件`station.source_spec is not None and not station.source_clear_pending`；成立时进入该保护或业务分支。
            station.source_ready = False  # 记录拆垛位的来料是否已由现场确认到位。
            station.source_clear_pending = True  # 把`True`的结果写入代码中名为source_clear_pending的数据（`station.source_clear_pending`），供释放空来料垛并准备补同规格后续使用。
            station.requested_source_spec = None  # 把`None`的结果写入代码中名为requested_source_spec的数据（`station.requested_source_spec`），供释放空来料垛并准备补同规格后续使用。
            self.agv.release_source(station.station_id, station.source_spec, "连续三次未识别，按空垛处理")  # 调用当前对象方法`agv`，用于释放空来料垛并准备补同规格。
            self._log("请求AGV运走工位{}空来料垛，随后补同规格。".format(station.station_id))  # 调用当前对象方法`_log`，用于同时写入日志文件和界面事件队列。
        else:  # 处理前述条件均不成立时的默认分支。
            self._sync_resources_locked(station)  # 调用当前对象方法`_sync_resources_locked`，用于使来料和成品托盘匹配当前游标。
        station.state = StationState.WAIT_RESOURCES  # 切换该工位状态，调度器和界面将据此决定是否可继续运行。
        station.ready_since = None  # 把`None`的结果写入代码中名为ready_since的数据（`station.ready_since`），供释放空来料垛并准备补同规格后续使用。
        if self.active_station_id == station.station_id:  # 检查条件`self.active_station_id == station.station_id`；成立时进入该保护或业务分支。
            self.active_station_id = None  # 记录机器人当前服务的工位；工位阻塞后调度器才会切换。

    def _begin_clear_station_locked(self, station: StationContext) -> None:  # 定义_begin_clear_station_locked，负责订单完成后请求清空工位资源。
        station.state = StationState.CLEARING  # 切换该工位状态，调度器和界面将据此决定是否可继续运行。
        station.ready_since = None  # 把`None`的结果写入代码中名为ready_since的数据（`station.ready_since`），供订单完成后请求清空工位资源后续使用。
        job = self._job(station.plan.task_id) if station.plan is not None else None  # 把`self._job(station.plan.task_id) if station.plan is not None else None`的结果写入订单队列中的任务对象（`job`），供订单完成后请求清空工位资源后续使用。
        if job is not None:  # 检查条件`job is not None`；成立时进入该保护或业务分支。
            job.status = "CLEARING"  # 把`"CLEARING"`的结果写入代码中名为status的数据（`job.status`），供订单完成后请求清空工位资源后续使用。
        if station.source_spec is not None and not station.source_clear_pending:  # 检查条件`station.source_spec is not None and not station.source_clear_pending`；成立时进入该保护或业务分支。
            station.source_ready = False  # 记录拆垛位的来料是否已由现场确认到位。
            station.source_clear_pending = True  # 把`True`的结果写入代码中名为source_clear_pending的数据（`station.source_clear_pending`），供订单完成后请求清空工位资源后续使用。
            self.agv.release_source(station.station_id, station.source_spec, "订单完成")  # 调用当前对象方法`agv`，用于订单完成后请求清空工位资源。
            self._log("订单完成，请求运走工位{}拆垛位物料。".format(station.station_id))  # 调用当前对象方法`_log`，用于同时写入日志文件和界面事件队列。
        if station.output_pallet is not None and not station.output_clear_pending:  # 检查条件`station.output_pallet is not None and not station.output_clear_pending`；成立时进入该保护或业务分支。
            station.output_ready = False  # 记录码垛位的空托盘是否已由现场确认到位。
            station.output_clear_pending = True  # 把`True`的结果写入代码中名为output_clear_pending的数据（`station.output_clear_pending`），供订单完成后请求清空工位资源后续使用。
            self.agv.release_output_pallet(station.station_id, station.output_pallet, "订单完成")  # 调用当前对象方法`agv`，用于订单完成后请求清空工位资源。
            self._log("订单完成，请求运走工位{}最后成品垛。".format(station.station_id))  # 调用当前对象方法`_log`，用于同时写入日志文件和界面事件队列。
        if (  # 检查条件`(`；成立时进入该保护或业务分支。
            station.source_spec is None  # 执行`station.source_spec is None`，完成订单完成后请求清空工位资源中的这一项明确操作。
            and station.output_pallet is None  # 整体条件还要求`station.output_pallet is None`同时成立。
            and not station.source_clear_pending  # 整体条件还要求`not station.source_clear_pending`同时成立。
            and not station.output_clear_pending  # 整体条件还要求`not station.output_clear_pending`同时成立。
        ):  # 结束当前多行参数、集合或表达式。
            self._finalize_station_locked(station)  # 调用当前对象方法`_finalize_station_locked`，用于在资源清空后结束任务并释放工位。

    def _finalize_station_locked(self, station: StationContext) -> None:  # 定义_finalize_station_locked，负责在资源清空后结束任务并释放工位。
        task_id = station.task_id  # 把`station.task_id`的结果写入一次订单任务的唯一编号（`task_id`），供在资源清空后结束任务并释放工位后续使用。
        if task_id is not None:  # 检查条件`task_id is not None`；成立时进入该保护或业务分支。
            job = self._job(task_id)  # 把`self._job(task_id)`的结果写入订单队列中的任务对象（`job`），供在资源清空后结束任务并释放工位后续使用。
            job.status = "DONE"  # 把`"DONE"`的结果写入代码中名为status的数据（`job.status`），供在资源清空后结束任务并释放工位后续使用。
            self._log("订单{}已完成，工位{}恢复空闲。".format(task_id, station.station_id))  # 调用当前对象方法`_log`，用于同时写入日志文件和界面事件队列。
        station_id = station.station_id  # 把`station.station_id`的结果写入工位编号，1对应工位1，2对应工位2（`station_id`），供在资源清空后结束任务并释放工位后续使用。
        self.stations[station_id] = StationContext(station_id)  # 把`StationContext(station_id)`的结果写入代码中名为stations[station_id]的数据（`self.stations[station_id]`），供在资源清空后结束任务并释放工位后续使用。
        if self.active_station_id == station_id:  # 检查条件`self.active_station_id == station_id`；成立时进入该保护或业务分支。
            self.active_station_id = None  # 记录机器人当前服务的工位；工位阻塞后调度器才会切换。
        self.auto_new_order_pending = True  # 按协议在本订单正常完成并清场后尝试向码垛算法发送下一条new_order。

    def _commit_locked(self, station: StationContext, index: int) -> None:  # 定义_commit_locked，负责原子增加三个进度计数并推进游标。
        if station.plan is None or index != station.cursor:  # 检查条件`station.plan is None or index != station.cursor`；成立时进入该保护或业务分支。
            raise ControllerError("码放提交游标不一致。")  # 检测到非法输入或状态时抛出异常，禁止错误流程继续。
        placement = station.plan.placements[index]  # 把`station.plan.placements[index]`的结果写入当前或指定游标对应的单箱码放记录（`placement`），供原子增加三个进度计数并推进游标后续使用。
        if placement.placement_id in station.committed_ids:  # 检查条件`placement.placement_id in station.committed_ids`；成立时进入该保护或业务分支。
            return  # 立即结束当前函数，不再执行本函数后续语句。
        station.committed_ids.append(placement.placement_id)  # 把当前结果加入集合，供后续调度、显示或校验使用。
        station.spec_placed[placement.spec_code] = station.spec_placed.get(placement.spec_code, 0) + 1  # 把`station.spec_placed.get(placement.spec_code, 0) + 1`的结果写入代码中名为spec_code]的数据（`station.spec_placed[placement.spec_code]`），供原子增加三个进度计数并推进游标后续使用。
        key = str(placement.pallet_no)  # 把`str(placement.pallet_no)`的结果写入代码中名为key的数据（`key`），供原子增加三个进度计数并推进游标后续使用。
        station.pallet_placed[key] = station.pallet_placed.get(key, 0) + 1  # 把`station.pallet_placed.get(key, 0) + 1`的结果写入代码中名为pallet_placed[key]的数据（`station.pallet_placed[key]`），供原子增加三个进度计数并推进游标后续使用。
        station.cursor += 1  # 将代码中名为cursor的数据（`station.cursor`）增加`1`，原地更新累计状态。
        self._log(  # 开始调用或构造多行表达式，后续各行继续提供参数。
            "工位{}已码放第{}/{}箱（规格{}，第{}垛）。".format(  # 开始调用或构造多行表达式，后续各行继续提供参数。
                station.station_id,
                station.cursor,
                station.plan.total_boxes,
                placement.spec_code,
                placement.pallet_no,
            )  # 结束当前多行参数、集合或表达式。
        )  # 结束当前多行参数、集合或表达式。

    def _post_commit_locked(self, station: StationContext) -> None:  # 定义_post_commit_locked，负责根据新游标判断换料、换托盘或继续。
        if station.pending_alarm is not None:  # 检查条件`station.pending_alarm is not None`；成立时进入该保护或业务分支。
            alarm = station.pending_alarm  # 把`station.pending_alarm`的结果写入当前工位需要显示和人工处理的报警详情（`alarm`），供根据新游标判断换料、换托盘或继续后续使用。
            station.pending_alarm = None  # 把`None`的结果写入代码中名为pending_alarm的数据（`station.pending_alarm`），供根据新游标判断换料、换托盘或继续后续使用。
            station.prefetch = None  # 保存或清除按工位和目标游标隔离的下一箱预识别缓存。
            self._set_alarm_locked(station, alarm)  # 调用当前对象方法`_set_alarm_locked`，用于锁定单个工位并记录可见报警。
            return  # 立即结束当前函数，不再执行本函数后续语句。
        if station.pending_source_empty:  # 检查条件`station.pending_source_empty`；成立时进入该保护或业务分支。
            self._release_source_for_replenish_locked(station)  # 调用当前对象方法`_release_source_for_replenish_locked`，用于释放空来料垛并准备补同规格。
            return  # 立即结束当前函数，不再执行本函数后续语句。
        if station.current_placement is None:  # 检查条件`station.current_placement is None`；成立时进入该保护或业务分支。
            station.prefetch = None  # 保存或清除按工位和目标游标隔离的下一箱预识别缓存。
            self._begin_clear_station_locked(station)  # 调用当前对象方法`_begin_clear_station_locked`，用于订单完成后请求清空工位资源。
            return  # 立即结束当前函数，不再执行本函数后续语句。
        if station.prefetch is not None and station.prefetch.target_index == station.cursor and station.resources_ready():  # 资源仍匹配下一箱时立即使用PICKED阶段取得的预识别结果。
            detection = station.prefetch  # 把`station.prefetch`的结果写入包含抓取姿态和实测长宽的视觉识别结果（`detection`），供根据新游标判断换料、换托盘或继续后续使用。
            station.prefetch = None  # 保存或清除按工位和目标游标隔离的下一箱预识别缓存。
            self._send_box_task_locked(station, detection)  # 向机器人一次发送下一箱的拆垛和码垛两个位姿。
            return  # 立即结束当前函数，不再执行本函数后续语句。
        if (  # 检查条件`(`；成立时进入该保护或业务分支。
            self.vision_operation is not None  # 执行`self.vision_operation is not None`，完成根据新游标判断换料、换托盘或继续中的这一项明确操作。
            and self.vision_operation.get("kind") in {"PHOTO", "RETRY_WAIT"}  # 整体条件还要求`self.vision_operation.get("kind") in {"PHOTO", "RETRY_WAIT"}`同时成立。
            and self.vision_operation.get("station_id") == station.station_id  # 整体条件还要求`self.vision_operation.get("station_id") == station.station_id`同时成立。
            and self.vision_operation.get("target_index") == station.cursor  # 整体条件还要求`self.vision_operation.get("target_index") == station.cursor`同时成立。
        ):  # 结束当前多行参数、集合或表达式。
            if station.resources_ready():  # 同一成品托盘仍可直接等待正在计算的预拍结果。
                station.state = StationState.WAIT_VISION  # 保持当前工位活动并等待视觉回包。
            else:  # 下一箱跨成品托盘时必须同时启动换托盘物流。
                self._sync_resources_locked(station)  # 请求运走当前成品垛并等待下一只空托盘，同时保留在途视觉请求。
            return  # 立即结束当前函数，不再执行本函数后续语句。
        self._sync_resources_locked(station)  # 调用当前对象方法`_sync_resources_locked`，用于使来料和成品托盘匹配当前游标。

    def _should_prefetch_locked(self, station: StationContext) -> bool:  # 判断收到PICKED后能否安全预拍同一来料规格的下一箱。
        if station.plan is None or station.inflight_index is None:  # 检查条件`station.plan is None or station.inflight_index is None`；成立时进入该保护或业务分支。
            return False  # 返回False，明确告诉调用方当前校验或就绪条件尚未满足。
        next_index = station.cursor + 1  # 把`station.cursor + 1`的结果写入当前箱提交后下一只纸箱的全局游标（`next_index`），供判断当前码放期间能否安全预拍下一箱后续使用。
        if next_index >= len(station.plan.placements):  # 检查条件`next_index >= len(station.plan.placements)`；成立时进入该保护或业务分支。
            return False  # 返回False，明确告诉调用方当前校验或就绪条件尚未满足。
        current = station.plan.placements[station.inflight_index]  # 把`station.plan.placements[station.inflight_index]`的结果写入代码中名为current的数据（`current`），供判断当前码放期间能否安全预拍下一箱后续使用。
        following = station.plan.placements[next_index]  # 把`station.plan.placements[next_index]`的结果写入代码中名为following的数据（`following`），供判断当前码放期间能否安全预拍下一箱后续使用。
        return current.spec_code == following.spec_code  # 同规格表示拆垛位来料不会移动；即使成品托盘换垛，也可先缓存下一箱抓取结果。

    # ---------- alarms, recovery, disconnects ----------

    def _set_alarm_locked(self, station: StationContext, alarm: Dict[str, Any]) -> None:  # 定义_set_alarm_locked，负责锁定单个工位并记录可见报警。
        station.alarm = dict(alarm)  # 保存该工位尚未解除的报警详情。
        station.state = StationState.ALARM  # 切换该工位状态，调度器和界面将据此决定是否可继续运行。
        station.ready_since = None  # 把`None`的结果写入代码中名为ready_since的数据（`station.ready_since`），供锁定单个工位并记录可见报警后续使用。
        station.pending_pick = None  # 把`None`的结果写入代码中名为pending_pick的数据（`station.pending_pick`），供锁定单个工位并记录可见报警后续使用。
        station.prefetch = None  # 保存或清除按工位和目标游标隔离的下一箱预识别缓存。
        if self.active_station_id == station.station_id and station.inflight_index is None:  # 检查条件`self.active_station_id == station.station_id and station.inflight_index is None`；成立时进入该保护或业务分支。
            self.active_station_id = None  # 记录机器人当前服务的工位；工位阻塞后调度器才会切换。
        self._log("工位{}报警：{}".format(station.station_id, alarm.get("message", alarm)), "ERROR")  # 调用当前对象方法`_log`，用于同时写入日志文件和界面事件队列。

    def _set_recovery_locked(self, station: StationContext, message: str) -> None:  # 定义_set_recovery_locked，负责把动作结果不确定的工位置为人工恢复。
        station.alarm = {"code": "RECOVERY_REQUIRED", "message": message}  # 保存该工位尚未解除的报警详情。
        station.state = StationState.RECOVERY_REQUIRED  # 切换该工位状态，调度器和界面将据此决定是否可继续运行。
        station.ready_since = None  # 把`None`的结果写入代码中名为ready_since的数据（`station.ready_since`），供把动作结果不确定的工位置为人工恢复后续使用。
        if self.active_station_id == station.station_id:  # 检查条件`self.active_station_id == station.station_id`；成立时进入该保护或业务分支。
            self.active_station_id = None  # 记录机器人当前服务的工位；工位阻塞后调度器才会切换。
        self._log("工位{}需要人工恢复：{}".format(station.station_id, message), "ERROR")  # 调用当前对象方法`_log`，用于同时写入日志文件和界面事件队列。

    def _handle_vision_protocol_error_locked(self, message: str) -> None:  # 定义_handle_vision_protocol_error_locked，负责隔离视觉格式错误并保护工位。
        operation = self.vision_operation  # 把`self.vision_operation`的结果写入当前唯一未完成的视觉请求描述（`operation`），供隔离视觉格式错误并保护工位后续使用。
        self._cancel_vision_timer_locked()  # 调用当前对象方法`_cancel_vision_timer_locked`，用于取消当前视觉定时器。
        self.vision_operation = None  # 登记或清除全系统唯一的视觉在途请求，防止无工位号的识别结果串线。
        if operation is not None and operation.get("kind") in {"PHOTO", "RETRY_WAIT"}:  # 检查条件`operation is not None and operation.get("kind") in {"PHOTO", "RETRY_WAIT"}`；成立时进入该保护或业务分支。
            station = self._station(int(operation["station_id"]))  # 把`self._station(int(operation["station_id"]))`的结果写入当前正在处理的独立工位上下文（`station`），供隔离视觉格式错误并保护工位后续使用。
            if station.inflight_index is not None:  # 检查条件`station.inflight_index is not None`；成立时进入该保护或业务分支。
                station.pending_alarm = {"code": "VISION_PROTOCOL", "message": message}  # 把`{"code": "VISION_PROTOCOL", "message": message}`的结果写入代码中名为pending_alarm的数据（`station.pending_alarm`），供隔离视觉格式错误并保护工位后续使用。
            else:  # 处理前述条件均不成立时的默认分支。
                self._set_alarm_locked(station, {"code": "VISION_PROTOCOL", "message": message})  # 调用当前对象方法`_set_alarm_locked`，用于锁定单个工位并记录可见报警。
        self._log("视觉协议错误：{}".format(message), "ERROR")  # 调用当前对象方法`_log`，用于同时写入日志文件和界面事件队列。

    def _handle_vision_disconnect_locked(self) -> None:  # 定义_handle_vision_disconnect_locked，负责处理视觉断线并废弃不安全缓存。
        operation = self.vision_operation  # 把`self.vision_operation`的结果写入当前唯一未完成的视觉请求描述（`operation`），供处理视觉断线并废弃不安全缓存后续使用。
        self._cancel_vision_timer_locked()  # 调用当前对象方法`_cancel_vision_timer_locked`，用于取消当前视觉定时器。
        self.vision_operation = None  # 登记或清除全系统唯一的视觉在途请求，防止无工位号的识别结果串线。
        if operation is None:  # 检查条件`operation is None`；成立时进入该保护或业务分支。
            return  # 立即结束当前函数，不再执行本函数后续语句。
        if operation.get("kind") in {"PHOTO", "RETRY_WAIT"}:  # 视觉连接现在仅可能存在拍照或延时重拍事务。
            station = self._station(int(operation["station_id"]))  # 把`self._station(int(operation["station_id"]))`的结果写入当前正在处理的独立工位上下文（`station`），供处理视觉断线并废弃不安全缓存后续使用。
            station.prefetch = None  # 保存或清除按工位和目标游标隔离的下一箱预识别缓存。
            if station.inflight_index is None:  # 检查条件`station.inflight_index is None`；成立时进入该保护或业务分支。
                self._sync_resources_locked(station)  # 调用当前对象方法`_sync_resources_locked`，用于使来料和成品托盘匹配当前游标。

    def _handle_algorithm_disconnect_locked(self) -> None:  # 处理码垛算法TCP在计算过程中断开的情况。
        if self.algorithm_operation is None:  # 没有未完成new_order时，断线只影响后续新任务。
            return  # 保留正在生产工位的状态，不做额外处理。
        self._handle_algorithm_failure_locked("码垛算法通讯中断，计算结果状态不确定，请重新发起新订单。")  # 结束不确定事务，避免自动重复计算。

    def _handle_robot_disconnect_locked(self) -> None:  # 定义_handle_robot_disconnect_locked，负责处理机器人断线和在途动作。
        self._cancel_robot_timer_locked()  # 调用当前对象方法`_cancel_robot_timer_locked`，用于取消当前机器人定时器。
        if self.active_station_id is None:  # 检查条件`self.active_station_id is None`；成立时进入该保护或业务分支。
            return  # 立即结束当前函数，不再执行本函数后续语句。
        station = self.stations[self.active_station_id]  # 把`self.stations[self.active_station_id]`的结果写入当前正在处理的独立工位上下文（`station`），供处理机器人断线和在途动作后续使用。
        if station.state in {StationState.WAIT_PICKED, StationState.WAIT_PLACED}:  # 检查条件`station.state in {StationState.WAIT_PICKED, StationState.WAIT_PLACED}`；成立时进入该保护或业务分支。
            self._set_recovery_locked(station, "机器人通讯中断，当前动作结果不确定。")  # 调用当前对象方法`_set_recovery_locked`，用于把动作结果不确定的工位置为人工恢复。
        else:  # 处理前述条件均不成立时的默认分支。
            self.active_station_id = None  # 记录机器人当前服务的工位；工位阻塞后调度器才会切换。

    # ---------- timers ----------

    def _arm_algorithm_timeout_locked(self, seconds: float) -> None:  # 为new_order到order_sort_ok之间的计算过程启动独立超时。
        self._cancel_algorithm_timer_locked()  # 创建新定时器前先取消可能残留的旧算法回调。
        token = uuid.uuid4().hex  # 生成本次算法请求唯一令牌，防止过期回调误伤后续任务。
        self._algorithm_timer_token = token  # 保存令牌供超时回调核对当前事务身份。
        timer = threading.Timer(seconds, self._on_algorithm_timeout, args=(token,))  # 创建不会阻塞Tkinter主线程的后台定时器。
        timer.daemon = True  # 将定时器设为守护线程，关闭上位机时无需等待它结束。
        self._algorithm_timer = timer  # 保存定时器引用，成功回包或断线时可主动取消。
        timer.start()  # 开始计算配置的算法超时时间。

    def _cancel_algorithm_timer_locked(self) -> None:  # 取消当前码垛算法计算超时定时器。
        if self._algorithm_timer is not None:  # 只有已创建定时器时才调用cancel。
            self._algorithm_timer.cancel()  # 阻止本次算法事务完成后仍触发旧超时回调。
        self._algorithm_timer = None  # 清除定时器对象引用。
        self._algorithm_timer_token = None  # 清除令牌，使已经排队的旧回调核对失败。

    def _on_algorithm_timeout(self, token: str) -> None:  # 在码垛算法超过配置时间未返回时结束当前规划任务。
        with self.lock:  # 与算法正常回包共用控制器锁，保证两者只会有一个提交结果。
            if token != self._algorithm_timer_token or self.algorithm_operation is None:  # 忽略已经取消或属于旧请求的超时回调。
                return  # 当前算法事务已经结束，无需改变任何状态。
            self._handle_algorithm_failure_locked("等待order_sort_ok超时")  # 把对应任务标记失败并清除算法事务。
            self._pump_locked()  # 算法失败后继续保持已有工位调度，不影响视觉和机器人生产。
            self._save_and_emit_locked()  # 持久化超时结果并刷新界面错误信息。

    def _arm_vision_timeout_locked(self, seconds: float) -> None:  # 定义_arm_vision_timeout_locked，负责启动视觉请求超时定时器。
        self._cancel_vision_timer_locked()  # 调用当前对象方法`_cancel_vision_timer_locked`，用于取消当前视觉定时器。
        token = uuid.uuid4().hex  # 把`uuid.uuid4().hex`的结果写入用于排除过期定时器回调的唯一标记（`token`），供启动视觉请求超时定时器后续使用。
        self._vision_timer_token = token  # 把`token`的结果写入代码中名为_vision_timer_token的数据（`self._vision_timer_token`），供启动视觉请求超时定时器后续使用。
        timer = threading.Timer(seconds, self._on_vision_timeout, args=(token,))  # 把`threading.Timer(seconds, self._on_vision_timeout, args=(token,))`的结果写入负责请求超时或延时重试的后台定时器（`timer`），供启动视觉请求超时定时器后续使用。
        timer.daemon = True  # 把`True`的结果写入代码中名为daemon的数据（`timer.daemon`），供启动视觉请求超时定时器后续使用。
        self._vision_timer = timer  # 保存或清除视觉请求/重拍延时定时器，便于取消过期回调。
        timer.start()  # 调用`timer.start`并传入所列参数，用于启动视觉请求超时定时器。

    def _cancel_vision_timer_locked(self) -> None:  # 定义_cancel_vision_timer_locked，负责取消当前视觉定时器。
        if self._vision_timer is not None:  # 检查条件`self._vision_timer is not None`；成立时进入该保护或业务分支。
            self._vision_timer.cancel()  # 调用当前对象方法`_vision_timer`，用于取消当前视觉定时器。
        self._vision_timer = None  # 保存或清除视觉请求/重拍延时定时器，便于取消过期回调。
        self._vision_timer_token = None  # 把`None`的结果写入代码中名为_vision_timer_token的数据（`self._vision_timer_token`），供取消当前视觉定时器后续使用。

    def _on_vision_timeout(self, token: str) -> None:  # 定义_on_vision_timeout，负责处理规划或拍照超时。
        with self.lock:  # 使用上下文管理器确保文件、锁或网络资源按时释放。
            if token != self._vision_timer_token or self.vision_operation is None:  # 检查条件`token != self._vision_timer_token or self.vision_operation is None`；成立时进入该保护或业务分支。
                return  # 立即结束当前函数，不再执行本函数后续语句。
            operation = self.vision_operation  # 把`self.vision_operation`的结果写入当前唯一未完成的视觉请求描述（`operation`），供处理规划或拍照超时后续使用。
            self._vision_timer = None  # 保存或清除视觉请求/重拍延时定时器，便于取消过期回调。
            self._vision_timer_token = None  # 把`None`的结果写入代码中名为_vision_timer_token的数据（`self._vision_timer_token`），供处理规划或拍照超时后续使用。
            self.vision_operation = None  # 登记或清除全系统唯一的视觉在途请求，防止无工位号的识别结果串线。
            if operation.get("kind") == "PHOTO":  # 视觉连接只等待纸箱拍照结果，订单规划超时已迁移到算法定时器。
                station = self._station(int(operation["station_id"]))  # 把`self._station(int(operation["station_id"]))`的结果写入当前正在处理的独立工位上下文（`station`），供处理规划或拍照超时后续使用。
                alarm = {"code": "VISION_TIMEOUT", "message": "视觉拍照结果超时"}  # 把`{"code": "VISION_TIMEOUT", "message": "视觉拍照结果超时"}`的结果写入当前工位需要显示和人工处理的报警详情（`alarm`），供处理规划或拍照超时后续使用。
                if station.inflight_index is not None:  # 检查条件`station.inflight_index is not None`；成立时进入该保护或业务分支。
                    station.pending_alarm = alarm  # 把`alarm`的结果写入代码中名为pending_alarm的数据（`station.pending_alarm`），供处理规划或拍照超时后续使用。
                else:  # 处理前述条件均不成立时的默认分支。
                    self._set_alarm_locked(station, alarm)  # 调用当前对象方法`_set_alarm_locked`，用于锁定单个工位并记录可见报警。
            self._pump_locked()  # 调用当前对象方法`_pump_locked`，用于驱动规划队列和机器人调度继续运行。
            self._save_and_emit_locked()  # 调用当前对象方法`_save_and_emit_locked`，用于原子保存快照并通知界面刷新。

    def _arm_robot_timeout_locked(self, station_id: int, placement_id: str, action: str) -> None:  # 定义_arm_robot_timeout_locked，负责启动机器人动作超时定时器。
        self._cancel_robot_timer_locked()  # 调用当前对象方法`_cancel_robot_timer_locked`，用于取消当前机器人定时器。
        token = uuid.uuid4().hex  # 把`uuid.uuid4().hex`的结果写入用于排除过期定时器回调的唯一标记（`token`），供启动机器人动作超时定时器后续使用。
        self._robot_timer_token = token  # 把`token`的结果写入代码中名为_robot_timer_token的数据（`self._robot_timer_token`），供启动机器人动作超时定时器后续使用。
        timer = threading.Timer(  # 把`threading.Timer(`的结果写入负责请求超时或延时重试的后台定时器（`timer`），供启动机器人动作超时定时器后续使用。
            self.robot_timeout,  # 向上一行的函数调用或集合构造继续传入`self.robot_timeout`。
            self._on_robot_timeout,  # 向上一行的函数调用或集合构造继续传入`self._on_robot_timeout`。
            args=(token, station_id, placement_id, action),  # 把`(token, station_id, placement_id, action),`的结果写入代码中名为args的数据（`args`），供启动机器人动作超时定时器后续使用。
        )  # 结束当前多行参数、集合或表达式。
        timer.daemon = True  # 把`True`的结果写入代码中名为daemon的数据（`timer.daemon`），供启动机器人动作超时定时器后续使用。
        self._robot_timer = timer  # 保存或清除机器人动作超时定时器，避免旧动作影响新任务。
        timer.start()  # 调用`timer.start`并传入所列参数，用于启动机器人动作超时定时器。

    def _cancel_robot_timer_locked(self) -> None:  # 定义_cancel_robot_timer_locked，负责取消当前机器人定时器。
        if self._robot_timer is not None:  # 检查条件`self._robot_timer is not None`；成立时进入该保护或业务分支。
            self._robot_timer.cancel()  # 调用当前对象方法`_robot_timer`，用于取消当前机器人定时器。
        self._robot_timer = None  # 保存或清除机器人动作超时定时器，避免旧动作影响新任务。
        self._robot_timer_token = None  # 把`None`的结果写入代码中名为_robot_timer_token的数据（`self._robot_timer_token`），供取消当前机器人定时器后续使用。

    def _on_robot_timeout(self, token: str, station_id: int, placement_id: str, action: str) -> None:  # 定义_on_robot_timeout，负责把机器人超时动作转入人工恢复。
        with self.lock:  # 使用上下文管理器确保文件、锁或网络资源按时释放。
            if token != self._robot_timer_token:  # 检查条件`token != self._robot_timer_token`；成立时进入该保护或业务分支。
                return  # 立即结束当前函数，不再执行本函数后续语句。
            self._robot_timer = None  # 保存或清除机器人动作超时定时器，避免旧动作影响新任务。
            self._robot_timer_token = None  # 把`None`的结果写入代码中名为_robot_timer_token的数据（`self._robot_timer_token`），供把机器人超时动作转入人工恢复后续使用。
            station = self._station(station_id)  # 把`self._station(station_id)`的结果写入当前正在处理的独立工位上下文（`station`），供把机器人超时动作转入人工恢复后续使用。
            self._set_recovery_locked(  # 开始调用或构造多行表达式，后续各行继续提供参数。
                station,  # 向上一行的函数调用或集合构造继续传入`station`。
                "机器人{}超时，纸箱{}动作结果不确定。".format(action, placement_id),  # 向上一行的函数调用或集合构造继续传入`"机器人{}超时，纸箱{}动作结果不确定。".format(action, placement_id)`。
            )  # 结束当前多行参数、集合或表达式。
            self._save_and_emit_locked()  # 调用当前对象方法`_save_and_emit_locked`，用于原子保存快照并通知界面刷新。

    def _blocked_signature_locked(self) -> Tuple[Tuple[int, str, bool], ...]:  # 生成两个工位当前状态的稳定签名供循环等待判重。
        return tuple(  # 返回按工位号固定排序的不可变状态组合。
            (station_id, self.stations[station_id].state.value, self.stations[station_id].plan is not None)  # 同时记录状态和是否已经分配订单。
            for station_id in sorted(self.stations)  # 始终按1、2顺序生成，避免字典顺序变化造成误判。
        )  # 结束阻塞状态签名生成表达式。

    def _arm_blocked_retry_locked(self, signature: Optional[Tuple[Tuple[int, str, bool], ...]] = None) -> None:  # 为没有可执行工作的工位状态启动固定周期检查。
        blocked_exists = any(station.plan is not None and station.state in self.BLOCKED_STATES for station in self.stations.values())  # 至少一个已分配工位阻塞时才需要循环等待。
        if not blocked_exists or any(station.state == StationState.READY for station in self.stations.values()):  # 已无阻塞任务或已有Ready工位时不应等待。
            self._cancel_blocked_retry_locked()  # 清除可能残留的旧等待定时器。
            return  # 让正常调度立即接管。
        current_signature = signature or self._blocked_signature_locked()  # 使用调用方已计算的签名或读取当前工位状态。
        if self._blocked_retry_timer is not None and self._blocked_wait_signature == current_signature:  # 相同状态已经存在有效等待周期。
            return  # 避免每次状态快照刷新都重复创建定时器。
        self._cancel_blocked_retry_locked()  # 新状态开始计时前取消旧周期。
        token = uuid.uuid4().hex  # 为本次等待生成唯一令牌，防止过期回调误触发。
        self._blocked_retry_token = token  # 保存令牌供定时回调核对。
        self._blocked_wait_signature = current_signature  # 保存开始等待时的工位状态组合。
        timer = threading.Timer(self.blocked_retry_seconds, self._on_blocked_retry, args=(token,))  # 创建默认300秒后唤醒状态机的后台定时器。
        timer.daemon = True  # 使用守护线程，程序关闭时不因长等待而阻塞退出。
        self._blocked_retry_timer = timer  # 保存定时器引用供工位Ready时立即取消。
        timer.start()  # 开始本轮固定时长等待。
        self._log("当前没有可执行工位，{}秒后循环检查；任一工位Ready时会立即继续。".format(self.blocked_retry_seconds), "WARNING")  # 向界面说明等待行为和即时唤醒规则。

    def _cancel_blocked_retry_locked(self) -> None:  # 取消两个工位阻塞循环检查并清除对应状态。
        if self._blocked_retry_timer is not None:  # 只有已创建定时器时才需要调用取消。
            self._blocked_retry_timer.cancel()  # 阻止已经不适用的等待周期继续回调。
        self._blocked_retry_timer = None  # 清除定时器引用表示当前不在阻塞等待周期。
        self._blocked_retry_token = None  # 清除令牌，使已排队的旧回调无法通过核对。
        self._blocked_wait_signature = None  # 清除旧工位状态签名，允许新阻塞状态重新计时。

    def _on_blocked_retry(self, token: str) -> None:  # 固定等待时间到达后重新检查两个工位并在仍阻塞时继续循环。
        with self.lock:  # 与现场信号、TCP回包和界面操作串行处理。
            if token != self._blocked_retry_token:  # 令牌不同表示工位已恢复或本周期已被替换。
                return  # 忽略过期定时器回调。
            self._blocked_retry_timer = None  # 当前周期已经到期，允许状态机按现状创建下一周期。
            self._blocked_retry_token = None  # 清除本周期令牌。
            self._blocked_wait_signature = None  # 清除旧签名，使本轮真正重新评估工位。
            self._log("阻塞等待周期结束，重新检查两个工位。")  # 记录每次300秒循环唤醒。
            self._pump_locked()  # 如果任一工位Ready则继续该订单，否则自动开单或再次等待。
            self._save_and_emit_locked()  # 持久化重新检查后的任务和工位状态并刷新界面。

    # ---------- snapshot and helpers ----------

    def _load_snapshot(self) -> None:  # 定义_load_snapshot，负责读取上次快照并识别异常退出任务。
        payload = self.store.load()  # 把`self.store.load()`的结果写入需要持久化、恢复或发送给界面的字典数据（`payload`），供读取上次快照并识别异常退出任务后续使用。
        if payload is None:  # 检查条件`payload is None`；成立时进入该保护或业务分支。
            return  # 立即结束当前函数，不再执行本函数后续语句。
        legacy_v2 = int(payload.get("version", 0)) == 2
        if legacy_v2:
            payload = self._migrate_v2_snapshot(payload)
            self.store.save(payload)
        if int(payload.get("version", 0)) != self.SNAPSHOT_VERSION:  # 检查条件`int(payload.get("version", 0)) != self.SNAPSHOT_VERSION`；成立时进入该保护或业务分支。
            raise ControllerError("状态快照版本不兼容。")  # 检测到非法输入或状态时抛出异常，禁止错误流程继续。
        self.legacy_migration_audit = dict(payload.get("legacy_migration_audit", {}))
        restored_preference = int(payload.get("preferred_station_id", self.preferred_station_id))  # 优先使用操作员上次保存的工位偏好，旧快照则沿用配置默认值。
        if restored_preference in (1, 2):  # 只恢复现场确实存在的合法工位编号。
            self.preferred_station_id = restored_preference  # 让程序重启后仍保持操作员最后一次选择。
        self.jobs = [TaskJob.from_dict(value) for value in payload.get("jobs", [])]  # 把`[TaskJob.from_dict(value) for value in payload.get("jobs", [])]`的结果写入代码中名为jobs的数据（`self.jobs`），供读取上次快照并识别异常退出任务后续使用。
        station_payloads = payload.get("stations", {})  # 把`payload.get("stations", {})`的结果写入代码中名为station_payloads的数据（`station_payloads`），供读取上次快照并识别异常退出任务后续使用。
        for station_id in (1, 2):  # 遍历当前集合中的每个元素，逐项完成读取上次快照并识别异常退出任务。
            raw = station_payloads.get(str(station_id))  # 把`station_payloads.get(str(station_id))`的结果写入代码中名为raw的数据（`raw`），供读取上次快照并识别异常退出任务后续使用。
            if raw is None:  # 检查条件`raw is None`；成立时进入该保护或业务分支。
                continue  # 跳过本轮剩余逻辑，继续处理下一个元素。
            station = StationContext.from_dict(raw)  # 把`StationContext.from_dict(raw)`的结果写入当前正在处理的独立工位上下文（`station`），供读取上次快照并识别异常退出任务后续使用。
            station.prefetch = None  # 保存或清除按工位和目标游标隔离的下一箱预识别缓存。
            if station.plan is not None:  # 检查条件`station.plan is not None`；成立时进入该保护或业务分支。
                station.state = StationState.RECOVERY_REQUIRED  # 切换该工位状态，调度器和界面将据此决定是否可继续运行。
                station.alarm = {  # 保存该工位尚未解除的报警详情。
                    "code": "LEGACY_PLAN_RECOVERY" if legacy_v2 else "RESTART_RECOVERY",  # 旧分垛必须显式人工确认。
                    "message": (  # 声明message字段的配置值或持久化状态。
                        "检测到V2未完成分垛，禁止自动执行；请核对旧结果完整性和现场状态后人工恢复。"
                        if legacy_v2
                        else (
                            "程序异常退出，动作结果不确定，请确认已码放或已清离。"
                            if station.pending_pick is not None or station.inflight_index is not None
                            else "程序异常退出，请核对来料、托盘和机器人夹具后继续。"
                        )
                    ),  # 结束当前多行参数、集合或表达式。
                }  # 结束当前多行参数、集合或表达式。
            self.stations[station_id] = station  # 把`station`的结果写入代码中名为stations[station_id]的数据（`self.stations[station_id]`），供读取上次快照并识别异常退出任务后续使用。
        for job in self.jobs:  # 遍历当前集合中的每个元素，逐项完成读取上次快照并识别异常退出任务。
            if job.status in {"PLANNING", "QUEUED"}:  # 算法计算中退出后无法确认new_order是否已完成，禁止自动重发。
                job.status = "FAILED"  # 将不确定的规划事务标记失败，由操作员核对固定目录后重新发起。
                job.error = "程序在等待码垛算法结果时退出，请确认文件后重新发起新订单。"  # 保存明确的恢复说明。
                job.station_id = None  # 释放尚未真正绑定规划的预留工位。
        self.auto_new_order_pending = bool(payload.get("auto_new_order_pending", False))  # 恢复订单完成后因算法断线尚未执行的自动尝试标志。
        restored_operation = payload.get("algorithm_operation")
        if isinstance(restored_operation, dict) and restored_operation.get("kind") == "ASYNC_PLAN_V3":
            self.algorithm_operation = restored_operation
            for job in self.jobs:
                if job.task_id == str(restored_operation.get("task_id")):
                    job.status = "WAIT_PLAN"
                    job.error = None
                    job.station_id = int(restored_operation["station_id"])
                    self.stations[job.station_id].state = StationState.WAIT_PLAN
        self.active_station_id = None  # 记录机器人当前服务的工位；工位阻塞后调度器才会切换。

    def _migrate_v2_snapshot(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        """迁移旧V2状态：保留完成记录，未完成分垛只允许人工恢复。"""

        migrated = dict(payload)
        scheduler = payload.get("stream_scheduler")
        scheduler = scheduler if isinstance(scheduler, dict) else {}
        scheduler_stations = scheduler.get("stations")
        if isinstance(scheduler_stations, dict):
            migrated["stations"] = scheduler_stations
        runs = [item for item in scheduler.get("runs", []) if isinstance(item, dict)]
        status_by_request = {
            str(item.get("request_id", item.get("run_id", ""))): str(item.get("status", ""))
            for item in runs
        }
        completed_records: List[Dict[str, Any]] = []
        unfinished_records: List[Dict[str, Any]] = []
        for item in runs:
            summary = {
                "run_id": str(item.get("run_id", "")),
                "request_id": str(item.get("request_id", "")),
                "status": str(item.get("status", "")),
                "pallet_count": len(item.get("chunks", [])),
            }
            (completed_records if summary["status"] == "COMPLETED" else unfinished_records).append(summary)
        jobs = []
        for raw in payload.get("jobs", []):
            if not isinstance(raw, dict):
                continue
            job = dict(raw)
            state = status_by_request.get(str(job.get("task_id", "")))
            if state == "COMPLETED":
                job.update(status="DONE", error=None, station_id=None)
            elif state:
                job.update(status="RECOVERY_REQUIRED", error="V2未完成分垛未自动迁入执行队列。")
            jobs.append(job)
        migrated["jobs"] = jobs
        migrated["version"] = self.SNAPSHOT_VERSION
        migrated["algorithm_operation"] = None
        migrated["auto_new_order_pending"] = False
        migrated["legacy_migration_audit"] = {
            "source_version": 2,
            "completed_runs": completed_records,
            "unfinished_runs": unfinished_records,
            "queued_chunks_discarded": sum(
                1
                for value in scheduler.get("chunk_status", {}).values()
                if str(value) == "READY"
            ),
        }
        migrated.pop("stream_scheduler", None)
        return migrated

    def _snapshot_locked(self, include_transient: bool = False) -> Dict[str, Any]:  # 定义_snapshot_locked，负责序列化任务、工位和临时状态。
        payload: Dict[str, Any] = {  # 把`{`的结果写入需要持久化、恢复或发送给界面的字典数据（`payload`），供序列化任务、工位和临时状态后续使用。
            "version": self.SNAPSHOT_VERSION,  # 声明version字段的配置值或持久化状态。
            "saved_at": datetime.now().isoformat(timespec="seconds"),  # 声明saved_at字段的配置值或持久化状态。
            "jobs": [job.to_dict() for job in self.jobs],  # 声明jobs字段的配置值或持久化状态。
            "stations": {str(key): station.to_dict() for key, station in self.stations.items()},  # 声明stations字段的配置值或持久化状态。
            "active_station_id": self.active_station_id,  # 声明active_station_id字段的配置值或持久化状态。
            "auto_new_order_pending": self.auto_new_order_pending,  # 持久化订单完成后等待算法重连再检查新订单的标志。
            "preferred_station_id": self.preferred_station_id,  # 持久化下一份订单的优先工位，避免重启后无故恢复为工位1。
            "algorithm_operation": self.algorithm_operation,
            "legacy_migration_audit": self.legacy_migration_audit,
        }  # 结束当前多行参数、集合或表达式。
        if include_transient:  # 检查条件`include_transient`；成立时进入该保护或业务分支。
            payload["connections"] = dict(self.connections)  # 把`dict(self.connections)`的结果写入代码中名为payload["connections"]的数据（`payload["connections"]`），供序列化任务、工位和临时状态后续使用。
            payload["vision_operation"] = self.vision_operation  # 把`self.vision_operation`的结果写入代码中名为payload["vision_operation"]的数据（`payload["vision_operation"]`），供序列化任务、工位和临时状态后续使用。
            payload["algorithm_operation"] = self.algorithm_operation  # 仅向界面显示当前new_order事务，不把无确认事务写入可恢复快照。
            payload["blocked_retry_active"] = self._blocked_retry_timer is not None  # 向界面和测试显示是否正在进行固定周期阻塞等待。
            payload["blocked_retry_seconds"] = self.blocked_retry_seconds  # 显示当前配置的循环检查间隔便于现场核对。
            payload["agv_history"] = [command.to_dict() for command in getattr(self.agv, "history", [])[-50:]]  # 把`[command.to_dict() for command in getattr(self.agv, "history", [])[-50:]]`的结果写入代码中名为payload["agv_history"]的数据（`payload["agv_history"]`），供序列化任务、工位和临时状态后续使用。
        return payload  # 将`payload`作为序列化任务、工位和临时状态的最终结果返回给调用方。

    def _save_and_emit_locked(self) -> None:  # 定义_save_and_emit_locked，负责原子保存快照并通知界面刷新。
        self.store.save(self._snapshot_locked())  # 调用当前对象方法`store`，用于原子保存快照并通知界面刷新。
        payload = self._snapshot_locked(include_transient=True)  # 把`self._snapshot_locked(include_transient=True)`的结果写入需要持久化、恢复或发送给界面的字典数据（`payload`），供原子保存快照并通知界面刷新后续使用。
        for listener in list(self.listeners):  # 遍历当前集合中的每个元素，逐项完成原子保存快照并通知界面刷新。
            try:  # 开始可能失败的操作，并在后续分支中统一处理异常。
                listener("snapshot", payload)  # 调用`listener`并传入所列参数，用于原子保存快照并通知界面刷新。
            except Exception:  # 捕获指定异常，阻止错误直接终止上位机进程。
                logging.getLogger(__name__).exception("状态监听器异常")  # 调用`logging.getLogger`并传入所列参数，用于原子保存快照并通知界面刷新。

    def _log(self, message: str, level: str = "INFO") -> None:  # 定义_log，负责同时写入日志文件和界面事件队列。
        logger = logging.getLogger("pallet_host")  # 把`logging.getLogger("pallet_host")`的结果写入代码中名为logger的数据（`logger`），供同时写入日志文件和界面事件队列后续使用。
        getattr(logger, level.lower(), logger.info)(message)  # 调用`getattr`并传入所列参数，用于同时写入日志文件和界面事件队列。
        event = {"time": datetime.now().strftime("%H:%M:%S"), "level": level, "message": message}  # 把`{"time": datetime.now().strftime("%H:%M:%S"), "level": level, "message": message}`的结果写入代码中名为event的数据（`event`），供同时写入日志文件和界面事件队列后续使用。
        for listener in list(self.listeners):  # 遍历当前集合中的每个元素，逐项完成同时写入日志文件和界面事件队列。
            try:  # 开始可能失败的操作，并在后续分支中统一处理异常。
                listener("log", event)  # 调用`listener`并传入所列参数，用于同时写入日志文件和界面事件队列。
            except Exception:  # 捕获指定异常，阻止错误直接终止上位机进程。
                logging.getLogger(__name__).exception("日志监听器异常")  # 调用`logging.getLogger`并传入所列参数，用于同时写入日志文件和界面事件队列。

    def _station(self, station_id: int) -> StationContext:  # 定义_station，负责按编号取得工位并校验编号合法性。
        if station_id not in self.stations:  # 检查条件`station_id not in self.stations`；成立时进入该保护或业务分支。
            raise ControllerError("工位号只能是1或2。")  # 检测到非法输入或状态时抛出异常，禁止错误流程继续。
        return self.stations[station_id]  # 将`self.stations[station_id]`作为按编号取得工位并校验编号合法性的最终结果返回给调用方。

    def _job(self, task_id: str) -> TaskJob:  # 定义_job，负责按任务号查找订单任务。
        for job in self.jobs:  # 遍历当前集合中的每个元素，逐项完成按任务号查找订单任务。
            if job.task_id == task_id:  # 检查条件`job.task_id == task_id`；成立时进入该保护或业务分支。
                return job  # 将`job`作为按任务号查找订单任务的最终结果返回给调用方。
        raise ControllerError("找不到任务{}。".format(task_id))  # 检测到非法输入或状态时抛出异常，禁止错误流程继续。

    def _new_task_id(self) -> str:  # 在算法尚未确定订单时为每次开启任务生成不可复用任务号。
        return "{}-{}-{}".format(  # 将`"{}-{}-{}".format(`作为为每次订单执行生成不可复用任务号的最终结果返回给调用方。
            "TASK",  # 使用中性前缀，避免任务号错误暗示上位机已经知道算法选择的订单。
            datetime.now().strftime("%Y%m%d%H%M%S"),  # 向上一行的函数调用或集合构造继续传入`datetime.now().strftime("%Y%m%d%H%M%S")`。
            uuid.uuid4().hex[:6],  # 向上一行的函数调用或集合构造继续传入`uuid.uuid4().hex[:6]`。
        )  # 结束当前多行参数、集合或表达式。

    def _dimensions_match(self, expected_length: float, expected_width: float, actual_length: float, actual_width: float) -> bool:  # 定义_dimensions_match，负责按绝对和相对容差校验长宽及旋转情况。
        def edge_matches(expected: float, actual: float) -> bool:  # 定义edge_matches，负责执行名称所描述的单一职责。
            tolerance = max(self.absolute_tolerance, expected * self.relative_tolerance)  # 把`max(self.absolute_tolerance, expected * self.relative_tolerance)`的结果写入当前边允许的最大尺寸误差（`tolerance`），供完成当前函数的既定步骤后续使用。
            return abs(expected - actual) <= tolerance  # 将`abs(expected - actual) <= tolerance`作为完成当前函数的既定步骤的最终结果返回给调用方。

        direct = edge_matches(expected_length, actual_length) and edge_matches(expected_width, actual_width)  # 把`edge_matches(expected_length, actual_length) and edge_matches(expected_width, actual_width)`的结果写入视觉长宽不交换时的尺寸匹配结果（`direct`），供按绝对和相对容差校验长宽及旋转情况后续使用。
        rotated = edge_matches(expected_length, actual_width) and edge_matches(expected_width, actual_length)  # 把`edge_matches(expected_length, actual_width) and edge_matches(expected_width, actual_length)`的结果写入视觉长宽交换后（纸箱旋转90度）的匹配结果（`rotated`），供按绝对和相对容差校验长宽及旋转情况后续使用。
        return direct or rotated  # 将`direct or rotated`作为按绝对和相对容差校验长宽及旋转情况的最终结果返回给调用方。

    @staticmethod  # 声明不依赖实例状态的工具方法。
    def _format_numbers(values: Sequence[float]) -> List[str]:  # 尺寸与坐标使用相同数值格式。
        result = []  # 把`[]`的结果写入当前函数逐步构造并最终返回的结果（`result`），供把坐标格式化为TCP协议数值文本后续使用。
        for value in values:  # 遍历当前集合中的每个元素，逐项完成把坐标格式化为TCP协议数值文本。
            if float(value).is_integer():  # 检查条件`float(value).is_integer()`；成立时进入该保护或业务分支。
                result.append(str(int(value)))  # 把当前结果加入集合，供后续调度、显示或校验使用。
            else:  # 处理前述条件均不成立时的默认分支。
                result.append("{:.6f}".format(value).rstrip("0").rstrip("."))  # 把当前结果加入集合，供后续调度、显示或校验使用。
        return result  # 将`result`作为把坐标格式化为TCP协议数值文本的最终结果返回给调用方。
