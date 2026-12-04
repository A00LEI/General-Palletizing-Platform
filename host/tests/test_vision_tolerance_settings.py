from copy import deepcopy
import json
import math

import pytest
from PySide6.QtWidgets import QApplication

from pallet_host.controller import ControllerError
from pallet_host.light_workbench_ui import LightHostWorkbenchWindow
from pallet_host.models import DetectionResult,StationState
from pallet_host.persistence import JsonStateStore,StateStoreError
from pallet_host.workbench_settings import validate_vision_tolerance
from .test_abandon_tasks import controller,saved_task,ROOT
from .test_manual_workbench import wait_gui


@pytest.mark.parametrize('value',[
    dict(absolute_mm=-1,relative=.02),dict(absolute_mm=10,relative=-.01),
    dict(absolute_mm=1001,relative=0),dict(absolute_mm=10,relative=1.01),
    dict(absolute_mm=True,relative=.02),dict(absolute_mm=10,relative=False),
    dict(absolute_mm=math.nan,relative=0),dict(absolute_mm=10,relative=math.inf),
    dict(version=9,absolute_mm=10,relative=.02),dict(absolute_mm='20',relative=0)])
def test_invalid_tolerance_rejected(value):
    with pytest.raises(ValueError):validate_vision_tolerance(value)


def test_old_install_defaults_and_saved_values_survive_restart(tmp_path):
    c=controller(tmp_path)
    try:
        assert c.absolute_tolerance==10 and c.relative_tolerance==.02
        assert not c.vision_tolerance_store.path.exists()
        assert c._dimensions_match(800,400,816,410)
        assert not c._dimensions_match(800,400,816.01,400)
        c.apply_vision_tolerance(dict(absolute_mm=20,relative=0))
        assert c._dimensions_match(300,200,320,180)
        assert c._dimensions_match(300,200,180,320)
        assert not c._dimensions_match(300,200,320.01,200)
    finally:c.shutdown()
    reopened=controller(tmp_path)
    try:
        assert reopened.absolute_tolerance==20 and reopened.relative_tolerance==0
        assert reopened.config['dimension_tolerance']==dict(absolute_mm=20,relative=0)
    finally:reopened.shutdown()


@pytest.mark.parametrize('busy',['vision','tool','pending','inflight'])
def test_no_mid_action_change_or_file_write(tmp_path,busy):
    c=controller(tmp_path)
    if busy=='vision':c.vision_operation=dict(kind='PHOTO')
    if busy=='tool':c._target_pending=dict(station=1)
    if busy=='pending':c.stations[1].pending_pick=DetectionResult(0,(0,)*6,100,80)
    if busy=='inflight':c.stations[1].inflight_index=0
    try:
        with pytest.raises(ControllerError,match='在途纸箱'):
            c.apply_vision_tolerance(dict(absolute_mm=20,relative=0))
        assert c.absolute_tolerance==10 and not c.vision_tolerance_store.path.exists()
    finally:
        c._target_pending=None;c.shutdown()


def test_alarm_allows_change_without_retry_or_mutating_recipe_and_plc(tmp_path):
    c,_=saved_task(tmp_path,phase='none')
    station=c.stations[1]
    station.state=StationState.ALARM
    station.alarm=dict(code='DIMENSION_MISMATCH')
    station.prefetch=DetectionResult(0,(0,)*6,100,80)
    original_context=deepcopy(c.active_context)
    calls=[];c.set_senders(lambda x:calls.append(x),lambda x:calls.append(x),lambda x:calls.append(x))
    try:
        c.apply_vision_tolerance(dict(absolute_mm=15,relative=.01))
        assert station.state==StationState.ALARM and station.alarm['code']=='DIMENSION_MISMATCH'
        assert station.prefetch is None and not calls
        assert c.active_context==original_context
        assert c._tool_seq==29
    finally:c.shutdown()


def test_failed_save_keeps_effective_values(tmp_path,monkeypatch):
    c=controller(tmp_path)
    def fail(_):raise StateStoreError('read only')
    monkeypatch.setattr(c.vision_tolerance_store,'save',fail)
    try:
        with pytest.raises(StateStoreError):c.apply_vision_tolerance(dict(absolute_mm=20,relative=0))
        assert c.absolute_tolerance==10 and c.relative_tolerance==.02
    finally:c.shutdown()


def test_ui_percent_units_and_persistence_without_restarting(tmp_path):
    QApplication.instance() or QApplication([])
    c=controller(tmp_path)
    w=LightHostWorkbenchWindow(c,{},root=ROOT,workdir=tmp_path,auto_prepare=False)
    try:
        assert w.vision_absolute.value()==10 and w.vision_relative_percent.value()==2
        w.vision_absolute.setValue(18)
        w.vision_relative_percent.setValue(3)
        w.vision_tolerance_save.click()
        wait_gui(lambda:not w._busy)
        assert c.absolute_tolerance==18 and c.relative_tolerance==.03
        assert json.loads(c.vision_tolerance_store.path.read_text(encoding='utf8'))==dict(version=1,absolute_mm=18,relative=.03)
        assert '18mm' in w.vision_tolerance_status.text()
        assert c._dimensions_match(1000,400,1030,418)
        assert not c._dimensions_match(1000,400,1030,419)
    finally:w.close()


def test_corrupt_saved_setting_is_not_silently_overwritten(tmp_path):
    path=tmp_path/'vision_tolerance.json';path.write_text('{bad',encoding='utf8')
    with pytest.raises(StateStoreError):controller(tmp_path)
    assert path.read_text(encoding='utf8')=='{bad'


def test_busy_save_failure_is_visible_on_the_vision_settings_page(tmp_path):
    QApplication.instance() or QApplication([])
    c=controller(tmp_path)
    w=LightHostWorkbenchWindow(c,{},root=ROOT,workdir=tmp_path,auto_prepare=False)
    try:
        c.vision_operation=dict(kind='PHOTO')
        w.vision_absolute.setValue(20)
        w.vision_tolerance_save.click();wait_gui(lambda:not w._busy)
        assert '未应用' in w.vision_tolerance_status.text() and '当前生效：绝对10mm' in w.vision_tolerance_status.text()
        assert not c.vision_tolerance_store.path.exists()
        c.vision_operation=None
        w.vision_tolerance_save.click();wait_gui(lambda:not w._busy)
        assert c.absolute_tolerance==20 and '未应用' not in w.vision_tolerance_status.text()
    finally:
        c.vision_operation=None;w.close()
