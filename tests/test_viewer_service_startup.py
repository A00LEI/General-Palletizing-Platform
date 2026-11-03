"""Startup orchestration must never interrupt shared algorithm tasks."""
import importlib.util
import json
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from palletizing_viewer.service_runtime import LocalServiceRuntime


@pytest.fixture
def runtime(tmp_path):
    config = tmp_path / 'algorithm/service_config.json'
    config.parent.mkdir()
    config.write_text(json.dumps(dict(host='127.0.0.1', port=19000)), encoding='utf8')
    calls = []
    identity = dict(pid=71, instance_id='first', implementation_digest='current', code_source='service.py')
    def perform(action, path, *, on_progress):
        calls.append(action)
        assert action == 'start'  # No restart, stop, task cancellation or submission.
        on_progress('starting')
        return dict(identity)
    def probe(path):
        calls.append('probe')
        return dict(identity)
    def verify(path):
        calls.append('verify')
        return dict(identity)
    control = SimpleNamespace(perform=perform, probe=probe, verify=verify)
    return LocalServiceRuntime(root=tmp_path, config=config, controller=control), calls, identity


def test_absent_service_preparation_has_progress_and_never_restart(runtime):
    runtime, calls, _ = runtime
    states = []
    result = runtime.prepare(states.append)
    assert [s['state'] for s in states] == ['checking', 'starting']
    assert result['state'] == 'ready'
    assert result['service']['disposition'] == 'started'
    assert calls == ['start']


def test_same_instance_heartbeats_do_not_repeat_os_scan_and_new_instance_does(runtime):
    runtime, calls, identity = runtime
    runtime.prepare()
    for _ in range(3):
        assert runtime.check()['state'] == 'ready'
    assert calls == ['start', 'probe', 'probe', 'probe']
    identity['instance_id'] = 'new'
    assert runtime.check()['state'] == 'ready'
    assert calls[-2:] == ['probe', 'verify']


def test_existing_service_reuse_does_not_report_a_new_start(runtime):
    runtime, calls, identity = runtime
    def reuse(action, config, **kwargs):
        calls.append(action)
        return identity
    runtime.controller.perform = reuse
    assert runtime.prepare()['service']['disposition'] == 'reused'
    assert calls == ['start']


@pytest.mark.parametrize('message', ['19000不是当前配置实例',
                                  '算法端口被无法核验的进程占用', 'Viewer地址与本机服务配置不一致'])
def test_stale_foreign_or_wrong_config_never_stopped(runtime, message):
    runtime, calls, _ = runtime
    def refuse(action, *args, **kwargs):
        calls.append(action)
        raise RuntimeError(message)
    runtime.controller.perform = refuse
    assert runtime.prepare()['state'] == 'incompatible'
    assert calls == ['start']


def test_unknown_busy_operation_does_not_force_or_loop_restart(runtime):
    runtime, calls, _ = runtime
    def busy(action, *args, **kwargs):
        calls.append(action)
        raise RuntimeError('另一个服务启动/停止操作尚未结束')
    runtime.controller.perform = busy
    assert runtime.prepare()['state'] == 'checking'
    assert calls == ['start']


def test_disconnect_and_preflight_failure_do_not_submit_or_resubmit(runtime):
    runtime, calls, _ = runtime
    runtime.prepare()
    def disconnected(config):
        raise ConnectionRefusedError('test disconnect')
    runtime.controller.probe = disconnected
    assert runtime.check()['state'] == 'offline'
    with pytest.raises(RuntimeError, match='连接中断'):
        runtime.require_ready()
    assert calls == ['start']


def test_remote_or_port_mismatch_never_launches_local_process(runtime):
    runtime, calls, _ = runtime
    for host, port in [('192.0.2.1', 9000), ('127.0.0.1', 9100)]:
        runtime.host, runtime.port = host, port
        assert runtime.prepare()['state'] == 'incompatible'
    assert not calls


@pytest.fixture
def qt(monkeypatch):
    widgets = pytest.importorskip('PySide6.QtWidgets')
    monkeypatch.setenv('QT_QPA_PLATFORM', 'offscreen')
    import palletizing_viewer.qt_app as ui
    from palletizing_viewer.settings import DEFAULT_UI_SETTINGS
    monkeypatch.setattr(ui, 'load_ui_settings', lambda: dict(DEFAULT_UI_SETTINGS))
    app = widgets.QApplication.instance() or widgets.QApplication([])
    return app, ui




