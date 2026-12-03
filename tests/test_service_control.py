import hashlib
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys

import pytest

from palletizing_algorithm import service_control as control


@pytest.fixture
def maintenance(tmp_path, monkeypatch):
    monkeypatch.setenv('PALLETIZING_PLATFORM_ROOT', str(tmp_path))
    config = tmp_path / 'service.json'
    config.write_text(json.dumps(dict(host='127.0.0.1', port=19000,
                                     state_directory='state', output_directory='results')), encoding='utf8')
    state = tmp_path / 'state/tasks.json'
    state.parent.mkdir()
    state.write_text(json.dumps(dict(protocol_version=3, tasks=[])), encoding='utf8')
    identity = dict(pid=71, instance_id='original', config_path=str(config),
                    code_source=str(Path(control.__file__).with_name('service.py')),
                    config_sha256=hashlib.sha256(config.read_bytes()).hexdigest(),
                    implementation_digest='older-code')
    events = []
    class Process:
        def __init__(self, pid): events.append(('open', pid))
        def suspend(self): events.append('suspend')
        def terminate(self): events.append('terminate')
        def close(self): events.append('close/resume')
    monkeypatch.setattr(control.local_service, 'probe', lambda _: dict(identity))
    monkeypatch.setattr(control, '_WindowsProcess', Process)
    monkeypatch.setattr(control, '_process_info', lambda *args: {})
    monkeypatch.setattr(control, '_verify_process', lambda *args: events.append('verify'))
    return config, state, identity, events


@pytest.mark.parametrize('state', ['queued', 'running', 'unknown'])
@pytest.mark.parametrize('action', ['stop', 'restart'])
def test_busy_or_unknown_task_restores_service_without_stopping(maintenance, state, action, monkeypatch):
    config, path, _, events = maintenance
    path.write_text(json.dumps(dict(protocol_version=3, tasks=[dict(state=state)])), encoding='utf8')
    monkeypatch.setattr(control.local_service, 'perform', lambda *args: pytest.fail('Must not start'))
    with pytest.raises(RuntimeError, match='未关闭服务'):
        control.perform(action, config)
    assert events == [('open', 71), 'verify', 'suspend', 'close/resume']
    assert not config.with_suffix('.start.lock').exists()


def test_task_appearing_during_identity_lookup_prevents_stop(maintenance, monkeypatch):
    config, path, _, events = maintenance
    def lookup(*args):
        path.write_text(json.dumps(dict(protocol_version=3, tasks=[dict(state='queued')])), encoding='utf8')
        return {}
    monkeypatch.setattr(control, '_process_info', lookup)
    with pytest.raises(RuntimeError, match='还有 1 个'):
        control.perform('stop', config)
    assert 'terminate' not in events


@pytest.mark.parametrize('damage', ['missing', 'invalid-json', 'missing-tasks'])
def test_unverifiable_task_store_resumes_service(maintenance, damage):
    config, path, _, events = maintenance
    if damage == 'missing':
        path.unlink()
    else:
        path.write_text('bad' if damage == 'invalid-json' else '{}', encoding='utf8')
    with pytest.raises((RuntimeError, ValueError, OSError)):
        control.perform('stop', config)
    assert events[-1] == 'close/resume'
    assert 'terminate' not in events


@pytest.mark.parametrize('field', ['config_path', 'code_source', 'config_sha256'])
def test_foreign_or_config_changed_instance_never_touched(maintenance, field):
    config, _, identity, events = maintenance
    identity[field] = 'foreign'
    with pytest.raises(RuntimeError, match='未关闭服务'):
        control.perform('stop', config)
    assert events == []


def test_replaced_instance_and_os_lookup_failure_never_stopped(maintenance, monkeypatch):
    config, _, identity, events = maintenance
    def lookup(*args):
        identity['instance_id'] = 'replacement'
        return {}
    monkeypatch.setattr(control, '_process_info', lookup)
    with pytest.raises(RuntimeError, match='实例已变化'):
        control.perform('stop', config)
    assert 'suspend' not in events
    assert 'terminate' not in events
    monkeypatch.setattr(control, '_process_info', lambda *args: (_ for _ in ()).throw(PermissionError()))
    with pytest.raises(PermissionError):
        control.perform('stop', config)
    assert events[-1] == 'close/resume'


def test_existing_operation_lock_is_preserved(maintenance):
    config, _, _, events = maintenance
    lock = config.with_suffix('.start.lock')
    lock.write_text('another operation', encoding='utf8')
    with pytest.raises(RuntimeError, match='另一服务操作'):
        control.perform('restart', config)
    assert lock.read_text(encoding='utf8') == 'another operation'
    assert events == []


def test_inspect_never_starts_or_stops_and_reports_old_code(maintenance, monkeypatch):
    config, _, _, events = maintenance
    assert control.inspect(config)['state'] == 'outdated'
    monkeypatch.setattr(control.local_service, 'probe', lambda _: (_ for _ in ()).throw(ConnectionRefusedError()))
    assert control.inspect(config)['state'] == 'stopped'
    assert control.perform('stop', config)['state'] == 'stopped'
    assert events == []


@pytest.mark.skipif(os.name != 'nt', reason='Windows process ownership verification')
def test_windows_command_line_requires_service_module_and_exact_config(tmp_path):
    config = (tmp_path / 'folder with spaces/service.json').resolve()
    executable = Path(sys.executable).resolve()
    process = type('Process', (), dict(executable=lambda _: executable))()
    info = dict(ExecutablePath=str(executable), CommandLine=f'"{executable}" -B -m palletizing_algorithm --config "{config}"')
    control._verify_process(process, info, config)
    for command in [info['CommandLine'].replace('palletizing_algorithm', 'palletizing_viewer.main'),
                    info['CommandLine'].replace('service.json', 'foreign.json')]:
        with pytest.raises(RuntimeError, match='启动命令'):
            control._verify_process(process, dict(info, CommandLine=command), config)
    with pytest.raises(RuntimeError, match='Python 环境'):
        control._verify_process(process, dict(info, ExecutablePath=str(tmp_path / 'python.exe')), config)


