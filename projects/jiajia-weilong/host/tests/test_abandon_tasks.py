"""Discarding execution intent must not require or resume a valid old plan."""
import json
from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication, QMessageBox

from pallet_host.controller import ControllerError
from pallet_host.excel_io import load_order_plan_json
from pallet_host.light_workbench_controller import LightWorkbenchController
from pallet_host.light_workbench_ui import LightHostWorkbenchWindow
from pallet_host.manual_logistics import ManualLogisticsAdapter
from pallet_host.models import DetectionResult, StationState, TaskJob
from pallet_host.persistence import JsonStateStore, StateStoreError
from pallet_host.workbench_settings import light_connection_defaults, defaults
from .test_manual_workbench import wait_gui
from .test_v3_contract import _multi_result

ROOT = Path(__file__).resolve().parents[2]


def controller(directory):
    return LightWorkbenchController(
        dict(auto_start_on_blocked=False), JsonStateStore(directory/'state.json'),
        ManualLogisticsAdapter())


def saved_task(directory, *, fault='none', phase='pending', legacy=False):
    result = directory/'result.json'
    _multi_result(result)
    c = controller(directory)
    plan = load_order_plan_json(str(result), 'saved-task')
    first, second = c._split_pallet_plans(plan)
    c.stations[1].plan = first
    c.stations[1].state = StationState.RECOVERY_REQUIRED
    c.stations[1].alarm = dict(code='RECOVERY_REQUIRED',message='Uncertain action')
    c.stations[1].pending_pick = DetectionResult(0,(1,2,3,0,0,0),100,80) if phase=='pending' else None
    c.stations[1].inflight_index = 0 if phase=='picked' else None
    c.active_station_id = 1
    c.jobs = [TaskJob(plan.task_id, plan.order_path)]
    c._pending_pallet_plans = [second]
    c._plan_runs = {plan.task_id:dict(total_pallets=2,completed_pallets=[])}
    c.active_context = dict(recipe=defaults(),connections=light_connection_defaults())
    c._tool_seq = 29
    c._last_scan = dict(seq=18,barcode='1020038889uKnUdV')
    if legacy:
        c._legacy_owner = dict(station=1,cycle=11,phase='recovery')
    c._save_and_emit_locked()
    c.shutdown()
    if fault=='missing_result':
        result.unlink()
    elif fault=='old_mode':
        data=json.loads(result.read_text(encoding='utf8'))
        data['settings']['strict_construction_height']=False
        result.write_text(json.dumps(data),encoding='utf8')
    return controller(directory), result


@pytest.mark.parametrize('fault',['none','old_mode','missing_result'])
@pytest.mark.parametrize('phase',['pending','picked'])
def test_abandon_invalid_or_inflight_task_without_recovery(tmp_path,fault,phase):
    c,result=saved_task(tmp_path,fault=fault,phase=phase,legacy=True)
    sent=[]
    c.set_senders(lambda x:sent.append(('vision',x)),lambda x:sent.append(('robot',x)),lambda _:True)
    original=result.read_bytes() if result.exists() else None
    try:
        with pytest.raises(ControllerError):
            c.recover_as_placed(1)
        if fault!='none':
            with pytest.raises(ControllerError,match='不能直接恢复执行'):
                c.recover_as_cleared(1)
        with pytest.raises(ControllerError,match='禁止直接清空'):
            c.clear_all_state()
        before=c.snapshot()
        errors=dict(c._strict_restore_errors)
        archive=c.abandon_all_tasks(confirmed=True)
        saved=json.loads(archive.read_text(encoding='utf8'))
        assert saved['snapshot']['stations']==before['stations']
        assert saved['snapshot']['v3_pallet_queue']==before['v3_pallet_queue']
        assert saved['strict_restore_errors']==errors
        assert bool(errors)==(fault!='none')
        assert saved['snapshot']['light_plc_state']['legacy_owner']['cycle']==11
        assert c.configuration_idle() and not c.jobs and not c._strict_restore_errors
        assert not c._pending_pallet_plans and not c._plan_runs and not c._legacy_owner
        assert not c.active_context and c.prepared_request is None
        assert c._tool_seq==29 and c._last_scan['seq']==18
        assert not sent
        assert (result.read_bytes() if result.exists() else None)==original
        status=JsonStateStore(tmp_path/'viewer_status.json').load()
        assert all(s['state']=='IDLE' and s['task_id'] is None for s in status['stations'].values())
    finally:
        c.shutdown()
    restored=controller(tmp_path)
    try:
        assert restored.configuration_idle() and not restored._legacy_owner
        assert restored._tool_seq==29 and restored._last_scan['seq']==18
    finally:
        restored.shutdown()


def test_abandon_without_confirmation_keeps_tasks_and_stops_dispatch(tmp_path):
    c,_=saved_task(tmp_path)
    try:
        before=c.snapshot()
        with pytest.raises(ControllerError):
            c.abandon_all_tasks(confirmed=False)
        assert c.dispatch_stopped
        assert c.snapshot()['stations']==before['stations']
        assert c.snapshot()['v3_pallet_queue']==before['v3_pallet_queue']
        assert not list((tmp_path/'abandoned_tasks').glob('*.json'))
    finally:
        c.plc_service=None
        c._target_pending=None
        c._plc_status['connected']=False
        c.shutdown()


