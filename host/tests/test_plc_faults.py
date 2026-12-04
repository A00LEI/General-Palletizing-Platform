from copy import deepcopy
import time

import pytest

from pallet_host.agv import SimulatedAGVAdapter
from pallet_host.controller import ControllerError
from pallet_host.material_catalog import MaterialCatalog
from pallet_host.models import StationState
from pallet_host.plc_controller import PlcMasterController
from pallet_host.plc_factory import create_controller
from pallet_host.plc.service import PlcService
from pallet_host.plc.protocol import PlcCommand, CommandKind
from pallet_host.persistence import JsonStateStore
from pallet_host.plc_interlock import ToolModel
from .plc_fixture import PlcProcess
from .plc_fixture import wait_for
from .test_plc_controller import h, model, plan


@pytest.mark.parametrize('options', [dict(adjust_error=True),dict(size_error=5)])
def test_adjust_failure_or_actual_size_error_never_sends_robot(tmp_path, options):
    plc = PlcProcess(tmp_path/'plc')
    c = None
    try:
        plc.control('fault',**options)
        config = dict(auto_start_on_blocked=False,station_blocked_retry_seconds=999,
                      order_exchange=dict(input_directory=str(tmp_path),output_directory=str(tmp_path)))
        robot,vision = [],[]
        c = PlcMasterController(config,JsonStateStore(tmp_path/'state.json'),SimulatedAGVAdapter(),
            plc_config=plc.config,catalog=MaterialCatalog(dict(version=1,materials={'A':['00001']})),
            tool=ToolModel(model(),'simulation'))
        c.set_senders(lambda x:not vision.append(x),lambda x:not robot.append(x),lambda _:True)
        c.set_connection('vision',True)
        c.set_connection('robot',True)
        s = c.stations[1]
        s.plan = plan(tmp_path,1)
        with c.lock:
            c._sync_resources_locked(s)
        c.start_plc()
        wait_for(c._ready_plc)
        c.mark_source_ready(1)
        c.mark_output_ready(1)
        wait_for(lambda: c.interlock.owner and c.interlock.owner.phase=='recovery')
        assert not robot and not vision
        assert c.stations[1].cursor==0
        if options.get('size_error'):
            assert '实际尺寸' in c.interlock.owner.error
        else:
            assert '拒绝命令' in c.interlock.owner.error
    finally:
        if c:
            c.shutdown()
        plc.close()


def test_read_failed_even_with_correct_barcode_is_rejected(h):
    h.pick()
    h.scan('00001',failed=True)
    wait_for(lambda: h.controller.interlock.owner.phase=='scan_rejected')
    assert not h.plc.control('status')['values']['permit_consumed']
    assert h.controller.stations[1].cursor==0


def test_source_generation_change_fails_closed(h):
    h.pick()
    with h.controller.lock:
        h.controller.interlock.source_generations[1] += 1
    wait_for(lambda: h.controller.interlock.owner.phase=='recovery')
    assert not h.plc.control('status')['values']['permit_consumed']


def test_real_plc_disconnect_retains_physical_owner(h):
    h.pick()
    h.plc.control('shutdown')
    h.plc.process.wait(timeout=5)
    wait_for(lambda: h.controller.interlock.owner.phase=='recovery')
    assert h.controller.active_station_id==1
    assert h.controller.stations[1].cursor==0
    assert not h.controller._ready_plc()
    with pytest.raises(ControllerError):
        h.controller.clear_all_state()


def test_actual_gripper_drift_during_vision_blocks_arm(h):
    with h.controller.lock:
        h.controller._plc_status['values']['actual_length'] += 5
        h.controller.handle_vision_line('1,10,20,30,0,0,0,100,80')
    assert h.controller.interlock.owner.phase=='recovery'
    assert not h.robot


def test_host_restart_retains_held_owner_and_invalidates_changed_catalog(h):
    h.pick()
    h.scan()
    wait_for(lambda: h.controller.interlock.owner.approved)
    c = h.controller
    old_session = c.interlock.session
    c.shutdown()
    c = PlcMasterController(h.config,h.store,SimulatedAGVAdapter(),plc_config=h.plc.config,
        catalog=MaterialCatalog(dict(version=1,materials={'A':['NEW-CODE'],'B':['00002']})),tool=h.tool)
    h.controller = c
    assert c.interlock.owner.phase=='recovery'
    assert not c.interlock.owner.approved
    assert c.interlock.session != old_session
    assert c.active_station_id==1
    assert c.stations[1].cursor==0
    with pytest.raises(ControllerError):
        c.recover_as_placed(1,confirmed=True)
    with pytest.raises(ControllerError):
        c.clear_all_state()


def test_explicit_confirmation_is_required_and_phase_timeout_locks_owner(h):
    h.pick()
    with pytest.raises(ControllerError):
        h.controller.recover_as_cleared(1)
    with pytest.raises(ControllerError):
        h.controller.recover_as_placed(1)
    with h.controller.lock:
        h.controller.interlock.owner.deadline = time.monotonic()-1
    wait_for(lambda: h.controller.interlock.owner.phase=='recovery')
    assert h.controller.active_station_id==1
    assert h.controller.stations[1].cursor==0


def test_approved_restart_manual_commit_is_single_and_requires_empty(h):
    h.pick()
    h.scan()
    wait_for(lambda: h.controller.interlock.owner.phase=='placed')
    h.controller.shutdown()
    c = PlcMasterController(h.config,h.store,SimulatedAGVAdapter(),plc_config=h.plc.config,catalog=h.catalog,tool=h.tool)
    h.controller = c
    c.set_senders(lambda _:True,lambda _:True,lambda _:True)
    c.start_plc()
    with pytest.raises(ControllerError):
        c.recover_as_placed(1,confirmed=True)
    h.plc.control('manual_clear')
    wait_for(c._ready_plc)
    c.recover_as_placed(1,confirmed=True)
    wait_for(lambda: c.interlock.owner is None)
    assert c.stations[1].cursor==1
    with pytest.raises(ControllerError):
        c.recover_as_placed(1,confirmed=True)
    assert c.stations[1].cursor==1


def test_transport_constructor_error_is_visible(h):
    states = []
    def factory(_):
        raise RuntimeError('synthetic unavailable driver')
    service = PlcService(h.plc.config,123,states.append,transport_factory=factory)
    try:
        service.start()
        wait_for(lambda: bool(states))
        assert not states[-1]['ready']
        assert 'unavailable driver' in states[-1]['error']
    finally:
        service.stop()
