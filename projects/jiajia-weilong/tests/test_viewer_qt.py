from __future__ import annotations

import ast
import json
import os
from pathlib import Path
import time
import uuid

import pytest


def test_viewer_runtime_has_no_legacy_gui_or_matplotlib_imports() -> None:
    package = Path(__file__).resolve().parents[1] / "viewer" / "src" / "palletizing_viewer"
    forbidden = {"tkinter", "customtkinter", "ttkbootstrap", "matplotlib"}
    for source in package.glob("*.py"):
        tree = ast.parse(source.read_text(encoding="utf-8"), filename=str(source))
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".")[0])
        assert forbidden.isdisjoint(imported)


def test_result_actions_and_stale_input_notice(tmp_path, monkeypatch):
    QtWidgets = pytest.importorskip("PySide6.QtWidgets")
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    import palletizing_viewer.qt_app as qt_app
    from palletizing_viewer.settings import DEFAULT_UI_SETTINGS
    from palletizing_algorithm import PackingResult

    monkeypatch.setattr(qt_app, "load_ui_settings", lambda: dict(DEFAULT_UI_SETTINGS))
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    window = qt_app.WorkbenchWindow()
    try:
        assert not window.findChildren(QtWidgets.QToolBar)
        assert not window.export_result_button.isEnabled()
        config = window._planning_config()
        result = PackingResult(
            pallet=config.pallet, orders=list(window.orders), pallets=[],
            gripper=config.gripper, box_gap=config.box_gap,
            support_ratio_threshold=config.support_ratio,
            full_layer_coverage_threshold=config.full_layer_coverage_threshold,
            transition_height_factor=config.transition_height_factor,
            transition_horizontal_factor=config.transition_horizontal_factor,
            squeeze_risk_clearance=config.squeeze_risk_clearance,
        )
        window._on_completed(result)
        assert window.export_result_button.isEnabled()
        assert window.result_state_label.isHidden()
        window.box_gap.setValue(config.box_gap + 1)
        assert not window.result_state_label.isHidden()
        window.box_gap.setValue(config.box_gap)
        assert window.result_state_label.isHidden()
        item = window.order_table.item(0, 4)
        original_quantity = item.text()
        item.setText(str(int(original_quantity) + 1))
        assert not window.result_state_label.isHidden()

        output = tmp_path / "displayed-result.json"
        monkeypatch.setattr(qt_app.QFileDialog, "getSaveFileName",
                            lambda *a: (str(output), "JSON (*.json)"))
        actions = window.export_result_button.menu().actions()
        assert [action.text() for action in actions] == [
            "JSON（保存与回放）", "Excel（查看坐标表）"]
        actions[0].trigger()
        payload = json.loads(output.read_text(encoding="utf-8"))
        assert payload["orders"][0]["quantity"] == int(original_quantity)
        item.setText(original_quantity)
        assert window.result_state_label.isHidden()
        window._add_order_row()
        assert not window.result_state_label.isHidden()
        window.order_table.selectRow(window.order_table.rowCount() - 1)
        window._remove_order_rows()
        assert window.result_state_label.isHidden()

        monkeypatch.setattr(qt_app.QFileDialog, "getOpenFileName",
                            lambda *a: (str(output), "JSON (*.json)"))
        window.open_result_button.click()
        assert window.result.orders == result.orders
        assert window.result_state_label.isHidden()
        window._set_follow_host(True)
        assert not window.open_result_button.isEnabled()
        window._set_follow_host(False)
        assert window.open_result_button.isEnabled()
    finally:
        window.close()
        app.processEvents()


