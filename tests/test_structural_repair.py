"""Structural invariants for coupled SKU columns and physical compaction gains."""
from dataclasses import replace
from pathlib import Path

import pytest

from palletizing_algorithm import packing as p
from palletizing_algorithm import structural as s
from palletizing_viewer.result_adapter import packing_result_from_contract

ROOT=Path(__file__).resolve().parents[1]


@pytest.fixture
def field():
    from strict_scenarios import batch_scene
    return batch_scene()


def test_batch_repair_removes_high_platform_dependency_and_keeps_closed_columns(field):
    before=field.pallets[2]
    sku='target'
    after=s.repair_low_entry_batches(field,lambda:None)
    assert p.validate_result(after)==[]
    assert after.pallet_count==field.pallet_count
    assert [x.used_height for x in after.pallets]==[x.used_height for x in field.pallets]
    assert after.pallets[:2]==field.pallets[:2]
    assert s.low_entry_score(after.pallets,field.pallet)==(0,0,0)
    block=[b for b in after.pallets[2].placements if b.order_id==sku]
    assert sorted(b.box_index for b in block)==list(range(1,11))
    assert all(b.support_ratio==1 and b.load_path_support_ratio==1 for b in block)
    assert len({b.x for b in block})==1
    wall=next(b for b in after.pallets[2].placements if b.order_id=='wall')
    assert max(b.right for b in block)==pytest.approx(wall.x)
    assert {b.z for b in block}=={0,150,300,450,600}
    first=min(b.sequence for b in block)
    earlier=[b for b in after.pallets[2].placements if b.sequence<first]
    assert not any(b.order_id=='wall' for b in earlier)
    assert max((b.z for b in earlier),default=0)==0
    assert max((b.top for b in earlier),default=0)<=600
    assert s.open_entry_certificate(after.pallets[2],field.gripper)


def test_assembly_alignment_requires_descendants_and_improves_real_support(field):
    # Move the two actual upper descendants together, preserving the SKU plan.
    from palletizing_algorithm.repacking import _accept_geometry
    before=field.pallets[2]
    shifted=[replace(b,x=b.x+20,transition_pose_value=None)
             if b.order_id=='target' and b.y==300 and b.z>=900 else b
             for b in before.placements]
    checked=_accept_geometry(field,[*field.pallets[:2],p.PalletPlan(3,shifted)])
    assert checked is not None
    assert s.material_score(checked.pallets[2].placements,field.pallet,0)<=s.material_score(before.placements,field.pallet,0)
    assert s._assembly_score(checked.pallets[2],field.pallet,0)<s._assembly_score(before,field.pallet,0)
    assert s._support_nonregressive(before,checked.pallets[2])


def test_pressure_trade_requires_open_entry_certificate(field,monkeypatch):
    monkeypatch.setattr(s,'open_entry_certificate',lambda *args:False)
    assert s.repair_low_entry_batches(field,lambda:None) is field
    assert s.repair_support_assemblies(field,lambda:None) is field


def test_unsafe_path_cannot_be_authorised_by_material_score(field,monkeypatch):
    from palletizing_algorithm import repacking
    monkeypatch.setattr(repacking,'_accept_geometry',lambda *args:None)
    assert s.repair_support_assemblies(field,lambda:None) is field


def test_cancel_and_node_budget_keep_the_contract(field):
    def cancel():
        raise p.OptimizationCancelled()
    with pytest.raises(p.OptimizationCancelled):
        s.repair_low_entry_batches(field,cancel)
    with pytest.raises(p.OptimizationCancelled):
        s.repair_support_assemblies(field,cancel)
    def stop():
        raise p.OptimizationBudgetExceeded('node_limit')
    after=s.repair_support_assemblies(replace(field),stop)
    assert after.termination_reason=='node_limit'
    assert p.validate_result(after)==[]


def test_batch_noop_when_no_high_wall_low_entry():
    empty=p.PackingResult(p.PalletSpec(600,400,1000),[],[])
    assert s.repair_low_entry_batches(empty,lambda:pytest.fail('unexpected expansion')) is empty


