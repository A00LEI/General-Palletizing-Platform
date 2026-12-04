from __future__ import annotations  # 延迟解析类型注解，兼容Python 3.9中的前向类型引用。

import json  # 导入当前模块运行所需的标准库或第三方依赖。
import os  # 导入当前模块运行所需的标准库或第三方依赖。
from pathlib import Path  # 从pathlib导入当前模块需要的类型、函数或类。
from typing import Any, Dict, Optional  # 从typing导入当前模块需要的类型、函数或类。


class StateStoreError(RuntimeError):  # 定义StateStoreError类，集中封装这一组相关状态和行为。
    pass  # 保留语法占位，本分支无需执行额外动作。


class JsonStateStore:  # 定义JsonStateStore类，集中封装这一组相关状态和行为。
    def __init__(self, path: Path) -> None:  # 定义__init__，负责执行名称所描述的单一职责。
        self.path = path  # 把`path`的结果写入待读取或保存的文件路径（`self.path`），供完成当前函数的既定步骤后续使用。

    def load(self) -> Optional[Dict[str, Any]]:  # 定义load，负责从磁盘读取JSON状态快照。
        if not self.path.exists():  # 检查条件`not self.path.exists()`；成立时进入该保护或业务分支。
            return None  # 将`None`作为从磁盘读取JSON状态快照的最终结果返回给调用方。
        try:  # 开始可能失败的操作，并在后续分支中统一处理异常。
            with self.path.open("r", encoding="utf-8") as stream:  # 使用上下文管理器确保文件、锁或网络资源按时释放。
                payload = json.load(stream)  # 把`json.load(stream)`的结果写入需要持久化、恢复或发送给界面的字典数据（`payload`），供从磁盘读取JSON状态快照后续使用。
        except (OSError, json.JSONDecodeError) as exc:  # 捕获指定异常，阻止错误直接终止上位机进程。
            raise StateStoreError("无法读取状态快照{}：{}".format(self.path, exc)) from exc  # 检测到非法输入或状态时抛出异常，禁止错误流程继续。
        if not isinstance(payload, dict):  # 检查条件`not isinstance(payload, dict)`；成立时进入该保护或业务分支。
            raise StateStoreError("状态快照根节点必须是对象。")  # 检测到非法输入或状态时抛出异常，禁止错误流程继续。
        return payload  # 将`payload`作为从磁盘读取JSON状态快照的最终结果返回给调用方。

    def save(self, payload: Dict[str, Any]) -> None:  # 定义save，负责通过临时文件替换原子保存状态快照。
        self.path.parent.mkdir(parents=True, exist_ok=True)  # 调用当前对象方法`path`，用于通过临时文件替换原子保存状态快照。
        temporary = self.path.with_suffix(self.path.suffix + ".tmp")  # 把`self.path.with_suffix(self.path.suffix + ".tmp")`的结果写入代码中名为temporary的数据（`temporary`），供通过临时文件替换原子保存状态快照后续使用。
        try:  # 开始可能失败的操作，并在后续分支中统一处理异常。
            with temporary.open("w", encoding="utf-8", newline="\n") as stream:  # 使用上下文管理器确保文件、锁或网络资源按时释放。
                json.dump(payload, stream, ensure_ascii=False, indent=2)  # 调用`json.dump`并传入所列参数，用于通过临时文件替换原子保存状态快照。
                stream.flush()  # 调用`stream.flush`并传入所列参数，用于通过临时文件替换原子保存状态快照。
                os.fsync(stream.fileno())  # 调用`os.fsync`并传入所列参数，用于通过临时文件替换原子保存状态快照。
            os.replace(str(temporary), str(self.path))  # 调用`os.replace`并传入所列参数，用于通过临时文件替换原子保存状态快照。
        except OSError as exc:  # 捕获指定异常，阻止错误直接终止上位机进程。
            raise StateStoreError("无法保存状态快照{}：{}".format(self.path, exc)) from exc  # 检测到非法输入或状态时抛出异常，禁止错误流程继续。
