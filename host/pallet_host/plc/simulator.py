"""Loopback-only, independent-process Modbus PLC with a test control channel.

The control channel drives synthetic robot/scanner events, NEVER field devices.
"""
import argparse
import asyncio
import json
from pathlib import Path
import secrets
import socketserver
import threading
import time

from . import codec, PROTOCOL_VERSION
from .config import PlcConfig
from .protocol import CommandKind, COMMAND_FIELDS, STATUS_FIELDS, simulation_point_map


def simulation_config(port=15020):
    return dict(mode='simulation', host='127.0.0.1', port=port, unit_id=1,
                poll_seconds=0.05, response_seconds=0.5, heartbeat_seconds=0.2,
                stale_seconds=2.0, command_seconds=4.0, phase_seconds=10.0, write_enabled=True)


class PlcEngine:
    def __init__(self, config, block):
        self.config, self.block = config, block
        self.lock = threading.RLock()
        self.state = {name: ('' if kind == 'text' else 0) for name, kind in STATUS_FIELDS.items()}
        self.state.update(plc_protocol=PROTOCOL_VERSION, plc_boot=secrets.randbits(31) + 1,
                          robot_empty=True, motion_idle=True, safe_adjust=True)
        self.seen = {}
        self.pending = None
        self.commands = []
        self.delay = 0.05
        self.adjust_error = False
        self.size_error = 0
        self.scan_error = False
        self.barcode = ''
        self.freeze_heartbeat = False
        self._last_heartbeat = None
        self._host_seen = time.monotonic()
        self._last_commit = None
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self.run, daemon=True)

    def raw(self, name):
        point = self.config.points[name]
        return self.block.getValues(point.address + 1, point.count)

    def read(self, name):
        return codec.decode(self.raw(name), self.config.points[name], self.config)

    def publish(self):
        self.state['snapshot_version'] = (self.state['snapshot_version'] + 2) % (2 ** 32)
        self.state['barcode_length'] = len(self.state['barcode'].encode(self.config.encoding))
        for name in STATUS_FIELDS:
            point = self.config.points[name]
            self.block.setValues(point.address + 1, codec.encode(self.state[name], point, self.config))

    def reset_cycle(self):
        for name in ('cycle', 'station', 'attempt', 'armed_cycle', 'at_scan', 'scan_state',
                     'scan_cycle', 'scan_attempt', 'scan_version', 'permit_cycle',
                     'permit_result', 'permit_consumed', 'picked_cycle', 'placed_cycle', 'cycle_active'):
            self.state[name] = 0
        self.state['barcode'] = ''

    def apply(self, body):
        s = self.state
        kind = CommandKind(body['command_kind'])
        session, command = body['host_session'], body['command_id']
        if body['host_protocol'] != PROTOCOL_VERSION:
            raise ValueError('protocol')
        if kind == CommandKind.OPEN_SESSION:
            if not (s['robot_empty'] and s['motion_idle'] and s['safe_adjust']) or s['adjust_busy']:
                raise ValueError('cannot open a session while physically busy')
            self.reset_cycle()
            s['accepted_session'] = session
        elif session != s['accepted_session'] or not session:
            raise ValueError('session')
        elif time.monotonic()-self._host_seen > self.config.stale_seconds:
            raise ValueError('host heartbeat expired')
        elif kind == CommandKind.ADJUST:
            if not (s['robot_empty'] and s['motion_idle'] and s['safe_adjust']) or s['cycle_active']:
                raise ValueError('unsafe adjustment')
            if self.adjust_error:
                raise ValueError('synthetic adjust failure')
            s.update(actual_length=body['target_length'] + self.size_error,
                     actual_width=body['target_width'], adjust_done=command, adjust_busy=False)
        elif kind == CommandKind.ARM:
            if not s['robot_empty'] or not s['motion_idle'] or s['cycle_active']:
                raise ValueError('already occupied')
            self.reset_cycle()
            s.update(cycle=body['command_cycle'], station=body['command_station'],
                     attempt=body['command_attempt'], armed_cycle=body['command_cycle'], cycle_active=True)
        elif kind == CommandKind.DECIDE:
            if (not s['at_scan'] or s['robot_empty'] or body['command_cycle'] != s['cycle']
                    or body['command_station'] != s['station'] or body['command_attempt'] != s['scan_attempt']
                    or body['command_result'] != s['scan_version'] or s['permit_consumed']):
                raise ValueError('stale decision')
            if body['command_decision']:
                if s['scan_state'] != 2 or time.monotonic() - self._host_seen > self.config.stale_seconds:
                    raise ValueError('not a fresh successful scan')
                s.update(permit_cycle=s['cycle'], permit_result=s['scan_version'],
                         permit_consumed=True, motion_idle=False)
        elif kind == CommandKind.RESCAN:
            if (not s['at_scan'] or s['robot_empty'] or s['permit_consumed']
                    or body['command_cycle'] != s['cycle'] or body['command_attempt'] <= s['attempt']):
                raise ValueError('cannot rescan')
            s.update(attempt=body['command_attempt'], scan_state=0, scan_cycle=0,
                     scan_attempt=0, barcode='')
        elif kind == CommandKind.FINISH:
            if not s['robot_empty'] or not s['motion_idle'] or s['adjust_busy']:
                raise ValueError('cannot clear a physically occupied cycle')
            if s['cycle_active'] and body['command_cycle'] != s['cycle']:
                raise ValueError('wrong cycle finish')
            self.reset_cycle()
        s['done_command'] = command

    def run(self):
        while not self.stop.wait(0.02):
            with self.lock, self.block.guard:
                if not self.freeze_heartbeat:
                    self.state['plc_heartbeat'] = (self.state['plc_heartbeat'] + 1) % (2 ** 32)
                heartbeat = self.read('host_heartbeat')
                if heartbeat != self._last_heartbeat:
                    self._last_heartbeat = heartbeat
                    self._host_seen = time.monotonic()
                commit = self.read('commit_id')
                body = {key: self.read(key) for key in COMMAND_FIELDS}
                identity = (body['host_session'], commit)
                if commit and identity != self._last_commit:
                    self._last_commit = identity
                    try:
                        if body['command_id'] != commit:
                            raise ValueError('partial command')
                        if identity in self.seen:
                            if self.seen[identity] != body:
                                raise ValueError('conflicting duplicate command')
                        else:
                            self.seen[identity] = body
                            self.commands.append(body)
                            self.state.update(accepted_command=commit, command_error=0)
                            self.pending = (time.monotonic() + self.delay, body)
                            if body['command_kind'] == CommandKind.ADJUST:
                                self.state['adjust_busy'] = True
                    except ValueError:
                        self.state.update(command_error=90, done_command=commit, adjust_busy=False)
                if self.pending and time.monotonic() >= self.pending[0]:
                    _, body = self.pending
                    self.pending = None
                    try:
                        # Busy reflects the pending operation, not a second competing adjustment.
                        self.state['adjust_busy'] = False
                        self.apply(body)
                    except ValueError:
                        self.state.update(command_error=91, done_command=body['command_id'], adjust_busy=False)
                self.publish()

    def control(self, message):
        with self.lock:
            action = message.get('action')
            if action == 'status':
                return dict(values=dict(self.state), commands=list(self.commands))
            if action == 'picked':
                if not self.state['cycle_active'] or not self.state['robot_empty']:
                    raise ValueError('not armed')
                self.state.update(robot_empty=False, motion_idle=True, safe_adjust=False,
                                  picked_cycle=self.state['cycle'], at_scan=True)
            elif action == 'scan':
                if not self.state['at_scan'] or self.state['permit_consumed']:
                    raise ValueError('not waiting at scan point')
                barcode = message.get('barcode', '')
                if not isinstance(barcode, str):
                    raise ValueError('barcode must be text')
                if len(barcode.encode(self.config.encoding)) > self.config.points['barcode'].count * 2:
                    raise ValueError('barcode too long')
                self.state.update(scan_state=3 if message.get('failed') else 2,
                                  scan_cycle=message.get('cycle', self.state['cycle']),
                                  scan_attempt=message.get('attempt', self.state['attempt']),
                                  scan_version=self.state['scan_version'] + 1, barcode=barcode)
            elif action == 'placed':
                if not self.state['permit_consumed']:
                    raise ValueError('PLC has not permitted placement')
                self.state.update(placed_cycle=self.state['cycle'], robot_empty=True,
                                  motion_idle=True, safe_adjust=True, at_scan=False)
            elif action == 'fault':
                for key in ('delay', 'adjust_error', 'size_error', 'freeze_heartbeat'):
                    if key in message:
                        setattr(self, key, message[key])
            elif action == 'manual_clear':
                self.state.update(robot_empty=True, motion_idle=True, safe_adjust=True, adjust_busy=False)
                self.pending = None
            elif action == 'reboot':
                self.state.update(plc_boot=secrets.randbits(31) + 1, accepted_session=0,
                                  accepted_command=0, done_command=0, adjust_done=0)
                self.seen.clear()
                self.pending = None
                self._last_commit = None
            elif action == 'shutdown':
                self.stop.set()
            else:
                raise ValueError('Unknown simulator control action')
            return dict(ok=True)


