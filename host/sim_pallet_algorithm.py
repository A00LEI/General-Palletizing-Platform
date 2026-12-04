"""供上位机联调使用的V3整单NDJSON算法服务模拟器。"""

from __future__ import annotations

import argparse
import hashlib
import json
import socketserver
from pathlib import Path
from typing import Any, Dict


PROTOCOL_VERSION = 3


def latest_result(directory: Path) -> Path:
    candidates = [
        path
        for path in directory.glob("*.json")
        if path.is_file() and not path.name.startswith(".")
    ]
    if not candidates:
        raise FileNotFoundError("结果目录中没有标准JSON：{}".format(directory))
    return max(candidates, key=lambda path: (path.stat().st_mtime_ns, path.name))


class AlgorithmHandler(socketserver.StreamRequestHandler):
    result_directory = Path(".")
    tasks: Dict[str, Dict[str, Any]] = {}

    def handle(self) -> None:
        print("V3算法模拟器：上位机已连接 {}".format(self.client_address), flush=True)
        while True:
            raw = self.rfile.readline()
            if not raw:
                return
            try:
                request = json.loads(raw.decode("utf-8"))
                response = self.dispatch(request)
            except Exception as exc:
                response = {
                    "protocol_version": PROTOCOL_VERSION,
                    "type": "error",
                    "error": {"code": "simulator_error", "message": str(exc)},
                }
            encoded = json.dumps(
                response, ensure_ascii=False, separators=(",", ":")
            ).encode("utf-8")
            self.wfile.write(encoded + b"\n")
            self.wfile.flush()

    @classmethod
    def dispatch(cls, request: Dict[str, Any]) -> Dict[str, Any]:
        if int(request.get("protocol_version", -1)) != PROTOCOL_VERSION:
            raise ValueError("protocol_version必须为3")
        message_type = str(request.get("type", ""))
        if message_type == "ping":
            return {"protocol_version": PROTOCOL_VERSION, "type": "pong"}
        if message_type == "submit_plan":
            request_id = str(request.get("request_id", "")).strip()
            if not request_id:
                raise ValueError("submit_plan缺少request_id")
            task_id = "sim-{}".format(
                hashlib.sha256(request_id.encode("utf-8")).hexdigest()[:16]
            )
            task = cls.tasks.get(task_id)
            if task is None:
                result = latest_result(cls.result_directory).resolve()
                task = {
                    "task_id": task_id,
                    "request_id": request_id,
                    "state": "succeeded",
                    "progress_current": 1,
                    "progress_total": 1,
                    "result_path": str(result),
                    "order_path": request.get("order_path"),
                }
                cls.tasks[task_id] = task
            return cls.response("task_accepted", task)
        task_id = str(request.get("task_id", "")).strip()
        if not task_id or task_id not in cls.tasks:
            raise ValueError("任务不存在：{}".format(task_id or "<empty>"))
        task = cls.tasks[task_id]
        if message_type == "get_task":
            return cls.response("task_status", task)
        if message_type == "get_result":
            if task["state"] != "succeeded":
                raise ValueError("任务尚未成功，不能读取结果")
            payload = json.loads(Path(task["result_path"]).read_text(encoding="utf-8"))
            response = cls.response("task_result", task)
            response["result"] = payload
            return response
        if message_type == "cancel_task":
            if task["state"] not in {"succeeded", "failed", "cancelled"}:
                task["state"] = "cancelled"
            return cls.response("task_status", task)
        raise ValueError("未知请求类型：{}".format(message_type))

    @staticmethod
    def response(message_type: str, task: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "protocol_version": PROTOCOL_VERSION,
            "type": message_type,
            "task": dict(task),
        }


class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


def main() -> int:
    parser = argparse.ArgumentParser(description="V3整单NDJSON算法服务模拟器")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=9000)
    parser.add_argument(
        "--result-directory",
        type=Path,
        default=Path(__file__).resolve().parents[1] / "output",
    )
    args = parser.parse_args()
    AlgorithmHandler.result_directory = args.result_directory.resolve()
    with Server((args.host, args.port), AlgorithmHandler) as server:
        print(
            "V3算法模拟器监听 {}:{}；结果目录={}".format(
                args.host, args.port, AlgorithmHandler.result_directory
            ),
            flush=True,
        )
        server.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
