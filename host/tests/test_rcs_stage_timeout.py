"""Elapsed logistics time is independent of production occupancy and display text."""
from copy import deepcopy
import pytest
from pallet_host.controller import ControllerError
from .test_rcs_automation import auto
from .test_rcs import drain
from .test_rcs_polling import observe, bound_resource


def clock(s, monkeypatch):
    value=[1000.]
    monkeypatch.setattr(s.auto,'_stage_clock',lambda:value[0])
    return value


def setup(auto,monkeypatch,sid=1,pos='source',kind='DELIVERY'):
    c,s,server=auto
    monkeypatch.setattr(s.auto,'_start_thread',lambda:None)
    cfg=deepcopy(s.config);cfg['automation'].update(stage_timeout_seconds=600.,stable_samples=1,stable_seconds=0.)
    s.save_config(cfg);s.auto.start(positions_checked=True)
    task=s.prepare(sid,carrier='001768',position=pos,manual=True);drain(s);job=s.jobs[task]
    return c,s,server,job


@pytest.mark.parametrize('sid,pos',[(1,'source'),(1,'output'),(2,'source'),(2,'output')])
@pytest.mark.parametrize('kind',['DELIVERY','REGISTERED'])
def test_in_position_rack_has_no_600_second_transport_timeout(auto,monkeypatch,sid,pos,kind):
    c,s,server,job=setup(auto,monkeypatch,sid,pos,kind)
    s.record_arrived(job['id'],confirmed=True)
    if kind=='REGISTERED':job['kind']='REGISTERED'
    ticks=clock(s,monkeypatch)
    for elapsed in [0.,599.,601.,1201.,3601.]:
        ticks[0]=1000.+elapsed
        observe(s,job['carrier'],site=job['automation']['rule']['arrival_site'])
        s.auto.tick()
        assert not job['needs_review'] and job['physical']==s.at_position(pos)
        assert s.auto.rows[job['id']]['timeout_stage'] is None
    assert not any(j['kind']=='RETURN' for j in s.jobs.values())


def test_actual_inbound_timeout_survives_changing_display_messages(auto,monkeypatch):
    c,s,server,job=setup(auto,monkeypatch)
    ticks=clock(s,monkeypatch)
    monkeypatch.setattr(s.auto,'_step',lambda j:'different display '+str(ticks[0]))
    s.auto.tick();ticks[0]+=599.;s.auto.tick();assert not job['needs_review']
    ticks[0]+=2.;s.auto.tick();assert job['needs_review']
    assert job['carrier'] in job['error'] and 'INBOUND' in job['error']


def test_new_transport_phase_has_its_own_timeout(auto,monkeypatch):
    c,s,server,job=setup(auto,monkeypatch);ticks=clock(s,monkeypatch)
    monkeypatch.setattr(s.auto,'_step',lambda j:'waiting')
    s.auto.tick();ticks[0]+=599.;job['continue_state']='ACCEPTED';s.auto.tick()
    ticks[0]+=2.;s.auto.tick();assert not job['needs_review']
    ticks[0]+=599.;s.auto.tick();assert job['needs_review']


@pytest.mark.parametrize('state,physical,timed',[('AWAIT_OPERATOR','AT_SOURCE',False),('ACCEPTED','AT_SOURCE',True),('ACCEPTED','DEPARTED',True)])
def test_return_waits_for_operator_without_losing_real_return_timeout(auto,monkeypatch,state,physical,timed):
    c,s,server,job=setup(auto,monkeypatch);ticks=clock(s,monkeypatch)
    job.update(kind='RETURN',state=state,physical=physical)
    monkeypatch.setattr(s.auto,'_step',lambda j:'waiting')
    s.auto.tick();ticks[0]+=601.;s.auto.tick();assert job['needs_review']==timed


def test_long_bound_production_keeps_cursor_and_validates_current_resources(auto,tmp_path,monkeypatch):
    c,s,server,st,job=bound_resource(auto,tmp_path,monkeypatch)
    s.config['automation']['stage_timeout_seconds']=600.
    ticks=clock(s,monkeypatch);cursor=st.cursor
    for elapsed in [0.,601.,1201.]:
        ticks[0]=1000.+elapsed;observe(s,job['carrier']);s.auto.tick()
        c.rcs_bridge.check_execution(1)
        assert not s.auto.resource_error(st) and not job['needs_review'] and st.cursor==cursor
    observe(s,job['carrier'],site='WRONG');assert s.auto.resource_error(st)
    observe(s,job['carrier']);assert not s.auto.resource_error(st)
    s.auto.positions[job['carrier']]['received']-=21.;s.auto.arrivals[job['id']]['received']-=21.
    assert s.auto.resource_error(st)
    duplicate=deepcopy(job);duplicate['id']='DUPLICATE';s.jobs[duplicate['id']]=duplicate
    with pytest.raises(ControllerError):c.rcs_bridge.check_execution(1)


def test_old_false_timeout_requires_explicit_adoption_and_fresh_position(auto,tmp_path,monkeypatch):
    c,s,server,st,job=bound_resource(auto,tmp_path,monkeypatch);ticks=clock(s,monkeypatch)
    s.auto.tick();job.update(needs_review=True,error='legacy timeout')
    with pytest.raises(ControllerError,match='legacy timeout'):c.rcs_bridge.check_execution(1)
    s.auto.tick();assert job['needs_review']
    cursor=st.cursor;s.auto.adopt(job['id'],checked=True)
    assert job['id'] not in s.auto.rows and s.auto.resource_error(st)
    observe(s,job['carrier']);ticks[0]+=1201.;s.auto.tick()
    c.rcs_bridge.check_execution(1)
    assert st.cursor==cursor and not job['needs_review'] and not s.auto.resource_error(st)
