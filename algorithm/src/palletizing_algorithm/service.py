from __future__ import annotations

import argparse
import json
import multiprocessing
import os
import queue
import socket
import socketserver
import tempfile
import threading
import time
import traceback
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Optional

from .contracts import PROTOCOL_VERSION, parse_plan_request, request_digest, result_to_contract
from .fulfillment import load_material_master
from .io import export_result_excel, load_order_excel
from .planner import plan_order, validate_result
from .models import require_strict_construction_height
from .runtime_identity import service_identity


TASK_STATES = {"queued", "running", "succeeded", "failed", "cancelled"}


@dataclass
class ServiceConfig:
    host: str = "127.0.0.1"
    port: int = 9000
    state_directory: str = "runtime/algorithm_service"
    input_directory: str = "input"
    output_directory: str = "output"
    material_master_path: Optional[str] = None
    max_workers: int = 1
    default_plan: dict[str, Any] = field(default_factory=dict)


@dataclass
class TaskRecord:
    task_id: str
    request_id: str
    request_digest: str
    state: str = "queued"
    progress_current: int = 0
    progress_total: int = 1
    created_at: str = ""
    updated_at: str = ""
    order_path: Optional[str] = None
    result_path: Optional[str] = None
    excel_result_path: Optional[str] = None
    error: Optional[dict[str, str]] = None

    def __post_init__(self) -> None:
        if self.state not in TASK_STATES:
            raise ValueError(f"未知任务状态：{self.state}")

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class TaskManager:
    def __init__(self, config: ServiceConfig, base_directory: Path) -> None:
        self.config = config
        self.base_directory = base_directory.resolve()
        self.state_directory = self._resolve(config.state_directory)
        self.input_directory = self._resolve(config.input_directory)
        self.output_directory = self._resolve(config.output_directory)
        self.state_file = self.state_directory / "tasks.json"
        self.state_directory.mkdir(parents=True, exist_ok=True)
        self.output_directory.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._tasks: dict[str, TaskRecord] = {}
        self._requests: dict[str, str] = {}
        self._payloads: dict[str, dict[str, Any]] = {}
        self._processes: dict[str, multiprocessing.Process] = {}
        self._queues: dict[str, Any] = {}
        self._reset_completed_task_ids: set[str] = set()
        self._load()

    def _resolve(self, value: str) -> Path:
        path = Path(value)
        return (path if path.is_absolute() else self.base_directory / path).resolve()

    def submit(self, message: Mapping[str, Any]) -> TaskRecord:
        request_id = str(message.get("request_id", "")).strip()
        if not request_id:
            raise ValueError("submit_plan缺少request_id。")
        payload = self._prepare_payload(message)
        settings = payload.get("plan", {}).get("settings", {})
        require_strict_construction_height(settings.get("strict_construction_height", True))
        digest = request_digest(payload)
        with self._lock:
            existing_id = self._requests.get(request_id)
            if existing_id is not None:
                existing = self._tasks[existing_id]
                if existing.request_digest != digest:
                    raise RequestConflictError("同一request_id对应的订单内容不同。")
                if (
                    existing.state == "failed"
                    and (existing.error or {}).get("code") == "interrupted"
                ):
                    existing.state = "queued"
                    existing.error = None
                    existing.progress_current = 0
                    existing.updated_at = _utc_now()
                    self._payloads[existing.task_id] = payload
                    self._persist_locked()
                    self._dispatch_locked()
                return existing
            now = _utc_now()
            task = TaskRecord(
                task_id=uuid.uuid4().hex,
                request_id=request_id,
                request_digest=digest,
                created_at=now,
                updated_at=now,
                order_path=payload.get("order_path"),
            )
            self._tasks[task.task_id] = task
            self._requests[request_id] = task.task_id
            self._payloads[task.task_id] = payload
            self._persist_locked()
            self._dispatch_locked()
            return task

    def task(self, task_id: str) -> TaskRecord:
        with self._lock:
            try:
                return self._tasks[task_id]
            except KeyError as exc:
                raise KeyError(f"任务不存在：{task_id}") from exc

    def result(self, task_id: str) -> dict[str, Any]:
        task = self.task(task_id)
        if task.state != "succeeded" or not task.result_path:
            raise ValueError(f"任务{task_id}尚无可执行完整结果，当前状态为{task.state}。")
        payload = json.loads(Path(task.result_path).read_text(encoding="utf-8"))
        settings = payload.get("settings", {})
        if (settings.get("strict_construction_height") is not True
                or settings.get("construction_height_rule") != "top_ge_max_bottom_v2"):
            raise ValueError("历史任务结果不符合当前严格施工高度声明，请使用新request_id重新规划；原文件保留供回放。")
        return payload

    def cancel(self, task_id: str) -> TaskRecord:
        with self._lock:
            task = self.task(task_id)
            if task.state in {"succeeded", "failed", "cancelled"}:
                return task
            process = self._processes.get(task_id)
            if process is not None and process.is_alive():
                process.terminate()
                process.join(timeout=3.0)
            task.state = "cancelled"
            task.updated_at = _utc_now()
            task.error = {"code": "cancelled", "message": "任务已由调用方取消。"}
            self._processes.pop(task_id, None)
            self._queues.pop(task_id, None)
            self._persist_locked()
            self._dispatch_locked()
            return task

    def reset_order_history(self) -> dict[str, int]:
        """让当前已成功处理的目录订单重新进入待处理队列。

        只重置自动选单使用的处理标记；历史任务、结果文件和正在运行的
        任务均保留。重置之后新完成的任务会再次正常标记对应订单为已处理。
        """

        with self._lock:
            reset_ids = {
                task.task_id
                for task in self._tasks.values()
                if task.state == "succeeded" and task.order_path
            }
            newly_reset = reset_ids - self._reset_completed_task_ids
            order_paths = {
                str(self._tasks[task_id].order_path)
                for task_id in newly_reset
                if self._tasks[task_id].order_path
            }
            self._reset_completed_task_ids.update(reset_ids)
            self._persist_locked()
            return {
                "reset_task_count": len(newly_reset),
                "reset_order_count": len(order_paths),
            }

    def shutdown(self) -> None:
        with self._lock:
            for task_id, process in list(self._processes.items()):
                if process.is_alive():
                    process.terminate()
                    process.join(timeout=2.0)
                task = self._tasks[task_id]
                if task.state == "running":
                    task.state = "failed"
                    task.error = {"code": "interrupted", "message": "算法服务关闭时任务尚未完成。"}
                    task.updated_at = _utc_now()
            self._processes.clear()
            self._queues.clear()
            self._persist_locked()

    def _prepare_payload(self, message: Mapping[str, Any]) -> dict[str, Any]:
        plan = message.get("plan")
        order_path_value = message.get("order_path")
        if plan is not None and order_path_value is not None:
            raise ValueError("submit_plan只能提供plan或order_path其中一种。")
        if plan is not None:
            if not isinstance(plan, Mapping):
                raise ValueError("plan必须是JSON对象。")
            return {"plan": dict(plan)}
        order_path = (
            Path(str(order_path_value)).resolve()
            if order_path_value
            else self._select_pending_order()
        )
        if not order_path.is_file():
            raise FileNotFoundError(f"订单文件不存在：{order_path}")
        return {
            "order_path": str(order_path),
            "order_sha256": _file_sha256(order_path),
            "plan": dict(self.config.default_plan),
        }

    def _select_pending_order(self) -> Path:
        if not self.input_directory.is_dir():
            raise FileNotFoundError(f"订单目录不存在：{self.input_directory}")
        completed = {
            (task.order_path, task.request_digest)
            for task in self._tasks.values()
            if (
                task.state == "succeeded"
                and task.order_path
                and task.task_id not in self._reset_completed_task_ids
            )
        }
        candidates = sorted(
            (
                path
                for path in self.input_directory.glob("*.xlsx")
                if path.is_file() and not path.name.startswith("~$")
            ),
            key=lambda path: (path.stat().st_mtime_ns, path.name),
        )
        for path in candidates:
            digest = request_digest(
                {
                    "order_path": str(path.resolve()),
                    "order_sha256": _file_sha256(path),
                    "plan": dict(self.config.default_plan),
                }
            )
            if (str(path.resolve()), digest) not in completed:
                return path.resolve()
        raise FileNotFoundError("订单目录中没有未处理的.xlsx订单。")

    def _dispatch_locked(self) -> None:
        active = sum(process.is_alive() for process in self._processes.values())
        slots = max(0, self.config.max_workers - active)
        if slots <= 0:
            return
        queued = [task for task in self._tasks.values() if task.state == "queued"]
        queued.sort(key=lambda task: (task.created_at, task.task_id))
        context = multiprocessing.get_context("spawn")
        for task in queued[:slots]:
            events = context.Queue()
            result_path = self.output_directory / f"{task.request_id}_{task.task_id}.json"
            excel_path = self.output_directory / f"{task.request_id}_{task.task_id}.xlsx"
            process = context.Process(
                target=_planning_worker,
                args=(
                    self._payloads[task.task_id],
                    task.request_id,
                    task.task_id,
                    str(result_path),
                    str(excel_path),
                    self._material_master_path(),
                    events,
                ),
                # 单个规划任务内部会按SKU粗粒度并行；任务进程不能是daemon，
                # 否则Windows/Python禁止其创建算法工作子进程。
                daemon=False,
            )
            task.state = "running"
            task.updated_at = _utc_now()
            self._processes[task.task_id] = process
            self._queues[task.task_id] = events
            process.start()
            threading.Thread(
                target=self._monitor,
                args=(task.task_id,),
                name=f"algorithm-task-{task.task_id[:8]}",
                daemon=True,
            ).start()
        self._persist_locked()

    def _material_master_path(self) -> Optional[str]:
        value = self.config.material_master_path
        return str(self._resolve(value)) if value else None

    def _monitor(self, task_id: str) -> None:
        process = self._processes[task_id]
        events = self._queues[task_id]
        final: Optional[dict[str, Any]] = None
        while process.is_alive() or final is None:
            try:
                event = events.get(timeout=0.2)
            except queue.Empty:
                if not process.is_alive():
                    break
                continue
            if event.get("kind") == "progress":
                with self._lock:
                    task = self._tasks[task_id]
                    task.progress_current = int(event["current"])
                    task.progress_total = max(1, int(event["total"]))
                    task.updated_at = _utc_now()
            elif event.get("kind") in {"completed", "failed"}:
                final = event
                break
        process.join(timeout=2.0)
        with self._lock:
            task = self._tasks[task_id]
            if task.state == "cancelled":
                return
            if final and final.get("kind") == "completed" and process.exitcode == 0:
                task.state = "succeeded"
                task.progress_current = task.progress_total
                task.result_path = str(final["result_path"])
                task.excel_result_path = str(final["excel_result_path"])
                task.error = None
            else:
                task.state = "failed"
                task.error = {
                    "code": str((final or {}).get("code", "worker_exit")),
                    "message": str((final or {}).get("message", f"算法进程异常退出：{process.exitcode}")),
                }
            task.updated_at = _utc_now()
            self._processes.pop(task_id, None)
            self._queues.pop(task_id, None)
            self._persist_locked()
            self._dispatch_locked()

    def _load(self) -> None:
        if not self.state_file.is_file():
            return
        payload = json.loads(self.state_file.read_text(encoding="utf-8"))
        self._reset_completed_task_ids = {
            str(task_id) for task_id in payload.get("reset_completed_task_ids", [])
        }
        for raw in payload.get("tasks", []):
            task = TaskRecord(**raw)
            if task.state in {"queued", "running"}:
                task.state = "failed"
                task.error = {"code": "interrupted", "message": "服务重启时任务尚未完成，请使用原request_id重新提交。"}
                task.updated_at = _utc_now()
            self._tasks[task.task_id] = task
            self._requests[task.request_id] = task.task_id
        self._persist_locked()

    def _persist_locked(self) -> None:
        payload = {
            "protocol_version": PROTOCOL_VERSION,
            "tasks": [task.to_dict() for task in self._tasks.values()],
            "reset_completed_task_ids": sorted(self._reset_completed_task_ids),
        }
        _atomic_write_json(self.state_file, payload)


