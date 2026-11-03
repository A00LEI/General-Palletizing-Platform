"""Optional construction frontier never relaxes contiguous feeding or paths."""
from dataclasses import replace
import json

import pytest

from palletizing_algorithm import (
    GripperSpec, Order, PackingResult, PalletPlan, PalletSpec, Placement,
    PlanningSettings, plan_order, result_to_contract, validate_result,
)
from palletizing_algorithm import packing as p
from palletizing_algorithm.approach import ApproachSettings, ApproachPathError, assign_transition_poses
from palletizing_algorithm.construction import ConstructionFrontier, construction_height_errors
from palletizing_algorithm.contracts import parse_plan_request
from palletizing_algorithm.repacking import _accept_geometry
from palletizing_viewer.result_adapter import packing_result_from_contract


def box(seq, x, z, *, height=100, length=200, width=200, sku='A', pallet_id=1):
    return Placement(pallet_id,seq,sku,seq,x,0,z,length,width,height,0,1)


def test_frontier_uses_all_previous_bottoms_and_compares_new_top():
    frontier=ConstructionFrontier.from_placements([box(1,0,0,height=500),box(2,220,100,height=100)])
    assert frontier.highest_top==500 and frontier.bottom==100
    assert not frontier.allows(99)
    assert frontier.allows(100)  # A box bottom may be lower; its TOP is tested.
    frontier.add(400,600)
    assert frontier.bottom==400 and not frontier.allows(399)
    assert frontier.allows(400)


def test_top_770_at_bottom_520_is_legal_after_bottom_590():
    frontier=ConstructionFrontier.from_placements([box(1,0,590,height=385)])
    assert frontier.allows(520+250)
    assert not construction_height_errors([box(1,0,590,height=385),box(2,300,520,height=250)],1)
    assert frontier.allows(590) and not frontier.allows(589.999)


def test_single_and_group_allow_lower_bottom_when_new_top_is_high_enough():
    pallet=PalletSpec(1300,600,800)
    old=(box(1,0,0,length=400,width=400),box(2,0,100,length=400,width=400))
    search=p._SearchPallet(old)
    order=Order('B',200,200,100,2)
    tool=GripperSpec(40,40,0,20,20)
    state=p._SearchState((search,),(2,))
    assert any(c.pallet_index==0 and c.z==0 for c in p._best_candidates_for_order(
        state,order,pallet,.9,10,gripper=tool,strict_construction_height=True))
    assert p._validate_group_pattern(0,search,pallet,order,((0,0,0),(0,210,0)),
        820,0,.9,10,tool,search.geometry,True)


def test_highest_top_ties_use_maximum_bottom_independent_of_order():
    boxes=[box(1,0,0,height=400),box(2,220,300,height=100)]
    for order in (boxes,list(reversed(boxes))):
        frontier=ConstructionFrontier.from_placements(order)
        assert frontier.bottom==300 and not frontier.allows(200)
    incremental=ConstructionFrontier()
    for b in boxes:
        incremental.add(b.z,b.top)
    assert incremental.bottom==300
    cached=p._SearchPallet(tuple(boxes[:1])).with_placement(boxes[1])
    assert cached._construction_floor==p._SearchPallet(tuple(boxes))._construction_floor==300


def test_regular_template_cache_is_separate_from_canonical_height_gate():
    from palletizing_algorithm.construction import SeedPolicy,allows_landing
    boxes=[box(1,0,0,height=500),box(2,220,300,height=100)]
    search=p._SearchPallet(tuple(boxes))
    assert search._construction_floor==300 and search._layered_seed_floor==0
    # The template is not allowed to bypass the NEW highest-bottom rule.
    assert not allows_landing(0,299,search,SeedPolicy.LAYERED)
    assert allows_landing(0,300,search,SeedPolicy.LAYERED)
    added=box(3,440,400,height=200)
    cached=search.with_placement(added)
    assert cached._layered_seed_floor==p._SearchPallet((*boxes,added))._layered_seed_floor==400
    # Free and regular shape families share exactly the same physical validator.
    assert allows_landing(300,250,cached,True)
    assert not allows_landing(300,250,cached,SeedPolicy.LAYERED)


