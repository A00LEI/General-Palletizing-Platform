from copy import deepcopy

import pytest
from PySide6.QtWidgets import QApplication

from pallet_host.workbench_settings import tool_coverage_errors,validate_recipe
from pallet_host.workbench_ui import RecipeDialog
from .test_manual_workbench import recipe


def mismatched_recipe():
    value=recipe()
    value['rows']=[dict(sku='DIAG-A',length_mm=320.,width_mm=250.,height_mm=180.,quantity=6),
                   dict(sku='DIAG-B',length_mm=240.,width_mm=200.,height_mm=160.,quantity=8)]
    value['materials']={'DIAG-A':['01'],'DIAG-B':['02']}
    value['gripper'].update(length_mm=300.,width_mm=200.,horizontal_clearance_mm=10.,
        contact_height_mm=20.,body_height_mm=20.)
    value['tool'].update(offset_l=-10.,offset_w=-10.,clearance=0.,margin_l=0.,margin_w=0.,
        contact_height=10.,body_height=300.,min_l=20.,min_w=20.,max_l=500.,max_w=300.)
    return value


def test_preflight_identifies_all_skus_and_each_failed_dimension_without_mutating_recipe():
    value=mismatched_recipe()
    before=deepcopy(value)
    errors=tool_coverage_errors(value)
    assert len(errors)==2
    assert 'DIAG-A' in errors[0] and 'DIAG-B' in errors[1]
    for text in errors:
        assert '未读取PLC反馈' in text and '模型：固定夹具' in text
        assert '主体下沿' in text and '10mm < 规划下沿20mm' in text
        assert '主体上沿' in text and '310mm > 规划上沿40mm' in text
    assert '240mm > 规划允许220mm' in errors[0]
    assert '宽度：' not in errors[1]
    assert value==before
    with pytest.raises(ValueError,match='DIAG-A') as raised:
        validate_recipe(value,require_order=True,require_codes=True)
    assert 'DIAG-B' in str(raised.value)


def test_switching_to_variable_does_not_remove_vertical_containment():
    value=mismatched_recipe()
    value['gripper']['geometry_mode']='variable_minimum'
    errors=tool_coverage_errors(value)
    assert len(errors)==2
    assert all('宽度：' not in text and '主体上沿' in text and '主体下沿' in text for text in errors)
    assert all('模型：可变距夹具' in text for text in errors)


def test_dialog_preflight_does_not_need_barcodes_and_suggestion_fixes_only_draft():
    app=QApplication.instance() or QApplication([])
    value=mismatched_recipe()
    value['materials']={}
    before=deepcopy(value)
    dialog=RecipeDialog(value)
    try:
        dialog.check_tool()
        assert 'DIAG-A' in dialog.tool_report.toPlainText()
        assert 'DIAG-B' in dialog.tool_report.toPlainText()
        assert not dialog.tool_report.isHidden()
        dialog.fields['gripper','geometry_mode'].setCurrentIndex(1)
        assert dialog.tool_report.isHidden()
        dialog.use_minimum_footprint()
        suggested=dialog.value()
        assert suggested['gripper']['contact_height_mm']==10
        assert suggested['gripper']['body_height_mm']==300
        assert suggested['gripper']['length_mm']==20
        assert suggested['gripper']['width_mm']==20
        assert not tool_coverage_errors(suggested)
        dialog.check_tool()
        assert '全部2个SKU' in dialog.tool_report.toPlainText()
        assert value==before
        assert dialog.result()==0  # Check/suggestion neither saves nor accepts.
    finally:
        dialog.close()


def test_preflight_keeps_stroke_and_per_box_safety_failures():
    value=mismatched_recipe()
    value['gripper']['geometry_mode']='variable_minimum'
    value['gripper'].update(contact_height_mm=10.,body_height_mm=300.)
    value['tool']['max_l']=250.
    errors=tool_coverage_errors(value)
    assert len(errors)==1 and 'DIAG-A' in errors[0] and '行程' in errors[0]
    value['tool']['max_l']=500.
    value['tool']['offset_l']=100.
    errors=tool_coverage_errors(value)
    assert len(errors)==2 and all('长度：' in text for text in errors)
