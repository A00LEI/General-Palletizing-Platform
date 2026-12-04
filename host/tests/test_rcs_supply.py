"""No-SKU logistics, explicit production binding and genuine empty-pallet supply."""
from copy import deepcopy
import json
from pathlib import Path
import pytest
from PySide6.QtWidgets import QApplication,QMessageBox
from pallet_host.light_workbench_ui import LightHostWorkbenchWindow
from pallet_host.rcs_service import RcsService
from pallet_host.controller import ControllerError
from .test_rcs import rcs,ready,drain,wait
from .test_abandon_tasks import controller,ROOT
from .test_light_plc import Rig


@pytest.mark.parametrize('station,position,site',[(1,'source','SIM002'),(1,'output','SIM001'),(2,'source','SIM004'),(2,'output','SIM003')])
def test_manual_four_positions_no_sku_with_old_production_state(rcs,tmp_path,monkeypatch,station,position,site):
    s,requests,_,_=rcs;ready(s);app=QApplication.instance() or QApplication([])
    c=controller(tmp_path/'production');c.attach_rcs(s)
    c.stations[station].requested_source_spec='OLD-ORDER-SKU'
    c.stations[station].source_spec='OLD-CACHED-SKU'  # Not ready or in use.
    before={k:st.to_dict() for k,st in c.stations.items()};sent=[]
    c.set_senders(lambda x:sent.append(x),lambda x:sent.append(x),lambda x:sent.append(x))
    w=LightHostWorkbenchWindow(c,c.config,root=ROOT,workdir=tmp_path/'gui',auto_prepare=False)
    try:
        monkeypatch.setattr(QMessageBox,'question',lambda *a,**k:QMessageBox.Yes)
        page=w.rcs_page;page.station.setCurrentIndex(station-1);page.position.setCurrentIndex(position=='output')
        page.carrier.setText('001768');page.sku.clear();task=page.prepare();drain(s)
        assert requests[-1]['body']['targetRoute'][1]['code']==site
        assert s.jobs[task]['origin']=='manual' and s.jobs[task]['binding'] is None
        page.continue_task();drain(s);page.arrived()
        assert s.jobs[task]['physical']==s.at_position(position)
        assert {k:st.to_dict() for k,st in c.stations.items()}==before and not sent
        page.return_task();drain(s);withdraw=page.selected()['id'];page.departed();page.finish()
        assert s.jobs[withdraw]['physical']=='RELEASED' and len(requests)==3
        assert {k:st.to_dict() for k,st in c.stations.items()}==before and not sent
    finally:w.close()


def test_two_roles_have_independent_pending_and_continue(rcs):
    s,requests,_,_=rcs;ready(s)
    a=s.prepare(1,carrier='001768',manual=True)
    b=s.prepare(1,carrier='000008',position='output',manual=True);drain(s)
    s.continue_delivery(a,confirmed=True,manual=True);drain(s);s.record_arrived(a,confirmed=True)
    s.continue_delivery(b,confirmed=True,manual=True);drain(s);s.record_arrived(b,confirmed=True)
    assert s.jobs[a]['physical']=='AT_SOURCE' and s.jobs[b]['physical']=='AT_OUTPUT'
    with pytest.raises(ValueError):s.prepare(2,carrier='001768',manual=True)
    assert len(requests)==4


def test_manual_delivery_continue_and_return_while_production_stopped(rcs):
    s,requests,_,_=rcs;ready(s);s.suspend_writes()
    task=s.prepare(2,carrier='001768',position='output',manual=True);drain(s)
    s.continue_delivery(task,confirmed=True,manual=True);drain(s);s.record_arrived(task,confirmed=True)
    ret=s.request_return(2,carrier='001768',position='output');s.retry(ret,confirmed=True,manual=True);drain(s)
    assert s.paused.is_set() and len(requests)==3


