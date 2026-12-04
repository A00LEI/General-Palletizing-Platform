"""Local reset must retire requests, preserve configuration and invalidate resources."""
from copy import deepcopy
import json
from threading import Event

import pytest
from PySide6.QtWidgets import QApplication,QMessageBox
from pallet_host.rcs_service import RcsService
from pallet_host.persistence import JsonStateStore,StateStoreError
from pallet_host.controller import ControllerError
from pallet_host.light_workbench_ui import LightHostWorkbenchWindow
from .test_rcs import rcs,ready,drain,wait
from .test_abandon_tasks import controller,ROOT
from .test_manual_workbench import wait_gui
from .test_rcs_supply import prepare_rig


def test_reset_archives_exact_bytes_and_releases_all_four_positions(rcs,tmp_path):
    s,requests,_,_=rcs;ready(s)
    for sid,pos,carrier in [(1,'source','001768'),(1,'output','000008'),(2,'source','000009'),(2,'output','000010')]:
        s.register_existing(sid,pos,carrier,confirmed=True)
    s.query('001768');drain(s)
    cfg=s.config_store.path.read_bytes();raw=s.task_store.path.read_bytes();count=len(requests)
    with pytest.raises(ValueError):s.clear_local_ledger()
    archive=s.clear_local_ledger(confirmed=True)
    assert (archive/'rcs_tasks.original.json').read_bytes()==raw
    assert len(json.loads((archive/'snapshot.json').read_text(encoding='utf8'))['ledger']['jobs'])==4
    assert not s.jobs and not s.positions and not s.empty_stock and not s.last_response
    assert s.online.is_set() and not s.write_enabled.is_set() and len(requests)==count
    assert s.config_store.path.read_bytes()==cfg
    assert json.loads(s.task_store.path.read_text(encoding='utf8'))==dict(version=3,jobs={},positions={},empty_stock={})
    task=s.register_existing(2,'output','001768',confirmed=True)
    assert s.jobs[task]['physical']=='AT_OUTPUT' and len(requests)==count
    s.close();other=RcsService(tmp_path)
    try:
        assert not other.startup_error and list(other.jobs)==[task]
        assert other.jobs[task]['needs_review'] and not other.online.is_set()
    finally:other.close()


@pytest.mark.parametrize('action',['DELIVERY','QUERY','CONTINUE','RETURN'])
@pytest.mark.parametrize('reject',[False,True])
def test_reset_during_real_http_archives_late_response_and_drops_queued_requests(rcs,action,reject):
    s,requests,mode,_=rcs;ready(s)
    if action in {'CONTINUE','RETURN'}:
        first=s.prepare(1,'A');drain(s)
        if action=='RETURN':s.record_arrived(first,confirmed=True)
    mode.update(entered=Event(),release=Event(),code='REJECTED' if reject else 'SUCCESS')
    if action=='DELIVERY':s.prepare(1,'A')
    elif action=='QUERY':s.query('001768')
    elif action=='CONTINUE':s.continue_delivery(first,confirmed=True)
    else:
        returned=s.request_return(1,'A');s.retry(returned,confirmed=True)
    assert mode['entered'].wait(2)
    s.query('000009')  # Must never reach the server after reset.
    count=len(requests);archive=s.clear_local_ledger(confirmed=True)
    mode['release'].set();drain(s)
    assert len(requests)==count and not s.jobs and not s.positions and not s.last_response and not s.error
    result=json.loads((archive/'late_responses.ndjson').read_text(encoding='utf8').strip())
    assert result['action']==action and bool(result['error'])==reject
    assert s.thread.is_alive()
    mode.update(entered=None,release=None,code='SUCCESS');s.allow_writes(True)
    new=s.prepare(1,carrier='001768',manual=True);drain(s)
    assert s.jobs[new]['state']=='ACCEPTED' and len(s.jobs)==1 and len(requests)==count+1


@pytest.mark.parametrize('failure',['archive','ledger'])
def test_reset_disk_failure_keeps_old_ledger_and_config(rcs,monkeypatch,failure):
    s,_,_,_=rcs;s.prepare(1,'A');raw=s.task_store.path.read_bytes();cfg=s.config_store.path.read_bytes()
    original=JsonStateStore.save
    def fail(store,value):
        if (failure=='archive' and store.path.name=='snapshot.json') or (failure=='ledger' and store.path==s.task_store.path):
            raise StateStoreError('test disk failure')
        return original(store,value)
    monkeypatch.setattr(JsonStateStore,'save',fail)
    with pytest.raises(StateStoreError):s.clear_local_ledger(confirmed=True)
    assert len(s.jobs)==1 and s.task_store.path.read_bytes()==raw and s.config_store.path.read_bytes()==cfg


