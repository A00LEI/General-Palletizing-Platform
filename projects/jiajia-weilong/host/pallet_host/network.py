from __future__ import annotations  # 延迟解析类型注解，兼容Python 3.9中的前向类型引用。

import socket  # 导入当前模块运行所需的标准库或第三方依赖。
import threading  # 导入当前模块运行所需的标准库或第三方依赖。
import time  # 导入当前模块运行所需的标准库或第三方依赖。
from typing import Callable, Optional  # 从typing导入当前模块需要的类型、函数或类。


class ReconnectingLineClient:  # 定义ReconnectingLineClient类，集中封装这一组相关状态和行为。
    """UTF-8 TCP客户端，支持独立收发结束符、旧全局结束符和自动重连。"""  # 说明发送与接收可以使用不同边界，同时兼容原message_terminator参数。

    def __init__(  # 定义__init__，负责执行名称所描述的单一职责。
        self,  # 向上一行的函数调用或集合构造继续传入`self`。
        name: str,  # 参数`name`：连接、线程或配置项的显示名称；类型为`str`。
        host: str,  # 参数`host`：TCP服务器IP地址或主机名；类型为`str`。
        port: int,  # 参数`port`：TCP服务器端口号；类型为`int`。
        line_callback: Callable[[str], None],  # 参数`line_callback`：代码中名为line_callback的数据；类型为`Callable[[str], None]`。
        status_callback: Callable[[str, bool, str], None],  # 参数`status_callback`：代码中名为status_callback的数据；类型为`Callable[[str, bool, str], None]`。
        reconnect_seconds: float = 2.0,  # 把`2.0,`的结果写入代码中名为reconnect_seconds的数据（`reconnect_seconds`），供完成当前函数的既定步骤后续使用。
        message_terminator: str = "",  # 保留旧版全局结束符参数，未单独配置收发结束符时继续作为默认值。
        send_terminator: Optional[str] = None,  # 单独配置上位机发送消息追加的结束符；None表示回退旧全局值，空字符串表示不追加。
        receive_terminator: Optional[str] = None,  # 单独配置上位机接收消息等待的结束符；None表示回退旧全局值，空字符串表示按单次recv处理。
        auto_reconnect: bool = True,
    ) -> None:  # 结束当前多行参数、集合或表达式。
        self.name = name  # 把`name`的结果写入连接、线程或配置项的显示名称（`self.name`），供完成当前函数的既定步骤后续使用。
        self.auto_reconnect = auto_reconnect
        self.host = host  # 把`host`的结果写入TCP服务器IP地址或主机名（`self.host`），供完成当前函数的既定步骤后续使用。
        self.port = int(port)  # 把`int(port)`的结果写入TCP服务器端口号（`self.port`），供完成当前函数的既定步骤后续使用。
        self.line_callback = line_callback  # 把`line_callback`的结果写入代码中名为line_callback的数据（`self.line_callback`），供完成当前函数的既定步骤后续使用。
        self.status_callback = status_callback  # 把`status_callback`的结果写入代码中名为status_callback的数据（`self.status_callback`），供完成当前函数的既定步骤后续使用。
        self.reconnect_seconds = reconnect_seconds  # 把`reconnect_seconds`的结果写入代码中名为reconnect_seconds的数据（`self.reconnect_seconds`），供完成当前函数的既定步骤后续使用。
        resolved_send_terminator = message_terminator if send_terminator is None else send_terminator  # 优先使用本连接发送结束符，字段缺失时回退旧全局配置。
        resolved_receive_terminator = message_terminator if receive_terminator is None else receive_terminator  # 优先使用本连接接收结束符，字段缺失时回退旧全局配置。
        self.message_terminator = message_terminator.encode("utf-8")  # 保留旧属性供既有外部代码读取，不再用于决定独立收发行为。
        self.send_terminator = resolved_send_terminator.encode("utf-8")  # 预先编码发送结束符，避免每次发送时重复做UTF-8转换。
        self.receive_terminator = resolved_receive_terminator.encode("utf-8")  # 预先编码接收结束符，空字节串代表按一次recv处理一条消息。
        self._stop = threading.Event()  # 把`threading.Event()`的结果写入代码中名为_stop的数据（`self._stop`），供完成当前函数的既定步骤后续使用。
        self._socket_lock = threading.Lock()  # 把`threading.Lock()`的结果写入代码中名为_socket_lock的数据（`self._socket_lock`），供完成当前函数的既定步骤后续使用。
        self._socket: Optional[socket.socket] = None  # 把`None`的结果写入代码中名为_socket的数据（`self._socket`），供完成当前函数的既定步骤后续使用。
        self._connected = False  # 把`False`的结果写入代码中名为_connected的数据（`self._connected`），供完成当前函数的既定步骤后续使用。
        self._thread: Optional[threading.Thread] = None  # 把`None`的结果写入代码中名为_thread的数据（`self._thread`），供完成当前函数的既定步骤后续使用。

    @property  # 把下方只读方法暴露为属性，便于界面和控制逻辑读取。
    def connected(self) -> bool:  # 定义connected，负责执行名称所描述的单一职责。
        return self._connected  # 将`self._connected`作为完成当前函数的既定步骤的最终结果返回给调用方。

    def start(self) -> None:  # 定义start，负责启动TCP客户端后台线程。
        if self._thread is not None and self._thread.is_alive():  # 检查条件`self._thread is not None and self._thread.is_alive()`；成立时进入该保护或业务分支。
            return  # 立即结束当前函数，不再执行本函数后续语句。
        self._stop.clear()  # 调用当前对象方法`_stop`，用于启动TCP客户端后台线程。
        self._thread = threading.Thread(target=self._run, name="{}-tcp".format(self.name), daemon=True)  # 把`threading.Thread(target=self._run, name="{}-tcp".format(self.name), daemon=True)`的结果写入代码中名为_thread的数据（`self._thread`），供启动TCP客户端后台线程后续使用。
        self._thread.start()  # 调用当前对象方法`_thread`，用于启动TCP客户端后台线程。

    def stop(self) -> None:  # 定义stop，负责停止TCP客户端并等待后台线程退出。
        self._stop.set()  # 调用当前对象方法`_stop`，用于停止TCP客户端并等待后台线程退出。
        self.reconnect()  # 调用当前对象方法`reconnect`，用于主动关闭现有套接字以触发重连。
        if self._thread is not None:  # 检查条件`self._thread is not None`；成立时进入该保护或业务分支。
            self._thread.join(timeout=2.0)  # 调用当前对象方法`_thread`，用于停止TCP客户端并等待后台线程退出。

    def reconnect(self) -> None:  # 定义reconnect，负责主动关闭现有套接字以触发重连。
        with self._socket_lock:  # 使用上下文管理器确保文件、锁或网络资源按时释放。
            sock = self._socket  # 把`self._socket`的结果写入当前已建立的TCP套接字（`sock`），供主动关闭现有套接字以触发重连后续使用。
            self._socket = None  # 把`None`的结果写入代码中名为_socket的数据（`self._socket`），供主动关闭现有套接字以触发重连后续使用。
        if sock is not None:  # 检查条件`sock is not None`；成立时进入该保护或业务分支。
            try:  # 开始可能失败的操作，并在后续分支中统一处理异常。
                sock.shutdown(socket.SHUT_RDWR)  # 调用`sock.shutdown`并传入所列参数，用于主动关闭现有套接字以触发重连。
            except OSError:  # 捕获指定异常，阻止错误直接终止上位机进程。
                pass  # 保留语法占位，本分支无需执行额外动作。
            try:  # 开始可能失败的操作，并在后续分支中统一处理异常。
                sock.close()  # 调用`sock.close`并传入所列参数，用于主动关闭现有套接字以触发重连。
            except OSError:  # 捕获指定异常，阻止错误直接终止上位机进程。
                pass  # 保留语法占位，本分支无需执行额外动作。

    def send(self, line: str) -> bool:  # 定义send，负责通过当前TCP长连接发送一条协议消息。
        clean_line = line.rstrip("\r\n")  # 主动移除调用方可能误带的CR或LF，确保无结束符模式不会把旧结束符发到现场设备。
        payload = clean_line.encode("utf-8") + self.send_terminator  # 只追加当前连接的发送结束符，不再影响同一连接的接收拆包方式。
        with self._socket_lock:  # 使用上下文管理器确保文件、锁或网络资源按时释放。
            sock = self._socket  # 把`self._socket`的结果写入当前已建立的TCP套接字（`sock`），供通过当前TCP长连接发送一条换行消息后续使用。
            if sock is None or not self._connected:  # 检查条件`sock is None or not self._connected`；成立时进入该保护或业务分支。
                return False  # 返回False，明确告诉调用方当前校验或就绪条件尚未满足。
            try:  # 开始可能失败的操作，并在后续分支中统一处理异常。
                sock.sendall(payload)  # 调用`sock.sendall`并传入所列参数，用于通过当前TCP长连接发送一条换行消息。
                return True  # 返回True，明确告诉调用方当前校验或就绪条件已经满足。
            except OSError as exc:  # 捕获指定异常，阻止错误直接终止上位机进程。
                detail = str(exc)  # 把`str(exc)`的结果写入连接变化等事件的补充说明（`detail`），供通过当前TCP长连接发送一条换行消息后续使用。
        self.status_callback(self.name, False, detail)  # 调用当前对象方法`status_callback`，用于通过当前TCP长连接发送一条换行消息。
        self.reconnect()  # 调用当前对象方法`reconnect`，用于主动关闭现有套接字以触发重连。
        return False  # 返回False，明确告诉调用方当前校验或就绪条件尚未满足。

    def _set_connected(self, connected: bool, detail: str) -> None:  # 定义_set_connected，负责更新内部连接标志并通知上层。
        changed = connected != self._connected  # 执行`changed = connected != self._connected`，完成更新内部连接标志并通知上层中的这一项明确操作。
        self._connected = connected  # 把`connected`的结果写入代码中名为_connected的数据（`self._connected`），供更新内部连接标志并通知上层后续使用。
        if changed or detail:  # 检查条件`changed or detail`；成立时进入该保护或业务分支。
            self.status_callback(self.name, connected, detail)  # 调用当前对象方法`status_callback`，用于更新内部连接标志并通知上层。

    def _run(self) -> None:  # 定义_run，负责循环连接服务器并在断线后自动重试。
        while not self._stop.is_set():  # 在条件成立期间持续循环，用于循环连接服务器并在断线后自动重试。
            try:  # 开始可能失败的操作，并在后续分支中统一处理异常。
                sock = socket.create_connection((self.host, self.port), timeout=3.0)  # 把`socket.create_connection((self.host, self.port), timeout=3.0)`的结果写入当前已建立的TCP套接字（`sock`），供循环连接服务器并在断线后自动重试后续使用。
                sock.settimeout(1.0)  # 调用`sock.settimeout`并传入所列参数，用于循环连接服务器并在断线后自动重试。
                with self._socket_lock:  # 使用上下文管理器确保文件、锁或网络资源按时释放。
                    self._socket = sock  # 把`sock`的结果写入代码中名为_socket的数据（`self._socket`），供循环连接服务器并在断线后自动重试后续使用。
                self._set_connected(True, "{}:{}".format(self.host, self.port))  # 调用当前对象方法`_set_connected`，用于更新内部连接标志并通知上层。
                self._read_loop(sock)  # 调用当前对象方法`_read_loop`，用于持续接收字节并处理拆包和粘包。
            except OSError as exc:  # 捕获指定异常，阻止错误直接终止上位机进程。
                self._set_connected(False, str(exc))  # 调用当前对象方法`_set_connected`，用于更新内部连接标志并通知上层。
            finally:  # 无论前述操作成功或失败都执行资源清理。
                self.reconnect()  # 调用当前对象方法`reconnect`，用于主动关闭现有套接字以触发重连。
                self._set_connected(False, "")  # 调用当前对象方法`_set_connected`，用于更新内部连接标志并通知上层。
            if not self.auto_reconnect:
                break
            if not self._stop.wait(self.reconnect_seconds):  # 检查条件`not self._stop.wait(self.reconnect_seconds)`；成立时进入该保护或业务分支。
                continue  # 跳过本轮剩余逻辑，继续处理下一个元素。

    def _read_loop(self, sock: socket.socket) -> None:  # 定义_read_loop，负责按当前结束符配置持续接收协议消息。
        buffer = bytearray()  # 在启用结束符时保存尚未组成完整消息的接收字节；无结束符时不会跨recv累计。
        while not self._stop.is_set():  # 在条件成立期间持续循环，用于持续接收字节并处理拆包和粘包。
            try:  # 开始可能失败的操作，并在后续分支中统一处理异常。
                chunk = sock.recv(4096)  # 把`sock.recv(4096)`的结果写入本次从TCP套接字收到的一段原始字节（`chunk`），供持续接收字节并处理拆包和粘包后续使用。
            except socket.timeout:  # 捕获指定异常，阻止错误直接终止上位机进程。
                continue  # 跳过本轮剩余逻辑，继续处理下一个元素。
            if not chunk:  # 检查条件`not chunk`；成立时进入该保护或业务分支。
                raise OSError("对端已关闭连接")  # 检测到非法输入或状态时抛出异常，禁止错误流程继续。
            if not self.receive_terminator:  # 当前连接未配置接收结束符，因此把本次recv得到的非空数据视为一条完整消息。
                line = chunk.decode("utf-8").rstrip("\r\n").strip()  # 解码收到的原始文本，并兼容性清除对端误带的旧CRLF。
                if line:  # 仅把非空消息交给视觉、机器人或码垛算法业务处理器。
                    self.line_callback(line)  # 立即转发本次原始TCP接收内容，避免继续等待已经停用的换行符。
                continue  # 无结束符消息已经处理完毕，开始等待下一次TCP接收。
            buffer.extend(chunk)  # 调用`buffer.extend`并传入所列参数，用于持续接收字节并处理拆包和粘包。
            while self.receive_terminator in buffer:  # 收到一个或多个完整结束符时循环拆出同一数据块中的全部消息。
                raw, _, remainder = buffer.partition(self.receive_terminator)  # 按本连接接收结束符切开当前消息与剩余粘包数据。
                buffer = bytearray(remainder)  # 把`bytearray(remainder)`的结果写入尚未组成完整换行消息的接收字节缓存（`buffer`），供持续接收字节并处理拆包和粘包后续使用。
                line = raw.decode("utf-8").rstrip("\r\n").strip()  # 解码一条完整消息，并兼容清理配置结束符之外可能残留的CR或LF。
                if line:  # 检查条件`line`；成立时进入该保护或业务分支。
                    self.line_callback(line)  # 调用当前对象方法`line_callback`，用于持续接收字节并处理拆包和粘包。