def test_stock_requires_explicit_replenishment_and_no_busy_reset(rcs):
    s,_,_,_=rcs
    cfg=deepcopy(s.config);cfg['empty_carriers']=['000008'];s.save_config(cfg)
    assert s.empty_stock.get('000008') is None
    with pytest.raises(ValueError,match='空托盘'):s.prepare(1,position='output')
    s.mark_empty_ready('000008',confirmed=True)
    task=s.prepare(1,position='output')
    assert s.jobs[task]['carrier']=='000008' and s.empty_stock['000008']=='reserved'
    with pytest.raises(ValueError,match='占用'):s.mark_empty_ready('000008',confirmed=True)
    s.record_arrived(task,confirmed=True);s.record_departed(task,confirmed=True);s.finish(task,confirmed=True)
    assert s.empty_stock['000008']=='needs_replenish'
    with pytest.raises(ValueError,match='空托盘'):s.prepare(1,position='output')
    s.mark_empty_ready('000008',confirmed=True);new=s.prepare(1,position='output');assert new!=task
    s.finish(task,confirmed=True);assert s.empty_stock['000008']=='reserved'


def prepare_rig(rcs,tmp_path,*,output=False):
    s=rcs[0];cfg=deepcopy(s.config);cfg.update(auto_prepare=True,auto_output=output,empty_carriers=['000008'],
        finished_return_type='SIM001',finished_return_zone='TEST_FINISHED');s.save_config(cfg)
    s.mark_empty_ready('000008',confirmed=True);ready(s)
    directory=tmp_path/'production';directory.mkdir()
    rig=Rig(directory,auto_ready=False);rig.c.attach_rcs(s)
    rig.c.rcs_bridge.retry_pending();drain(s)
    return rig


def test_real_http_two_resource_production_and_finished_withdrawal(rcs,tmp_path):
    s,requests,_,_=rcs;rig=prepare_rig(rcs,tmp_path,output=True);c=rig.c;st=c.stations[1]
    try:
        jobs=[j for j in s.jobs.values() if j['kind']=='DELIVERY'];assert len(jobs)==2
        src=next(j for j in jobs if j['position']=='source');out=next(j for j in jobs if j['position']=='output')
        assert out['sku']=='' and out['binding']['pallet_no']==1 and out['site']=='SIM001'
        assert src['site']=='SIM002' and src['binding']['sku']=='A'
        assert not s.config['auto_prefetch']  # Both current resources still requested.
        for job in jobs:
            s.continue_delivery(job['id'],confirmed=True);drain(s);s.record_arrived(job['id'],confirmed=True)
        assert not st.source_ready and not st.output_ready and not rig.vision
        c.mark_source_ready(1);assert not rig.vision
        c.mark_output_ready(1);wait(lambda:rig.vision)
        for n in range(2):
            rig.detect();wait(lambda:len(rig.robot)>n)
            assert len(rig.robot[-1].rstrip(';').split(','))==24
            c.handle_robot_line('PICKED,1');assert st.cursor==n
            c.handle_robot_line('PLACED,1');assert st.cursor==n+1
            if n==0:wait(lambda:len(rig.vision)==2)
        returns=[j for j in s.jobs.values() if j['kind']=='RETURN'];assert len(returns)==2
        assert next(j for j in returns if j['position']=='output')['destination']=='TEST_FINISHED'
        assert len([r for r in requests if r['body'].get('taskType')=='SIM002'])==2  # One empty frame per pallet.
        for job in returns:s.retry(job['id'],confirmed=True,manual=True)
        drain(s);c.mark_source_cleared(1);c.mark_output_cleared(1)
        for job in returns:s.finish(job['id'],confirmed=True)
        assert s.empty_stock['000008']=='needs_replenish'
        (tmp_path/'dual_resource_http.json').write_text(json.dumps(requests,indent=2),encoding='utf8')
    finally:rig.close()


