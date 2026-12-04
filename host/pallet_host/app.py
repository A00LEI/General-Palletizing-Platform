from __future__ import annotations  # 延迟解析类型注解，兼容Python 3.9中的前向类型引用。

import argparse  # 导入当前模块运行所需的标准库或第三方依赖。
import json  # 导入当前模块运行所需的标准库或第三方依赖。
import logging  # 导入当前模块运行所需的标准库或第三方依赖。
from logging.handlers import RotatingFileHandler  # 从logging.handlers导入当前模块需要的类型、函数或类。
from pathlib import Path  # 从pathlib导入当前模块需要的类型、函数或类。

from PySide6.QtWidgets import QApplication

from pallet_host.agv import SimulatedAGVAdapter  # 从pallet_host.agv导入当前模块需要的类型、函数或类。
from pallet_host.async_controller import AsyncMasterController
from pallet_host.plc_factory import create_controller
from pallet_host.persistence import JsonStateStore  # 从pallet_host.persistence导入当前模块需要的类型、函数或类。
from pallet_host.single_instance import SingleInstanceGuard  # 使用Windows命名互斥量禁止多开并在重复启动时唤醒已有窗口。
from pallet_host.qt_ui import PalletHostWindow


def load_config(path: Path) -> dict:  # 定义load_config，负责读取并校验上位机JSON配置。
    with path.open("r", encoding="utf-8") as stream:  # 使用上下文管理器确保文件、锁或网络资源按时释放。
        payload = json.load(stream)  # 把`json.load(stream)`的结果写入需要持久化、恢复或发送给界面的字典数据（`payload`），供读取并校验上位机JSON配置后续使用。
    if not isinstance(payload, dict):  # 检查条件`not isinstance(payload, dict)`；成立时进入该保护或业务分支。
        raise ValueError("配置文件根节点必须是对象。")  # 检测到非法输入或状态时抛出异常，禁止错误流程继续。
    return payload  # 将`payload`作为读取并校验上位机JSON配置的最终结果返回给调用方。


def configure_logging(base_dir: Path, config: dict) -> None:  # 定义configure_logging，负责创建可轮转的运行日志。
    log_relative = config.get("paths", {}).get("log", "runtime/pallet_host.log")  # 把`config.get("paths", {}).get("log", "runtime/pallet_host.log")`的结果写入代码中名为log_relative的数据（`log_relative`），供创建可轮转的运行日志后续使用。
    log_path = (base_dir / log_relative).resolve()  # 把`(base_dir / log_relative).resolve()`的结果写入代码中名为log_path的数据（`log_path`），供创建可轮转的运行日志后续使用。
    log_path.parent.mkdir(parents=True, exist_ok=True)  # 调用`log_path.parent.mkdir`并传入所列参数，用于创建可轮转的运行日志。
    logger = logging.getLogger("pallet_host")  # 把`logging.getLogger("pallet_host")`的结果写入代码中名为logger的数据（`logger`），供创建可轮转的运行日志后续使用。
    logger.setLevel(logging.DEBUG)  # 调用`logger.setLevel`并传入所列参数，用于创建可轮转的运行日志。
    handler = RotatingFileHandler(str(log_path), maxBytes=3 * 1024 * 1024, backupCount=3, encoding="utf-8")  # 把`RotatingFileHandler(str(log_path), maxBytes=3 * 1024 * 1024, backupCount=3, encoding="utf-8")`的结果写入代码中名为handler的数据（`handler`），供创建可轮转的运行日志后续使用。
    handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s"))  # 调用`handler.setFormatter`并传入所列参数，用于创建可轮转的运行日志。
    logger.addHandler(handler)  # 调用`logger.addHandler`并传入所列参数，用于创建可轮转的运行日志。


def main() -> int:  # 定义main，负责组装依赖并启动当前程序入口。
    parser = argparse.ArgumentParser(description="双工位纸箱码垛上位机")  # 把`argparse.ArgumentParser(description="双工位纸箱码垛上位机")`的结果写入代码中名为parser的数据（`parser`），供组装依赖并启动当前程序入口后续使用。
    parser.add_argument("--config", type=Path, default=Path(__file__).resolve().parents[1] / "config.json")
    args = parser.parse_args()  # 把`parser.parse_args()`的结果写入代码中名为args的数据（`args`），供组装依赖并启动当前程序入口后续使用。
    config_path = args.config.resolve()  # 把`args.config.resolve()`的结果写入代码中名为config_path的数据（`config_path`），供组装依赖并启动当前程序入口后续使用。
    base_dir = config_path.parent  # 把`config_path.parent`的结果写入程序文件所在目录（`base_dir`），供组装依赖并启动当前程序入口后续使用。
    config = load_config(config_path)  # 把`load_config(config_path)`的结果写入从config.json读取的运行配置（`config`），供组装依赖并启动当前程序入口后续使用。
    application = config.get("application", {})  # 读取产品标题和跨进程唯一实例名称配置。
    if not isinstance(application, dict):  # application配置必须是可以按字段读取的JSON对象。
        raise ValueError("application必须是JSON对象。")  # 阻止错误配置导致单实例保护失效。
    window_title = str(application.get("window_title", "纸箱码垛工作台"))  # 读取旧窗口查找和主界面共用的精确标题。
    instance_name = str(application.get("instance_name", "Local\\JiajiaWeilong.PalletHost"))  # 读取同一Windows登录会话内唯一的命名互斥量名称。
    instance_guard = SingleInstanceGuard(instance_name, window_title)  # 创建贯穿主窗口整个生命周期的单实例守卫。
    if not instance_guard.acquire():  # 已有同名上位机进程运行时不得继续初始化控制器和TCP连接。
        instance_guard.activate_existing_window()  # 恢复并置前此前打开的上位机窗口。
        return 0  # 第二次启动正常结束，不向客户显示错误终端或重复窗口。
    try:  # 确保配置、界面或主循环异常时也能释放Windows命名互斥量。
        configure_logging(base_dir, config)  # 调用`configure_logging`并传入所列参数，用于组装依赖并启动当前程序入口。
        state_relative = config.get("paths", {}).get("state", "runtime/state.json")  # 把`config.get("paths", {}).get("state", "runtime/state.json")`的结果写入代码中名为state_relative的数据（`state_relative`），供组装依赖并启动当前程序入口后续使用。
        viewer_status_relative = config.get("paths", {}).get(
            "viewer_status", "runtime/viewer_status.json"
        )
        controller = create_controller(
            config,  # 向上一行的函数调用或集合构造继续传入`config`。
            JsonStateStore((base_dir / state_relative).resolve()),  # 向上一行的函数调用或集合构造继续传入`JsonStateStore((base_dir / state_relative).resolve())`。
            SimulatedAGVAdapter(),  # 向上一行的函数调用或集合构造继续传入`SimulatedAGVAdapter()`。
            base_directory=base_dir,
            viewer_status_path=(base_dir / viewer_status_relative).resolve(),
        )  # 结束当前多行参数、集合或表达式。
        app = QApplication.instance() or QApplication([])
        window = PalletHostWindow(controller, config)
        window.show()
        return int(app.exec())
    finally:  # 主窗口无论正常关闭或异常退出都必须释放唯一实例资源。
        instance_guard.release()  # 允许上位机完全退出后重新启动新的唯一实例。
    return 0  # pragma: no cover


if __name__ == "__main__":  # 仅当本文件被直接运行时调用程序入口。
    raise SystemExit(main())  # 检测到非法输入或状态时抛出异常，禁止错误流程继续。
