"""Software dispatch stop has priority over GUI work, I/O and plan admission."""
import json
import time
from threading import Event,Thread

import pytest
from PySide6.QtWidgets import QApplication,QMessageBox

from pallet_host.controller import ControllerError
from pallet_host.light_workbench_ui import LightHostWorkbenchWindow
from pallet_host.persistence import JsonStateStore,StateStoreError
from pallet_host.workbench_network import ManualEndpoint
from .test_abandon_tasks import controller,saved_task,ROOT
from .test_light_plc import Rig
from .test_manual_workbench import wait_gui
from .plc_fixture import wait_for


def test_stop_latch_does_not_wait_for_controller_lock_and_blocks_senders(tmp_path):
    c=controller(tmp_path)
    locked,release=Event(),Event()
    def hold():
        with c.lock:
            locked.set();release.wait(5)
    thread=Thread(target=hold);thread.start()
    assert locked.wait(2)
    sent=[]
    # set_senders also takes the controller lock, so install after releasing this probe.
    try:
        started=time.monotonic()
        c.request_dispatch_stop()
        assert c.dispatch_stopped and not release.is_set()
        assert time.monotonic()-started<.5
    finally:
        release.set();thread.join()
    try:
        c.set_senders(lambda x:sent.append(('vision',x)) or True,
                      lambda x:sent.append(('robot',x)) or True,
                      lambda x:sent.append(('algorithm',x)) or True)
        assert not c.vision_sender('d,1') and not c.robot_sender('1,...')
        assert not c.algorithm_sender(json.dumps(dict(type='submit_plan')))
        assert c.algorithm_sender(json.dumps(dict(type='cancel_task',task_id='old')))
        assert len(sent)==1 and sent[0][0]=='algorithm'
    finally:c.shutdown()


def test_plc_stop_during_dimension_write_never_commits_trigger_or_photographs(tmp_path):
    rig=Rig(tmp_path,auto_ready=False)
    entered,release=Event(),Event()
    original=rig.transport.write_values
    def blocking_write(values):
        original(values)
        if 'target_length' in values:
            entered.set();release.wait(5)
    rig.transport.write_values=blocking_write
    try:
        rig.resources_ready()
        assert entered.wait(2)
        pending=rig.c._target_pending
        rig.c.request_dispatch_stop()
        assert rig.c.plc_service.write_inhibit.is_set()
        assert not rig.c.plc_service.stop_event.is_set()
        release.set()
        wait_for(lambda:rig.c.plc_service.queue.empty())
        time.sleep(.05)
        assert rig.c.plc_service.thread.is_alive()
        assert rig.c._target_pending is pending
        assert not any('tool_request_seq' in value for value in rig.transport.writes)
        assert not rig.vision and not rig.robot
        rig.c.settle_dispatch_stop()
        rig.c.set_connection('robot',False)
        rig.c.set_connection('vision',False)
        archive=rig.c.abandon_all_tasks(confirmed=True)
        assert json.loads(archive.read_text(encoding='utf8'))['snapshot']['plc']['target_pending']
        assert rig.c.configuration_idle() and rig.c.dispatch_stopped
    finally:
        release.set();rig.close()


@pytest.mark.parametrize('already_picked',[False,True])
def test_late_receipts_and_detection_are_only_recorded_after_stop(tmp_path,already_picked):
    rig=Rig(tmp_path,quantity=2)
    try:
        rig.detect();wait_for(lambda:len(rig.robot)==1)
        if already_picked:
            rig.c.handle_robot_line('PICKED,1')
        rig.c.request_dispatch_stop()
        station=rig.c.stations[1]
        before=station.to_dict()
        messages=(len(rig.vision),len(rig.robot))
        for line in ('PICKED,1','PLACED,1','PICK_FAILED,1','PLACE_FAILED,1','READY'):
            rig.c.handle_robot_line(line)
        rig.detect()
        assert station.to_dict()==before
        assert (len(rig.vision),len(rig.robot))==messages
        assert len(rig.c._stopped_feedback)==6
        with pytest.raises(ControllerError,match='调度已停止'):
            rig.c.resume_after_restart(1)
    finally:rig.close()