def test_planning_parameters_save_restore_and_submit(tmp_path, monkeypatch):
    QtWidgets = pytest.importorskip("PySide6.QtWidgets")
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    import palletizing_viewer.qt_app as qt_app
    from palletizing_viewer.settings import load_ui_settings, save_ui_settings
    path = tmp_path / "ui_settings.json"
    monkeypatch.setattr(qt_app, "load_ui_settings", lambda: load_ui_settings(path))
    monkeypatch.setattr(qt_app, "save_ui_settings", lambda values: save_ui_settings(values, path))
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    values = dict(pallet_length=1400, pallet_width=1200, pallet_height=1600,
                  box_gap=8, support_ratio=.92, layer_threshold=.8,
                  time_limit=15, node_limit=100, squeeze_risk_clearance=25,
                  transition_height_factor=1.1, transition_horizontal_factor=.4,
                  gripper_length=310, gripper_width=210, gripper_clearance=12,
                  gripper_contact_height=45, gripper_body_height=65)
    first = qt_app.WorkbenchWindow()
    try:
        assert first.transition_height_factor.value() == 1.2
        assert first.transition_horizontal_factor.value() == .8
        assert first._planning_config().max_search_nodes is None
        for name, value in values.items():
            getattr(first, name).setValue(value)
        first.gripper_check.setChecked(False)
        first.save_parameters_button.click()
        assert path.is_file()
    finally:
        first.close()
        app.processEvents()
    second = qt_app.WorkbenchWindow()
    try:
        for name, value in values.items():
            assert getattr(second, name).value() == value
        assert not second.gripper_check.isChecked()
        assert second.parameter_content.isHidden()
        config = second._planning_config()
        assert config.transition_height_factor == 1.1
        assert config.transition_horizontal_factor == .4
        assert config.full_layer_coverage_threshold == .8
        second.time_limit.setValue(0)
        second.node_limit.setValue(0)
        second.transition_horizontal_factor.setValue(0)
        config = second._planning_config()
        assert config.time_limit_seconds is None and config.max_search_nodes is None
        assert config.transition_horizontal_factor == 0
        # Failed writes are reported and do not replace the last saved file.
        before = path.read_bytes()
        messages = []
        def fail(values):
            raise OSError("read-only test")
        monkeypatch.setattr(qt_app, "save_ui_settings", fail)
        monkeypatch.setattr(qt_app.QMessageBox, "warning", lambda *args: messages.append(args))
        second.save_parameters_button.click()
        assert messages and path.read_bytes() == before
    finally:
        second.close()
        app.processEvents()


def test_foundation_table_uses_service_group_analysis_not_local_parameters(monkeypatch):
    QtWidgets = pytest.importorskip("PySide6.QtWidgets")
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    import palletizing_viewer.qt_app as qt_app
    from palletizing_viewer.settings import DEFAULT_UI_SETTINGS
    from palletizing_algorithm import Order, PalletSpec, PackingResult, analyze_order
    monkeypatch.setattr(qt_app, "load_ui_settings", lambda: dict(DEFAULT_UI_SETTINGS))
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    window = qt_app.WorkbenchWindow()
    orders = [Order("A",500,330,225,6),Order("B",500,330,225,8)]
    pallet = PalletSpec(1300,1100,1500)
    analyses = [x.to_dict() for x in analyze_order(pallet,orders,coverage_threshold=.8)]
    for row in analyses:
        row["realized_complete_layers"] = 2
    result = PackingResult(pallet=pallet,orders=orders,pallets=[],
                           full_layer_coverage_threshold=.8,sku_layer_analysis=analyses)
    try:
        window.layer_threshold.setValue(.95)
        window.orders = orders
        public_analysis = qt_app.analyze_order
        monkeypatch.setattr(qt_app, "analyze_order", lambda *a, **k: pytest.fail("must use saved analysis"))
        window._populate_orders(result)
        assert window.order_table.item(0,7).text() == "整层优先"
        assert window.order_table.item(1,7).text() == "整层优先"
        assert "80.0%" in window.order_table.item(0,7).toolTip()
        assert "14 箱" in window.order_table.item(0,7).toolTip()
        assert "实际形成 2" in window.order_table.item(0,7).toolTip()
        assert window.layer_threshold.value() == .95  # Do not overwrite user's next trial settings.
        monkeypatch.setattr(qt_app, "analyze_order", public_analysis)
        window._populate_orders()
        assert window.order_table.item(0,7).text() == "否"
        result.sku_layer_analysis = []
        window._populate_orders(result)  # Old result: recompute using its own settings.
        assert window.order_table.item(0,7).text() == "整层优先"
    finally:
        window.close()
        app.processEvents()


