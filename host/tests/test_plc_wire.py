import time
import pytest

from pallet_host.plc.protocol import PlcCommand, CommandKind
from pallet_host.plc.service import PlcService
from pallet_host.plc.transport import ModbusTransport
from .plc_fixture import PlcProcess, wait_for


def test_independent_modbus_process_command_and_one_shot_permit(tmp_path):
    plc = PlcProcess(tmp_path / 'plc')
    transport = ModbusTransport(plc.config)
    try:
        transport.connect()
        assert transport.snapshot()['plc_protocol'] == 1
        transport.write_values({'host_heartbeat': 1})
        transport.send(PlcCommand(1, CommandKind.OPEN_SESSION, 123))
        wait_for(lambda: transport.snapshot()['accepted_session'] == 123)
        adjust = PlcCommand(2, CommandKind.ADJUST, 123, station=1,
                            dimensions=dict(box_length=100,box_width=80,box_height=60,
                                            target_length=100,target_width=80))
        transport.send(adjust)
        wait_for(lambda: transport.snapshot()['adjust_done'] == 2)
        assert transport.snapshot()['actual_length'] == 100
        transport.send(adjust)
        time.sleep(0.1)
        assert len([c for c in plc.control('status')['commands'] if c['command_kind'] == 2]) == 1
        transport.send(PlcCommand(3, CommandKind.ARM, 123, station=1, cycle=5, attempt=1))
        wait_for(lambda: transport.snapshot()['armed_cycle'] == 5)
        plc.control('picked')
        plc.control('scan', barcode='00123')
        result = wait_for(lambda: (v if (v := transport.snapshot())['scan_state'] == 2 else None))
        assert result['barcode'] == '00123'
        with pytest.raises(ValueError):
            plc.control('placed')
        transport.send(PlcCommand(4, CommandKind.DECIDE, 123, station=1, cycle=5,
                                  attempt=1, result=result['scan_version'], decision=1))
        wait_for(lambda: transport.snapshot()['permit_consumed'])
        plc.control('placed')
        wait_for(lambda: transport.snapshot()['placed_cycle'] == 5)
    finally:
        transport.close()
        plc.close()


def test_service_opens_session_and_detects_stalled_heartbeat(tmp_path):
    plc = PlcProcess(tmp_path / 'plc')
    states = []
    service = PlcService(plc.config, 321, states.append)
    try:
        service.start()
        wait_for(lambda: states and states[-1]['ready'])
        plc.control('fault', freeze_heartbeat=True)
        wait_for(lambda: states and not states[-1]['fresh'] and 'heartbeat' in states[-1]['error'], timeout=5)
        assert not states[-1]['ready']
        offset = len(states)
        service.reconnect()
        time.sleep(0.5)
        assert not any(item['ready'] for item in states[offset:])
        plc.control('fault', freeze_heartbeat=False)
        wait_for(lambda: states[-1]['ready'])
    finally:
        service.stop()
        plc.close()
