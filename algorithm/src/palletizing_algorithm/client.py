from __future__ import annotations

import json
import socket
from typing import Any, Mapping

from .contracts import PROTOCOL_VERSION


class AlgorithmServiceError(RuntimeError):
    pass


class AlgorithmServiceClient:
    """版本3 NDJSON/TCP同步客户端；异步性由服务端任务状态提供。"""

    def __init__(self, host: str = "127.0.0.1", port: int = 19000, timeout: float = 10.0) -> None:
        self.host = host
        self.port = int(port)
        self.timeout = float(timeout)

    def request(self, message_type: str, **payload: Any) -> dict[str, Any]:
        message = {"protocol_version": PROTOCOL_VERSION, "type": message_type, **payload}
        encoded = (json.dumps(message, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
        with socket.create_connection((self.host, self.port), timeout=self.timeout) as connection:
            connection.settimeout(self.timeout)
            connection.sendall(encoded)
            stream = connection.makefile("rb")
            raw = stream.readline()
        if not raw:
            raise AlgorithmServiceError("算法服务未返回响应。")
        response = json.loads(raw.decode("utf-8"))
        if not isinstance(response, dict):
            raise AlgorithmServiceError("算法服务响应不是JSON对象。")
        if response.get("type") == "error":
            error = response.get("error", {})
            raise AlgorithmServiceError(str(error.get("message", "算法服务请求失败。")))
        return response

    def submit_plan(self, request_id: str, plan: Mapping[str, Any]) -> dict[str, Any]:
        return self.request("submit_plan", request_id=request_id, plan=dict(plan))

    def get_task(self, task_id: str) -> dict[str, Any]:
        return self.request("get_task", task_id=task_id)

    def get_result(self, task_id: str) -> dict[str, Any]:
        return self.request("get_result", task_id=task_id)

    def cancel_task(self, task_id: str) -> dict[str, Any]:
        return self.request("cancel_task", task_id=task_id)

    def ping(self) -> dict[str, Any]:
        return self.request("ping")
