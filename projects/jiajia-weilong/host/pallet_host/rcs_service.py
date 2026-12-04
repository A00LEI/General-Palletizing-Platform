"""Assisted RCS logistics: durable intents, one worker, no inferred arrival events."""
from copy import deepcopy
from datetime import datetime
from pathlib import Path
import json
import hashlib
import os
import time
from queue import Queue, Empty
from threading import Event, RLock, Thread
from uuid import uuid4

from .agv import AGVAdapter
from .persistence import JsonStateStore
from .rcs_config import rcs_defaults, validate_rcs_config, identifier
from .rcs_http import RcsHttpClient, RcsError
from .rcs_display import context,feedback,ACTION_NAMES


def now(): return datetime.now().astimezone().isoformat(timespec='milliseconds')


class RcsService:
    def __init__(self,directory,*,log=None,client=None):
        directory=Path(directory)
        self.config_store=JsonStateStore(directory/'rcs_config.json')
        self.task_store=JsonStateStore(directory/'rcs_tasks.json')
        self.config=rcs_defaults();self.jobs={};self.positions={};self.empty_stock={};self.error='';self.last_response={}
        self.lock=RLock();self.online=Event();self.write_enabled=Event();self.paused=Event()
        self.closed=Event();self.generation=0;self.queue=Queue();self.thread=None;self.working=''
        self.ledger_epoch=0;self.retired_ledgers={}
        self.auto=None
        self.log=log or (lambda *args:None);self.client=client or RcsHttpClient()
        self.startup_error='';self.config_needs_review=False
        try:
            saved=self.config_store.load()
            if saved is not None:
                self.config=validate_rcs_config(saved);self.config_needs_review=saved.get('version')==1
            saved=self.task_store.load()
            if saved is not None:
                if saved.get('version') not in {1,2,3} or not isinstance(saved.get('jobs'),dict):
                    raise ValueError('RCS任务台账版本或结构无效')
                jobs=deepcopy(saved['jobs']);positions=deepcopy(saved.get('positions',{}))
                if not isinstance(positions,dict):raise ValueError('RCS位置台账结构无效')
                for task_id,job in jobs.items():
                    required={'id','key','kind','station','sku','carrier','destination','role','profile','body',
                        'state','continue_state','physical','needs_review','created_at','updated_at','error','events'}
                    if (not isinstance(job,dict) or not required.issubset(job) or job['id']!=task_id
                            or job['kind'] not in {'DELIVERY','RETURN','REGISTERED'} or type(job['station']) is not int
                            or job['station'] not in (1,2) or job['physical'] not in {'INBOUND','AT_SOURCE','AT_OUTPUT','DEPARTED','RELEASED'}
                            or type(job['needs_review']) is not bool or not isinstance(job['events'],list)
                            or not isinstance(job['body'],dict) or not isinstance(job['profile'],dict)):
                        raise ValueError('RCS任务台账字段不完整或无效：'+str(task_id))
                    for field in ['id','key','sku','carrier','destination','role','state','continue_state','created_at','updated_at','error']:
                        if not isinstance(job[field],str):raise ValueError('RCS任务文本字段无效：'+field)
                    profile=rcs_defaults();profile.update(job['profile']);validate_rcs_config(profile)
                    job.setdefault('position','source');job.setdefault('origin','legacy')
                    if job['origin']=='delivery':job['origin']='legacy'
                    job.setdefault('binding',None)
                    job.setdefault('site',job['destination'] if job['kind']=='DELIVERY' else self.config['stations'][str(job['station'])]['source_site'])
                    if job['position'] not in {'source','output'}:raise ValueError('RCS任务位置无效')
                    if not isinstance(job['site'],str) or job['origin'] not in {'manual','order','legacy','registered'}:
                        raise ValueError('RCS任务位置／来源字段无效')
                    if job['binding'] is not None:self.validate_binding(job['binding'],job['station'],job['position'])
                    if job['origin']=='order' and not job['binding']:raise ValueError('订单运输缺少生产关联')
                    if (job['kind']=='REGISTERED' and (job['body'] or job['origin']!='registered') or
                            job['physical'] in {'AT_SOURCE','AT_OUTPUT'} and job['physical']!=self.at_position(job['position'])):
                        raise ValueError('RCS登记记录或位置状态无效')
                    if job['physical']!='RELEASED':
                        job['needs_review']=True
                        for field in ['state','continue_state']:
                            if job.get(field) in {'QUEUED','SENDING'}: job[field]='UNCERTAIN'
                stock=saved.get('empty_stock',{})
                if not isinstance(stock,dict) or any(v not in {'ready','reserved','needs_replenish'} for v in stock.values()):
                    raise ValueError('空托盘可用状态无效')
                self.jobs,self.positions,self.empty_stock=jobs,positions,deepcopy(stock)
        except Exception as exc:
            self.startup_error=str(exc);self.error='RCS原配置／台账读取失败，未覆盖：'+str(exc)

    def _emit(self,message,level='INFO'):
        try: self.log('RCS '+message,level)
        except Exception: pass

    def _persist(self):
        self._backup_v1(self.task_store)
        self.task_store.save(dict(version=3,jobs=self.jobs,positions=self.positions,empty_stock=self.empty_stock))

    @staticmethod
    def _backup_v1(store):
        if store.path.exists():
            raw=store.path.read_bytes()
            version=json.loads(raw).get('version')
            if version in {1,2}:
                tag='v1.before_rcs_p2' if version==1 else 'v2.before_rcs_p3'
                target=store.path.with_name(store.path.stem+'.'+tag+'.json')
                if target.exists() and target.read_bytes()!=raw:
                    target=store.path.with_name(store.path.stem+'.'+tag+'.'+hashlib.sha256(raw).hexdigest()[:12]+'.json')
                try:
                    with target.open('xb') as stream:stream.write(raw)
                except FileExistsError:pass

    @staticmethod
    def at_position(position):return 'AT_SOURCE' if position=='source' else 'AT_OUTPUT'

    @staticmethod
    def position(job):return job.get('position','source')

    def _change(self,action):
        with self.lock:
            if self.startup_error:raise ValueError(self.error)
            old=deepcopy((self.jobs,self.positions,self.empty_stock))
            try:
                result=action();self._persist();return result
            except Exception as exc:
                self.jobs,self.positions,self.empty_stock=old
                self.error='RCS台账未能保存，业务已暂停：'+str(exc)
                self.suspend_writes()
                raise

    def snapshot(self):
        with self.lock:
            return dict(config=deepcopy(self.config),jobs=deepcopy(list(self.jobs.values())),empty_stock=deepcopy(self.empty_stock),
                positions=deepcopy(self.positions),online=self.online.is_set(),
                write_enabled=self.write_enabled.is_set(),paused=self.paused.is_set(),
                working=self.working,error=self.error,startup_error=self.startup_error,
                config_needs_review=self.config_needs_review,
                automation=self.auto.snapshot() if self.auto else dict(mode='off',rows=[]),
                last_response=deepcopy(self.last_response))

    def save_config(self,value):
        value=validate_rcs_config(value)
        with self.lock:
            if self.startup_error: raise ValueError(self.error)
            ignored={'sku_racks','auto_prepare','auto_prefetch','auto_output','empty_carriers',
                'finished_return_type','finished_return_zone','version','stations','automation'}
            if any(j['physical']!='RELEASED' for j in self.jobs.values()) and any(
                    self.config.get(k)!=v for k,v in value.items() if k not in ignored):
                raise ValueError('仍有未解除的物流占用；不能更换RCS地址／模板／工位。可修改未执行的SKU映射。')
            if any(j['physical']!='RELEASED' for j in self.jobs.values()):
                for key,old in self.config['stations'].items():
                    new=value['stations'][key]
                    if old['source_site']!=new['source_site'] or old['output_site'] and old['output_site']!=new['output_site']:
                        raise ValueError('仍有未解除的物流占用，不能改已有工位配置；新增空白码垛位可保存')
            if self.auto and value['automation']!=self.config['automation']:self.auto.pause('自动规则已修改，请核对后重新启动／接管')
            if self.config_store.path.exists():
                raw=self.config_store.path.read_bytes()
                if 'automation' not in json.loads(raw):
                    backup=self.config_store.path.with_name('rcs_config.before_auto_p6.'+hashlib.sha256(raw).hexdigest()[:12]+'.json')
                    if not backup.exists():backup.write_bytes(raw)
            self._backup_v1(self.config_store)
            self.config_store.save(value);self.config=deepcopy(value);self.config_needs_review=False
        self._emit('配置与SKU料架映射已保存；现有任务使用原冻结参数')

    def connect(self):
        if self.startup_error: raise ValueError(self.error)
        if self.closed.is_set(): raise ValueError('RCS服务已经关闭')
        self.online.set()
        if self.thread is None:
            self.thread=Thread(target=self._run,name='host-rcs',daemon=True);self.thread.start()
        self._emit('通讯已启用，尚未通过新查询验证；未自动发送或重放任务')

    def disconnect(self):
        if self.auto:self.auto.pause('RCS通讯已停用')
        self.online.clear();self.write_enabled.clear();self.generation+=1
        self._emit('通讯停用，物流任务和占用记录保留')

    def allow_writes(self,enabled):
        if enabled:
            if not self.online.is_set(): raise ValueError('请先启用RCS通讯')
            if self.config_needs_review:raise ValueError('旧RCS配置已兼容读取，请核对四位置并保存后再允许业务下发')
            self.write_enabled.set()
        else:
            self.write_enabled.clear();self.generation+=1
            if self.auto:self.auto.pause('RCS业务下发已关闭')

    def suspend_writes(self):
        self.paused.set();self.generation+=1
        if self.auto:self.auto.pause('Host停止自动业务，保留只读监视')

    def resume_writes(self):
        self.paused.clear()  # Old queued generations are NEVER replayed.

    def clear_local_ledger(self,*,confirmed=False,before_clear=None):
        """Archive before reset; never cancel, move or replay a remote task."""
        if not confirmed:raise ValueError('须先核对RCS任务和现场实物，明确确认清空本地台账')
        with self.lock:
            if self.startup_error:raise ValueError(self.error)
            if self.auto:self.auto.reset('本地台账已清空，需重新核对')
            self.write_enabled.clear();self.generation+=1
            archive=self.task_store.path.parent/'rcs_ledger_archives'/(
                datetime.now().strftime('%Y%m%d_%H%M%S_%f')+'_'+uuid4().hex[:8])
            archive.mkdir(parents=True,exist_ok=False)
            if self.task_store.path.exists():
                with (archive/'rcs_tasks.original.json').open('xb') as stream:
                    stream.write(self.task_store.path.read_bytes());stream.flush();os.fsync(stream.fileno())
            JsonStateStore(archive/'snapshot.json').save(dict(action='operator_clear_local_rcs_ledger',time=now(),
                ledger=dict(version=3,jobs=deepcopy(self.jobs),positions=deepcopy(self.positions),empty_stock=deepcopy(self.empty_stock)),
                last_response=deepcopy(self.last_response),working=self.working,
                remote_tasks_not_cancelled=True))
            # Persist production invalidation before removing its resource evidence.
            if before_clear:before_clear()
            self.task_store.save(dict(version=3,jobs={},positions={},empty_stock={}))
            self.retired_ledgers[self.ledger_epoch]=archive;self.ledger_epoch+=1
            self.jobs={};self.positions={};self.empty_stock={};self.last_response={};self.error=''
        self._emit('本地RCS台账已归档并清空，业务下发已关闭；通讯保持，未取消远端任务。归档：'+str(archive),'WARNING')
        return archive

    def _retired_outcome(self,item,*,result=None,error=None):
        """Late responses stay with the removed ledger, never the new one."""
        archive=self.retired_ledgers.get(item.get('ledger_epoch',0))
        if archive is None:return
        try:
            with (archive/'late_responses.ndjson').open('a',encoding='utf8') as stream:
                stream.write(json.dumps(dict(time=now(),id=item['id'],action=item['action'],
                    result=result,error=error),ensure_ascii=False)+'\n')
                stream.flush();os.fsync(stream.fileno())
            self._emit('已清空台账的旧请求回包已归档，未更新当前台账')
        except OSError as exc:self._emit('旧请求晚到结果归档失败：'+str(exc),'ERROR')

    @staticmethod
    def validate_binding(binding,station,position):
        if (not isinstance(binding,dict) or binding.get('station')!=station or binding.get('position')!=position
                or type(binding.get('pallet_no')) is not int or binding['pallet_no']<1):raise ValueError('生产资源关联无效')
        for field in ['order_id','request_key']:identifier(binding.get(field),'生产关联'+field,512)
        identifier(binding.get('sku',''),'生产SKU',512,optional=position=='output')
        if position=='output' and binding.get('sku'):raise ValueError('空托盘资源不应带纸箱SKU')

    def bind(self,task_id,binding,*,verified=False,allow_rebind=False):
        if not verified:raise ValueError('关联前须现场核对纸箱SKU或实际空托盘')
        with self.lock:
            job=self.jobs[task_id];position=self.position(job)
            self.validate_binding(binding,job['station'],position)
            if job['kind'] not in {'DELIVERY','REGISTERED'} or job['physical']!=self.at_position(position):
                raise ValueError('先确认所选载具实际物流到位，才能关联生产')
            if job['needs_review']:raise ValueError('旧任务待核对，不能直接关联生产')
            if job['site']!=self.config['stations'][str(job['station'])][position+'_site']:
                raise ValueError('冻结站点与当前生产位置不同')
            if position=='source' and job['sku'] and job['sku']!=binding['sku']:
                raise ValueError('生产SKU不一致：计划{}，运输声明{}，载具{}'.format(binding['sku'],job['sku'],job['carrier']))
            if job.get('binding') and job['binding']!=binding and not allow_rebind:raise ValueError('载具已关联其他生产资源')
            if any(j['id']!=task_id and j['kind'] in {'DELIVERY','REGISTERED'} and j.get('binding')==binding
                   for j in self._open()):raise ValueError('该生产请求已有另一运输记录；先核对处理，不能自动取消')
            self._change(lambda:job.update(binding=deepcopy(binding),updated_at=now()))
        self._emit(context(job)+'｜已关联生产资源，尚未放行作业')

    def mark_empty_ready(self,carrier,*,confirmed=False):
        identifier(carrier,'空托盘载具号',16)
        if not confirmed:raise ValueError('请确认该载具实际已补好空托盘')
        with self.lock:
            if carrier not in self.config['empty_carriers']:raise ValueError('请先将载具加入空托盘候选并保存')
            if any(j['carrier']==carrier for j in self._open()):raise ValueError('载具仍有未结束占用，不能标为空盘可用')
            self._change(lambda:self.empty_stock.__setitem__(carrier,'ready'))
        self._emit('人工确认载具已补好空托盘：'+carrier)

    def managed(self,station,position='source'):
        with self.lock:
            return bool(self.config['auto_prepare' if position=='source' else 'auto_output'] and
                self.config['stations'][str(station)]['enabled' if position=='source' else 'output_enabled'])

    def _profile(self):
        return deepcopy({k:v for k,v in self.config.items() if k not in {'stations','sku_racks','auto_prepare','auto_prefetch','auto_output','empty_carriers','automation'}})

    def _open(self): return [j for j in self.jobs.values() if j['physical']!='RELEASED']

    def _body(self,profile,kind,carrier,destination):
        return dict(extra=dict(carrierInfo=[dict(binCategory=profile['bin_category'],carrierCode=carrier,
            carrierType=profile['carrier_type'])],values=dict(emptyStatus=profile['empty_status'])),
            initPriority=profile['priority'],interrupt=0,robotTaskCode='HOST_'+uuid4().hex[:24],
            targetRoute=[dict(autoStart=1,code=carrier,operation='',seq=0,type='CARRIER'),
                         dict(autoStart=1,code=destination,operation='',seq=1,type='SITE' if kind=='DELIVERY' else 'ZONE')],
            taskType=profile['delivery_type'] if kind=='DELIVERY' else profile['return_type'])

    def prepare(self,station,sku='',carrier='',*,key='',role='CURRENT',position='source',binding=None,manual=False):
        if type(station) is not int or station not in (1,2) or position not in {'source','output'}:raise ValueError('送料位置无效')
        identifier(sku,'SKU',512,optional=True)
        if binding:self.validate_binding(binding,station,position)
        if self.paused.is_set() and not manual: raise ValueError('Host调度已停止，自动调度暂停')
        if self.config_needs_review:raise ValueError('请先核对并保存迁移后的RCS四位置配置')
        with self.lock:
            if not manual and not self.config['stations'][str(station)]['enabled' if position=='source' else 'output_enabled']:
                raise ValueError('该位置自动RCS尚未启用／验证')
            destination=self.config['stations'][str(station)][position+'_site']
            if not destination:raise ValueError('该位置尚未配置目标站点')
            existing=next((j for j in self._open() if j['kind']=='DELIVERY' and j['station']==station
                           and self.position(j)==position and j['physical'] in {'INBOUND',self.at_position(position)}
                           and j['sku']==sku and (not carrier or j['carrier']==carrier)),None)
            if existing:
                if existing['needs_review']: raise ValueError('原物流任务待现场核对，不能重复请求')
                if binding and existing.get('binding')!=binding:
                    raise ValueError('该位置已有未匹配的运输，请核对并明确关联当前生产，不能重复送料')
                return existing['id']
            if key:
                previous=next((j for j in self.jobs.values() if j['key']==key),None)
                if previous: return previous['id']
            busy={j['carrier'] for j in self._open()}
            occupants=[j for j in self._open() if j['station']==station and self.position(j)==position and j['physical'] in {'AT_SOURCE','AT_OUTPUT'}]
            if binding and occupants and not (role=='PREFETCH' and position=='source' and all(
                    j.get('binding') and j['binding']['order_id']==binding['order_id'] for j in occupants)):
                raise ValueError('该位置已有载具，请先核对并关联当前生产，不重复送料')
            candidates=[carrier] if carrier else (self.config['sku_racks'].get(sku,[]) if position=='source' else
                [c for c in self.config['empty_carriers'] if self.empty_stock.get(c)=='ready'])
            if not candidates: raise ValueError('SKU未配置料架号：'+sku if position=='source' else '没有已确认补好空托盘的可用载具')
            carrier=next((r for r in candidates if r not in busy),'')
            if not carrier: raise ValueError('候选料架均有未解除的物流占用：'+sku)
            identifier(carrier,'料架号',16)
            pending=[j for j in self._open() if j['kind']=='DELIVERY' and j['station']==station
                     and self.position(j)==position and j['physical']=='INBOUND']
            if pending: raise ValueError('该工位已有一批待送料；先核对现有任务，不重复预备')
            profile=self._profile()
            body=self._body(profile,'DELIVERY',carrier,destination);task_id=body['robotTaskCode']
            job=dict(id=task_id,key=key,kind='DELIVERY',station=station,sku=sku,carrier=carrier,
                position=position,site=destination,origin='order' if binding else 'manual',binding=deepcopy(binding),
                destination=destination,role=role,profile=profile,body=body,state='NEW',continue_state='NONE',
                physical='INBOUND',needs_review=False,created_at=now(),updated_at=now(),error='',events=[])
            if self.auto:job['automation']=self.auto.new_profile(job)
            def change():
                self.jobs[task_id]=job
                if carrier in self.config['empty_carriers']:self.empty_stock[carrier]='reserved'
            self._change(change)
        self.retry(task_id,confirmed=manual,manual=manual)
        return task_id

    def register_existing(self,station,position,carrier,sku='',*,confirmed=False):
        if not confirmed:raise ValueError('请先核对实物载具、位置及料架号，确认仅登记不移动')
        if type(station) is not int or station not in (1,2) or position not in {'source','output'}:
            raise ValueError('请选择有效的工位和拆垛／码垛位置')
        identifier(carrier,'现场载具号',16);identifier(sku,'SKU',512,optional=True)
        with self.lock:
            if self.config_needs_review:raise ValueError('请先核对并保存迁移后的RCS四位置配置')
            site=self.config['stations'][str(station)][position+'_site']
            if not site:raise ValueError('该位置尚未配置RCS站点编码')
            same=[j for j in self._open() if j['carrier']==carrier]
            registered=next((j for j in same if j['kind']=='REGISTERED' and j['station']==station
                and self.position(j)==position and j['physical']==self.at_position(position)),None)
            if registered:
                if registered['needs_review']:raise ValueError('原登记待核对，不能用重新登记清除恢复状态')
                if registered['sku']!=sku:raise ValueError('已有登记的SKU不一致，不能覆盖原记录')
                return registered['id']
            if same:raise ValueError('该载具已有未解除的物流占用，不能重复登记到其他记录或位置')
            if any(j['station']==station and self.position(j)==position and
                    (j['physical'] in {'AT_SOURCE','AT_OUTPUT'} or j['physical']=='INBOUND' and
                     j['continue_state'] in {'QUEUED','SENDING','ACCEPTED','UNCERTAIN'}) for j in self._open()):
                raise ValueError('该位置已占用或已有载具进站，不能登记另一载具')
            task_id='LOCAL_'+uuid4().hex[:24]
            job=dict(id=task_id,key='',kind='REGISTERED',station=station,position=position,site=site,
                origin='registered',binding=None,sku=sku,carrier=carrier,destination=site,role='EXISTING',profile=self._profile(),body={},
                state='REGISTERED',continue_state='NONE',physical=self.at_position(position),needs_review=False,
                created_at=now(),updated_at=now(),error='',events=[])
            if self.auto:job['automation']=self.auto.new_profile(job)
            def change():
                self.jobs[task_id]=job
                if carrier in self.config['empty_carriers']:self.empty_stock[carrier]='reserved'
            self._change(change)
        self._emit(context(job)+'｜现场登记；未发送料、未推进生产')
        return task_id

    def request_return(self,station,sku='',*,carrier='',position='source'):
        if position not in {'source','output'}:raise ValueError('无效的撤料位置')
        with self.lock:
            delivery=next((j for j in self._open() if j['kind'] in {'DELIVERY','REGISTERED'} and j['station']==station
                           and self.position(j)==position and j['physical']==self.at_position(position) and (not sku or j['sku']==sku)
                           and (not carrier or j['carrier']==carrier)),None)
            if delivery is None: raise ValueError('没有已确认在工位的绑定料架；请先核对并确认来料到位')
            if delivery['needs_review']:raise ValueError('原送料记录待现场核对，不能据此新建撤料')
            existing=next((j for j in self._open() if j['kind']=='RETURN' and j['carrier']==delivery['carrier']),None)
            if existing: return existing['id']
            profile=deepcopy(delivery['profile'])
            if position=='output' and delivery.get('binding'):
                if not self.config['finished_return_type'] or not self.config['finished_return_zone']:
                    raise ValueError('生产码垛载具撤出前须配置并核准成品撤出模板和区域')
                profile['return_type']=self.config['finished_return_type'];profile['return_zone']=self.config['finished_return_zone']
            body=self._body(profile,'RETURN',delivery['carrier'],profile['return_zone'])
            task_id=body['robotTaskCode']
            job=dict(id=task_id,key='',kind='RETURN',station=station,sku=delivery['sku'],carrier=delivery['carrier'],
                position=position,site=delivery.get('site',''),origin=delivery.get('origin','legacy'),
                binding=deepcopy(delivery.get('binding')),parent_id=delivery['id'],
                destination=profile['return_zone'],role='RETURN',profile=profile,body=body,state='AWAIT_OPERATOR',
                continue_state='NONE',physical=self.at_position(position),needs_review=False,created_at=now(),updated_at=now(),
                error='待人工确认机械臂允许撤料，再执行撤料；未向RCS下发',events=[])
            if self.auto:job['automation']=self.auto.new_profile(job,parent=delivery)
            self._change(lambda:self.jobs.__setitem__(task_id,job))
        self._emit(context(job)+'｜撤料意图已记录，等待现场允许；尚未下发')
        return task_id

    def retry(self,task_id,*,confirmed=False,manual=False):
        with self.lock:
            job=self.jobs[task_id]
            if job['kind']=='REGISTERED':raise ValueError('现场登记是本地记录，不能当送料任务下发或重试')
            if job['needs_review']: raise ValueError('先核对并确认此旧任务有效')
            if job['kind']=='RETURN' and not confirmed: raise ValueError('撤料前须确认机械臂让位及现场允许移动')
            if job['state'] in {'QUEUED','SENDING','ACCEPTED'}: return
            if job['state']=='UNCERTAIN': raise ValueError('受理结果不确定，不允许盲目重发；请在RCS核对并处理原任务')
            if job['physical']=='RELEASED': raise ValueError('已结束的记录不能再次发送')
            if job['physical']!=(self.at_position(self.position(job)) if job['kind']=='RETURN' else 'INBOUND'):
                raise ValueError('实物登记阶段已变化，不能重发旧阶段请求')
            self._enqueue(job,job['kind'],deepcopy(job['body']),manual=bool(manual and confirmed and
                (job['kind']=='RETURN' or not job.get('binding'))))

    def continue_delivery(self,task_id,*,confirmed=False,manual=False):
        if not confirmed: raise ValueError('请确认旧架安全离位、工位可接收且本任务已处于可继续阶段')
        with self.lock:
            job=self.jobs[task_id]
            if job['kind']!='DELIVERY' or job['physical']!='INBOUND': raise ValueError('所选不是待送料任务')
            if job['needs_review'] or job['state']!='ACCEPTED': raise ValueError('送料任务需先受理并核对')
            if any(j['station']==job['station'] and self.position(j)==self.position(job) and j['id']!=task_id
                   and (j['physical']==self.at_position(self.position(job)) or j['physical']=='INBOUND' and j['continue_state'] in {'QUEUED','SENDING','ACCEPTED','UNCERTAIN'})
                   for j in self._open()):
                raise ValueError('工位仍被其他料架占用或有另一架正在进入，禁止放行')
            if job['continue_state'] in {'QUEUED','SENDING','ACCEPTED','UNCERTAIN'}:
                raise ValueError('继续请求已发送或结果不确定，先核对RCS阶段；不自动重发继续')
            self._enqueue(job,'CONTINUE',dict(triggerType='TASK',triggerCode=task_id),manual=bool(manual and not job.get('binding')))

    def _enqueue(self,job,action,body,*,manual=False):
        generation=self.generation
        if self.paused.is_set() and not manual: raise ValueError('Host调度已停止，RCS仅允许查询及明确确认的手动撤料')
        field='continue_state' if action=='CONTINUE' else 'state'
        enabled=self.online.is_set() and self.write_enabled.is_set()
        def change():
            job[field]='QUEUED' if enabled else 'NOT_SENT'
            job['updated_at']=now();job['error']='' if enabled else 'RCS通讯或业务下发未启用；本记录未发送，启用后手工重试'
            job['last_request_epoch']=time.time()
        self._change(change)
        if enabled:self.queue.put(dict(id=job['id'],action=action,body=body,profile=deepcopy(job['profile']),generation=generation,manual=manual,ledger_epoch=self.ledger_epoch))
        self._emit(context(job)+'｜'+ACTION_NAMES[action]+('请求已排队' if enabled else '未下发：通讯或业务许可未启用'))

    def query(self,carrier):
        identifier(carrier,'料架号',16)
        if not self.online.is_set(): raise ValueError('请先启用RCS通讯')
        with self.lock:
            self.queue.put(dict(id='',action='QUERY',body=dict(carrierCode=carrier),profile=self._profile(),generation=self.generation,ledger_epoch=self.ledger_epoch))

    def continue_transport(self,task_id,*,confirmed=False,manual=False):
        with self.lock:
            job=self.jobs[task_id]
            if job['kind']=='DELIVERY':return self.continue_delivery(task_id,confirmed=confirmed,manual=manual)
            if (not confirmed or job['kind']!='RETURN' or job['state']!='ACCEPTED' or job['needs_review'] or
                    job['physical'] not in {'AT_SOURCE','AT_OUTPUT','DEPARTED'}):raise ValueError('撤料继续前须核对原任务等待阶段和允许移动')
            if job['continue_state'] not in {'NONE','NOT_SENT','REJECTED','STOPPED_NOT_SENT'}:
                raise ValueError('继续已发送或不确定，不允许重复触发')
            self._enqueue(job,'CONTINUE',dict(triggerType='TASK',triggerCode=task_id),manual=manual)

    def confirm_arrived(self,station,sku):
        with self.lock:
            job=next((j for j in self._open() if j['kind']=='DELIVERY' and j['station']==station
                      and j['sku']==sku and j['physical']=='INBOUND'),None)
            if job is None:return  # Existing manual logistics remains usable.
            self.record_arrived(job['id'],confirmed=True)

    def record_arrived(self,task_id,*,confirmed=False):
        if not confirmed:raise ValueError('须确认所选载具已到对应位置')
        with self.lock:
            job=self.jobs[task_id];position=self.position(job)
            if job['kind']!='DELIVERY' or job['physical'] not in {'INBOUND',self.at_position(position)}:
                raise ValueError('所选不是待到位或已到位的送料记录')
            if any(j['station']==job['station'] and self.position(j)==position and j['physical']==self.at_position(position)
                   and j['carrier']!=job['carrier'] for j in self._open()):raise ValueError('该位置旧载具占用尚未解除')
            self._change(lambda:job.update(physical=self.at_position(position),needs_review=False,updated_at=now()))
        self._emit(context(job)+'｜物流到位已登记，未推进生产')

    def record_departed(self,task_id,*,confirmed=False):
        if not confirmed:raise ValueError('须核对实物已离位和通道')
        with self.lock:
            job=self.jobs[task_id]
            if job['physical'] not in {'AT_SOURCE','AT_OUTPUT','DEPARTED'}:raise ValueError('所选记录未登记在位，不能按此记录确认离位')
            self.confirm_departed(job['station'],job['sku'],position=self.position(job),carrier=job['carrier'])

    def confirm_departed(self,station,sku,*,position='source',carrier=''):
        with self.lock:
            related=[j for j in self._open() if j['station']==station and j['sku']==sku and self.position(j)==position
                     and j['physical']==self.at_position(position) and (not carrier or j['carrier']==carrier)]
            if not related:return
            self._change(lambda:[j.update(physical='DEPARTED',updated_at=now()) for j in related])
        if related:self._emit('人工确认工位{}旧架已离位；返库任务与物理架占用仍保留'.format(station))

    def review(self,task_id,*,confirmed=False):
        if not confirmed: raise ValueError('须确认已核对远端任务及现场实物')
        self._change(lambda:self.jobs[task_id].update(needs_review=False,updated_at=now()))

    def finish(self,task_id,*,confirmed=False):
        if not confirmed: raise ValueError('须确认远端动作已结束且实物不再占工作位／等待位')
        with self.lock:
            job=self.jobs[task_id]
            if job['physical']=='RELEASED':return
            if job['physical'] in {'AT_SOURCE','AT_OUTPUT'}: raise ValueError('载具仍登记在位置，请先核对实际清场并确认已离位')
            carrier=job['carrier']
            if any(j['carrier']==carrier and (j['state'] in {'QUEUED','SENDING'} or
                   j['continue_state'] in {'QUEUED','SENDING'}) for j in self._open()):
                raise ValueError('该架仍有本机排队或发送中的请求，不能解除占用')
            def change():
                for item in self._open():
                    if item['carrier']==carrier:item.update(physical='RELEASED',needs_review=False,updated_at=now())
                if carrier in self.config['empty_carriers']:self.empty_stock[carrier]='needs_replenish'
            self._change(change)
        self._emit('人工核对后释放本地料架占用：'+carrier+'；没有向RCS发取消或移动')

    def mark_review(self):
        try:
            self._change(lambda:[j.update(needs_review=True) for j in self._open()])
        except Exception as exc:
            self.error='RCS核对标记保存失败，原任务保留：'+str(exc);self.suspend_writes()
            self._emit(self.error,'ERROR')

    def _run(self):
        while not self.closed.is_set():
            try:item=self.queue.get(timeout=.1)
            except Empty:continue
            action=item['action'];field='continue_state' if action=='CONTINUE' else 'state'
            try:
                with self.lock:
                    if item.get('ledger_epoch',0)!=self.ledger_epoch:continue
                if action!='QUERY':
                    with self.lock:
                        if item.get('ledger_epoch',0)!=self.ledger_epoch:continue
                        job=self.jobs[item['id']]
                        manual=bool(item.get('manual') and action in {'RETURN','DELIVERY','CONTINUE'})
                        if (not self.online.is_set() or not self.write_enabled.is_set() or self.paused.is_set() and not manual
                                or item['generation']!=self.generation or job['needs_review'] or getattr(self,'business_hold',lambda:False)()):
                            self._change(lambda:job.update(**{field:'STOPPED_NOT_SENT'},error='旧代次或停止状态，未下发'))
                            continue
                        self._change(lambda:job.update(**{field:'SENDING'},error='',updated_at=now()))
                        if (self.paused.is_set() and not manual or not self.online.is_set() or not self.write_enabled.is_set()
                                or item['generation']!=self.generation or getattr(self,'business_hold',lambda:False)()):
                            self._change(lambda:job.update(**{field:'STOPPED_NOT_SENT'},error='发送前停止，未下发'))
                            continue
                elif not self.online.is_set():continue
                self.working=item['id'] or 'QUERY'
                result=self.client.call(item['profile'],action,item['body'])
                with self.lock:
                    if item.get('ledger_epoch',0)!=self.ledger_epoch:
                        self._retired_outcome(item,result=result);continue
                    self.last_response=result
                    if action=='QUERY':
                        data=result['response_body'].get('data')
                        if not isinstance(data,dict) or data.get('carrierCode')!=item['body']['carrierCode']:
                            raise RcsError('位置返回的料架号与查询不一致',response=result)
                        self._change(lambda:self.positions.__setitem__(data['carrierCode'],dict(data=deepcopy(data),time=now())))
                    else:
                        job=self.jobs[item['id']]
                        data=result['response_body'].get('data')
                        if isinstance(data,dict) and data.get('robotTaskCode',item['id'])!=item['id']:
                            raise RcsError('响应任务号与原请求不一致，请核对远端',uncertain=True,response=result)
                        def accepted():
                            job.update(**{field:'ACCEPTED'},error='',updated_at=now())
                            job['continue_accepted_epoch' if action=='CONTINUE' else 'accepted_epoch']=time.time()
                            job['events']=(job['events']+[dict(time=now(),**result)])[-30:]
                        self._change(accepted)
                    self.error=''
                label=('料架'+item['body']['carrierCode']) if action=='QUERY' else context(job)
                self._emit(label+'｜'+ACTION_NAMES[action]+'：'+feedback(result),'DEBUG' if action=='QUERY' else 'INFO')
            except Exception as exc:
                with self.lock:
                    if item.get('ledger_epoch',0)!=self.ledger_epoch:
                        self._retired_outcome(item,result=getattr(exc,'response',None),error=str(exc));continue
                    self.error=str(exc)
                    if getattr(exc,'response',None):self.last_response=exc.response
                    if action!='QUERY':
                        job=self.jobs[item['id']]
                        def failed():
                            job.update(**{field:'UNCERTAIN' if not isinstance(exc,RcsError) or exc.uncertain else 'REJECTED'},error=str(exc),updated_at=now())
                            trace=getattr(exc,'response',None)
                            if trace:job['events']=(job['events']+[dict(time=now(),**trace)])[-30:]
                        try:self._change(failed)
                        except Exception:self.suspend_writes()
                label=('料架'+item['body']['carrierCode']) if action=='QUERY' else context(job)
                self._emit(label+'｜'+ACTION_NAMES[action]+'失败：'+feedback(getattr(exc,'response',None),str(exc)),'ERROR')
            finally:
                self.working='';self.queue.task_done()

    def close(self):
        if self.auto:self.auto.close()
        self.suspend_writes();self.online.clear();self.closed.set()
        if self.thread:self.thread.join(timeout=1)


