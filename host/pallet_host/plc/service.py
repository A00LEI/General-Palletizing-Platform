"""One serial I/O thread; callbacks never execute while a transport lock is held."""
import queue
import threading
import time

from . import PROTOCOL_VERSION
from .protocol import PlcCommand, CommandKind
from .transport import ModbusTransport, SnapshotChanged


class PlcService:
    def __init__(self, config, session, callback, transport_factory=ModbusTransport, auto_reconnect=True,
                 monitor_unready=False):
        self.config, self.session, self.callback = config, session, callback
        self._transport_factory = transport_factory
        self.auto_reconnect = auto_reconnect
        # Only an explicitly read-only commissioning monitor may bypass business
        # readiness. Writable execution always takes the original strict path.
        self.monitor_unready = monitor_unready and not config.write_enabled
        self._queue = queue.Queue(maxsize=8)
        self._stop = threading.Event()
        self._thread = None
        self._wake = threading.Event()
        self._reconnect = threading.Event()

    def start(self):
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name='host-plc-io', daemon=True)
            self._thread.start()

    def submit(self, command):
        if not self.config.write_enabled:
            raise PermissionError('PLC connection is read-only')
        self._queue.put_nowait(command)
        self._wake.set()

    def reconnect(self):
        self._reconnect.set()
        self._wake.set()

    def stop(self):
        self._stop.set()
        self._wake.set()
        if self._thread and threading.current_thread() is not self._thread:
            self._thread.join(timeout=self.config.response_seconds + 1)

    def _publish(self, **data):
        if not self._stop.is_set():
            self.callback(data)

    def _run(self):
        try:
            transport = self._transport_factory(self.config)
        except Exception as error:
            self._publish(connected=False, fresh=False, ready=False, values={},
                          read_at=time.monotonic(), error=str(error), read_only=not self.config.write_enabled)
            return
        connected = False
        last_key = None
        last_change = time.monotonic()
        heartbeat = 0
        next_heartbeat = 0.0
        opened = None
        last_good = time.monotonic()
        try:
            while not self._stop.is_set():
                try:
                    if self._reconnect.is_set():
                        self._reconnect.clear()
                        raise ConnectionError('PLC reconnect requested')
                    if not connected:
                        transport.connect()
                        connected = True
                        # Reopening TCP does not make a frozen PLC heartbeat fresh.
                        opened = None
                    values = transport.snapshot()
                    now = time.monotonic()
                    last_good = now
                    key = (values['plc_boot'], values['plc_heartbeat'])
                    if key != last_key:
                        last_change, last_key = now, key
                    if self.monitor_unready:
                        issues=[]
                        if values['plc_protocol'] != PROTOCOL_VERSION:
                            issues.append('PLC协议版本未初始化或不匹配（当前{}，应为{}）'.format(values['plc_protocol'],PROTOCOL_VERSION))
                        if not values['plc_boot']:
                            issues.append('PLC启动号为0，尚未初始化')
                        if now-last_change >= self.config.stale_seconds:
                            issues.append('PLC心跳未变化／已过期')
                        if values['fault_code']:
                            issues.append('PLC设备故障码{}'.format(values['fault_code']))
                        self._publish(connected=True,fresh=not issues,ready=False,values=values,
                            read_at=now,error='；'.join(issues),read_only=True)
                        self._wake.wait(self.config.poll_seconds)
                        self._wake.clear()
                        continue
                    if values['plc_protocol'] != PROTOCOL_VERSION or not values['plc_boot']:
                        raise RuntimeError('PLC protocol/boot identity mismatch')
                    fresh = now - last_change < self.config.stale_seconds
                    if not fresh:
                        raise TimeoutError('PLC heartbeat stopped')
                    if values['fault_code']:
                        raise RuntimeError('PLC设备故障码{}'.format(values['fault_code']))
                    if self.config.write_enabled and now >= next_heartbeat:
                        heartbeat = (heartbeat + 1) % (2 ** 32)
                        transport.write_values({'host_heartbeat': heartbeat})
                        next_heartbeat = now + self.config.heartbeat_seconds
                    ready = bool(values['accepted_session'] == self.session and self.config.write_enabled)
                    if not ready and self.config.write_enabled:
                        identity = (values['plc_boot'], values['accepted_session'])
                        if (opened != identity and values['robot_empty'] and values['motion_idle']
                                and values['safe_adjust'] and not values['adjust_busy']):
                            transport.send(PlcCommand(1, CommandKind.OPEN_SESSION, self.session))
                            opened = identity
                    if ready:
                        try:
                            command = self._queue.get_nowait()
                        except queue.Empty:
                            command = None
                        if command is not None:
                            # A timeout after this call is UNCERTAIN. Never requeue it.
                            transport.send(command)
                    self._publish(connected=True, fresh=True, ready=ready, values=values,
                                  read_at=now, error='', read_only=not self.config.write_enabled)
                except SnapshotChanged as error:
                    # A torn snapshot is not a disconnect or an actuator failure.
                    # No business event is published from it; persistent instability
                    # still becomes an explicit loss of trustworthy PLC data.
                    if self.monitor_unready:
                        self._publish(connected=True,fresh=False,ready=False,values={},
                            read_at=time.monotonic(),error='PLC快照正在更新；只读监视继续等待完整的偶数快照',read_only=True)
                    elif time.monotonic() - last_good >= self.config.stale_seconds:
                        connected = False
                        transport.close()
                        while not self._queue.empty():
                            try:
                                self._queue.get_nowait()
                            except queue.Empty:
                                break
                        self._publish(connected=False, fresh=False, ready=False, values={},
                                      read_at=time.monotonic(), error=str(error), read_only=not self.config.write_enabled)
                        if not self.auto_reconnect:
                            break
                except Exception as error:
                    connected = False
                    transport.close()
                    # Neither an old command nor an old grant may survive reconnect.
                    while True:
                        try:
                            self._queue.get_nowait()
                        except queue.Empty:
                            break
                    self._publish(connected=False, fresh=False, ready=False, values={},
                                  read_at=time.monotonic(), error=str(error), read_only=not self.config.write_enabled)
                    if not self.auto_reconnect:
                        break
                self._wake.wait(self.config.poll_seconds if connected else max(0.1, self.config.poll_seconds))
                self._wake.clear()
        finally:
            transport.close()
