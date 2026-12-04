"""Read-only Viewer inspection: no planning service or production Host needed."""
from pathlib import Path
from xml.etree import ElementTree

import pytest


@pytest.fixture
def inspection(monkeypatch):
    widgets = pytest.importorskip("PySide6.QtWidgets")
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    import palletizing_viewer.qt_app as ui
    from palletizing_viewer.settings import DEFAULT_UI_SETTINGS
    from palletizing_algorithm import Order, PackingResult, PalletPlan, PalletSpec, Placement
    monkeypatch.setattr(ui, "load_ui_settings", lambda: dict(DEFAULT_UI_SETTINGS))
    app = widgets.QApplication.instance() or widgets.QApplication([])
    window = ui.WorkbenchWindow()

    def box(pallet, seq, sku, index, x=0, z=0):
        return Placement(pallet, seq, sku, index, x, 52.5, z,
                         200, 140, 80, 90, .96,
                         transition_pose_value=(x + 100, 200, z + 240, 0, 0, 90))

    result = PackingResult(
        pallet=PalletSpec(1300, 1100, 1500),
        orders=[Order("SKU-A", 200, 140, 80, 2), Order("SKU-B", 200, 140, 80, 3),
                Order("NO-PLACEMENT", 200, 140, 80, 1)],
        pallets=[PalletPlan(10, [box(10, 1, "SKU-A", 1)]),
                 PalletPlan(20, [box(20, 1, "SKU-A", 2), box(20, 2, "SKU-B", 1, 220),
                                box(20, 3, "SKU-B", 2, 120.25, 210.5)]),
                 PalletPlan(30, [box(30, 1, "SKU-B", 3)])],
    )
    window._on_completed(result)
    window.show()
    app.processEvents()
    yield window, app, result
    window.close()
    app.processEvents()


def click_row(window, app, row):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    table = window.order_table
    table.scrollToItem(table.item(row, 0))
    app.processEvents()
    QTest.mouseClick(table.viewport(), Qt.LeftButton, pos=table.visualItemRect(table.item(row, 0)).center())
    app.processEvents()


def test_viewer_sku_user_activation_not_programmatic_selection(inspection):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    window, app, result = inspection
    assert window.sku_focus_bar.isHidden()
    window.order_table.selectRow(1)
    window._populate_orders(result)
    app.processEvents()
    assert window.pallet_selector.currentIndex() == 0
    assert window._highlighted_sku == ""
    # Clicking an already selected row must still locate it.
    click_row(window, app, 1)
    assert window.pallet_selector.currentIndex() == 1
    assert window.playback_slider.value() == 3
    assert window._highlighted_sku == "SKU-B"
    assert "20、30" in window.sku_focus_label.text()
    assert "2/2" in window.sku_focus_label.text()
    window.order_table.setFocus()
    QTest.keyClick(window.order_table, Qt.Key_Up)
    app.processEvents()
    assert window._highlighted_sku == "SKU-A"
    assert window.pallet_selector.currentIndex() == 0


def test_viewer_sku_batches_follow_replay_pallets_and_clear(inspection):
    from PySide6.QtCore import QObject
    from palletizing_algorithm import result_to_contract
    window, app, result = inspection
    before = result_to_contract(result)
    window.play_button.click()
    assert window.playback_timer.isActive()
    click_row(window, app, 1)
    assert not window.playback_timer.isActive()
    root = window.canvas.quick_view.rootObject()
    instances = root.findChild(QObject, "skuOutlineInstances")
    source = root.property("skuOutlineSource")
    batch = Path(source.toLocalFile())
    assert len(ElementTree.fromstring(batch.read_text(encoding="utf-8"))) == 24
    stamp = batch.stat().st_mtime_ns
    generation = window.canvas._generation
    for visible, expected in [(3, 2), (2, 1), (1, 0), (0, 0), (3, 2)]:
        window.playback_slider.setValue(visible)
        app.processEvents()
        assert root.property("highlightedVisibleCount") == expected
        assert instances.property("instanceCountOverride") == expected * 12
        assert root.findChild(QObject, "skuOutlineModel").property("visible") == (expected > 0)
        assert root.property("skuOutlineSource") == source
    assert window.canvas._generation == generation
    assert batch.stat().st_mtime_ns == stamp
    window.canvas._on_box_picked(0)
    assert window._highlighted_sku == "SKU-B"
    assert root.property("activeIndex") == 2
    window.pallet_selector.setCurrentIndex(2)
    assert root.property("highlightedOrderId") == "SKU-B"
    assert root.property("highlightedVisibleCount") == 1
    window.pallet_selector.setCurrentIndex(0)
    assert root.property("highlightedVisibleCount") == 0
    window.clear_sku_button.click()
    assert root.property("highlightedOrderId") == ""
    assert instances.property("instanceCountOverride") == 0
    assert window.sku_focus_bar.isHidden()
    assert result_to_contract(result) == before


