import json
import os
import signal
import socket
import time
from pathlib import Path

import pytest
from palletizing_algorithm import local_service
from palletizing_algorithm.client import AlgorithmServiceClient


def test_start_reuse_config_drift_and_shared_task_protection(tmp_path,monkeypatch):
    monkeypatch.setenv('PALLETIZING_PLATFORM_ROOT',str(tmp_path))
    with socket.socket() as s:
        s.bind(('127.0.0.1',0));port=s.getsockname()[1]
    config=tmp_path/'service.json'
    payload=dict(host='127.0.0.1',port=port,state_directory='state',output_directory='results')
    config.write_text(json.dumps(payload),encoding='utf8')
    identity=None
    try:
        events=[]
        identity=local_service.perform('start',config,on_progress=events.append)
        assert events==['starting']
        assert Path(identity['config_path'])==config
        assert local_service.perform('start',config)['instance_id']==identity['instance_id']
        client=AlgorithmServiceClient('127.0.0.1',port)
        plan=dict(pallet={},cartons=[dict(sku='GENERIC',length=200,width=150,height=100,quantity=2)],
            settings=dict(worker_count=1,time_limit_seconds=None,max_search_nodes=None))
        task=client.submit_plan('shared',plan)['task']['task_id']
        assert local_service.perform('start',config)['instance_id']==identity['instance_id']
        end=time.monotonic()+30
        while time.monotonic()<end and client.get_task(task)['task']['state'] in ('queued','running'):time.sleep(.05)
        assert client.get_task(task)['task']['state']=='succeeded'
        config.write_text(json.dumps(dict(payload,max_workers=2)),encoding='utf8')
        with pytest.raises(RuntimeError,match='配置实例'):local_service.perform('start',config)
        assert client.ping()['service']['instance_id']==identity['instance_id']
        assert client.get_task(task)['task']['state']=='succeeded'
    finally:
        # Only the test-created PID, verified against this temporary config.
        if identity and Path(identity['config_path'])==config:
            os.kill(identity['pid'],signal.SIGTERM)


def test_other_endpoint_or_active_start_lock_is_never_taken_over(tmp_path,monkeypatch):
    monkeypatch.setenv('PALLETIZING_PLATFORM_ROOT',str(tmp_path))
    config=tmp_path/'service.json';config.write_text(json.dumps(dict(host='192.0.2.1',port=19000)),encoding='utf8')
    with pytest.raises(ValueError):local_service.perform('start',config)
    config.write_text(json.dumps(dict(host='127.0.0.1',port=19000)),encoding='utf8')
    lock=config.with_suffix('.start.lock');lock.write_text('test-owned',encoding='utf8')
    monkeypatch.setattr(local_service,'verify',lambda p:(_ for _ in ()).throw(ConnectionRefusedError()))
    with pytest.raises(RuntimeError,match='另一个服务'):local_service.perform('start',config)
    assert lock.read_text(encoding='utf8')=='test-owned'


def test_auto_prepare_cannot_write_another_projects_storage(tmp_path,monkeypatch):
    monkeypatch.setenv('PALLETIZING_PLATFORM_ROOT',str(tmp_path))
    config=tmp_path/'service.json'
    config.write_text(json.dumps(dict(host='127.0.0.1',port=19000,
        state_directory='../foreign-state',output_directory='results')),encoding='utf8')
    monkeypatch.setattr(local_service,'verify',lambda *a:pytest.fail('No connection before storage validation'))
    with pytest.raises(ValueError,match='数据根目录内'):local_service.perform('start',config)
