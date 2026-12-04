"""Non-GUI local service preparation. Never stop/restart/cancel a shared task.

The verified controller is a shared deployment asset, not an algorithm import.
Source and installed offline layouts both include deployment/service_control.py.
"""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import sys


def runtime_root() -> Path:
    if getattr(sys, 'frozen', False):
        from palletizing_runtime import runtime_root as bundled_root
        return bundled_root()
    for anchor in (Path(__file__).resolve(), Path(sys.executable).resolve()):
        for parent in anchor.parents:
            if (parent / 'deployment/service_control.py').is_file():
                return parent
    raise RuntimeError('未找到服务运行管理组件。请使用完整离线目录启动Viewer。')


class LocalServiceRuntime:
    def __init__(self, *, root=None, config=None, host='127.0.0.1', port=9000, controller=None):
        self.root = Path(root).resolve() if root is not None else runtime_root()
        shared = self.root / 'test_data/integration/service_config.json'
        self.config = Path(config).resolve() if config is not None else (
            shared if shared.is_file() else self.root / 'algorithm/service_config.json')
        if config is None and getattr(sys, 'frozen', False):
            from palletizing_runtime import service_config
            self.config = service_config()
        self.host, self.port = str(host), int(port)
        self.log_directory = self.root / 'runtime/logs'
        if controller is None:
            if getattr(sys, 'frozen', False):
                import service_control as controller
            else:
                spec = importlib.util.spec_from_file_location(
                    '_viewer_verified_service_control', self.root / 'deployment/service_control.py')
                controller = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(controller)
        self.controller = controller
        self._verified_instance = None

    def _check_endpoint(self):
        payload = json.loads(self.config.read_text(encoding='utf8'))
        if (self.host not in {'127.0.0.1', 'localhost'}
                or payload.get('host', '127.0.0.1') not in {'127.0.0.1', 'localhost'}
                or int(payload.get('port', 9000)) != self.port):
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
        if any(word in text for word in ('12_重启', '无法核验的进程', '地址与', '配置实例')):
            return self._state('incompatible', '算法服务不匹配', detail=text +
                '\n未重启、停止或取消任何任务。请确认共享任务结束后再进行维护。')
        return self._state('error', '算法服务准备失败', detail=text)