@pytest.mark.parametrize('value',['false',1,0,None])
def test_flag_requires_real_boolean(value):
    with pytest.raises(ValueError,match='布尔'):
        PlanningSettings(strict_construction_height=value)
    with pytest.raises(ValueError,match='布尔'):
        parse_plan_request(dict(pallet={},cartons=[dict(sku='A',length_mm=200,width_mm=200,height_mm=100,quantity=1)],
                                settings=dict(strict_construction_height=value)))


def test_single_and_group_candidate_caches_separate_the_flag():
    pallet=PalletSpec(1300,600,600)
    old=(box(1,0,0,length=400,width=400),box(2,410,0,length=400,width=400),
         box(3,0,100,length=400,width=400))
    search=p._SearchPallet(old)
    state=p._SearchState((search,), (2,))
    order=Order('B',200,200,50,2)
    tool=GripperSpec(40,40,0,20,20)
    def singles(flag):
        return p._best_candidates_for_order(state,order,pallet,.9,10,gripper=tool,
                                           strict_construction_height=flag)
    normal=singles(False)
    strict=singles(True)
    assert any(c.pallet_index==0 and c.z==0 for c in normal)
    assert all(c.pallet_index!=0 or c.z>=100 for c in strict)
    assert singles(False)==normal  # True did not contaminate old cache.
    pattern=((0,0,0),(0,210,0))
    assert p._validate_group_pattern(0,search,pallet,order,pattern,820,0,.9,10,tool,search.geometry)
    assert not p._validate_group_pattern(0,search,pallet,order,pattern,820,0,.9,10,tool,search.geometry,True)
    assert p._validate_group_pattern(0,search,pallet,order,pattern,410,0,.9,10,tool,search.geometry,True)
    grouped=p._place_sku_layer_block(state,(order,),0,pallet,.9,10,tool,True,True)
    assert grouped is not None
    assert all(not construction_height_errors(plan.placements,i+1) for i,plan in enumerate(grouped.pallets))


def test_transition_scheduler_and_repair_gate_reject_low_top_without_sku_splitting():
    boxes=[box(1,0,0),box(2,0,100),box(3,500,0,height=50,sku='B')]
    plan=PalletPlan(1,boxes)
    tool=GripperSpec(40,40,0,20,20)
    normal=assign_transition_poses([plan],support_threshold=.9,gripper=tool)
    with pytest.raises(ApproachPathError,match='严格施工高度'):
        assign_transition_poses([plan],support_threshold=.9,gripper=tool,
                                settings=ApproachSettings(strict_construction_height=True))
    result=PackingResult(PalletSpec(900,600,800),[Order('A',200,200,100,2),Order('B',200,200,50,1)],
                         normal,gripper=tool)
    # Fix each SKU's own box_index; sequence is per pallet, identity per SKU.
    result.pallets[0].placements[-1]=replace(result.pallets[0].placements[-1],box_index=1)
    assert any('违反严格施工高度' in error for error in validate_result(result))
    strict=replace(result,strict_construction_height=True)
    errors=validate_result(strict)
    assert len(errors)==1 and '第 3 箱违反严格施工高度' in errors[0]
    assert _accept_geometry(strict,[PalletPlan(1,list(result.pallets[0].placements))]) is None
    # An identity-reused prefix must also be independently checked.
    assert _accept_geometry(strict,strict.pallets) is None


def test_each_pallet_frontier_resets_but_global_sku_continuity_does_not():
    assert not construction_height_errors([box(1,0,0,pallet_id=2)],2)
    assert construction_height_errors([box(1,0,0),box(2,0,100),box(3,500,0,height=50)],1)
    result=PackingResult(PalletSpec(800,600,800),[Order('A',200,200,100,2),Order('B',200,200,100,1)],
        [PalletPlan(1,[box(1,0,0)]),PalletPlan(2,[replace(box(1,0,0,sku='B',pallet_id=2),box_index=1)]),
         PalletPlan(3,[replace(box(1,0,0,pallet_id=3),box_index=2)])],
         gripper=GripperSpec(40,40),strict_construction_height=True)
    assert any('送料批次' in e for e in validate_result(result))


