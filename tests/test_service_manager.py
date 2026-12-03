import threading
import time

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from palletizing_viewer.service_manager import ServiceManagerDialog


def test_manager_buttons_are_explicit_async_and_close_does_not_stop_service(tmp_path, monkeypatch):
    monkeypatch.setenv('QT_QPA_PLATFORM', 'offscreen')
    app = QApplication.instance() or QApplication([])
    calls = []
    release = threading.Event()
    class Controller:
        @staticmethod
        def inspect(config):
            calls.append('inspect')
            return dict(state='stopped', message='算法服务已关闭', service={})
        @staticmethod
        def perform(action, config, *, on_progress):
            calls.append(action)
            on_progress('正在检查任务')
            release.wait(2)
            if action == 'stop':
                raise RuntimeError('还有 1 个运行中的任务；未关闭服务。')
            return dict(state='ready', message='算法就绪 · 版本已匹配',
                        service=dict(pid=71, implementation_digest='current'), current_digest='current')
    def wait_until(condition):
        deadline = time.monotonic() + 3
        while not condition() and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(.005)
        assert condition()
    dialog = ServiceManagerDialog(tmp_path / 'service.json', controller=Controller)
    dialog.show()
    try:
        wait_until(lambda: calls == ['inspect'] and not dialog._busy)
        assert '已关闭' in dialog.label.text()
        ticks = []
        timer = QTimer()
        timer.timeout.connect(lambda: ticks.append(1))
        timer.start(10)
        dialog.actions['restart'].click()
        wait_until(lambda: 'restart' in calls and len(ticks) >= 3)
        assert not any(button.isEnabled() for button in dialog.actions.values())
        dialog.close()
        dialog.reject()
        assert dialog.isVisible()  # Cannot abandon an in-flight maintenance operation.
        release.set()
        wait_until(lambda: not dialog._busy)
        assert '版本已匹配' in dialog.label.text()
        assert 'PID：71' in dialog.details.toPlainText()
        dialog.actions['stop'].click()
        wait_until(lambda: not dialog._busy)
        assert '未关闭服务' in dialog.label.text()
        dialog.actions['start'].click()
        wait_until(lambda: not dialog._busy)
        timer.stop()
    finally:
        release.set()
        if dialog._thread:
            dialog._thread.join(3)
        app.processEvents()
        dialog.close()
        app.processEvents()
    assert calls == ['inspect', 'restart', 'stop', 'start']
