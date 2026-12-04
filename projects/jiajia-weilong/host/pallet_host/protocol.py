from __future__ import annotations  # 延迟解析类型注解，兼容项目指定的Python 3.9运行环境。

import json  # 读取三个联调模拟器共用的JSON配置文件。
from pathlib import Path  # 使用Path安全处理包含中文的配置文件路径。
from typing import Any, Dict  # 为配置对象和指令字典提供明确类型注解。


DEFAULT_PROTOCOL_COMMANDS: Dict[str, str] = {  # 定义未配置时仍与当前现场协议完全一致的默认指令。
    "algorithm_new_order": "new_order",  # 上位机通知码垛算法读取一份新订单的指令。
    "algorithm_success": "order_sort_ok",  # 码垛算法通知上位机计算成功的指令。
    "algorithm_failure": "order_sort_fail",  # 码垛算法通知上位机计算失败的指令前缀。
    "vision_photo": "d",  # 上位机请求视觉对指定工位拍照计算的指令字段。
    "vision_error": "VISION_ERROR",  # 视觉模拟器返回未知指令时使用的错误字段。
    "robot_ready": "READY",  # 机器人通知上位机已经就绪的指令字段。
    "robot_picked": "PICKED",  # 机器人通知上位机抓取完成的指令字段。
    "robot_pick_failed": "PICK_FAILED",  # 机器人通知上位机抓取失败的指令字段。
    "robot_placed": "PLACED",  # 机器人通知上位机码放完成的指令字段。
    "robot_place_failed": "PLACE_FAILED",  # 机器人通知上位机码放失败的指令字段。
}  # 结束默认协议指令字典。

ALGORITHM_FAILURE_MESSAGES: Dict[str, str] = {
    "no_order": "订单目录中没有可用的订单文件",
    "no_new_order": "当前没有未处理的新订单",
    "invalid_format": "订单文件无法读取或格式不符合约定",
    "result_locked": "码垛结果文件正被其他程序占用",
    "file_unstable": "订单文件仍在复制或写入，暂时无法处理",
    "order_changed": "订单在码垛计算期间被修改",
    "optimize_error": "订单参数、几何约束或码垛优化计算失败",
    "export_error": "码垛结果文件或完成记录写入失败",
    "input_error": "订单输入目录不存在或无法访问",
    "unknown_command": "码垛程序无法识别上位机指令",
    "internal_error": "码垛程序发生未分类内部异常",
}


def algorithm_failure_message(reason: str) -> str:
    """把稳定原因码转换为操作员可读报警，同时保留原因码便于追溯。"""
    normalized = reason.strip()
    message = ALGORITHM_FAILURE_MESSAGES.get(normalized.casefold())
    if message is None:
        return normalized or "码垛算法返回计算失败"
    return "{}（{}）".format(message, normalized.casefold())


def load_protocol_commands(config: Dict[str, Any]) -> Dict[str, str]:  # 从完整上位机配置中读取、补齐并校验固定协议指令。
    configured = config.get("protocol_commands", {})  # 读取可由现场修改的协议指令配置段。
    if not isinstance(configured, dict):  # 协议配置必须是由名称到字符串组成的JSON对象。
        raise ValueError("protocol_commands必须是JSON对象。")  # 阻止错误配置导致三方使用不可预测的指令。
    commands: Dict[str, str] = {}  # 创建经过清理和校验后提供给控制器或模拟器的指令字典。
    for key, default in DEFAULT_PROTOCOL_COMMANDS.items():  # 逐项加载全部受支持的固定交互指令。
        raw_value = configured.get(key, default)  # 对未显式配置的字段使用向后兼容默认值。
        if not isinstance(raw_value, str):  # 每条通讯指令必须是可以直接UTF-8编码的文本。
            raise ValueError("协议指令{}必须是字符串。".format(key))  # 给出具体错误键名方便现场修改配置。
        value = raw_value.strip()  # 清除配置值首尾误输入的普通空白。
        if not value:  # 空指令无法与动态坐标字段组成可识别协议。
            raise ValueError("协议指令{}不能为空。".format(key))  # 在程序启动阶段拒绝空固定指令。
        if any(character in value for character in (",", "|", "\r", "\n")):  # 指令字段不得包含当前协议分隔符或已经停用的结束符。
            raise ValueError("协议指令{}不能包含逗号、竖线、CR或LF。".format(key))  # 防止自定义字符破坏字段解析和无结束符约定。
        commands[key] = value  # 保存校验通过并保持操作员原始大小写的指令文本。
    _validate_unique_group(commands, "algorithm", ("algorithm_new_order", "algorithm_success", "algorithm_failure"))  # 确保算法连接上的三条指令不会互相混淆。
    _validate_unique_group(commands, "vision", ("vision_photo", "vision_error"))  # 确保视觉请求和错误字段在忽略大小写时仍不同。
    _validate_unique_group(  # 开始校验机器人连接内所有请求和响应指令的唯一性。
        commands,  # 传入已经加载完成的全部协议指令。
        "robot",  # 在异常信息中说明冲突来自机器人协议组。
        ("robot_ready", "robot_picked", "robot_pick_failed", "robot_placed", "robot_place_failed"),  # 新协议的任务下发以工位号开头，只有机器人响应仍使用固定指令。
    )  # 结束机器人指令唯一性校验调用。
    return commands  # 返回可直接由主控和模拟器共同使用的完整指令字典。


def load_protocol_commands_file(path: Path) -> Dict[str, str]:  # 从指定config.json加载模拟器需要的同一套协议指令。
    with path.open("r", encoding="utf-8") as stream:  # 使用UTF-8读取包含中文路径和说明的配置文件。
        config = json.load(stream)  # 把JSON文本解析为与主程序一致的配置对象。
    if not isinstance(config, dict):  # 配置文件根节点必须是JSON对象才能读取protocol_commands。
        raise ValueError("配置文件根节点必须是对象。")  # 在模拟器启动时清楚报告错误配置。
    return load_protocol_commands(config)  # 复用统一默认值和校验逻辑，避免主程序与模拟器解释不一致。


def command_matches(actual: str, expected: str) -> bool:  # 判断收到的指令与配置指令是否匹配并保留原有大小写兼容能力。
    return actual.strip().casefold() == expected.strip().casefold()  # 使用Unicode大小写折叠比较英文或中文自定义指令。


def _validate_unique_group(commands: Dict[str, str], group_name: str, keys: tuple[str, ...]) -> None:  # 校验同一TCP连接上的固定指令在忽略大小写后互不重复。
    normalized = [commands[key].casefold() for key in keys]  # 生成与实际回包比较方式一致的大小写折叠结果。
    if len(set(normalized)) != len(normalized):  # 重复指令会使接收方无法确定应进入哪个业务分支。
        raise ValueError("{}协议中的固定指令不能重复。".format(group_name))  # 阻止带歧义的协议配置进入运行状态。
