from dataclasses import replace
import json

import pytest

from palletizing_algorithm import GripperSpec,Order,PalletSpec,Placement,PlanningSettings,plan_order,validate_result,result_to_contract,parse_plan_request
from palletizing_algorithm.approach import _moving_parts,transition_path_is_clear
from palletizing_viewer.result_adapter import packing_result_from_contract
from palletizing_viewer.visualization import build_scene_payload


def box(length=400,width=300,rotation=0):
    return Placement(1,1,'A',1,0,0,0,length,width,100,rotation,1,
        transition_pose_value=(length/2,width/2,220,0,0,rotation))


@pytest.mark.parametrize('length,width,rotation,expected',[
    (500,400,0,(500,400)),(300,200,0,(300,200)),(180,120,0,(200,150)),
    (250,120,0,(250,150)),(120,250,90,(150,250)),(120,180,90,(150,200))])
def test_variable_bounds_per_box_and_rotation(length,width,rotation,expected):
    tool=GripperSpec(200,150,0,20,40,'variable_minimum')
    item=box(length,width,rotation)
    assert tool.safety_size(length,width,rotation)==expected
    assert tool.tool_safety_envelope(item)[3:]==expected
    assert _moving_parts(item,tool)[1][1:3]==expected


def test_clearance_does_not_expand_larger_cartons_twice():
    tool=GripperSpec(200,150,10,20,40,'variable_minimum')
    assert tool.safety_size(500,400,0)==(500,400)
    assert tool.safety_size(205,160,0)==(220,170)
    assert tool.safety_size(100,80,90)==(170,220)
    assert tool.body_size(205,160,0)==(205,160)


def test_fixed_model_keeps_legacy_serialization_and_geometry():
    tool=GripperSpec(200,150,10,20,40)
    assert tool.geometry_mode=='fixed'
    assert tool.safety_size(500,400,90)==(170,220)
    assert tool.to_dict()==dict(length=200,width=150,horizontal_clearance=10,suction_cup_extension=20,model_height=40)
    assert tool.tool_safety_envelope(box(500,400))[3:]==(220,170)


def test_upper_body_swept_volume_uses_current_carton_extent():
    item=box()
    obstacle=Placement(1,1,'B',1,310,0,120,80,100,30,0,1)
    endpoint=(*item.placement_pose[:2],item.placement_pose[2]+1,*item.placement_pose[3:])
    fixed=GripperSpec(100,80,0,20,40)
    assert transition_path_is_clear(endpoint,item,[obstacle],fixed)
    assert not transition_path_is_clear(endpoint,item,[obstacle],replace(fixed,geometry_mode='variable_minimum'))


def test_small_carton_can_approach_wall_when_tool_retracts():
    from palletizing_algorithm.approach import find_transition_pose
    item=replace(box(100,80),height=60)
    wall=Placement(1,1,'WALL',1,110,0,0,120,100,220,0,1)
    large=GripperSpec(300,200,0,20,30)
    variable=GripperSpec(80,60,0,20,30,'variable_minimum')
    assert find_transition_pose(item,[wall],large) is None
    assert find_transition_pose(item,[wall],variable) is not None


@pytest.mark.parametrize('value',['auto','variable',None,True,1,[],{}])
def test_unknown_geometry_mode_is_rejected(value):
    with pytest.raises(ValueError):
        parse_plan_request(dict(pallet={},cartons=[dict(sku='A',length=100,width=80,height=60,quantity=1)],
                                gripper=dict(geometry_mode=value)))


def test_library_result_round_trip_replay_and_viewer_geometry():
    tool=GripperSpec(120,90,0,20,30,'variable_minimum')
    result=plan_order(PalletSpec(600,500,500),[Order('A',240,180,100,2),Order('B',100,70,70,1)],
        gripper=tool,settings=PlanningSettings(worker_count=1,box_gap=0))
    assert not validate_result(result)
    contract=result_to_contract(result)
    assert contract['settings']['gripper']['geometry_mode']=='variable_minimum'
    restored=packing_result_from_contract(json.loads(json.dumps(contract)))
    assert restored.gripper==tool and not validate_result(restored)
    scene=build_scene_payload(restored,0)
    for item,data in zip(restored.pallets[0].placements,scene['boxes']):
        nominal=tool.oriented_size(item.rotation_z_deg)
        assert data['gripperScaleX']*100==nominal[0]
        assert data['gripperScaleZ']*100==nominal[1]
    old=dict(contract)
    old['settings']=dict(contract['settings'],gripper={k:v for k,v in tool.to_dict().items() if k!='geometry_mode'})
    assert packing_result_from_contract(old).gripper.geometry_mode=='fixed'


def test_transition_cache_is_separate_for_fixed_and_variable_models():
    from palletizing_algorithm import approach as a
    item=box()
    fixed=GripperSpec(100,80,0,20,40)
    token=a.begin_transition_cache()
    try:
        a.find_transition_pose(item,[],fixed)
        a.find_transition_pose(item,[],replace(fixed,geometry_mode='variable_minimum'))
        assert a.transition_cache_summary()['misses']==2
    finally:
        a.end_transition_cache(token)


