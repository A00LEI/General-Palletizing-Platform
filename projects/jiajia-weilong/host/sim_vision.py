from __future__ import annotations  # 延迟解析类型注解，保持与主程序Python 3.9环境一致。

import argparse  # 解析模拟器监听地址和测试纸箱长宽命令行参数。
import socketserver  # 使用标准库快速建立逐连接线程化TCP服务器。
import threading  # 用互斥锁保护两个工位各自的模拟抓取序号。
from pathlib import Path  # 定位与模拟器同目录的config.json并支持命令行覆盖路径。
from typing import Dict  # 为工位序号字典和协议指令字典提供明确类型注解。

from pallet_host.protocol import command_matches, load_protocol_commands, load_protocol_commands_file  # 与上位机共用固定指令默认值、配置读取和比较逻辑。


class VisionScenario:  # 保存视觉模拟器的固定尺寸和两个工位独立计数。
    def __init__(self, length: float, width: float) -> None:  # 使用命令行给定尺寸创建模拟识别场景。
        self.lock = threading.Lock()  # 防止两个TCP处理线程同时修改工位计数。
        self.length = length  # 保存每次识别返回的模拟纸箱长度。
        self.width = width  # 保存每次识别返回的模拟纸箱宽度。
        self.index: Dict[int, int] = {1: 0, 2: 0}  # 分别记录工位1和工位2已经返回过的箱数。

    def detect(self, station_id: int) -> str:  # 为指定拆垛工位生成一条九字段视觉识别结果。
        with self.lock:  # 串行更新该工位模拟识别序号。
            index = self.index[station_id]  # 读取当前工位本次识别使用的零基序号。
            self.index[station_id] = index + 1  # 为下一次拍照请求推进模拟序号。
        x = 100 + index * 5  # 让每次模拟抓取X坐标略有变化，方便观察循环是否推进。
        return "1,{},{},300,180,0,0,{},{}".format(x, 200, self.length, self.width)  # 返回实例数、六维抓取坐标及实测长宽。


SCENARIO = VisionScenario(550.0, 270.0)  # 创建默认符合样例订单O006规格的全局模拟场景。


class VisionHandler(socketserver.StreamRequestHandler):  # 按无结束符临时协议处理一条上位机视觉TCP连接。
    commands = load_protocol_commands({})  # 在直接导入处理器时使用默认协议，main启动时由config.json覆盖。

    def handle(self) -> None:  # 持续读取d,1或d,2并返回不带结束符的识别结果。
        print("视觉模拟器：上位机已连接 {}".format(self.client_address), flush=True)  # 在终端显示新连接来源。
        while True:  # 在客户端保持连接期间持续接收没有结束符的原始TCP消息。
            raw = self.request.recv(4096)  # 读取上位机本次发送的数据块，并按临时约定将一次recv视为一条消息。
            if not raw:  # 收到空字节表示上位机已经关闭当前连接。
                break  # 结束本连接处理线程，等待上位机后续重新连接。
            line = raw.decode("utf-8").rstrip("\r\n").strip()  # 解码UTF-8文本，并兼容清理对端误带的旧结束符。
            if not line:  # 忽略没有实际协议内容的空消息。
                continue  # 继续等待下一条有效视觉指令。
            print("上位机 -> 视觉模拟器：{}".format(line), flush=True)  # 输出收到的原始指令便于联调。
            fields = [field.strip() for field in line.split(",")]  # 拆分配置指令字段和动态工位号字段。
            if len(fields) == 2 and command_matches(fields[0], self.commands["vision_photo"]) and fields[1] in {"1", "2"}:  # 按配置接受工位1或2的拆垛拍照指令。
                response = SCENARIO.detect(int(fields[1]))  # 根据第二字段的工位号生成对应识别结果。
            else:  # 规划协议已经迁移到码垛算法连接，其他消息均视为错误。
                response = "{}|未知指令{}".format(self.commands["vision_error"], line)  # 使用配置的视觉错误指令返回联调说明。
            self.request.sendall(response.encode("utf-8"))  # 直接发送视觉结果本身，末尾不追加CR、LF或其他特殊字符。
            print("视觉模拟器 -> 上位机：{}".format(response), flush=True)  # 在终端显示已发送结果。


class Server(socketserver.ThreadingTCPServer):  # 允许重复启动并支持多连接线程的视觉TCP服务器。
    allow_reuse_address = True  # 进程刚退出时允许立即重新绑定同一监听端口。
    daemon_threads = True  # 主服务器结束时不等待客户端处理线程。


def main() -> int:  # 解析参数、创建场景并启动视觉模拟器监听。
    global SCENARIO  # 更新连接处理器读取的全局模拟场景实例。
    parser = argparse.ArgumentParser(description="视觉识别TCP模拟器")  # 创建模拟器命令行参数解析器。
    parser.add_argument("--host", default="127.0.0.1")  # 配置监听IP，默认仅本机可访问。
    parser.add_argument("--port", type=int, default=9101)  # 配置视觉监听端口，默认与config.json一致。
    parser.add_argument("--length", type=float, default=550.0)  # 配置模拟视觉返回的纸箱长度。
    parser.add_argument("--width", type=float, default=270.0)  # 配置模拟视觉返回的纸箱宽度。
    parser.add_argument("--config", type=Path, default=Path(__file__).with_name("config.json"))  # 指定与上位机共用的固定协议指令配置文件。
    args = parser.parse_args()  # 读取操作员实际传入的命令行参数。
    SCENARIO = VisionScenario(args.length, args.width)  # 用指定尺寸替换默认模拟场景。
    VisionHandler.commands = load_protocol_commands_file(args.config.resolve())  # 让视觉模拟器与上位机使用完全相同的自定义指令。
    with Server((args.host, args.port), VisionHandler) as server:  # 绑定端口并确保退出时自动关闭服务器套接字。
        print("视觉模拟器监听 {}:{}，返回尺寸{}×{}".format(args.host, args.port, args.length, args.width), flush=True)  # 显示当前联调配置。
        server.serve_forever()  # 持续接受上位机连接直到操作员结束进程。
    return 0  # 正常退出时向操作系统返回成功状态码。


if __name__ == "__main__":  # 仅在直接运行本文件时启动视觉模拟器。
    raise SystemExit(main())  # 执行入口函数并把返回值作为进程退出码。