def test_failed_archive_preserves_task(tmp_path,monkeypatch):
    c,_=saved_task(tmp_path)
    original=JsonStateStore.save
    before=c.snapshot()
    def fail_archive(store,value):
        if store.path.parent.name=='abandoned_tasks':
            raise StateStoreError('archive unavailable')
        return original(store,value)
    monkeypatch.setattr(JsonStateStore,'save',fail_archive)
    try:
        with pytest.raises(StateStoreError,match='archive unavailable'):
            c.abandon_all_tasks(confirmed=True)
        assert c.dispatch_stopped
        assert c.snapshot()['stations']==before['stations']
        assert c.snapshot()['v3_pallet_queue']==before['v3_pallet_queue']
    finally:
        c.shutdown()


@pytest.mark.parametrize('remote_known',[False,True])
def test_abandon_planning_and_late_reply_cannot_interrupt_new_order(tmp_path,remote_known):
    from pallet_host.workbench_settings import freeze_request,validate_recipe
    c,_=saved_task(tmp_path)
    sent=[]
    c.set_senders(lambda _:True,lambda _:True,lambda x:sent.append(json.loads(x)) or True)
    c.connections['algorithm']=True
    c.algorithm_operation=dict(task_id='saved-task',request_id='old')
    if remote_known:
        c.algorithm_operation['service_task_id']='remote-old'
    try:
        c.abandon_all_tasks(confirmed=True)
        expected=dict(protocol_version=3,type='cancel_task',task_id='remote-old')
        assert sent==([expected] if remote_known else [])
        value=defaults()
        value['rows']=[dict(sku='NEW',length_mm=100,width_mm=80,height_mm=60,quantity=1)]
        prepared=freeze_request(value,tmp_path/'requests',use_barcode_catalog=False)
        cat,tool=validate_recipe(value,use_barcode_catalog=False)
        c.set_recipe_request(prepared,cat,tool)
        new_task=c.request_new_order()
        assert new_task!='saved-task' and sent[-1]['type']=='submit_plan'
        assert all(s.state==StationState.WAIT_PLAN for s in c.stations.values())
        for kind,state in [('task_accepted','running'),('task_status','cancelled'),('task_result','succeeded')]:
            c.handle_algorithm_line(json.dumps(dict(protocol_version=3,type=kind,
                task=dict(task_id='remote-old',request_id='old',state=state,result_path='must-not-load'))))
            assert c.algorithm_operation['task_id']==new_task
            assert c._job(new_task).status=='WAIT_PLAN'
            assert all(s.plan is None for s in c.stations.values())
        assert sum(item==expected for item in sent)==1
    finally:
        c.shutdown()


@pytest.mark.parametrize('confirm',[False,True])
def test_clear_button_abandons_without_recovery_and_preserves_settings(tmp_path,monkeypatch,confirm):
    QApplication.instance() or QApplication([])
    c,_=saved_task(tmp_path,fault='old_mode')
    window=LightHostWorkbenchWindow(c,{},root=ROOT,workdir=tmp_path,auto_prepare=False)
    window.recipe_store.save(defaults())
    window.connection_store.save(light_connection_defaults())
    files={p:p.read_bytes() for p in (window.recipe_store.path,window.connection_store.path)}
    questions=[]
    def question(*args):
        questions.append(args)
        return QMessageBox.Yes if confirm else QMessageBox.No
    monkeypatch.setattr(QMessageBox,'question',question)
    def forbidden(*args,**kwargs):
        pytest.fail('Abandon must never call recovery')
    monkeypatch.setattr(c,'recover_as_cleared',forbidden)
    monkeypatch.setattr(c,'recover_as_placed',forbidden)
    before=c.snapshot()
    try:
        window._clear_state()
        wait_gui(lambda:not window._stop_jobs)
        assert questions and questions[0][-1]==QMessageBox.No
        assert '两个工位' in questions[0][2] and '不会恢复旧计划' in questions[0][2]
        assert c.configuration_idle()==confirm
        if confirm:
            assert window._active_recipe is None and window._active_connections is None
            assert '任务已中止并清空' in window.order_notice.text()
        else:
            assert c.dispatch_stopped
            assert c.snapshot()['stations']==before['stations']
        assert all(p.read_bytes()==data for p,data in files.items())
    finally:
        window.close()


def test_clear_button_keeps_reconnecting_tcp_client(tmp_path,monkeypatch):
    QApplication.instance() or QApplication([])
    c=controller(tmp_path)
    window=LightHostWorkbenchWindow(c,{},root=ROOT,workdir=tmp_path,auto_prepare=False)
    errors=[]
    stopped=[]
    monkeypatch.setattr(QMessageBox,'warning',lambda *args:errors.append(args[2]))
    monkeypatch.setattr(QMessageBox,'question',lambda *args:QMessageBox.No)
    class Client:
        connected=False
        def stop(self): stopped.append(True)
    window.endpoints['robot'].client=Client()
    try:
        window._clear_state()
        assert c.dispatch_stopped
        wait_gui(lambda:not window._stop_jobs)
        assert not errors and not stopped
        assert window.endpoints['robot'].client is not None
        assert not list((tmp_path/'abandoned_tasks').glob('*.json'))
    finally:
        window.endpoints['robot'].client=None
        window.close()
