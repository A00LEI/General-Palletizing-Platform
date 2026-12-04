"""A physically departed, B arrives first, then operator clears A in production."""
from copy import deepcopy
from dataclasses import replace
import json
import pytest

from .test_light_plc import Rig
from .test_rcs import wait,drain
from .rcs_auto_fixture import AutoRcsServer,configure
from pallet_host.rcs_service import RcsService


@pytest.fixture(params=[False,True],ids=['single-rack','multiple-racks'])
def handover(tmp_path,request):
    server=AutoRcsServer();server.mode['hold_return']=True
    directory=tmp_path/'rig';directory.mkdir();r=Rig(directory,auto_ready=False)
    c=r.c;st=c.stations[1]
    st.plan.specs={'A':replace(st.plan.specs['A'],quantity=1),'B':replace(st.plan.specs['A'],code='B',quantity=1)}
    st.plan.placements[1]=replace(st.plan.placements[1],spec_code='B');st.plan.delivery_sequence=['A','B']
    s=RcsService(tmp_path/'rcs');c.attach_rcs(s);configure(s,server,production=True)
    cfg=deepcopy(s.config);cfg['auto_prefetch']=True
    cfg['sku_racks']['B']=['B001','B002'] if request.param else ['B001'];s.save_config(cfg)
    try:
        c.rcs_bridge.retry_pending();drain(s)
        c.mark_source_ready(1);c.mark_output_ready(1);wait(lambda:r.vision);drain(s)
        a=next(j for j in s.jobs.values() if j['kind']=='DELIVERY' and j['sku']=='A')
        b=next(j for j in s.jobs.values() if j['kind']=='DELIVERY' and j['sku']=='B')
        r.detect();wait(lambda:r.robot);c.handle_robot_line('PICKED,1');c.handle_robot_line('PLACED,1')
        assert st.source_spec=='A' and st.source_clear_pending and st.cursor==1
        ret=next(j for j in s.jobs.values() if j['kind']=='RETURN' and j['sku']=='A')
        s.retry(ret['id'],confirmed=True,manual=True);drain(s)
        # Operator/RCS confirms real departure, but production clear has not been clicked.
        s.record_departed(ret['id'],confirmed=True);c.rcs_bridge.logistics_departed(ret['id'])
        s.continue_transport(b['id'],confirmed=True,manual=True);drain(s)
        s.record_arrived(b['id'],confirmed=True)
        yield r,s,server,a,b,ret
    finally:r.close();server.close()


def test_new_prefetch_arrives_before_production_old_clear(handover,tmp_path):
    r,s,server,a,b,ret=handover;c=r.c;st=c.stations[1]
    before=deepcopy(s.snapshot());c.mark_source_cleared(1)
    after=deepcopy(s.snapshot());error=''
    try:c.mark_source_ready(1)
    except Exception as exc:error=str(exc)
    (tmp_path/'diagnosis.json').write_text(json.dumps(dict(before=before,after=after,error=error,cursor=st.cursor),ensure_ascii=False,indent=2),encoding='utf8')
    assert b['physical']=='AT_SOURCE',error
    assert not error,error
    wait(lambda:len(r.vision)==2)
    assert st.source_spec=='B' and st.source_ready and st.cursor==1
    assert len([j for j in s.jobs.values() if j['kind']=='DELIVERY' and j['sku']=='B'])==1
    assert a['physical']=='DEPARTED' and ret['physical']=='DEPARTED'


def test_repeated_old_clear_does_not_retire_new_ready_material(handover):
    from pallet_host.controller import ControllerError
    r,s,_,_,b,_=handover;c=r.c;c.mark_source_cleared(1);c.mark_source_ready(1)
    with pytest.raises(ControllerError):c.mark_source_cleared(1)
    assert b['physical']=='AT_SOURCE' and c.stations[1].source_ready and c.stations[1].source_spec=='B'


def test_parent_identity_preserves_new_episode_even_when_sku_is_equal(handover):
    r,s,_,a,b,ret=handover
    # Resource identity, rather than a coincidentally equal SKU, must decide.
    s._change(lambda:b.update(sku='A',binding={**b['binding'],'sku':'A'},role='CURRENT'))
    r.c.rcs_bridge.cleared(1,'source')
    assert b['physical']=='AT_SOURCE' and a['physical']=='DEPARTED' and ret['physical']=='DEPARTED'


def test_other_output_pallet_is_not_cleared(handover):
    r,s,_,_,b,_=handover;st=r.c.stations[1]
    output=next(j for j in s.jobs.values() if j['kind']=='DELIVERY' and j['position']=='output')
    returned=s.request_return(1,position='output',carrier=output['carrier'])
    s.record_departed(returned,confirmed=True)
    new=deepcopy(output);new.update(id='test-new-output',carrier='E002',physical='AT_OUTPUT')
    new['binding']['pallet_no']=2
    s._change(lambda:s.jobs.update({new['id']:new}))
    r.c.rcs_bridge.cleared(1,'output')
    assert s.jobs[new['id']]['physical']=='AT_OUTPUT' and b['physical']=='AT_SOURCE'


def test_foreign_order_at_same_position_is_not_retired(handover):
    r,s,_,_,b,_=handover
    s._change(lambda:b.update(binding={**b['binding'],'order_id':'another-order'}))
    r.c.rcs_bridge.cleared(1,'source')
    assert b['physical']=='AT_SOURCE'
