"""Start-only local service ownership checks. Never stop a shared service."""
import json
import hashlib
import os
from pathlib import Path
import subprocess
import sys
import time

from .client import AlgorithmServiceClient
from .runtime_identity import implementation_digest


def endpoint(config):
    payload = json.loads(Path(config).read_text(encoding='utf8'))
    host = payload.get('host', '127.0.0.1')
    if host not in ('127.0.0.1', 'localhost'):
        raise ValueError('自动准备仅支持回环地址。远程服务由调用方管理。')
    return host, int(payload.get('port', 19000))


def probe(config):
    host, port = endpoint(config)
    # Windows can take roughly two seconds to report a closed loopback port.
    # A genuine timeout remains an error, never evidence permitting takeover.
    return AlgorithmServiceClient(host, port, timeout=3.0).ping()['service']


def check_storage(config):
    from .environment import data_root
    root = data_root()
    payload = json.loads(Path(config).read_text(encoding='utf8'))
    paths = [Path(config).resolve()]
    for name, default in [('state_directory', 'runtime/algorithm_service'), ('output_directory', 'output')]:
        value = Path(payload.get(name, default))
        paths.append((value if value.is_absolute() else Path(config).parent / value).resolve())
    for path in paths:
        try:
            path.relative_to(root)
        except ValueError:
            raise ValueError('自动准备的配置、状态和结果目录必须位于本平台数据根目录内。')


def verify(config):
    identity = probe(config)
    package = Path(__file__).resolve().parent
    if (Path(identity.get('config_path') or '.').resolve() != Path(config).resolve()
            or Path(identity.get('code_source') or '.').resolve() != package / 'service.py'
            or identity.get('implementation_digest') != implementation_digest(package)
            or identity.get('config_sha256') != hashlib.sha256(Path(config).read_bytes()).hexdigest()):
        raise RuntimeError('端口已有不同代码或配置实例；未停止或重启该服务。')
    return identity


def perform(action, config, *, on_progress=lambda _: None):
    if action != 'start':
        raise ValueError('本组件只支持 start。')
    config = Path(config).resolve()
    endpoint(config)
    check_storage(config)
    try:
        return verify(config)
    except (ConnectionRefusedError, ConnectionResetError):
        pass
    lock = config.with_suffix('.start.lock')
    try:
        descriptor = os.open(str(lock), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        raise RuntimeError('另一个服务启动操作正在进行；若进程异常退出，请核实后移除启动锁。')
    try:
        os.write(descriptor, str(os.getpid()).encode('ascii'))
        try:
            return verify(config)
        except (ConnectionRefusedError, ConnectionResetError):
            pass
        from .environment import data_root
        root = data_root()
        logs = root / 'runtime/logs'
        logs.mkdir(parents=True, exist_ok=True)
        on_progress('starting')
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE='1', PYTHONIOENCODING='utf-8')
        env['PYTHONPATH'] = os.pathsep.join(filter(None, [str(Path(__file__).resolve().parent.parent), env.get('PYTHONPATH')]))
        with (logs / 'algorithm.log').open('ab') as log:
            process = subprocess.Popen([sys.executable, '-B', '-m', 'palletizing_algorithm', '--config', str(config)],
                cwd=str(root), env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            if process.poll() is not None:
                raise RuntimeError('算法服务启动失败，请查看 runtime/logs/algorithm.log。')
            try:
                return verify(config)
            except (ConnectionRefusedError, ConnectionResetError):
                time.sleep(.1)
        raise TimeoutError('等待算法服务超时；未中断任何进程。')
    finally:
        os.close(descriptor)
        lock.unlink()
