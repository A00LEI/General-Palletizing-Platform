from copy import deepcopy
import json
from pathlib import Path
import socket
import threading
import time

import pytest
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication,QDialog

from pallet_host.persistence import JsonStateStore
from pallet_host.manual_logistics import ManualLogisticsAdapter
from pallet_host.workbench_settings import (defaults,connection_defaults,validate_recipe,validate_connections,
    plan_payload,freeze_request,import_rows,PLANNING_FIELDS,verify_effective_result)
from pallet_host.workbench_controller import WorkbenchController
from pallet_host.workbench_network import ManualEndpoint,PointRecorder
from pallet_host.workbench_ui import HostWorkbenchWindow,RecipeDialog
from palletizing_algorithm import parse_plan_request

ROOT=Path(__file__).resolve().parents[2]


def recipe():
    value=defaults()
    value['rows']=[dict(sku='自有SKU甲',length_mm=160.,width_mm=100.,height_mm=80.,quantity=2),
                   dict(sku='自有SKU乙',length_mm=120.,width_mm=90.,height_mm=60.,quantity=1)]
    value['materials']={'自有SKU甲':['000001'],'自有SKU乙':['000002','000003']}
    value['tool']['commissioned']=True
    value['settings'].update(box_gap=7,transition_height_factor=.7,transition_horizontal_factor=.3,worker_count=1)
    return value


def controller(tmp_path):
    config=dict(auto_start_on_blocked=False,timeouts=dict(algorithm_seconds=60,vision_seconds=30,robot_seconds=30))
    return WorkbenchController(config,JsonStateStore(tmp_path/'state.json'),ManualLogisticsAdapter(),viewer_status_path=tmp_path/'viewer_status.json')


def wait_gui(predicate,timeout=10):
    app=QApplication.instance() or QApplication([])
    end=time.monotonic()+timeout
    while time.monotonic()<end:
        app.processEvents()
        if predicate():
            return
        time.sleep(.01)
    raise AssertionError('GUI condition timeout')


def test_complete_public_payload_and_immutable_snapshot(tmp_path):
    value=recipe()
    validate_recipe(value,require_order=True,require_codes=True)
    payload=plan_payload(value)
    pallet,orders,settings,gripper=parse_plan_request(payload)
    assert settings.box_gap==7 and settings.transition_horizontal_factor==.3
    assert settings.time_limit_seconds is None and settings.max_search_nodes is None
    assert set(payload['settings'])==set(vars(settings))
    frozen=freeze_request(value,tmp_path)
    assert import_rows(frozen['order_path'])==value['rows']
    value['settings']['box_gap']=55
    assert frozen['plan']['settings']['box_gap']==7
    assert json.loads((Path(frozen['directory'])/'recipe.json').read_text(encoding='utf8'))['materials']['自有SKU甲']==['000001']


@pytest.mark.parametrize('mutation',[
    lambda r:r['settings'].update(support_ratio=.0),lambda r:r['settings'].update(strict_construction_height=False),
    lambda r:r['rows'][0].update(quantity=1.5),lambda r:r['pallet'].update(length_mm=float('nan')),
    lambda r:r['materials'].update({'自有SKU乙':['000001']})])
def test_bad_recipe_rejected(mutation):
    value=recipe()
    mutation(value)
    with pytest.raises(ValueError):
        validate_recipe(value,require_order=True,require_codes=True)


def test_inline_submit_resubmission_keeps_original_recipe(tmp_path):
    c=controller(tmp_path)
    sent=[]
    c.set_senders(lambda _:True,lambda _:True,lambda x:sent.append(json.loads(x)) or True)
    c.set_connection('algorithm',True)
    value=recipe()
    frozen=freeze_request(value,tmp_path/'requests')
    cat,tool=validate_recipe(value,require_codes=True)
    c.set_recipe_request(frozen,cat,tool)
    task=c.request_new_order()
    try:
        assert sent[-1]['plan']==frozen['plan'] and 'order_path' not in sent[-1]
        assert c._job(task).order_path==frozen['order_path']
        c.prepared_request['plan']['settings']['box_gap']=999
        c._resubmit_locked(c.algorithm_operation)
        assert sent[-1]['plan']['settings']['box_gap']==7
        assert all(s.state.value=='WAIT_PLAN' for s in c.stations.values())
    finally:
        c.shutdown()


