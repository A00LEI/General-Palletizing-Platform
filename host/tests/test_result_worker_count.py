from copy import deepcopy
import json
from pathlib import Path
import threading

import pytest

from pallet_host.workbench_settings import plan_payload,freeze_request,validate_recipe,verify_effective_result
from pallet_host.workbench_network import ManualEndpoint
from .test_manual_workbench import recipe,controller
from .plc_fixture import wait_for


def matching_pair(workers=2):
    value=recipe()
    value['settings']['worker_count']=workers
    request=plan_payload(value)
    result=dict(pallet=dict(length=1300,width=1100,max_height=1500),settings=deepcopy(request['settings']))
    result['settings']['support_ratio_threshold']=result['settings'].pop('support_ratio')
    result['settings']['gripper']=dict(length=500,width=400,horizontal_clearance=10,suction_cup_extension=20,model_height=20)
    return request,result


@pytest.mark.parametrize('requested,actual',[(1,1),(2,1),(2,2),(4,1),(4,2),(4,4)])
def test_effective_workers_may_be_below_requested_ceiling(requested,actual):
    request,result=matching_pair(requested)
    result['settings']['worker_count']=actual
    verify_effective_result(result,request)


@pytest.mark.parametrize('actual',[None,0,-1,3,5,True,False,'1',1.,float('nan')])
def test_invalid_missing_or_above_ceiling_workers_are_rejected(actual):
    request,result=matching_pair(2)
    if actual is None:
        result['settings'].pop('worker_count')
    else:
        result['settings']['worker_count']=actual
    with pytest.raises(ValueError,match='worker_count'):
        verify_effective_result(result,request)


@pytest.mark.parametrize('area,key,value,label',[
    ('settings','support_ratio_threshold',.8,'support_ratio'),
    ('settings','support_ratio_threshold',float('nan'),'support_ratio'),
    ('settings','box_gap',999,'box_gap'),
    ('settings','beam_width',1,'beam_width'),
    ('settings','transition_height_factor',8,'transition_height_factor'),
    ('settings','transition_horizontal_factor',8,'transition_horizontal_factor'),
    ('settings','strict_construction_height',False,'strict_construction_height'),
    ('settings','max_search_nodes',100,'max_search_nodes'),
    ('settings','time_limit_seconds',5,'time_limit_seconds'),
    ('gripper','length',1,'gripper.length_mm'),
    ('gripper','model_height',1,'gripper.body_height_mm'),
    ('gripper','geometry_mode','variable_minimum','gripper.geometry_mode'),
    ('pallet','length',1,'pallet.length_mm')])
def test_reduced_workers_do_not_bypass_other_parameter_checks(area,key,value,label):
    request,result=matching_pair(4)
    result['settings']['worker_count']=1
    target=result['settings']['gripper'] if area=='gripper' else result[area]
    target[key]=value
    with pytest.raises(ValueError,match=label):
        verify_effective_result(result,request)


def test_large_order_pool_start_failure_can_return_one_worker(tmp_path,monkeypatch):
    from palletizing_algorithm import parse_plan_request,plan_order,result_to_contract,validate_result
    from palletizing_algorithm import packing
    request,_=matching_pair(2)
    request['cartons']=[dict(sku='POOL-FALLBACK',length_mm=80,width_mm=60,height_mm=40,quantity=30)]
    request['gripper'].update(length_mm=80,width_mm=60,horizontal_clearance_mm=0)
    attempts=[]
    def unavailable(*args,**kwargs):
        attempts.append(kwargs['max_workers'])
        raise OSError('Isolated test: worker pool unavailable')
    monkeypatch.setattr(packing,'ProcessPoolExecutor',unavailable)
    pallet,orders,settings,gripper=parse_plan_request(request)
    result=plan_order(pallet,orders,settings=settings,gripper=gripper)
    assert attempts==[2] and result.worker_count==1
    assert not validate_result(result)
    verify_effective_result(result_to_contract(result),request)


@pytest.mark.parametrize('diagnostics,quantity',[(False,None),(True,30)])
def test_real_service_result_with_multiple_requested_workers_is_admitted(tmp_path,diagnostics,quantity):
    from palletizing_algorithm.service import TaskManager,ServiceConfig,AlgorithmTCPServer
    from palletizing_algorithm import validate_result
    from palletizing_viewer.result_adapter import packing_result_from_contract
    config=ServiceConfig(port=0,state_directory='state',input_directory='in',output_directory='out',
        material_master_path=None,max_workers=1)
    manager=TaskManager(config,tmp_path/'service')
    server=AlgorithmTCPServer(('127.0.0.1',0),manager)
    thread=threading.Thread(target=server.serve_forever,daemon=True)
    thread.start()
    c=controller(tmp_path)
    traces=[]
    endpoint=ManualEndpoint('algorithm',c.handle_algorithm_line,c.set_connection,lambda *event:traces.append(event))
    equipment_calls=[]
    c.set_senders(lambda line:equipment_calls.append(('vision',line)) or False,
        lambda line:equipment_calls.append(('robot',line)) or False,endpoint.send)
    try:
        endpoint.connect(dict(host='127.0.0.1',port=server.server_address[1],send_terminator='\n',
            receive_terminator='\n',reconnect=False))
        wait_for(lambda:c.connections.get('algorithm'))
        value=recipe()
        value['settings'].update(worker_count=4,collect_diagnostics=diagnostics)
        if quantity is not None:
            value['rows']=value['rows'][:1]
            value['rows'][0]['quantity']=quantity
        frozen=freeze_request(value,tmp_path/'requests')
        catalog,tool=validate_recipe(value,require_order=True,require_codes=True)
        c.set_recipe_request(frozen,catalog,tool)
        task=c.request_new_order()
        wait_for(lambda:c._job(task).status in {'RUNNING','FAILED'},timeout=30)
        job=c._job(task)
        assert job.status=='RUNNING',job.error
        result=json.loads(Path(job.result_path).read_text(encoding='utf8'))
        assert result['settings']['worker_count']==1
        assert frozen['plan']['settings']['worker_count']==4
        assert not validate_result(packing_result_from_contract(result))
        assert not equipment_calls  # Result admission alone cannot command devices.
        assert any(station.plan for station in c.stations.values())
    finally:
        endpoint.stop()
        c.shutdown()
        server.shutdown()
        server.server_close()
        thread.join(2)
        manager.shutdown()