def test_viewer_selected_pose_survives_refresh_and_clears_on_rewind(inspection):
    window, app, result = inspection
    window.pallet_selector.setCurrentIndex(1)
    window.canvas._on_box_picked(2)
    selected = result.pallets[1].placements[2]
    expected = "码放点（上表面中心）  X=220.2   Y=122.5   Z=290.5 mm"
    assert window.placement_coordinates.text() == expected
    assert "已选箱 #3" in window.selection_label.text()
    assert str(selected.placement_pose) in window.placement_coordinates.toolTip()
    window.gripper_check.toggle()
    window.labels_check.toggle()
    window.transition_check.toggle()
    assert window.placement_coordinates.text() == expected
    assert window.canvas.selected_placement is selected
    window.playback_slider.setValue(2)
    assert window.canvas.selected_placement is None
    assert "当前箱 #2" in window.selection_label.text()
    window.playback_slider.setValue(0)
    assert window.placement_coordinates.text() == ""
    assert window.placement_coordinates.toolTip() == ""
    window.playback_slider.setValue(3)
    assert "当前箱 #3" in window.selection_label.text()
    assert window.canvas.selected_placement is None


def test_viewer_sku_stale_absent_and_new_result(inspection):
    from palletizing_algorithm import PackingResult
    window, app, result = inspection
    click_row(window, app, 1)
    window.order_table.item(1, 1).setText("201")
    assert not window._highlighted_sku
    click_row(window, app, 0)
    assert "订单已修改" in window.sku_focus_label.text()
    assert window.pallet_selector.currentIndex() == 1
    window.order_table.item(1, 1).setText("200")
    click_row(window, app, 2)
    assert "没有该 SKU" in window.sku_focus_label.text()
    assert window.pallet_selector.currentIndex() == 1
    click_row(window, app, 1)
    window._on_completed(PackingResult(pallet=result.pallet, orders=result.orders, pallets=[]))
    assert not window._highlighted_sku
    assert window.canvas.selected_placement is None
    assert window.placement_coordinates.text() == ""
    assert window.placement_coordinates.toolTip() == ""
    assert not window._sku_pallets
    window.result = None
    click_row(window, app, 0)
    assert "暂无规划结果" in window.sku_focus_label.text()


def test_viewer_sku_host_follow_does_not_jump_or_publish_future_boxes(inspection, tmp_path):
    import json
    from PySide6.QtCore import QObject
    from palletizing_algorithm import result_to_contract
    window, app, result = inspection
    result_path = tmp_path / "host-result.json"
    result_path.write_text(json.dumps(result_to_contract(result)), encoding="utf-8")
    window._host_status_path = tmp_path / "unused-status.json"
    window.follow_host_check.setEnabled(True)
    window._host_status = {"active_station_id": 1, "host_online": True, "stations": {
        "1": {"state": "WAIT_PLACED", "result_path": str(result_path),
              "pallet_no": 20, "placed_count": 1, "active_index": 1},
    }}
    window.follow_host_check.setChecked(True)
    root = window.canvas.quick_view.rootObject()
    assert window.pallet_selector.currentIndex() == 1
    assert window.playback_slider.value() == 1
    assert root.property("activeIndex") == 1
    click_row(window, app, 1)
    assert window.pallet_selector.currentIndex() == 1
    assert window.playback_slider.value() == 1
    assert root.property("highlightedVisibleCount") == 0  # B starts at sequence 2.
    assert root.property("visibleCount") == 1
    assert root.property("activeIndex") == 1
    assert "取消跟随" in window.sku_focus_label.text()
    window._host_status["stations"]["1"].update(placed_count=2, active_index=2)
    window._apply_host_status()
    assert root.property("highlightedVisibleCount") == 1
    window._host_status["stations"]["1"].update(pallet_no=30, placed_count=0, active_index=0)
    window._apply_host_status()
    assert window.pallet_selector.currentIndex() == 2
    assert root.property("highlightedVisibleCount") == 0
    assert root.findChild(QObject, "skuOutlineInstances").property("instanceCountOverride") == 0
    window.follow_host_check.setChecked(False)
    click_row(window, app, 1)
    assert window.pallet_selector.currentIndex() == 1
    assert window.playback_slider.value() == 3


