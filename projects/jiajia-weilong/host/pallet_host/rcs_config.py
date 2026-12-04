"""RCS project configuration, independent of orders and geometry planning."""
from copy import deepcopy
import csv
import json
import math
from pathlib import Path
from urllib.parse import urlsplit
from .rcs_auto_config import defaults as auto_defaults,validate as validate_auto


def rcs_defaults():
    result=dict(version=3, base_url='http://127.0.0.1:19080/rcs/rtas', api_version='4.3.4',
        timeout_seconds=5., delivery_type='SIM002', return_type='SIM001', return_zone='SIM_RETURN_ZONE',
        carrier_type='F1', bin_category='A', empty_status='0', priority=1,
        return_query_compat=True, auto_prepare=False, auto_prefetch=False,auto_output=False,
        empty_carriers=[],finished_return_type='',finished_return_zone='',
        stations={'1':dict(enabled=True,output_enabled=True,source_site='SIM002',output_site='SIM001'),
                  '2':dict(enabled=False,output_enabled=False,source_site='SIM004',output_site='SIM003')}, sku_racks={},
        paths=dict(submit='/api/robot/controller/task/submit',
                   query='/api/robot/controller/carrier/extend/queryCarrierStatus',
                   continue_task='/api/robot/controller/task/extend/continue',task_query='/api/robot/controller/task/query'))
    result['automation']=auto_defaults(result['stations'])
    return result


def identifier(value, label, limit=64, optional=False):
    if not isinstance(value, str) or value != value.strip() or (not value and not optional):
        raise ValueError(label+'必须是非空文本，不能含首尾空格；料架号须保留前导零')
    if len(value.encode('utf8')) > limit or any(ord(c)<32 for c in value):
        raise ValueError(label+'过长或含控制字符')
    return value


