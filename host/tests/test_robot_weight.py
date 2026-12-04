"""Weight is frozen per order/SKU and only affects the 24-field robot adapter."""
from copy import deepcopy
import json
from pathlib import Path

from openpyxl import Workbook
import pytest

from pallet_host.async_controller import AsyncMasterController
from pallet_host.controller import MasterController
from pallet_host.excel_io import read_order_specs, load_order_plan_json, PlanValidationError
from pallet_host.manual_logistics import ManualLogisticsAdapter
from pallet_host.models import BoxSpec, DetectionResult, OrderPlan, Placement, StationState
from pallet_host.persistence import JsonStateStore
from pallet_host.workbench_settings import defaults, freeze_request, import_rows, plan_payload, validate_recipe


def book(path, header='重量(kg)', weight=12.75):
    workbook = Workbook()
    workbook.active.append(['纸箱规格','长','宽','高','数量'] + ([] if header is None else [header]))
    workbook.active.append(['A',100,80,60,2] + ([] if header is None else [weight]))
    workbook.save(path); workbook.close()
    return path


@pytest.mark.parametrize('header', ['重量(kg)', '重量（kg）', '单箱重量(kg)', 'weight_kg', '重量'])
def test_excel_weight_column(header, tmp_path):
    specs = read_order_specs(book(tmp_path/'order.xlsx', header))
    assert specs['A'].weight_kg == 12.75
    assert import_rows(tmp_path/'order.xlsx')[0]['weight_kg'] == 12.75


@pytest.mark.parametrize('header, weight', [(None,None),('重量(kg)',None),('重量(kg)',''),('重量(kg)',0)])
def test_old_order_or_empty_weight_means_unknown(header, weight, tmp_path):
    assert read_order_specs(book(tmp_path/'old.xlsx', header, weight))['A'].weight_kg == 0
    assert BoxSpec.from_dict(dict(code='A',length=100,width=80,height=60,quantity=2)).weight_kg == 0


@pytest.mark.parametrize('weight', [-1, 'NaN', 'Inf', True, 'twelve'])
def test_bad_weight_is_not_silently_unknown(weight, tmp_path):
    with pytest.raises(PlanValidationError, match='重量'):
        read_order_specs(book(tmp_path/'bad.xlsx', weight=weight))


@pytest.mark.parametrize('header', ['重量(g)', '重量(斤)'])
def test_wrong_unit_is_not_silently_kg(header, tmp_path):
    with pytest.raises(PlanValidationError, match='kg'):
        read_order_specs(book(tmp_path/'bad_unit.xlsx', header))


@pytest.mark.parametrize('value', [-1,float('nan'),float('inf'),True,'12.75',None])
def test_snapshot_and_recipe_validate_weight(value):
    with pytest.raises(ValueError, match='重量'):
        BoxSpec('A',100,80,60,1,weight_kg=value)
    recipe = defaults()
    recipe['rows']=[dict(sku='A',length_mm=100,width_mm=80,height_mm=60,quantity=2,weight_kg=value)]
    with pytest.raises(ValueError, match='重量'):
        validate_recipe(recipe)


def test_weight_is_excluded_from_geometry_and_preserved_through_pallet_queue(tmp_path):
    recipe = defaults()
    recipe['rows']=[dict(sku='A',length_mm=100,width_mm=80,height_mm=60,quantity=2,weight_kg=12.75)]
    unweighted = deepcopy(recipe); unweighted['rows'][0].pop('weight_kg')
    assert plan_payload(recipe) == plan_payload(unweighted)
    frozen = freeze_request(recipe, tmp_path/'requests', use_barcode_catalog=False)
    assert read_order_specs(frozen['order_path'])['A'].weight_kg == 12.75
    assert json.loads((Path(frozen['directory'])/'recipe.json').read_text(encoding='utf8'))['rows'][0]['weight_kg'] == 12.75
    from .test_v3_contract import _multi_result
    result = tmp_path/'result.json'; _multi_result(result, same_sku=True)
    plan = load_order_plan_json(str(result), 'WEIGHT', frozen['order_path'])
    before = result.read_bytes()
    c = AsyncMasterController(dict(auto_start_on_blocked=False),JsonStateStore(tmp_path/'state.json'),ManualLogisticsAdapter())
    try:
        split = c._split_pallet_plans(plan)
        assert len(split)==2 and all(p.specs['A'].weight_kg == 12.75 for p in split)
        assert all(OrderPlan.from_dict(p.to_dict()).specs['A'].weight_kg == 12.75 for p in split)
        recipe['rows'][0]['weight_kg']=1
        assert all(p.specs['A'].weight_kg == 12.75 for p in split)
        assert result.read_bytes()==before
    finally:
        c.shutdown()


