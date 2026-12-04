"""Independent existing-carrier registration and removal at four real roles."""
from copy import deepcopy
import json
from threading import Thread,Event
import time
import pytest
from PySide6.QtWidgets import QApplication,QMessageBox
from pallet_host.rcs_config import rcs_defaults,validate_rcs_config
from pallet_host.rcs_service import RcsService
from pallet_host.light_workbench_ui import LightHostWorkbenchWindow
from pallet_host.controller import ControllerError
from .test_rcs import rcs,ready,drain,wait
from .test_abandon_tasks import controller,ROOT


def test_four_site_defaults_and_no_shared_configured_positions():
    c=rcs_defaults()
    assert c['version']==3
    assert [(c['stations'][k]['source_site'],c['stations'][k]['output_site']) for k in ('1','2')]==[('SIM002','SIM001'),('SIM004','SIM003')]
    c['stations']['2']['output_site']='SIM001'
    with pytest.raises(ValueError,match='共用'):validate_rcs_config(c)


@pytest.mark.parametrize('old_source',['SIM001','SIM002','CUSTOM-IN'])
def test_v1_configuration_readonly_migration_preserves_custom_values(tmp_path,old_source):
    old=rcs_defaults();old['version']=1
    for st in old['stations'].values():st.pop('output_site')
    old['stations']['1']['source_site']=old_source;old['stations']['2']['source_site']='SIM004'
    old['sku_racks']={'KEEP':['001768']};old['timeout_seconds']=8
    path=tmp_path/'rcs_config.json';path.write_text(json.dumps(old),encoding='utf8');raw=path.read_bytes()
    s=RcsService(tmp_path)
    try:
        assert not s.startup_error and s.config_needs_review and path.read_bytes()==raw
        assert s.config['stations']['1']['source_site']==old_source
        assert s.config['sku_racks']==old['sku_racks'] and s.config['timeout_seconds']==8
        assert s.config['stations']['1']['output_site']==('' if old_source=='SIM001' else 'SIM001')
        s.connect()
        with pytest.raises(ValueError,match='核对'):s.allow_writes(True)
        with pytest.raises(ValueError,match='保存'):s.register_existing(1,'source','001768',confirmed=True)
        s.save_config(s.config);s.allow_writes(True)
        assert not s.config_needs_review
        assert (tmp_path/'rcs_config.v1.before_rcs_p2.json').read_bytes()==raw
    finally:s.close()


@pytest.mark.parametrize('station,position,site',[(1,'source','SIM002'),(1,'output','SIM001'),(2,'source','SIM004'),(2,'output','SIM003')])
def test_register_and_direct_return_without_delivery_http(rcs,station,position,site):
    s,requests,_,_=rcs;ready(s)
    before=len(requests)
    registered=s.register_existing(station,position,'001768',confirmed=True)
    assert len(requests)==before and s.queue.empty()
    assert s.jobs[registered]['site']==site and s.jobs[registered]['kind']=='REGISTERED'
    assert s.jobs[registered]['body']=={} and s.jobs[registered]['state']=='REGISTERED'
    assert s.register_existing(station,position,'001768',confirmed=True)==registered
    with pytest.raises(ValueError,match='登记'):s.retry(registered,confirmed=True)
    with pytest.raises(ValueError):s.continue_delivery(registered,confirmed=True)
    task=s.request_return(station,carrier='001768',position=position)
    assert len(requests)==before
    s.retry(task,confirmed=True,manual=True);drain(s)
    assert len(requests)==before+1
    body=requests[-1]['body']
    assert body['taskType']=='SIM001' and body['targetRoute'][0]['code']=='001768'
    assert body['targetRoute'][1]==dict(autoStart=1,code='SIM_RETURN_ZONE',operation='',seq=1,type='ZONE')
    assert s.request_return(station,carrier='001768',position=position)==task
    s.retry(task,confirmed=True,manual=True);drain(s);assert len(requests)==before+1
    with pytest.raises(ValueError):s.finish(task,confirmed=True)
    s.confirm_departed(station,'',position=position,carrier='001768')
    assert s.jobs[registered]['physical']=='DEPARTED'
    s.finish(task,confirmed=True);assert all(j['physical']=='RELEASED' for j in s.jobs.values())


def test_global_carrier_and_position_exclusion_and_prefetched_arrival(rcs):
    s,_,_,_=rcs
    reg=s.register_existing(1,'output','001768',confirmed=True)
    with pytest.raises(ValueError,match='占用'):s.register_existing(2,'source','001768',confirmed=True)
    with pytest.raises(ValueError,match='位置'):s.register_existing(1,'output','000008',confirmed=True)
    with pytest.raises(ValueError):s.register_existing(1,'output','001768','changed',confirmed=True)
    ready(s);incoming=s.prepare(1,'B');drain(s)
    # Output occupancy is distinct from the source station.
    s.continue_delivery(incoming,confirmed=True);drain(s)
    with pytest.raises(ValueError,match='进站'):s.register_existing(1,'source','000009',confirmed=True)
    assert s.jobs[reg]['physical']=='AT_OUTPUT'


def test_existing_source_blocks_continue_until_exact_role_departed(rcs):
    s,_,_,_=rcs;ready(s)
    s.register_existing(1,'source','001768',confirmed=True)
    task=s.prepare(1,'B');drain(s)
    with pytest.raises(ValueError,match='占用'):s.continue_delivery(task,confirmed=True)
    s.confirm_departed(1,'',position='output',carrier='001768')
    with pytest.raises(ValueError):s.continue_delivery(task,confirmed=True)
    s.confirm_departed(1,'',position='source',carrier='001768')
    s.continue_delivery(task,confirmed=True);drain(s)
    assert s.jobs[task]['continue_state']=='ACCEPTED'


