from dataclasses import asdict, dataclass
import hashlib
import json
import math
import secrets
import time

from .plc.protocol import PlcCommand


class ToolModel:
    def __init__(self, data, mode):
        if not isinstance(data, dict):
            raise ValueError('夹具尺寸映射未配置')
        if mode == 'site' and data.get('commissioned') is not True:
            raise ValueError('现场夹具轴映射与机械外廓尚未确认')
        self.data = dict(data)
        if data.get('axis_order') not in {'LW', 'WL'}:
            raise ValueError('夹具轴方向必须明确为LW或WL')
        names = ('offset_l', 'offset_w', 'margin_l', 'margin_w', 'clearance',
                 'contact_height', 'body_height', 'tolerance_mm', 'min_l', 'max_l', 'min_w', 'max_w')
        for key in names:
            value = data.get(key)
            if isinstance(value, bool) or not isinstance(value, (int,float)) or not math.isfinite(value):
                raise ValueError('夹具参数未配置或非有限数：' + key)
            if key not in {'offset_l','offset_w'} and value < 0:
                raise ValueError('夹具参数不能小于0：' + key)
        if data['body_height'] <= 0 or not 0 < data['min_l'] <= data['max_l'] or not 0 < data['min_w'] <= data['max_w']:
            raise ValueError('夹具行程/主体高度无效')
        self.fingerprint = hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()

    def targets(self, spec, planned_gripper=None):
        length, width = ((spec.length, spec.width) if self.data['axis_order'] == 'LW' else (spec.width,spec.length))
        length += self.data['offset_l']
        width += self.data['offset_w']
        if (planned_gripper or {}).get('geometry_mode','fixed') == 'variable_minimum':
            length=max(length,self.data['min_l'])
            width=max(width,self.data['min_w'])
        self.check_range(length, width)
        return dict(box_length=spec.length, box_width=spec.width, box_height=spec.height,
                    target_length=length, target_width=width)

    def minimum_footprint(self):
        length,width=self.data['min_l'],self.data['min_w']
        if self.data['axis_order']=='WL':
            length,width=width,length
        return length+self.data['margin_l'],width+self.data['margin_w']

    def check_range(self, length, width):
        if not all(isinstance(v,(int,float)) and not isinstance(v,bool) and math.isfinite(v) for v in (length,width)):
            raise ValueError('夹具实际值非有限数')
        if not self.data['min_l'] <= length <= self.data['max_l'] or not self.data['min_w'] <= width <= self.data['max_w']:
            raise ValueError('夹具尺寸超出已配置行程')

    def verify(self, values, targets, metadata):
        length, width = values['actual_length'], values['actual_width']
        self.check_range(length, width)
        if max(abs(length-targets['target_length']),abs(width-targets['target_width'])) > self.data['tolerance_mm']:
            raise ValueError('夹具实际尺寸与本次目标不符')
        planned = (metadata or {}).get('gripper')
        if not isinstance(planned, dict):
            raise ValueError('结果缺少原规划夹具模型，禁止自动执行')
        def get(*keys):
            value = next((planned[k] for k in keys if k in planned), None)
            if isinstance(value,bool) or not isinstance(value,(int,float)) or not math.isfinite(value) or value < 0:
                raise ValueError('原规划夹具模型字段缺失/无效')
            return value
        p_l, p_w = get('length','length_mm'), get('width','width_mm')
        p_c = get('horizontal_clearance','horizontal_clearance_mm')
        p_z = get('suction_cup_extension','contact_height_mm')
        p_h = get('model_height','body_height_mm')
        mode=planned.get('geometry_mode','fixed')
        if not isinstance(mode,str) or mode not in {'fixed','variable_minimum'}:
            raise ValueError('结果夹具模型不受支持')
        if self.data['axis_order'] == 'WL':
            length, width = width, length
        outer_l = length + self.data['margin_l'] + 2*self.data['clearance']
        outer_w = width + self.data['margin_w'] + 2*self.data['clearance']
        allowed_l,allowed_w=p_l+2*p_c,p_w+2*p_c
        if mode=='variable_minimum':
            minimum_l,minimum_w=self.minimum_footprint()
            if minimum_l+2*self.data['clearance']>allowed_l+1e-6 or minimum_w+2*self.data['clearance']>allowed_w+1e-6:
                raise ValueError('配置的最小机械外廓未覆盖吸盘模型的实际最小外廓')
            box_l,box_w=targets.get('box_length'),targets.get('box_width')
            if any(isinstance(v,bool) or not isinstance(v,(int,float)) or not math.isfinite(v) or v<=0 for v in (box_l,box_w)):
                raise ValueError('可变距夹具缺少当前纸箱的真实长宽')
            allowed_l,allowed_w=max(box_l,allowed_l),max(box_w,allowed_w)
        # Report each failed containment dimension; the safety bounds stay unchanged.
        errors=[]
        if outer_l > allowed_l+1e-6:
            errors.append('长度：夹具外廓{:g}mm > 规划允许{:g}mm'.format(outer_l,allowed_l))
        if outer_w > allowed_w+1e-6:
            errors.append('宽度：夹具外廓{:g}mm > 规划允许{:g}mm'.format(outer_w,allowed_w))
        if self.data['contact_height'] < p_z-1e-6:
            errors.append('主体下沿：实际距箱顶{:g}mm < 规划下沿{:g}mm'.format(self.data['contact_height'],p_z))
        if self.data['contact_height']+self.data['body_height'] > p_z+p_h+1e-6:
            errors.append('主体上沿：实际距箱顶{:g}mm > 规划上沿{:g}mm'.format(
                self.data['contact_height']+self.data['body_height'],p_z+p_h))
        if errors:
            label='固定夹具' if mode=='fixed' else '可变距夹具'
            raise ValueError('实际夹具外廓超出原规划包络，请确认模型后重新规划（模型：{}）\n{}'.format(label,'\n'.join(errors)))


