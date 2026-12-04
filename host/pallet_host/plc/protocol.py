from dataclasses import dataclass, field
from enum import IntEnum
from typing import Any, Dict

from . import PROTOCOL_VERSION


class CommandKind(IntEnum):
    OPEN_SESSION = 1
    ADJUST = 2
    ARM = 3
    DECIDE = 4
    RESCAN = 5
    FINISH = 6


# Each command writes the complete body, then commit_id LAST. The PLC must
# latch only a matching command_id/commit_id and deduplicate the full identity.
COMMAND_FIELDS = {
    'host_protocol': 'u16', 'host_session': 'u32', 'command_id': 'u32',
    'command_kind': 'u16', 'command_station': 'u16', 'command_cycle': 'u32',
    'command_attempt': 'u16', 'command_result': 'u32', 'command_decision': 'u16',
    'box_length': 'dimension', 'box_width': 'dimension', 'box_height': 'dimension',
    'target_length': 'dimension', 'target_width': 'dimension',
}
STATUS_FIELDS = {
    'snapshot_version': 'u32', 'plc_protocol': 'u16', 'plc_boot': 'u32',
    'plc_heartbeat': 'u32', 'accepted_session': 'u32',
    'safe_adjust': 'bool', 'robot_empty': 'bool', 'motion_idle': 'bool',
    'adjust_busy': 'bool', 'accepted_command': 'u32', 'done_command': 'u32',
    'command_error': 'u16', 'actual_length': 'dimension', 'actual_width': 'dimension',
    'cycle': 'u32', 'station': 'u16', 'attempt': 'u16', 'armed_cycle': 'u32',
    'at_scan': 'bool', 'scan_state': 'u16', 'scan_cycle': 'u32',
    'scan_attempt': 'u16', 'scan_version': 'u32', 'barcode_length': 'u16',
    'barcode': 'text', 'permit_cycle': 'u32', 'permit_result': 'u32',
    'permit_consumed': 'bool', 'picked_cycle': 'u32', 'placed_cycle': 'u32',
    'adjust_done': 'u32', 'fault_code': 'u16', 'cycle_active': 'bool',
}


@dataclass(frozen=True)
class PlcCommand:
    command_id: int
    kind: CommandKind
    session: int
    station: int = 0
    cycle: int = 0
    attempt: int = 0
    result: int = 0
    decision: int = 0
    dimensions: Dict[str, float] = field(default_factory=dict)

    def body(self) -> Dict[str, Any]:
        data = {key: 0 for key in COMMAND_FIELDS}
        data.update(host_protocol=PROTOCOL_VERSION, host_session=self.session,
                    command_id=self.command_id, command_kind=int(self.kind),
                    command_station=self.station, command_cycle=self.cycle,
                    command_attempt=self.attempt, command_result=self.result,
                    command_decision=self.decision)
        data.update(self.dimensions)
        if set(data) != set(COMMAND_FIELDS):
            raise ValueError('Unknown PLC command payload field')
        return data


def simulation_point_map():
    points = {}
    address = 0
    for name, kind in COMMAND_FIELDS.items():
        count = 2 if kind in {'u32', 'dimension'} else 1
        points[name] = dict(area='holding', address=address, kind=kind, direction='write', count=count)
        address += count
    points['commit_id'] = dict(area='holding', address=40, kind='u32', direction='write', count=2)
    points['host_heartbeat'] = dict(area='holding', address=44, kind='u32', direction='write', count=2)
    address = 100
    for name, kind in STATUS_FIELDS.items():
        count = 64 if kind == 'text' else (2 if kind in {'u32', 'dimension'} else 1)
        points[name] = dict(area='holding', address=address, kind=kind, direction='read', count=count)
        address += count
    return dict(protocol_version=PROTOCOL_VERSION, dimension_scale=10,
                byte_order='big', word_order='big', encoding='ascii', points=points,
                notice='SIMULATION ONLY. Not a commissioned field PLC point table.')