class RequestConflictError(ValueError):
    pass


def _planning_worker(
    payload: Mapping[str, Any],
    request_id: str,
    task_id: str,
    result_path: str,
    excel_path: str,
    material_master_path: Optional[str],
    events: Any,
) -> None:
    try:
        plan_payload = dict(payload.get("plan", {}))
        order_path = payload.get("order_path")
        if order_path:
            orders = load_order_excel(str(order_path))
            plan_payload = {
                "pallet": plan_payload.get("pallet", {}),
                "cartons": [order.to_dict() for order in orders],
                "settings": plan_payload.get("settings", {}),
                "gripper": plan_payload.get("gripper", {}),
            }
        pallet, orders, settings, gripper = parse_plan_request(plan_payload)
        material_master = load_material_master(material_master_path) if material_master_path else None
        result = plan_order(
            pallet,
            orders,
            settings=settings,
            gripper=gripper,
            material_master=material_master,
            progress_callback=lambda current, total: events.put(
                {"kind": "progress", "current": current, "total": total}
            ),
        )
        validation_errors = validate_result(result)
        if validation_errors:
            raise RuntimeError("硬约束重放失败：{}".format("；".join(validation_errors)))
        contract = result_to_contract(result, request_id=request_id, task_id=task_id)
        target = Path(result_path)
        _atomic_write_json(target, contract)
        export_result_excel(result, excel_path)
        events.put({"kind": "completed", "result_path": str(target), "excel_result_path": str(Path(excel_path))})
    except Exception as exc:
        events.put(
            {
                "kind": "failed",
                "code": getattr(exc, "code", type(exc).__name__),
                "message": str(exc),
                "traceback": traceback.format_exc(),
            }
        )
        raise


