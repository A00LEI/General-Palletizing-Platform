from copy import deepcopy
import json
import time
from urllib.parse import urlsplit
import pytest

from pallet_host.rcs_service import RcsService
from pallet_host.rcs_config import validate_rcs_config
from .rcs_auto_fixture import AutoRcsServer,configure
from .test_abandon_tasks import controller
from .test_rcs import wait,drain
from .test_light_plc import Rig


@pytest.fixture
def auto(tmp_path):
    server=AutoRcsServer();s=RcsService(tmp_path/'rcs');c=controller(tmp_path/'c');c.attach_rcs(s)
    configure(s,server)
    try:yield c,s,server
    finally:c.shutdown();server.close()


def test_observe_only_logs_warehouse_and_markers_without_moves(auto,tmp_path):
    c,s,server=auto;s.auto.add_watch('001768')
    wait(lambda:s.auto.positions.get('001768',{}).get('count',0)>=2)
    assert all(r['path'].endswith('queryCarrierStatus') for r in server.requests)
    assert not s.jobs and not c.stations[1].source_ready
    path=s.auto.mark('001768','WAREHOUSE');records=[json.loads(l) for l in path.read_text(encoding='utf8').splitlines()]
    assert any(r.get('phase')=='WAREHOUSE' for r in records)


@pytest.mark.parametrize('sid,pos,site',[(1,'source','SIM002'),(1,'output','SIM001'),(2,'source','SIM004'),(2,'output','SIM003')])
def test_no_order_full_automatic_logistics_has_one_continue_and_no_production(auto,sid,pos,site):
    c,s,server=auto;s.auto.start(positions_checked=True)
    task=s.prepare(sid,carrier='001768',position=pos,manual=True)
    wait(lambda:s.jobs[task]['physical']==s.at_position(pos),10)
    assert server.positions['001768']==site and not c.stations[sid].source_ready and not c.stations[sid].output_ready
    ret=s.request_return(sid,carrier='001768',position=pos);s.retry(ret,confirmed=True,manual=True)
    wait(lambda:s.jobs[ret]['physical']=='RELEASED',10)
    continues=[r for r in server.requests if r['path'].endswith('/continue')]
    assert sum(r['body']['triggerCode']==task for r in continues)==1
    assert len([r for r in server.requests if r['body'].get('robotTaskCode')==ret and urlsplit(r['path']).path.endswith('/submit')])==1
    assert not c.stations[sid].source_ready and not c.stations[sid].output_ready


def test_return_wait_continue_is_distinct_and_never_repeats(auto):
    c,s,server=auto;server.mode['return_wait']=True;s.auto.start(positions_checked=True)
    task=s.prepare(1,carrier='001768',manual=True);wait(lambda:s.jobs[task]['physical']=='AT_SOURCE',10)
    ret=s.request_return(1,carrier='001768');s.retry(ret,confirmed=True,manual=True)
    wait(lambda:s.jobs[ret]['physical']=='RELEASED',10)
    assert sum(r['body'].get('triggerCode')==ret for r in server.requests)==1


@pytest.mark.parametrize('override',[{'siteName':'','siteCode':''},{'siteName':'SIM002','mapCode':'WRONG'},{'carrierCode':'wrong'}])
def test_invalid_location_never_arrives_or_continues(auto,override):
    c,s,server=auto;server.mode['position_override']=override;s.auto.start(positions_checked=True)
    task=s.prepare(1,carrier='001768',manual=True);drain(s);time.sleep(.65)
    assert s.jobs[task]['physical']=='INBOUND' and s.jobs[task]['continue_state']=='NONE'
    assert not any(r['path'].endswith('/continue') for r in server.requests)


def test_task_finished_can_release_without_named_return_endpoint(auto):
    c,s,server=auto;configure(s,server,task_query=True);s.auto.start(positions_checked=True)
    task=s.prepare(1,carrier='001768',manual=True);wait(lambda:s.jobs[task]['physical']=='AT_SOURCE',10)
    ret=s.request_return(1,carrier='001768');s.retry(ret,confirmed=True,manual=True)
    wait(lambda:s.jobs[ret]['physical']=='RELEASED',10)
    assert any(r['path'].endswith('/task/query') for r in server.requests)


