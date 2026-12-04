"""Qt signal boundary for service startup and read-only monitoring."""
from __future__ import annotations

import hashlib
import os
import threading

from PySide6.QtCore import QObject, Signal, QTimer
from PySide6.QtWidgets import (QApplication, QDialog, QHBoxLayout, QLabel,
                              QPlainTextEdit, QProgressBar, QPushButton, QVBoxLayout)

from .service_runtime import LocalServiceRuntime
from .single_instance import SingleInstanceGuard


class ServiceMonitor(QObject):
    changed = Signal(object)

    def __init__(self, runtime, *, interval=3.0):
        super().__init__()
        self.runtime = runtime
        self.interval = interval
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._prepare = threading.Event()
        self._thread = None

    def start(self):
        if self._thread is not None:
            return
        self._prepare.set()
        self._thread = threading.Thread(target=self._run, name='viewer-service-status', daemon=True)
        self._thread.start()

    def retry(self):
        self._prepare.set()
        self._wake.set()

    def stop(self):
        # Do not wait for an OS probe on the GUI thread; never stop the service.
        self._stop.set()
        self._wake.set()

    def _publish(self, state):
        if not self._stop.is_set():
            try:
                self.changed.emit(state)
            except RuntimeError:  # Application/receiver already destroyed.
                self.stop()

    def _run(self):
        while not self._stop.is_set():
            if self._prepare.is_set():
                self._prepare.clear()
                state = self.runtime.prepare(self._publish)
            else:
                state = self.runtime.check()
            self._publish(state)
            self._wake.wait(self.interval)
            self._wake.clear()


def describe_state(state):
    service = state.get('service') or {}
    disposition = '本次启动成功' if service.get('disposition') == 'started' else '复用已运行实例'
    lines = [state.get('message', '正在检查'), state.get('detail', ''),
             '地址：' + state.get('address', ''), '配置：' + state.get('config_path', '')]
    if service:
        packaged = bool(service.get('build_id'))
        lines += [disposition, 'PID：' + str(service.get('pid', '')),
                  ('程序：' if packaged else '源码：') + str(service.get('code_source', '')),
                  ('实现标识：' if packaged else '源码摘要：') + str(service.get('implementation_digest', ''))]
        if packaged:
            lines.append('构建编号：' + str(service['build_id']))
    lines += ['日志目录：' + state.get('log_directory', ''),
              '关闭此窗口不会停止共享服务；本窗口不重启服务、不取消订单。']
    return '\n'.join(line for line in lines if line)


class ServiceStatusDialog(QDialog):
    def __init__(self, monitor, parent=None):
        super().__init__(parent)
        self.setWindowTitle('算法服务启动状态')
        self.resize(640, 330)
        self.monitor = monitor
        layout = QVBoxLayout(self)
        self.label = QLabel('正在检查算法服务…')
        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        layout.addWidget(self.label)
        layout.addWidget(self.progress)
        layout.addWidget(self.details, 1)
        buttons = QHBoxLayout()
        self.retry_button = QPushButton('重试')
        self.log_button = QPushButton('打开日志目录')
        close = QPushButton('关闭')
        for button in (self.retry_button, self.log_button, close):
            buttons.addWidget(button)
        layout.addLayout(buttons)
        self.retry_button.clicked.connect(monitor.retry)
        self.log_button.clicked.connect(self._open_logs)
        close.clicked.connect(self.close)
        monitor.changed.connect(self.show_state)

    def _open_logs(self):
        path = self.monitor.runtime.log_directory
        path.mkdir(parents=True, exist_ok=True)
        os.startfile(str(path))

    def show_state(self, state):
        busy = state['state'] in {'checking', 'starting'}
        ready = state['state'] == 'ready'
        service = state.get('service') or {}
        self.label.setText(('启动成功 · 已核验就绪' if service.get('disposition') == 'started'
                            else '已运行 · 已核验就绪') if ready else state['message'])
        self.progress.setRange(0, 0 if busy else 100)
        self.progress.setValue(100 if ready else 0)
        self.retry_button.setEnabled(not busy)
        self.details.setPlainText(describe_state(state))


def show_service_start_dialog(config=None):
    runtime = LocalServiceRuntime(config=config)
    name = hashlib.sha256(str(runtime.root).casefold().encode('utf8')).hexdigest()[:16]
    guard = SingleInstanceGuard('Local\\PalletizingServiceStatus.' + name, '算法服务启动状态')
    if not guard.acquire():
        guard.activate_existing_window()
        return 0
    monitor = ServiceMonitor(runtime)
    try:
        app = QApplication.instance() or QApplication([])
        dialog = ServiceStatusDialog(monitor)
        dialog.show()
        QTimer.singleShot(0, monitor.start)
        return app.exec()
    finally:
        monitor.stop()
        guard.release()