class RcsLogisticsAdapter(AGVAdapter):
    """Only material handling is opted in. Other logistics remain manual."""
    def __init__(self,manual,service,controller=None):self.manual,self.service,self.controller=manual,service,controller
    def __getattr__(self,key):return getattr(self.manual,key)
    def request_source(self,station_id,spec_code,command_id=None,run_id=''):
        result=self.manual.request_source(station_id,spec_code,command_id,run_id)
        if self.service.managed(station_id):
            try:
                if self.controller:self.controller.rcs_bridge.request(station_id,'source',spec_code)
                else:self.service.prepare(station_id,spec_code,key=command_id or '')
            except Exception as exc:self.service._emit('送料未下发：'+str(exc),'ERROR')
        return result
    def release_source(self,station_id,spec_code,reason):
        self.manual.release_source(station_id,spec_code,reason)
        if self.controller or self.service.managed(station_id):
            try:
                if self.controller:self.controller.rcs_bridge.release(station_id,'source',spec_code)
                else:self.service.request_return(station_id,spec_code)
            except Exception as exc:self.service._emit('撤料意图待处理：'+str(exc),'WARNING')
    def request_output_pallet(self,station_id,pallet_no):
        result=self.manual.request_output_pallet(station_id,pallet_no)
        if self.controller and self.service.managed(station_id,'output'):
            try:self.controller.rcs_bridge.request(station_id,'output')
            except Exception as exc:self.service._emit('空托盘未申请：'+str(exc),'WARNING')
        return result
    def release_output_pallet(self,station_id,pallet_no,reason):
        self.manual.release_output_pallet(station_id,pallet_no,reason)
        if self.controller:
            try:self.controller.rcs_bridge.release(station_id,'output')
            except Exception as exc:self.service._emit('成品撤出意图待处理：'+str(exc),'WARNING')
    def request_full_pallet(self,*a,**k):return self.manual.request_full_pallet(*a,**k)
    def transfer_source(self,*a,**k):
        self.service._emit('跨工位料架转运保留人工流程，未发第二次独立送料','WARNING')
        return self.manual.transfer_source(*a,**k)
    def reset(self):
        self.manual.reset();self.service.mark_review()  # Never erase remote jobs or carrier reservations.
