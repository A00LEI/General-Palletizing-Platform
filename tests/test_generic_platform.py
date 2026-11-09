import ast
import hashlib
import json
from pathlib import Path
import subprocess
import sys

import pytest
from palletizing_algorithm import GripperSpec, load_result, validate_result

ROOT=Path(__file__).resolve().parents[1]


def test_public_library_imports_without_viewer_or_gui():
    code="import sys; from palletizing_algorithm import plan_order,analyze_order,validate_result,load_result; assert not any(x.split('.')[0] in {'PySide6','palletizing_viewer','pallet_host','matplotlib'} for x in sys.modules)"
    subprocess.run([sys.executable,'-B','-c',code],check=True,cwd=ROOT)


def test_core_search_quality_and_physics_match_the_documented_revision():
    manifest=json.loads((ROOT/'docs/baseline/core_hashes.json').read_text(encoding='utf8'))
    manifest.update(json.loads((ROOT/'docs/baseline/search_revision_hashes.json').read_text(encoding='utf8')))
    protected=['analysis.py','approach.py','assemblies.py','batch_refill.py','candidate_completion.py',
        'construction.py','foundation.py','layer_blocks.py','packing.py','planner.py','planning_windows.py',
        'platform_completion.py','quality.py','repacking.py','residual_space.py','structural.py','structure_refinement.py']
    for name in protected:
        assert hashlib.sha256((ROOT/'algorithm/src/palletizing_algorithm'/name).read_bytes()).hexdigest()==manifest[name],name


@pytest.mark.parametrize('rotation',[0,90])
@pytest.mark.parametrize('size',[(500,400),(500,150),(150,500),(200,100)])
def test_carton_cover_is_exact_legacy_geometry_not_a_small_fixed_tool(size,rotation):
    new=GripperSpec(300,200,7,20,60,'carton_cover')
    old=GripperSpec(300,200,7,20,60,'variable_minimum')
    assert new==old
    lx,wy=new.oriented_size(rotation)
    assert new.body_size(*size,rotation)==(max(size[0],lx),max(size[1],wy))
    assert new.safety_size(*size,rotation)==(max(size[0],lx+14),max(size[1],wy+14))
    assert old.to_dict()['geometry_mode']=='carton_cover'


def test_no_project_adapters_in_distributable_packages():
    forbidden={'pallet_host','pymodbus','palletizing_runtime'}
    for package in ['algorithm','viewer']:
        for p in (ROOT/package/'src').rglob('*.py'):
            for node in ast.walk(ast.parse(p.read_text(encoding='utf8'))):
                if isinstance(node,ast.ImportFrom) and node.module:
                    assert node.module.split('.')[0] not in forbidden,p
    assert not (ROOT/'host').exists()
    assert not (ROOT/'viewer/src/palletizing_viewer/host_link.py').exists()


@pytest.mark.parametrize('case',[f'case_{i:02d}' for i in range(1,9)])
def test_approved_anonymous_results_replay(case):
    from palletizing_algorithm import quality,structural
    result=load_result(ROOT/'tests/fixtures/accepted'/case/'accepted.json')
    assert not validate_result(result)
    assert not quality.check_floor(result)
    assert all(structural.open_entry_certificate(plan,result.gripper) for plan in result.pallets)


def test_generic_viewer_ignores_legacy_equipment_settings(tmp_path,monkeypatch):
    from PySide6.QtWidgets import QApplication
    from palletizing_viewer import qt_app as ui
    from palletizing_viewer.settings import load_ui_settings,save_ui_settings
    path=tmp_path/'ui.json'
    path.write_text(json.dumps({'gripper_geometry_mode':'variable_minimum','box_gap':'7'}),encoding='utf8')
    monkeypatch.setattr(ui,'load_ui_settings',lambda:load_ui_settings(path))
    monkeypatch.setattr(ui,'save_ui_settings',lambda value:save_ui_settings(value,path))
    app=QApplication.instance() or QApplication([])
    window=ui.WorkbenchWindow()
    try:
        assert not hasattr(window,'follow_host_check')
        assert window._planning_config().gripper.geometry_mode=='fixed'
        assert window.box_gap.value()==7
        window._save_planning_settings()
        assert 'gripper_geometry_mode' not in json.loads(path.read_text(encoding='utf8'))
    finally:window.close();app.processEvents()


def test_viewer_client_rejects_a_different_result_envelope():
    from dataclasses import replace
    from palletizing_algorithm import PackingResult,result_to_contract
    from palletizing_viewer.planning import PlanningEngine,PlanningConfig
    config=PlanningConfig(gripper=GripperSpec(100,80,0,20,40,'carton_cover'))
    result=PackingResult(pallet=config.pallet,orders=[],pallets=[],
        gripper=replace(config.gripper,geometry_mode='fixed'))
    class WrongModelService:
        def submit_plan(self,*a):return {'task':{'task_id':'mismatch'}}
        def get_task(self,*a):return {'task':{'state':'succeeded'}}
        def get_result(self,*a):return {'result':result_to_contract(result)}
    engine=PlanningEngine();engine.client=WrongModelService()
    with pytest.raises(RuntimeError,match='夹具模型'):engine.optimize([],config)