def test_monitor_is_nonblocking_and_closing_does_not_stop_shared_service(qt, runtime):
    from PySide6.QtCore import QTimer
    from palletizing_viewer.service_status import ServiceMonitor
    app, ui = qt
    backend, calls, _ = runtime
    original = backend.controller.perform
    entered = threading.Event()
    def slow(*a, **k):
        entered.set()
        time.sleep(.25)
        return original(*a, **k)
    backend.controller.perform = slow
    monitor = ServiceMonitor(backend, interval=.05)
    window = ui.WorkbenchWindow(service_monitor=monitor)
    ticks = []
    timer = QTimer()
    timer.timeout.connect(lambda: ticks.append(1))
    timer.start(10)
    deadline = time.monotonic() + 2
    while not entered.is_set() and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(.005)
    while len(ticks) < 3 and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(.005)
    assert len(ticks) >= 3
    start = time.monotonic()
    window.close()
    assert time.monotonic() - start < .2
    timer.stop()
    monitor._thread.join(2)
    assert not monitor._thread.is_alive()
    assert all(action not in calls for action in ('stop', 'restart', 'cancel_task'))


def test_manual_dialog_feedback_and_close_are_non_destructive(qt, runtime):
    from palletizing_viewer.service_status import ServiceMonitor, ServiceStatusDialog
    app, _ = qt
    backend, calls, _ = runtime
    monitor = ServiceMonitor(backend)
    dialog = ServiceStatusDialog(monitor)
    try:
        dialog.show_state(backend._state('starting', '正在启动'))
        assert dialog.progress.maximum() == 0
        state = backend.prepare()
        dialog.show_state(state)
        assert '启动成功' in dialog.label.text()
        assert 'PID：71' in dialog.details.toPlainText()
        dialog.show_state(backend.check())
        assert '已运行' in dialog.label.text()
        dialog.show_state(backend._state('error', '准备失败', detail='test failure'))
        assert 'test failure' in dialog.details.toPlainText()
        assert dialog.retry_button.isEnabled()
    finally:
        dialog.close()
        monitor.stop()
        app.processEvents()
    assert calls == ['start', 'probe']


def test_planning_worker_preflight_prevents_submission(qt):
    _, ui = qt
    errors = []
    def reject(): raise RuntimeError('source changed')
    engine = SimpleNamespace(optimize=lambda *a, **k: pytest.fail('No stale submission'))
    worker = ui.PlanningWorker(engine, [], ui.PlanningConfig(), preflight=reject)
    worker.failed.connect(errors.append)
    worker.run()
    assert errors == ['source changed']


def test_real_main_enables_management_but_duplicate_does_not_create_window(qt, monkeypatch):
    _, ui = qt
    class Duplicate:
        def __init__(self, *a): pass
        def acquire(self): return False
        def activate_existing_window(self): pass
    monkeypatch.setattr(ui, 'SingleInstanceGuard', Duplicate)
    monkeypatch.setattr(ui, 'WorkbenchWindow', lambda *a, **k: pytest.fail('Duplicate startup must not prepare service'))
    assert ui.main() == 0




def test_ready_gate_completion_and_disconnect(qt):
    from PySide6.QtCore import QObject, Signal
    from palletizing_algorithm import PackingResult
    app, ui = qt
    class Monitor(QObject):
        changed = Signal(object)
        def __init__(self):
            super().__init__()
            self.stops = self.retries = 0
            self.runtime = SimpleNamespace(require_ready=lambda: None)
        def start(self):
            self.changed.emit(dict(state='checking', message='正在检查'))
        def retry(self): self.retries += 1
        def stop(self): self.stops += 1
    monitor = Monitor()
    window = ui.WorkbenchWindow(service_monitor=monitor)
    try:
        app.processEvents()
        assert not window.optimize_button.isEnabled()
        assert window.import_button.isEnabled() and window.open_result_button.isEnabled()
        monitor.changed.emit(dict(state='ready', message='算法就绪'))
        assert window.optimize_button.isEnabled()
        assert '就绪' in window.connection_label.text()
        monitor.changed.emit(dict(state='incompatible', message='算法服务不匹配'))
        assert not window.optimize_button.isEnabled()
        result = PackingResult(window._planning_config().pallet, list(window.orders), [])
        window._on_completed(result)
        window._release_worker()
        assert not window.optimize_button.isEnabled()
        window.engine.optimize = lambda *a, **k: pytest.fail('Not ready must not plan')
        window._start_planning()
        window.service_retry_button.click()
        assert monitor.retries == 1
    finally:
        window.close()
        app.processEvents()
    assert monitor.stops == 1
