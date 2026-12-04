from copy import deepcopy
from pathlib import Path
from threading import RLock
import json
import time

import pytest
from PySide6.QtWidgets import QApplication,QLabel

from pallet_host.light_workbench_controller import LightWorkbenchController
from pallet_host.light_workbench_ui import LightHostWorkbenchWindow
from pallet_host.manual_logistics import ManualLogisticsAdapter
from pallet_host.persistence import JsonStateStore
from pallet_host.plc.light import (LightConfig,LightTransport,LightService,FIELDS,
                                  point_map,migrate_connections)
from pallet_host.plc_interlock import ToolModel
from pallet_host.models import StationState,TaskJob
from pallet_host.workbench_settings import connection_defaults,light_connection_defaults,validate_connections
from .test_plc_controller import plan,model
from .plc_fixture import wait_for

ROOT=Path(__file__).resolve().parents[2]


def config(writable=True):
    data=light_connection_defaults(); data['plc']['write_enabled']=writable
    return validate_connections(data)


class MemoryTransport(LightTransport):
    """Transport seam only: actual TCP integration has a separate test."""
    def __init__(self,config):
        self.config=config; self.lock=RLock(); self.closed=False
        self.recorder=None
        self.values=dict(target_length=0,target_width=0,tool_request_seq=0,scan_seq=0,
                         scan_state=0,barcode='')
        self.writes=[]; self.fail_trigger=False
    def connect(self): pass
    def close(self): self.closed=True
    def read_points(self,names): return {n:self.values[n] for n in names}
    def write_values(self,values):
        if self.fail_trigger and 'tool_request_seq' in values: raise OSError('trigger lost')
        self.writes.append(deepcopy(values)); self.values.update(values)


@pytest.mark.parametrize('mutation',[
    lambda m:m['points'].pop('scan_seq'),
    lambda m:m['points']['target_width'].update(address=19),
    lambda m:m['points']['target_length'].update(direction='read'),
    lambda m:m['points']['barcode'].update(count=126),
    lambda m:m.update(dimension_scale=float('nan')),
    lambda m:m['points']['scan_seq'].update(bit=1),
])
def test_bad_six_point_table_rejected(mutation):
    data=light_connection_defaults(); mutation(data['points'])
    with pytest.raises(ValueError): validate_connections(data)


def test_old_configuration_migrates_readonly_without_mutation():
    old=connection_defaults(); old['plc']['write_enabled']=True
    original=deepcopy(old); new=migrate_connections(old)
    assert old==original and not new['plc']['write_enabled']
    assert set(new['points']['points'])==set(FIELDS)
    assert validate_connections(new).mode=='light'
    assert migrate_connections(new)==new


def test_observation_mode_does_not_require_barcode_identity_mapping(tmp_path):
    from pallet_host.workbench_settings import defaults,validate_recipe,freeze_request
    recipe=defaults();recipe['rows']=[dict(sku=n,length_mm=100,width_mm=80,height_mm=60,quantity=1) for n in ('A','B')]
    recipe['materials']={'A':['SAME'],'B':['SAME']}
    cat,_=validate_recipe(recipe,require_order=True,use_barcode_catalog=False)
    assert cat is None
    request=freeze_request(recipe,tmp_path,use_barcode_catalog=False)
    assert len(request['plan']['cartons'])==2
    assert 'materials' not in request['plan']


def test_service_writes_dimensions_before_trigger_and_does_not_wait_done():
    cfg=config(); transport=MemoryTransport(cfg); statuses=[]; replies=[]
    service=LightService(cfg,statuses.append,lambda _:transport)
    service.start()
    try:
        wait_for(lambda:statuses)
        service.submit(17,dict(target_length=300,target_width=200),lambda *x:replies.append(x))
        wait_for(lambda:replies)
        assert replies==[(True,'')]
        assert transport.writes==[dict(target_length=300,target_width=200),dict(tool_request_seq=17)]
        assert statuses[0]['ready'] # All PLC memory initially zero; no handshake needed.
    finally: service.stop()


