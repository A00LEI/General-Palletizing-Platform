"""Explicitly commissioned location rules; no guessed factory gate names."""
from copy import deepcopy
import math


def defaults(stations):
    return dict(poll_seconds=5.,timeout_seconds=2.,stable_samples=1,stable_seconds=0.,freshness_seconds=20.,
        stage_timeout_seconds=300.,production_auto=False,task_query_enabled=False,task_query_verified=False,
        positions={str(sid)+'.'+pos:dict(map_code='',site_field='siteName',arrival_site=station[pos+'_site'],
            wait_sites=[],clear_sites=[],return_sites=[],return_wait_sites=[],arrival_verified=False,
            wait_verified=False,clear_verified=False,return_verified=False,return_wait_verified=False)
            for sid,station in stations.items() for pos in ['source','output']})


def validate(value,stations):
    result=defaults(stations)
    if value is not None:
        if not isinstance(value,dict):raise ValueError('自动联动配置必须是对象')
        result.update(deepcopy(value))
    for key,lo,hi in [('poll_seconds',.1,60),('timeout_seconds',.1,30),('stable_seconds',0.,60),
            ('freshness_seconds',.5,120),('stage_timeout_seconds',1,86400)]:
        n=result[key]
        if isinstance(n,bool) or not isinstance(n,(float,int)) or not math.isfinite(n) or not lo<=n<=hi:
            raise ValueError('自动联动'+key+'超出有效范围')
    if type(result['stable_samples']) is not int or not 1<=result['stable_samples']<=20:raise ValueError('稳定观测次数应为1～20')
    if result['freshness_seconds']<result['poll_seconds']+result['timeout_seconds']:
        raise ValueError('位置有效期须不小于轮询间隔与读取超时之和')
    # Keep legacy five-second polling profiles usable through missed reads.
    result['freshness_seconds']=max(result['freshness_seconds'],
        min(120.,3*result['poll_seconds']+result['timeout_seconds']))
    for key in ['production_auto','task_query_enabled','task_query_verified']:
        if type(result[key]) is not bool:raise ValueError(key+'须为开关')
    if result['task_query_verified'] and not result['task_query_enabled']:raise ValueError('核准任务查询前须先启用只读任务查询')
    base=defaults(stations)['positions'];provided=result['positions']
    if not isinstance(provided,dict) or set(provided)-set(base):raise ValueError('自动联动位置键无效')
    for key,rule in base.items():
        row=provided.get(key,{})
        if not isinstance(row,dict):raise ValueError('位置规则必须是对象')
        rule.update(row)
        if rule['site_field'] not in {'siteName','siteCode'}:raise ValueError('位置字段仅支持siteName或siteCode')
        for name in ['map_code','arrival_site']:
            if not isinstance(rule[name],str) or len(rule[name])>128 or rule[name]!=rule[name].strip():raise ValueError('位置标识必须是无首尾空格文本')
        for name in ['wait_sites','clear_sites','return_sites','return_wait_sites']:
            entries=rule[name]
            if not isinstance(entries,list) or any(not isinstance(s,str) or not s or s!=s.strip() or len(s)>128 for s in entries):
                raise ValueError(name+'须为非空文本组成的列表')
            rule[name]=list(dict.fromkeys(entries))
        for name,entries in [('arrival', [rule['arrival_site']]),('wait',rule['wait_sites']),('clear',rule['clear_sites']),
                ('return',rule['return_sites']),('return_wait',rule['return_wait_sites'])]:
            if type(rule[name+'_verified']) is not bool:raise ValueError('阶段核准须为开关')
            if rule[name+'_verified'] and (not rule['map_code'] or not entries or not all(entries)):
                raise ValueError(key+'核准'+name+'阶段前须填写地图及对应点位')
        if set(rule['return_sites']) & set(rule['return_wait_sites']):
            raise ValueError(key+'撤料等待点不能同时作为返库完成点')
        if rule['arrival_site'] and any(rule['arrival_site'] in rule[n] for n in ['wait_sites','clear_sites','return_sites','return_wait_sites']):
            raise ValueError(key+'工位到位点不能同时作为等待、撤离或返库点')
    result['positions']=base
    return result