def test_library_budget_baseline_and_result_round_trip_keep_strict_mode():
    result=plan_order(PalletSpec(600,500,800),[Order('A',200,150,120,6),Order('B',160,120,100,3)],
        settings=PlanningSettings(worker_count=1,max_search_nodes=1,strict_construction_height=True),
        gripper=GripperSpec(100,80,0,30,40))
    assert result.strict_construction_height and not validate_result(result)
    assert all(not construction_height_errors(plan.placements,plan.pallet_id) for plan in result.pallets)
    assert all(batch.quantity==next(o.quantity for o in result.orders if o.order_id==batch.order_id)
               for batch in result.delivery_batches)
    payload=result_to_contract(result)
    assert payload['settings']['strict_construction_height'] is True
    assert packing_result_from_contract(payload).strict_construction_height is True
    payload['settings'].pop('strict_construction_height')
    assert packing_result_from_contract(payload).strict_construction_height is False


def test_private_worker_payloads_propagate_the_flag():
    orders=(Order('A',400,400,100,3),Order('B',200,200,50,2))
    pallet=PalletSpec(1300,600,600)
    tool=GripperSpec(40,40,0,20,20)
    state=p._baseline_variant_task((orders,pallet,.9,10,tool,True,'hybrid',True))
    assert all(not construction_height_errors(plan.placements,i+1) for i,plan in enumerate(state.pallets))
    partial=p._SearchState((p._SearchPallet((box(1,0,0,length=400,width=400),
        box(2,410,0,length=400,width=400),box(3,0,100,length=400,width=400))),),(0,2))
    options=p._place_whole_order_task((partial,orders,1,pallet,.9,10,tool,True,'hybrid',True))
    assert options and all(not construction_height_errors(plan.placements,i+1)
        for option in options for i,plan in enumerate(option.pallets))


def test_empty_fulfillment_and_defaults_keep_mandatory_rule():
    assert PlanningSettings().strict_construction_height is True
    result=plan_order(PalletSpec(600,500,800),[],settings=PlanningSettings(strict_construction_height=True))
    assert result.strict_construction_height and not validate_result(result)


def test_existing_benchmark_preserves_effective_mode():
    import argparse
    import importlib.util
    from pathlib import Path
    path=Path(__file__).parents[1]/'algorithm/benchmarks/benchmark_planning.py'
    spec=importlib.util.spec_from_file_location('construction_benchmark',path)
    module=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    args=argparse.Namespace(workers=1,unlimited=True,compaction_mode='adaptive',
                            diagnostics=False,search_strategy='hybrid')
    assert module._settings(PlanningSettings(strict_construction_height=True),args).strict_construction_height


@pytest.mark.parametrize('compaction',['deep','off'])
@pytest.mark.parametrize('strategy',['hybrid','legacy'])
def test_other_search_and_compaction_modes_keep_strict_height(compaction,strategy):
    result=plan_order(PalletSpec(600,500,800),[Order('A',200,150,120,6),Order('B',160,120,100,3)],
        settings=PlanningSettings(worker_count=1,max_search_nodes=1,strict_construction_height=True,
                                   search_strategy=strategy,compaction_mode=compaction),
        gripper=GripperSpec(100,80,0,30,40))
    assert not validate_result(result)
    assert all(not construction_height_errors(plan.placements,plan.pallet_id) for plan in result.pallets)


