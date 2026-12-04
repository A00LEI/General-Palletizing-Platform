import hashlib
import json
import time

import pytest

from pallet_host.agv import SimulatedAGVAdapter
from pallet_host.controller import ControllerError
from pallet_host.excel_io import load_order_plan_json
from pallet_host.material_catalog import MaterialCatalog
from pallet_host.models import StationState
from pallet_host.persistence import JsonStateStore
from pallet_host.plc_controller import PlcMasterController
from pallet_host.plc_interlock import ToolModel
from .plc_fixture import PlcProcess, wait_for


def model():
    return dict(commissioned=False, axis_order='LW', offset_l=0,offset_w=0,margin_l=0,margin_w=0,
                clearance=0,contact_height=20,body_height=20,tolerance_mm=1,
                min_l=20,max_l=1000,min_w=20,max_w=1000)


def plan(directory, quantity=2, sku='A'):
    from palletizing_algorithm import (PalletSpec, Order, GripperSpec, PlanningSettings,
                                      plan_order, result_to_contract)
    result = plan_order(PalletSpec(600,500,800), [Order(sku,100,80,60,quantity)],
                        settings=PlanningSettings(worker_count=1,box_gap=0),
                        gripper=GripperSpec(300,200,0,20,20))
    path = directory / (sku + '_result.json')
    path.write_text(json.dumps(result_to_contract(result), ensure_ascii=False), encoding='utf8')
    return load_order_plan_json(str(path), 'test-' + sku)


class Harness:
    def __init__(self, directory, quantity=2):
        self.directory = directory
        self.plc = PlcProcess(directory / 'plc')
        self.robot, self.vision = [], []
        self.config = dict(auto_start_on_blocked=False,station_blocked_retry_seconds=999,
                           timeouts=dict(robot_seconds=999,vision_seconds=999),
                           order_exchange=dict(input_directory=str(directory),output_directory=str(directory)))
        self.catalog = MaterialCatalog(dict(version=1,materials={'A':['00001'],'B':['00002']}))
        self.tool = ToolModel(model(), 'simulation')
        self.store = JsonStateStore(directory / 'host.json')
        self.controller = PlcMasterController(self.config,self.store,SimulatedAGVAdapter(),
            plc_config=self.plc.config,catalog=self.catalog,tool=self.tool)
        self.controller.set_senders(lambda line: not self.vision.append(line),
                                    lambda line: not self.robot.append(line),lambda line: True)
        self.controller.set_connection('vision',True)
        self.controller.set_connection('robot',True)
        station = self.controller.stations[1]
        station.plan = plan(directory, quantity)
        station.state = StationState.WAIT_RESOURCES
        with self.controller.lock:
            self.controller._sync_resources_locked(station)
        self.controller.start_plc()
        wait_for(self.controller._ready_plc)
        self.controller.mark_source_ready(1)
        self.controller.mark_output_ready(1)
        wait_for(lambda: bool(self.vision))

    def pick(self):
        count = len(self.robot)
        self.controller.handle_vision_line('1,10,20,30,0,0,0,100,80')
        wait_for(lambda: len(self.robot)>count)
        assert len(self.robot[-1].split(',')) == 24
        self.plc.control('picked')
        self.controller.handle_robot_line('PICKED,1')
        wait_for(lambda: self.controller.interlock.owner.phase=='scan')

    def scan(self, code='00001', **kwargs):
        self.plc.control('scan',barcode=code,**kwargs)

    def place(self):
        wait_for(lambda: self.plc.control('status')['values']['permit_consumed'])
        self.plc.control('placed')
        self.controller.handle_robot_line('PLACED,1')

    def close(self):
        if hasattr(self,'controller'):
            self.controller.shutdown()
        if hasattr(self,'plc'):
            self.plc.close()


@pytest.fixture
def h(tmp_path):
    harness = Harness.__new__(Harness)
    try:
        harness.__init__(tmp_path)
        yield harness
    finally:
        harness.close()


def test_two_boxes_same_barcode_prefetch_and_one_tool_adjustment(h):
    h.pick()
    # Preserve the old same-SKU prefetch, but it cannot bypass a fresh ARM.
    wait_for(lambda: len(h.vision) == 2)
    h.controller.handle_vision_line('1,11,20,30,0,0,0,100,80')
    h.scan()
    h.place()
    wait_for(lambda: len(h.robot)==2)
    assert h.controller.stations[1].cursor == 1
    h.plc.control('picked')
    h.controller.handle_robot_line('PICKED,1')
    h.scan()  # Same barcode value on a different physical box is valid.
    h.place()
    wait_for(lambda: h.controller.interlock.owner is None)
    assert h.controller.stations[1].cursor == 2
    h.controller.handle_robot_line('PLACED,1')
    assert h.controller.stations[1].cursor == 2
    commands = h.plc.control('status')['commands']
    assert len([x for x in commands if x['command_kind']==2]) == 1
    assert len([x for x in commands if x['command_kind']==3]) == 2