def test_closed_holes_are_not_open_concavities_or_unclosed_aisles():
    ring=((0,100,0,20),(0,100,80,100),(0,20,20,80),(80,100,20,80))
    assert s._closed_area(ring,0)==3600
    assert s._closed_area(ring[:-1],0)==0
    assert s._closed_area(((0,100,0,100),(102,202,0,100)),0)==0
    assert s._closed_area(ring,0)==s._closed_area(tuple((y0,y1,x0,x1) for x0,x1,y0,y1 in ring),0)


def test_open_outline_shrink_cannot_pay_for_support_loss():
    def box(seq,x,z,sku):
        return p.Placement(1,seq,sku,seq,x,50,z,100,100,100,0,1)
    pallet=p.PalletSpec(400,300,500)
    gripper=p.GripperSpec(50,50,0,20,20)
    before=p._refresh_fixed_plan_geometry(1,[box(1,50,0,'A'),box(2,152,0,'A'),
        box(3,50,100,'B'),box(4,152,100,'B')],pallet,.9,0,gripper)
    after=p._refresh_fixed_plan_geometry(1,[replace(b,x=151.25) if b.sequence==4 else b
        for b in before.placements],pallet,.9,0,gripper)
    assert p._slab_internal_void_score(after.placements,pallet,0)<p._slab_internal_void_score(before.placements,pallet,0)
    assert not s.material_gain(before.placements,after.placements,pallet,0)
    assert p._compaction_improvement_reason(before,after,pallet,0) is None


@pytest.mark.parametrize('transform',['mirror','transpose'])
def test_repair_is_not_tied_to_axes(field,transform):
    pallet=field.pallet
    square={o.order_id for o in field.orders if o.length==o.width}
    if transform=='transpose':
        pallet=replace(pallet,length=pallet.width,width=pallet.length)
    plans=[]
    for plan in field.pallets:
        boxes=[]
        for b in plan.placements:
            if transform=='mirror':
                changed=replace(b,x=field.pallet.length-b.right,transition_pose_value=None)
            else:
                changed=replace(b,x=b.y,y=b.x,length=b.width,width=b.length,
                                rotation_z_deg=0 if b.order_id in square else (b.rotation_z_deg+90)%180,
                                transition_pose_value=None)
            boxes.append(changed)
        plans.append(p.PalletPlan(plan.pallet_id,boxes))
    from palletizing_algorithm.repacking import _accept_geometry
    renamed=replace(field,pallet=pallet)
    before=_accept_geometry(renamed,plans)
    assert before is not None
    after=s.repair_low_entry_batches(before,lambda:None)
    assert s.low_entry_score(after.pallets,pallet)==(0,0,0)
    assert p.validate_result(after)==[]


def test_assembly_candidates_have_a_fixed_bound(field):
    for plan in field.pallets:
        assert len(list(s._assembly_candidates(plan,field.pallet,field.box_gap)))<=s.ASSEMBLY_CANDIDATE_LIMIT


def test_structural_diagnostics_record_real_identity_and_sequence_changes(field):
    import json

    diagnostics = p._OptimizationDiagnostics()
    token = p._ACTIVE_DIAGNOSTICS.set(diagnostics)
    try:
        after = s.repair_low_entry_batches(field, lambda: None)
    finally:
        p._ACTIVE_DIAGNOSTICS.reset(token)
    assert p.validate_result(after) == []
    records = json.loads(json.dumps(diagnostics.to_dict()))['compaction_moves']
    record = next(row for row in records if row['reason'] == 'structural_batch_rebuild')
    assert record['pallet_id'] == 3
    assert record['low_entry_before'][0] > record['low_entry_after'][0] == 0
    assert record['material_after'] <= record['material_before']
    assert record['access_certificate'] == 'box_tool_vertical_entry_and_final_segment'
    previous = {(b.order_id, b.box_index): b for b in field.pallets[2].placements}
    current = {(b.order_id, b.box_index): b for b in after.pallets[2].placements}
    for row in record['moved_boxes']:
        key = (row['sku'], row['box_index'])
        assert row['old_sequence'] == previous[key].sequence
        assert row['new_sequence'] == current[key].sequence
