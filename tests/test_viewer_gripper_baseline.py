"""General-purpose Viewer reference dimensions, independent of device controls."""
from dataclasses import replace
import importlib.util
import json
import os
from pathlib import Path

import pytest

from palletizing_algorithm import GripperSpec, Order, PackingResult, PalletPlan, PalletSpec, Placement, result_to_contract
from palletizing_viewer.visualization import build_scene_payload

ROOT=Path(__file__).resolve().parents[1]
REPORT=ROOT/'test_data/reports/viewer_gripper_baseline_20261028'


def reference_result(mode='carton_cover'):
    specs=[('LARGE',500,400),('SMALL',200,150),('NARROW',500,150)]
    orders=[Order(sku,length,width,100,2) for sku,length,width in specs]
    plans=[]
    for sku,length,width in specs:
        for index,rotation in enumerate([0,90],1):
            oriented=(length,width) if rotation==0 else (width,length)
            box=Placement(len(plans)+1,1,sku,index,100,100,0,*oriented,100,rotation,1,
                transition_pose_value=(100+oriented[0]/2,100+oriented[1]/2,220,0,0,rotation))
            plans.append(PalletPlan(len(plans)+1,[box]))
    return PackingResult(pallet=PalletSpec(1300,1100,1500),orders=orders,pallets=plans,
        gripper=GripperSpec(300,200,5,20,40,mode))


@pytest.mark.parametrize('mode',['fixed','carton_cover'])
def test_all_cartons_use_the_same_reference_tool_and_preserve_result(mode):
    result=reference_result(mode)
    before=result_to_contract(result)
    scales=[]
    for index,plan in enumerate(result.pallets):
        scene=build_scene_payload(result,index);box=plan.placements[0];data=scene['boxes'][0]
        oriented=result.gripper.oriented_size(box.rotation_z_deg)
        assert (data['gripperScaleX']*100,data['gripperScaleZ']*100)==oriented
        assert (data['gripperBaselineLength'],data['gripperBaselineWidth'])==(300,200)
        assert (data['cupOffsetX'],data['cupOffsetZ'])==pytest.approx((oriented[0]*.28,oriented[1]*.28))
        envelope=result.gripper.tool_safety_envelope(box)
        assert (data['envelopeScaleX']*100,data['envelopeScaleZ']*100)==envelope[3:]
        scales.append((data['gripperScaleX'],data['gripperScaleZ']))
    assert scales[::2]==[(3,2)]*3
    assert scales[1::2]==[(2,3)]*3
    assert result_to_contract(result)==before
