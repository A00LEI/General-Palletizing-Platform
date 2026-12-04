from copy import deepcopy
import json
from pathlib import Path
from threading import RLock
import time

import pytest
from PySide6.QtWidgets import QApplication,QFileDialog

from pallet_host.plc import codec
from pallet_host.plc.light import (PROTOCOL,BARCODE_BYTES,LightTransport,migrate_connections,migrate_point_map)
from pallet_host.workbench_settings import light_connection_defaults,validate_connections,defaults
from pallet_host.workbench_network import PointRecorder
from pallet_host.light_workbench_controller import LightWorkbenchController
from pallet_host.light_workbench_ui import LightHostWorkbenchWindow
from pallet_host.manual_logistics import ManualLogisticsAdapter
from pallet_host.persistence import JsonStateStore

ROOT=Path(__file__).resolve().parents[2]
CODE='1020038889uKnUdV'


def old_seven_config():
    value=light_connection_defaults()
    value['plc']['write_enabled']=True
    value['points']['protocol_version']='light_v1'
    value['points']['encoding']='utf-8'
    value['points']['points']['barcode']['count']=64
    value['points']['points']['barcode_length']=dict(area='holding',address=135,kind='u16',count=1,direction='read')
    return value


class RegisterTransport(LightTransport):
    """Use production grouping, decoding and framing with inspectable registers."""
    def __init__(self):
        options=light_connection_defaults()
        options['plc']['write_enabled']=True
        self.config=validate_connections(options)
        self.lock=RLock();self.recorder=PointRecorder();self.registers={};self.requests=[]
    def _read(self,area,address,count):
        self.requests.append((address,count))
        return [self.registers.get(i,0) for i in range(address,address+count)]
    def put(self,name,value):
        point=self.config.points[name]
        self.registers.update({point.address+i:n for i,n in enumerate(codec.encode(value,point,self.config))})
    def publish(self,code=CODE,state=2,seq=2):
        self.put('scan_state',state);self.put('scan_seq',seq);self.put('barcode',code)


@pytest.mark.parametrize('unused_length',[0,4,16,65535])
def test_reads_exactly_eight_registers_and_never_reads_135(unused_length):
    t=RegisterTransport();t.registers[135]=unused_length;t.publish()
    result=t.snapshot()
    assert result['values']['barcode']==CODE and len(result['values']['barcode'])==16
    assert 'barcode_length' not in result['values'] and 'barcode_length' not in result['monitor_values']
    assert (136,8) in t.requests
    assert not any(start<=135<start+count for start,count in t.requests)
    assert not any(start<=144<start+count for start,count in t.requests)


@pytest.mark.parametrize('code',['0000000000000001','ABCDefgh12345678',CODE])
def test_case_and_leading_zero_preserved(code):
    t=RegisterTransport();t.publish(code)
    assert t.snapshot()['values']['barcode']==code


@pytest.mark.parametrize('code',['10001','123456789012345','12345678\0abcdefg'])
def test_success_with_short_or_null_padded_payload_is_not_committed(code):
    t=RegisterTransport();t.publish(code)
    result=t.snapshot()
    assert 'scan_seq' not in result['values']
    assert '扫码数据无效' in result['scan_error']
    assert result['monitor_values']['scan_seq']==2


def test_non_ascii_success_is_not_committed():
    t=RegisterTransport();t.publish();t.registers[136]=0xff31
    result=t.snapshot()
    assert 'scan_seq' not in result['values'] and result['scan_error']


@pytest.mark.parametrize('state',[0,3])
def test_failure_and_idle_do_not_reuse_corrupted_residual_code(state):
    t=RegisterTransport();t.publish(state=state);t.registers[136]=0xffff
    result=t.snapshot()
    assert not result['scan_error']
    if state==3:
        assert result['values']['barcode']=='' and result['values']['scan_state']==3
    else:
        assert 'scan_seq' not in result['values']


def test_odd_and_read_race_are_monitor_only():
    t=RegisterTransport();t.publish(seq=3)
    assert t.snapshot()['monitor_values']['barcode']==CODE
    assert 'scan_seq' not in t.snapshot()['values']
    t.put('scan_seq',4)
    original=t._read;calls=[]
    def racing(area,address,count):
        value=original(area,address,count)
        if address==133:
            calls.append(address)
            if len(calls)==1:t.put('scan_seq',6)
        return value
    t._read=racing
    result=t.snapshot()
    assert result['monitor_values']['scan_seq']==6 and 'scan_seq' not in result['values']