def test_viewer_window_constructs_offscreen(monkeypatch) -> None:
    QtWidgets = pytest.importorskip("PySide6.QtWidgets")
    from PySide6.QtCore import QObject
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    import palletizing_viewer.qt_app as qt_app
    from palletizing_viewer.settings import DEFAULT_UI_SETTINGS

    monkeypatch.setattr(
        qt_app, "load_ui_settings", lambda: dict(DEFAULT_UI_SETTINGS)
    )

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    window = qt_app.WorkbenchWindow()
    try:
        window.show()
        app.processEvents()
        assert window.order_table.columnCount() == 8
        assert window.canvas.qml_ready
        scene_root = window.canvas.quick_view.rootObject()
        assert scene_root is not None
        assert scene_root.property("originX") == pytest.approx(-650)
        assert scene_root.property("originZ") == pytest.approx(550)
        assert scene_root.findChild(QObject, "userOriginMarker") is not None
        assert all(
            scene_root.findChild(QObject, name) is not None
            for name in ("axisX", "axisY", "axisZ")
        )
        coordinate_labels = scene_root.findChild(QObject, "coordinateLabelRepeater")
        assert coordinate_labels is not None
        assert coordinate_labels.property("count") == 4
        assert window.labels_check.isChecked()
        assert window.labels_check.text() == "显示当前序号"
        assert window.transition_check.isChecked()
        assert window.transition_check.text() == "显示过渡点"
        assert not window.follow_host_check.isChecked()
        assert not window.follow_host_check.isEnabled()
        assert not window.host_station_selector.isEnabled()
        assert not hasattr(window, "session_selector")
        assert window.main_splitter.count() == 2
        assert window.main_splitter.sizes()[0] < window.main_splitter.sizes()[1]
        assert window.log_view.isHidden()
        assert [c for c in range(8) if not window.order_table.isColumnHidden(c)] == [0, 1, 4]
        assert window.duration_label.text() == "总耗时：—"
        assert window.order_table.minimumHeight() >= 90
        assert window.order_scroll.widgetResizable()
        assert (
            window.pallet_length.value(),
            window.pallet_width.value(),
            window.pallet_height.value(),
        ) == (1300, 1100, 1500)
        assert (
            window.gripper_length.value(),
            window.gripper_width.value(),
        ) == (300, 200)

        numeric_inputs = (
            window.pallet_length,
            window.pallet_width,
            window.pallet_height,
            window.box_gap,
            window.support_ratio,
            window.layer_threshold,
            window.time_limit,
            window.node_limit,
            window.squeeze_risk_clearance,
            window.gripper_length,
            window.gripper_width,
            window.gripper_clearance,
            window.gripper_contact_height,
            window.gripper_body_height,
        )
        no_buttons = QtWidgets.QAbstractSpinBox.ButtonSymbols.NoButtons
        assert all(spin.buttonSymbols() == no_buttons for spin in numeric_inputs)
        assert window.squeeze_risk_clearance.value() == 30

        assert window.parameter_content.isHidden()
        assert window.parameter_toggle.text() == "展开参数"
        window.parameter_toggle.click()
        app.processEvents()
        assert not window.parameter_content.isHidden()
        assert window.parameter_toggle.text() == "收起参数"
        window.parameter_toggle.click()
        app.processEvents()
        assert window.parameter_content.isHidden()
        assert window.parameter_toggle.text() == "展开参数"

        header = window.order_table.horizontalHeader()
        interactive = QtWidgets.QHeaderView.ResizeMode.Interactive
        assert header.sectionResizeMode(0) == QtWidgets.QHeaderView.ResizeMode.Stretch
        assert header.sectionResizeMode(1) == interactive
        assert header.sectionResizeMode(4) == QtWidgets.QHeaderView.ResizeMode.ResizeToContents
        header.resizeSection(1, 137)
        assert header.sectionSize(1) == 137

        window.gripper_length.setValue(620)
        window.gripper_width.setValue(380)
        window.gripper_clearance.setValue(15)
        window.gripper_contact_height.setValue(55)
        window.gripper_body_height.setValue(80)
        gripper = window._planning_config().gripper
        assert (
            gripper.length,
            gripper.width,
            gripper.clearance,
            gripper.contact_height,
            gripper.body_height,
        ) == (620, 380, 15, 55, 80)

        window._planning_started_at = time.perf_counter() - 0.01
        assert window._finish_timing() >= 0.01
        assert window.duration_label.text().startswith("总耗时：")
        assert window.duration_label.text().endswith(" 秒")
    finally:
        window.close()
        app.processEvents()


