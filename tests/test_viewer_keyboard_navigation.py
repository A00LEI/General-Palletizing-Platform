"""Viewer-only navigation and launch defaults; no service or planning required."""
import json
import os
import sys
from pathlib import Path

import pytest


@pytest.fixture
def playback_window(monkeypatch):
    widgets = pytest.importorskip("PySide6.QtWidgets")
    if os.environ.get("PALLETIZING_VIEWER_NATIVE_TEST") != "1":
        monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    import palletizing_viewer.qt_app as ui
    from palletizing_viewer.settings import DEFAULT_UI_SETTINGS
    from palletizing_algorithm import Order, PackingResult, PalletPlan, PalletSpec, Placement

    monkeypatch.setattr(ui, "load_ui_settings", lambda: dict(DEFAULT_UI_SETTINGS))
    app = widgets.QApplication.instance() or widgets.QApplication([])
    window = ui.WorkbenchWindow()
    result = PackingResult(
        pallet=PalletSpec(1000, 500, 1000),
        orders=[Order("KEYBOARD-SAMPLE", 200, 150, 100, 6)],
        pallets=[PalletPlan(pallet, [
            Placement(
                pallet_id=pallet, sequence=step, order_id="KEYBOARD-SAMPLE",
                box_index=(pallet - 1) * 3 + step,
                x=(step - 1) * 210, y=0, z=0,
                length=200, width=150, height=100,
                rotation_z_deg=0, support_ratio=1.0,
                transition_pose_value=((step - 1) * 210 + 100, 75, 220, 0, 0, 0),
            ) for step in range(1, 4)
        ]) for pallet in (1, 2)],
    )
    window._on_completed(result)
    window.show()
    app.processEvents()
    yield window, app, result
    window.close()
    app.processEvents()


def test_source_viewer_entry_defaults_to_manual_replay(monkeypatch):
    pytest.importorskip("PySide6.QtWidgets")
    import palletizing_viewer.qt_app as ui
    from palletizing_viewer.main import main

    root = Path(__file__).resolve().parents[1]
    arguments = {}

    def fake_ui(**kwargs):
        arguments.update(kwargs)
        return 0

    monkeypatch.delenv("PALLETIZING_HOST_STATUS", raising=False)
    monkeypatch.setattr(sys, "argv", [str(root / "viewer/run_viewer.py")])
    monkeypatch.setattr(ui, "main", fake_ui)
    assert main() == 0
    assert arguments == {
        "host_status_path": root / "runtime/host_workbench/viewer_status.json",
        "follow_host": False,
    }


def test_host_status_path_does_not_enable_follow_on_start(tmp_path, monkeypatch):
    widgets = pytest.importorskip("PySide6.QtWidgets")
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    import palletizing_viewer.qt_app as ui
    from palletizing_viewer.settings import DEFAULT_UI_SETTINGS

    monkeypatch.setattr(ui, "load_ui_settings", lambda: dict(DEFAULT_UI_SETTINGS))
    status_path = tmp_path / "viewer_status.json"
    status_path.write_text(json.dumps({
        "schema_version": "1.0", "host_online": True,
        "active_station_id": 1, "preferred_station_id": 1,
        "stations": {str(i): {
            "station_id": i, "state": "IDLE", "placed_count": 0,
            "total_boxes": 0, "result_path": "", "order_name": "",
            "task_id": None, "pallet_no": None, "active_index": None,
            "alarm": None,
        } for i in (1, 2)},
    }), encoding="utf-8")
    app = widgets.QApplication.instance() or widgets.QApplication([])
    window = ui.WorkbenchWindow(host_status_path=status_path)
    try:
        app.processEvents()
        assert window.follow_host_check.isEnabled()
        assert not window.follow_host_check.isChecked()
        assert window._host_status is not None
        assert window._host_station_id is None
        assert window.result is None
        window.follow_host_check.click()
        assert window.follow_host_check.isChecked()
        assert not window.playback_slider.isEnabled()
        window.follow_host_check.click()
        assert window.playback_slider.isEnabled()
    finally:
        window.close()
        app.processEvents()


@pytest.mark.parametrize("surface", ["slider", "quick", "container", "view"])
def test_arrow_keys_step_once_after_clicking_playback_surfaces(playback_window, surface):
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest

    window, app, result = playback_window
    target = {
        "slider": window.playback_slider,
        "quick": window.canvas.quick_view,
        "container": window.canvas._container,
        "view": window.canvas,
    }[surface]
    QTest.mouseClick(target, Qt.LeftButton, pos=QPoint(20, 20))
    app.processEvents()
    window.playback_slider.setValue(1)
    root = window.canvas.quick_view.rootObject()
    for key, expected in ((Qt.Key_Right, 2), (Qt.Key_Left, 1),
                          (Qt.Key_Up, 2), (Qt.Key_Down, 1)):
        QTest.keyClick(target, key)
        app.processEvents()
        assert window.playback_slider.value() == expected
        assert root.property("visibleCount") == expected
        assert window.playback_label.text() == f"{expected} / 3"
    for count, keys in ((0, (Qt.Key_Left, Qt.Key_Down)),
                        (3, (Qt.Key_Right, Qt.Key_Up))):
        window.playback_slider.setValue(count)
        for key in keys:
            QTest.keyClick(target, key)
            assert window.playback_slider.value() == count
        assert window.pallet_selector.currentIndex() == 0
    window.pallet_selector.setCurrentIndex(1)
    QTest.keyClick(target, Qt.Key_Left)
    assert window.pallet_selector.currentIndex() == 1
    assert window.playback_slider.value() == 2


