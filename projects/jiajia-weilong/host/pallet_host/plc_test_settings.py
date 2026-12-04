"""User preferences and immutable input snapshots for the explicit PLC test tool."""
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime
import hashlib
import math
import os
from pathlib import Path

from .material_catalog import MaterialCatalog
from .persistence import JsonStateStore
from .plc.config import read_json
from .plc_interlock import ToolModel


@dataclass(frozen=True)
class ImportedOrder:
    source: str
    snapshot: str
    sha256: str
    orders: tuple

    def record(self):
        return dict(source=self.source,snapshot=self.snapshot,sha256=self.sha256)


@dataclass(frozen=True)
class PreparedTest:
    directory: str
    order_path: str
    settings: dict


def default_settings(root):
    profile = Path(root)/'host'/'profiles'
    return dict(version=1,pallet=dict(length_mm=600,width_mm=500,max_height_mm=800),
                gripper=dict(length_mm=300,width_mm=200,horizontal_clearance_mm=0,
                             contact_height_mm=20,body_height_mm=20),
                tool=read_json(profile/'plc_simulation.json')['plc']['tool'],
                materials={},
                automatic_scan=True,last_order=None)


class TestSettingsStore:
    __test__ = False

    def __init__(self,path,root):
        self.store,self.root = JsonStateStore(Path(path)),Path(root)

    def load(self):
        value = self.store.load()
        if value is None:
            return default_settings(self.root)
        if value.get('version')!=1:
            raise ValueError('PLC测试设置版本不兼容，请通过界面重新确认设置')
        validate_settings(value)
        return deepcopy(value)

    def save(self,value):
        validate_settings(value)
        self.store.save(deepcopy(value))


def import_excel(source,library):
    """Read and validate the copied bytes, not a workbook that Excel can change halfway."""
    from palletizing_algorithm.io import load_order_excel
    source,library = Path(source).resolve(),Path(library).resolve()
    if source.suffix.lower()!='.xlsx' or not source.is_file():
        raise ValueError('请选择包含纸箱规格、长、宽、高、数量的.xlsx订单')
    library.mkdir(parents=True,exist_ok=True)
    target = library/(datetime.now().strftime('%Y%m%d_%H%M%S_%f')+'_'+source.name)
    data = source.read_bytes()
    with target.open('xb') as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    try:
        orders = tuple(load_order_excel(target))
    except Exception:
        target.unlink()  # Only this import's newly created, invalid file.
        raise
    return ImportedOrder(str(source),str(target),hashlib.sha256(data).hexdigest(),orders)


def restore_order(record):
    from palletizing_algorithm.io import load_order_excel
    if not isinstance(record,dict):
        raise ValueError('未保存订单，请先导入Excel')
    path = Path(record['snapshot'])
    if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest()!=record['sha256']:
        raise ValueError('上次导入的订单副本缺失或发生变化，请重新导入Excel')
    return ImportedOrder(str(record['source']),str(path),str(record['sha256']),tuple(load_order_excel(path)))