def test_qtquick3d_playback_only_changes_instance_count(monkeypatch) -> None:
    QtWidgets = pytest.importorskip("PySide6.QtWidgets")
    from PySide6.QtCore import QObject
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from palletizing_algorithm import (
        Order,
        PackingResult,
        PalletPlan,
        PalletSpec,
        Placement,
    )
    from palletizing_viewer.qtquick3d_view import Pallet3DView

    placements = [
        Placement(
            pallet_id=1,
            sequence=index,
            order_id="A",
            box_index=index,
            x=(index - 1) * 210,
            y=0,
            z=0,
            length=200,
            width=150,
            height=100,
            rotation_z_deg=0,
            support_ratio=1.0,
            transition_pose_value=(
                (index - 1) * 210 + 100,
                75,
                220,
                0,
                0,
                0,
            ),
        )
        for index in range(1, 4)
    ]
    result = PackingResult(
        pallet=PalletSpec(700, 400, 500),
        orders=[Order("A", 200, 150, 100, 3)],
        pallets=[PalletPlan(1, placements)],
    )
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    view = Pallet3DView()
    try:
        app.processEvents()
        view.show_result(result, 0, 1, False, True)
        app.processEvents()
        root = view.quick_view.rootObject()
        assert root is not None
        generation = view._generation
        instance_source = root.property("instanceSource")
        assert len(root.property("boxData")) == 3
        assert root.property("visibleCount") == 1
        assert root.property("showTransition") is True
        active_label = root.findChild(QObject, "activeSequenceLabel")
        transition_ghost = root.findChild(QObject, "transitionGhost")
        transition_path = root.findChild(QObject, "transitionPath")
        transition_label = root.findChild(QObject, "transitionLabel")
        assert active_label is not None
        assert transition_ghost is not None
        assert transition_path is not None
        assert transition_label is not None
        assert active_label.property("text") == "#1"
        assert active_label.property("visible") is True
        assert transition_ghost.property("visible") is True
        assert transition_path.property("visible") is True
        assert transition_label.property("text") == "过渡点 #1"

        view.show_result(result, 0, 0, False, True, True)
        app.processEvents()
        assert transition_ghost.property("visible") is False
        assert transition_path.property("visible") is False
        assert transition_label.property("visible") is False

        view.show_result(result, 0, 3, True, True)
        app.processEvents()
        assert view._generation == generation
        assert root.property("instanceSource") == instance_source
        assert root.property("visibleCount") == 3
        assert root.property("showGripper") is True
        assert active_label.property("text") == "#3"
        assert active_label.property("visible") is True
        assert transition_label.property("text") == "过渡点 #3"

        view.show_result(result, 0, 3, True, False)
        app.processEvents()
        assert view._generation == generation
        assert root.property("showLabels") is False
        assert active_label.property("visible") is False
        assert transition_ghost.property("visible") is True

        view.show_result(result, 0, 3, True, False, False)
        app.processEvents()
        assert root.property("showTransition") is False
        assert transition_ghost.property("visible") is False
        assert transition_path.property("visible") is False
        assert transition_label.property("visible") is False

        view.show_result(result, 0, 1, False, True, True, 1)
        app.processEvents()
        active_target = root.findChild(QObject, "activeTargetModel")
        assert active_target is not None
        assert root.property("visibleCount") == 1
        assert root.property("activeIndex") == 1
        assert active_target.property("visible") is True
        assert active_label.property("text") == "#2"
        assert transition_label.property("text") == "过渡点 #2"
    finally:
        view.close()
        app.processEvents()


