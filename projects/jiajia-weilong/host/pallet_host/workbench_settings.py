"""Host-owned public JSON recipes. No algorithm or simulation imports."""
from copy import deepcopy
from datetime import datetime
import hashlib
import json
import math
from pathlib import Path

from openpyxl import Workbook

from .excel_io import read_order_specs
from .material_catalog import MaterialCatalog
from .models import BoxSpec
from .persistence import JsonStateStore
from .plc.protocol import simulation_point_map
from .plc.config import PlcConfig
from .plc_interlock import ToolModel


PLANNING_FIELDS = [
    ('box_gap', '纸箱间隙（mm）', 0, 1000, 10.0),
    ('support_ratio', '最小直接支撑率', 0.01, 1, 0.9),
    ('full_layer_coverage_threshold', '整层占用率阈值', 0.01, 1, 0.9),
    ('transition_height_factor', '过渡高度系数', 0.01, 10, 1.2),
    ('transition_horizontal_factor', '过渡水平系数', 0, 10, 0.8),
    ('vertical_approach_clearance', '垂直通道余量（mm）', 0, 1000, 30.0),
    ('squeeze_risk_clearance', '侧向挤压判断间距（mm）', 0, 1000, 30.0),
    ('time_limit_seconds', '时间上限（秒，0=不限）', 0, 1000000, None),
    ('max_search_nodes', '节点上限（0=不限）', 0, 1000000000, None),
    ('beam_width', '搜索束宽', 1, 1000, 12),
    ('worker_count', '计算进程数上限', 1, 4, 2),
]
INTEGER_FIELDS = {'beam_width','worker_count','max_search_nodes'}
HOST_UPDATE_REVISION = 'host-20261105-height-r3'


def validate_vision_tolerance(value=None):
    if value is None:
        value=dict(absolute_mm=10.0,relative=0.02)
    if not isinstance(value,dict) or value.get('version',1)!=1:
        raise ValueError('视觉尺寸容差设置版本不兼容')
    absolute=finite(value.get('absolute_mm'),'视觉绝对容差')
    relative=finite(value.get('relative'),'视觉比例容差')
    if absolute>1000 or relative>1:
        raise ValueError('视觉容差范围：绝对0～1000mm，比例0～100%')
    return dict(absolute_mm=float(absolute),relative=float(relative))


def defaults():
    return dict(version=1, order_name='自定义订单', rows=[], materials={},
        pallet=dict(length_mm=1300.,width_mm=1100.,max_height_mm=1500.),
        gripper=dict(length_mm=500.,width_mm=400.,horizontal_clearance_mm=10.,
                     contact_height_mm=20.,body_height_mm=20.),
        settings=dict({key:value for key,_,_,_,value in PLANNING_FIELDS},
            compaction_mode='adaptive',search_strategy='hybrid',collect_diagnostics=False,
            strict_construction_height=True),
        tool=dict(commissioned=False,axis_order='LW',offset_l=0.,offset_w=0.,margin_l=0.,
            margin_w=0.,clearance=0.,contact_height=20.,body_height=20.,tolerance_mm=1.,
            min_l=20.,max_l=1500.,min_w=20.,max_w=1500.))


def connection_defaults():
    mapping=simulation_point_map()
    mapping['notice']='暂拟联调地址，不代表现场PLC点表已确认。'
    return dict(version=1,
        robot=dict(host='127.0.0.1',port=9102,send_terminator=';',receive_terminator='',reconnect=False),
        vision=dict(host='127.0.0.1',port=9101,send_terminator='',receive_terminator='',reconnect=False),
        algorithm=dict(host='127.0.0.1',port=9000,send_terminator='\n',receive_terminator='\n',reconnect=True),
        plc=dict(host='127.0.0.1',port=15020,unit_id=1,poll_seconds=.1,response_seconds=.5,
            heartbeat_seconds=.5,stale_seconds=5.,command_seconds=30.,phase_seconds=180.,
            write_enabled=False),
        points=mapping)


def light_connection_defaults():
    from .plc.light import migrate_connections
    return migrate_connections(connection_defaults())


def finite(value,label,minimum=0,strict=False):
    if isinstance(value,bool) or not isinstance(value,(int,float)) or not math.isfinite(value):
        raise ValueError(label+'必须为有限数值')
    if value < minimum or strict and value == minimum:
        raise ValueError(label+'超出允许范围')
    return value