def test_cleared_is_not_finished_and_different_site_alone_is_not_clear(auto):
    c,s,server=auto;server.mode['hold_return']=True;s.auto.start(positions_checked=True)
    task=s.prepare(1,carrier='001768',manual=True);wait(lambda:s.jobs[task]['physical']=='AT_SOURCE',10)
    ret=s.request_return(1,carrier='001768');s.retry(ret,confirmed=True,manual=True)
    drain(s)
    with server.lock:server.positions['001768']='UNKNOWN'
    time.sleep(.6);assert s.jobs[ret]['physical']=='AT_SOURCE'
    with server.lock:server.positions['001768']='C-SIM002'
    wait(lambda:s.jobs[ret]['physical']=='DEPARTED',10)
    assert any(j['carrier']=='001768' for j in s._open())


def test_bound_production_needs_no_resource_clicks_and_withdraws_only_after_placed(tmp_path):
    server=AutoRcsServer();s=RcsService(tmp_path/'rcs');directory=tmp_path/'rig';directory.mkdir();rig=Rig(directory,auto_ready=False)
    c=rig.c;c.attach_rcs(s);configure(s,server,production=True);s.auto.start(positions_checked=True)
    try:
        c.rcs_bridge.retry_pending();wait(lambda:rig.vision,12)
        assert len([j for j in s.jobs.values() if j['kind']=='DELIVERY'])==2
        for n in range(2):
            rig.detect();wait(lambda:len(rig.robot)>n,10);c.handle_robot_line('PICKED,1')
            assert not any(j['kind']=='RETURN' and j['state']=='ACCEPTED' for j in s.jobs.values())
            c.handle_robot_line('PLACED,1');assert c.stations[1].cursor==n+1
            if n==0:wait(lambda:len(rig.vision)>1,10)
        wait(lambda:len([j for j in s.jobs.values() if j['kind']=='RETURN' and j['physical']=='RELEASED'])==2,15)
        assert len(rig.robot)==2 and s.empty_stock['E001']=='needs_replenish'
        assert all(j['binding'] for j in s.jobs.values())
    finally:rig.close();server.close()


def test_stop_preserves_read_monitor_and_never_continues_old_requests(auto):
    c,s,server=auto
    cfg=deepcopy(s.config);cfg['automation']['positions']['1.source']['wait_verified']=False;s.save_config(cfg)
    s.auto.start(positions_checked=True);task=s.prepare(1,carrier='001768',manual=True)
    wait(lambda:s.auto.positions.get('001768',{}).get('count',0)>=2)
    c.request_dispatch_stop();count=len([r for r in server.requests if r['path'].endswith('/continue')])
    wait(lambda:not s.auto.active.is_set());time.sleep(.35)
    assert s.auto.monitoring.is_set() and s.online.is_set() and s.jobs[task]['physical']=='INBOUND'
    assert len([r for r in server.requests if r['path'].endswith('/continue')])==count


def test_pending_return_clearance_blocks_next_carrier_until_explicit_gate(auto):
    c,s,server=auto;server.mode['hold_return']=True;s.auto.start(positions_checked=True)
    first=s.prepare(1,carrier='001768',manual=True);wait(lambda:s.jobs[first]['physical']=='AT_SOURCE',10)
    second=s.prepare(1,carrier='000008',manual=True);drain(s)
    ret=s.request_return(1,carrier='001768');s.retry(ret,confirmed=True,manual=True);drain(s)
    with server.lock:server.positions['001768']='UNKNOWN'
    time.sleep(.5);assert s.jobs[second]['continue_state']=='NONE'
    with server.lock:server.positions['001768']='C-SIM002'
    wait(lambda:s.jobs[second]['physical']=='AT_SOURCE',10)
    assert s.jobs[ret]['physical']=='DEPARTED'


def test_freshness_and_empty_observations_are_not_departure_proof(auto):
    c,s,server=auto;s.auto.start(positions_checked=True)
    task=s.prepare(1,carrier='001768',manual=True);wait(lambda:s.jobs[task]['physical']=='AT_SOURCE',10)
    with s.lock:
        value=s.auto.positions['001768'];value['received']=time.monotonic()-100
        assert s.auto._stable(s.jobs[task]) is None
        value['received']=time.monotonic();value['error']='test read failed'
        assert not s.auto._point(s.jobs[task],'clear') and s.jobs[task]['physical']=='AT_SOURCE'


def test_late_observation_after_ledger_reset_cannot_restore_cache(auto):
    from concurrent.futures import Future
    c,s,server=auto;old_epoch=s.ledger_epoch;old_revision=s.auto.revision
    c.clear_local_rcs_ledger(confirmed=True)
    future=Future();future.set_result(dict(data=dict(carrierCode='001768',siteName='SIM002',siteCode='SIM002',mapCode='DD'),
        trace={},error='',requested=time.monotonic(),requested_epoch=time.time()))
    s.auto._consume(future,('position','001768',old_epoch,old_revision))
    assert not s.positions and not s.auto.positions