def validate_settings(settings,orders=(),*,require_codes=False,require_envelope=False):
    from palletizing_algorithm import parse_plan_request
    if not isinstance(settings,dict) or settings.get('version')!=1:
        raise ValueError('PLC测试设置格式不正确')
    for area,keys in [('pallet',('length_mm','width_mm','max_height_mm')),
                      ('gripper',('length_mm','width_mm','horizontal_clearance_mm','contact_height_mm','body_height_mm'))]:
        item = settings.get(area,{})
        for key in keys:
            value = item.get(key)
            if isinstance(value,bool) or not isinstance(value,(int,float)) or not math.isfinite(value):
                raise ValueError('参数必须为有限数：'+area+'.'+key)
    if not isinstance(settings.get('automatic_scan'),bool):
        raise ValueError('自动扫码设置必须为布尔值')
    tool = ToolModel(settings.get('tool'),'simulation')
    materials = settings.get('materials')
    if not isinstance(materials,dict):
        raise ValueError('SKU条码目录格式不正确')
    # A draft may contain empty mappings; a running test may not.
    valid = {sku:codes for sku,codes in materials.items() if codes}
    if any(not isinstance(sku,str) or not sku.strip() or not isinstance(codes,list) for sku,codes in materials.items()):
        raise ValueError('SKU和条码列表格式不正确')
    catalog = MaterialCatalog(dict(version=1,materials=valid)) if valid else None
    payload = dict(pallet=settings['pallet'],gripper=settings['gripper'],
                   cartons=[dict(sku=o.order_id,length_mm=o.length,width_mm=o.width,height_mm=o.height,quantity=o.quantity) for o in orders]
                   or [dict(sku='VALIDATION',length_mm=100,width_mm=80,height_mm=60,quantity=1)])
    parse_plan_request(payload)
    if require_codes:
        missing = [o.order_id for o in orders if not materials.get(o.order_id)]
        if missing:
            detail = '、'.join(missing[:3])+('…（共{}个SKU）'.format(len(missing)) if len(missing)>3 else '')
            raise ValueError('请在“测试参数与条码”中补齐条码：'+detail)
        if catalog is None:
            raise ValueError('请先配置SKU条码')
        # The simulator point-map uses ASCII; reject unmappable data before planning.
        for codes in materials.values():
            for code in codes:
                try:
                    code.encode('ascii')
                except UnicodeEncodeError as error:
                    raise ValueError('本机仿真条码请使用ASCII字符，SKU名称可以使用中文') from error
    if require_envelope:
        for o in orders:
            try:
                target = tool.targets(o)
                tool.verify(dict(actual_length=target['target_length'],actual_width=target['target_width']),
                            target,dict(gripper=settings['gripper']))
            except ValueError as error:
                raise ValueError(o.order_id+'：'+str(error)+'；可检查“吸盘映射”并使用“按订单匹配规划包络”') from error
    return catalog,tool


def fit_planning_gripper(settings,orders):
    if not orders:
        raise ValueError('请先导入订单')
    result = deepcopy(settings)
    tool = ToolModel(settings['tool'],'simulation')
    lengths,widths = [],[]
    for order in orders:
        target = tool.targets(order)
        length,width = target['target_length'],target['target_width']
        if tool.data['axis_order']=='WL':
            length,width = width,length
        lengths.append(length+tool.data['margin_l']+2*tool.data['clearance'])
        widths.append(width+tool.data['margin_w']+2*tool.data['clearance'])
    gap = 2*result['gripper']['horizontal_clearance_mm']
    result['gripper'].update(length_mm=math.ceil(max(0.1,max(lengths)-gap)*10)/10,
                             width_mm=math.ceil(max(0.1,max(widths)-gap)*10)/10,
                             contact_height_mm=tool.data['contact_height'],body_height_mm=tool.data['body_height'])
    validate_settings(result,orders,require_envelope=True)
    return result


def fill_test_barcodes(settings,orders):
    result = deepcopy(settings)
    used = {code for codes in result['materials'].values() for code in codes}
    number = 1
    for order in orders:
        if result['materials'].get(order.order_id):
            continue
        while 'SIM{:06d}'.format(number) in used:
            number += 1
        code = 'SIM{:06d}'.format(number)
        result['materials'][order.order_id] = [code]
        used.add(code)
    validate_settings(result)
    return result


def prepare_test(imported,settings,parent):
    order = restore_order(imported.record())
    value = deepcopy(settings)
    catalog,_ = validate_settings(value,order.orders,require_codes=True,require_envelope=True)
    value['materials'] = deepcopy(catalog.materials)
    directory = Path(parent)/datetime.now().strftime('%Y%m%d_%H%M%S_%f')
    directory.mkdir(parents=True,exist_ok=False)
    target = directory/Path(order.source).name
    data = Path(order.snapshot).read_bytes()
    if hashlib.sha256(data).hexdigest()!=order.sha256:
        raise ValueError('订单副本在准备过程中发生变化，请重新导入')
    with target.open('xb') as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    JsonStateStore(directory/'test_config.json').save(dict(version=1,source=order.record(),settings=value,
        order_path=str(target),time_limit_seconds=None,max_search_nodes=None))
    JsonStateStore(directory/'materials.json').save(dict(version=1,materials=value['materials']))
    return PreparedTest(str(directory),str(target),value)