@dataclass
class BoxCycle:
    station: int
    cycle: int
    target_index: int
    placement_id: str
    task_id: str
    sku: str
    source_generation: int
    targets: dict
    phase: str = 'gripper'
    attempt: int = 1
    result_version: int = 0
    approved: bool = False
    picked_signal: bool = False
    placed_signal: bool = False
    committed: bool = False
    pending_command: int = 0
    pending_kind: int = 0
    detection: dict = None
    previous_phase: str = ''
    error: str = ''
    close_action: str = 'commit'
    deadline: float = 0

    def snapshot(self):
        data = asdict(self)
        data.pop('deadline')
        return data


class PlcInterlock:
    def __init__(self):
        self.session = secrets.randbits(31) + 1
        self.command_sequence = 1  # OPEN_SESSION owns command 1.
        self.cycle_sequence = 0
        self.owner = None
        self.last_boot = None
        self.source_generations = {1:0,2:0}

    def reserve(self, station, targets, timeout):
        if self.owner is not None:
            raise RuntimeError('共用机器人/夹具已被占用')
        self.cycle_sequence += 1
        if self.cycle_sequence >= 2 ** 32:
            raise RuntimeError('PLC周期号耗尽，需空闲时重建会话')
        item = station.current_placement
        self.owner = BoxCycle(station.station_id, self.cycle_sequence, station.cursor,
                              item.placement_id, station.plan.task_id, item.spec_code,
                              self.source_generations[station.station_id], targets,
                              deadline=time.monotonic()+timeout)
        return self.owner

    def command(self, kind, **kwargs):
        self.command_sequence += 1
        if self.command_sequence >= 2 ** 32:
            raise RuntimeError('PLC命令号耗尽')
        item = self.owner
        return PlcCommand(self.command_sequence, kind, self.session,
                          station=item.station if item else 0, cycle=item.cycle if item else 0,
                          attempt=item.attempt if item else 0, **kwargs)

    def snapshot(self):
        return dict(version=1, session=self.session, command_sequence=self.command_sequence,
                    cycle_sequence=self.cycle_sequence, source_generations=dict(self.source_generations),
                    owner=self.owner.snapshot() if self.owner else None)

    def restore_uncertain(self, data):
        if not data:
            return
        self.source_generations = {int(k):int(v) for k,v in data.get('source_generations',{}).items()}
        self.source_generations = {1:self.source_generations.get(1,0),2:self.source_generations.get(2,0)}
        if data.get('owner'):
            self.owner = BoxCycle(**data['owner'])
            self.owner.previous_phase = self.owner.phase
            self.owner.phase = 'recovery'
            self.owner.error = '重启后存在未结束的PLC周期，需核对物理状态'
