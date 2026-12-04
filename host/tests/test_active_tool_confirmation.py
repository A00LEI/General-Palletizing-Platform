from copy import deepcopy

import pytest
from PySide6.QtWidgets import QApplication

from pallet_host.workbench_settings import confirm_active_tool
from pallet_host.workbench_ui import HostWorkbenchWindow
from .test_manual_workbench import recipe,controller,ROOT


def unconfirmed():
    value=recipe()
    value['tool']['commissioned']=False
    return value


def test_only_explicit_unchanged_hardware_confirmation_updates_frozen_recipe():
    active=unconfirmed()
    draft=deepcopy(active)
    draft['tool']['commissioned']=True
    draft['settings']['box_gap']=999
    before=deepcopy(active)
    result=confirm_active_tool(active,draft)
    assert result['tool']['commissioned'] is True
    result['tool']['commissioned']=False
    assert result==before and active==before
    assert draft['settings']['box_gap']==999  # Future settings are not applied.


def test_confirmation_requires_operator_and_no_physical_cycle():
    active=unconfirmed()
    with pytest.raises(ValueError,match='尚未确认'):
        confirm_active_tool(active,active)
    draft=deepcopy(active)
    draft['tool']['commissioned']=True
    with pytest.raises(ValueError,match='物理周期'):
        confirm_active_tool(active,draft,cycle_active=True)
    assert active['tool']['commissioned'] is False


@pytest.mark.parametrize('key,value',[
    ('axis_order','WL'),('offset_l',3),('offset_w',4),('margin_l',5),('margin_w',6),
    ('clearance',2),('contact_height',30),('body_height',40),('tolerance_mm',4),
    ('min_l',100),('min_w',100),('max_l',1000),('max_w',1000)])
def test_changed_hardware_cannot_be_applied_to_active_order(key,value):
    active=unconfirmed()
    draft=deepcopy(active)
    draft['tool'].update(commissioned=True,**{key:value})
    with pytest.raises(ValueError,match='冻结值不同'):
        confirm_active_tool(active,draft)


def test_already_confirmed_recipe_keeps_its_old_hardware_despite_future_draft():
    active=recipe()
    draft=deepcopy(active)
    draft['tool']['body_height']=900
    assert confirm_active_tool(active,draft)==active


@pytest.mark.parametrize('changed_hardware',[False,True])
def test_ui_enabling_readonly_plc_can_confirm_but_cannot_replace_active_tool(tmp_path,changed_hardware):
    app=QApplication.instance() or QApplication([])
    c=controller(tmp_path)
    w=HostWorkbenchWindow(c,{},root=ROOT,workdir=tmp_path,auto_prepare=False)
    queued=[]
    try:
        active=unconfirmed()
        w.recipe=deepcopy(active)
        w.recipe['tool']['commissioned']=True
        if changed_hardware:
            w.recipe['tool']['body_height']+=1
        w._fill_rows()
        w._active_recipe=deepcopy(active)
        w._active_connections=deepcopy(w.connections_value())
        c.active_context=dict(recipe=deepcopy(active),connections=deepcopy(w._active_connections))
        c.algorithm_operation={'kind':'waiting_test'}
        w.connection_fields['plc']['write_enabled'].setChecked(True)
        w.job=lambda function,done:queued.append(function)  # Never starts actual I/O.
        if changed_hardware:
            with pytest.raises(ValueError,match='冻结值不同'):
                w.connect_endpoint('plc')
            assert not queued and c.tool is None
            assert c.active_context['recipe']['tool']['commissioned'] is False
        else:
            w.connect_endpoint('plc')
            assert len(queued)==1 and c.plc_service is None
            assert c.tool.data['commissioned'] is True
            assert w._active_recipe['tool']['commissioned'] is True
            confirmed=deepcopy(c.active_context['recipe'])
            confirmed['tool']['commissioned']=False
            assert confirmed==active
    finally:
        c.algorithm_operation=None
        w.close()
