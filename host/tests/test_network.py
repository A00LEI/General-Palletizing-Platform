from __future__ import annotations

import socket
import threading
import time
import unittest
from typing import List

from pallet_host.network import ReconnectingLineClient


class NetworkTests(unittest.TestCase):
    def test_client_sends_and_receives_without_terminator_by_default(self) -> None:
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        port = listener.getsockname()[1]
        lines: List[str] = []
        received = threading.Event()
        sent_payloads: List[bytes] = []
        stop = threading.Event()

        def server() -> None:
            connection, _ = listener.accept()
            with connection:
                sent_payloads.append(connection.recv(4096))
                connection.sendall(b"response_without_terminator")
                stop.wait(1.0)
            listener.close()

        thread = threading.Thread(target=server, daemon=True)
        thread.start()

        def on_line(line: str) -> None:
            lines.append(line)
            received.set()

        client = ReconnectingLineClient(
            "test",
            "127.0.0.1",
            port,
            on_line,
            lambda _name, _connected, _detail: None,
            reconnect_seconds=0.05,
        )
        client.start()
        deadline = time.time() + 2.0
        while not client.connected and time.time() < deadline:
            time.sleep(0.01)
        self.assertTrue(client.send("request_without_terminator\r\n"))
        self.assertTrue(received.wait(2.0))
        stop.set()
        client.stop()
        self.assertEqual(sent_payloads, [b"request_without_terminator"])
        self.assertEqual(lines, ["response_without_terminator"])

    def test_client_can_still_use_configured_line_terminator(self) -> None:
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        port = listener.getsockname()[1]
        lines: List[str] = []
        received = threading.Event()
        stop = threading.Event()

        def server() -> None:
            connection, _ = listener.accept()
            with connection:
                connection.sendall(b"first\nsecond")
                time.sleep(0.02)
                connection.sendall(b"\n")
                stop.wait(1.0)
            listener.close()

        thread = threading.Thread(target=server, daemon=True)
        thread.start()

        def on_line(line: str) -> None:
            lines.append(line)
            if len(lines) >= 2:
                received.set()

        client = ReconnectingLineClient(
            "test",
            "127.0.0.1",
            port,
            on_line,
            lambda _name, _connected, _detail: None,
            reconnect_seconds=0.05,
            message_terminator="\n",
        )
        client.start()
        self.assertTrue(received.wait(2.0))
        stop.set()
        client.stop()
        self.assertEqual(lines[:2], ["first", "second"])

    def test_client_can_use_independent_send_and_receive_terminators(self) -> None:  # 验证机器人发送分号而回包无结束符的现场协议组合。
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)  # 创建仅供本测试使用的本机TCP机器人模拟监听套接字。
        listener.bind(("127.0.0.1", 0))  # 让操作系统自动分配空闲端口，避免与现场或其他测试端口冲突。
        listener.listen(1)  # 允许上位机网络客户端建立一条测试连接。
        port = listener.getsockname()[1]  # 读取系统实际分配的端口供客户端连接。
        lines: List[str] = []  # 保存上位机解析出的机器人无结束符回包。
        received = threading.Event()  # 用事件等待网络后台线程完成回包处理。
        sent_payloads: List[bytes] = []  # 保存模拟机器人实际收到的原始字节以核对半角分号。
        stop = threading.Event()  # 控制模拟机器人保持连接直到测试断言完成。

        def server() -> None:  # 在后台线程模拟机器人接收任务并发送无结束符响应。
            connection, _ = listener.accept()  # 等待上位机TCP客户端连接到测试端口。
            with connection:  # 确保测试完成或异常时自动关闭机器人连接。
                sent_payloads.append(connection.recv(4096))  # 读取上位机双位姿任务并保存末尾分号字节。
                connection.sendall(b"PICKED,1")  # 模拟机器人返回当前仍不带任何结束符的抓取完成消息。
                stop.wait(1.0)  # 保持连接短暂存活，避免响应尚未处理就提前关闭。
            listener.close()  # 关闭测试监听端口并释放系统资源。

        thread = threading.Thread(target=server, daemon=True)  # 创建不会阻止测试进程退出的机器人后台线程。
        thread.start()  # 启动机器人模拟服务并等待上位机连接。

        def on_line(line: str) -> None:  # 接收网络客户端已经去除边界后的业务消息。
            lines.append(line)  # 保存机器人回包文本供测试结束时核对。
            received.set()  # 通知主测试线程无结束符回包已被成功解析。

        client = ReconnectingLineClient(  # 创建使用旧全局换行但被机器人独立配置覆盖的客户端。
            "robot-test",  # 使用明确连接名方便失败日志定位到机器人测试。
            "127.0.0.1",  # 连接本机临时机器人服务器。
            port,  # 使用监听套接字动态分配的端口。
            on_line,  # 把解析结果交给测试回调保存。
            lambda _name, _connected, _detail: None,  # 本测试不需要验证连接状态事件。
            reconnect_seconds=0.05,  # 使用较短重连间隔缩短测试等待时间。
            message_terminator="\n",  # 提供旧全局值以验证独立字段具有更高优先级。
            send_terminator=";",  # 要求上位机发送给机器人时追加ASCII半角分号。
            receive_terminator="",  # 要求机器人回包继续按当前无结束符方式处理。
        )  # 结束独立收发结束符客户端构造。
        client.start()  # 启动自动连接和接收后台线程。
        deadline = time.time() + 2.0  # 设置连接等待上限，避免测试异常时无限阻塞。
        while not client.connected and time.time() < deadline:  # 在限定时间内等待TCP握手完成。
            time.sleep(0.01)  # 短暂让出CPU给网络后台线程。
        task = "1,100,80,60,0,10,20,30,0,0,0,40,50,160,0,0,0,40,50,60,0,0,0,0"
        self.assertEqual(len(task.split(',')), 24)
        self.assertTrue(client.send(task))  # 发送含尺寸与三位姿的任务。
        self.assertTrue(received.wait(2.0))  # 等待无结束符PICKED回包被上位机正常交付。
        stop.set()  # 允许机器人后台线程关闭测试连接。
        client.stop()  # 停止客户端后台线程并释放套接字。
        self.assertEqual(sent_payloads, [(task + ';').encode('ascii')])  # 只追加一个ASCII分号。
        self.assertEqual(lines, ["PICKED,1"])  # 确认无结束符机器人回包没有被旧全局换行配置阻塞。


if __name__ == "__main__":
    unittest.main()