class _RequestHandler(socketserver.StreamRequestHandler):
    def handle(self) -> None:
        for raw in self.rfile:
            try:
                message = json.loads(raw.decode("utf-8"))
                response = self.server.dispatch(message)  # type: ignore[attr-defined]
            except Exception as exc:
                code = "request_conflict" if isinstance(exc, RequestConflictError) else type(exc).__name__
                response = {
                    "protocol_version": PROTOCOL_VERSION,
                    "type": "error",
                    "error": {"code": code, "message": str(exc)},
                }
            self.wfile.write((json.dumps(response, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8"))
            self.wfile.flush()


class AlgorithmTCPServer(socketserver.ThreadingTCPServer):
    # Windows SO_REUSEADDR can leave two live listeners on the same endpoint.
    # Never allow an old planner and a newly started planner to share requests.
    allow_reuse_address = os.name != "nt"
    daemon_threads = True

    def __init__(self, address: tuple[str, int], manager: Optional[TaskManager],
                 *, config_path: Optional[Path] = None) -> None:
        self.manager = manager
        self.runtime_identity = service_identity(config_path)
        super().__init__(address, _RequestHandler)

    def server_bind(self) -> None:
        if os.name == "nt":
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    def dispatch(self, message: Mapping[str, Any]) -> dict[str, Any]:
        if int(message.get("protocol_version", -1)) != PROTOCOL_VERSION:
            raise ValueError(f"仅支持protocol_version={PROTOCOL_VERSION}。")
        message_type = str(message.get("type", ""))
        if message_type == "ping":
            return {"protocol_version": PROTOCOL_VERSION, "type": "pong", "time": _utc_now(),
                    "service": dict(self.runtime_identity)}
        if self.manager is None:
            raise RuntimeError("算法服务尚未完成初始化。")
        if message_type == "submit_plan":
            task = self.manager.submit(message)
            return _task_response("task_accepted", task)
        if message_type == "reset_order_history":
            return {
                "protocol_version": PROTOCOL_VERSION,
                "type": "order_history_reset",
                **self.manager.reset_order_history(),
            }
        task_id = str(message.get("task_id", "")).strip()
        if not task_id:
            raise ValueError(f"{message_type}缺少task_id。")
        if message_type == "get_task":
            return _task_response("task_status", self.manager.task(task_id))
        if message_type == "cancel_task":
            return _task_response("task_status", self.manager.cancel(task_id))
        if message_type == "get_result":
            task = self.manager.task(task_id)
            return {
                **_task_response("task_result", task),
                "result": self.manager.result(task_id),
            }
        raise ValueError(f"未知请求类型：{message_type}")


def _task_response(response_type: str, task: TaskRecord) -> dict[str, Any]:
    return {"protocol_version": PROTOCOL_VERSION, "type": response_type, "task": task.to_dict()}


def load_service_config(path: Path) -> ServiceConfig:
    if not path.is_file():
        return ServiceConfig()
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("服务配置根节点必须是JSON对象。")
    return ServiceConfig(**payload)


def _atomic_write_json(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, name = tempfile.mkstemp(prefix=f".{path.stem}.", suffix=".tmp", dir=str(path.parent))
    temporary = Path(name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
            json.dump(payload, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _file_sha256(path: Path) -> str:
    import hashlib

    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def main(*, ready_callback: Optional[Callable[[AlgorithmTCPServer], None]] = None) -> int:
    parser = argparse.ArgumentParser(description="纸箱码垛算法异步整单服务")
    parser.add_argument("--config", type=Path, default=Path.cwd() / "service_config.json")
    arguments = parser.parse_args()
    config_path = arguments.config.resolve()
    config = load_service_config(config_path)
    # Claim the port BEFORE loading/persisting task state. A duplicate start
    # must not mark another live service's jobs interrupted or alter its store.
    server = AlgorithmTCPServer((config.host, config.port), None, config_path=config_path)
    manager = None
    try:
        manager = TaskManager(config, config_path.parent)
        server.manager = manager
        if ready_callback is not None:
            ready_callback(server)
        server.serve_forever(poll_interval=0.2)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        if manager is not None:
            manager.shutdown()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