def test_viewer_follows_host_station_result_and_confirmed_progress(
    tmp_path: Path, monkeypatch
) -> None:
    QtWidgets = pytest.importorskip("PySide6.QtWidgets")
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import QObject
    from palletizing_algorithm import (
        Order,
        PackingResult,
        PalletPlan,
        PalletSpec,
        Placement,
        result_to_contract,
    )
    import palletizing_viewer.qt_app as qt_app
    from palletizing_viewer.settings import DEFAULT_UI_SETTINGS

    monkeypatch.setattr(
        qt_app, "load_ui_settings", lambda: dict(DEFAULT_UI_SETTINGS)
    )
    placements = [
        Placement(
            pallet_id=1,
            sequence=index,
            order_id="LIVE-A",
            box_index=index,
            x=(index - 1) * 210,
            y=0,
            z=0,
            length=200,
            width=150,
            height=100,
            rotation_z_deg=0,
            support_ratio=1.0,
            transition_pose_value=(
                (index - 1) * 210 + 100,
                75,
                220,
                0,
                0,
                0,
            ),
        )
        for index in (1, 2)
    ]
    result = PackingResult(
        pallet=PalletSpec(700, 400, 500),
        orders=[Order("LIVE-A", 200, 150, 100, 2)],
        pallets=[PalletPlan(1, placements)],
    )
    result_path = tmp_path / "live-result.json"
    result_path.write_text(
        json.dumps(result_to_contract(result), ensure_ascii=False),
        encoding="utf-8",
    )
    status_path = tmp_path / "viewer_status.json"
    status_path.write_text(
        json.dumps(
            {
                "schema_version": "1.0",
                "updated_at": "2026-09-05T20:00:00+08:00",
                "host_online": True,
                "active_station_id": 1,
                "preferred_station_id": 1,
                "planning": None,
                "stations": {
                    "1": {
                        "station_id": 1,
                        "state": "WAIT_PLACED",
                        "task_id": "TASK-LIVE",
                        "order_name": "live.xlsx",
                        "result_path": str(result_path),
                        "pallet_no": 1,
                        "placed_count": 1,
                        "active_index": 1,
                        "total_boxes": 2,
                        "alarm": None,
                    },
                    "2": {
                        "station_id": 2,
                        "state": "IDLE",
                        "task_id": None,
                        "order_name": "",
                        "result_path": "",
                        "pallet_no": None,
                        "placed_count": 0,
                        "active_index": None,
                        "total_boxes": 0,
                        "alarm": None,
                    },
                },
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    window = qt_app.WorkbenchWindow(
        host_status_path=status_path,
        follow_host=True,
    )
    try:
        window.show()
        app.processEvents()
        assert window.follow_host_check.isChecked()
        assert not window.playback_slider.isEnabled()
        assert window._host_station_id == 1
        assert window.result is not None
        assert window.result.orders[0].order_id == "LIVE-A"
        assert window.playback_label.text() == "已码放 1 / 2"
        root = window.canvas.quick_view.rootObject()
        assert root is not None
        assert root.property("visibleCount") == 1
        assert root.property("activeIndex") == 1
        active_target = root.findChild(QObject, "activeTargetModel")
        assert active_target is not None
        assert active_target.property("visible") is True
    finally:
        window.close()
        app.processEvents()


@pytest.mark.skipif(os.name != "nt", reason="Windows命名互斥量仅在Windows验证")
def test_viewer_single_instance_mutex_releases_cleanly() -> None:
    from palletizing_viewer.single_instance import SingleInstanceGuard

    name = "Local\\JiajiaWeilong.PalletizingViewer.Test.{}".format(uuid.uuid4().hex)
    first = SingleInstanceGuard(name, "viewer-single-instance-test")
    second = SingleInstanceGuard(name, "viewer-single-instance-test")
    third = SingleInstanceGuard(name, "viewer-single-instance-test")
    try:
        assert first.acquire()
        assert not second.acquire()
        first.release()
        assert third.acquire()
    finally:
        first.release()
        second.release()
        third.release()


def test_duplicate_viewer_start_activates_existing_window(monkeypatch) -> None:
    pytest.importorskip("PySide6.QtWidgets")
    import palletizing_viewer.qt_app as qt_app

    calls = []

    class DuplicateGuard:
        def __init__(self, instance_name: str, window_title: str) -> None:
            calls.append((instance_name, window_title))

        def acquire(self) -> bool:
            return False

        def activate_existing_window(self) -> bool:
            calls.append("activated")
            return True

        def release(self) -> None:
            calls.append("released")

    monkeypatch.setattr(qt_app, "SingleInstanceGuard", DuplicateGuard)
    assert qt_app.main() == 0
    assert calls == [
        (qt_app.VIEWER_INSTANCE_NAME, qt_app.VIEWER_WINDOW_TITLE),
        "activated",
    ]
