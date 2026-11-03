"""Mandatory production frontier, including legacy/false flag bypass attempts."""
from dataclasses import replace
import json
from pathlib import Path

import pytest

from palletizing_algorithm import GripperSpec, Order, PalletSpec, PlanningSettings, plan_order, validate_result
from palletizing_algorithm import packing as p
from palletizing_algorithm.contracts import parse_plan_request, result_to_contract
from palletizing_algorithm.construction import construction_height_errors
from palletizing_algorithm.service import ServiceConfig, TaskManager
from palletizing_viewer.planning import PlanningConfig
from palletizing_viewer.result_adapter import packing_result_from_contract
from palletizing_viewer.settings import load_ui_settings, save_ui_settings

ROOT = Path(__file__).resolve().parents[1]


def request():
    return dict(pallet={}, cartons=[dict(sku='A', length=200, width=150, height=100, quantity=1)])


def test_all_public_planning_entries_require_strict():
    assert PlanningSettings().strict_construction_height is True
    assert PlanningConfig().strict_construction_height is True
    for constructor in (PlanningSettings, PlanningConfig):
        with pytest.raises(ValueError, match='仅支持严格施工高度'):
            constructor(strict_construction_height=False)
    with pytest.raises(ValueError, match='仅支持严格施工高度'):
        p.optimize_packing(PalletSpec(), [Order('A',200,150,100,1)], strict_construction_height=False)


def test_json_missing_mode_is_strict_but_explicit_false_is_rejected():
    assert parse_plan_request(request())[2].strict_construction_height is True
    payload = request()
    payload['settings'] = dict(strict_construction_height=False)
    with pytest.raises(ValueError, match='仅支持严格施工高度'):
        parse_plan_request(payload)


def test_independent_replay_cannot_skip_historical_false_or_forged_true():
    historical = packing_result_from_contract(ROOT/'tests/fixtures/strategy_v1/normal100.json')
    assert historical.strict_construction_height is False  # Keep provenance, never relabel.
    errors = validate_result(historical)
    assert sum('违反严格施工高度' in error for error in errors) == 8
    assert sum('违反严格施工高度' in error for error in validate_result(
        replace(historical, strict_construction_height=True, construction_height_rule='top_ge_max_bottom_v2'))) == 8


def test_new_default_library_output_and_round_trip_are_strict():
    result = plan_order(PalletSpec(600,500,800), [Order('A',200,150,120,6),Order('B',160,120,100,3)],
                        settings=PlanningSettings(worker_count=1,max_search_nodes=1),
                        gripper=GripperSpec(100,80,0,30,40))
    assert result.strict_construction_height and not validate_result(result)
    assert all(not construction_height_errors(plan.placements,plan.pallet_id) for plan in result.pallets)
    payload = result_to_contract(result)
    assert not validate_result(packing_result_from_contract(payload))
    assert packing_result_from_contract(payload).strict_construction_height is True


def test_old_viewer_settings_cannot_disable_or_save_false(tmp_path):
    path = tmp_path/'settings.json'
    path.write_text(json.dumps(dict(strict_construction_height=False, box_gap='7')),encoding='utf8')
    values = load_ui_settings(path)
    assert values['strict_construction_height'] is True and values['box_gap']=='7'
    save_ui_settings(dict(strict_construction_height=False),path)
    assert json.loads(path.read_text(encoding='utf8'))['strict_construction_height'] is True


def test_service_rejects_false_before_task_creation(tmp_path):
    manager = TaskManager(ServiceConfig(state_directory='state', input_directory='input',
        output_directory='output',material_master_path=None), tmp_path)
    try:
        payload=request()
        payload['settings']=dict(strict_construction_height=False)
        with pytest.raises(ValueError,match='仅支持严格施工高度'):
            manager.submit(dict(request_id='disabled',plan=payload))
        assert not manager._tasks
    finally:
        manager.shutdown()




def test_request_schema_forbids_false():
    schema=json.loads((ROOT/'docs/schemas/plan-request.schema.json').read_text(encoding='utf8'))
    rule=schema['properties']['settings']['properties']['strict_construction_height']
    assert rule['const'] is True and rule['default'] is True
