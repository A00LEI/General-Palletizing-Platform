"""Owned loopback simulator process; no discovery or termination of other services."""
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import time

from .config import PlcConfig
from .protocol import simulation_point_map
from .simulator import simulation_config


class SimulatorProcess:
    def __init__(self, directory):
        directory = Path(directory)
        directory.mkdir(parents=True, exist_ok=True)
        ready_file = directory / 'ready.json'
        if ready_file.exists():
            raise ValueError('请使用新的仿真运行目录，避免复用旧进程信息')
        self.token = secrets.token_hex(16)
        self.log = (directory / 'simulator.log').open('w', encoding='utf8')
        package_root = Path(__file__).resolve().parents[2]
        env = dict(os.environ, PYTHONPATH=str(package_root), PYTHONIOENCODING='utf8', PYTHONDONTWRITEBYTECODE='1')
        self.process = subprocess.Popen(
            [sys.executable, '-m', 'pallet_host.plc.simulator', '--port', '0',
             '--ready-file', str(ready_file), '--owner-token', self.token],
            env=env, stdout=self.log, stderr=subprocess.STDOUT,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        try:
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline:
                if self.process.poll() is not None:
                    raise RuntimeError('模拟PLC启动失败，请查看 ' + str(directory / 'simulator.log'))
                if ready_file.exists():
                    try:
                        ready = json.loads(ready_file.read_text(encoding='utf8'))
                    except json.JSONDecodeError:
                        ready = {}
                    if ready:
                        self.ready = ready
                        if (ready['owner_token'] != self.token or self.process.pid not in {ready['pid'], ready['parent_pid']}
                                or ready['host'] != '127.0.0.1' or ready['port'] in {502,9000,9101,9102}):
                            raise RuntimeError('模拟PLC身份或端口核验失败')
                        self.config = PlcConfig.parse(simulation_config(ready['port']), simulation_point_map())
                        return
                time.sleep(0.02)
            raise TimeoutError('模拟PLC启动超时')
        except Exception:
            self.close()
            raise

    def control(self, action, **values):
        with socket.create_connection(('127.0.0.1', self.ready['control_port']), timeout=2) as stream:
            stream.sendall((json.dumps(dict(action=action, owner_token=self.token, **values))+'\n').encode())
            with stream.makefile('rb') as reader:
                data = json.loads(reader.readline(8193))
        if 'error' in data:
            raise ValueError(data['error'])
        return data

    def close(self):
        try:
            if self.process.poll() is None and hasattr(self, 'ready'):
                self.control('shutdown')
                self.process.wait(timeout=5)
        finally:
            if self.process.poll() is None:
                self.process.terminate()  # Only this object's child, never an occupied port's process.
                self.process.wait(timeout=5)
            self.log.close()
