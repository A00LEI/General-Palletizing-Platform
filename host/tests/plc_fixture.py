import json
import os
from pathlib import Path
import socket
import secrets
import subprocess
import sys
import time

from pallet_host.plc.config import PlcConfig
from pallet_host.plc.protocol import simulation_point_map
from pallet_host.plc.simulator import simulation_config
from pallet_host.plc.transport import SnapshotChanged


def wait_for(predicate, timeout=10):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            result = predicate()
        except SnapshotChanged:
            result = None
        if result:
            return result
        time.sleep(0.02)
    raise AssertionError('Test condition timed out')


class PlcProcess:
    def __init__(self, directory):
        directory = Path(directory)
        directory.mkdir(parents=True, exist_ok=True)
        ready = directory / 'ready.json'
        self.owner_token = secrets.token_hex(16)
        self.log = (directory / 'simulator.log').open('w', encoding='utf8')
        root = Path(__file__).resolve().parents[1]
        env = dict(os.environ, PYTHONPATH=str(root), PYTHONIOENCODING='utf8', PYTHONDONTWRITEBYTECODE='1')
        self.process = subprocess.Popen([sys.executable, '-m', 'pallet_host.plc.simulator',
                                        '--port', '0', '--ready-file', str(ready), '--owner-token', self.owner_token], env=env,
                                       stdout=self.log, stderr=subprocess.STDOUT,
                                       creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        try:
            def read_ready():
                if self.process.poll() is not None:
                    raise RuntimeError('Simulator exited; inspect ' + str(directory / 'simulator.log'))
                if ready.exists():
                    try:
                        return json.loads(ready.read_text(encoding='utf8'))
                    except json.JSONDecodeError:
                        pass
            self.ready = wait_for(read_ready)
            assert self.ready['owner_token'] == self.owner_token
            assert self.process.pid in {self.ready['pid'], self.ready['parent_pid']}
            assert self.ready['port'] not in {502, 9000, 9101, 9102}
            self.config_payload = simulation_config(self.ready['port'])
            self.config = PlcConfig.parse(self.config_payload, simulation_point_map())
        except Exception:
            if hasattr(self, 'ready'):
                self.control('shutdown')
            self.process.terminate()
            self.process.wait(timeout=5)
            self.log.close()
            raise

    def control(self, action, **values):
        with socket.create_connection(('127.0.0.1', self.ready['control_port']), timeout=2) as stream:
            stream.sendall((json.dumps(dict(action=action, owner_token=self.owner_token, **values)) + '\n').encode())
            data = json.loads(stream.makefile('rb').readline())
        if 'error' in data:
            raise ValueError(data['error'])
        return data

    def close(self):
        try:
            if self.process.poll() is None:
                self.control('shutdown')
                self.process.wait(timeout=5)
        finally:
            if self.process.poll() is None:
                self.process.terminate()  # Only this test's owned child.
                self.process.wait(timeout=5)
            self.log.close()