@pytest.mark.parametrize('mutation',[
    lambda a:a.update(stable_samples=0),lambda a:a.update(freshness_seconds=.1),
    lambda a:a['positions']['1.source'].update(map_code='',arrival_verified=True),
    lambda a:a['positions']['1.source'].update(wait_sites=['SIM002'],wait_verified=True),
    lambda a:a.update(task_query_enabled=False,task_query_verified=True),
])
def test_commissioning_does_not_accept_incomplete_or_contradictory_rules(auto,mutation):
    _,s,_=auto;cfg=deepcopy(s.config);mutation(cfg['automation'])
    with pytest.raises(ValueError):validate_rcs_config(cfg)


def test_restart_is_read_only_and_requires_explicit_adoption(auto,tmp_path):
    c,s,server=auto
    cfg=deepcopy(s.config);cfg['automation']['positions']['1.source']['wait_verified']=False;s.save_config(cfg)
    s.auto.start(positions_checked=True);task=s.prepare(1,carrier='001768',manual=True);drain(s)
    directory=s.task_store.path.parent;c.shutdown()
    other=RcsService(directory);second=controller(tmp_path/'second');second.attach_rcs(other)
    try:
        assert other.jobs[task]['needs_review'] and not other.auto.active.is_set() and not other.online.is_set()
        other.connect();other.auto.observe();time.sleep(.3)
        assert other.jobs[task]['physical']=='INBOUND' and other.jobs[task]['continue_state']=='NONE'
        assert not any(r['body'].get('triggerCode')==task for r in server.requests)
    finally:second.shutdown()


def test_same_sku_replenishment_has_new_stable_resource_identity(auto,tmp_path):
    from .test_plc_controller import plan
    from pallet_host.models import StationState
    c,s,_=auto;directory=tmp_path/'plan';directory.mkdir();st=c.stations[1]
    st.plan=plan(directory,2);st.state=StationState.WAIT_RESOURCES;st.requested_source_spec='A'
    first=c.rcs_bridge.request(1,'source');drain(s);s.record_arrived(first,confirmed=True);s.record_departed(first,confirmed=True);s.finish(first,confirmed=True)
    second=c.rcs_bridge.request(1,'source');drain(s)
    assert second!=first and s.jobs[first]['key']!=s.jobs[second]['key']
    assert c.rcs_bridge.request(1,'source')==second and c.rcs_bridge.bound(1,'source')['id']==second


def test_four_positions_can_auto_arrive_concurrently_without_order(auto):
    c,s,_=auto;s.auto.start(positions_checked=True)
    tasks=[s.prepare(sid,carrier=carrier,position=pos,manual=True) for sid,pos,carrier in
        [(1,'source','A001'),(1,'output','E001'),(2,'source','B001'),(2,'output','E002')]]
    wait(lambda:all(s.jobs[t]['physical']==s.at_position(s.jobs[t]['position']) for t in tasks),12)
    assert all(not st.source_ready and not st.output_ready for st in c.stations.values())
    assert len([j for j in s.jobs.values() if j['kind']=='DELIVERY'])==4


def test_old_return_cannot_clear_new_same_sku_supply_episode(auto,tmp_path):
    from .test_plc_controller import plan
    from pallet_host.models import StationState
    c,s,_=auto;directory=tmp_path/'plan';directory.mkdir();st=c.stations[1]
    st.plan=plan(directory,2);st.state=StationState.WAIT_RESOURCES;st.requested_source_spec='A'
    first=c.rcs_bridge.request(1,'source');drain(s)
    old=deepcopy(s.jobs[first]);old['automation']={}
    s.record_arrived(first,confirmed=True);s.record_departed(first,confirmed=True);s.finish(first,confirmed=True)
    second=c.rcs_bridge.request(1,'source');drain(s)
    st.source_spec='A';st.source_ready=True;st.source_clear_pending=True
    s.auto._clear_resource(old)
    assert st.source_clear_pending and st.source_ready and st.source_spec=='A'
    assert c.rcs_bridge.bound(1,'source')['id']==second