def test_stop_after_body_does_not_commit_trigger():
    cfg=config(); transport=MemoryTransport(cfg); statuses=[]; replies=[]
    service=LightService(cfg,statuses.append,lambda _:transport)
    original=transport.write_values
    def body_only(values):
        original(values)
        if 'target_length' in values:service.stop_event.set()
    transport.write_values=body_only
    service.start()
    try:
        wait_for(lambda:statuses)
        service.submit(22,dict(target_length=300,target_width=200),lambda *x:replies.append(x))
        wait_for(lambda:replies)
        assert replies[0][0] is False
        assert transport.writes==[dict(target_length=300,target_width=200)]
    finally:service.stop()


def test_unstable_scan_is_not_a_tool_failure():
    t=MemoryTransport(config()); t.values['scan_seq']=1
    result=t.snapshot()
    assert result['scan_error'] and 'scan_seq' not in result['values']
    t.values.update(scan_seq=2,scan_state=2,barcode='1020038889uKnUdV')
    assert t.snapshot()['values']['barcode']=='1020038889uKnUdV'


def test_live_odd_sequence_is_recorded_without_publishing_scan():
    from pallet_host.workbench_network import PointRecorder
    t=MemoryTransport(config());t.recorder=PointRecorder()
    t.values.update(scan_seq=5,scan_state=2,barcode='1020038889uKnUdV')
    pending=t.snapshot()
    assert pending['monitor_values']['scan_seq']==5
    assert pending['monitor_values']['barcode']=='1020038889uKnUdV'
    assert 'scan_seq' not in pending['values']
    record=t.recorder.snapshot()['scan_seq']
    assert record['value']==5 and '未提交' in record['state']
    assert 'last_write' not in record and not t.recorder.events
    t.values['scan_seq']=6
    complete=t.snapshot()
    assert complete['values']['barcode']=='1020038889uKnUdV'
    assert t.recorder.snapshot()['scan_seq']['value']==6
    assert '固定16字节' in t.recorder.snapshot()['barcode']['state']


@pytest.mark.parametrize('name,byte_order,word_order,raw',[
    ('ABCD','big','big','12345678'),('CDAB','big','little','56781234'),
    ('BADC','little','big','34127856'),('DCBA','little','little','78563412'),
])
def test_format_selector_preserves_previous_configuration_semantics(tmp_path,name,byte_order,word_order,raw):
    from pallet_host.plc.data_layout import apply_format,format_name
    from pallet_host.plc import codec
    options=light_connection_defaults();apply_format(options['points'],name)
    assert options['points']['byte_order']==byte_order and options['points']['word_order']==word_order
    assert format_name(options['points'])==name
    cfg=validate_connections(options);p=cfg.points['tool_request_seq']
    words=codec.encode(0x12345678,p,cfg)
    assert b''.join(n.to_bytes(2,'big') for n in words).hex()==raw
    assert codec.decode(words,p,cfg)==0x12345678
    app=QApplication.instance() or QApplication([])
    JsonStateStore(tmp_path/'connections.json').save(options)
    c=LightWorkbenchController({},JsonStateStore(tmp_path/'state.json'),ManualLogisticsAdapter())
    w=LightHostWorkbenchWindow(c,{},root=ROOT,workdir=tmp_path,auto_prepare=False)
    try:
        assert set(w.map_fields)=={'data_format','encoding','dimension_scale'}
        assert w.map_fields['data_format'].currentText()==name
        assert w.connections_value()==options
    finally:w.close()


