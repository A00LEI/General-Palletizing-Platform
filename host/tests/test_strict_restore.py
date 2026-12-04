from copy import deepcopy
import hashlib
import json

import pytest

from pallet_host.agv import SimulatedAGVAdapter
from pallet_host.async_controller import AsyncMasterController
from pallet_host.controller import ControllerError
from pallet_host.models import StationContext
from pallet_host.persistence import JsonStateStore
from .test_v3_contract import _config, _multi_result, _submit_and_finish


@pytest.mark.parametrize('fault',['none','old_mode','tampered_cache','height_violation'])
def test_restart_strict_admission_blocks_invalid_active_and_queued_plans(tmp_path,fault):
    config=_config(tmp_path)
    state=JsonStateStore(tmp_path/'state.json')
    result_path=tmp_path/'output/result.json'
    _multi_result(result_path)
    payload=json.loads(result_path.read_text(encoding='utf8'))
    third=deepcopy(payload['pallets'][1])
    third['pallet_id']=3
    third['placements'][0]['order_id']='C'
    payload['pallets'].append(third)
    payload['orders'].append(dict(payload['orders'][1],order_id='C'))
    result_path.write_text(json.dumps(payload),encoding='utf8')
    sent={'vision':[],'robot':[],'algorithm':[]}
    first=AsyncMasterController(config,state,SimulatedAGVAdapter())
    first.set_senders(*(lambda line,key=key:not sent[key].append(line) for key in sent))
    try:
        _submit_and_finish(first,sent,result_path)
        assert len(first._pending_pallet_plans)==1
    finally:
        first.shutdown()
    saved=state.load()
    if fault=='old_mode':
        payload['settings']['strict_construction_height']=False
    elif fault=='height_violation':
        source=payload['pallets'][0]['placements']
        source.append(dict(source[0],sequence=2,origin=[0,0,100],placement_pose=[50,40,160,0,0,0]))
        source.append(dict(source[0],sequence=3,origin=[200,0,0]))
    if fault in ('old_mode','height_violation'):
        result_path.write_text(json.dumps(payload),encoding='utf8')
        digest=hashlib.sha256(result_path.read_bytes()).hexdigest()
        for station in saved['stations'].values():
            if station.get('plan'):
                station['plan']['result_sha256']=digest
        for plan in saved['v3_pallet_queue']:
            plan['result_sha256']=digest
    if fault=='tampered_cache':
        saved['v3_pallet_queue'][0]['placements'][0]['placement_pose'][2]+=100
    state.save(saved)
    agv=SimulatedAGVAdapter()
    second=AsyncMasterController(config,state,agv)
    try:
        assert all(s.state.value=='RECOVERY_REQUIRED' for s in second.stations.values())
        if fault=='none':
            assert not second._strict_restore_errors
        else:
            assert second._strict_restore_errors
            assert all(s.alarm['code']=='STRICT_PLAN_RECOVERY' for s in second.stations.values())
            for recover in (second.recover_as_placed,second.recover_as_cleared):
                with pytest.raises(ControllerError,match='不能直接恢复执行'):
                    recover(1)
            second.stations[1]=StationContext(1)
            second._assign_queued_pallets_locked()
            assert second.stations[1].plan is None and len(second._pending_pallet_plans)==1
        assert not agv.history
    finally:
        second.shutdown()
