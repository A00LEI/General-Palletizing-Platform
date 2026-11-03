from pathlib import Path
from xml.etree import ElementTree

import pytest


@pytest.fixture
def workbench(monkeypatch):
    widgets = pytest.importorskip('PySide6.QtWidgets')
    monkeypatch.setenv('QT_QPA_PLATFORM', 'offscreen')
    import palletizing_viewer.qt_app as ui
    from palletizing_viewer.settings import DEFAULT_UI_SETTINGS
    monkeypatch.setattr(ui, 'load_ui_settings', lambda: dict(DEFAULT_UI_SETTINGS))
    app = widgets.QApplication.instance() or widgets.QApplication([])
    window = ui.WorkbenchWindow()
    window.show()
    app.processEvents()
    yield window, app
    window.close()
    app.processEvents()


def test_dimension_editor_keeps_numeric_model_and_validates(workbench):
    from PySide6.QtWidgets import QStyleOptionViewItem
    window, app = workbench
    table = window.order_table
    index = table.model().index(0, 1)
    delegate = table.itemDelegateForColumn(1)
    editor = delegate.createEditor(table, QStyleOptionViewItem(), index)
    delegate.setEditorData(editor, index)
    assert len(editor.text().split('×')) == 3
    editor.setText('410 × 310 × 210')
    assert editor.hasAcceptableInput()
    delegate.setModelData(editor, table.model(), index)
    assert [table.item(0, c).text() for c in (1, 2, 3)] == ['410', '310', '210']
    assert window._orders_from_table()[0].length == 410
    assert table.item(0, 5).text() == '待计算'
    editor.setText('0 × 300 × 200')
    delegate.setModelData(editor, table.model(), index)
    assert table.item(0, 1).text() == '410'
    editor.setText('invalid')
    assert not editor.hasAcceptableInput()


def test_narrow_window_keeps_controls_accessible(workbench):
    from PySide6.QtCore import QPoint
    window, app = workbench
    window.resize(1180, 720)
    for expanded in (False, True):
        for logs in (False, True):
            window.parameter_toggle.setChecked(expanded)
            window.log_toggle.setChecked(logs)
            app.processEvents()
            canvas_bottom = window.canvas.mapTo(window, QPoint(0, window.canvas.height())).y()
            playback_top = window.playback_slider.mapTo(window, QPoint(0, 0)).y()
            assert canvas_bottom <= playback_top
            assert window.optimize_button.isVisible()
            assert window.optimize_button.mapTo(window, QPoint(0, window.optimize_button.height())).y() < window.height()
            assert window.order_table.isHidden() == expanded
            assert window.parameter_scroll.isVisible() == expanded
            assert window.log_view.isVisible() == logs
            if expanded:
                window.parameter_scroll.ensureWidgetVisible(window.transition_horizontal_factor)
                app.processEvents()
                field = window.transition_horizontal_factor
                point = field.mapTo(window.parameter_scroll.viewport(), field.rect().center())
                assert window.parameter_scroll.viewport().rect().contains(point)
            else:
                preview_bottom = window.carton_preview.mapTo(window.order_detail, QPoint(0, window.carton_preview.height())).y()
                metrics_top = window.detail_metrics.mapTo(window.order_detail, QPoint(0, 0)).y()
                assert preview_bottom <= metrics_top
                window.order_scroll.ensureWidgetVisible(window.detail_foundation)
                app.processEvents()
                point = window.detail_foundation.mapTo(window.order_scroll.viewport(), window.detail_foundation.rect().center())
                assert window.order_scroll.viewport().rect().contains(point)


def test_play_pause_pallet_switch_and_empty_reload(workbench):
    from palletizing_algorithm import PackingResult, PalletPlan
    from viewer_samples import _sample_result
    window, app = workbench
    result = _sample_result()
    result.pallets.append(PalletPlan(2, result.pallets[0].placements[:3]))
    window._on_completed(result)
    assert window.playback_slider.value() == 24
    window.play_button.click()
    assert window.playback_timer.isActive()
    assert window.playback_slider.value() == 0
    window._advance_playback()
    assert window.playback_slider.value() == 1
    window.play_button.click()
    assert not window.playback_timer.isActive()
    window.next_button.click()
    assert window.playback_slider.value() == 2
    window.previous_button.click()
    assert window.playback_slider.value() == 1
    window.pallet_selector.setCurrentIndex(1)
    assert window.playback_slider.maximum() == 3
    assert window.playback_slider.value() == 3
    window._on_completed(PackingResult(pallet=result.pallet, orders=result.orders, pallets=[]))
    assert window.canvas.quick_view.rootObject().property('boxData') == []
    assert not window.play_button.isEnabled()


def test_kraft_batches_preserve_geometry_and_counts():
    from viewer_samples import _sample_result
    from palletizing_viewer.visualization import build_scene_payload, build_instance_xml, build_carton_detail_xml
    from palletizing_algorithm import result_to_contract
    result = _sample_result()
    before = result_to_contract(result)
    boxes = build_scene_payload(result)['boxes']
    original = ElementTree.fromstring(build_instance_xml(boxes))
    kraft = ElementTree.fromstring(build_instance_xml(boxes, kraft=True))
    for a, b in zip(original, kraft):
        assert a.get('position') == b.get('position')
        assert a.get('scale') == b.get('scale')
        assert b.get('color') == '#FFFFFF'
    for kind, per_box in [('bands', 5), ('tape', 3), ('edges', 12)]:
        details = ElementTree.fromstring(build_carton_detail_xml(boxes, kind))
        assert len(details) == len(boxes) * per_box
        assert len(ElementTree.fromstring(build_carton_detail_xml([], kind))) == 0
    assert result_to_contract(result) == before


