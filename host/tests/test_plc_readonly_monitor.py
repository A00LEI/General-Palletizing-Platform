from copy import deepcopy
import time

import pytest
from PySide6.QtWidgets import QApplication

from pallet_host.plc.protocol import STATUS_FIELDS
from pallet_host.plc.service import PlcService
from pallet_host.plc.transport import SnapshotChanged
from pallet_host.workbench_settings import connection_defaults,validate_connections
from pallet_host.workbench_ui import HostWorkbenchWindow
from .test_manual_workbench import controller,ROOT
from .plc_fixture import wait_for


def cfg(write=False):
    value=connection_defaults()
    value['plc'].update(write_enabled=write,poll_seconds=.01,stale_seconds=.04)
    return validate_connections(value)


def blank():
    return {k:'' if v=='text' else False if v=='bool' else 0 for k,v in STATUS_FIELDS.items()}


@pytest.mark.parametrize('case',['blank','version','stale','fault'])
def test_readonly_unready_stays_connected_and_never_writes(case):
    values=blank()
    if case!='blank':
        values.update(plc_protocol=1,plc_boot=2,plc_heartbeat=3)
    if case=='version':
        values['plc_protocol']=99
    if case=='fault':
        values['fault_code']=7
    states,writes,closes=[],[],[]
    class Peer:
        def __init__(self,_): pass
        def connect(self): pass
        def close(self): closes.append(True)
        def snapshot(self): return dict(values)
        def write_values(self,value): writes.append(value)
        def send(self,value): writes.append(value)
    service=PlcService(cfg(),123,states.append,transport_factory=Peer,auto_reconnect=False,monitor_unready=True)
    try:
        service.start()
        wait_for(lambda:len(states)>=8)
        assert service._thread.is_alive() and all(x['connected'] for x in states)
        assert all(not x['ready'] and x['read_only'] for x in states)
        assert not writes and not closes
        assert '协议版本' in states[-1]['error'] if case in {'blank','version'} else '心跳' in states[-1]['error']
        if case=='blank':
            assert '启动号为0' in states[-1]['error']
        if case=='fault':
            assert '故障码7' in states[-1]['error']
        # The same connection can observe valid feedback after manual initialization.
        values.update(plc_protocol=1,plc_boot=2,fault_code=0)
        values['plc_heartbeat']+=1
        wait_for(lambda:states[-1]['error']=='')
        assert not states[-1]['ready'] and not writes
    finally:
        service.stop()


def test_monitor_option_cannot_relax_writable_execution():
    states,writes=[],[]
    class Peer:
        def __init__(self,_): pass
        def connect(self): pass
        def close(self): pass
        def snapshot(self): return blank()
        def write_values(self,value): writes.append(value)
        def send(self,value): writes.append(value)
    service=PlcService(cfg(True),123,states.append,transport_factory=Peer,auto_reconnect=False,monitor_unready=True)
    try:
        service.start()
        wait_for(lambda:bool(states))
        service._thread.join(1)
        assert not service.monitor_unready and not service._thread.is_alive()
        assert not states[-1]['connected'] and not states[-1]['ready']
        assert 'identity mismatch' in states[-1]['error'] and not writes
    finally:
        service.stop()


def test_readonly_odd_snapshot_waits_without_publishing_torn_values():
    states,closes=[],[]
    class Peer:
        def __init__(self,_): pass
        def connect(self): pass
        def close(self): closes.append(True)
        def snapshot(self): raise SnapshotChanged('odd')
        def write_values(self,value): pytest.fail('read-only write')
        def send(self,value): pytest.fail('read-only command')
    service=PlcService(cfg(),123,states.append,transport_factory=Peer,auto_reconnect=False,monitor_unready=True)
    try:
        service.start()
        wait_for(lambda:len(states)>=8)
        assert all(s['connected'] and not s['fresh'] and s['values']=={} and not s['ready'] for s in states)
        assert not closes and service._thread.is_alive()
    finally:
        service.stop()


def test_real_read_failure_still_disconnects_monitor():
    states=[]
    class Peer:
        def __init__(self,_): pass
        def connect(self): pass
        def close(self): pass
        def snapshot(self): raise OSError('test peer closed')
    service=PlcService(cfg(),123,states.append,transport_factory=Peer,auto_reconnect=False,monitor_unready=True)
    try:
        service.start()
        wait_for(lambda:bool(states))
        service._thread.join(1)
        assert not states[-1]['connected'] and not service._thread.is_alive()
        assert 'peer closed' in states[-1]['error']
    finally:
        service.stop()


def test_gui_shows_connection_and_unready_reason_inline(tmp_path):
    app=QApplication.instance() or QApplication([])
    c=controller(tmp_path)
    w=HostWorkbenchWindow(c,{},root=ROOT,workdir=tmp_path,auto_prepare=False)
    try:
        values=blank()
        status=dict(connected=True,ready=False,fresh=False,read_only=True,values=values,
            read_at=time.monotonic(),error='PLC协议版本未初始化（当前0，应为1）；PLC启动号为0')
        logs=[]
        c.subscribe(lambda kind,payload:logs.append(payload['message']) if kind=='log' else None)
        c.handle_plc_status(status)
        c.handle_plc_status(status)
        w.refresh_workbench()
        assert w.connection_states['plc'].text()=='只读已连接'
        assert 'Modbus读取正常' in w.plc_connection_detail.text()
        assert '当前0，应为1' in w.plc_connection_detail.text()
        assert w.point_connection_detail.text()==w.plc_connection_detail.text()
        assert sum('PLC 只读监视已连接' in s for s in logs)==1
        assert not c._ready_plc()
    finally:
        w.close()
