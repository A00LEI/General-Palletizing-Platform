"""Real NDJSON service + Excel + Viewer workflow on isolated, ephemeral ports."""
import json
from pathlib import Path
import threading
import time

import pytest
from openpyxl import Workbook,load_workbook
from palletizing_algorithm import load_result,result_to_contract,validate_result
from palletizing_algorithm.service import ServiceConfig,TaskManager,AlgorithmTCPServer


@pytest.fixture
def service(tmp_path):
    config=ServiceConfig(port=0,state_directory='state',output_directory='results')
    manager=TaskManager(config,tmp_path)
    server=AlgorithmTCPServer(('127.0.0.1',0),manager)
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    yield server,manager
    server.shutdown();server.server_close();thread.join(3);manager.shutdown()


def test_viewer_excel_plan_inspect_replay_export_and_saved_settings(service,tmp_path,monkeypatch):
    from PySide6.QtWidgets import QApplication,QFileDialog
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from palletizing_viewer import qt_app as ui
    from palletizing_viewer.planning import PlanningEngine
    from palletizing_viewer.settings import DEFAULT_UI_SETTINGS,save_ui_settings,load_ui_settings
    book=Workbook();sheet=book.active;sheet.append(['纸箱规格','长','宽','高','数量'])
    sheet.append(['SKU-A',200,150,100,4]);sheet.append(['SKU-B',160,120,80,2])
    input_path=tmp_path/'order.xlsx';book.save(input_path);book.close()
    saved=tmp_path/'viewer.json'
    values=dict(DEFAULT_UI_SETTINGS,pallet_length='600',pallet_width='500',pallet_height='700',
        gripper_length='100',gripper_width='80')
    monkeypatch.setattr(ui,'load_ui_settings',lambda:values)
    monkeypatch.setattr(ui,'save_ui_settings',lambda v:save_ui_settings(v,saved))
    app=QApplication.instance() or QApplication([])
    engine=PlanningEngine('127.0.0.1',service[0].server_address[1])
    window=ui.WorkbenchWindow(engine=engine);window.show();app.processEvents()
    try:
        monkeypatch.setattr(QFileDialog,'getOpenFileName',lambda *a,**k:(str(input_path),'Excel'))
        window._import_order()
        assert len(window.orders)==2
        window._save_planning_settings()
        assert float(load_ui_settings(saved)['pallet_length'])==600
        window.optimize_button.click()
        deadline=time.monotonic()+60
        while (window.result is None or window._thread is not None) and time.monotonic()<deadline:
            app.processEvents();time.sleep(.01)
        assert window.result is not None and window._thread is None
        assert not validate_result(window.result)
        assert window.result.box_count==6
        window.playback_slider.setValue(1);app.processEvents()
        QTest.keyClick(window.canvas.quick_view,Qt.Key_Right);app.processEvents()
        assert window.playback_slider.value()==2
        window.transition_check.setChecked(False);app.processEvents()
        window.transition_check.setChecked(True)
        output=tmp_path/'result.json'
        monkeypatch.setattr(QFileDialog,'getSaveFileName',lambda *a,**k:(str(output),'JSON'))
        window._export_json()
        assert not validate_result(load_result(output))
        xlsx=tmp_path/'result.xlsx'
        monkeypatch.setattr(QFileDialog,'getSaveFileName',lambda *a,**k:(str(xlsx),'Excel'))
        window._export_excel();book=load_workbook(xlsx,read_only=True);assert book.sheetnames;book.close()
        monkeypatch.setattr(QFileDialog,'getOpenFileName',lambda *a,**k:(str(output),'JSON'))
        window._open_result_json()
        assert window.result.box_count==6
    finally:window.close();app.processEvents()


def test_implicit_directory_selection_is_not_a_generic_request(service):
    from palletizing_algorithm.client import AlgorithmServiceClient,AlgorithmServiceError
    client=AlgorithmServiceClient('127.0.0.1',service[0].server_address[1])
    with pytest.raises(AlgorithmServiceError,match='明确的order_path'):
        client.request('submit_plan',request_id='no-order')
    with pytest.raises(AlgorithmServiceError):client.request('reset_order_history')
