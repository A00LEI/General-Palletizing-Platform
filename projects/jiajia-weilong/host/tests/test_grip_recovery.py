from copy import deepcopy
from threading import Event,Thread
import time
import pytest
from PySide6.QtWidgets import QApplication,QMessageBox

from pallet_host.controller import ControllerError
from pallet_host.light_workbench_ui import LightHostWorkbenchWindow
from pallet_host.models import StationState
from .test_light_plc import Rig,ROOT
from .test_plc_controller import wait_for
from .test_manual_workbench import wait_gui


def reset_hook(r):
    r.resets=[]
    def reset(cancelled):
        r.resets.append(True)
        return not cancelled()
    r.c.set_grip_link_reset(reset)


@pytest.fixture
def rig(tmp_path):
    r=Rig(tmp_path);reset_hook(r)
    try:yield r
    finally:r.close()


def sent(r):
    r.detect();wait_for(lambda:len(r.robot)==1)


def fail(r,after=False):
    sent(r)
    if after:
        r.c.handle_robot_line('PICKED,1')
        if len(r.c.stations[1].plan.placements)>1:wait_for(lambda:len(r.vision)==2)
    r.c.handle_robot_line('PICK_FAILED,1,VACUUM_LOST')


def retry(r):
    before=len(r.vision);r.c.request_grip_retry(1,confirmed=True)
    wait_for(lambda:len(r.vision)==before+1)
    assert r.vision[-1]=='d,1'


@pytest.mark.parametrize('after',[False,True])
def test_failure_preserves_plan_and_regrips_same_box_using_original_protocol(rig,after):
    r=rig;st=r.c.stations[1];plan=st.plan;fail(r,after)
    assert r.c.grip_blocked and st.cursor==0 and st.plan is plan
    before=(len(r.vision),len(r.robot))
    for line in ['PLACED,1','PICKED,1','PICK_FAILED,1,LATE','READY']:r.c.handle_robot_line(line)
    r.detect();assert (len(r.vision),len(r.robot))==before and st.cursor==0
    retry(r);assert st.cursor==0 and st.plan is plan and len(r.robot)==before[1]
    r.c.handle_robot_line('PLACED,1');assert st.cursor==0
    r.c.handle_vision_line('1,15,25,35,0,0,0,100,80')
    assert len(r.robot)==2 and all(len(line.split(','))==24 for line in r.robot)
    assert all(float(line.split(',')[23])==0 for line in r.robot)
    assert list(map(float,r.robot[-1].split(',')[5:8]))==[15,25,35]
    r.c.handle_robot_line('PLACED,1');assert st.cursor==0
    r.c.handle_robot_line('PICKED,1');assert not r.c.vision_operation # first retry does not prefetch
    r.c.handle_robot_line('PLACED,1');assert st.cursor==1
    r.c.handle_robot_line('PLACED,1');assert st.cursor==1


def test_confirmation_is_required_but_no_equipment_ack_is_required(rig):
    r=rig;fail(r)
    with pytest.raises(ControllerError):r.c.request_grip_retry(1)
    with pytest.raises(ControllerError):r.c.retry_alarm(1)
    with pytest.raises(ControllerError):r.c.recover_as_cleared(1)
    retry(r);assert not r.c.grip_blocked and r.resets==[True] and len(r.robot)==1


def test_reset_failure_does_not_send_photo_or_geometry(rig):
    r=rig;fail(r);before=(len(r.vision),len(r.robot))
    def broken(_):raise TimeoutError('peer offline')
    r.c.set_grip_link_reset(broken)
    with pytest.raises(ControllerError):r.c.request_grip_retry(1,confirmed=True)
    assert r.c.grip_view()['hold']['phase']=='REVIEW' and (len(r.vision),len(r.robot))==before
    reset_hook(r);retry(r)


def test_callbacks_while_resetting_and_repeated_click_do_not_advance(rig):
    r=rig;fail(r,True);entered=Event();finish=Event();errors=[]
    def reset(cancelled):entered.set();finish.wait(3);return not cancelled()
    r.c.set_grip_link_reset(reset)
    def work():
        try:r.c.request_grip_retry(1,confirmed=True)
        except Exception as exc:errors.append(exc)
    thread=Thread(target=work);thread.start();assert entered.wait(2)
    before=(len(r.vision),len(r.robot))
    try:
        with pytest.raises(ControllerError):r.c.request_grip_retry(1,confirmed=True)
        for line in ['PICKED,1','PLACED,1','RETRY_READY,1,old']:r.c.handle_robot_line(line)
        r.detect();assert r.c.stations[1].cursor==0 and (len(r.vision),len(r.robot))==before
    finally:finish.set();thread.join(3)
    assert not errors
    wait_for(lambda:len(r.vision)==before[0]+1)
    assert len(r.robot)==before[1]


