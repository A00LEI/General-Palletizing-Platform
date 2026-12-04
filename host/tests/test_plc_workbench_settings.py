from copy import deepcopy
import json
from pathlib import Path

from openpyxl import Workbook
import pytest

from pallet_host.plc_test_settings import (TestSettingsStore,default_settings,import_excel,restore_order,
    validate_settings,fit_planning_gripper,fill_test_barcodes,prepare_test)

ROOT = Path(__file__).resolve().parents[2]


def workbook(path,rows=None):
    book = Workbook()
    book.active.append(['纸箱规格','长','宽','高','数量'])
    for row in rows or [('自定义甲',160,100,60,2),('自定义乙',120,90,80,1)]:
        book.active.append(row)
    book.save(path)
    book.close()
    return path


def imported(tmp_path):
    return import_excel(workbook(tmp_path/'我的订单.xlsx'),tmp_path/'library')


def test_imported_workbook_is_a_validated_immutable_copy(tmp_path):
    order = imported(tmp_path)
    original = Path(order.source).read_bytes()
    assert Path(order.snapshot).read_bytes()==original
    assert sum(o.quantity for o in order.orders)==3
    Path(order.source).write_bytes(b'changed source workbook')
    assert restore_order(order.record()).orders==order.orders
    assert Path(order.snapshot).read_bytes()==original


def test_settings_round_trip_preserves_parameters_and_barcode_zeros(tmp_path):
    order = imported(tmp_path)
    value = default_settings(ROOT)
    value = fill_test_barcodes(value,order.orders)
    value['materials']['自定义甲'] = ['000001','000001-ALT']
    value['pallet'].update(length_mm=1200,width_mm=1000,max_height_mm=1600)
    value['automatic_scan'] = False
    value['last_order'] = order.record()
    store = TestSettingsStore(tmp_path/'settings.json',ROOT)
    store.save(value)
    assert store.load()==value
    assert restore_order(store.load()['last_order']).orders==order.orders


@pytest.mark.parametrize('problem',['missing','modified'])
def test_missing_or_modified_saved_order_requires_reimport(tmp_path,problem):
    order = imported(tmp_path)
    if problem=='missing':
        Path(order.snapshot).unlink()
    else:
        Path(order.snapshot).write_bytes(b'not original')
    with pytest.raises(ValueError,match='重新导入'):
        restore_order(order.record())


def test_fitting_gripper_uses_tool_axes_margins_and_vertical_interval(tmp_path):
    order = imported(tmp_path)
    value = default_settings(ROOT)
    value['tool'].update(axis_order='WL',offset_l=10,offset_w=20,margin_l=6,margin_w=8,
                         clearance=2,contact_height=25,body_height=30)
    value['gripper']['horizontal_clearance_mm'] = 3
    fitted = fit_planning_gripper(value,order.orders)
    assert fitted['gripper']['length_mm']==184
    assert fitted['gripper']['width_mm']==116
    assert fitted['gripper']['contact_height_mm']==25
    assert fitted['gripper']['body_height_mm']==30
    assert value['gripper']['length_mm']==300  # Does not mutate draft until accepted.
    validate_settings(fitted,order.orders,require_envelope=True)


@pytest.mark.parametrize('problem',['missing_code','duplicate','oversize_tool','small_envelope','non_ascii','nan'])
def test_invalid_test_is_rejected_before_planning(tmp_path,problem):
    order = imported(tmp_path)
    value = fill_test_barcodes(default_settings(ROOT),order.orders)
    if problem=='missing_code': value['materials']['自定义甲']=[]
    if problem=='duplicate': value['materials']['自定义乙']=value['materials']['自定义甲']
    if problem=='oversize_tool': value['tool']['max_l']=100
    if problem=='small_envelope': value['gripper']['length_mm']=50
    if problem=='non_ascii': value['materials']['自定义甲']=['非ASCII条码']
    if problem=='nan': value['pallet']['length_mm']=float('nan')
    with pytest.raises(ValueError):
        prepare_test(order,value,tmp_path/'tests')
    assert not (tmp_path/'tests').exists()


def test_repeated_trials_get_unique_inputs_and_preserve_effective_configuration(tmp_path):
    order = imported(tmp_path)
    value = fill_test_barcodes(default_settings(ROOT),order.orders)
    first = prepare_test(order,value,tmp_path/'tests')
    second = prepare_test(order,value,tmp_path/'tests')
    assert first.order_path!=second.order_path
    assert Path(first.order_path).read_bytes()==Path(second.order_path).read_bytes()
    value['pallet']['length_mm']=999
    assert first.settings['pallet']['length_mm']==600
    saved = json.loads((Path(first.directory)/'test_config.json').read_text(encoding='utf8'))
    assert saved['max_search_nodes'] is None and saved['time_limit_seconds'] is None
    assert saved['source']['sha256']==order.sha256


def test_virtual_codes_only_fill_blanks_and_invalid_settings_are_not_overwritten(tmp_path):
    order = imported(tmp_path)
    value = default_settings(ROOT)
    value['materials']['自定义甲']=['000KEEP']
    filled = fill_test_barcodes(value,order.orders)
    assert filled['materials']['自定义甲']==['000KEEP']
    assert filled['materials']['自定义乙'][0].startswith('SIM')
    path = tmp_path/'settings.json'
    path.write_text('{broken json',encoding='utf8')
    before = path.read_bytes()
    with pytest.raises(Exception):
        TestSettingsStore(path,ROOT).load()
    assert path.read_bytes()==before