def test_variable_contract_matches_json_schemas_and_rejects_unknown_mode():
    from pathlib import Path
    jsonschema=pytest.importorskip('jsonschema')
    if not hasattr(jsonschema,'Draft202012Validator'):
        pytest.skip('Requires Draft 2020-12 validator')
    root=Path(__file__).resolve().parents[1]
    request=dict(pallet=dict(length_mm=600,width_mm=500,max_height_mm=500),
        cartons=[dict(sku='SCHEMA-A',length_mm=240,width_mm=180,height_mm=100,quantity=2)],
        gripper=dict(geometry_mode='variable_minimum',length_mm=120,width_mm=90,
            horizontal_clearance_mm=0,contact_height_mm=20,body_height_mm=30),
        settings=dict(worker_count=1,time_limit_seconds=None,max_search_nodes=None))
    request_schema=json.loads((root/'docs/schemas/plan-request.schema.json').read_text(encoding='utf8'))
    result_schema=json.loads((root/'docs/schemas/plan-result.schema.json').read_text(encoding='utf8'))
    for schema in (request_schema,result_schema):
        jsonschema.Draft202012Validator.check_schema(schema)
    jsonschema.Draft202012Validator(request_schema).validate(request)
    pallet,orders,settings,gripper=parse_plan_request(request)
    result=result_to_contract(plan_order(pallet,orders,settings=settings,gripper=gripper))
    jsonschema.Draft202012Validator(result_schema).validate(result)
    for payload,schema,tool in [(request,request_schema,request['gripper']),
                                (result,result_schema,result['settings']['gripper'])]:
        tool['geometry_mode']='unknown'
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.Draft202012Validator(schema).validate(payload)


def test_viewer_mode_save_restore_and_old_service_rejection(tmp_path,monkeypatch):
    from PySide6.QtWidgets import QApplication
    import palletizing_viewer.qt_app as ui
    from palletizing_viewer.settings import DEFAULT_UI_SETTINGS,save_ui_settings,load_ui_settings
    from palletizing_viewer.planning import PlanningEngine,PlanningConfig
    from palletizing_algorithm import PackingResult
    app=QApplication.instance() or QApplication([])
    path=tmp_path/'settings.json'
    monkeypatch.setattr(ui,'load_ui_settings',lambda:dict(DEFAULT_UI_SETTINGS,gripper_geometry_mode='variable_minimum'))
    monkeypatch.setattr(ui,'save_ui_settings',lambda value:save_ui_settings(value,path))
    window=ui.WorkbenchWindow()
    try:
        assert not hasattr(window,'gripper_geometry_mode')
        assert window._planning_config().gripper.geometry_mode=='variable_minimum'
        assert window.parameter_labels['gripper_length'].text()=='基准长 / mm'
        window._save_planning_settings()
        assert load_ui_settings(path)['gripper_geometry_mode']=='variable_minimum'
    finally:
        window.close()
    config=PlanningConfig(gripper=GripperSpec(100,80,0,20,40,'variable_minimum'))
    result=PackingResult(pallet=config.pallet,orders=[],pallets=[],gripper=replace(config.gripper,geometry_mode='fixed'))
    class OldService:
        def submit_plan(self,*a): return {'task':{'task_id':'old'}}
        def get_task(self,*a): return {'task':{'state':'succeeded'}}
        def get_result(self,*a): return {'result':result_to_contract(result)}
    engine=PlanningEngine()
    engine.client=OldService()
    with pytest.raises(RuntimeError,match='夹具模型'):
        engine.optimize([],config)


def test_ndjson_service_persists_model_and_does_not_reuse_other_mode(tmp_path):
    import threading
    import time
    from palletizing_algorithm.client import AlgorithmServiceClient
    from palletizing_algorithm.service import TaskManager,ServiceConfig,AlgorithmTCPServer,RequestConflictError
    config=ServiceConfig(port=0,state_directory='state',input_directory='in',output_directory='out',material_master_path=None,max_workers=1)
    manager=TaskManager(config,tmp_path)
    server=AlgorithmTCPServer(('127.0.0.1',0),manager)
    thread=threading.Thread(target=server.serve_forever,daemon=True)
    thread.start()
    request=dict(pallet=dict(length_mm=600,width_mm=500,max_height_mm=500),
        cartons=[dict(sku='API-A',length_mm=220,width_mm=160,height_mm=100,quantity=2)],
        gripper=dict(geometry_mode='variable_minimum',length_mm=120,width_mm=90,horizontal_clearance_mm=0,
            contact_height_mm=20,body_height_mm=30),settings=dict(worker_count=1,time_limit_seconds=None,max_search_nodes=None))
    client=AlgorithmServiceClient('127.0.0.1',server.server_address[1])
    try:
        assert 'gripper_variable_minimum_v1' in client.ping()['service']['capabilities']
        response=client.submit_plan('variable-1',request)
        task_id=response['task']['task_id']
        end=time.monotonic()+20
        while time.monotonic()<end and manager.task(task_id).state in {'queued','running'}:
            time.sleep(.02)
        assert manager.task(task_id).state=='succeeded'
        contract=client.get_result(task_id)['result']
        assert contract['settings']['gripper']['geometry_mode']=='variable_minimum'
        assert not validate_result(packing_result_from_contract(contract))
        changed=dict(request,gripper=dict(request['gripper'],geometry_mode='fixed'))
        with pytest.raises(RequestConflictError):
            manager.submit(dict(protocol_version=3,type='submit_plan',request_id='variable-1',plan=changed))
    finally:
        server.shutdown()
        server.server_close()
        thread.join(2)
        manager.shutdown()
    restored=TaskManager(config,tmp_path)
    try:
        assert restored.result(task_id)['settings']['gripper']['geometry_mode']=='variable_minimum'
    finally:
        restored.shutdown()