def validate_rcs_config(value):
    if not isinstance(value,dict) or value.get('version') not in {1,2,3}:
        raise ValueError('RCS配置版本无效')
    result=deepcopy(value)
    legacy=result['version']==1
    if legacy:
        # Never silently swap saved source sites. Empty means operator must configure.
        used={s['source_site'] for s in result['stations'].values()}
        for key,default in [('1','SIM001'),('2','SIM003')]:
            if 'output_site' not in result['stations'][key]:
                result['stations'][key]['output_site']=default if default not in used else ''
                if result['stations'][key]['output_site']:used.add(default)
    result['version']=3
    result['paths'].setdefault('task_query','/api/robot/controller/task/query')
    for key,default in [('auto_output',False),('empty_carriers',[]),('finished_return_type',''),('finished_return_zone','')]:
        result.setdefault(key,deepcopy(default))
    for station in result['stations'].values():station.setdefault('output_enabled',station['enabled'])
    url=urlsplit(identifier(result['base_url'],'RCS服务地址',512))
    if url.scheme not in {'http','https'} or not url.hostname or url.username or url.password or url.query or url.fragment:
        raise ValueError('RCS地址应为http(s)://主机[:端口][/服务前缀]，不含账号、查询参数或片段')
    try: port=url.port
    except ValueError as exc: raise ValueError('RCS端口无效') from exc
    if port is not None and not 1<=port<=65535: raise ValueError('RCS端口无效')
    result['base_url']=result['base_url'].rstrip('/')
    for key in ['api_version','delivery_type','return_type','return_zone','carrier_type','bin_category']:
        identifier(result[key],key)
    identifier(result['empty_status'],'empty_status',32)
    timeout=result['timeout_seconds']
    if isinstance(timeout,bool) or not isinstance(timeout,(int,float)) or not math.isfinite(timeout) or not .2<=timeout<=120:
        raise ValueError('RCS超时应为0.2～120秒')
    if type(result['priority']) is not int or not 1<=result['priority']<=120:
        raise ValueError('RCS优先级必须为1～120整数')
    for key in ['auto_prepare','auto_prefetch','return_query_compat','auto_output']:
        if type(result[key]) is not bool: raise ValueError(key+'必须为布尔值')
    if result['auto_prefetch'] and not result['auto_prepare']:
        raise ValueError('预备下一SKU需要同时启用来料请求接入')
    for key in ['1','2']:
        station=result['stations'][key]
        if type(station['enabled']) is not bool: raise ValueError('工位启用值无效')
        if type(station['output_enabled']) is not bool:raise ValueError('空托盘接入开关无效')
        identifier(station['source_site'],'工位'+key+'拆垛站点')
        identifier(station['output_site'],'工位'+key+'码垛站点',optional=True)
    sites=[s[k] for s in result['stations'].values() for k in ['source_site','output_site'] if s[k]]
    if len(sites)!=len(set(sites)): raise ValueError('四个位置不能共用同一RCS站点编码')
    for key in ['submit','query','continue_task','task_query']:
        p=identifier(result['paths'][key],'RCS接口路径',256)
        if not p.startswith('/') or '?' in p or '#' in p: raise ValueError('接口路径必须以/开头，不带查询参数')
    if not isinstance(result['sku_racks'],dict): raise ValueError('SKU料架映射必须是字典')
    for sku,racks in result['sku_racks'].items():
        identifier(sku,'SKU',512)
        if not isinstance(racks,list) or not racks: raise ValueError('SKU '+sku+'应配置至少一个料架号')
        for rack in racks: identifier(rack,'料架号',16)
        result['sku_racks'][sku]=list(dict.fromkeys(racks))
    if not isinstance(result['empty_carriers'],list):raise ValueError('空托盘载具清单必须为列表')
    for carrier in result['empty_carriers']:identifier(carrier,'空托盘载具号',16)
    result['empty_carriers']=list(dict.fromkeys(result['empty_carriers']))
    for key in ['finished_return_type','finished_return_zone']:identifier(result[key],key,optional=True)
    if bool(result['finished_return_type'])!=bool(result['finished_return_zone']):
        raise ValueError('成品撤出模板和区域应同时填写或同时留空')
    result['automation']=validate_auto(result.get('automation'),result['stations'])
    return result


def read_rack_mapping(path):
    """Read only: reject numeric XLSX rack cells rather than invent missing zeroes."""
    path=Path(path)
    if path.suffix.lower()=='.json':
        value=json.loads(path.read_text(encoding='utf-8-sig'))
        mapping=value.get('sku_racks',value)
    else:
        if path.suffix.lower()=='.xlsx':
            from openpyxl import load_workbook
            book=load_workbook(path,read_only=True,data_only=True)
            try: rows=list(book.active.iter_rows(values_only=True))
            finally: book.close()
        elif path.suffix.lower()=='.csv':
            with path.open(encoding='utf-8-sig',newline='') as stream: rows=list(csv.reader(stream))
        else: raise ValueError('料架映射支持xlsx、UTF-8 CSV或JSON')
        if not rows: raise ValueError('料架映射为空')
        headers=[str(v).strip().lower() for v in rows[0]]
        def column(names):
            matches=[i for i,h in enumerate(headers) if h in names]
            if len(matches)!=1: raise ValueError('映射应包含唯一的SKU、料架号两列')
            return matches[0]
        a,b=column({'sku','纸箱规格'}),column({'料架号','carriercode','carrier_code'})
        mapping={}
        for n,row in enumerate(rows[1:],2):
            if not any(v is not None and str(v).strip() for v in row): continue
            if max(a,b)>=len(row): raise ValueError('映射第{}行缺列'.format(n))
            sku,rack=row[a],row[b]
            identifier(sku,'第{}行SKU'.format(n),512)
            identifier(rack,'第{}行料架号（Excel列须为文本）'.format(n),16)
            mapping.setdefault(sku,[]).append(rack)
    config=rcs_defaults();config['sku_racks']=mapping
    return validate_rcs_config(config)['sku_racks']
