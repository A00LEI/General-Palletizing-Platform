from copy import deepcopy
from types import SimpleNamespace
import time

import pytest

from pallet_host.plc.config import PlcConfig
from pallet_host.plc.protocol import simulation_point_map, PlcCommand, CommandKind
from pallet_host.plc.service import PlcService
from pallet_host.plc.simulator import simulation_config
from pallet_host.plc.transport import ModbusTransport, SnapshotChanged
from .plc_fixture import wait_for


def config():
    return PlcConfig.parse(simulation_config(15020),simulation_point_map())


@pytest.mark.parametrize('error', ['exception','short','ack'])
def test_register_response_or_ack_failure_is_not_success(error):
    t = ModbusTransport(config())
    response = SimpleNamespace(isError=lambda:error=='exception',registers=[0],address=999,count=1)
    t.client.read_holding_registers = lambda *a,**kw: response
    t.client.write_registers = lambda *a,**kw: response
    try:
        with pytest.raises(OSError):
            if error=='ack':
                t.write_values({'host_heartbeat':1})
            else:
                t._read('holding',0,2)
    finally:
        t.close()


def test_command_timeout_after_commit_is_never_replayed():
    states,commands = [],[]
    class UncertainTransport:
        def __init__(self,_): pass
        def connect(self): pass
        def close(self): pass
        def write_values(self,_): pass
        def snapshot(self):
            return dict(plc_boot=1,plc_heartbeat=int(time.monotonic()*100),plc_protocol=1,accepted_session=45,
                        fault_code=0,robot_empty=True,motion_idle=True,safe_adjust=True,adjust_busy=False)
        def send(self,command):
            commands.append(command)
            raise TimeoutError('synthetic ACK loss after commit')
    service = PlcService(config(),45,states.append,transport_factory=UncertainTransport)
    try:
        service.start()
        wait_for(lambda: states and states[-1]['ready'])
        service.submit(PlcCommand(2,CommandKind.ADJUST,45))
        wait_for(lambda: any('ACK loss' in x['error'] for x in states))
        service.reconnect()
        time.sleep(0.25)
        assert len(commands)==1
    finally:
        service.stop()


def test_read_only_monitor_never_writes_heartbeat_or_opens_session():
    payload = simulation_config(15020)
    payload['write_enabled'] = False
    cfg = PlcConfig.parse(payload,simulation_point_map())
    states,writes = [],[]
    class Monitor:
        def __init__(self,_): pass
        def connect(self): pass
        def close(self): pass
        def snapshot(self):
            return dict(plc_boot=1,plc_heartbeat=int(time.monotonic()*100),plc_protocol=1,accepted_session=0,fault_code=0)
        def write_values(self,value): writes.append(value)
        def send(self,value): writes.append(value)
    service = PlcService(cfg,56,states.append,transport_factory=Monitor)
    try:
        service.start()
        wait_for(lambda: bool(states))
        time.sleep(0.15)
        assert states[-1]['connected'] and states[-1]['read_only'] and not states[-1]['ready']
        assert not writes
        with pytest.raises(PermissionError):
            service.submit(PlcCommand(2,CommandKind.ADJUST,56))
    finally:
        service.stop()


@pytest.mark.parametrize('versions', [(1,), (2,4,4)])
def test_torn_or_odd_snapshot_never_becomes_a_business_event(versions):
    transport = ModbusTransport(config())
    sequence = iter(versions)
    def read(names):
        return dict(snapshot_version=next(sequence))
    transport.read_points = read
    try:
        with pytest.raises(SnapshotChanged):
            transport.snapshot()
    finally:
        transport.close()


def test_persistent_torn_snapshot_withdraws_connection_trust():
    payload = simulation_config(15020)
    payload['stale_seconds'] = 0.12
    cfg = PlcConfig.parse(payload,simulation_point_map())
    states = []
    class Torn:
        def __init__(self,_): pass
        def connect(self): pass
        def close(self): pass
        def snapshot(self): raise SnapshotChanged('synthetic half update')
    service = PlcService(cfg,45,states.append,transport_factory=Torn)
    try:
        service.start()
        wait_for(lambda: bool(states))
        assert not states[-1]['fresh'] and not states[-1]['ready']
    finally:
        service.stop()