def test_viewer_all_parameters_have_accessible_help_and_fit_small_window(inspection):
    from PySide6.QtCore import QPoint
    from PySide6.QtWidgets import QToolTip
    from palletizing_viewer.parameter_help import PARAMETER_HELP
    window, app, result = inspection
    window.resize(1180, 720)
    window.main_splitter.setSizes([350, 800])
    window.parameter_toggle.setChecked(True)
    window.log_toggle.setChecked(True)
    app.processEvents()
    assert set(window.parameter_help_buttons) == set(PARAMETER_HELP)
    assert len(PARAMETER_HELP) == 16
    assert 'strict_construction_height' not in PARAMETER_HELP
    assert not hasattr(window, 'strict_construction_height')
    for key, button in window.parameter_help_buttons.items():
        assert button.accessibleName().endswith("说明")
        for word in ("默认值", "界面允许范围", "Viewer", "Host"):
            assert word in button.toolTip()
        assert getattr(window, key).toolTip() == button.toolTip()
        window.parameter_scroll.ensureWidgetVisible(button)
        app.processEvents()
        point = button.mapTo(window.parameter_scroll.viewport(), button.rect().center())
        assert window.parameter_scroll.viewport().rect().contains(point)
    assert "填 0 表示不设上限" in window.parameter_help_buttons["node_limit"].toolTip()
    assert "每侧" in window.parameter_help_buttons["gripper_clearance"].toolTip()
    button = window.parameter_help_buttons["transition_height_factor"]
    window.parameter_scroll.ensureWidgetVisible(button)
    button.click()
    app.processEvents()
    assert "240 mm" in QToolTip.text()
    QToolTip.hideText()
    assert window.optimize_button.mapTo(window, QPoint(0, window.optimize_button.height())).y() < window.height()


def test_viewer_inspection_small_window_with_live_notice_and_stale_parameters(inspection):
    from PySide6.QtCore import QPoint, QSignalBlocker
    window, app, result = inspection
    window.resize(1180, 720)
    window.main_splitter.setSizes([350, 800])
    window.log_toggle.setChecked(True)
    # A different parameter set remains explicitly marked as stale, but the
    # unchanged order can still be inspected without mutating its old result.
    window.box_gap.setValue(20)
    with QSignalBlocker(window.follow_host_check):
        window.follow_host_check.setChecked(True)
    window._host_station_id = 1
    window._live_placed_count = 1
    window._live_active_index = 0
    click_row(window, app, 0)
    assert not window.result_state_label.isHidden()
    assert not window.sku_focus_bar.isHidden()
    canvas_bottom = window.canvas.mapTo(window, QPoint(0, window.canvas.height())).y()
    slider_top = window.playback_slider.mapTo(window, QPoint(0, 0)).y()
    assert canvas_bottom <= slider_top
    label_bottom = window.placement_coordinates.mapTo(window, QPoint(0, window.placement_coordinates.height())).y()
    log_top = window.log_toggle.mapTo(window, QPoint(0, 0)).y()
    assert label_bottom < log_top