def validate_recipe(recipe,*,require_order=False,require_codes=False,use_barcode_catalog=True):
    if recipe.get('version')!=1:
        raise ValueError('Host配方版本不兼容')
    mode=recipe.get('gripper',{}).get('geometry_mode','fixed')
    if not isinstance(mode,str) or mode not in {'fixed','variable_minimum'}:
        raise ValueError('夹具模型必须是fixed或variable_minimum')
    for area,items in [('pallet',('length_mm','width_mm','max_height_mm')),
                      ('gripper',('length_mm','width_mm','horizontal_clearance_mm','contact_height_mm','body_height_mm'))]:
        for key in items:
            finite(recipe[area][key],area+'.'+key,strict=key not in {'horizontal_clearance_mm','contact_height_mm'})
    settings = recipe['settings']
    if settings.get('strict_construction_height') is not True:
        raise ValueError('当前算法仅支持严格施工高度，不允许关闭')
    for key,caption,lo,hi,_ in PLANNING_FIELDS:
        value = settings.get(key)
        if value is None and key in {'time_limit_seconds','max_search_nodes'}:
            continue
        finite(value,caption,lo)
        if value>hi or key in INTEGER_FIELDS and int(value)!=value:
            raise ValueError(caption+'超出范围或不是整数')
        if key in {'time_limit_seconds','max_search_nodes'} and value<=0:
            raise ValueError(caption+'不限时应保存为null')
    if settings['compaction_mode'] not in {'adaptive','deep','off'} or settings['search_strategy'] not in {'hybrid','legacy'}:
        raise ValueError('搜索或紧凑化策略无效')
    if not isinstance(settings['collect_diagnostics'],bool):
        raise ValueError('诊断开关必须为布尔值')
    seen = set()
    for row in recipe['rows']:
        sku = row.get('sku')
        if not isinstance(sku,str) or not sku.strip() or sku!=sku.strip() or sku in seen:
            raise ValueError('SKU不能为空、重复或包含首尾空格')
        seen.add(sku)
        for name in ('length_mm','width_mm','height_mm','quantity'):
            finite(row[name],sku+'.'+name,strict=True)
        if int(row['quantity'])!=row['quantity']:
            raise ValueError(sku+'数量必须为正整数')
        finite(row.get('weight_kg', 0.0), sku+'.单箱重量(kg)')
    if require_order and not seen:
        raise ValueError('请导入Excel或填写订单')
    tool = ToolModel(recipe['tool'],'offline')
    catalog = MaterialCatalog(dict(version=1,materials={k:v for k,v in recipe['materials'].items() if v})) if use_barcode_catalog and any(recipe['materials'].values()) else None
    if require_codes:
        for row in recipe['rows']:
            if not recipe['materials'].get(row['sku']):
                raise ValueError('缺少SKU条码：'+row['sku'])
        errors=tool_coverage_errors(recipe,tool)
        if errors:
            raise ValueError('\n\n'.join(errors))
    return catalog,tool


def tool_coverage_errors(recipe,tool=None):
    """Read-only target-based preflight; no PLC feedback, writes, or parameter changes."""
    tool=tool or ToolModel(recipe['tool'],'offline')
    errors=[]
    for row in recipe['rows']:
        try:
            spec=BoxSpec(row['sku'],row['length_mm'],row['width_mm'],row['height_mm'],row['quantity'])
            target=tool.targets(spec,recipe['gripper'])
            tool.verify(dict(actual_length=target['target_length'],actual_width=target['target_width']),target,recipe)
        except ValueError as error:
            errors.append('SKU {}：按目标尺寸预检（未读取PLC反馈）\n{}'.format(row['sku'],error))
    return errors


def confirm_active_tool(active_recipe,current_recipe,*,cycle_active=False):
    """Apply only an explicit confirmation of unchanged hardware; never replace a live recipe."""
    result=deepcopy(active_recipe)
    if result['tool'].get('commissioned') is True:
        return result
    if current_recipe['tool'].get('commissioned') is not True:
        raise ValueError('本订单的夹具尚未确认；请核对“可变吸盘模型”并勾选已核对设备。')
    if cycle_active:
        raise ValueError('物理周期尚未结束，禁止补充或更换本订单夹具确认。')
    candidate=deepcopy(current_recipe['tool'])
    candidate['commissioned']=result['tool'].get('commissioned',False)
    if candidate!=result['tool']:
        raise ValueError('夹具参数与本订单冻结值不同，不能在本单中替换；仅允许确认完全相同的夹具模型。')
    result['tool']['commissioned']=True
    return result


