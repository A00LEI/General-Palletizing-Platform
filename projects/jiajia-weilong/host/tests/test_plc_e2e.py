import json
from pathlib import Path
import time

import pytest

from pallet_host.plc_demo import SimulationRig
from pallet_host.excel_io import load_order_plan_json
from .plc_fixture import wait_for


@pytest.mark.parametrize('fault', ['', 'wrong', 'failed'])
def test_real_tcp_planning_vision_robot_plc_chain(tmp_path, fault):
    rig = SimulationRig(tmp_path/'run',Path(__file__).resolve().parents[2])
    c = rig.controller
    rig.next_scan = fault
    try:
        rig.connect_headless()
        wait_for(lambda: all(c.connections.get(x) for x in ['algorithm','vision','robot']) and c._ready_plc())
        c.request_new_order()
        rejected = False
        deadline = time.monotonic()+35
        while time.monotonic()<deadline:
            rig.prepare_resources()
            if c.interlock.owner and c.interlock.owner.phase=='scan_rejected':
                rejected = True
                assert not rig.completed
                assert not rig.plc.control('status')['values']['permit_consumed']
                c.request_rescan(c.interlock.owner.station)
            if len(rig.completed)==3 and c.interlock.owner is None:
                break
            time.sleep(0.02)
        assert len(rig.completed)==3, (c.snapshot(),rig.errors)
        assert rejected is bool(fault)
        assert not rig.errors
        assert len(rig.robot_tasks)==3
        assert all(len(task)==24 for task in rig.robot_tasks)
        assert [x['sku'] for x in rig.completed].count('DEMO-A')==2
        commands = rig.plc.control('status')['commands']
        assert len([x for x in commands if x['command_kind']==3])==3
        assert len([x for x in commands if x['command_kind']==2])==2  # Shared gripper changes on SKU change.
        result = json.loads(next((rig.directory/'results').glob('*.json')).read_text(encoding='utf8'))
        assert result['settings']['strict_construction_height'] is True
        assert result['settings'].get('max_search_nodes') is None
        assert result['settings'].get('time_limit_seconds') is None
        result_path = next((rig.directory/'results').glob('*.json'))
        loaded = load_order_plan_json(str(result_path),'metadata-check')
        assert 'gripper' in loaded.execution_metadata
        assert all(p.execution_metadata==loaded.execution_metadata for p in c._split_pallet_plans(loaded))
    finally:
        rig.close()


def test_two_stations_share_one_tool_across_multiple_pallets(tmp_path):
    rig = SimulationRig(tmp_path/'dual',Path(__file__).resolve().parents[2],
        rows=[('DEMO-A',100,80,60,4)],pallet=dict(length_mm=150,width_mm=100,max_height_mm=100))
    c = rig.controller
    try:
        rig.connect_headless()
        wait_for(lambda: all(c.connections.get(x) for x in ['algorithm','vision','robot']) and c._ready_plc())
        c.request_new_order()
        end = time.monotonic()+40
        while time.monotonic()<end:
            rig.prepare_resources()
            if len(rig.completed)==4 and c.interlock.owner is None:
                break
            time.sleep(0.02)
        assert len(rig.completed)==4, (c.snapshot(),rig.errors)
        assert {x['station'] for x in rig.completed}=={1,2}
        assert len({x['cycle'] for x in rig.completed})==4
        assert not rig.errors
        commands = rig.plc.control('status')['commands']
        assert len([x for x in commands if x['command_kind']==2])==1
        assert len([x for x in commands if x['command_kind']==3])==4
    finally:
        rig.close()
