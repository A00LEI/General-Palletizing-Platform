"""Non-GUI local service preparation. Never stop/restart/cancel a shared task.

The start-only controller is distributed in the algorithm package.
"""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import sys


def runtime_root() -> Path:
    from palletizing_algorithm.environment import data_root
    return data_root()


class LocalServiceRuntime:
    def __init__(self, *, root=None, config=None, host='127.0.0.1', port=19000, controller=None):
        self.root = Path(root).resolve() if root is not None else runtime_root()
        self.config = Path(config).resolve() if config is not None else self.root / 'configs/service.json'
        self.host, self.port = str(host), int(port)
        self.log_directory = self.root / 'runtime/logs'
        if controller is None:
            from palletizing_algorithm import local_service as controller
        self.controller = controller
        self._verified_instance = None

    def _check_endpoint(self):
        payload = json.loads(self.config.read_text(encoding='utf8'))
        if (self.host not in {'127.0.0.1', 'localhost'}
                or payload.get('host', '127.0.0.1') not in {'127.0.0.1', 'localhost'}
                or int(payload.get('port', 19000)) != self.port):
            raise RuntimeError('Viewer地址与本机服务配置不一致，未启动任何进程。')

    def _state(self, state, message, *, detail='', service=None):
        return dict(state=state, message=message, detail=detail,
                    service=dict(service or {}), config_path=str(self.config),
                    address=f'{self.host}:{self.port}', log_directory=str(self.log_directory))

    def _ready(self, identity, disposition='reused'):
        self._verified_instance = (identity.get('pid'), identity.get('instance_id'))
        return self._state('ready', '算法就绪', service=dict(identity, disposition=disposition))

    def prepare(self, notify=lambda state: None):
        """The ONLY control action available here is an idempotent start."""
        notify(self._state('checking', '正在检查算法服务'))
        try:
            self._check_endpoint()
            starting = []
            def progress(stage):
                if stage == 'starting':
                    starting.append(True)
                    notify(self._state('starting', '正在启动算法服务'))
            identity = self.controller.perform('start', self.config, on_progress=progress)
            return self._ready(identity, 'started' if starting else 'reused')
        except Exception as error:
            return self._failure(error)

    def check(self):
        """Cheap heartbeat; full OS verification only on a new instance."""
        try:
            self._check_endpoint()
            identity = self.controller.probe(self.config)
            key = (identity.get('pid'), identity.get('instance_id'))
            if key != self._verified_instance:
                identity = self.controller.verify(self.config)
            return self._ready(identity)
        except Exception as error:
            return self._failure(error)

    def require_ready(self):
        state = self.check()
        if state['state'] != 'ready':
            raise RuntimeError(state['message'] + '：' + state['detail'])

    def _failure(self, error):
        self._verified_instance = None
        text = str(error)
        if isinstance(error, (OSError, TimeoutError)):
            return self._state('offline', '算法服务连接中断', detail=text)
        if '另一个服务' in text:
            return self._state('checking', '另一启动操作正在进行', detail=text)
        if any(word in text for word in ('无法核验的进程', '地址与', '配置实例')):
            return self._state('incompatible', '算法服务不匹配', detail=text +
                '\n未重启、停止或取消任何任务。请确认共享任务结束后再进行维护。')
        return self._state('error', '算法服务准备失败', detail=text)