def test_point_table_shows_uncommitted_odd_seq_and_keeps_committed_record(tmp_path):
    app=QApplication.instance() or QApplication([])
    c=LightWorkbenchController({},JsonStateStore(tmp_path/'state.json'),ManualLogisticsAdapter())
    w=LightHostWorkbenchWindow(c,{},root=ROOT,workdir=tmp_path,auto_prepare=False)
    t=MemoryTransport(config());t.recorder=w.recorder
    try:
        t.values.update(scan_seq=4,scan_state=2,barcode='0000000000000001')
        c.handle_plc_status(dict(connected=True,ready=True,read_only=False,error='',read_at=time.monotonic(),**t.snapshot()))
        t.values.update(scan_seq=5,barcode='1020038889uKnUdV')
        c.handle_plc_status(dict(connected=True,ready=True,read_only=False,error='',read_at=time.monotonic(),**t.snapshot()))
        w.refresh_workbench()
        row=w.point_names.index('scan_seq')
        assert w.point_table.item(row,7).text()=='5'
        assert '未提交' in w.point_table.item(row,9).text()
        assert c.plc_view()['last_scan']['seq']==4
        assert '已提交扫码#4' in w.point_notice.text()
        t.values['scan_seq']=6
        c.handle_plc_status(dict(connected=True,ready=True,read_only=False,error='',read_at=time.monotonic(),**t.snapshot()))
        w.refresh_workbench()
        assert c.plc_view()['last_scan']['barcode']=='1020038889uKnUdV'
    finally:w.close()


class Rig:
    def __init__(self,directory,quantity=2,*,auto_ready=True,fail_trigger=False):
        self.robot=[]; self.vision=[]; self.transport=MemoryTransport(config())
        self.logs=[]; self.trace=[]; self.transport.fail_trigger=fail_trigger
        original_write=self.transport.write_values
        def write(values):
            original_write(values);self.trace.append(('write',deepcopy(values)))
        self.transport.write_values=write
        self.c=LightWorkbenchController(dict(auto_start_on_blocked=False,
            timeouts=dict(vision_seconds=999,robot_seconds=999)),JsonStateStore(directory/'state.json'),
            ManualLogisticsAdapter(),plc_config=config(),tool=ToolModel(model(),'offline'))
        self.c.plc_service=LightService(config(),self.c._status_callback(),lambda _:self.transport)
        self.c._plc_manual_enabled=True; self.c.start_plc()
        wait_for(lambda:self.c.plc_view()['ready'])
        self.c.subscribe(lambda kind,data:self.logs.append(data) if kind=='log' else None)
        def photo(message):
            self.trace.append(('photo',message));self.vision.append(message);return True
        self.c.set_senders(photo,lambda x:not self.robot.append(x),lambda _:True)
        self.c.set_connection('vision',True); self.c.set_connection('robot',True)
        station=self.c.stations[1]; station.plan=plan(directory,quantity); station.state=StationState.WAIT_RESOURCES
        self.c.jobs.append(TaskJob(station.plan.task_id,station.plan.order_path))
        with self.c.lock: self.c._sync_resources_locked(station)
        if auto_ready:
            self.resources_ready()
            wait_for(lambda:self.vision or self.c.stations[1].state==StationState.ALARM)
    def resources_ready(self):
        self.c.mark_source_ready(1); self.c.mark_output_ready(1)
    def detect(self,station=1): self.c.handle_vision_line('1,10,20,30,0,0,0,100,80')
    def close(self): self.c.shutdown()


def test_picked_placed_prefetch_wrong_scan_and_single_target_write(tmp_path):
    r=Rig(tmp_path)
    try:
        r.detect(); wait_for(lambda:len(r.robot)==1)
        assert len(r.robot[0].split(','))==24
        assert list(map(float,r.robot[0].split(',')[1:4]))==[100,80,60]
        assert r.c.stations[1].cursor==0
        r.c.handle_robot_line('PICKED,1'); wait_for(lambda:len(r.vision)==2)
        r.detect() # Prefetch while holding the current box must not change tool targets.
        r.transport.values.update(scan_seq=2,scan_state=3,barcode='WRONG')
        wait_for(lambda:r.c.plc_view()['last_scan'].get('seq')==2)
        assert r.c.stations[1].cursor==0 and len(r.transport.writes)==2
        r.c.handle_robot_line('PLACED,1'); wait_for(lambda:len(r.robot)==2)
        assert r.c.stations[1].cursor==1 and len(r.transport.writes)==2
        r.c.handle_robot_line('PICKED,1'); r.c.handle_robot_line('PLACED,1')
        assert r.c.stations[1].cursor==2
        r.c.handle_robot_line('PLACED,1'); assert r.c.stations[1].cursor==2
        r.transport.values['scan_seq']=4
        wait_for(lambda:r.c.plc_view()['last_scan'].get('seq')==4)
        records=[json.loads(x) for x in r.c._scan_store.read_text(encoding='utf8').splitlines()]
        assert [x['seq'] for x in records]==[2,4]
        assert all(x['barcode']=='' and x['association']=='unassigned' for x in records)
    finally:r.close()


