from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, Optional, Union

from PySide6.QtCore import QObject, QTimer, Signal, Slot


def load_host_viewer_status(source: Union[str, Path]) -> Dict[str, Any]:
    """读取并校验Host发布的轻量Viewer联动状态。"""

    path = Path(source)
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("Host联动状态根节点必须是对象。")
    if str(payload.get("schema_version")) != "1.0":
        raise ValueError("Viewer仅支持schema_version=1.0的Host联动状态。")
    stations = payload.get("stations")
    if not isinstance(stations, dict):
        raise ValueError("Host联动状态缺少stations对象。")
    for station_id in ("1", "2"):
        station = stations.get(station_id)
        if not isinstance(station, dict):
            raise ValueError("Host联动状态缺少工位{}。".format(station_id))
        if int(station.get("station_id", 0)) != int(station_id):
            raise ValueError("Host联动状态的工位编号不一致。")
        placed_count = int(station.get("placed_count", 0))
        total_boxes = int(station.get("total_boxes", 0))
        if placed_count < 0 or total_boxes < 0 or placed_count > total_boxes:
            raise ValueError("工位{}的码放进度无效。".format(station_id))
    return payload


class HostStatusMonitor(QObject):
    """轮询原子状态文件；替换文件时无需依赖易失效的文件观察句柄。"""

    status_changed = Signal(object)
    read_failed = Signal(str)

    def __init__(
        self,
        path: Union[str, Path],
        *,
        interval_ms: int = 400,
        parent: Optional[QObject] = None,
    ) -> None:
        super().__init__(parent)
        self.path = Path(path).resolve()
        self._signature: Optional[tuple[int, int]] = None
        self._last_error = ""
        self._timer = QTimer(self)
        self._timer.setInterval(max(100, int(interval_ms)))
        self._timer.timeout.connect(self.poll)

    def start(self) -> None:
        if not self._timer.isActive():
            self._timer.start()
        self.poll()

    def stop(self) -> None:
        self._timer.stop()

    @Slot()
    def poll(self) -> None:
        try:
            stat = self.path.stat()
            signature = (int(stat.st_mtime_ns), int(stat.st_size))
            if signature == self._signature:
                return
            payload = load_host_viewer_status(self.path)
        except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
            self._signature = None
            message = "无法读取Host联动状态{}：{}".format(self.path, exc)
            if message != self._last_error:
                self._last_error = message
                self.read_failed.emit(message)
            return
        self._signature = signature
        self._last_error = ""
        self.status_changed.emit(payload)