@pytest.mark.parametrize('sku',['','A','WRONG'])
def test_manual_existing_carrier_needs_explicit_binding_and_keeps_sku_validation(rcs,tmp_path,sku):
    from .test_plc_controller import plan
    from pallet_host.models import StationState
    s,_,_,_=rcs;c=controller(tmp_path/'c');c.attach_rcs(s)
    tmp=tmp_path/'plans';tmp.mkdir();c.stations[1].plan=plan(tmp,1)
    c.stations[1].state=StationState.WAIT_RESOURCES;c.stations[1].requested_source_spec='A'
    task=s.register_existing(1,'source','001768',sku,confirmed=True)
    try:
        with pytest.raises(ControllerError,match='关联'):c.mark_source_ready(1)
        if sku=='WRONG':
            with pytest.raises(ValueError,match='SKU'):c.rcs_bridge.bind_selected(task)
            assert not c.stations[1].source_ready
        else:
            c.rcs_bridge.bind_selected(task);assert not c.stations[1].source_ready
            assert s.jobs[task]['sku']==sku and s.jobs[task]['binding']['sku']=='A'
            c.mark_source_ready(1);assert c.stations[1].source_ready
    finally:c.shutdown()


@pytest.mark.parametrize('sku',['','A'])
def test_auto_request_does_not_duplicate_manual_already_at_position(rcs,tmp_path,sku):
    from .test_plc_controller import plan
    from pallet_host.models import StationState
    s,requests,_,_=rcs;cfg=deepcopy(s.config);cfg['auto_prepare']=True;s.save_config(cfg);ready(s)
    task=s.prepare(1,sku,carrier='001768',manual=True);drain(s);s.record_arrived(task,confirmed=True)
    c=controller(tmp_path/'c');c.attach_rcs(s);directory=tmp_path/'plan';directory.mkdir()
    c.stations[1].plan=plan(directory,1);c.stations[1].state=StationState.WAIT_RESOURCES
    try:
        with c.lock:c._sync_resources_locked(c.stations[1])
        drain(s);assert len(requests)==1
        c.rcs_bridge.bind_selected(task);c.mark_source_ready(1)
        assert len(requests)==1 and c.stations[1].source_ready
    finally:c.shutdown()


def test_legacy_delivery_not_silently_bound_by_same_sku(rcs,tmp_path):
    s,_,_,_=rcs;task=s.prepare(1,'A');s.close()
    path=tmp_path/'rcs_tasks.json';data=json.loads(path.read_text(encoding='utf8'));data['version']=2
    data['jobs'][task]['origin']='delivery';data['jobs'][task].pop('binding',None)
    path.write_text(json.dumps(data),encoding='utf8');raw=path.read_bytes();other=RcsService(tmp_path)
    try:
        assert not other.startup_error and other.jobs[task]['origin']=='legacy'
        assert other.jobs[task]['binding'] is None and other.jobs[task]['needs_review']
        assert path.read_bytes()==raw
        other.review(task,confirmed=True)
        assert (tmp_path/'rcs_tasks.v2.before_rcs_p3.json').read_bytes()==raw
    finally:other.close()


def test_linked_resource_departure_blocks_work_without_committing(rcs,tmp_path):
    s,_,_,_=rcs;rig=prepare_rig(rcs,tmp_path,output=True);c=rig.c
    try:
        for j in list(s.jobs.values()):s.record_arrived(j['id'],confirmed=True)
        c.mark_source_ready(1);c.mark_output_ready(1);wait(lambda:rig.vision)
        out=next(j for j in s.jobs.values() if j['position']=='output')
        s.record_departed(out['id'],confirmed=True);c.rcs_bridge.logistics_departed(out['id'])
        assert c.stations[1].cursor==0 and not c.stations[1].output_ready
        assert c.stations[1].alarm['code']=='RCS_RESOURCE_LEFT'
        rig.detect();assert not rig.robot
    finally:rig.close()


def test_missing_finished_destination_not_guessed(rcs,tmp_path):
    s,requests,_,_=rcs;cfg=deepcopy(s.config);cfg['auto_output']=True;cfg['empty_carriers']=['000008'];s.save_config(cfg)
    s.mark_empty_ready('000008',confirmed=True)
    binding=dict(order_id='T',pallet_no=1,station=1,position='output',sku='',request_key='T:out:1')
    task=s.prepare(1,position='output',binding=binding);s.record_arrived(task,confirmed=True)
    with pytest.raises(ValueError,match='成品'):s.request_return(1,carrier='000008',position='output')
    assert not requests and len(s.jobs)==1