def test_target_is_committed_before_first_photo_and_logged_for_user(tmp_path):
    r=Rig(tmp_path,1)
    try:
        assert r.trace[:3]==[('write',dict(target_length=100,target_width=80)),
                            ('write',dict(tool_request_seq=1)),('photo','d,1')]
        assert not r.robot
        photo_log=[event for event in r.logs if '上位机 -> 视觉：d,1' in event['message']]
        assert len(photo_log)==1 and photo_log[0]['level']=='INFO'
        app=QApplication.instance() or QApplication([])
        c=LightWorkbenchController({},JsonStateStore(tmp_path/'gui/state.json'),ManualLogisticsAdapter())
        w=LightHostWorkbenchWindow(c,{},root=ROOT,workdir=tmp_path/'gui',auto_prepare=False)
        try:
            assert w.log_scope.currentData()=='USER'
            w._on_controller_event('log',photo_log[0])
            assert 'd,1' in w.activity.toPlainText()
        finally:w.close()
    finally:r.close()


def test_user_logs_show_vision_robot_task_and_receipts_once_and_clear(tmp_path):
    r=Rig(tmp_path,2)
    try:
        r.detect();wait_for(lambda:len(r.robot)==1)
        r.c.handle_robot_line('PICKED,1')
        r.c.handle_robot_line('PLACED,1')
        expected=['视觉 -> 1,10,20,30,0,0,0,100,80',
                  '上位机 -> 机器人：'+r.robot[0],
                  '机器人 -> PICKED,1','机器人 -> PLACED,1']
        for text in expected:
            found=[event for event in r.logs if event['message']==text]
            assert len(found)==1 and found[0]['level']=='INFO'
        app=QApplication.instance() or QApplication([])
        c=LightWorkbenchController({},JsonStateStore(tmp_path/'gui/state.json'),ManualLogisticsAdapter())
        w=LightHostWorkbenchWindow(c,{},root=ROOT,workdir=tmp_path/'gui',auto_prepare=False)
        try:
            assert w.log_scope.currentData()=='USER'
            for event in r.logs:w._on_controller_event('log',event)
            for text in expected:assert text in w.activity.toPlainText()
            before=c.snapshot()
            w.clear_log_button.click()
            w.log_scope.setCurrentIndex(1);w.log_scope.setCurrentIndex(0)
            assert not w.activity.toPlainText() and c.snapshot()==before
        finally:w.close()
    finally:r.close()


def test_tool_state_lost_after_photo_discards_old_image_and_rephotos(tmp_path):
    r=Rig(tmp_path,1)
    try:
        r.c._target_key=None
        r.detect()
        wait_for(lambda:len(r.vision)==2)
        assert not r.robot and len(r.transport.writes)==4
        r.detect();wait_for(lambda:len(r.robot)==1)
        assert len(r.transport.writes)==4
    finally:r.close()


def test_disconnect_while_holding_skips_prefetch_without_resizing(tmp_path):
    r=Rig(tmp_path,2)
    try:
        r.detect();wait_for(lambda:r.robot)
        r.c.disconnect_plc()
        r.c.handle_robot_line('PICKED,1')
        assert r.c.stations[1].state==StationState.WAIT_PLACED
        assert len(r.vision)==1 and len(r.transport.writes)==2
        r.c.handle_robot_line('PLACED,1')
        assert r.c.stations[1].cursor==1
        assert r.c.stations[1].state==StationState.ALARM
    finally:r.close()