def test_scene_keys_pause_playback_but_never_override_host_progress(playback_window):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    window, app, _ = playback_window
    window.play_button.click()
    assert window.playback_timer.isActive()
    window.canvas.quick_view.requestActivate()
    QTest.mouseClick(window.canvas.quick_view, Qt.LeftButton)
    app.processEvents()
    before = window.playback_slider.value()
    QTest.keyClick(window.canvas.quick_view, Qt.Key_Right)
    assert window.playback_slider.value() == before + 1
    assert not window.playback_timer.isActive()
    assert not window.play_button.isChecked()
    window._set_follow_host(True)
    before = window.playback_slider.value()
    for key in (Qt.Key_Left, Qt.Key_Down, Qt.Key_Right, Qt.Key_Up):
        QTest.keyClick(window.canvas.quick_view, key)
        assert window.playback_slider.value() == before
    window._set_follow_host(False)
    QTest.keyClick(window.canvas.quick_view, Qt.Key_Right)
    assert window.playback_slider.value() == before + 1


def test_scene_navigation_is_local_and_does_not_change_camera_or_result(playback_window):
    from PySide6.QtCore import QEvent, QObject, Qt
    from PySide6.QtGui import QKeyEvent
    from PySide6.QtTest import QTest
    from palletizing_algorithm import result_to_contract

    window, app, result = playback_window
    before_result = result_to_contract(result)
    window.playback_slider.setValue(1)
    emitted = []
    window.canvas.playback_step_requested.connect(emitted.append)
    # Shortcut arbitration accepts but does not step (the KeyPress steps once).
    event = QKeyEvent(QEvent.ShortcutOverride, Qt.Key_Right, Qt.NoModifier)
    app.sendEvent(window.canvas.quick_view, event)
    assert event.isAccepted()
    assert emitted == []
    assert window.playback_slider.value() == 1
    for modifier in (Qt.ControlModifier, Qt.ShiftModifier, Qt.AltModifier):
        QTest.keyClick(window.canvas.quick_view, Qt.Key_Right, modifier)
    assert emitted == []
    assert window.playback_slider.value() == 1
    root = window.canvas.quick_view.rootObject()
    camera = root.findChild(QObject, "cameraNode")
    origin = root.findChild(QObject, "cameraOrigin")
    camera_pose = (camera.property("position"), origin.property("position"),
                   origin.property("eulerRotation"))
    QTest.keyClick(window.canvas.quick_view, Qt.Key_Right)
    assert emitted == [1]
    assert camera_pose == (camera.property("position"), origin.property("position"),
                           origin.property("eulerRotation"))
    window.order_table.setCurrentCell(0, 0)
    window.order_table.setFocus()
    QTest.keyClick(window.order_table, Qt.Key_Down)
    # Table arrows retain the pre-existing SKU locate/highlight action, not replay.
    assert window._highlighted_sku == "KEYBOARD-SAMPLE"
    assert emitted == [1]
    window.playback_slider.setValue(1)
    window.parameter_toggle.setChecked(True)
    window.box_gap.setFocus()
    gap = window.box_gap.value()
    QTest.keyClick(window.box_gap, Qt.Key_Up)
    assert window.box_gap.value() > gap
    assert window.playback_slider.value() == 1
    assert emitted == [1]
    assert result_to_contract(result) == before_result


def test_scene_arrow_keys_are_safe_without_a_loaded_result(playback_window):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from palletizing_algorithm import PackingResult

    window, app, result = playback_window
    window._on_completed(PackingResult(pallet=result.pallet, orders=[], pallets=[]))
    for key in (Qt.Key_Left, Qt.Key_Right, Qt.Key_Up, Qt.Key_Down):
        QTest.keyClick(window.canvas.quick_view, key)
        assert window.playback_slider.value() == 0
    assert not window.playback_timer.isActive()


@pytest.mark.skipif(os.environ.get("PALLETIZING_VIEWER_NATIVE_TEST") != "1",
                    reason="Requires an explicit native Windows/Direct3D test run")
def test_native_click_transfers_keyboard_focus_between_slider_and_3d(playback_window):
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    window, app, _ = playback_window
    window.activateWindow()
    QTest.qWait(200)
    QTest.mouseClick(window.playback_slider, Qt.LeftButton, pos=QPoint(20, 5))
    app.processEvents()
    window.playback_slider.setValue(1)
    assert QApplication.focusWidget() is window.playback_slider
    QTest.keyClick(QApplication.focusWidget(), Qt.Key_Right)
    assert window.playback_slider.value() == 2
    QTest.mouseClick(window.canvas.quick_view, Qt.LeftButton, pos=QPoint(30, 30))
    QTest.qWait(100)
    assert QApplication.focusWindow() is window.canvas.quick_view
    QTest.keyClick(QApplication.focusWindow(), Qt.Key_Left)
    assert window.playback_slider.value() == 1
    QTest.keyClick(QApplication.focusWindow(), Qt.Key_Up)
    assert window.playback_slider.value() == 2
    assert window.canvas.renderer_name == "Direct3D 11"
    image = window.canvas.grab_image()
    assert not image.isNull()
    colors = {image.pixelColor(x, y).rgba()
              for x in range(0, image.width(), max(1, image.width() // 40))
              for y in range(0, image.height(), max(1, image.height() // 40))}
    assert len(colors) > 10  # Real 3D frame, not an empty native window.
