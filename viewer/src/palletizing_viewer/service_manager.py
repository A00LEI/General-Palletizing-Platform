"""User-operated service maintenance window; opening it never starts a service."""
from __future__ import annotations

import argparse
import hashlib
import os
from pathlib import Path
import threading

from PySide6.QtCore import Signal, QTimer
from PySide6.QtWidgets import QApplication, QDialog, QHBoxLayout, QLabel, QPlainTextEdit, QPushButton, QVBoxLayout

from palletizing_algorithm import service_control
from palletizing_algorithm.environment import data_root
from .single_instance import SingleInstanceGuard


class ServiceManagerDialog(QDialog):
    completed = Signal(object)
    progress = Signal(str)

    def __init__(self, config, *, controller=service_control):
        super().__init__()
        self.config = Path(config).resolve()
        self.controller = controller
        self._busy = False
        self._thread = None
        self.setWindowTitle('算法服务管理')
        self.resize(670, 350)
        layout = QVBoxLayout(self)
        self.label = QLabel('正在读取服务状态…')
        layout.addWidget(self.label)
        layout.addWidget(QLabel('关闭或重启仅在全部任务结束后执行；代码更新后请点击“重启服务”。'))
        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        layout.addWidget(self.details)
        buttons = QHBoxLayout()
        self.actions = {}
        for action, title in [('start', '打开服务'), ('stop', '关闭服务'), ('restart', '重启服务'), ('inspect', '刷新状态')]:
            button = QPushButton(title)
            button.clicked.connect(lambda checked=False, value=action: self.run_action(value))
            self.actions[action] = button
            buttons.addWidget(button)
        self.close_button = QPushButton('关闭窗口')
        self.close_button.clicked.connect(self.close)
        buttons.addWidget(self.close_button)
        layout.addLayout(buttons)
        self.completed.connect(self._finished)
        self.progress.connect(self.label.setText)
        QTimer.singleShot(0, lambda: self.run_action('inspect'))

    def run_action(self, action):
        if self._busy:
            return
        self._busy = True
        for button in [*self.actions.values(), self.close_button]:
            button.setEnabled(False)
        self.label.setText('正在读取服务状态…' if action == 'inspect' else '正在处理，请稍候…')
        def work():
            try:
                state = (self.controller.inspect(self.config) if action == 'inspect' else
                         self.controller.perform(action, self.config, on_progress=self.progress.emit))
            except Exception as error:
                state = dict(state='error', message=str(error), service={})
            self.completed.emit(state)
        self._thread = threading.Thread(target=work, name='service-maintenance', daemon=False)
        self._thread.start()

    def _finished(self, state):
        self._busy = False
        for button in [*self.actions.values(), self.close_button]:
            button.setEnabled(True)
        self.label.setText(state['message'])
        self.label.setWordWrap(True)
        self.label.setStyleSheet('color: ' + ('#16835b' if state['state'] == 'ready' else '#9c650c') + ';')
        identity = state.get('service') or {}
        lines = [state['message'], '配置：' + str(self.config)]
        if identity:
            lines += ['PID：' + str(identity['pid']), '运行源码摘要：' + identity['implementation_digest'],
                      '当前源码摘要：' + state['current_digest']]
        lines.append('关闭此窗口不会关闭算法服务。')
        self.details.setPlainText('\n'.join(lines))

    def reject(self):
        if not self._busy:
            super().reject()

    def closeEvent(self, event):
        if self._busy:
            event.ignore()
        else:
            super().closeEvent(event)


def main():
    parser = argparse.ArgumentParser(description='算法服务管理')
    parser.add_argument('--data-dir', type=Path)
    args = parser.parse_args()
    if args.data_dir is not None:
        os.environ['PALLETIZING_PLATFORM_ROOT'] = str(args.data_dir.resolve())
    root = data_root()
    name = hashlib.sha256(str(root).casefold().encode('utf8')).hexdigest()[:16]
    guard = SingleInstanceGuard('Local\\PalletizingServiceManager.' + name, '算法服务管理')
    if not guard.acquire():
        guard.activate_existing_window()
        return 0
    try:
        app = QApplication.instance() or QApplication([])
        dialog = ServiceManagerDialog(root / 'configs/service.json')
        dialog.show()
        return app.exec()
    finally:
        guard.release()


if __name__ == '__main__':
    raise SystemExit(main())