@pytest.mark.parametrize('station_id', [1,2])
@pytest.mark.parametrize('weight', [0,12.75,0.0000001])
def test_robot_weight_position_and_pose_values(station_id, weight, tmp_path):
    c = MasterController(dict(auto_start_on_blocked=False,timeouts=dict(robot_seconds=999)),
                         JsonStateStore(tmp_path/'state.json'),ManualLogisticsAdapter())
    sent=[];c.set_senders(lambda _:True,lambda line:sent.append(line) or True,lambda _:True)
    c.connections['robot']=True
    placement = Placement(1,1,'A',(50,40,60,0,0,90),'ONE',(50,-20,132,0,0,90))
    station=c.stations[station_id]
    station.plan=OrderPlan.from_dict(OrderPlan('TASK','','','','',{'A':BoxSpec('A',100,80,60,1,weight)},
                                             [placement],['A'],1).to_dict())
    detection=DetectionResult.from_dict(dict(target_index=0,pick_pose=[1,2,3,180,0,0],measured_length=100,measured_width=80))
    try:
        c._send_box_task_locked(station,detection)
        fields=sent[0].split(',')
        assert len(fields)==24 and int(fields[0])==station_id
        assert list(map(float,fields[1:5]))==[100,80,60,weight]
        assert list(map(float,fields[5:11]))==[1,2,3,180,0,0]
        assert tuple(map(float,fields[11:17]))==placement.effective_transition_pose
        assert tuple(map(float,fields[17:23]))==placement.pose
        assert float(fields[23]) == 0
        assert 'e' not in fields[4].lower()
        assert station.state==StationState.WAIT_PICKED
    finally:
        c.shutdown()


def test_gui_weight_and_barcode_columns_save_independently(tmp_path):
    from PySide6.QtWidgets import QApplication
    from pallet_host.light_workbench_controller import LightWorkbenchController
    from pallet_host.light_workbench_ui import LightHostWorkbenchWindow
    from .test_manual_workbench import wait_gui
    app=QApplication.instance() or QApplication([])
    c=LightWorkbenchController(dict(auto_start_on_blocked=False),JsonStateStore(tmp_path/'state.json'),ManualLogisticsAdapter())
    w=LightHostWorkbenchWindow(c,{},root=tmp_path,workdir=tmp_path,auto_prepare=False)
    try:
        w.recipe['rows']=import_rows(book(tmp_path/'order.xlsx'));w.recipe['materials']={'A':['0123456789ABCDEF']}
        w._fill_rows()
        assert w.order_table.columnCount()==7
        assert w.order_table.item(0,5).text()=='12.75'
        assert w.order_table.item(0,6).text()=='0123456789ABCDEF'
        w.order_table.item(0,5).setText('9.5');w.save_recipe();wait_gui(lambda:not w._busy)
        saved=JsonStateStore(tmp_path/'recipe.json').load()
        assert saved['rows'][0]['weight_kg']==9.5
        assert saved['materials']['A']==['0123456789ABCDEF']
        w.order_table.item(0,5).setText('')
        assert w.current_recipe()['rows'][0].get('weight_kg',0)==0
        assert c.snapshot()['stations']['1']['plan'] is None
    finally:
        w.close();app.processEvents()