def test_cancelled_remote_task_requires_review_instead_of_finishing(auto):
    c,s,server=auto;configure(s,server,task_query=True)
    cfg=deepcopy(s.config);cfg['automation']['positions']['1.source']['wait_verified']=False;s.save_config(cfg)
    s.auto.start(positions_checked=True);task=s.prepare(1,carrier='001768',manual=True);drain(s)
    with server.lock:server.tasks[task]['taskStatus']='CANCELLED'
    wait(lambda:s.jobs[task]['needs_review'],10)
    assert s.jobs[task]['physical']=='INBOUND' and not any(r['path'].endswith('/continue') for r in server.requests)


def test_unverified_arrival_can_still_be_confirmed_manually(tmp_path):
    server=AutoRcsServer();s=RcsService(tmp_path/'rcs');directory=tmp_path/'rig';directory.mkdir();rig=Rig(directory,auto_ready=False)
    c=rig.c;c.attach_rcs(s);configure(s,server,production=True)
    cfg=deepcopy(s.config)
    for rule in cfg['automation']['positions'].values():rule['arrival_verified']=False
    s.save_config(cfg);s.auto.start(positions_checked=True)
    try:
        c.rcs_bridge.retry_pending();wait(lambda:all(j['continue_state']=='ACCEPTED' for j in s.jobs.values()),10)
        assert not rig.vision
        c.mark_source_ready(1);c.mark_output_ready(1);wait(lambda:rig.vision)
        assert not c.stations[1].alarm
        assert all(j['automation'].get('arrival_manual_confirmed') for j in s.jobs.values())
    finally:rig.close();server.close()


def test_transient_empty_reads_hold_then_resume_without_false_departure(tmp_path):
    server=AutoRcsServer();s=RcsService(tmp_path/'rcs');directory=tmp_path/'rig';directory.mkdir();rig=Rig(directory,auto_ready=False)
    c=rig.c;c.attach_rcs(s);configure(s,server,production=True);s.auto.start(positions_checked=True)
    try:
        c.rcs_bridge.retry_pending();wait(lambda:rig.vision,10)
        server.mode['position_override']=dict(siteName='',siteCode='')
        wait(lambda:any(v.get('error') for v in s.auto.positions.values()),5)
        rig.detect();assert not rig.robot and not c.stations[1].alarm
        assert not any(j['physical']=='DEPARTED' for j in s.jobs.values())
        server.mode['position_override']={};wait(lambda:len(rig.vision)>=2,10)
        rig.detect();wait(lambda:rig.robot,5)
        assert c.stations[1].cursor==0
    finally:rig.close();server.close()


def test_two_skus_prefetch_waits_for_clear_and_keeps_one_output_pallet(tmp_path):
    from dataclasses import replace
    server=AutoRcsServer();server.mode['hold_return']=True
    s=RcsService(tmp_path/'rcs');directory=tmp_path/'rig';directory.mkdir();rig=Rig(directory,auto_ready=False)
    c=rig.c;st=c.stations[1]
    st.plan.specs={'A':replace(st.plan.specs['A'],quantity=1),'B':replace(st.plan.specs['A'],code='B',quantity=1)}
    st.plan.placements[1]=replace(st.plan.placements[1],spec_code='B');st.plan.delivery_sequence=['A','B']
    c.attach_rcs(s);configure(s,server,production=True);cfg=deepcopy(s.config);cfg['auto_prefetch']=True;s.save_config(cfg)
    s.auto.start(positions_checked=True)
    try:
        c.rcs_bridge.retry_pending();wait(lambda:rig.vision,10)
        wait(lambda:any(j['kind']=='DELIVERY' and j['sku']=='B' for j in s.jobs.values()),5)
        b=next(j for j in s.jobs.values() if j['kind']=='DELIVERY' and j['sku']=='B')
        assert b['continue_state']=='NONE'
        rig.detect();wait(lambda:rig.robot);c.handle_robot_line('PICKED,1');c.handle_robot_line('PLACED,1')
        wait(lambda:len(rig.vision)>=2,12)
        assert b['physical']=='AT_SOURCE'
        assert any(j['kind']=='RETURN' and j['sku']=='A' and j['physical']=='DEPARTED' for j in s.jobs.values())
        assert len([j for j in s.jobs.values() if j['kind']=='DELIVERY' and j['position']=='output'])==1
        rig.detect();wait(lambda:len(rig.robot)==2);c.handle_robot_line('PICKED,1');c.handle_robot_line('PLACED,1')
        server.mode['hold_return']=False
        wait(lambda:len([j for j in s.jobs.values() if j['kind']=='RETURN' and j['physical']=='RELEASED'])==3,15)
    finally:rig.close();server.close()
