"""Return continuation belongs to the old transport after its station is free."""
from concurrent.futures import Future
from copy import deepcopy
import time
import pytest
from pallet_host.rcs_config import validate_rcs_config
from pallet_host.models import DetectionResult
from .test_rcs_automation import auto
from .test_rcs import drain,wait
from .test_rcs_polling import observe

POSITIONS=[(1,'source'),(1,'output'),(2,'source'),(2,'output')]


def returning(auto,monkeypatch,sid=1,pos='source',*,overlap=False,bound=False):
    c,s,server=auto;monkeypatch.setattr(s.auto,'_start_thread',lambda:None)
    cfg=deepcopy(s.config);cfg['automation'].update(stable_samples=1,stable_seconds=0.,stage_timeout_seconds=600.)
    if overlap:
        rule=cfg['automation']['positions'][str(sid)+'.'+pos];rule['clear_sites']=list(rule['return_wait_sites'])
    s.save_config(cfg);s.auto.start(positions_checked=True)
    source=s.prepare(sid,carrier='001768',position=pos,manual=True);drain(s);s.record_arrived(source,confirmed=True)
    if bound:s.bind(source,dict(station=sid,position=pos,order_id='OLD_ORDER',pallet_no=1,
        sku='A' if pos=='source' else '',request_key='OLD_REQUEST'),verified=True)
    server.mode['return_wait']=True
    task=s.request_return(sid,carrier='001768',position=pos);s.retry(task,confirmed=True,manual=True);drain(s)
    return c,s,server,s.jobs[source],s.jobs[task]


def continues(server,job):
    return [r for r in server.requests if r['path'].endswith('/continue') and r['body'].get('triggerCode')==job['id']]


@pytest.mark.parametrize('sid,pos',POSITIONS)
def test_wait_and_clear_same_point_continues_once_then_finishes(auto,monkeypatch,sid,pos):
    c,s,server,parent,job=returning(auto,monkeypatch,sid,pos,overlap=True)
    site=job['automation']['rule']['arrival_site']
    observe(s,job['carrier'],site='RW-'+site);s.auto.tick();drain(s)
    assert job['physical']=='DEPARTED' and job['automation']['clear_confirmed']
    assert job['continue_state']=='ACCEPTED' and len(continues(server,job))==1
    assert parent['physical']=='DEPARTED'
    for n in range(3):observe(s,job['carrier'],site='RW-'+site);s.auto.tick()
    assert len(continues(server,job))==1 and job['physical']!='RELEASED'
    observe(s,job['carrier'],site='R-'+site);s.auto.tick()
    assert parent['physical']==job['physical']=='RELEASED'


@pytest.mark.parametrize('sid,pos',POSITIONS)
def test_already_departed_old_rack_continues_while_new_rack_is_being_picked(auto,monkeypatch,sid,pos):
    c,s,server,parent,job=returning(auto,monkeypatch,sid,pos,bound=True)
    site=job['automation']['rule']['arrival_site']
    observe(s,job['carrier'],site='C-'+site);s.auto.tick()
    assert job['physical']=='DEPARTED' and job['automation']['clear_confirmed']
    st=c.stations[sid];st.source_ready=True;st.output_ready=True
    st.source_spec='NEW_SKU';st.output_pallet=2
    st.pending_pick=DetectionResult(0,(1,2,3,0,0,0),100,80)
    before=deepcopy(st.to_dict())
    def invalid_new_cycle_check(*a):raise AssertionError('Must not ask to withdraw the new rack')
    monkeypatch.setattr(c,'check_rcs_withdrawal',invalid_new_cycle_check)
    observe(s,job['carrier'],site='RW-'+site);s.auto.tick();drain(s)
    assert job['continue_state']=='ACCEPTED' and len(continues(server,job))==1
    assert st.to_dict()==before and parent['binding']==job['binding']
    observe(s,job['carrier'],site='R-'+site);s.auto.tick()
    assert job['physical']=='RELEASED' and st.to_dict()==before


@pytest.mark.parametrize('sid,pos',POSITIONS)
def test_direct_return_without_wait_keeps_existing_flow(auto,monkeypatch,sid,pos):
    c,s,server,parent,job=returning(auto,monkeypatch,sid,pos)
    job['automation']['rule'].update(return_wait_sites=[],return_wait_verified=False)
    site=job['automation']['rule']['arrival_site']
    observe(s,job['carrier'],site='C-'+site);s.auto.tick()
    assert job['physical']=='DEPARTED' and job['continue_state']=='NONE'
    observe(s,job['carrier'],site='R-'+site);s.auto.tick()
    assert job['physical']==parent['physical']=='RELEASED' and not continues(server,job)