def test_viewer_submit_payload_keeps_mode(monkeypatch):
    from palletizing_viewer.planning import PlanningConfig,PlanningEngine
    result=PackingResult(PalletSpec(600,500,800),[],[],strict_construction_height=True)
    seen=[]
    engine=PlanningEngine()
    monkeypatch.setattr(engine.client,'submit_plan',lambda req,payload:(seen.append(payload) or {'task':{'task_id':'T'}}))
    monkeypatch.setattr(engine.client,'get_task',lambda task:{'task':{'state':'succeeded','progress_current':1,'progress_total':1}})
    monkeypatch.setattr(engine.client,'get_result',lambda task:{'result':result_to_contract(result)})
    assert engine.optimize([],PlanningConfig(strict_construction_height=True)).strict_construction_height
    assert seen[0]['settings']['strict_construction_height'] is True


def test_viewer_rejects_legacy_service_that_ignored_enabled_mode(monkeypatch):
    from palletizing_viewer.planning import PlanningConfig,PlanningEngine
    result=PackingResult(PalletSpec(600,500,800),[],[],strict_construction_height=False)
    engine=PlanningEngine()
    monkeypatch.setattr(engine.client,'submit_plan',lambda req,payload:{'task':{'task_id':'T'}})
    monkeypatch.setattr(engine.client,'get_task',lambda task:{'task':{'state':'succeeded','progress_current':1,'progress_total':1}})
    monkeypatch.setattr(engine.client,'get_result',lambda task:{'result':result_to_contract(result)})
    with pytest.raises(RuntimeError,match='重启算法服务'):
        engine.optimize([],PlanningConfig(strict_construction_height=True))


def test_viewer_rejects_old_height_semantics_even_with_strict_flag_true(monkeypatch):
    from palletizing_viewer.planning import PlanningConfig,PlanningEngine
    result=PackingResult(PalletSpec(600,500,800),[],[],strict_construction_height=True)
    payload=result_to_contract(result)
    payload['settings'].pop('construction_height_rule')
    imported=packing_result_from_contract(payload)
    assert imported.strict_construction_height
    assert imported.construction_height_rule=='bottom_ge_highest_top_bottom_v1'
    assert result_to_contract(imported)['settings']['construction_height_rule']==imported.construction_height_rule
    engine=PlanningEngine()
    monkeypatch.setattr(engine.client,'submit_plan',lambda *a:{'task':{'task_id':'T'}})
    monkeypatch.setattr(engine.client,'get_task',lambda *a:{'task':{'state':'succeeded'}})
    monkeypatch.setattr(engine.client,'get_result',lambda *a:{'result':payload})
    with pytest.raises(RuntimeError,match='重启算法服务'):
        engine.optimize([],PlanningConfig(strict_construction_height=True))


def test_viewer_checkbox_persistence_help_and_stale_result(tmp_path,monkeypatch):
    widgets=pytest.importorskip('PySide6.QtWidgets')
    monkeypatch.setenv('QT_QPA_PLATFORM','offscreen')
    import palletizing_viewer.qt_app as ui
    from palletizing_viewer.settings import load_ui_settings,save_ui_settings
    path=tmp_path/'ui_settings.json'
    monkeypatch.setattr(ui,'load_ui_settings',lambda:load_ui_settings(path))
    monkeypatch.setattr(ui,'save_ui_settings',lambda values:save_ui_settings(values,path))
    app=widgets.QApplication.instance() or widgets.QApplication([])
    window=ui.WorkbenchWindow()
    try:
        assert not hasattr(window,'strict_construction_height')
        assert window._planning_config().strict_construction_height
        window.save_parameters_button.click()
        assert json.loads(path.read_text(encoding='utf8'))['strict_construction_height'] is True
    finally:
        window.close()
        app.processEvents()
    restored=ui.WorkbenchWindow()
    try:
        assert not hasattr(restored,'strict_construction_height')
        result=PackingResult(restored._planning_config().pallet,[],[],strict_construction_height=True)
        restored._on_completed(result)
        restored.orders=[]
        restored.order_table.setRowCount(0)
        restored._on_completed(replace(result,strict_construction_height=False))
        assert not restored.result_state_label.isHidden()
    finally:
        restored.close()
        app.processEvents()