def test_clear_cancels_reset_but_keeps_plc_and_never_revives_old_order(rig):
    r=rig;fail(r);entered=Event();finish=Event();errors=[]
    def reset(cancelled):entered.set();finish.wait(3);return not cancelled()
    r.c.set_grip_link_reset(reset)
    def work():
        try:r.c.request_grip_retry(1,confirmed=True)
        except ControllerError as exc:errors.append(str(exc))
    thread=Thread(target=work);thread.start();assert entered.wait(2)
    plc=r.c.plc_service;connections=dict(r.c.connections);before=len(r.vision)
    r.c.abandon_all_tasks(confirmed=True);finish.set();thread.join(3)
    assert not r.c.jobs and r.c.dispatch_stopped and r.c.plc_service is plc and r.c.connections==connections
    assert len(r.vision)==before and not r.c.grip_blocked


def test_r1_guard_and_wait_ack_migrate_without_echo_ids(rig):
    r=rig;fail(r,True);saved=r.c._snapshot_locked()
    saved['grip_recovery']=dict(guarded=True,hold=dict(station=1,order_id=r.c.stations[1].plan.task_id,
        index=0,phase='WAIT_ACK',nonce='old'),tasks={})
    r.c._load_grip(saved)
    assert r.c.grip_view()['mode']=='host_only' and not r.c.grip_view()['guarded']
    assert r.c.grip_view()['hold']['phase']=='REVIEW'
    retry(r);r.c.handle_vision_line('1,15,25,35,0,0,0,100,80')
    assert len(r.robot)==2 and len(r.robot[-1].split(','))==24


def test_retired_r1_task_intent_requires_review_instead_of_auto_resume(rig):
    r=rig;sent(r);st=r.c.stations[1]
    r.c._load_grip(dict(grip_recovery=dict(guarded=True,hold={},tasks={'1':dict(station=1,
        order_id=st.plan.task_id,index=0,token='old',phase='sent')})))
    assert r.c.grip_blocked and st.cursor==0


def test_old_extended_messages_do_not_consume_original_request(rig):
    r=rig;fail(r);retry(r);op=deepcopy(r.c.vision_operation)
    r.c.handle_vision_line('1,999,999,999,0,0,0,100,80,old')
    for line in ['RETRY_READY,1,old','TASK_CONTEXT,1,old','PICKED,1,old','PLACED,1,old']:r.c.handle_robot_line(line)
    assert r.c.vision_operation==op and r.c.stations[1].cursor==0


def test_confirmed_placed_is_manual_and_does_not_need_ready(rig):
    r=rig;fail(r,True);r.c.recover_as_placed(1)
    assert r.c.stations[1].cursor==1 and r.resets==[True]
    r.c.handle_robot_line('PLACED,1');assert r.c.stations[1].cursor==1


def test_failed_persistence_never_resets_links_or_sends(rig,monkeypatch):
    r=rig;fail(r);before=(len(r.vision),len(r.robot))
    def broken(_):raise OSError('disk full')
    monkeypatch.setattr(r.c.store,'save',broken)
    with pytest.raises(OSError):r.c.request_grip_retry(1,confirmed=True)
    assert not r.resets and r.c.grip_blocked and (len(r.vision),len(r.robot))==before


def test_no_robot_attempt_cannot_be_manually_counted_as_placed(rig):
    r=rig
    with r.c.lock:r.c._hold_grip_locked(r.c.stations[1],'人工核对视觉异常')
    with pytest.raises(ControllerError):r.c.recover_as_placed(1)
    assert not r.resets and r.c.stations[1].cursor==0


