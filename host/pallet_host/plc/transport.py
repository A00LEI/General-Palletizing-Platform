"""Strict PyModbus adapter. Mechanical commands never get automatic retries."""
from threading import RLock

from . import codec
from .protocol import STATUS_FIELDS


class SnapshotChanged(OSError):
    pass


class ModbusTransport:
    def __init__(self, config):
        from pymodbus.client import ModbusTcpClient
        self.config = config
        self.client = ModbusTcpClient(config.host, port=config.port,
                                      timeout=config.response_seconds, retries=0)
        self.lock = RLock()

    def connect(self):
        if not self.client.connect():
            raise ConnectionError('PLC connection failed')

    def close(self):
        self.client.close()

    def _read(self, area, address, count):
        method = dict(holding=self.client.read_holding_registers,
                      input=self.client.read_input_registers,
                      coil=self.client.read_coils, discrete=self.client.read_discrete_inputs)[area]
        response = method(address, count=count, slave=self.config.unit_id)
        if response.isError():
            raise OSError('PLC read failed: {}'.format(response))
        if area in {'holding', 'input'}:
            data = response.registers
            if len(data) != count:
                raise OSError('PLC register response is incomplete')
        else:
            if len(response.bits) < count:
                raise OSError('PLC bit response is incomplete')
            data = [int(v) for v in response.bits[:count]]
        return data

    def read_points(self, names):
        points = sorted([self.config.points[name] for name in names], key=lambda p: (p.area, p.address))
        groups = []
        for point in points:
            if (groups and groups[-1][0].area == point.area
                    and point.address <= max(p.address + p.count for p in groups[-1])
                    and point.address + point.count - groups[-1][0].address <= 125):
                groups[-1].append(point)
            else:
                groups.append([point])
        raw = {}
        with self.lock:
            for group in groups:
                first = group[0]
                size = max(p.address + p.count for p in group) - first.address
                data = self._read(first.area, first.address, size)
                for point in group:
                    offset = point.address - first.address
                    raw[point.name] = data[offset:offset + point.count]
        values = {name: codec.decode(data, self.config.points[name], self.config)
                  for name, data in raw.items() if name != 'barcode'}
        if 'barcode' in raw:
            values['barcode'] = codec.decode(raw['barcode'], self.config.points['barcode'], self.config,
                                             length=self._barcode_byte_length(values))
        return values

    def _barcode_byte_length(self,values):
        return values.get('barcode_length')

    def snapshot(self):
        with self.lock:
            before = self.read_points(['snapshot_version'])['snapshot_version']
            if before % 2:
                raise SnapshotChanged('PLC snapshot is being updated')
            values = self.read_points(STATUS_FIELDS)
            after = self.read_points(['snapshot_version'])['snapshot_version']
            if before != after or values['snapshot_version'] != before:
                raise SnapshotChanged('PLC snapshot changed during read')
            return values

    def write_values(self, values):
        if not self.config.write_enabled:
            raise PermissionError('PLC connection is read-only')
        groups = []
        for name, value in sorted(values.items(), key=lambda pair: (self.config.points[pair[0]].area,
                                                                   self.config.points[pair[0]].address)):
            point = self.config.points[name]
            if point.direction != 'write':
                raise PermissionError('Cannot write a status point')
            words = codec.encode(value, point, self.config)
            if groups and point.area == groups[-1][0] == 'holding' and point.address == groups[-1][1] + len(groups[-1][2]) and len(groups[-1][2]) + len(words) <= 123:
                groups[-1][2].extend(words)
            else:
                groups.append([point.area, point.address, words])
        with self.lock:
            for area, address, words in groups:
                if area == 'holding':
                    response = self.client.write_registers(address, words, slave=self.config.unit_id)
                    if response.isError() or response.address != address or response.count != len(words):
                        raise OSError('PLC write acknowledgment mismatch')
                else:
                    response = self.client.write_coil(address, bool(words[0]), slave=self.config.unit_id)
                    if response.isError() or response.address != address or bool(response.bits[0]) != bool(words[0]):
                        raise OSError('PLC coil acknowledgment mismatch')

    def send(self, command):
        with self.lock:
            self.write_values(command.body())
            self.write_values({'commit_id': command.command_id})