def test_viewer_focus_precedence_restore_and_camera_width(inspection):
    from PySide6.QtCore import QObject
    window, app, result = inspection
    click_row(window, app, 1)
    root = window.canvas.quick_view.rootObject()
    camera = root.findChild(QObject, "cameraNode")
    playback = root.findChild(QObject, "playbackOutline")
    def legend(sku):
        pending = [root]
        while pending:
            item = pending.pop()
            if item.objectName() == "skuLegend_" + sku:
                return item
            pending.extend(item.childItems())
        raise AssertionError("Missing legend: " + sku)
    assert root.property("skuFocusActive")
    assert not playback.property("visible")  # Current B keeps the GROUP blue.
    assert legend("SKU-B").property("focused")
    assert not legend("SKU-A").property("focused")
    sources = [root.property(name + "Source") for name in ("instance", "bands", "tape", "edges")]
    stamps = [Path(source.toLocalFile()).stat().st_mtime_ns for source in sources]
    width = root.property("outlineWidth")
    camera.setProperty("z", camera.property("z") * .75)
    app.processEvents()
    assert root.property("outlineWidth") == pytest.approx(width * .75)
    assert 1.6 <= root.property("outlineWidth") <= 18
    window.canvas._on_box_picked(1)
    assert root.property("selectedBoxIsVisible")
    assert root.property("highlightedOrderId") == "SKU-B"
    assert not playback.property("visible")
    window.playback_slider.setValue(1)
    assert not root.property("skuFocusActive")  # No visible B: retain context colors.
    assert playback.property("visible")
    window.playback_slider.setValue(3)
    assert root.property("skuFocusActive")
    window.clear_sku_button.click()
    assert root.property("highlightedSkuIndex") == -1
    assert not root.property("skuFocusActive")
    assert playback.property("visible")
    assert not legend("SKU-B").property("focused")
    assert [Path(source.toLocalFile()).stat().st_mtime_ns for source in sources] == stamps


def test_viewer_focus_instance_indices_preserve_pick_order_and_edge_axes(inspection):
    from palletizing_viewer.visualization import build_scene_payload, build_instance_xml, build_carton_detail_xml
    window, app, result = inspection
    indices = {}
    for pallet in range(3):
        boxes = build_scene_payload(result, pallet)["boxes"]
        body = ElementTree.fromstring(build_instance_xml(boxes, kraft=True))
        for box, instance in zip(boxes, body):
            custom = [float(v) for v in instance.get("custom").split()]
            assert custom[:3] == [box["sequence"], box["boxIndex"], box["rotationZ"]]
            assert custom[3] == indices.setdefault(box["orderId"], box["skuIndex"])
        for kind, count in (("bands", 5), ("tape", 3), ("edges", 12), ("highlight", 12)):
            details = ElementTree.fromstring(build_carton_detail_xml(boxes, kind))
            for i, instance in enumerate(details):
                custom = [float(v) for v in instance.get("custom").split()]
                assert custom[3] == boxes[i // count]["skuIndex"]
                if kind == "highlight":
                    assert sum(custom[:3]) == 1
                    scale = [float(v) for v in instance.get("scale").split()]
                    for axis, long_axis in enumerate(custom[:3]):
                        if not long_axis:
                            assert scale[axis] == .01  # Shader scales width, not length.
                    assert instance.get("color") == "#246BCE"


def test_viewer_focus_shaders_are_packaged_and_opaque():
    import palletizing_viewer
    root = Path(palletizing_viewer.__file__).parent
    for name in ("focus.vert", "focus.frag", "focus_unlit.frag", "outline.vert", "outline.frag"):
        shader = (root / "qml/shaders" / name).read_text(encoding="utf-8")
        assert "void MAIN()" in shader
        assert "SCREEN_TEXTURE" not in shader  # No extra scene-copy pass.
    material = (root / "qml/FocusMaterial.qml").read_text(encoding="utf-8")
    assert "sourceBlend" not in material
    assert "depthDrawMode" not in material
    assert "1.0)" in (root / "qml/shaders/focus.frag").read_text(encoding="utf-8")
    config = (root.parents[1] / "pyproject.toml").read_text(encoding="utf-8")
    assert '"qml/shaders/*.vert"' in config and '"qml/shaders/*.frag"' in config