def test_existing_carrier_restart_and_config_freeze(rcs,tmp_path):
    s,requests,_,_=rcs
    reg=s.register_existing(2,'output','001768',confirmed=True)
    config=deepcopy(s.config);config['stations']['2']['output_site']='OTHER'
    with pytest.raises(ValueError,match='占用'):s.save_config(config)
    s.close();other=RcsService(tmp_path)
    try:
        assert not other.startup_error and other.jobs[reg]['needs_review'] and other.jobs[reg]['position']=='output'
        assert not other.online.is_set() and not requests
        with pytest.raises(ValueError,match='核对'):other.register_existing(2,'output','001768',confirmed=True)
        other.review(reg,confirmed=True)
        assert other.request_return(2,carrier='001768',position='output')
    finally:other.close()


def test_v1_ledger_is_not_overwritten_on_read_and_backup_precedes_v2_write(rcs,tmp_path):
    s,_,_,_=rcs;task=s.prepare(1,'A')
    s.close();path=tmp_path/'rcs_tasks.json';old=json.loads(path.read_text(encoding='utf8'));old['version']=1
    for j in old['jobs'].values():
        for field in ['position','site','origin']:j.pop(field,None)
    path.write_text(json.dumps(old),encoding='utf8');raw=path.read_bytes()
    other=RcsService(tmp_path)
    try:
        assert not other.startup_error and other.jobs[task]['position']=='source' and path.read_bytes()==raw
        other.review(task,confirmed=True)
        assert (tmp_path/'rcs_tasks.v1.before_rcs_p2.json').read_bytes()==raw
        assert json.loads(path.read_text(encoding='utf8'))['version']==3
    finally:other.close()


def test_manual_clearing_does_not_resume_automatic_dispatch(rcs):
    s,requests,_,_=rcs;ready(s);s.suspend_writes()
    s.register_existing(2,'output','001768',confirmed=True)
    task=s.request_return(2,carrier='001768',position='output')
    with pytest.raises(ValueError,match='停止'):s.retry(task,confirmed=True)
    s.retry(task,confirmed=True,manual=True);drain(s)
    assert len(requests)==1 and s.paused.is_set()
    with pytest.raises(ValueError):s.prepare(1,'B')


def test_stop_invalidates_queued_explicit_return(rcs):
    s,requests,mode,_=rcs;ready(s);mode.update(entered=Event(),release=Event())
    s.query('000008');assert mode['entered'].wait(2)
    s.register_existing(1,'output','001768',confirmed=True)
    task=s.request_return(1,carrier='001768',position='output')
    s.retry(task,confirmed=True,manual=True);s.suspend_writes();s.resume_writes()
    mode['release'].set();drain(s)
    assert len(requests)==1 and s.jobs[task]['state']=='STOPPED_NOT_SENT'


def test_disk_failure_registration_never_sends_or_reserves(rcs,monkeypatch):
    s,requests,_,_=rcs;ready(s)
    def fail(*a):raise OSError('disk full')
    monkeypatch.setattr(s.task_store,'save',fail)
    with pytest.raises(OSError):s.register_existing(1,'source','001768',confirmed=True)
    assert not s.jobs and not requests


@pytest.mark.parametrize('position',['source','output'])
def test_gui_registration_and_departure_never_advance_production(tmp_path,monkeypatch,position):
    app=QApplication.instance() or QApplication([]);c=controller(tmp_path);sent=[]
    c.set_senders(lambda x:sent.append(('vision',x)),lambda x:sent.append(('robot',x)),lambda x:sent.append(('algorithm',x)))
    w=LightHostWorkbenchWindow(c,c.config,root=ROOT,workdir=tmp_path,auto_prepare=False)
    try:
        monkeypatch.setattr(QMessageBox,'question',lambda *a,**k:QMessageBox.Yes)
        before={k:s.to_dict() for k,s in c.stations.items()}
        page=w.rcs_page;page.position.setCurrentIndex(0 if position=='source' else 1)
        page.carrier.setText('001768');task=page.register()
        assert page.selected()['id']==task
        assert page.output_sites['1'].text()=='SIM001' and page.station_fields['1'][1].text()=='SIM002'
        assert {k:s.to_dict() for k,s in c.stations.items()}==before and not sent
        with pytest.raises(ValueError,match='独立'):page.arrived()
        page.departed()
        assert c.rcs.jobs[task]['physical']=='DEPARTED'
        assert {k:s.to_dict() for k,s in c.stations.items()}==before and not sent
        c.rcs.finish(task,confirmed=True)
    finally:w.close()


@pytest.mark.parametrize('position,flag',[('source','source_ready'),('output','output_ready')])
def test_busy_production_refuses_manual_removal_without_mutation(tmp_path,position,flag):
    c=controller(tmp_path)
    try:
        setattr(c.stations[1],flag,True);before=c.stations[1].to_dict()
        with pytest.raises(ControllerError,match='生产'):c.check_rcs_withdrawal(1,position)
        assert c.stations[1].to_dict()==before
        setattr(c.stations[1],flag,False);c.stations[1].inflight_index=0
        with pytest.raises(ControllerError,match='在途'):c.check_rcs_withdrawal(1,position)
    finally:c.shutdown()
