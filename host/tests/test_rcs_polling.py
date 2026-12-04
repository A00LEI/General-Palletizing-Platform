"""Five-second RCS polling must not become repeated production arrival confirmation."""
from concurrent.futures import Future
from copy import deepcopy
import json
import time
import pytest

from pallet_host.rcs_config import rcs_defaults, validate_rcs_config
from .test_rcs_automation import auto
from .test_rcs import drain, wait
from .test_plc_controller import plan
from .test_light_plc import Rig
from .rcs_auto_fixture import AutoRcsServer, configure
from pallet_host.rcs_service import RcsService


def observe(s, carrier, *, site='SIM002', map_code='DD', error='', error_kind='query'):
    future=Future();future.set_result(dict(data={} if error else dict(carrierCode=carrier,
        siteName=site,siteCode=site,mapCode=map_code),trace={},error=error,error_kind=error_kind if error else '',
        requested=time.monotonic(),requested_epoch=time.time()))
    s.auto._consume(future,('position',carrier,s.ledger_epoch,s.auto.revision))


def bound_resource(auto,tmp_path,monkeypatch):
    c,s,server=auto
    monkeypatch.setattr(s.auto,'_start_thread',lambda:None)
    cfg=deepcopy(s.config);cfg['automation'].update(poll_seconds=5.,timeout_seconds=2.,
        stable_samples=1,stable_seconds=9.,freshness_seconds=20.)
    s.save_config(cfg);s.auto.start(positions_checked=True)
    directory=tmp_path/'plan';directory.mkdir();st=c.stations[1];st.plan=plan(directory,2)
    st.requested_source_spec='A';st.requested_output_pallet=None
    task=c.rcs_bridge.request(1,'source');drain(s);job=s.jobs[task]
    s.record_arrived(task,confirmed=True)
    observe(s,job['carrier']);assert s.auto._point(job,'arrival')
    return c,s,server,st,job


def test_defaults_and_legacy_freshness_migration():
    cfg=rcs_defaults();a=cfg['automation']
    assert (a['poll_seconds'],a['stable_samples'],a['stable_seconds'],a['freshness_seconds'])==(5.,1,0.,20.)
    a.update(poll_seconds=5.,timeout_seconds=2.,freshness_seconds=8.,stable_samples=2)
    loaded=validate_rcs_config(cfg)['automation']
    assert loaded['freshness_seconds']==17. and loaded['stable_samples']==2
    assert a['freshness_seconds']==8.  # Migration does not rewrite the caller or disk.


def test_single_sample_ignores_previous_stable_duration(auto,tmp_path,monkeypatch):
    _,s,_,_,job=bound_resource(auto,tmp_path,monkeypatch)
    assert s.auto.positions[job['carrier']]['count']==1
    assert s.auto._point(job,'arrival')


def test_multi_sample_still_requires_count_and_duration(auto,tmp_path,monkeypatch):
    _,s,_,_,job=bound_resource(auto,tmp_path,monkeypatch)
    job['automation']['options'].update(stable_samples=2,stable_seconds=1.)
    assert not s.auto._point(job,'arrival')
    observe(s,job['carrier']);assert not s.auto._point(job,'arrival')
    s.auto.positions[job['carrier']]['since']-=1.
    assert s.auto._point(job,'arrival')


def test_transient_query_failure_holds_production_but_never_moves_logistics(auto,tmp_path,monkeypatch):
    c,s,_,st,job=bound_resource(auto,tmp_path,monkeypatch)
    cursor=st.cursor
    observe(s,job['carrier'],error='RCS read timed out')
    assert not s.auto.resource_error(st)
    assert not s.auto._point(job,'arrival')
    for stage in ['wait','clear','return','return_wait']:
        assert not s.auto._point(job,stage)
    assert job['physical']=='AT_SOURCE' and st.cursor==cursor


def test_expired_arrival_holds_then_recovers_on_one_good_response(auto,tmp_path,monkeypatch):
    _,s,_,st,job=bound_resource(auto,tmp_path,monkeypatch)
    s.auto.arrivals[job['id']]['received']-=21.
    observe(s,job['carrier'],error='read timeout')
    error=s.auto.resource_error(st)
    assert '工位1拆垛位' in error and job['carrier'] in error and '过期' in error
    assert job['physical']=='AT_SOURCE' and st.cursor==0
    observe(s,job['carrier']);assert not s.auto.resource_error(st)


@pytest.mark.parametrize('site,map_code,error,error_kind',[
    ('OTHER','DD','',''),('SIM002','OTHER','',''),('SIM002','DD','wrong carrier identity','contract')])