def test_restart_requires_manual_review_and_original_protocol(rig):
    from .test_abandon_tasks import controller
    r=rig;fail(r,True);directory=r.c.store.path.parent;r.close();other=controller(directory)
    try:
        assert other.grip_blocked and other.grip_view()['hold']['phase']=='REVIEW'
        assert not other.grip_view()['guarded'] and other.stations[1].cursor==0
        other.handle_robot_line('PLACED,1');assert other.stations[1].cursor==0
    finally:other.shutdown()


def test_robot_timeout_requires_manual_retry(rig):
    r=rig;sent(r);r.c._on_robot_timeout(r.c._robot_timer_token,1,'unused','等待PICKED')
    assert r.c.grip_blocked and len(r.robot)==1 and len(r.vision)==1


def test_hold_blocks_other_station_and_agv(rig):
    from .test_plc_controller import plan
    r=rig;st=r.c.stations[2];st.plan=plan(r.c.store.path.parent,sku='B')
    st.source_spec='B';st.source_ready=True;st.output_pallet=1;st.output_ready=True;st.state=StationState.READY
    fail(r);before=(len(r.vision),len(r.robot))
    with r.c.lock:r.c._pump_locked()
    assert (len(r.vision),len(r.robot))==before
    with pytest.raises(ControllerError):r.c.check_rcs_withdrawal(2,'output')
    with pytest.raises(ControllerError):r.c.request_grip_retry(2,confirmed=True)
    assert not r.c.rcs_auto_return_allowed({})


def test_wrong_station_idle_failure_does_not_invalidate_current_attempt(rig):
    r=rig;sent(r);r.c.handle_robot_line('PICK_FAILED,2,old')
    assert not r.c.grip_blocked and r.c.stations[1].pending_pick


def test_geometry_send_failure_remains_held(rig):
    r=rig;fail(r);retry(r);r.c.robot_sender=lambda _:False
    r.c.handle_vision_line('1,15,25,35,0,0,0,100,80')
    assert r.c.grip_blocked and r.c.stations[1].cursor==0


def test_only_new_picked_then_placed_produces_order_returns(tmp_path):
    from .rcs_auto_fixture import AutoRcsServer,configure
    from pallet_host.rcs_service import RcsService
    server=AutoRcsServer();s=RcsService(tmp_path/'rcs');directory=tmp_path/'rig';directory.mkdir()
    r=Rig(directory,quantity=1,auto_ready=False);reset_hook(r);r.c.attach_rcs(s);configure(s,server,production=True);s.auto.start(positions_checked=True)
    try:
        r.c.rcs_bridge.retry_pending();wait_for(lambda:r.vision);fail(r,True)
        for line in ['PLACED,1','PICKED,1']:r.c.handle_robot_line(line)
        time.sleep(.2);assert not [j for j in s.jobs.values() if j['kind']=='RETURN']
        retry(r);r.c.handle_robot_line('PLACED,1');r.detect();r.c.handle_robot_line('PLACED,1')
        assert not [j for j in s.jobs.values() if j['kind']=='RETURN']
        r.c.handle_robot_line('PICKED,1');r.c.handle_robot_line('PLACED,1')
        wait_for(lambda:len([j for j in s.jobs.values() if j['kind']=='RETURN' and j['state']=='ACCEPTED'])==2)
        r.c.handle_robot_line('PLACED,1');assert len([j for j in s.jobs.values() if j['kind']=='RETURN'])==2
    finally:r.close();server.close()


def test_ui_cancel_sends_nothing_confirm_runs_host_only_reset(rig,tmp_path,monkeypatch):
    r=rig;app=QApplication.instance() or QApplication([])
    w=LightHostWorkbenchWindow(r.c,r.c.config,root=ROOT,workdir=tmp_path,auto_prepare=False)
    r.c.set_senders(lambda line:not r.vision.append(line),lambda line:not r.robot.append(line),lambda _:True);reset_hook(r)
    try:
        fail(r);before=(len(r.vision),len(r.robot))
        monkeypatch.setattr(QMessageBox,'question',lambda *a,**k:QMessageBox.No)
        w._reidentify_current(1);assert (len(r.vision),len(r.robot))==before and not r.resets
        monkeypatch.setattr(QMessageBox,'question',lambda *a,**k:QMessageBox.Yes)
        w._reidentify_current(1);wait_gui(lambda:not w._busy and len(r.vision)>before[0])
        assert r.resets==[True] and r.vision[-1]=='d,1' and len(r.robot)==before[1]
    finally:w.close()
