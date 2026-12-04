from copy import deepcopy
from pathlib import Path

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication,QDialog,QMessageBox,QPlainTextEdit

from pallet_host.plc_demo import SimulationRig
from pallet_host.plc_test_ui import PlcTestWindow,TestParametersDialog
from .test_plc_gui import pump
from .test_plc_workbench_settings import workbook

ROOT = Path(__file__).resolve().parents[2]


def test_import_edit_save_known_wrong_code_rescan_and_restore_gui(tmp_path,monkeypatch):
    rig = SimulationRig(tmp_path/'run',ROOT,interactive=True)
    store = tmp_path/'saved_settings.json'
    source = workbook(tmp_path/'同事订单.xlsx',[('订单甲',300,200,80,1),('订单乙',360,240,90,1)])
    app = QApplication.instance() or QApplication([])
    window = PlcTestWindow(rig,ROOT,settings_path=store,library=tmp_path/'library')
    window.show()
    completed = False
    try:
        from PySide6.QtWidgets import QFileDialog
        monkeypatch.setattr(QFileDialog,'getOpenFileName',lambda *args,**kwargs:(str(source),'Excel订单 (*.xlsx)'))
        window.import_button.click()
        pump(app,lambda: window.imported is not None and not window._workers)
        pump(app,lambda: window.parameters_button.isEnabled())
        assert '同事订单.xlsx' in window.order_label.text()
        assert '2 SKU / 2 箱' in window.order_label.text()
        dialog_errors = []
        def edit():
            try:
                dialog = window.findChild(TestParametersDialog)
                assert dialog is not None
                dialog.fields['pallet','length_mm'].setValue(900)
                dialog.fields['pallet','width_mm'].setValue(700)
                dialog.fields['pallet','max_height_mm'].setValue(1200)
                dialog.fit()
                assert dialog.fields['gripper','length_mm'].value()==360
                assert dialog.fields['gripper','width_mm'].value()==240
                for row in range(dialog.table.rowCount()):
                    sku = dialog.table.item(row,0).text()
                    if sku in {'订单甲','订单乙'}:
                        dialog.table.cellWidget(row,3).setPlainText('000A001' if sku=='订单甲' else '000B002')
                dialog.save()
            except Exception as error:
                dialog_errors.append(str(error))
                dialog = window.findChild(TestParametersDialog)
                if dialog: dialog.reject()
        QTimer.singleShot(30,edit)
        window.parameters_button.click()
        assert not dialog_errors
        pump(app,lambda: store.exists() and not window._workers)
        assert window.settings_store.load()['materials']['订单甲']==['000A001']
        window.automatic.setChecked(False)
        pump(app,lambda: window.start_button.isEnabled())
        window.start_button.click()
        pump(app,lambda: rig.controller.interlock.owner and rig.controller.interlock.owner.phase=='scan' and not window._workers)
        pump(app,lambda: window.other_code.count()>0)
        owner = rig.controller.interlock.owner
        expected = owner.sku
        other = '订单乙' if expected=='订单甲' else '订单甲'
        index = next(i for i in range(window.other_code.count()) if window.other_code.itemData(i)['sku']==other)
        window.other_code.setCurrentIndex(index)
        window.scan_buttons['other'].click()
        pump(app,lambda: rig.controller.interlock.owner.phase=='scan_rejected')
        assert not rig.completed
        assert other in window.station_widgets[owner.station]['scan'].text()
        assert not window.start_button.isEnabled()
        active_codes = deepcopy(rig.controller.catalog.materials)
        def edit_future():
            dialog = window.findChildren(TestParametersDialog)[-1]
            dialog.fields['pallet','length_mm'].setValue(1100)
            for row in range(dialog.table.rowCount()):
                if dialog.table.item(row,0).text()==expected:
                    dialog.table.cellWidget(row,3).setPlainText('FUTURE-CODE')
            dialog.save()
        QTimer.singleShot(30,edit_future)
        window.parameters_button.click()
        pump(app,lambda:not window._workers)
        assert window.settings_store.load()['pallet']['length_mm']==1100
        assert rig.controller.catalog.materials==active_codes
        assert rig.manager.config.default_plan['pallet']['length_mm']==900
        window.station_widgets[owner.station]['buttons']['重读当前箱'].click()
        pump(app,lambda: rig.controller.interlock.owner.phase=='scan' and rig.controller.interlock.owner.attempt==2)
        pump(app,lambda: window.scan_buttons['correct'].isEnabled())
        window.scan_buttons['correct'].click()
        pump(app,lambda: len(rig.completed)==1 and rig.controller.interlock.owner and rig.controller.interlock.owner.phase=='scan')
        pump(app,lambda: window.scan_buttons['correct'].isEnabled())
        window.scan_buttons['correct'].click()
        pump(app,lambda: len(rig.completed)==2 and rig.idle_for_settings())
        assert not rig.errors
        changes = [x for x in rig.plc.control('status')['commands'] if x['command_kind']==2]
        assert {(x['target_length'],x['target_width']) for x in changes}=={(300,200),(360,240)}
        assert len(changes)==2
        assert rig.manager.config.default_plan['pallet']['length_mm']==900
        assert rig.manager.config.default_plan['gripper']['length_mm']==360
        assert '已保存' in window.parameters_label.text()
        completed = True
    finally:
        monkeypatch.setattr(QMessageBox,'question',lambda *args:QMessageBox.Yes)
        pump(app,lambda:not window._workers)
        window.close()
        rig.close()
        app.processEvents()
    assert completed
    source.unlink()  # Reopening does not depend on keeping the source Excel at its old location.
    rig2 = SimulationRig(tmp_path/'reopened',ROOT,interactive=True)
    second = PlcTestWindow(rig2,ROOT,settings_path=store,library=tmp_path/'library')
    try:
        pump(app,lambda: second.imported is not None and not second._workers)
        assert second.settings['pallet']['length_mm']==1100
        assert second.settings['gripper']['length_mm']==360
        assert second.settings['materials'][expected]==['FUTURE-CODE']
        assert not second.automatic.isChecked()
        assert len(second.imported.orders)==2
        assert not rig2.manager._tasks
    finally:
        second.close()
        rig2.close()
        app.processEvents()