def test_constructor_never_connects_and_recipe_saves(tmp_path,monkeypatch):
    app=QApplication.instance() or QApplication([])
    def forbidden(*a,**k):
        raise AssertionError('Unexpected automatic equipment connection')
    monkeypatch.setattr(socket,'create_connection',forbidden)
    c=controller(tmp_path)
    w=HostWorkbenchWindow(c,{},root=ROOT,workdir=tmp_path,auto_prepare=False)
    try:
        assert not any(x.connected for x in w.endpoints.values()) and c.plc_service is None
        w.recipe=recipe()
        w._fill_rows()
        assert w.current_recipe()['materials']['自有SKU甲']==['000001']
        w.save_recipe()
        wait_gui(lambda:not w._busy)
        saved=JsonStateStore(tmp_path/'recipe.json').load()
        assert saved['settings']['transition_height_factor']==.7
        dialog=RecipeDialog(saved,w)
        assert all(('settings',key) in dialog.fields for key,*_ in PLANNING_FIELDS)
        dialog.fields['settings','max_search_nodes'].setValue(0)
        assert dialog.value()['settings']['max_search_nodes'] is None
        assert len(w.point_names)==49
        values=w.connections_value()
        values['points']['points']['barcode']['address']=100
        with pytest.raises(ValueError,match='Overlapping'):
            validate_connections(values)
    finally:
        w.close()


def test_bad_settings_preserved(tmp_path):
    app=QApplication.instance() or QApplication([])
    path=tmp_path/'recipe.json'
    path.write_text('{broken',encoding='utf8')
    c=controller(tmp_path)
    w=HostWorkbenchWindow(c,{},root=ROOT,workdir=tmp_path,auto_prepare=False)
    try:
        assert w._startup_error and not w.start_button.isEnabled()
        with pytest.raises(ValueError):
            w.save_recipe()
        assert path.read_text(encoding='utf8')=='{broken'
    finally:
        w.close()


def test_plc_monitor_preserves_write_ack_after_readback():
    recorder=PointRecorder()
    recorder.record({'target_length':123},'准备写入')
    recorder.record({'target_length':123},'写入成功（非机械完成）')
    recorder.record({'target_length':123},'读取')
    value=recorder.snapshot()['target_length']
    assert value['state']=='读取' and '非机械完成' in value['last_write']['state']
    recorder.record({'target_length':124},'写入结果不确定')
    assert recorder.snapshot()['target_length']['last_write']['state']=='写入结果不确定'


def test_result_settings_mismatch_rejected():
    request=plan_payload(recipe())
    payload=dict(pallet=dict(length=1300,width=1100,max_height=1500),settings=dict(request['settings']))
    payload['settings']['support_ratio_threshold']=payload['settings'].pop('support_ratio')
    payload['settings']['gripper']=dict(length=500,width=400,horizontal_clearance=10,suction_cup_extension=20,model_height=20)
    verify_effective_result(payload,request)
    payload['settings']['transition_horizontal_factor']=.8
    with pytest.raises(ValueError,match='transition_horizontal_factor'):
        verify_effective_result(payload,request)


def test_active_context_survives_restart_without_autoconnection(tmp_path):
    c=controller(tmp_path)
    value=recipe()
    c.active_context=dict(recipe=value,connections=connection_defaults())
    c._save_and_emit_locked()
    c.shutdown()
    restored=controller(tmp_path)
    try:
        assert restored.active_context['recipe']['materials']==value['materials']
        class Service:
            def start(self):
                pytest.fail('Opening a restored Host must not connect to PLC')
            def stop(self):
                pass
        restored.plc_service=Service()
        restored.start_plc()
    finally:
        restored.shutdown()