def test_barcode_10001_is_ascii_text_not_uint():
    from pallet_host.plc import codec
    cfg=config();point=cfg.points['barcode']
    encoded=codec.encode('10001',point,cfg)
    assert encoded[:3]==[12592,12336,12544]
    assert codec.decode(encoded,point,cfg,length=5)=='10001'
    encoded_uint=codec.encode(10001,cfg.points['tool_request_seq'],cfg)
    words=encoded_uint+[0]*(point.count-2)
    assert codec.decode(words,point,cfg,length=5)!='10001'


def test_resources_removed_during_target_write_does_not_trigger_photo(tmp_path):
    r=Rig(tmp_path,1,auto_ready=False)
    try:
        callbacks=[]
        r.c.plc_service.submit=lambda seq,targets,done:callbacks.append(done)
        r.resources_ready()
        assert len(callbacks)==1 and not r.vision
        r.c.mark_source_cleared(1)
        callbacks[0](True,'')
        assert not r.vision and not r.robot
        assert r.c.stations[1].state==StationState.WAIT_RESOURCES
    finally:r.close()


def test_prefetch_retry_after_placed_is_promoted_to_current_photo(tmp_path):
    r=Rig(tmp_path,2)
    try:
        r.detect();wait_for(lambda:r.robot)
        r.c.handle_robot_line('PICKED,1')
        operation=deepcopy(r.c.vision_operation)
        r.c.vision_operation=dict(operation,kind='RETRY_WAIT')
        r.c.handle_robot_line('PLACED,1')
        r.c._target_key=None
        r.c._retry_photo(operation)
        wait_for(lambda:len(r.vision)==3)
        assert r.c.vision_operation['prefetch'] is False
        assert len(r.transport.writes)==4
        r.detect();wait_for(lambda:len(r.robot)==2)
    finally:r.close()


def test_uncertain_trigger_blocks_robot_then_reconnect_requires_reissue(tmp_path):
    r=Rig(tmp_path,1,fail_trigger=True)
    try:
        wait_for(lambda:r.c.stations[1].state==StationState.ALARM)
        assert not r.vision and not r.robot and r.c.stations[1].cursor==0
        assert r.c._tool_seq==1
        r.c.disconnect_plc()
        r.transport.fail_trigger=False
        r.c.plc_service=LightService(config(),r.c._status_callback(),lambda _:r.transport)
        r.c.start_plc(); wait_for(lambda:r.c.plc_view()['ready'])
        r.c.retry_alarm(1); wait_for(lambda:r.vision);r.detect();wait_for(lambda:r.robot)
        assert r.transport.writes[-1]==dict(tool_request_seq=2)
    finally:r.close()


def test_shared_tool_switches_sku_for_other_station_even_same_dimensions(tmp_path):
    r=Rig(tmp_path,1)
    try:
        other=r.c.stations[2]; other.plan=plan(tmp_path,1,'B'); other.state=StationState.WAIT_RESOURCES
        r.c.jobs.append(TaskJob(other.plan.task_id,other.plan.order_path))
        with r.c.lock:r.c._sync_resources_locked(other)
        r.c.mark_source_ready(2); r.c.mark_output_ready(2)
        r.detect(); wait_for(lambda:len(r.robot)==1)
        r.c.handle_robot_line('PICKED,1'); r.c.handle_robot_line('PLACED,1')
        wait_for(lambda:r.c.active_station_id==2)
        wait_for(lambda:len(r.vision)==2)
        r.detect(2); wait_for(lambda:len(r.robot)==2)
        assert len(r.transport.writes)==4
        assert r.c._target_applied['sku']=='B'
    finally:r.close()


def test_formal_gui_has_six_points_no_device_autoconnect_and_no_barcode_required(tmp_path):
    app=QApplication.instance() or QApplication([])
    c=LightWorkbenchController({},JsonStateStore(tmp_path/'state.json'),ManualLogisticsAdapter())
    w=LightHostWorkbenchWindow(c,{},root=ROOT,workdir=tmp_path,auto_prepare=False)
    try:
        assert len(w.point_names)==6 and not any(e.connected for e in w.endpoints.values())
        assert c.plc_service is None
        w.refresh_workbench()
        assert '握手' not in w.plc_connection_detail.text()
        assert set(w.connection_fields['plc'])=={'host','port','unit_id','write_enabled','poll_seconds','response_seconds','stale_seconds'}
        assert '重读当前箱' not in w.station_widgets[1]['buttons']
        assert '恢复任务' in w.station_widgets[1]['buttons']
        assert w.connections_value()['points']['protocol_version']=='light_v2'
    finally:w.close()