@pytest.mark.parametrize('failure',['stale','wrong_map','wrong_site','identity','unverified'])
def test_invalid_wait_evidence_cannot_continue(auto,monkeypatch,failure):
    c,s,server,parent,job=returning(auto,monkeypatch)
    observe(s,job['carrier'],site='RW-SIM002')
    if failure=='stale':s.auto.positions[job['carrier']]['received']-=21.
    elif failure=='wrong_map':observe(s,job['carrier'],site='RW-SIM002',map_code='WRONG')
    elif failure=='wrong_site':observe(s,job['carrier'],site='OTHER')
    elif failure=='identity':observe(s,job['carrier'],error='identity mismatch',error_kind='contract')
    else:job['automation']['rule']['return_wait_verified']=False
    s.auto.tick();drain(s)
    assert job['continue_state']=='NONE' and not continues(server,job) and job['physical']!='RELEASED'


@pytest.mark.parametrize('failure',['parent','carrier','station','position','binding','sku'])
def test_return_chain_mismatch_holds_instead_of_continuing(auto,monkeypatch,failure):
    c,s,server,parent,job=returning(auto,monkeypatch,bound=True)
    if failure=='parent':job['parent_id']='MISSING'
    elif failure=='carrier':job['carrier']='WRONG'
    elif failure=='station':job['station']=2
    elif failure=='position':job['position']='output'
    elif failure=='binding':job['binding']['request_key']='OTHER'
    else:job['sku']='OTHER'
    observe(s,job['carrier'],site='RW-SIM002');s.auto.tick();drain(s)
    assert job['needs_review'] and job['continue_state']=='NONE' and not continues(server,job)


def test_waiting_is_not_task_completion_even_if_task_response_arrives_first(auto,monkeypatch):
    c,s,server,parent,job=returning(auto,monkeypatch)
    job['automation']['options'].update(task_query_enabled=True,task_query_verified=True)
    f=Future();f.set_result(dict(data=dict(robotTaskCode=job['id'],taskStatus='FINISHED'),trace={},error='',requested=time.monotonic(),requested_epoch=time.time()))
    s.auto._consume(f,('task',job['id'],s.ledger_epoch,s.auto.revision))
    observe(s,job['carrier'],site='RW-SIM002');s.auto.tick()
    assert job['physical']!='RELEASED' and job['continue_state']=='NONE' and not job['needs_review']
    observe(s,job['carrier'],site='R-SIM002');s.auto.tick();assert job['physical']=='RELEASED'


def test_wait_and_final_point_overlap_is_rejected(auto):
    _,s,_=auto;cfg=deepcopy(s.config);rule=cfg['automation']['positions']['1.source']
    rule['return_sites']=list(rule['return_wait_sites'])
    with pytest.raises(ValueError):validate_rcs_config(cfg)


def test_pause_re_adopt_requires_new_evidence_and_never_replays_continue(auto,monkeypatch):
    c,s,server,parent,job=returning(auto,monkeypatch)
    observe(s,job['carrier'],site='RW-SIM002');s.auto.pause();s.auto.tick()
    assert job['continue_state']=='NONE'
    s.auto.start(positions_checked=True);s.auto.tick();assert job['continue_state']=='NONE'
    s.auto.adopt(job['id'],checked=True);s.auto.tick();assert job['continue_state']=='NONE'
    observe(s,job['carrier'],site='RW-SIM002');s.auto.tick();drain(s)
    assert len(continues(server,job))==1
    s.auto.start(positions_checked=True);s.auto.adopt(job['id'],checked=True)
    observe(s,job['carrier'],site='RW-SIM002');s.auto.tick();drain(s)
    assert len(continues(server,job))==1


def test_detached_return_still_times_out_after_600_seconds(auto,monkeypatch):
    c,s,server,parent,job=returning(auto,monkeypatch)
    elapsed=[1000.];s.auto._stage_clock=lambda:elapsed[0]
    observe(s,job['carrier'],site='C-SIM002');s.auto.tick();assert job['physical']=='DEPARTED'
    elapsed[0]+=601.;observe(s,job['carrier'],site='C-SIM002');s.auto.tick()
    assert job['needs_review'] and 'DEPARTED' in job['error'] and job['physical']!='RELEASED'