def test_valid_departure_wrong_map_or_contract_failure_is_never_masked(auto,tmp_path,monkeypatch,site,map_code,error,error_kind):
    _,s,_,st,job=bound_resource(auto,tmp_path,monkeypatch)
    observe(s,job['carrier'],site=site,map_code=map_code,error=error,error_kind=error_kind)
    assert s.auto.resource_error(st)
    observe(s,job['carrier'],error='following timeout')
    assert s.auto.resource_error(st)  # Invalid identity or contradiction cannot revive on a later timeout.


def test_old_in_position_record_does_not_block_current_bound_resources(auto,tmp_path,monkeypatch):
    _,s,_,st,job=bound_resource(auto,tmp_path,monkeypatch)
    old=deepcopy(job);old.update(id='OLD',carrier='OLD_RACK',sku='OLD_SKU')
    old['binding'].update(sku='OLD_SKU',request_key='OLD_REQUEST')
    s.jobs['OLD']=old
    assert not s.auto.resource_error(st)


def test_adoption_discards_old_arrival_evidence(auto,tmp_path,monkeypatch):
    _,s,_,st,job=bound_resource(auto,tmp_path,monkeypatch)
    s.auto.adopt(job['id'],checked=True)
    assert s.auto.resource_error(st) and job['id'] not in s.auto.arrivals
    observe(s,job['carrier']);assert not s.auto.resource_error(st)


def test_five_second_real_poll_single_response_continues_without_second_vote(auto,tmp_path):
    _,s,server=auto;cfg=deepcopy(s.config)
    cfg['automation'].update(poll_seconds=5.,timeout_seconds=2.,stable_samples=1,stable_seconds=9.,freshness_seconds=20.)
    s.save_config(cfg);events=[];call=s.auto.client.call
    def traced(profile,action,body):
        events.append(dict(time=time.monotonic(),action=action,body=deepcopy(body)))
        return call(profile,action,body)
    s.auto.client.call=traced;s.auto.start(positions_checked=True)
    started=time.monotonic();task=s.prepare(1,carrier='001768',manual=True)
    wait(lambda:s.jobs[task]['continue_state']=='ACCEPTED',3.)
    first_continue=time.monotonic()
    assert len([e for e in events if e['action']=='QUERY'])==1
    # Restart/re-adopt must not create a second immediate query to the same rack.
    s.auto.start(positions_checked=True);s.auto.adopt(task,checked=True)
    time.sleep(.3);assert len([e for e in events if e['action']=='QUERY'])==1
    wait(lambda:s.jobs[task]['physical']=='AT_SOURCE',9.)
    reads=[e['time'] for e in events if e['action']=='QUERY']
    assert len(reads)>=2 and all(b-a>=4.95 for a,b in zip(reads,reads[1:]))
    assert sum(r['path'].endswith('/continue') for r in server.requests)==1
    result=dict(poll_seconds=5.,first_continue_seconds=first_continue-started,
        query_times=[t-started for t in reads],arrival_seconds=time.monotonic()-started,
        single_wait_response=True,no_repeated_continue=True)
    (tmp_path/'five_second_timing.json').write_text(json.dumps(result,indent=2),encoding='utf8')


def test_query_timeout_does_not_interrupt_robot_task_but_expiry_does(tmp_path):
    server=AutoRcsServer();s=RcsService(tmp_path/'rcs');directory=tmp_path/'rig';directory.mkdir()
    rig=Rig(directory,auto_ready=False);c=rig.c;c.attach_rcs(s);configure(s,server,production=True)
    cfg=deepcopy(s.config);cfg['automation'].update(stable_samples=1,stable_seconds=0.,freshness_seconds=3.)
    s.save_config(cfg);s.auto.start(positions_checked=True)
    try:
        c.rcs_bridge.retry_pending();wait(lambda:rig.vision,10.)
        # Stop reads only in this fixture to inject a bounded, deterministic outage.
        s.auto.monitoring.clear();wait(lambda:not s.auto.pending,3.)
        source=c.rcs_bridge.bound(1,'source');observe(s,source['carrier'],error='network timeout')
        rig.detect();wait(lambda:rig.robot,3.)
        assert c.stations[1].cursor==0 and not c.stations[1].alarm
        assert not any(j['kind']=='RETURN' for j in s.jobs.values())
        for evidence in s.auto.arrivals.values():evidence['received']-=10.
        assert not c._rcs_resources_valid(c.stations[1])
        assert c.stations[1].cursor==0 and not c.stations[1].alarm
        observe(s,source['carrier'])
        output=c.rcs_bridge.bound(1,'output');observe(s,output['carrier'],site='SIM001')
        assert c._rcs_resources_valid(c.stations[1])
    finally:rig.close();server.close()