def test_packaged_texture_and_detail_visibility(workbench):
    from PySide6.QtCore import QObject
    from PySide6.QtGui import QImage
    from viewer_samples import _sample_result
    import palletizing_viewer
    window, app = workbench
    asset = Path(palletizing_viewer.__file__).parent / 'qml/textures/kraft.png'
    assert not QImage(str(asset)).isNull()
    window._on_completed(_sample_result())
    root = window.canvas.quick_view.rootObject()
    generation = window.canvas._generation
    for n in (24, 1, 0, 12):
        window.playback_slider.setValue(n)
        app.processEvents()
        for name, multiplier in [('bandInstances', 5), ('tapeInstances', 3), ('edgeInstances', 12)]:
            assert root.findChild(QObject, name).property('instanceCountOverride') == n * multiplier
    assert window.canvas._generation == generation
    window.canvas._on_box_picked(0)
    assert root.property('activeIndex') == 11
    assert root.property('selectedIndex') == 0


def test_order_columns_follow_splitter_without_quantity_blank(workbench):
    window, app = workbench
    table = window.order_table
    window.resize(1440, 900)
    name_widths = []
    for sidebar in (350, 390, 600):
        window.main_splitter.setSizes([sidebar, 1400 - sidebar])
        app.processEvents()
        header = table.horizontalHeader()
        assert sum(table.columnWidth(c) for c in (0, 1, 4)) == table.viewport().width()
        assert header.sectionViewportPosition(4) + header.sectionSize(4) == table.viewport().width()
        assert 40 <= table.columnWidth(4) <= 80
        assert table.columnWidth(1) == 158
        name_widths.append(table.columnWidth(0))
    assert name_widths == sorted(name_widths)
    assert name_widths[-1] - name_widths[0] > 200
    table.horizontalHeader().resizeSection(1, 180)
    app.processEvents()
    assert sum(table.columnWidth(c) for c in (0, 1, 4)) == table.viewport().width()


def test_preview_tracks_selection_dimensions_and_result_palette(workbench):
    from viewer_samples import _sample_result
    from palletizing_viewer.visualization import build_scene_payload
    window, app = workbench
    result = _sample_result()
    window._on_completed(result)
    table, preview = window.order_table, window.carton_preview
    colors = build_scene_payload(result)['orderColors']
    for row in range(table.rowCount()):
        table.selectRow(row)
        app.processEvents()
        assert preview.color == colors[table.item(row, 0).text()].lower()
        assert preview.dimensions == tuple(float(table.item(row, c).text()) for c in (1, 2, 3))
        assert not preview.grab().isNull()
    # Edits update the schematic, but do not recolor the still-displayed result.
    previous_color = preview.color
    table.item(table.currentRow(), 1).setText('888')
    app.processEvents()
    assert preview.dimensions[0] == 888
    assert preview.color == previous_color
    table.item(table.currentRow(), 1).setText('invalid')
    app.processEvents()
    assert preview.dimensions is None
    table.selectRow(0)
    table.clearSelection()
    assert preview.dimensions is None
    table.setRowCount(0)
    window._update_order_detail()
    assert preview.dimensions is None


def test_preview_is_cached_and_keeps_dimension_ratios(workbench):
    window, app = workbench
    preview = window.carton_preview
    preview.set_carton((800, 200, 100), '#2473B6', '测试规格')
    first = preview.grab().toImage()
    first_schematic = preview._image.copy()
    generation = preview._render_count
    preview.set_carton((800, 200, 100), '#2473B6', '相同尺寸颜色')
    assert preview.grab().toImage() == first
    assert preview._render_count == generation
    preview.set_carton((100, 200, 800), '#2473B6')
    tall = preview.grab().toImage()
    tall_schematic = preview._image.copy()
    assert tall != first
    assert preview._render_count == generation + 1
    # Measure the nontransparent carton, excluding the bottom caption.
    def silhouette(image):
        dpr = image.devicePixelRatio()
        pixels = [(x, y) for y in range(int((preview.height() - 24) * dpr))
                  for x in range(image.width()) if image.pixelColor(x, y).alpha() > 128]
        return (max(x for x, y in pixels) - min(x for x, y in pixels),
                max(y for x, y in pixels) - min(y for x, y in pixels))
    wide_w, wide_h = silhouette(first_schematic)
    tall_w, tall_h = silhouette(tall_schematic)
    assert wide_w > wide_h
    assert tall_h > tall_w * 2
    for dimensions in (None, (0, 100, 20), (-1, 1, 1), (float('nan'), 1, 1),
                       (float('inf'), 1, 1), ('', 2, 3), (1, 2)):
        preview.set_carton(dimensions, '#2473B6')
        assert preview.dimensions is None
        assert not preview.grab().isNull()


def test_sku_band_height_and_overhead_marker():
    from viewer_samples import _sample_result
    from palletizing_viewer.visualization import (
        CARTON_BAND_INSTANCE_COUNT, build_scene_payload, build_carton_detail_xml, carton_band_height,
    )
    assert carton_band_height(200) == 36
    assert carton_band_height(800) == 60
    assert carton_band_height(20) <= 20 * .28
    boxes = build_scene_payload(_sample_result())['boxes']
    details = ElementTree.fromstring(build_carton_detail_xml(boxes, 'bands'))
    assert CARTON_BAND_INSTANCE_COUNT == 5
    for i, box in enumerate(boxes):
        markings = list(details)[i * 5:(i + 1) * 5]
        assert all(item.get('color') == box['color'] for item in markings)
        px, py, pz = (float(v) for v in markings[4].get('position').split())
        assert py == pytest.approx(box['positionY'] + box['height'] / 2 + .7)
        assert abs(px - box['positionX']) < box['length'] / 2
        assert abs(pz - box['positionZ']) < box['width'] / 2