@pytest.mark.parametrize('code', ['', '00002', 'not-in-catalog'])
def test_failed_or_wrong_sku_never_permits_and_rescan_is_same_box(h, code):
    h.pick()
    cycle = h.controller.interlock.owner.cycle
    h.scan(code)
    wait_for(lambda: h.controller.interlock.owner.phase == 'scan_rejected')
    assert not h.plc.control('status')['values']['permit_consumed']
    assert h.controller.stations[1].cursor == 0
    with pytest.raises(ControllerError):
        h.controller.retry_alarm(1)
    with pytest.raises(ControllerError):
        h.controller.clear_all_state()
    h.controller.request_rescan(1)
    wait_for(lambda: h.controller.interlock.owner.phase == 'scan')
    assert h.controller.interlock.owner.cycle == cycle
    h.scan()
    h.place()
    wait_for(lambda: h.controller.stations[1].cursor == 1)


def test_old_cycle_scan_and_unpermitted_placement_do_not_advance(h):
    h.pick()
    c = h.controller.interlock.owner
    h.scan(cycle=c.cycle+1)
    time.sleep(0.15)
    assert not h.plc.control('status')['values']['permit_consumed']
    h.controller.handle_robot_line('PLACED,1')
    assert h.controller.stations[1].cursor == 0
    assert h.controller.interlock.owner.phase == 'recovery'
    assert h.controller._robot_action_in_progress_locked()


def test_station_only_picked_hint_cannot_prefetch_without_current_plc_proof(h):
    h.controller.handle_vision_line('1,10,20,30,0,0,0,100,80')
    wait_for(lambda: len(h.robot)==1)
    h.controller.handle_robot_line('PICKED,1')
    assert h.controller.interlock.owner.phase=='picked'
    assert len(h.vision)==1
    h.plc.control('picked')
    wait_for(lambda: h.controller.interlock.owner.phase=='scan')
    wait_for(lambda: len(h.vision)==2)
    h.scan()
    h.place()
    wait_for(lambda: h.controller.stations[1].cursor==1)


def test_resource_events_cannot_override_a_held_scan_cycle(h):
    h.pick()
    with pytest.raises(ControllerError):
        h.controller.mark_output_ready(1)
    with pytest.raises(ControllerError):
        h.controller.mark_source_cleared(1)
    with h.controller.lock:
        h.controller._sync_resources_locked(h.controller.stations[1])
    assert h.controller.stations[1].state == StationState.WAIT_SCAN
    h.controller.stations[2].plan = plan(h.directory,1,'B')
    with h.controller.lock:
        h.controller._sync_resources_locked(h.controller.stations[2])
    h.controller.mark_source_ready(2)
    h.controller.mark_output_ready(2)
    assert h.controller.interlock.owner.station == 1
    assert len(h.robot) == 1


def test_plc_reboot_requires_physical_clear_and_explicit_resume(h):
    h.pick()
    h.plc.control('reboot')
    wait_for(lambda: h.controller.interlock.owner.phase == 'recovery')
    with pytest.raises(ControllerError):
        h.controller.recover_as_cleared(1,confirmed=True)
    h.plc.control('manual_clear')
    wait_for(h.controller._ready_plc)
    h.controller.recover_as_cleared(1,confirmed=True)
    wait_for(lambda: h.controller.interlock.owner is None)
    assert h.controller.stations[1].state == StationState.RECOVERY_REQUIRED
    assert len(h.robot)==1
    h.controller.resume_after_restart(1)
    wait_for(lambda: len(h.vision)>=2)


def test_gripper_envelope_check_uses_vertical_containment():
    tool = ToolModel(model(),'simulation')
    targets = dict(target_length=100,target_width=80)
    metadata = dict(gripper=dict(length=300,width=200,horizontal_clearance=0,suction_cup_extension=20,model_height=20))
    tool.verify(dict(actual_length=100,actual_width=80),targets,metadata)
    metadata['gripper']['suction_cup_extension'] = 30
    with pytest.raises(ValueError,match='包络'):
        tool.verify(dict(actual_length=100,actual_width=80),targets,metadata)


def test_invalid_site_configuration_does_not_fall_back_to_legacy(tmp_path):
    from pallet_host.plc_factory import create_controller
    c = create_controller(dict(plc=dict(mode='site',host=None)), JsonStateStore(tmp_path/'state.json'),
                           SimulatedAGVAdapter(),base_directory=tmp_path)
    try:
        assert isinstance(c,PlcMasterController)
        assert c.plc_service is None
        assert not c.plc_view()['ready']
        assert c.plc_view()['error']
    finally:
        c.shutdown()
