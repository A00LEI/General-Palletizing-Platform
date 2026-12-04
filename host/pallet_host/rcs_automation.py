"""Commissioned RCS observation and logistics progression, separate from Qt and HTTP writes."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import datetime
import json
from pathlib import Path
from threading import Event,Thread,local
import time
from uuid import uuid4

from .rcs_http import RcsHttpClient
from .rcs_display import context


class RcsAutomation:
    def __init__(self,controller,service):
        self.c,self.s=controller,service
        self.monitoring=Event();self.active=Event();self.closed=Event();self.thread=None;self.pool=None
        self.run_id='';self.revision=0;self.reason='尚未启用只读监视';self.watch=set()
        self.positions={};self.tasks={};self.pending={};self.due={};self.failures={};self.rows={}
        self.arrivals={};self.last_read_started={}
        self.public=dict(mode='off',reason=self.reason,rows=[]);self.client=RcsHttpClient()
        self.production_context=local();self._stage_clock=time.monotonic

    def snapshot(self):return deepcopy(self.public)

    def diagnostic(self,job):
        if not job:return {}
        return deepcopy(dict(position=self.positions.get(job['carrier']),task=self.tasks.get(job['id'])))

    def _start_thread(self):
        if self.closed.is_set():raise ValueError('自动监视服务已关闭')
        if self.thread is None:
            self.pool=ThreadPoolExecutor(max_workers=2,thread_name_prefix='rcs-read')
            self.thread=Thread(target=self._run,daemon=True,name='rcs-automation');self.thread.start()

    def observe(self):
        if not self.s.online.is_set():raise ValueError('请先启用RCS通讯')
        self.monitoring.set();self._start_thread();self.reason='只读记录；不会自动移动或放行生产'

    def start(self,*,positions_checked=False):
        if not positions_checked:raise ValueError('须核对四位置、未知在位载具和通道，再允许自动联动')
        if not self.s.online.is_set() or not self.s.write_enabled.is_set():raise ValueError('先启用RCS通讯和本次业务下发许可')
        if self.s.config_needs_review:raise ValueError('先核对并保存旧RCS四位置配置')
        if not any(r[k] for r in self.s.config['automation']['positions'].values() for k in
                ['arrival_verified','wait_verified','clear_verified','return_verified','return_wait_verified']):
            raise ValueError('先只读验证并核准至少一个阶段；未核准阶段仍由人工处理')
        self.observe();self.revision+=1;self.positions={};self.tasks={};self.due={};self.arrivals={}
        self.run_id=uuid4().hex;self.service_generation=self.s.generation;self.dispatch_generation=self.c._dispatch_generation
        self.reason='自动联动已启用；新任务按核准规则推进，旧任务需明确接管';self.active.set()

    def pause(self,reason='已转只读监视'):
        self.active.clear();self.run_id='';self.revision+=1;self.reason=reason

    def reset(self,reason):
        self.pause(reason);self.positions={};self.tasks={};self.watch.clear();self.rows={};self.due={};self.arrivals={}

    def close(self):
        self.active.clear();self.monitoring.clear();self.closed.set()
        if self.thread:self.thread.join(1)
        if self.pool:self.pool.shutdown(wait=False,cancel_futures=True)

    def new_profile(self,job,parent=None):
        if not self.active.is_set():return dict(managed=False)
        if parent and not self._owned(parent):return dict(managed=False)
        cfg=self.s.config['automation'];key=str(job['station'])+'.'+job.get('position','source')
        return dict(managed=True,run_id=self.run_id,rule=deepcopy(parent['automation']['rule'] if parent else cfg['positions'][key]),
            options={k:deepcopy(v) for k,v in cfg.items() if k!='positions'},started_epoch=time.time(),
            production_clear_done=False,clear_confirmed=False)

    def _owned(self,job):
        a=job.get('automation') or {}
        return bool(self.active.is_set() and a.get('managed') and a.get('run_id')==self.run_id and not job['needs_review'])

    def adopt(self,task_id,*,checked=False,arm_clear=False):
        if not checked or not self.active.is_set():raise ValueError('先启动自动联动并核对原任务、实物和阶段')
        with self.c.lock,self.s.lock:
            job=self.s.jobs[task_id]
            if job['physical']=='RELEASED':raise ValueError('已结束记录不能接管执行')
            profile=self.new_profile(job);profile['operator_arm_clear']=bool(arm_clear)
            timeout_error=job.get('error','').startswith(('自动阶段等待超时','自动物流阶段等待超时'))
            self.s._change(lambda:job.update(needs_review=False,automation=profile,
                error='' if timeout_error else job.get('error','')))
            self.revision+=1;self.positions.pop(job['carrier'],None);self.tasks.pop(task_id,None);self.arrivals.pop(task_id,None);self.rows.pop(task_id,None)
        self.reason='已接管所选任务；等待新的有效观测，不重发旧请求'

    def manual(self,task_id,*,checked=False):
        if not checked:raise ValueError('须核对后转人工接管')
        with self.c.lock,self.s.lock:
            job=self.s.jobs[task_id]
            self.s._change(lambda:job.update(needs_review=False,automation=dict(managed=False)))

    def add_watch(self,carrier):
        from .rcs_config import identifier
        identifier(carrier,'监视料架号',16);self.watch.add(carrier);self.observe()

    def _audit(self,value):
        directory=self.s.task_store.path.parent/'rcs_observations';directory.mkdir(parents=True,exist_ok=True)
        path=directory/(datetime.now().strftime('%Y%m%d')+'.ndjson')
        with path.open('a',encoding='utf8') as stream:stream.write(json.dumps(value,ensure_ascii=False)+'\n')
        return path

    def mark(self,carrier,phase):
        return self._audit(dict(kind='operator_marker',time=datetime.now().astimezone().isoformat(),carrier=carrier,phase=phase))

    def _read(self,kind,key,profile):
        started=time.monotonic();epoch=time.time();error_kind='query'
        try:
            trace=self.client.call(profile,'QUERY' if kind=='position' else 'TASK_QUERY',
                dict(carrierCode=key) if kind=='position' else dict(robotTaskCode=key))
            data=trace['response_body'].get('data')
            error_kind='contract'
            if not isinstance(data,dict):raise ValueError('业务data不是对象')
            if data.get('carrierCode' if kind=='position' else 'robotTaskCode')!=key:raise ValueError('只读查询返回身份与原请求不一致')
            if kind=='task' and data.get('taskStatus') not in {'QUEUE','WAIT','EXECUTING','MANUALED','FINISHED','CANCELLED'}:
                raise ValueError('未识别的任务状态；须核对现场契约')
            if kind=='position' and not (data.get('siteName') or data.get('siteCode')):raise ValueError('位置名称和编码均为空')
            return dict(data=data,trace=trace,error='',error_kind='',requested=started,requested_epoch=epoch)
        except Exception as exc:
            return dict(data={},trace=getattr(exc,'response',None),error=str(exc),error_kind=error_kind,requested=started,requested_epoch=epoch)

    def _consume(self,future,meta):
        kind,key,epoch,rev=meta;value=future.result();value.update(received=time.monotonic(),time=datetime.now().astimezone().isoformat())
        with self.s.lock:
            valid=epoch==self.s.ledger_epoch and rev==self.revision
            self._audit(dict(kind=kind,key=key,time=value['time'],ledger_epoch=epoch,current=valid,**{k:v for k,v in value.items() if k not in {'time'}}))
            if not valid:return
            cache=self.positions if kind=='position' else self.tasks;old=cache.get(key,{})
            data=value['data'];fingerprint=(data.get('mapCode'),data.get('siteCode'),data.get('siteName')) if kind=='position' else (data.get('taskStatus'),)
            same=not value['error'] and not old.get('error') and old.get('fingerprint')==fingerprint
            value.update(fingerprint=fingerprint,count=old.get('count',0)+1 if same else 1,since=old.get('since',value['received']) if same else value['received'])
            if value['error']:value['count']=0
            cache[key]=value
            if kind=='position':self.s.positions[key]=dict(data=deepcopy(data),time=value['time'],error=value['error'],source='automatic_read')
        self.failures[(kind,key)]=self.failures.get((kind,key),0)+1 if value['error'] else 0

    def _stable(self,job,kind='position',fence=0):
        value=(self.positions if kind=='position' else self.tasks).get(job['carrier'] if kind=='position' else job['id'])
        cfg=job.get('automation',{}).get('options') or self.s.config['automation']
        fence=max(fence,job.get('automation',{}).get('started_epoch',0))
        if (not value or value.get('error') or time.monotonic()-value['received']>cfg['freshness_seconds'] or
                value['count']<cfg['stable_samples'] or
                (cfg['stable_samples']>1 and value['received']-value['since']<cfg['stable_seconds']) or
                value['requested_epoch']<fence):return None
        return value['data']

    def _point(self,job,stage,fence=0):
        rule=job['automation']['rule']
        if not rule.get(stage+'_verified'):return False
        data=self._stable(job,fence=fence)
        allowed=[rule['arrival_site']] if stage=='arrival' else rule[stage+'_sites']
        matched=bool(data and data.get('mapCode')==rule['map_code'] and data.get(rule['site_field']) in allowed)
        if stage=='arrival' and matched:
            self.arrivals[job['id']]=deepcopy(self.positions[job['carrier']])
        return matched

    def _arrival_issue(self,job):
        a=job['automation'];rule=a['rule'];value=self.positions.get(job['carrier'],{})
        if not rule.get('arrival_verified'):return '本任务的到位规则尚未核准，请核对规则并重新接管或人工确认'
        # A valid contradictory location invalidates the prior occupancy immediately.
        if value and not value.get('error'):
            data=value['data']
            if data.get('mapCode')!=rule['map_code'] or data.get(rule['site_field'])!=rule['arrival_site']:
                self.arrivals.pop(job['id'],None)
                return '最新位置不符：地图{}，{}={}；应为地图{}，{}={}'.format(
                    data.get('mapCode',''),rule['site_field'],data.get(rule['site_field'],''),
                    rule['map_code'],rule['site_field'],rule['arrival_site'])
        if self._point(job,'arrival'):return ''
        if value.get('error') and value.get('error_kind')=='contract':
            self.arrivals.pop(job['id'],None)
            return '位置响应身份或数据无效：'+value['error']
        prior=self.arrivals.get(job['id'])
        if prior and time.monotonic()-prior['received']<=a['options']['freshness_seconds']:
            return ''  # Bounded continuity only; never used to approve new logistics moves.
        if value.get('error'):return '位置查询失败且最近在位确认已过期或缺失：'+value['error']
        if not value:return '本次接管后尚未取得有效位置响应'
        if time.monotonic()-value['received']>a['options']['freshness_seconds']:
            return '最近位置观测已超过有效期（{:g}秒）'.format(a['options']['freshness_seconds'])
        return '本次位置尚未满足所选稳定样本数或时长，请检查本任务冻结的轮询参数'

    def resource_error(self,station):
        # Only resources bound to the current request may hold this production cycle.
        with self.s.lock:
            jobs=[deepcopy(j) for pos in ['source','output']
                for j in [self.c.rcs_bridge.bound(station.station_id,pos)] if j and
                j['physical']==self.s.at_position(pos) and j.get('automation',{}).get('managed')]
        for job in jobs:
            if job['automation'].get('arrival_manual_confirmed'):continue
            issue=self._arrival_issue(job)
            if issue:
                return '工位{}{}位／料架{}：{}；暂停后续拍照与机器人任务，等待有效位置或人工核对'.format(
                    job['station'],'拆垛' if job.get('position','source')=='source' else '码垛',job['carrier'],issue)
        return ''

    def manual_arrival(self,station,position):
        if getattr(self.production_context,'automatic',False):return
        job=self.c.rcs_bridge.bound(station,position)
        if job and job.get('automation',{}).get('managed'):
            self.s._change(lambda:self.s.jobs[job['id']]['automation'].update(arrival_manual_confirmed=True))

    def _allowed(self,job):
        return bool(self._owned(job) and self.s.online.is_set() and self.s.write_enabled.is_set() and
            self.s.generation==self.service_generation and self.c._dispatch_generation==self.dispatch_generation and
            (not job.get('binding') or not self.c.dispatch_stopped))

    def _gate_free(self,job):
        for old in self.s._open():
            if old['carrier']==job['carrier'] or old['station']!=job['station'] or old.get('position','source')!=job.get('position','source'):continue
            if old['physical'] in {'AT_SOURCE','AT_OUTPUT'}:return False
            if old['kind']=='RETURN' and old['physical']=='DEPARTED':
                data=self._stable(old)
                if not (old.get('automation',{}).get('clear_confirmed') and self._owned(old) and data and
                        data.get('mapCode')==old['automation']['rule']['map_code'] and data.get(old['automation']['rule']['site_field']) and
                        data.get(old['automation']['rule']['site_field'])!=old['automation']['rule']['arrival_site']):return False
        return True

    def _production_matches(self,job):
        binding=job.get('binding');st=self.c.stations[job['station']]
        return bool(binding and st.plan and st.plan.task_id==binding['order_id'] and st.plan.placements and
            st.plan.placements[0].pallet_no==binding['pallet_no'] and st.state.value not in {'ALARM','RECOVERY_REQUIRED'})

    def _deliver_resource(self,job):
        if not job['automation']['options']['production_auto'] or not self._production_matches(job):return
        st=self.c.stations[job['station']];pos=job.get('position','source')
        requested=st.requested_source_spec if pos=='source' else st.requested_output_pallet
        expected=job['binding']['sku'] if pos=='source' else job['binding']['pallet_no']
        if requested!=expected:
            if st.resources_ready() and st.station_id in self.c._rcs_waiting and not self.resource_error(st):
                self.c._rcs_waiting.discard(st.station_id);self.c._sync_resources_locked(st);self.c._pump_locked();self.c._save_and_emit_locked()
            return
        self.production_context.automatic=True
        try:
            if pos=='source':self.c.mark_source_ready(job['station'])
            else:self.c.mark_output_ready(job['station'])
        finally:self.production_context.automatic=False

    def _clear_resource(self,job):
        if job['automation'].get('production_clear_done') or not self._production_matches(job):return
        st=self.c.stations[job['station']];pos=job.get('position','source')
        current=self.c.rcs_bridge.bound(job['station'],pos)
        if current and current.get('binding',{}).get('request_key')!=job['binding']['request_key']:return
        pending=st.source_clear_pending if pos=='source' else st.output_clear_pending
        expected=st.source_spec==job['binding']['sku'] if pos=='source' else st.output_pallet==job['binding']['pallet_no']
        if pending and expected:
            if pos=='source':self.c.mark_source_cleared(job['station'])
            else:self.c.mark_output_cleared(job['station'])
            self.s._change(lambda:job['automation'].update(production_clear_done=True))

    def _return_chain_issue(self,job):
        """A detached rack stays tied to its original transport, not the new cycle."""
        parent=self.s.jobs.get(job.get('parent_id'))
        if not parent or parent['kind'] not in {'DELIVERY','REGISTERED'}:
            return '原撤料关联的送料或登记记录缺失'
        if (any(parent.get(k)!=job.get(k) for k in ['station','carrier']) or
                parent.get('position','source')!=job.get('position','source') or
                parent.get('binding')!=job.get('binding') or parent.get('sku')!=job.get('sku')):
            return '撤料与原资源的工位、位置、料架或订单绑定不一致'
        if parent['physical']=='RELEASED':return '原料架占用已解除，禁止继续旧撤料任务'
        return ''

    def _check_return_continue(self,job):
        # Accepted withdrawal + matching original chain + verified clear evidence
        # authorize the detached rack's onward leg. A new rack may now be working.
        if job['physical']=='DEPARTED' and job['automation'].get('clear_confirmed'):return
        self.c.check_rcs_withdrawal(job['station'],job.get('position','source'))

    def _step(self,job):
        if getattr(self.c,'grip_blocked',False):return '共享机器人抓取异常待核对，自动业务暂停；只读监视保留'
        if not self._allowed(job):return '待明确接管或自动联动未启用'
        a=job['automation'];rule=a['rule'];opts=a['options'];pos=job.get('position','source')
        task=self._stable(job,'task',job.get('accepted_epoch',0)) if opts['task_query_enabled'] and opts['task_query_verified'] else None
        status=task.get('taskStatus') if task else None
        warning=(task.get('waring') or task.get('warning')) if task else None
        if warning and (not isinstance(warning,dict) or warning.get('errorCode') or warning.get('taskWarnCode')):
            self.s._change(lambda:job.update(needs_review=True,error='RCS任务有告警，自动推进暂停，请核对'))
            return '远端任务告警，等待人工核对'
        if status in {'CANCELLED','MANUALED'}:
            self.s._change(lambda:job.update(needs_review=True,error='RCS任务被取消／人工完成，请核对实物后接管'))
            return '远端任务异常，等待人工核对'
        if job['state']=='UNCERTAIN' and status in {'QUEUE','WAIT','EXECUTING','FINISHED'}:
            self.s._change(lambda:job.update(state='ACCEPTED',error='',reconciled_from_task_query=True))
        if job['continue_state']=='UNCERTAIN' and status!='FINISHED':return 'continue结果不确定，等待任务完成证据或人工核对，不重发'
        if job['state'] in {'REJECTED','UNCERTAIN','STOPPED_NOT_SENT','NOT_SENT'}:return '请求拒绝／不确定／未发，保留人工核对，不自动重发'
        if job['state'] in {'NEW','QUEUED','SENDING'}:return '等待接口受理，不推断实物阶段'
        fence=job.get('continue_accepted_epoch') or job.get('accepted_epoch') or a['started_epoch']
        if job['kind'] in {'DELIVERY','REGISTERED'}:
            if job['physical']=='INBOUND' and job['state']=='ACCEPTED':
                if self._point(job,'arrival',fence):
                    self.s.record_arrived(job['id'],confirmed=True)
                elif job['continue_state']=='NONE' and self._point(job,'wait',job.get('accepted_epoch',0)):
                    if not self._gate_free(job):return '旧架尚未安全清场／离位证据失效，等待进站'
                    self.c.check_rcs_withdrawal(job['station'],pos)
                    self.s.continue_transport(job['id'],confirmed=True,manual=not bool(job.get('binding')))
                    return '已发送一次continue，等待目标位置停妥'
                else:return '等待核准的带架等待阶段或稳定工位到位；缺项可人工接管'
            if job['physical']==self.s.at_position(pos):
                if self._point(job,'arrival'):
                    self._deliver_resource(job);return '料架已稳定到位；已关联资源可自动交付'
                data=self._stable(job)
                authorized=any(j['kind']=='RETURN' and j.get('parent_id')==job['id'] and j['state'] in {'QUEUED','SENDING','ACCEPTED','UNCERTAIN'} for j in self.s._open())
                if rule['arrival_verified'] and data and data.get('mapCode')==rule['map_code'] and data.get(rule['site_field']) and data.get(rule['site_field'])!=rule['arrival_site'] and not authorized:
                    self.s._change(lambda:job.update(needs_review=True,error='在位资源出现未经允许的位置变化，等待人工核对'))
                    if job.get('binding'):self.c.rcs_bridge.logistics_departed(job['id'])
                    return '异常离位，生产已阻止'
                issue=self._arrival_issue(job)
                if not issue:return '本次查询暂时异常；最近在位确认仍有效，保留生产资源；新物流动作等待新观测'
                return issue
            return '该送料已离位，返库由撤料记录跟踪'
        if job['kind']=='RETURN':
            if job['state']=='AWAIT_OPERATOR':
                if job.get('binding') and not opts['production_auto']:return '订单自动撤料未启用，等待人工允许'
                permitted=(self.c.rcs_auto_return_allowed(job) if job.get('binding') else a.get('operator_arm_clear',False))
                if job.get('binding') and a.get('operator_arm_clear') and self._production_matches(job):
                    st=self.c.stations[job['station']]
                    permitted=permitted or (st.source_clear_pending if pos=='source' else st.output_clear_pending)
                if not permitted:return '等待有效PLACED允许搬架，或人工明确允许撤料'
                self.c.check_rcs_withdrawal(job['station'],pos)
                self.s.retry(job['id'],confirmed=True,manual=not bool(job.get('binding')))
                return '已自动下发撤料，等待退出进站范围'
            if job['state']!='ACCEPTED':return '等待撤料接口受理'
            issue=self._return_chain_issue(job)
            if issue:
                self.s._change(lambda:job.update(needs_review=True,error=issue))
                return issue+'；自动撤料已暂停'
            terminal=self._point(job,'return',fence)
            data=self._stable(job,fence=fence)
            completion_task=self._stable(job,'task',fence) if opts['task_query_enabled'] and opts['task_query_verified'] else None
            finished=bool(completion_task and completion_task.get('taskStatus')=='FINISHED' and data and
                data.get('mapCode')==rule['map_code'] and data.get(rule['site_field']) and
                data.get(rule['site_field'])!=rule['arrival_site'])
            waiting=self._point(job,'return_wait',fence)
            if waiting and (terminal or finished):
                error='撤料等待位置与返库完成证据冲突，需核对RCS阶段定义'
                return error+'；等待新的一致观测，不继续、不解除占用'
            cleared=self._point(job,'clear',fence) or terminal or finished
            if cleared:
                if job['physical'] in {'AT_SOURCE','AT_OUTPUT'}:self.s.record_departed(job['id'],confirmed=True)
                if job['physical']=='DEPARTED' and not a.get('clear_confirmed'):
                    self.s._change(lambda:a.update(clear_confirmed=True))
            if job['physical']=='DEPARTED':
                self._clear_resource(job)
                if terminal or finished:
                    self.s.finish(job['id'],confirmed=True);return '返库完成，本机占用已解除；不自动认定空盘可用'
            # Departure frees the station, not the rest of the original task.
            # Continue is evaluated for both in-position and departed records.
            if job['continue_state']=='NONE' and waiting:
                self._check_return_continue(job)
                self.s.continue_transport(job['id'],confirmed=True,manual=not bool(job.get('binding')))
                return '撤料带架等待点已核准，已发送一次continue'
            if job['physical']=='DEPARTED':return '已清进站范围，继续跟踪撤料返库；架号占用保留'
            return '等待核准撤离点／返库完成；空车等待不能由载具位置推断'
        return '等待人工核对任务类型'

    def _ensure_missing_requests(self):
        if getattr(self.c,'grip_blocked',False):return
        if not self.active.is_set() or not self.s.config['automation']['production_auto'] or self.c.dispatch_stopped:return
        if not self.s.online.is_set() or not self.s.write_enabled.is_set():return
        busy={j['carrier'] for j in self.s._open()}
        for sid,st in self.c.stations.items():
            if not st.plan or st.state.value in {'ALARM','RECOVERY_REQUIRED'}:continue
            for pos in ['source','output']:
                if not self.s.managed(sid,pos) or self.c.rcs_resource_needs_reconcile(sid,pos):continue
                requested=st.requested_source_spec if pos=='source' else st.requested_output_pallet
                if requested is None:continue
                try:bound=self.c.rcs_bridge.bound(sid,pos)
                except Exception:continue
                if bound is not None:continue
                if any(j['station']==sid and j.get('position','source')==pos and j['physical'] in {'INBOUND','AT_SOURCE','AT_OUTPUT'} for j in self.s._open()):continue
                candidates=self.s.config['sku_racks'].get(requested,[]) if pos=='source' else [c for c in self.s.config['empty_carriers'] if self.s.empty_stock.get(c)=='ready']
                if any(carrier not in busy for carrier in candidates):
                    self.c.rcs_bridge.request(sid,pos);busy={j['carrier'] for j in self.s._open()}

    def _timeout_stage(self,job):
        """Time logistics transitions, never production occupancy or operator holds.

        Position freshness/identity and production binding remain independent gates.
        A semantic stage keeps changing display messages from hiding a real timeout.
        """
        if not self._owned(job) or getattr(self.c,'grip_blocked',False):return None
        if job['state'] in {'REJECTED','UNCERTAIN','STOPPED_NOT_SENT','NOT_SENT'}:return None
        if job['kind'] in {'DELIVERY','REGISTERED'} and job['physical']==self.s.at_position(job.get('position','source')):
            return None
        if job['kind']=='RETURN' and job['state']=='AWAIT_OPERATOR':return None
        return (job['kind'],job['state'],job['physical'],job.get('continue_state','NONE'))

    def tick(self):
        if self.active.is_set() and (self.s.generation!=self.service_generation or self.c._dispatch_generation!=self.dispatch_generation):
            self.pause('业务代次变化，自动联动已暂停')
        rows=[]
        with self.c.lock,self.s.lock:
            if self.active.is_set():self._ensure_missing_requests()
            for job in list(self.s._open()):
                try:reason=self._step(job) if self.active.is_set() else ('旧记录待核对；只读对账' if job['needs_review'] else '只读监视，不推进业务')
                except Exception as exc:reason='自动步骤暂停：'+str(exc)
                base=reason;old=self.rows.get(job['id'],{});stage=self._timeout_stage(job);now=self._stage_clock()
                since=old.get('since',now) if stage is not None and old.get('timeout_stage')==stage else now
                if stage is not None and now-since>self.s.config['automation']['stage_timeout_seconds']:
                    detail='自动物流阶段等待超时：{}；{}；需人工核对后接管'.format(context(job),'/'.join(stage))
                    self.s._change(lambda:job.update(needs_review=True,error=detail))
                    reason=detail+'；'+reason
                value=self.positions.get(job['carrier'],{})
                row=dict(id=job['id'],carrier=job['carrier'],station=job['station'],position=job.get('position','source'),
                    site=value.get('data',{}).get('siteName') or value.get('data',{}).get('siteCode') or '未知',
                    updated_at=value.get('time','尚无有效查询'),action=job['kind'],wait=reason,
                    error='；'.join(filter(None,[value.get('error',''),self.tasks.get(job['id'],{}).get('error','')])),since=since,base=base,timeout_stage=stage)
                self.rows[job['id']]=row;rows.append(row)
            for sid,st in self.c.stations.items():
                if not st.plan:continue
                for pos in ['source','output']:
                    requested=st.requested_source_spec if pos=='source' else st.requested_output_pallet
                    if requested is None:continue
                    try:
                        if self.c.rcs_bridge.bound(sid,pos) is not None:continue
                        if self.c.rcs_resource_needs_reconcile(sid,pos):message='台账重置后须重新登记并关联资源'
                        elif not self.s.managed(sid,pos):message='该位置未接入订单RCS，等待人工资源确认'
                        elif pos=='source':message='等待SKU '+str(requested)+'的有效料架映射或可用候选；已有未绑定架须先关联'
                        else:message='等待已确认补好空托盘的可用候选；已有空盘架须先关联'
                    except Exception as exc:message=str(exc)
                    rows.append(dict(id='pending:'+str(sid)+':'+pos,carrier='未分配',station=sid,position=pos,site='—',
                        updated_at='—',action='WAIT_RESOURCE',wait=message,error='',since=0))
        self.public=dict(mode='auto' if self.active.is_set() else 'observe' if self.monitoring.is_set() else 'off',reason=self.reason,rows=rows,
            watched=[dict(carrier=c,site=self.positions.get(c,{}).get('data',{}).get('siteName','未知'),
                updated_at=self.positions.get(c,{}).get('time',''),error=self.positions.get(c,{}).get('error','')) for c in sorted(self.watch)])

    def _run(self):
        while not self.closed.is_set():
            try:
                for future,meta in list(self.pending.items()):
                    if future.done():self.pending.pop(future);self._consume(future,meta)
                self.tick()
                if self.monitoring.is_set() and self.s.online.is_set():
                    with self.s.lock:
                        jobs=deepcopy(self.s._open());cfg=deepcopy(self.s.config['automation']);profile=self.s._profile();epoch=self.s.ledger_epoch
                    keys=[('position',c) for c in sorted(self.watch|{j['carrier'] for j in jobs})]
                    if cfg['task_query_enabled']:keys += [('task',j['id']) for j in jobs if j['kind']!='REGISTERED' and j['state'] in {'ACCEPTED','UNCERTAIN'}]
                    busy={(m[0],m[1]) for m in self.pending.values()}
                    for kind,key in sorted(keys,key=lambda k:self.due.get(k,0)):
                        if len(self.pending)>=2:break
                        if ((kind,key) in busy or time.monotonic()<self.due.get((kind,key),0) or
                                time.monotonic()-self.last_read_started.get((kind,key),float('-inf'))<cfg['poll_seconds']):continue
                        profile['timeout_seconds']=cfg['timeout_seconds']
                        self.last_read_started[(kind,key)]=time.monotonic()
                        future=self.pool.submit(self._read,kind,key,deepcopy(profile));self.pending[future]=(kind,key,epoch,self.revision)
                        self.due[(kind,key)]=time.monotonic()+cfg['poll_seconds']
            except Exception as exc:
                self.pause('只读记录／自动步骤异常：'+str(exc));self.public=dict(mode='observe',reason=self.reason,rows=[])
            self.closed.wait(.05)