def test_reset_invalidates_production_without_discarding_order_and_can_rebind(rcs,tmp_path):
    s,requests,_,_=rcs;rig=prepare_rig(rcs,tmp_path,output=True);c=rig.c;st=c.stations[1]
    try:
        for j in list(s.jobs.values()):s.record_arrived(j['id'],confirmed=True)
        c.mark_source_ready(1)  # Output not yet released, no photo.
        original=st.plan;cursor=st.cursor;connections=deepcopy(c.connections);count=len(requests)
        archive=c.clear_local_rcs_ledger(confirmed=True)
        assert archive.exists() and not s.jobs and st.plan is original and st.cursor==cursor
        assert not st.source_ready and not st.output_ready and not rig.vision and not rig.robot
        assert c.connections==connections and c.plc_service.thread.is_alive() and len(requests)==count
        # Turning off RCS automatic supply cannot bypass reset reconciliation.
        cfg=deepcopy(s.config);cfg.update(auto_prepare=False,auto_output=False);s.save_config(cfg)
        with pytest.raises(ControllerError,match='登记'):c.mark_source_ready(1)
        with pytest.raises(ControllerError):c.rcs_bridge.check_execution(1)
        with pytest.raises(ControllerError):c.rcs_bridge.request(1,'source')
        for pos,carrier in [('source','001768'),('output','000008')]:
            reg=s.register_existing(1,pos,carrier,confirmed=True);c.rcs_bridge.bind_selected(reg)
            assert not c.rcs_resource_needs_reconcile(1,pos)
        c.mark_source_ready(1);c.mark_output_ready(1);wait(lambda:rig.vision)
        rig.detect();wait(lambda:rig.robot)
        c.handle_robot_line('PICKED,1');assert st.cursor==cursor
        c.handle_robot_line('PLACED,1');assert st.cursor==cursor+1
        assert len(requests)==count  # Registering existing frames never sends delivery.
    finally:rig.close()


def test_reset_reconciliation_survives_controller_restart(rcs,tmp_path):
    rig=prepare_rig(rcs,tmp_path,output=True);c=rig.c;store=c.store.path
    c.clear_local_rcs_ledger(confirmed=True);rig.close()
    other=controller(store.parent)
    try:
        assert other.rcs_resource_needs_reconcile(1,'source') and other.rcs_resource_needs_reconcile(1,'output')
        assert other.stations[1].cursor==0
    finally:other.shutdown()


def test_reset_during_robot_cycle_preserves_placed_and_prevents_new_tasks(rcs,tmp_path):
    s,requests,_,_=rcs;rig=prepare_rig(rcs,tmp_path,output=True);c=rig.c;st=c.stations[1]
    try:
        for j in list(s.jobs.values()):s.record_arrived(j['id'],confirmed=True)
        rig.resources_ready();wait(lambda:rig.vision);rig.detect();wait(lambda:rig.robot)
        c.handle_robot_line('PICKED,1');inflight=st.inflight_index;count=len(requests)
        c.clear_local_rcs_ledger(confirmed=True)
        assert st.inflight_index==inflight and st.cursor==0
        c.handle_robot_line('PLACED,1');assert st.cursor==1
        c.handle_robot_line('PLACED,1');assert st.cursor==1
        assert len(rig.robot)==1 and len(requests)==count and not s.jobs
    finally:rig.close()


@pytest.mark.parametrize('accept',[False,True])
def test_page_reset_confirmation_and_new_registration(rcs,tmp_path,monkeypatch,accept):
    s,requests,_,_=rcs;app=QApplication.instance() or QApplication([]);c=controller(tmp_path/'c');c.attach_rcs(s)
    task=s.register_existing(1,'source','001768',confirmed=True);raw=s.task_store.path.read_bytes()
    w=LightHostWorkbenchWindow(c,c.config,root=ROOT,workdir=tmp_path/'gui',auto_prepare=False)
    try:
        page=w.rcs_page;page.select_task(task)
        monkeypatch.setattr(QMessageBox,'question',lambda *a,**k:QMessageBox.Yes if accept else QMessageBox.No)
        page.clear_ledger_button.click()
        if not accept:
            assert s.task_store.path.read_bytes()==raw and task in s.jobs
        else:
            wait_gui(lambda:page.clear_ledger_button.isEnabled() and not s.jobs)
            assert page.ledger.rowCount()==0 and not page.carrier.text() and not page.sku.text()
            assert '归档' in page.notice.text() and not requests
            page.station.setCurrentIndex(1);page.position.setCurrentIndex(1);page.carrier.setText('001768')
            reg=page.register();assert s.jobs[reg]['physical']=='AT_OUTPUT'
            w.resize(1460,1000);w.tabs.setCurrentWidget(page);w.show();app.processEvents()
            from PySide6.QtWidgets import QScrollArea
            scroll=page.findChild(QScrollArea);scroll.verticalScrollBar().setValue(scroll.verticalScrollBar().maximum())
            app.processEvents();assert page.grab().save(str(tmp_path/'rcs_reset.png'))
    finally:w.close()
