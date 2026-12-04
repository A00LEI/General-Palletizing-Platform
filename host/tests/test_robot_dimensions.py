"""Robot dimensions are SKU nominal dimensions, independent of pose and vision."""
from pathlib import Path

import pytest

from pallet_host.agv import SimulatedAGVAdapter
from pallet_host.controller import MasterController
from pallet_host.models import BoxSpec, OrderPlan, Placement, StationState
from pallet_host.persistence import JsonStateStore


@pytest.mark.parametrize('station_id', [1, 2])
@pytest.mark.parametrize('rotation', [0, 90])
@pytest.mark.parametrize('measurement', [(303, 199), (199, 303)])
def test_dimensions_are_nominal_after_vision_and_plan_roundtrip(
        tmp_path: Path, station_id, rotation, measurement):
    controller = MasterController(
        dict(auto_start_on_blocked=False, dimension_tolerance=dict(absolute_mm=10, relative=.02),
             timeouts=dict(robot_seconds=999, vision_seconds=999)),
        JsonStateStore(tmp_path / 'state.json'), SimulatedAGVAdapter())
    robot = []
    vision = []
    controller.set_senders(lambda line: not vision.append(line),
                           lambda line: not robot.append(line), lambda _: True)
    controller.set_connection('vision', True)
    controller.set_connection('robot', True)
    nominal = (300.25, 200.5, 150.75)
    placement = Placement(1, 1, 'CURRENT', (600, 400, 350, 0, 0, rotation), 'current-box',
                          (720, 300, 530, 0, 0, rotation))
    plan = OrderPlan('request', '', '', '', '',
                     {'CURRENT': BoxSpec('CURRENT', *nominal, 1),
                      'OTHER': BoxSpec('OTHER', 500, 125, 80, 1)},
                     [placement], ['CURRENT'], 1)
    station = controller.stations[station_id]
    station.plan = OrderPlan.from_dict(plan.to_dict())
    station.state = StationState.WAIT_RESOURCES
    try:
        with controller.lock:
            controller._sync_resources_locked(station)
        controller.mark_source_ready(station_id)
        controller.mark_output_ready(station_id)
        assert vision == [f'd,{station_id}']
        controller.handle_vision_line(f'1,10,20,30,180,0,25,{measurement[0]},{measurement[1]}')
        assert len(robot) == 1
        fields = robot[0].split(',')
        assert len(fields) == 24 and fields[0] == str(station_id)
        assert tuple(map(float, fields[1:4])) == nominal
        assert tuple(map(float, fields[5:11])) == (10, 20, 30, 180, 0, 25)
        assert tuple(map(float, fields[11:17])) == placement.effective_transition_pose
        assert tuple(map(float, fields[17:23])) == placement.pose
        assert fields[1:4] == ['300.25', '200.5', '150.75']
        assert float(fields[23]) == 0
        assert station.state == StationState.WAIT_PICKED
        assert station.cursor == 0 and station.inflight_index is None
        controller.handle_robot_line(f'PICKED,{station_id}')
        assert station.state == StationState.WAIT_PLACED and station.cursor == 0
        assert len(robot) == 1
        controller.handle_robot_line(f'PLACED,{station_id}')
        assert station.cursor == 1
        controller.handle_robot_line(f'PLACED,{station_id}')
        assert station.cursor == 1
    finally:
        controller.shutdown()