@pytest.mark.parametrize('raise_error',[False,True])
def test_busy_gui_click_stops_immediately_and_discards_old_job_completion(tmp_path,monkeypatch,raise_error):
    QApplication.instance() or QApplication([])
    c,_=saved_task(tmp_path)
    w=LightHostWorkbenchWindow(c,{},root=ROOT,workdir=tmp_path,auto_prepare=False)
    entered,release=Event(),Event()
    success=[];errors=[];questions=[]
    def work():
        entered.set();release.wait(5)
        if raise_error:raise ValueError('old operation failed')
        return 'old operation succeeded'
    def question(*args):
        assert c.dispatch_stopped
        questions.append(args)
        return QMessageBox.No
    monkeypatch.setattr(QMessageBox,'question',question)
    monkeypatch.setattr(w,'show_error',lambda message:errors.append(message))
    try:
        w.job(work,lambda value:success.append(value))
        assert entered.wait(2) and w._busy
        w._clear_state()
        assert c.dispatch_stopped and w._stop_jobs
        assert not w.dispatch_stop_label.isHidden() and 'Host调度已停止' in w.dispatch_stop_label.text()
        assert not c.vision_sender('d,1')
        # Cleanup may wait for old file/network I/O, but dispatch is already latched.
        assert not questions
        release.set()
        wait_gui(lambda:not w._stop_jobs and not w._jobs)
        assert questions and not success and not errors
        assert c.stations[1].plan is not None and not c.configuration_idle()
        assert '保持停止' in w.order_notice.text()
        assert not w.dispatch_stop_label.isHidden()
    finally:
        release.set();wait_gui(lambda:not w._stop_jobs and not w._jobs);w.close()


def test_archive_failure_stays_stopped_across_restart_and_retry_can_clear(tmp_path,monkeypatch):
    QApplication.instance() or QApplication([])
    c,_=saved_task(tmp_path)
    w=LightHostWorkbenchWindow(c,{},root=ROOT,workdir=tmp_path,auto_prepare=False)
    monkeypatch.setattr(QMessageBox,'question',lambda *args:QMessageBox.Yes)
    original=JsonStateStore.save
    fail=[True]
    def save(store,value):
        if fail[0] and store.path.parent.name=='abandoned_tasks':
            raise StateStoreError('disk denied')
        return original(store,value)
    monkeypatch.setattr(JsonStateStore,'save',save)
    before=c.stations[1].to_dict()
    try:
        w._clear_state();wait_gui(lambda:not w._stop_jobs)
        assert c.dispatch_stopped and c.stations[1].to_dict()==before
        assert '清理未完成' in w.order_notice.text()
        restored=controller(tmp_path)
        try:
            assert restored.dispatch_stopped and not restored.configuration_idle()
            with pytest.raises(ControllerError):restored.recover_as_cleared(1)
        finally:restored.shutdown()
        fail[0]=False
        w._clear_state();wait_gui(lambda:not w._stop_jobs)
        assert c.dispatch_stopped and c.configuration_idle()
        assert c._tool_seq==29 and c._last_scan['seq']==18
        assert not c.jobs and not c._pending_pallet_plans
    finally:w.close()


def test_state_save_failure_also_cannot_release_stop_or_start_an_order(tmp_path,monkeypatch):
    c,_=saved_task(tmp_path)
    c.settle_dispatch_stop()
    original=JsonStateStore.save
    archived=[]
    def save(store,value):
        if store.path.parent.name=='abandoned_tasks':
            archived.append(store.path)
            return original(store,value)
        raise StateStoreError('state write failed')
    monkeypatch.setattr(JsonStateStore,'save',save)
    try:
        with pytest.raises(StateStoreError):c.abandon_all_tasks(confirmed=True)
        assert c.dispatch_stopped and not c.configuration_idle()
        assert archived and archived[0].is_file()
        assert JsonStateStore(archived[0]).load()['snapshot']['stations']['1']['pending_pick']
    finally:
        monkeypatch.setattr(JsonStateStore,'save',original);c.shutdown()


def test_old_tcp_session_cannot_report_after_stop_or_new_connection(monkeypatch):
    import pallet_host.workbench_network as network
    clients=[];incoming=[];statuses=[]
    class Client:
        connected=True
        def __init__(self,name,host,port,receive,status,**kwargs):
            self.receive,self.status=receive,status;clients.append(self)
        def start(self):pass
        def stop(self):pass
    monkeypatch.setattr(network,'ReconnectingLineClient',Client)
    endpoint=ManualEndpoint('robot',incoming.append,lambda *args:statuses.append(args),lambda *args:None)
    options=dict(host='127.0.0.1',port=1,send_terminator=';',receive_terminator=';',reconnect=True)
    endpoint.connect(options)
    first=clients[-1]
    endpoint.stop()
    endpoint.connect(options)
    first.receive('PLACED,1');first.status('robot',False,'late old disconnect')
    assert not incoming and not any('late old' in str(item) for item in statuses)
    clients[-1].receive('READY')
    assert incoming==['READY']
    endpoint.stop()
