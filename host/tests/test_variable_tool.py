from copy import deepcopy
import json
from pathlib import Path
import time

import pytest
from PySide6.QtWidgets import QApplication

from pallet_host.models import BoxSpec
from pallet_host.plc_interlock import ToolModel
from pallet_host.workbench_ui import RecipeDialog
from pallet_host.workbench_settings import validate_recipe,verify_effective_result
from .test_manual_workbench import recipe,ROOT
from .plc_fixture import wait_for


def model(axis='LW'):
    data=recipe()['tool']
    data.update(axis_order=axis,min_l=200,min_w=150,tolerance_mm=2)
    return ToolModel(data,'offline')


def planned(mode='variable_minimum',length=200,width=150):
    return dict(gripper=dict(geometry_mode=mode,length_mm=length,width_mm=width,
        horizontal_clearance_mm=0,contact_height_mm=20,body_height_mm=20))


def test_large_actual_expansion_fits_its_box_without_whole_order_maximum():
    m=model()
    targets=m.targets(BoxSpec('A',400,300,100,1),planned()['gripper'])
    m.verify(dict(actual_length=400,actual_width=300),targets,planned())
    with pytest.raises(ValueError,match='超出原规划包络'):
        m.verify(dict(actual_length=400,actual_width=300),targets,planned('fixed'))
    with pytest.raises(ValueError,match='超出原规划包络'):
        m.verify(dict(actual_length=401,actual_width=300),targets,planned())


def test_small_box_target_clamps_only_variable_model_to_mechanical_minimum():
    m=model()
    spec=BoxSpec('SMALL',100,80,60,1)
    targets=m.targets(spec,planned()['gripper'])
    assert (targets['target_length'],targets['target_width'])==(200,150)
    m.verify(dict(actual_length=200,actual_width=150),targets,planned())
    with pytest.raises(ValueError,match='行程'):
        m.targets(spec)


def test_axis_mapping_and_minimum_footprint_are_in_carton_axes():
    m=model('WL')
    spec=BoxSpec('A',400,300,100,1)
    metadata=planned(length=150,width=200)
    targets=m.targets(spec,metadata['gripper'])
    assert (targets['target_length'],targets['target_width'])==(300,400)
    assert m.minimum_footprint()==(150,200)
    m.verify(dict(actual_length=300,actual_width=400),targets,metadata)


def test_minimum_model_cannot_hide_fixed_protrusions_or_wrong_height():
    m=model()
    m.data['margin_l']=10
    targets=m.targets(BoxSpec('A',500,400,100,1),planned()['gripper'])
    with pytest.raises(ValueError,match='最小机械外廓'):
        m.verify(dict(actual_length=500,actual_width=400),targets,planned())
    m.data['margin_l']=0
    m.data['body_height']=30
    with pytest.raises(ValueError,match='超出原规划包络'):
        m.verify(dict(actual_length=500,actual_width=400),targets,planned())


def test_host_dialog_keeps_legacy_mode_and_can_fill_minimum_model():
    app=QApplication.instance() or QApplication([])
    value=recipe()
    dialog=RecipeDialog(value)
    assert dialog.value()['gripper']['geometry_mode']=='fixed'
    dialog.fields['gripper','geometry_mode'].setCurrentIndex(1)
    dialog.fields['tool','min_l'].setValue(150)
    dialog.fields['tool','min_w'].setValue(100)
    dialog.fields['tool','offset_l'].setValue(-20)
    dialog.fields['tool','offset_w'].setValue(-20)
    dialog.use_minimum_footprint()
    updated=dialog.value()
    assert updated['gripper']['length_mm']==150 and updated['gripper']['width_mm']==100
    assert '最小机械外廓' in dialog.field_labels['gripper','length_mm'].text()
    validate_recipe(updated,require_order=True,require_codes=True)


def test_host_rejects_old_service_that_drops_requested_variable_model():
    from pallet_host.workbench_settings import plan_payload
    request=plan_payload(recipe())
    request['gripper']['geometry_mode']='variable_minimum'
    payload=dict(pallet=dict(length=1300,width=1100,max_height=1500),settings=dict(request['settings']))
    payload['settings']['support_ratio_threshold']=payload['settings'].pop('support_ratio')
    payload['settings']['gripper']=dict(length=500,width=400,horizontal_clearance=10,suction_cup_extension=20,model_height=20)
    with pytest.raises(ValueError,match='gripper.geometry_mode'):
        verify_effective_result(payload,request)
    payload['settings']['gripper']['geometry_mode']='variable_minimum'
    verify_effective_result(payload,request)


def test_plc_e2e_variable_expansion_and_small_carton_minimum(tmp_path):
    from pallet_host.plc_demo import SimulationRig
    rig=SimulationRig(tmp_path/'variable',ROOT,rows=[('DEMO-A',300,200,100,2),('DEMO-B',100,80,70,1)])
    try:
        rig.manager.config.default_plan['gripper']=dict(geometry_mode='variable_minimum',length_mm=150,width_mm=100,
            horizontal_clearance_mm=0,contact_height_mm=20,body_height_mm=20)
        data=dict(rig.controller.tool.data,min_l=150,min_w=100,offset_l=-10,offset_w=-10)
        rig.controller.tool=ToolModel(data,'simulation')
        rig.connect_headless()
        c=rig.controller
        wait_for(lambda:c._ready_plc() and all(c.connections.get(x) for x in ['algorithm','robot','vision']))
        task=c.request_new_order()
        end=time.monotonic()+30
        while time.monotonic()<end:
            rig.prepare_resources()
            if len(rig.completed)==3 and c._job(task).status=='DONE':
                break
            time.sleep(.02)
        assert len(rig.completed)==3,c.snapshot()
        result=json.loads(Path(c._job(task).result_path).read_text(encoding='utf8'))
        assert result['settings']['gripper']['geometry_mode']=='variable_minimum'
        commands=rig.plc.control('status')['commands']
        assert {(x['target_length'],x['target_width']) for x in commands if x['command_kind']==2}=={(290,190),(150,100)}
        assert not rig.errors
    finally:
        rig.close()