def test_failed_import_keeps_previous_order_and_dialog_rejects_duplicate_codes(tmp_path,monkeypatch):
    rig = SimulationRig(tmp_path/'run',ROOT,interactive=True)
    app = QApplication.instance() or QApplication([])
    window = PlcTestWindow(rig,ROOT,settings_path=tmp_path/'settings.json',library=tmp_path/'library')
    try:
        good = workbook(tmp_path/'good.xlsx')
        window.import_order(good)
        pump(app,lambda: window.imported is not None and not window._workers)
        saved = window.imported
        bad = tmp_path/'bad.xlsx'
        bad.write_bytes(b'not an Excel file')
        window.import_order(bad)
        pump(app,lambda: not window._workers)
        assert window.imported is saved
        assert '读取' in window.feedback.text()
        dialog = TestParametersDialog(window.settings,saved.orders,window)
        dialog.generate()
        dialog.generate()
        assert len(dialog.table.findChildren(QPlainTextEdit))==dialog.table.rowCount()
        assert {dialog.table.item(i,0).text() for i in range(dialog.table.rowCount())}=={o.order_id for o in saved.orders}
        for row in range(dialog.table.rowCount()):
            dialog.table.cellWidget(row,3).setPlainText('DUPLICATE')
        dialog.save()
        assert dialog.result()!=QDialog.DialogCode.Accepted
        assert 'Duplicate' in dialog.error.text()
        assert not rig.manager._tasks
        rig.current_test = dict(task_id='a-cleared-history-item')
        window._tick()  # Clearing local history cannot break the periodic GUI refresh.
    finally:
        window.close()
        rig.close()
        app.processEvents()


def test_excel_import_runs_off_gui_thread_and_close_waits_for_it(tmp_path,monkeypatch):
    import time
    import pallet_host.plc_test_ui as ui
    original = ui.import_excel
    def slow(*args):
        time.sleep(0.3)
        return original(*args)
    monkeypatch.setattr(ui,'import_excel',slow)
    rig = SimulationRig(tmp_path/'run',ROOT,interactive=True)
    app = QApplication.instance() or QApplication([])
    window = PlcTestWindow(rig,ROOT,settings_path=tmp_path/'settings.json',library=tmp_path/'library')
    ticks = []
    beat = QTimer(window)
    beat.timeout.connect(lambda:ticks.append(1))
    beat.start(10)
    try:
        window.import_order(workbook(tmp_path/'slow.xlsx'))
        assert not window.close()
        pump(app,lambda: window.imported is not None and not window._workers)
        assert len(ticks)>=10
    finally:
        window.close()
        rig.close()
        app.processEvents()