def plan_payload(recipe,*,use_barcode_catalog=True):
    validate_recipe(recipe,require_order=True,use_barcode_catalog=use_barcode_catalog)
    # Weight is execution metadata and must not change the accepted geometry request.
    cartons = [{key: value for key, value in row.items() if key != 'weight_kg'} for row in recipe['rows']]
    return deepcopy({key:recipe[key] for key in ('pallet','gripper','settings')}) | dict(cartons=deepcopy(cartons))


def import_rows(path):
    return [dict(sku=s.code,length_mm=s.length,width_mm=s.width,height_mm=s.height,quantity=s.quantity,
                 **({'weight_kg':s.weight_kg} if s.weight_kg else {}))
            for s in read_order_specs(Path(path)).values()]


def freeze_request(recipe,parent,*,use_barcode_catalog=True):
    payload = plan_payload(recipe,use_barcode_catalog=use_barcode_catalog)
    directory = Path(parent)/datetime.now().strftime('%Y%m%d_%H%M%S_%f')
    directory.mkdir(parents=True,exist_ok=False)
    book = Workbook()
    sheet = book.active
    sheet.append(['纸箱规格','长','宽','高','数量','重量(kg)'])
    for row in recipe['rows']:
        sheet.append([row[k] for k in ('sku','length_mm','width_mm','height_mm','quantity')]+[row.get('weight_kg',0.0)])
    path = directory/'order.xlsx'
    book.save(path)
    book.close()
    JsonStateStore(directory/'recipe.json').save(deepcopy(recipe))
    JsonStateStore(directory/'plan_request.json').save(payload)
    return dict(plan=payload,order_path=str(path.resolve()),directory=str(directory.resolve()),
                sha256=hashlib.sha256(json.dumps(payload,sort_keys=True,ensure_ascii=False).encode()).hexdigest())


def validate_connections(value):
    if value.get('version')!=1:
        raise ValueError('通讯配置版本不兼容')
    for name in ('robot','vision','algorithm'):
        item=value[name]
        if not isinstance(item['host'],str) or not item['host'].strip():
            raise ValueError(name+' IP未设置')
        if isinstance(item['port'],bool) or not isinstance(item['port'],int) or not 1<=item['port']<=65535:
            raise ValueError(name+'端口无效')
        if not isinstance(item['reconnect'],bool) or any(not isinstance(item[k],str) for k in ('send_terminator','receive_terminator')):
            raise ValueError(name+'通讯设置无效')
    from .plc.light import LightConfig, PROTOCOL,migrate_connections
    if value['points'].get('protocol_version') in {PROTOCOL,'light_v1'}:
        migrated=migrate_connections(value)
        return LightConfig.parse(migrated['plc'],migrated['points'])
    return PlcConfig.parse(dict(value['plc'],mode='site'),value['points'])


def verify_effective_result(payload,plan):
    """Reject a stale service's result rather than silently executing other settings."""
    def equal(actual,expected,label):
        if isinstance(expected,(int,float)) and not isinstance(expected,bool):
            if isinstance(actual,bool) or not isinstance(actual,(int,float)) or not math.isfinite(actual) or abs(actual-expected)>1e-6:
                raise ValueError('结果参数与本次请求不一致：'+label)
        elif actual!=expected:
            raise ValueError('结果参数与本次请求不一致：'+label)
    for key,target in [('length_mm','length'),('width_mm','width'),('max_height_mm','max_height')]:
        equal(payload.get('pallet',{}).get(target),plan['pallet'][key],'pallet.'+key)
    actual=payload.get('settings',{})
    equal(actual.get('gripper',{}).get('geometry_mode','fixed'),
          plan['gripper'].get('geometry_mode','fixed'),'gripper.geometry_mode')
    for key,value in plan['settings'].items():
        if key=='collect_diagnostics':
            continue  # Not emitted in the public result settings.
        if key=='worker_count':
            # The request is a concurrency ceiling; the result reports effective
            # workers (small orders, diagnostics, or pool fallback may use fewer).
            workers=actual.get(key)
            if isinstance(workers,bool) or not isinstance(workers,int) or not 1<=workers<=value:
                raise ValueError('结果参数与本次请求不一致：worker_count（请求上限{}，结果实际{}）'.format(value,workers))
            continue
        equal(actual.get('support_ratio_threshold' if key=='support_ratio' else key),value,key)
    for key,target in [('length_mm','length'),('width_mm','width'),('horizontal_clearance_mm','horizontal_clearance'),
                       ('contact_height_mm','suction_cup_extension'),('body_height_mm','model_height')]:
        equal(actual.get('gripper',{}).get(target),plan['gripper'][key],'gripper.'+key)