def test_feedback_examples_bind_current_box_without_writes():
    from pallet_host.workbench_help import feedback_guide,POINT_LABELS
    from pallet_host.plc_interlock import ToolModel
    settings=connection_defaults()
    config=validate_connections(settings)
    assert set(POINT_LABELS)==set(config.points)
    cat,_=validate_recipe(recipe(),require_codes=True)
    view=dict(session=123,owner=dict(cycle=9,attempt=2,station=1,sku='自有SKU甲',phase='scan'),values={'scan_version':5})
    text=feedback_guide(view,config,cat,{})
    assert '正确扫码' in text and '其他SKU错码' in text
    assert 'scan_attempt' in text and '值=2' in text and '000001' in text
    assert view['values']=={'scan_version':5}


def test_readonly_plc_can_be_explicitly_enabled_while_waiting_to_execute(tmp_path):
    c=controller(tmp_path)
    options=connection_defaults()
    before=validate_connections(options)
    options['plc']['write_enabled']=True
    enabled=validate_connections(options)
    try:
        c.plc_config=before
        c.algorithm_operation={'kind':'waiting_test'}
        c.replace_plc(enabled)
        assert c.plc_config.write_enabled and not c.plc_service._thread
        options['plc']['port']+=1
        with pytest.raises(Exception,match='禁止更换'):
            c.replace_plc(validate_connections(options))
    finally:
        c.algorithm_operation=None
        c.shutdown()


def test_manual_tcp_connection_and_no_retry(tmp_path):
    listener=socket.socket()
    listener.bind(('127.0.0.1',0))
    listener.listen()
    port=listener.getsockname()[1]
    received=[]
    status=[]
    endpoint=ManualEndpoint('robot',received.append,lambda *x:status.append(x),lambda *x:None)
    try:
        endpoint.start()
        assert endpoint.client is None
        endpoint.connect(dict(host='127.0.0.1',port=port,reconnect=False,send_terminator=';',receive_terminator='\n'))
        peer,_=listener.accept()
        end=time.monotonic()+2
        while not endpoint.connected and time.monotonic()<end:
            time.sleep(.01)
        assert endpoint.send('19fields')
        same=endpoint.client
        endpoint.connect(dict(host='127.0.0.1',port=port,reconnect=False,send_terminator=';',receive_terminator='\n'))
        assert endpoint.client is same  # A repeated prepare must not disconnect a working task.
        assert peer.recv(100)==b'19fields;'
        peer.sendall(b'READY,1\n')
        end=time.monotonic()+2
        while not received and time.monotonic()<end:
            time.sleep(.01)
        assert received==['READY,1']
        peer.close()
        endpoint.client._thread.join(3)
        assert not endpoint.client._thread.is_alive()
    finally:
        endpoint.stop()
        listener.close()


def test_edited_connection_does_not_silently_change_active_endpoint(tmp_path):
    app=QApplication.instance() or QApplication([])
    c=controller(tmp_path)
    w=HostWorkbenchWindow(c,{},root=ROOT,workdir=tmp_path,auto_prepare=False)
    try:
        w.recipe=recipe()
        w._fill_rows()
        from types import SimpleNamespace
        endpoint=w.endpoints['algorithm']
        endpoint.options=deepcopy(w.connections_value()['algorithm'])
        endpoint.client=SimpleNamespace(connected=True,stop=lambda:None)
        c.connections['algorithm']=True
        w.connection_fields['algorithm']['port'].setValue(12345)
        with pytest.raises(ValueError,match='仍使用旧通讯设置'):
            w.start_order()
        assert not c.jobs and not w._busy
    finally:
        w.close()
