from __future__ import annotations

import ast
from pathlib import Path

import pytest


def test_host_runtime_has_no_tk_or_matplotlib_imports() -> None:
    package = Path(__file__).resolve().parents[1] / "pallet_host"
    forbidden = {"tkinter", "customtkinter", "ttkbootstrap", "matplotlib"}
    for source in package.glob("*.py"):
        tree = ast.parse(source.read_text(encoding="utf-8"), filename=str(source))
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".")[0])
        assert forbidden.isdisjoint(imported), "{}导入了{}".format(source.name, forbidden & imported)


def test_host_window_constructs_offscreen(tmp_path, monkeypatch) -> None:
    QtWidgets = pytest.importorskip("PySide6.QtWidgets")
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from pallet_host.agv import SimulatedAGVAdapter
    from pallet_host.async_controller import AsyncMasterController
    from pallet_host.persistence import JsonStateStore
    from pallet_host.qt_ui import PalletHostWindow

    config = {
        "auto_start_on_blocked": False,
        "station_blocked_retry_seconds": 999,
        "order_exchange": {"input_directory": str(tmp_path), "output_directory": str(tmp_path)},
    }
    controller = AsyncMasterController(config, JsonStateStore(tmp_path / "state.json"), SimulatedAGVAdapter())
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    window = PalletHostWindow(controller, config)
    try:
        assert window.windowTitle()
        assert len(window.station_widgets) == 2
        assert "重置订单处理状态" in {
            button.text() for button in window.findChildren(QtWidgets.QPushButton)
        }
        snapshot = controller.snapshot()
        snapshot["stations"]["1"].update(
            {
                "cursor": 0,
                "plan": {
                    "task_id": "task-size",
                    "specs": {
                        "A": {
                            "code": "A",
                            "length": 390,
                            "width": 490.5,
                            "height": 280,
                            "quantity": 1,
                        }
                    },
                    "placements": [
                        {"spec_code": "A", "pallet_no": 1, "sequence": 1}
                    ],
                },
            }
        )
        window._render_snapshot(snapshot)
        assert window.station_widgets[1]["size"].text() == "390 × 490.5 × 280 mm"

        window._on_controller_event(
            "log", {"time": "10:00:00", "level": "DEBUG", "message": "原始TCP报文"}
        )
        window._on_controller_event(
            "log", {"time": "10:00:01", "level": "INFO", "message": "订单开始计算"}
        )
        assert "订单开始计算" in window.activity.toPlainText()
        assert "原始TCP报文" not in window.activity.toPlainText()
        window.log_scope.setCurrentIndex(1)
        assert "原始TCP报文" in window.activity.toPlainText()
        before_clear = controller.snapshot()
        window.clear_log_button.click()
        assert not window.activity.toPlainText()
        window.log_scope.setCurrentIndex(0)
        window.log_scope.setCurrentIndex(1)
        assert not window.activity.toPlainText()  # Hidden entries must not reappear.
        assert controller.snapshot() == before_clear
        window._on_controller_event(
            "log", {"time": "10:00:02", "level": "INFO", "message": "清空后继续记录"}
        )
        assert "清空后继续记录" in window.activity.toPlainText()
    finally:
        window.close()
        app.processEvents()
