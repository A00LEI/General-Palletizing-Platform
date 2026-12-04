"""Robot field 24 is the confirmed pallet top before this carton, never the plan maximum."""
from copy import deepcopy
import pytest

from pallet_host.controller import MasterController
from pallet_host.manual_logistics import ManualLogisticsAdapter
from pallet_host.models import BoxSpec,DetectionResult,OrderPlan,Placement,StationContext
from pallet_host.persistence import JsonStateStore
from .test_light_plc import Rig
from .test_plc_controller import wait_for


def controller(tmp_path):
    c=MasterController(dict(auto_start_on_blocked=False,timeouts=dict(robot_seconds=999,vision_seconds=999)),
        JsonStateStore(tmp_path/'state.json'),ManualLogisticsAdapter())
    frames=[];c.set_senders(lambda _:True,lambda text:not frames.append(text),lambda _:True)
    c.connections['robot']=True
    return c,frames


def geometry():
    # Contract fixture: varied top Z proves max-prefix and pallet filtering; no geometry claim.
    boxes=[Placement(pallet,sequence,'A',(50,40,z,0,0,90),str(index),
                     (70,-20,z+100,0,0,90))
           for index,(pallet,sequence,z) in enumerate([(1,1,100.25),(1,2,80.5),(1,3,950.25),
                                                      (2,1,200.75),(2,2,150.5)])]
    return OrderPlan('ORDER','','','','',{'A':BoxSpec('A',100,80,60,5,12.75)},boxes,['A'],2)


def send(c,station,index):
    c._send_box_task_locked(station,DetectionResult(index,(1,2,3,180,0,0),100,80))


@pytest.mark.parametrize('sid',[1,2])
@pytest.mark.parametrize('cursor,expected',[(0,0),(1,100.25),(2,100.25),(3,0),(4,200.75)])
def test_height_is_max_confirmed_top_on_current_pallet(tmp_path,sid,cursor,expected):
    c,frames=controller(tmp_path);st=c.stations[sid];st.plan=geometry();st.cursor=cursor
    st.committed_ids={p.placement_id for p in st.plan.placements[:cursor]}
    try:
        send(c,st,cursor);fields=frames[-1].split(',')
        assert len(fields)==24 and float(fields[23])==expected
        assert list(map(float,fields[1:5]))==[100,80,60,12.75]
        assert list(map(float,fields[5:11]))==[1,2,3,180,0,0]
        assert tuple(map(float,fields[11:17]))==st.current_placement.effective_transition_pose
        assert tuple(map(float,fields[17:23]))==st.current_placement.pose
        assert st.cursor==cursor  # Sending must not commit a carton.
    finally:c.shutdown()


@pytest.mark.parametrize('sid',[1,2])
def test_restored_station_keeps_height_and_other_station_is_isolated(tmp_path,sid):
    c,frames=controller(tmp_path)
    try:
        st=c.stations[sid];st.plan=geometry();st.cursor=2
        st.committed_ids={p.placement_id for p in st.plan.placements[:2]}
        other=c.stations[3-sid];other.plan=geometry();other.cursor=3
        st=StationContext.from_dict(deepcopy(st.to_dict()));c.stations[sid]=st
        send(c,st,2)
        assert float(frames[-1].split(',')[23])==100.25
        assert st.cursor==2 and other.cursor==3
    finally:c.shutdown()


def test_prefetch_does_not_freeze_height_before_placed(tmp_path):
    r=Rig(tmp_path)
    try:
        r.detect();wait_for(lambda:len(r.robot)==1)
        first_z=r.c.stations[1].current_placement.pose[2]
        assert float(r.robot[0].split(',')[23])==0
        r.c.handle_robot_line('PICKED,1');wait_for(lambda:len(r.vision)==2)
        r.detect();assert len(r.robot)==1 and r.c.stations[1].cursor==0
        r.c.handle_robot_line('PLACED,1');wait_for(lambda:len(r.robot)==2)
        assert float(r.robot[1].split(',')[23])==first_z
        r.c.handle_robot_line('PLACED,1');assert r.c.stations[1].cursor==1
        assert float(r.robot[1].split(',')[23])==first_z
    finally:r.close()


def test_retry_after_first_commit_keeps_current_pallet_height(tmp_path):
    r=Rig(tmp_path,quantity=3);r.c.set_grip_link_reset(lambda cancelled:not cancelled())
    try:
        r.detect();wait_for(lambda:len(r.robot)==1)
        height=r.c.stations[1].current_placement.pose[2]
        r.c.handle_robot_line('PICKED,1');r.c.handle_robot_line('PLACED,1')
        wait_for(lambda:len(r.vision)>=2);r.detect();wait_for(lambda:len(r.robot)==2)
        assert float(r.robot[-1].split(',')[23])==height
        r.c.handle_robot_line('PICKED,1');r.c.handle_robot_line('PICK_FAILED,1,VACUUM_LOST')
        photos=len(r.vision);r.c.request_grip_retry(1,confirmed=True)
        wait_for(lambda:len(r.vision)>photos)
        r.c.handle_vision_line('1,15,25,35,0,0,0,100,80')
        wait_for(lambda:len(r.robot)==3)
        assert r.c.stations[1].cursor==1 and float(r.robot[-1].split(',')[23])==height
        r.c.handle_robot_line('PLACED,1');assert r.c.stations[1].cursor==1
        r.c.handle_robot_line('PICKED,1');r.c.handle_robot_line('PLACED,1')
        assert r.c.stations[1].cursor==2
    finally:r.close()