def test_old_seven_points_migrate_to_six_preserving_addresses_and_original():
    old=old_seven_config();old['points']['points']['barcode']['address']=500
    original=deepcopy(old);new=migrate_connections(old)
    assert old==original and len(new['points']['points'])==6
    assert new['points']['protocol_version']==PROTOCOL
    assert new['points']['encoding']=='ascii' and not new['plc']['write_enabled']
    assert 'barcode_length' not in new['points']['points']
    assert new['points']['points']['barcode']['address']==500
    assert new['points']['points']['barcode']['count']==8
    for name in ('target_length','target_width','tool_request_seq','scan_state','scan_seq'):
        assert new['points']['points'][name]==old['points']['points'][name]
    cfg=validate_connections(old)
    assert len(cfg.points)==6 and cfg.encoding=='ascii' and not cfg.write_enabled
    new['plc']['write_enabled']=True
    assert migrate_connections(new)==new # A current config is not silently disabled.


@pytest.mark.parametrize('mutation',[
    lambda p:p.update(encoding='utf-8'),
    lambda p:p['points']['barcode'].update(count=7),
    lambda p:p['points']['barcode'].update(count=64),
    lambda p:p['points'].update(barcode_length=dict(area='holding',address=135,kind='u16',count=1,direction='read')),
])
def test_current_protocol_rejects_non_ascii_or_variable_width(mutation):
    options=light_connection_defaults();mutation(options['points'])
    with pytest.raises(ValueError):validate_connections(options)


def test_unknown_version_is_not_silently_migrated():
    points=old_seven_config()['points'];points['protocol_version']='unknown'
    with pytest.raises(ValueError,match='未知'):migrate_point_map(points)


def test_invalid_barcode_is_only_diagnostic_and_does_not_block_placed(tmp_path):
    from .test_light_plc import Rig
    from .plc_fixture import wait_for
    r=Rig(tmp_path,2)
    try:
        r.detect();wait_for(lambda:r.robot)
        r.transport.values.update(scan_seq=2,scan_state=2,barcode='10001')
        wait_for(lambda:r.c.plc_view().get('scan_error','').startswith('扫码数据无效'))
        assert r.c.plc_view()['ready'] and not r.c.plc_view()['last_scan']
        r.c.handle_robot_line('PICKED,1');r.c.handle_robot_line('PLACED,1')
        assert r.c.stations[1].cursor==1
        assert any('格式异常' in event['message'] for event in r.logs)
    finally:r.close()


def test_startup_migrates_saved_and_active_context_without_overwriting_file(tmp_path):
    old=old_seven_config();recipe=defaults()
    store=JsonStateStore(tmp_path/'state.json')
    c=LightWorkbenchController({},store,ManualLogisticsAdapter())
    c.active_context=dict(recipe=recipe,connections=old)
    c._last_scan=dict(seq=6,state=2,barcode='10001')
    c._save_and_emit_locked();c.shutdown()
    saved=store.load();saved['light_plc_state']['protocol']='light_v1';store.save(saved)
    original=json.dumps(old,ensure_ascii=False,indent=2)
    path=tmp_path/'connections.json';path.write_text(original,encoding='utf8')
    restored=LightWorkbenchController({},store,ManualLogisticsAdapter())
    app=QApplication.instance() or QApplication([])
    w=LightHostWorkbenchWindow(restored,{},root=ROOT,workdir=tmp_path,auto_prepare=False)
    try:
        assert path.read_text(encoding='utf8')==original
        assert len(w.point_names)==6 and 'barcode_length' not in w.point_names
        assert restored.active_context['connections']['points']['protocol_version']==PROTOCOL
        assert not restored.active_context['connections']['plc']['write_enabled']
        assert restored._last_scan['barcode']=='10001' and restored._last_scan['historical']
        assert '迁移' in w.order_notice.text()
        assert restored.plc_service is None and not any(e.connected for e in w.endpoints.values())
    finally:w.close()


def test_import_old_point_map_saves_fixed_width_without_length(tmp_path,monkeypatch):
    app=QApplication.instance() or QApplication([])
    c=LightWorkbenchController({},JsonStateStore(tmp_path/'state.json'),ManualLogisticsAdapter())
    w=LightHostWorkbenchWindow(c,{},root=ROOT,workdir=tmp_path,auto_prepare=False)
    path=tmp_path/'old_points.json';path.write_text(json.dumps(old_seven_config()['points']),encoding='utf8')
    monkeypatch.setattr(QFileDialog,'getOpenFileName',lambda *a,**k:(str(path),'JSON'))
    try:
        w.connection_fields['plc']['write_enabled'].setChecked(True)
        w.import_points()
        end=time.monotonic()+5
        while w._busy and time.monotonic()<end:app.processEvents();time.sleep(.01)
        assert not w._busy
        values=w.connections_value()
        assert len(values['points']['points'])==6 and 'barcode_length' not in values['points']['points']
        assert values['points']['points']['barcode']['count']==8 and not values['plc']['write_enabled']
    finally:w.close()