async def serve(args):
    from pymodbus.datastore import ModbusServerContext, ModbusSlaveContext, ModbusSequentialDataBlock
    from pymodbus.server import ModbusTcpServer

    class LockedBlock(ModbusSequentialDataBlock):
        def __init__(self):
            super().__init__(0, [0] * 1024)
            self.guard = threading.RLock()

        def getValues(self, address, count=1):
            with self.guard:
                return super().getValues(address, count)

        def setValues(self, address, values):
            with self.guard:
                return super().setValues(address, values)

    config = PlcConfig.parse(simulation_config(args.port or 15020), simulation_point_map())
    block = LockedBlock()
    engine = PlcEngine(config, block)
    with block.guard:
        engine.publish()

    class Control(socketserver.StreamRequestHandler):
        def handle(self):
            try:
                raw = self.rfile.readline(8193)
                if len(raw) > 8192:
                    raise ValueError('Control message too large')
                message = json.loads(raw.decode('utf8'))
                if message.pop('owner_token', '') != args.owner_token:
                    raise ValueError('Wrong simulator owner token')
                result = engine.control(message)
            except Exception as error:
                result = dict(error=str(error))
            self.wfile.write((json.dumps(result, ensure_ascii=False) + '\n').encode())

    control = socketserver.ThreadingTCPServer(('127.0.0.1', args.control_port), Control)
    control.daemon_threads = True
    thread = threading.Thread(target=control.serve_forever, daemon=True)
    thread.start()
    engine.thread.start()
    context = ModbusServerContext(slaves={1: ModbusSlaveContext(hr=block)}, single=False)
    server = ModbusTcpServer(context, address=('127.0.0.1', args.port))
    await server.serve_forever(background=True)
    if not server.transport:
        raise RuntimeError('Simulator could not bind its private Modbus endpoint')
    port = server.transport.sockets[0].getsockname()[1]
    ready = dict(pid=__import__('os').getpid(), parent_pid=__import__('os').getppid(),
                 port=port, control_port=control.server_address[1], owner_token=args.owner_token,
                 host='127.0.0.1', protocol_version=PROTOCOL_VERSION)
    args.ready_file.parent.mkdir(parents=True, exist_ok=True)
    args.ready_file.write_text(json.dumps(ready), encoding='utf8')
    try:
        while not engine.stop.is_set():
            await asyncio.sleep(0.05)
    finally:
        engine.stop.set()
        await server.shutdown()
        control.shutdown()
        control.server_close()
        engine.thread.join(timeout=1)


def main():
    parser = argparse.ArgumentParser(description='LOCAL TEST PLC ONLY; no field connections')
    parser.add_argument('--port', type=int, default=15020)
    parser.add_argument('--control-port', type=int, default=0)
    parser.add_argument('--ready-file', type=Path, required=True)
    parser.add_argument('--owner-token', default=None)
    args = parser.parse_args()
    args.owner_token = args.owner_token or secrets.token_hex(16)
    if args.port in {502, 9000, 9101, 9102} or args.control_port in {502, 9000, 9101, 9102}:
        raise ValueError('Simulator must not use production/default service ports')
    asyncio.run(serve(args))


if __name__ == '__main__':
    main()