@pytest.mark.skipif(os.name != 'nt', reason='Windows service maintenance integration')
def test_real_isolated_lifecycle_old_code_busy_tasks_and_result_preservation(tmp_path, monkeypatch):
    """Copy code so even an actual version-drift test never edits the workspace service."""
    monkeypatch.setenv('PALLETIZING_PLATFORM_ROOT', str(tmp_path))
    package = tmp_path / 'code/palletizing_algorithm'
    shutil.copytree(Path(control.__file__).parent, package, ignore=shutil.ignore_patterns('__pycache__'))
    with socket.socket() as listener:
        listener.bind(('127.0.0.1', 0))
        port = listener.getsockname()[1]
    config = tmp_path / 'service.json'
    config.write_text(json.dumps(dict(host='127.0.0.1', port=port, state_directory='state',
                                     output_directory='results', max_workers=1)), encoding='utf8')
    script = r'''
import hashlib, json, os, signal, sys, time
from pathlib import Path
from palletizing_algorithm import service_control as control, local_service
from palletizing_algorithm.client import AlgorithmServiceClient
config = Path(sys.argv[1])
client = AlgorithmServiceClient('127.0.0.1', json.loads(config.read_text())['port'])
evidence = {}
source = Path(control.__file__).with_name('service.py')
try:
    assert control.inspect(config)['state'] == 'stopped'
    first = control.perform('start', config)
    evidence['first_pid'] = first['service']['pid']
    assert control.perform('start', config)['service']['instance_id'] == first['service']['instance_id']
    plan = dict(pallet={}, cartons=[dict(sku='GENERIC', length=200, width=150, height=100, quantity=2)],
                settings=dict(worker_count=1, time_limit_seconds=None, max_search_nodes=None))
    task_id = client.submit_plan('maintenance-smoke', plan)['task']['task_id']
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline and client.get_task(task_id)['task']['state'] in ('queued', 'running'):
        time.sleep(.05)
    task = client.get_task(task_id)['task']
    assert task['state'] == 'succeeded', task
    result = Path(task['result_path'])
    result_hash = hashlib.sha256(result.read_bytes()).hexdigest()
    source.write_bytes(source.read_bytes() + b'\n# isolated maintenance version drift\n')
    assert control.inspect(config)['state'] == 'outdated'
    try:
        control.perform('start', config)
        raise AssertionError('Start must not replace an outdated service')
    except RuntimeError:
        pass
    second = control.perform('restart', config)
    assert second['state'] == 'ready'
    assert second['service']['instance_id'] != first['service']['instance_id']
    evidence['restarted_pid'] = second['service']['pid']
    evidence['old_digest'] = first['service']['implementation_digest']
    evidence['new_digest'] = second['service']['implementation_digest']
    assert evidence['old_digest'] != evidence['new_digest']
    assert hashlib.sha256(result.read_bytes()).hexdigest() == result_hash
    assert client.get_task(task_id)['task']['state'] == 'succeeded'
    new_task = client.submit_plan('after-restart', plan)['task']['task_id']
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline and client.get_task(new_task)['task']['state'] in ('queued', 'running'):
        time.sleep(.05)
    assert client.get_task(new_task)['task']['state'] == 'succeeded'
    assert client.get_result(new_task)['result']['quality']['source_digest'] == evidence['new_digest']
    assert control.perform('stop', config)['state'] == 'stopped'
    assert control.inspect(config)['state'] == 'stopped'
    assert control.perform('stop', config)['state'] == 'stopped'
    # Queue deterministically, with no planning child; stopping must resume the
    # service so the same queued task is still queryable after both rejections.
    payload = json.loads(config.read_text())
    payload['max_workers'] = 0
    config.write_text(json.dumps(payload))
    busy = control.perform('restart', config)
    queued = client.submit_plan('queued-protection', plan)['task']['task_id']
    for action in ('stop', 'restart'):
        try:
            control.perform(action, config)
            raise AssertionError('Busy service must not stop')
        except RuntimeError as error:
            assert '未关闭服务' in str(error), str(error)
        assert client.ping()['service']['instance_id'] == busy['service']['instance_id']
        assert client.get_task(queued)['task']['state'] == 'queued'
    client.cancel_task(queued)  # Explicit cleanup of this test-created task only.
    control.perform('stop', config)
    evidence['busy_task_preserved'] = True
    evidence['historical_result_sha256'] = result_hash
    print(json.dumps(evidence))
finally:
    try:
        identity = local_service.probe(config)
    except ConnectionRefusedError:
        identity = None
    if identity and Path(identity['config_path']) == config and Path(identity['code_source']) == source:
        os.kill(identity['pid'], signal.SIGTERM)
'''
    result = subprocess.run([sys.executable, '-B', '-c', script, str(config)], cwd=tmp_path,
                            env=dict(os.environ, PYTHONPATH=str(package.parent), PYTHONIOENCODING='utf-8'),
                            capture_output=True, text=True, encoding='utf-8', timeout=100)
    (tmp_path / 'maintenance-integration.log').write_text(result.stdout + result.stderr, encoding='utf8')
    assert result.returncode == 0, result.stdout + result.stderr
    evidence = json.loads(result.stdout)
    assert evidence['busy_task_preserved']
