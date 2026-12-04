from dataclasses import dataclass
import hashlib
import ipaddress
import json
import math
from pathlib import Path
from typing import Any, Dict, Optional

from . import PROTOCOL_VERSION
from .protocol import COMMAND_FIELDS, STATUS_FIELDS


def positive(value, name):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
        raise ValueError('{} must be a finite positive number'.format(name))
    return float(value)


def integer(value, name, minimum=0, maximum=65535):
    if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:
        raise ValueError('{} must be an integer in [{}, {}]'.format(name, minimum, maximum))
    return value


@dataclass(frozen=True)
class Point:
    name: str
    area: str
    address: int
    kind: str
    direction: str
    count: int
    bit: Optional[int] = None


@dataclass(frozen=True)
class PlcConfig:
    mode: str
    host: str
    port: int
    unit_id: int
    poll_seconds: float
    response_seconds: float
    heartbeat_seconds: float
    stale_seconds: float
    command_seconds: float
    phase_seconds: float
    write_enabled: bool
    points: Dict[str, Point]
    dimension_scale: float
    byte_order: str
    word_order: str
    encoding: str
    fingerprint: str

    @classmethod
    def parse(cls, payload: Dict[str, Any], mapping: Dict[str, Any]):
        mode = payload.get('mode')
        if mode not in {'simulation', 'site'}:
            raise ValueError('PLC mode must be simulation or site')
        host = payload.get('host')
        if not isinstance(host, str) or not host.strip():
            raise ValueError('PLC IP is not configured')
        host = host.strip()
        if mode == 'simulation':
            try:
                loopback = ipaddress.ip_address(host).is_loopback
            except ValueError:
                loopback = host == 'localhost'
            if not loopback:
                raise ValueError('Simulation PLC must be loopback')
        if mapping.get('protocol_version') != PROTOCOL_VERSION:
            raise ValueError('Unsupported PLC point-map protocol')
        raw = mapping.get('points')
        if not isinstance(raw, dict):
            raise ValueError('PLC point table is missing')
        required = dict(COMMAND_FIELDS, **STATUS_FIELDS, commit_id='u32', host_heartbeat='u32')
        if set(raw) != set(required):
            raise ValueError('PLC point table fields differ: {}'.format(sorted(set(raw) ^ set(required))))
        points = {}
        occupied = {}
        for name, kind in required.items():
            item = raw[name]
            address = integer(item.get('address'), name + '.address')
            count = integer(item.get('count'), name + '.count', 1, 125)
            if address + count > 65536:
                raise ValueError('PLC address span overflow')
            area = item.get('area')
            if area not in {'holding', 'input', 'coil', 'discrete'}:
                raise ValueError('Invalid PLC area')
            direction = 'read' if name in STATUS_FIELDS else 'write'
            if item.get('direction') != direction or item.get('kind') != kind:
                raise ValueError('PLC point direction/type mismatch: ' + name)
            bit = item.get('bit')
            if bit is not None:
                integer(bit, name + '.bit', 0, 15)
                if kind != 'bool' or direction != 'read' or area not in {'holding', 'input'}:
                    raise ValueError('Register-bit writes are forbidden; use a dedicated coil/register')
            expected_count = 2 if kind in {'u32', 'dimension'} else 1
            if kind == 'text':
                if area not in {'holding', 'input'}:
                    raise ValueError('Text requires registers')
            elif count != expected_count:
                raise ValueError('PLC width mismatch: ' + name)
            if area in {'coil', 'discrete'} and kind != 'bool':
                raise ValueError('Bit areas only support booleans')
            if direction == 'write' and area not in {'holding', 'coil'}:
                raise ValueError('Read-only PLC area configured for write')
            for offset in range(count):
                key = (area, address + offset)
                if key in occupied:
                    for prior_name in occupied[key]:
                        prior = points[prior_name]
                        if not (direction == prior.direction == 'read' and bit is not None
                                and prior.bit is not None and bit != prior.bit):
                            raise ValueError('Overlapping PLC points: {} / {}'.format(name, prior.name))
                occupied.setdefault(key,[]).append(name)
            points[name] = Point(name, area, address, kind, direction, count, bit)
        byte_order, word_order = mapping.get('byte_order'), mapping.get('word_order')
        if byte_order not in {'big', 'little'} or word_order not in {'big', 'little'}:
            raise ValueError('PLC byte/word order must be explicit')
        encoding = mapping.get('encoding')
        if encoding not in {'ascii', 'utf-8', 'gb18030'}:
            raise ValueError('Unsupported PLC string encoding')
        write_enabled = payload.get('write_enabled')
        if not isinstance(write_enabled, bool):
            raise ValueError('PLC write_enabled must be boolean')
        normalized = json.dumps(dict(config=payload, mapping=mapping), sort_keys=True, ensure_ascii=False)
        return cls(mode, host, integer(payload.get('port'), 'port', 1),
                   integer(payload.get('unit_id'), 'unit_id', 1, 247),
                   positive(payload.get('poll_seconds'), 'poll_seconds'),
                   positive(payload.get('response_seconds'), 'response_seconds'),
                   positive(payload.get('heartbeat_seconds'), 'heartbeat_seconds'),
                   positive(payload.get('stale_seconds'), 'stale_seconds'),
                   positive(payload.get('command_seconds'), 'command_seconds'),
                   positive(payload.get('phase_seconds'), 'phase_seconds'), write_enabled,
                   points, positive(mapping.get('dimension_scale'), 'dimension_scale'),
                   byte_order, word_order, encoding, hashlib.sha256(normalized.encode()).hexdigest())


def read_json(path: Path):
    data = json.loads(path.read_text(encoding='utf-8-sig'))
    if not isinstance(data, dict):
        raise ValueError('Configuration must be a JSON object')
    return data
