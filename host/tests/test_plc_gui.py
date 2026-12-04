from pathlib import Path
import time

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QPushButton, QMessageBox

from pallet_host.agv import SimulatedAGVAdapter
from pallet_host.persistence import JsonStateStore
from pallet_host.plc_demo import SimulationRig
from pallet_host.plc_factory import create_controller
from pallet_host.qt_ui import PalletHostWindow


def pump(app, predicate, timeout=25):
    end = time.monotonic()+timeout
    while time.monotonic()<end:
        app.processEvents()
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError('GUI condition timed out')


def test_plc_gui_actual_network_rescan_and_close_protection(tmp_path,monkeypatch):
    rig = SimulationRig(tmp_path/'gui_run',Path(__file__).resolve().parents[2])
    rig.next_scan = 'wrong'
    app = QApplication.instance() or QApplication([])
    window = PalletHostWindow(rig.controller,rig.config)
    timer = QTimer(window)
    timer.timeout.connect(rig.prepare_resources)
    timer.start(30)
    window.show()
    closed = False
    try:
        pump(app,lambda: rig.controller._ready_plc() and all(rig.controller.connections[x] for x in ['vision','robot','algorithm']))
        button = next(x for x in window.findChildren(QPushButton) if '提前计算' in x.text())
        button.click()
        pump(app,lambda: rig.controller.interlock.owner and rig.controller.interlock.owner.phase=='scan_rejected')
        app.processEvents()
        assert window.station_widgets[1]['buttons']['重读当前箱'].isEnabled()
        assert not window.station_widgets[1]['buttons']['来料到位'].isEnabled()
        assert 'UNKNOWN-DEMO' in window.station_widgets[1]['scan'].text()
        assert '目标100' in window.gripper_status_label.text()
        monkeypatch.setattr(QMessageBox,'question',lambda *args: QMessageBox.No)
        assert not window.close()
        assert window.isVisible()
        assert rig.controller.interlock.owner.phase=='scan_rejected'
        # Verify GUI event processing remains responsive while PLC work is deliberately delayed.
        ticks = []
        beat = QTimer(window)
        beat.timeout.connect(lambda: ticks.append(time.monotonic()))
        beat.start(10)
        rig.plc.control('fault',delay=0.25)
        window.station_widgets[1]['buttons']['重读当前箱'].click()
        pump(app,lambda: len(rig.completed)==3 and rig.controller.interlock.owner is None)
        assert len(ticks)>20
        assert not rig.errors
        assert window.close()
        closed = True
    finally:
        timer.stop()
        if not closed:
            monkeypatch.setattr(QMessageBox,'question',lambda *args: QMessageBox.Yes)
            window.close()
        rig.close()
        app.processEvents()


def test_incomplete_site_profile_shows_blocked_without_network(tmp_path):
    config = dict(plc=dict(mode='site',host=None),
                  vision=dict(enabled=False),robot=dict(enabled=False),pallet_algorithm=dict(enabled=False),
                  order_exchange=dict(input_directory=str(tmp_path),output_directory=str(tmp_path)))
    c = create_controller(config,JsonStateStore(tmp_path/'state.json'),SimulatedAGVAdapter(),base_directory=tmp_path)
    app = QApplication.instance() or QApplication([])
    window = PalletHostWindow(c,config)
    try:
        app.processEvents()
        assert '未就绪' in window.plc_status_label.text()
        assert not any(c.connections.values())
        assert not window.station_widgets[1]['buttons']['重读当前箱'].isEnabled()
    finally:
        window.close()
        app.processEvents()
