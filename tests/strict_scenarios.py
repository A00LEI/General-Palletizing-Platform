"""Controlled strict equivalents for historical non-strict geometry regressions.

No saved result is relabelled. Every positive scene is built from explicit
cartons, scheduled with the production frontier, and independently replayed.
"""
from collections import Counter
from dataclasses import replace

from palletizing_algorithm import packing as p
from palletizing_algorithm.approach import ApproachSettings, assign_transition_poses


def certify(result):
    settings = ApproachSettings(result.transition_height_factor, result.transition_horizontal_factor,
        result.vertical_approach_clearance, result.squeeze_risk_clearance, True)
    plans=[]
    for plan in result.pallets:
        fresh=p._refresh_fixed_plan_geometry(plan.pallet_id, plan.placements, result.pallet,
            result.support_ratio_threshold, result.box_gap, result.gripper)
        assert fresh is not None, 'Synthetic scene must have real support and spacing'
        plans.extend(assign_transition_poses([fresh],support_threshold=result.support_ratio_threshold,
            gripper=result.gripper,settings=settings))
    result=replace(result,pallets=plans)
    assert result.strict_construction_height and not p.validate_result(result)
    return result


def contact_scene(squeeze=0, pallet_id=3):
    pallet=p.PalletSpec(1400,800,1500)
    orders=[p.Order('base',1000,600,600,1),p.Order('wall',200,600,1300,1),
            p.Order('target',200,250,200,4)]
    boxes=[p.Placement(pallet_id,1,'base',1,0,100,0,1000,600,600,0,1),
           p.Placement(pallet_id,2,'wall',1,1000,100,0,200,600,1300,0,1)]
    for level in range(2):
        for x,y,length,width,rotation in ((680,150,200,250,0),(630,400,250,200,90)):
            index=len(boxes)-1
            boxes.append(p.Placement(pallet_id,len(boxes)+1,'target',index,x,y,600+200*level,
                                     length,width,200,rotation,1))
    return certify(p.PackingResult(pallet,orders,[p.PalletPlan(pallet_id,boxes)],
        gripper=p.GripperSpec(100,100,0,20,20),box_gap=0,strict_construction_height=True,
        transition_height_factor=.6,transition_horizontal_factor=.4,squeeze_risk_clearance=squeeze))


def batch_scene():
    pallet=p.PalletSpec(1400,800,1500)
    plans=[]
    orders=[]
    for i in (1,2):
        sku=f'prefix-{i}'
        orders.append(p.Order(sku,100,100,100,1))
        plans.append(p.PalletPlan(i,[p.Placement(i,1,sku,1,50,50,0,100,100,100,0,1)]))
    orders += [p.Order('platform',600,600,600,1),p.Order('wall',150,600,1300,1),
               p.Order('target',200,200,150,10)]
    boxes=[p.Placement(3,1,'platform',1,0,100,0,600,600,600,0,1),
           p.Placement(3,2,'wall',1,1200,100,0,150,600,1300,0,1)]
    for index,(x,y,z) in enumerate(((1000,100,0),(1000,300,0),
                                   (400,100,600),(400,300,600),(400,100,750),(400,300,750),
                                   (400,100,900),(380,300,900),(400,100,1050),(380,300,1050)),1):
        boxes.append(p.Placement(3,index+2,'target',index,x,y,z,200,200,150,0,1))
    plans.append(p.PalletPlan(3,boxes))
    return certify(p.PackingResult(pallet,orders,plans,gripper=p.GripperSpec(100,100,0,20,20),
        box_gap=0,strict_construction_height=True,transition_height_factor=.6,
        transition_horizontal_factor=.4,squeeze_risk_clearance=0))


def corner_scene():
    orders=[p.Order('near-y',400,200,200,1),p.Order('near-x',200,400,200,1),
            p.Order('corner',200,200,100,2),p.Order('cap',200,200,100,2)]
    boxes=[p.Placement(1,1,'near-y',1,0,0,0,400,200,200,0,1),
           p.Placement(1,2,'near-x',1,400,200,0,200,400,200,0,1),
           p.Placement(1,3,'corner',1,100,300,0,200,200,100,0,1),
           p.Placement(1,4,'corner',2,100,300,100,200,200,100,0,1),
           p.Placement(1,5,'cap',1,100,300,200,200,200,100,0,1),
           p.Placement(1,6,'cap',2,400,200,200,200,200,100,0,1)]
    return certify(p.PackingResult(p.PalletSpec(800,800,1000),orders,[p.PalletPlan(1,boxes)],
        box_gap=0,gripper=p.GripperSpec(50,50,0,20,20),strict_construction_height=True,
        transition_height_factor=.6,transition_horizontal_factor=.4,squeeze_risk_clearance=0))


def strict_prefix_scene(historical, sequence_limit=None):
    """Unit subscene only: preserve each legal prefix, not a full-order repair.

    Original whole orders remain separate negative fixtures. Recount/reindex
    actual retained identities, explicitly rebuild poses and certify the scene.
    """
    plans=[]
    for plan in historical.pallets:
        floor=0.0
        kept=[]
        for box in sorted(plan.placements,key=lambda b:b.sequence):
            if sequence_limit is not None and len(kept)>=sequence_limit:
                break
            if box.top+1e-7<floor:
                break
            kept.append(box)
            floor=max(floor,box.z)
        if kept:
            plans.append(p.PalletPlan(plan.pallet_id,kept))
    counts=Counter()
    for plan in plans:
        updated=[]
        for box in plan.placements:
            counts[box.order_id]+=1
            updated.append(replace(box,box_index=counts[box.order_id],transition_pose_value=None))
        plan.placements=updated
    result=replace(historical,pallets=plans,orders=[replace(o,quantity=counts[o.order_id])
        for o in historical.orders if counts[o.order_id]],strict_construction_height=True,
        construction_height_rule='top_ge_max_bottom_v2',sku_layer_analysis=[],fulfillment_breakdown=None)
    return certify(result)
