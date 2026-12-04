"""Explicit bridge between carrier transport and two production resources."""
from .controller import ControllerError


class RcsProductionBridge:
    def __init__(self,controller,service):self.c,self.s=controller,service

    def need(self,station,position,sku=None):
        st=self.c._station(station)
        if not st.plan or not st.plan.placements:raise ControllerError('该工位尚未分配生产垛，物流测试无需关联生产')
        if st.state.value in {'RECOVERY_REQUIRED','ALARM'}:raise ControllerError('先按生产报警／恢复流程核对，不能用物流操作恢复旧任务')
        placement=st.current_placement
        if position=='source':
            expected=sku or st.requested_source_spec or st.source_spec or (placement.spec_code if placement else None)
            if not expected:raise ControllerError('没有当前纸箱资源请求')
            index=next((i for i in range(st.cursor,len(st.plan.placements)) if st.plan.placements[i].spec_code==expected),None)
            if index is None:
                index=next((i for i,p in enumerate(st.plan.placements) if p.spec_code==expected),None)
            if index is None:raise ControllerError('SKU不属于该垛')
            pallet=st.plan.placements[index].pallet_no
            suffix=expected+':'+str(index)
        else:
            expected='';pallet=st.requested_output_pallet or st.output_pallet or (placement.pallet_no if placement else st.plan.placements[-1].pallet_no)
            suffix='empty'
        return dict(order_id=st.plan.task_id,pallet_no=pallet,station=station,position=position,sku=expected,
            request_key='{}:{}:{}:{}:{}'.format(st.plan.task_id,station,pallet,position,suffix))

    def request(self,station,position,sku=None,prefetch=False):
        if self.c.dispatch_stopped:raise ControllerError('生产调度已停止')
        if self.c.rcs_resource_needs_reconcile(station,position):
            raise ControllerError('本地RCS台账已重置，先核对并登记、关联当前资源；不自动补发旧请求')
        binding=self.need(station,position,sku)
        expired=[j for j in self.s.snapshot()['jobs'] if j['kind'] in {'DELIVERY','REGISTERED'} and j.get('binding') and
            j['station']==station and j.get('position','source')==position and j['physical'] in {'DEPARTED','RELEASED'} and
            all(j['binding'].get(k)==binding[k] for k in ['order_id','pallet_no','sku'])]
        if expired:binding['request_key']+=':supply:'+str(len(expired))
        return self.s.prepare(station,binding['sku'],position=position,binding=binding,
            key=binding['request_key'],role='PREFETCH' if prefetch else 'CURRENT')

    def bound(self,station,position):
        st=self.c._station(station)
        if not st.plan:return None
        expected=(st.requested_source_spec or st.source_spec or (st.current_placement.spec_code if st.current_placement else None)) if position=='source' else ''
        pallet=(st.requested_output_pallet or st.output_pallet or (st.current_placement.pallet_no if st.current_placement else None))
        jobs=self.s.snapshot()['jobs']
        candidates=[j for j in jobs if j['kind'] in {'DELIVERY','REGISTERED'} and j['station']==station and
            j.get('position','source')==position and j['physical'] not in {'DEPARTED','RELEASED'} and j.get('binding') and
            j['binding']['order_id']==st.plan.task_id and (j['binding']['sku']==expected if position=='source' else j['binding']['pallet_no']==pallet)]
        if len(candidates)>1:raise ControllerError('生产资源关联不唯一，请核对旧任务')
        return candidates[0] if candidates else None

    def bind_selected(self,task_id):
        with self.c.lock:
            if self.c.dispatch_stopped:raise ControllerError('先手动开始／恢复生产订单；独立物流无需关联')
            job=self.s.snapshot()['jobs'];job=next(j for j in job if j['id']==task_id)
            binding=self.need(job['station'],job.get('position','source'))
            old=job.get('binding');allow=False
            if old and all(old.get(k)==binding[k] for k in ['order_id','pallet_no','station','position','sku']):binding=old
            if old and old!=binding:
                plans=[st.plan for st in self.c.stations.values() if st.plan]+list(self.c._pending_pallet_plans)
                if any(p.task_id==old['order_id'] for p in plans):raise ControllerError('原关联订单仍在执行或排队，不能接管载具')
                allow=True
            self.s.bind(task_id,binding,verified=True,allow_rebind=allow)
            value=self.c._rcs_reconcile.get(str(job['station']),{})
            if self.c.rcs_resource_needs_reconcile(job['station'],job.get('position','source')):
                value['positions'].remove(job.get('position','source'))
                if not value['positions']:self.c._rcs_reconcile.pop(str(job['station']),None)
                self.c._save_and_emit_locked()

    def confirm(self,station,position):
        """Production button only. Pure logistics confirmation never calls here."""
        st=self.c._station(station);job=self.bound(station,position)
        if st.source_clear_pending if position=='source' else st.output_clear_pending:
            raise ControllerError('请先确认原资源已清，不能重复确认其就绪')
        if job is None:
            if self.c.rcs_resource_needs_reconcile(station,position):
                raise ControllerError('RCS台账已清空，请重新登记实际载具并关联当前生产请求')
            local=[j for j in self.s.snapshot()['jobs'] if j['station']==station and j.get('position','source')==position
                and j['kind'] in {'DELIVERY','REGISTERED'} and j['physical']!='RELEASED']
            if local or self.s.managed(station,position):raise ControllerError('先在RCS页核对并关联该载具到当前生产请求，不能按SKU猜测')
            return  # Original non-RCS manual mode stays available.
        if job['needs_review']:raise ControllerError('关联运输尚待人工核对，不能放行生产')
        if job['physical']=='DEPARTED':raise ControllerError('关联载具已离位，不能确认生产就绪')
        if job['kind']=='DELIVERY':self.s.record_arrived(job['id'],confirmed=True)
        elif job['physical']!=self.s.at_position(position):raise ControllerError('关联载具未在位')

    def check_execution(self,station):
        for pos in ['source','output']:
            if self.c.rcs_resource_needs_reconcile(station,pos):
                raise ControllerError('RCS台账重置后尚未核对关联资源，禁止后续作业')
            job=self.bound(station,pos)
            if not self.s.managed(station,pos) and job is None:continue
            if job and job['needs_review'] and job.get('error'):
                raise ControllerError('RCS '+job['error'])
            if not job or job['needs_review'] or job['physical']!=self.s.at_position(pos):
                raise ControllerError('RCS {}资源未明确关联并确认在位，禁止后续作业'.format('纸箱' if pos=='source' else '空托盘'))

    def release(self,station,position,sku=None):
        # Select the currently in-position resource, not a prefetched next SKU.
        st=self.c._station(station)
        candidates=[j for j in self.s.snapshot()['jobs'] if j['station']==station and j.get('position','source')==position
            and j['kind'] in {'DELIVERY','REGISTERED'} and j['physical']==self.s.at_position(position)
            and j.get('binding') and st.plan and j['binding']['order_id']==st.plan.task_id
            and (not sku or j['binding']['sku']==sku)]
        if not candidates:return
        j=candidates[0]
        return self.s.request_return(station,carrier=j['carrier'],position=position)

    def cleared(self,station,position):
        st=self.c._station(station)
        if not st.plan:return
        old=st.source_spec if position=='source' else st.output_pallet
        if old is None:return
        jobs=self.s.snapshot()['jobs']
        def belongs(j):
            binding=j.get('binding') or {}
            return (j['station']==station and j.get('position','source')==position
                and binding.get('order_id')==st.plan.task_id
                and (binding.get('sku')==old if position=='source' else binding.get('pallet_no')==old))
        # A prefetch may already be physically in position before the old
        # production resource is cleared. Only retire the resource named by
        # the old return, never every in-position job from this order.
        parents={j['parent_id'] for j in jobs if j['kind']=='RETURN' and belongs(j) and j.get('parent_id')}
        candidates=[j for j in jobs if j['kind'] in {'DELIVERY','REGISTERED'} and belongs(j)
            and j['physical']==self.s.at_position(position)
            and (j['id'] in parents if parents else j.get('role')!='PREFETCH')]
        if len(candidates)>1:raise ControllerError('旧资源关联不唯一，请先在RCS台账核对实际离位的料架')
        for job in candidates:self.s.record_departed(job['id'],confirmed=True)

    def logistics_departed(self,task_id):
        with self.c.lock:
            job=next(j for j in self.s.snapshot()['jobs'] if j['id']==task_id)
            binding=job.get('binding');st=self.c._station(job['station'])
            if not binding or not st.plan or st.plan.task_id!=binding['order_id']:return
            position=job.get('position','source')
            ready='source_ready' if position=='source' else 'output_ready'
            pending=st.source_clear_pending if position=='source' else st.output_clear_pending
            setattr(st,ready,False)
            if not pending and not self.c.dispatch_stopped:
                self.c._set_alarm_locked(st,dict(code='RCS_RESOURCE_LEFT',message='已关联载具被确认离位，后续作业已阻止，请核对现场'))
            self.c._save_and_emit_locked()  # No box commit or progress advancement.

    def retry_pending(self):
        with self.c.lock:
            if self.c.dispatch_stopped:raise ControllerError('生产已停止，独立手动物流仍可操作；不能补发旧生产请求')
            for station,st in self.c.stations.items():
                if not st.plan:continue
                for pos in ['source','output']:
                    pending=st.source_clear_pending if pos=='source' else st.output_clear_pending
                    if pending:self.release(station,pos,st.source_spec if pos=='source' else None);continue
                    requested=st.requested_source_spec if pos=='source' else st.requested_output_pallet
                    if requested is not None and self.s.managed(station,pos):
                        task=self.request(station,pos)
                        job=self.s.jobs[task]
                        if job['state'] in {'NOT_SENT','STOPPED_NOT_SENT','REJECTED'}:self.s.retry(task)
