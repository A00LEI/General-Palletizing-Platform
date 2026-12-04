"""Isolated real TCP algorithm + Host with deterministic device adapters."""
from collections import deque
import json
import threading
import time

from openpyxl import Workbook
import pytest

from palletizing_algorithm.fulfillment import MATERIAL_MASTER_HEADERS
from palletizing_algorithm.service import AlgorithmTCPServer, ServiceConfig, TaskManager
from pallet_host.agv import SimulatedAGVAdapter
from pallet_host.async_controller import AsyncMasterController
from pallet_host.network import ReconnectingLineClient
from pallet_host.persistence import JsonStateStore


def wait(predicate,timeout=30):
    end=time.monotonic()+timeout
    while time.monotonic()<end:
        if predicate():
            return
        time.sleep(.02)
    raise AssertionError('Strict multi-order E2E timed out')


@pytest.mark.parametrize('input_format',['json','excel'])
def test_complete_strict_order_two_stations_direct_fulfillment_and_movels(tmp_path,input_format):
    inputs,outputs=tmp_path/'input',tmp_path/'output'
    inputs.mkdir(); outputs.mkdir()
    cartons=[dict(order_id=sku,length=100,width=80,height=60,quantity=n)
             for sku,n in (('A',4),('B',2),('W',10))]
    book=Workbook(); sheet=book.active
    sheet.append(['纸箱规格','长','宽','高','数量'])
    for o in cartons:
        sheet.append([o[k] for k in ('order_id','length','width','height','quantity')])
    book.save(inputs/'order.xlsx'); book.close()
    book=Workbook(); sheet=book.active; sheet.append(MATERIAL_MASTER_HEADERS)
    for sku,n in (('A',100),('B',100),('W',10)):
        sheet.append([sku,n])
    book.save(tmp_path/'master.xlsx'); book.close()
    plan=dict(pallet=dict(length=200,width=160,max_height=100),
        gripper=dict(length=60,width=40,horizontal_clearance=0,suction_cup_extension=20,model_height=20),
        settings=dict(strict_construction_height=True,box_gap=0,worker_count=1,
            squeeze_risk_clearance=0,time_limit_seconds=None,max_search_nodes=None))
    config=ServiceConfig(port=0,state_directory='state',input_directory=str(inputs),
        output_directory=str(outputs),material_master_path=str(tmp_path/'master.xlsx'),default_plan=plan)
    manager=TaskManager(config,tmp_path)
    server=AlgorithmTCPServer(('127.0.0.1',0),manager)
    thread=threading.Thread(target=server.serve_forever,daemon=True); thread.start()
    agv=SimulatedAGVAdapter()
    controller=AsyncMasterController(dict(auto_start_on_blocked=False,station_blocked_retry_seconds=999,
        algorithm_poll_seconds=.05,timeouts=dict(vision_seconds=999,robot_seconds=999),
        order_exchange=dict(input_directory=str(inputs),output_directory=str(outputs))),
        JsonStateStore(tmp_path/'host.json'),agv)
    vision,robot=deque(),[]
    client=ReconnectingLineClient('algorithm','127.0.0.1',server.server_address[1],
        controller.handle_algorithm_line,lambda name,on,detail:controller.set_connection(name,on,detail),
        reconnect_seconds=.05,send_terminator='\n',receive_terminator='\n')
    def send_algorithm(line):
        payload=json.loads(line)
        if input_format=='json' and payload['type']=='submit_plan':
            payload.pop('order_path',None)
            payload['plan']=dict(plan,cartons=cartons)
        return client.send(json.dumps(payload))
    controller.set_senders(lambda line:not vision.append(line),lambda line:not robot.append(line),send_algorithm)
    controller.set_connection('vision',True); controller.set_connection('robot',True); client.start()
    try:
        wait(lambda:controller.snapshot()['connections']['algorithm'])
        controller.request_new_order()
        wait(lambda:all(s.plan is not None for s in controller.stations.values()))
        result=json.loads(next(outputs.glob('*.json')).read_text(encoding='utf8'))
        assert result['settings']['strict_construction_height'] is True
        assert len(result['pallets'])==2 and sum(p['box_count'] for p in result['pallets'])==6
        assert any(c.action=='REQUEST_FULL_PALLET' for c in agv.history)
        for station_id in (1,2):
            controller.mark_source_ready(station_id); controller.mark_output_ready(station_id)
        committed=0
        placed_heights={}
        deadline=time.monotonic()+30
        while committed<6 and time.monotonic()<deadline:
            snapshot=controller.snapshot()
            active=snapshot['active_station_id']
            if active and snapshot['stations'][str(active)]['state']=='WAIT_VISION':
                station=controller.stations[active]
                expected=station.plan.placements[station.cursor]
                count=len(robot)
                # Vision field 1 is success=1, NOT the station identifier.
                controller.handle_vision_line('1,10,20,30,0,0,0,100,80')
                assert len(robot)==count+1
                # The controller sink receives the payload before TCP framing.
                fields=robot[-1].split(',')
                assert len(fields)==24
                assert int(fields[0])==active
                spec=station.plan.specs[expected.spec_code]
                assert tuple(map(float,fields[1:4]))==(spec.length,spec.width,spec.height)
                assert float(fields[4])==0.0
                assert tuple(map(float,fields[5:11]))==(10,20,30,0,0,0)
                assert tuple(map(float,fields[11:17]))==expected.effective_transition_pose
                assert tuple(map(float,fields[17:23]))==expected.pose
                pallet_key=(active,station.plan.task_id,expected.pallet_no)
                previous_height=placed_heights.get(pallet_key,0.0)
                assert float(fields[23])==previous_height
                controller.handle_robot_line(f'PICKED,{active}')
                controller.handle_robot_line(f'PLACED,{active}')
                placed_heights[pallet_key]=max(previous_height,expected.pose[2])
                committed+=1
                controller.handle_robot_line('READY')
            else:
                for station_id,s in snapshot['stations'].items():
                    if s['state']=='CLEARING':
                        station=controller.stations[int(station_id)]
                        if station.source_clear_pending:
                            controller.mark_source_removed(int(station_id))
                        if station.output_clear_pending:
                            controller.mark_output_removed(int(station_id))
                time.sleep(.02)
        assert committed==6
        assert len(robot)==6
        assert all(len(message.split(','))==24 for message in robot)
    finally:
        client.stop(); controller.shutdown(); server.shutdown(); server.server_close()
        thread.join(timeout=3); manager.shutdown()