def test_remote_request_seq_is_reconciled_and_reserved_before_write(tmp_path):
    r=Rig(tmp_path,1,auto_ready=False)
    try:
        r.transport.values['tool_request_seq']=99
        wait_for(lambda:r.c._tool_seq==99)
        observed=[]
        def delayed(seq,targets,done):
            saved=r.c.store.load()
            observed.append((seq,saved['light_plc_state']['tool_request_seq'],done))
        r.c.plc_service.submit=delayed
        r.resources_ready()
        assert observed[0][:2]==(100,100) and not r.robot
        assert not r.vision
        assert r.c.stations[1].state==StationState.WAIT_GRIPPER
        r.c._pump_locked()
        assert len(observed)==1 # No repeated target writes while awaiting transport acknowledgment.
        r.c.disconnect_plc()
        observed[0][2](True,'') # Late reply on old connection cannot issue a grab.
        assert not r.vision and not r.robot
    finally:r.close()


def test_readonly_does_not_issue_a_target_or_robot_task(tmp_path):
    r=Rig(tmp_path,1,auto_ready=False)
    try:
        r.c.handle_plc_status(dict(connected=True,ready=False,read_only=True,values={},read_at=time.monotonic(),error=''))
        r.resources_ready()
        assert r.c.stations[1].state==StationState.ALARM
        assert not r.vision and not r.robot and not r.transport.writes
    finally:r.close()


def test_restart_preserves_old_owner_but_never_restores_target_cache(tmp_path):
    r=Rig(tmp_path,1)
    r.close()
    saved=JsonStateStore(tmp_path/'state.json').load()
    saved['plc_state']={'owner':dict(station=1,cycle=123,phase='recovery')}
    saved['light_plc_state']['tool_request_seq']=17
    JsonStateStore(tmp_path/'state.json').save(saved)
    c=LightWorkbenchController(dict(auto_start_on_blocked=False),JsonStateStore(tmp_path/'state.json'),ManualLogisticsAdapter())
    try:
        assert c._tool_seq==17 and c._target_key is None
        assert c.plc_service is None and c.stations[1].state==StationState.RECOVERY_REQUIRED
        with pytest.raises(Exception,match='旧PLC周期'):c.resume_after_restart(1)
        with pytest.raises(Exception,match='旧PLC周期'):c.recover_as_placed(1)
        assert c._legacy_owner['cycle']==123
    finally:c.shutdown()


def test_six_point_import_export_roundtrip(tmp_path,monkeypatch):
    from PySide6.QtWidgets import QFileDialog
    app=QApplication.instance() or QApplication([])
    c=LightWorkbenchController({},JsonStateStore(tmp_path/'state.json'),ManualLogisticsAdapter())
    w=LightHostWorkbenchWindow(c,{},root=ROOT,workdir=tmp_path,auto_prepare=False)
    exported=tmp_path/'exported.json'
    monkeypatch.setattr(QFileDialog,'getSaveFileName',lambda *a,**k:(str(exported),'JSON'))
    monkeypatch.setattr(QFileDialog,'getOpenFileName',lambda *a,**k:(str(exported),'JSON'))
    def pump():
        end=time.monotonic()+5
        while w._busy and time.monotonic()<end:app.processEvents();time.sleep(.01)
        assert not w._busy
    try:
        w.export_points();pump()
        assert len(json.loads(exported.read_text(encoding='utf8'))['points'])==6
        w.point_table.item(0,3).setText('222')
        w.import_points();pump()
        assert w.point_table.item(0,3).text()=='19'
        w.save_connections();pump()
        assert len(JsonStateStore(tmp_path/'connections.json').load()['points']['points'])==6
    finally:w.close()
