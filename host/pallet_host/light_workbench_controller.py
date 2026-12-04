"""Formal manual Host: six PLC points, TCP robot remains the progress authority."""
from copy import deepcopy
from dataclasses import replace
from datetime import datetime
import json
from pathlib import Path
import time
from queue import Full
from uuid import uuid4
from threading import Event

from .async_controller import AsyncMasterController
from .controller import ControllerError,MasterController
from .grip_recovery import GripRecoveryMixin
from .excel_io import verify_plan_files
from .models import StationState
from .persistence import JsonStateStore, StateStoreError
from .plc.light import LightService, migrate_connections,PROTOCOL
from .workbench_settings import verify_effective_result,validate_vision_tolerance


class LightWorkbenchController(GripRecoveryMixin,AsyncMasterController):
    light_plc = True

    def __init__(self,config,store,*args,plc_config=None,catalog=None,tool=None,**kwargs):
        self._init_grip()
        config=deepcopy(config)
        self.vision_tolerance_store=JsonStateStore(store.path.with_name('vision_tolerance.json'))
        saved_tolerance=self.vision_tolerance_store.load()
        config['dimension_tolerance']=validate_vision_tolerance(
            saved_tolerance if saved_tolerance is not None else config.get('dimension_tolerance'))
        self.prepared_request=None
        self.active_context={}
        self.plc_config=plc_config
        self.catalog,self.tool=catalog,tool
        self.plc_service=None
        self._plc_manual_enabled=False
        self._plc_status=dict(connected=False,ready=False,read_only=True,values={},error='尚未连接')
        self._target_key=None
        self._target_pending=None
        self._target_applied={}
        self._connection_epoch=0
        self._tool_seq=0
        self._scan_baseline=None
        self._last_scan={}
        self._last_plc_diagnostic=None
        self._last_scan_warning=None
        self._plc_configuration_migrated=False
        self._legacy_owner=None
        self._abandoned_requests=set()
        self._abandoned_service_tasks=set()
        self._dispatch_stop=Event()
        self._dispatch_generation=0
        self._stop_cleared=False
        self._stop_at=''
        self._stopped_feedback=[]
        self._closing=False
        self.rcs=None;self.rcs_bridge=None
        self._rcs_reconcile={}
        self._rcs_arm_clear={}
        self._rcs_waiting=set()
        super().__init__(config,store,*args,**kwargs)
        self._scan_store=self.store.path.with_name('scan_events.ndjson')

    def _load_snapshot(self):
        super()._load_snapshot()
        saved=self.store.load() or {}
        stop=saved.get('dispatch_stop',{})
        if stop.get('requested'):
            self._dispatch_stop.set()
            self._dispatch_generation+=1
        self._stop_cleared=bool(stop.get('tasks_cleared',False))
        self._stop_at=str(stop.get('time',''))
        self._stopped_feedback=deepcopy(stop.get('feedback',[]))[-100:]
        self.active_context=deepcopy(saved.get('workbench_active',{}))
        if self.active_context:
            self._plc_configuration_migrated=self.active_context['connections'].get('points',{}).get('protocol_version')!=PROTOCOL
            self.active_context['connections']=migrate_connections(self.active_context['connections'])
        light=saved.get('light_plc_state',{})
        self._tool_seq=int(light.get('tool_request_seq',0))
        self._last_scan=deepcopy(light.get('last_scan',{}))
        if self._last_scan and light.get('protocol')!=PROTOCOL:
            self._last_scan.update(historical=True,source_protocol=light.get('protocol','legacy'))
        self._legacy_owner=deepcopy(light.get('legacy_owner') or saved.get('plc_state',{}).get('owner'))
        self._rcs_reconcile=deepcopy(saved.get('rcs_reconcile',{}))
        self._load_grip(saved)

    def _snapshot_locked(self,include_transient=False):
        value=super()._snapshot_locked(include_transient=include_transient)
        value['workbench_active']=deepcopy(self.active_context)
        value['light_plc_state']=dict(protocol=PROTOCOL,tool_request_seq=self._tool_seq,
                                      last_scan=deepcopy(self._last_scan),legacy_owner=deepcopy(self._legacy_owner))
        value['plc']=self.plc_view()
        value['dispatch_stop']=dict(requested=self.dispatch_stopped,tasks_cleared=self._stop_cleared,
                                    time=self._stop_at,feedback=deepcopy(self._stopped_feedback))
        value['vision_dimension_tolerance']=dict(absolute_mm=self.absolute_tolerance,relative=self.relative_tolerance)
        value['rcs_reconcile']=deepcopy(self._rcs_reconcile)
        value['grip_recovery']=self.grip_view()
        return value

    def apply_vision_tolerance(self,value):
        tolerance=validate_vision_tolerance(value)
        with self.lock:
            if self.vision_operation or self._target_pending or any(
                    s.pending_pick or s.inflight_index is not None for s in self.stations.values()):
                raise ControllerError('正在识别、准备变距或机器人有在途纸箱；请待动作结束后保存应用视觉容差')
            self.vision_tolerance_store.save(dict(version=1,**tolerance))
            self.absolute_tolerance=tolerance['absolute_mm']
            self.relative_tolerance=tolerance['relative']
            self.config['dimension_tolerance']=dict(tolerance)
            for station in self.stations.values():
                station.prefetch=None
            self._log('视觉长宽容差已保存应用：绝对{:g}mm，比例{:g}%；每边取两者较大值，支持长宽互换。'.format(
                self.absolute_tolerance,self.relative_tolerance*100))
            return tolerance

    @property
    def dispatch_stopped(self):
        return self._dispatch_stop.is_set()

    def request_dispatch_stop(self):
        """Fast latch: no controller lock, network, file I/O or GUI job dependency."""
        self._stop_cleared=False
        if not self._dispatch_stop.is_set():
            self._dispatch_stop.set()
            self._dispatch_generation+=1
            self._stop_at=datetime.now().astimezone().isoformat()
            self._stop_cleared=False
        service=self.plc_service
        if service is not None and hasattr(service,'suspend_writes'):
            service.suspend_writes()
        if self.rcs is not None:self.rcs.suspend_writes()

    def attach_rcs(self,service):
        from .rcs_service import RcsLogisticsAdapter
        from .rcs_production import RcsProductionBridge
        if self.rcs is not None and self.rcs is not service:
            raise ControllerError('RCS已绑定，不能运行中替换台账')
        self.rcs=service
        service.business_hold=lambda:self.grip_blocked
        self.rcs_bridge=RcsProductionBridge(self,service)
        if service.auto is None:
            from .rcs_automation import RcsAutomation
            service.auto=RcsAutomation(self,service)
        if not isinstance(self.agv,RcsLogisticsAdapter):self.agv=RcsLogisticsAdapter(self.agv,service,self)
        if self.dispatch_stopped:service.suspend_writes()

    def check_rcs_withdrawal(self,station_id,position):
        """Caller holds lock through enqueue; checking never advances execution."""
        with self.lock:
            station=self._station(station_id)
            if self.grip_blocked:raise ControllerError('共享机器人抓取异常尚未核对，暂停送料继续／撤料')
            if position not in {'source','output'}:raise ControllerError('撤料位置无效')
            if (station.pending_pick is not None or station.inflight_index is not None or
                    self.vision_operation and self.vision_operation.get('station_id')==station_id):
                raise ControllerError('该工位仍在识别或存在在途纸箱，禁止申请撤料')
            if position=='source' and station.source_ready and not station.source_clear_pending:
                raise ControllerError('生产仍在使用该拆垛来料，先按现场流程结束／中止任务并核对')
            if position=='output' and station.output_ready and not station.output_clear_pending:
                raise ControllerError('生产仍在使用该码垛托盘，先按现场流程结束／中止任务并核对')

    def rcs_resource_needs_reconcile(self,station_id,position):
        st=self._station(station_id);value=self._rcs_reconcile.get(str(station_id),{})
        return bool(st.plan and st.plan.placements and value.get('order_id')==st.plan.task_id and
            value.get('pallet_no')==st.plan.placements[0].pallet_no and position in value.get('positions',[]))

    def clear_local_rcs_ledger(self,*,confirmed=False):
        if not confirmed:raise ControllerError('须先确认核对现场后清空本地RCS台账')
        with self.lock:
            if self.rcs is None:raise ControllerError('RCS服务尚未初始化')
            jobs=self.rcs.snapshot()['jobs'];affected={}
            for sid,st in self.stations.items():
                if not st.plan or not st.plan.placements:continue
                positions=[pos for pos in ['source','output'] if self.rcs_resource_needs_reconcile(sid,pos) or
                    self.rcs.managed(sid,pos) or any(j.get('binding') and j['binding']['order_id']==st.plan.task_id
                    and j['station']==sid and j.get('position','source')==pos and j['physical']!='RELEASED' for j in jobs)]
                if positions:affected[sid]=positions
            def invalidate():
                for sid,positions in affected.items():
                    st=self.stations[sid]
                    self._rcs_reconcile[str(sid)]=dict(order_id=st.plan.task_id,
                        pallet_no=st.plan.placements[0].pallet_no,positions=positions)
                    if 'source' in positions:
                        st.source_ready=False
                        if not st.source_clear_pending:
                            st.requested_source_spec=st.requested_source_spec or st.source_spec or (
                                st.current_placement.spec_code if st.current_placement else None)
                    if 'output' in positions:
                        st.output_ready=False
                        if not st.output_clear_pending:
                            st.requested_output_pallet=st.requested_output_pallet or st.output_pallet or st.plan.placements[0].pallet_no
                    # Preserve real in-flight cycles and their authoritative receipts.
                    if (st.inflight_index is None and st.pending_pick is None and
                            st.state not in {StationState.ALARM,StationState.RECOVERY_REQUIRED,StationState.CLEARING}):
                        st.state=StationState.WAIT_RESOURCES
                if affected:self._save_and_emit_locked()
            archive=self.rcs.clear_local_ledger(confirmed=True,before_clear=invalidate)
            self._log('RCS本地台账已清空；原订单和码放进度保留，涉及工位资源须重新登记并关联。归档：'+str(archive),'WARNING')
            return archive

    def mark_source_ready(self,station_id):
        with self.lock:
            if self.dispatch_stopped:raise ControllerError('Host调度已停止，不能恢复原来料请求')
            station=self._station(station_id)
            sku=station.requested_source_spec or station.source_spec
            if not sku:raise ControllerError('当前没有待到位的来料请求')
            if self.rcs_bridge is not None:self.rcs_bridge.confirm(station_id,'source')
            if self.rcs is not None and self.rcs.auto:self.rcs.auto.manual_arrival(station_id,'source')
            super().mark_source_ready(station_id)
            if self.rcs is not None:
                config=self.rcs.snapshot()['config']
                if config['auto_prefetch'] and self.rcs.managed(station_id) and station.plan:
                    following=next((p.spec_code for p in station.plan.placements[station.cursor:] if p.spec_code!=sku),None)
                    if following:
                        try:self.rcs_bridge.request(station_id,'source',following,prefetch=True)
                        except Exception as exc:self._log('RCS下一SKU未预备：'+str(exc),'WARNING')

    def mark_source_cleared(self,station_id):
        with self.lock:
            if self.dispatch_stopped:raise ControllerError('Host调度已停止，请核对并清空任务')
            station=self._station(station_id)
            rcs_owned=self.rcs is not None and (self.rcs.managed(station_id,'source') or self.rcs_bridge.bound(station_id,'source') is not None)
            if not station.source_clear_pending and (station.source_spec is None or rcs_owned):
                raise ControllerError('当前没有待确认的旧来料清场；请勿对已到位的新料重复确认来料已清')
            if self.rcs_bridge is not None:self.rcs_bridge.cleared(station_id,'source')
            super().mark_source_cleared(station_id)

    def mark_output_ready(self,station_id):
        with self.lock:
            if self.dispatch_stopped:raise ControllerError('生产已停止；物流调试仍可独立进行')
            if self.rcs_bridge is not None:self.rcs_bridge.confirm(station_id,'output')
            if self.rcs is not None and self.rcs.auto:self.rcs.auto.manual_arrival(station_id,'output')
            super().mark_output_ready(station_id)

    def mark_output_cleared(self,station_id):
        with self.lock:
            if self.dispatch_stopped:raise ControllerError('生产已停止，请先按原流程核对处理')
            st=self._station(station_id)
            rcs_owned=self.rcs is not None and (self.rcs.managed(station_id,'output') or self.rcs_bridge.bound(station_id,'output') is not None)
            if not st.output_clear_pending and (st.output_pallet is None or rcs_owned):
                raise ControllerError('当前没有待确认的旧成品清场；请勿对新托盘重复确认成品已清')
            if self.rcs_bridge is not None:self.rcs_bridge.cleared(station_id,'output')
            super().mark_output_cleared(station_id)

    def set_senders(self,vision_sender,robot_sender,algorithm_sender):
        def guarded(sender,*,algorithm=False):
            def send(line):
                if self.dispatch_stopped:
                    if not algorithm:
                        return False
                    try:
                        if json.loads(line).get('type')!='cancel_task': return False
                    except (ValueError,TypeError): return False
                return sender(line)
            return send
        return super().set_senders(guarded(vision_sender),guarded(robot_sender),guarded(algorithm_sender,algorithm=True))

    def settle_dispatch_stop(self):
        """Background cleanup; the latch already prevents all new production sends."""
        self.request_dispatch_stop()
        warnings=[]
        with self.lock:
            self._cancel_algorithm_timer_locked()
            self._cancel_algorithm_poll_locked()
            self._cancel_vision_timer_locked()
            self._cancel_robot_timer_locked()
            self._cancel_blocked_retry_locked()
            self.auto_new_order_pending=False
            operation=self.algorithm_operation or {}
            if operation.get('request_id'): self._abandoned_requests.add(str(operation['request_id']))
            remote_id=operation.get('service_task_id')
            if remote_id:
                already=str(remote_id) in self._abandoned_service_tasks
                self._abandoned_service_tasks.add(str(remote_id))
                if not already and self.connections['algorithm']:
                    try: self._send_algorithm_locked('cancel_task',task_id=str(remote_id))
                    except ControllerError as error: warnings.append(str(error))
            self._target_key=None
            try: self._save_and_emit_locked()
            except (StateStoreError,OSError) as error: warnings.append('停止状态保存失败（内存停止仍有效）：'+str(error))
        return warnings

    def _record_stopped_feedback_locked(self,source,line):
        self._stopped_feedback.append(dict(time=datetime.now().isoformat(timespec='milliseconds'),source=source,line=line))
        self._stopped_feedback=self._stopped_feedback[-100:]
        self._log('{}迟到反馈仅记录，Host调度已停止：{}'.format(source,line),'INFO')
        try: self._save_and_emit_locked()
        except (StateStoreError,OSError) as error: self._log('停止状态保存失败：'+str(error),'ERROR')

    def handle_robot_line(self,line):
        generation=self._dispatch_generation
        grip_epoch=self._grip_epoch
        with self.lock:
            if self.dispatch_stopped or generation!=self._dispatch_generation:
                return self._record_stopped_feedback_locked('机器人',line)
            if grip_epoch!=self._grip_epoch:
                self._log('忽略恢复前排队的机器人回调：'+line,'WARNING');return
            line=self._grip_robot_line(line)
            if line is None:return
            return super().handle_robot_line(line)

    def handle_vision_line(self,line):
        generation=self._dispatch_generation
        grip_epoch=self._grip_epoch
        with self.lock:
            if self.dispatch_stopped or generation!=self._dispatch_generation:
                return self._record_stopped_feedback_locked('视觉',line)
            if grip_epoch!=self._grip_epoch:
                self._log('忽略恢复前排队的视觉回调：'+line,'WARNING');return
            line=self._grip_vision_line(line)
            if line is None:return
            return super().handle_vision_line(line)

    def _handle_placed_locked(self,fields):
        if len(fields)==2:
            station=self._station(int(fields[1]))
            if station.plan and station.inflight_index is not None:
                placement=station.plan.placements[station.inflight_index]
                self._rcs_arm_clear[station.station_id]=dict(order_id=station.plan.task_id,pallet_no=placement.pallet_no,
                    sku=placement.spec_code,generation=self._dispatch_generation)
        return super()._handle_placed_locked(fields)

    def rcs_auto_return_allowed(self,job):
        if self.grip_blocked:return False
        binding=job.get('binding');st=self._station(job['station']);permit=self._rcs_arm_clear.get(job['station'],{})
        pos=job.get('position','source');pending=st.source_clear_pending if pos=='source' else st.output_clear_pending
        return bool(binding and st.plan and binding['order_id']==st.plan.task_id and pending and
            permit.get('order_id')==binding['order_id'] and permit.get('pallet_no')==binding['pallet_no'] and
            (pos=='output' or permit.get('sku')==binding['sku']) and permit.get('generation')==self._dispatch_generation and
            not self.dispatch_stopped and st.pending_pick is None and st.inflight_index is None and
            not (self.vision_operation and self.vision_operation.get('station_id')==job['station']) and not self._target_pending)

    def _pump_locked(self):
        if not self.dispatch_stopped: return super()._pump_locked()

    def set_connection(self,name,connected,detail=''):
        if self.dispatch_stopped:
            # AsyncMasterController would query/resubmit a retained planning operation.
            return MasterController.set_connection(self,name,connected,detail)
        return super().set_connection(name,connected,detail)

    def _sync_resources_locked(self,station):
        if not self.dispatch_stopped: return super()._sync_resources_locked(station)

    def _assign_queued_pallets_locked(self):
        if not self.dispatch_stopped: return super()._assign_queued_pallets_locked()

    def _post_commit_locked(self,station):
        if not self.dispatch_stopped: return super()._post_commit_locked(station)

    def _commit_locked(self,station,index):
        if not self.dispatch_stopped: return super()._commit_locked(station,index)

    def _begin_clear_station_locked(self,station):
        if not self.dispatch_stopped: return super()._begin_clear_station_locked(station)

    def _release_source_for_replenish_locked(self,station):
        if not self.dispatch_stopped: return super()._release_source_for_replenish_locked(station)

    def configuration_idle(self):
        with self.lock:
            return not (self.dispatch_stopped and not self._stop_cleared or self._legacy_owner or self._target_pending or self.algorithm_operation or self._pending_pallet_plans or
                        any(s.plan or s.state!=StationState.IDLE for s in self.stations.values()))

    def set_recipe_request(self,prepared,catalog,tool):
        with self.lock:
            if not self.configuration_idle(): raise ControllerError('当前任务尚未结束，不能应用新配方')
            self.prepared_request=deepcopy(prepared)
            self.catalog,self.tool=catalog,tool
            self._target_key=None

    def _start_new_order_locked(self,manual):
        if not manual:
            self.auto_new_order_pending=False
            return None
        if not self.prepared_request:
            raise ControllerError('请先准备当前订单')
        if self.dispatch_stopped:
            if not self._stop_cleared or not self.configuration_idle():
                raise ControllerError('Host调度已停止，请先核对现场并清空任务，再开始新订单')
            self._dispatch_stop.clear()
            self._stop_cleared=False
            try: self._save_and_emit_locked()
            except Exception:
                self._dispatch_stop.set()
                self._stop_cleared=True
                raise
            if self.plc_service is not None:
                self.plc_service.resume_writes()
            if self.rcs is not None:self.rcs.resume_writes()
        task=super()._start_new_order_locked(manual)
        if task:
            self._job(task).order_path=self.algorithm_operation['order_path']
            self._job(task).order_mtime_ns=Path(self.algorithm_operation['order_path']).stat().st_mtime_ns
        return task

    def _send_submit_locked(self,operation):
        if 'plan' not in operation:
            operation.update(deepcopy(self.prepared_request))
        return self.algorithm_sender(json.dumps(dict(protocol_version=3,type='submit_plan',
            request_id=operation['request_id'],plan=operation['plan']),ensure_ascii=False,separators=(',',':')))

    def _accept_result_locked(self,task):
        operation=self.algorithm_operation
        if operation and operation.get('plan'):
            payload=json.loads(Path(task['result_path']).read_text(encoding='utf8'))
            verify_effective_result(payload,operation['plan'])
        return super()._accept_result_locked(task)

    def _handle_service_message_locked(self,message):
        task=message.get('task') or {}
        if isinstance(task,dict):
            remote_id=str(task.get('task_id') or '')
            request_id=str(task.get('request_id') or '')
            if (self.dispatch_stopped or remote_id and remote_id in self._abandoned_service_tasks or
                    request_id and request_id in self._abandoned_requests):
                newly_known=remote_id and remote_id not in self._abandoned_service_tasks
                if remote_id:
                    self._abandoned_service_tasks.add(remote_id)
                # A submit acknowledgment may arrive after abandonment, before its ID was known.
                if newly_known and task.get('state') in {'queued','running'} and self.connections['algorithm']:
                    try:
                        self._send_algorithm_locked('cancel_task',task_id=remote_id)
                    except ControllerError as error:
                        self._log('中止任务的迟到回执取消失败：'+str(error),'WARNING')
                self._log('已忽略中止任务的迟到算法回执：'+(remote_id or request_id),'INFO')
                return
        if self.dispatch_stopped: return
        return super()._handle_service_message_locked(message)

    def plc_view(self):
        with self.lock:
            return dict(enabled=True,mode='light',**deepcopy(self._plc_status),
                        targets=deepcopy(self._target_applied),last_scan=deepcopy(self._last_scan),
                        target_pending=bool(self._target_pending),legacy_recovery=bool(self._legacy_owner),
                        dispatch_stopped=self.dispatch_stopped,tasks_cleared=self._stop_cleared,
                        business_writes_paused=self.dispatch_stopped)

    def handle_plc_status(self,status):
        with self.lock:
            changed=False
            self._plc_status=deepcopy(status)
            values=status.get('values',{})
            self._tool_seq=max(self._tool_seq,int(values.get('tool_request_seq',0)))
            if not status.get('connected'):
                self._target_key=None
                self._scan_baseline=None
                if self._target_pending and not self.dispatch_stopped:
                    station=self.stations[self._target_pending['station']]
                    self._target_pending=None
                    self._set_alarm_locked(station,dict(code='TOOL_WRITE_FAILED',message='PLC断线，目标写入不确定；重新连接后报警重试'))
            seq=values.get('scan_seq')
            if status.get('connected') and seq is not None and not seq%2:
                initial=self._scan_baseline is None
                if initial or seq!=self._scan_baseline:
                    self._scan_baseline=seq
                    if seq:
                        event=dict(time=datetime.now().isoformat(timespec='milliseconds'),seq=seq,
                                   state=values.get('scan_state'),barcode=values.get('barcode',''),
                                   cached_on_connect=initial,association='unassigned',protocol=PROTOCOL)
                        self._last_scan=event
                        changed=True
                        try:
                            self._scan_store.parent.mkdir(parents=True,exist_ok=True)
                            with self._scan_store.open('a',encoding='utf8') as stream:
                                stream.write(json.dumps(event,ensure_ascii=False)+'\n')
                        except OSError as exc:
                            self._log('扫码日志写入失败：'+str(exc),'ERROR')
                        self._log('扫码{} #{} 状态{}：{}（仅记录，不校验／放行）'.format('缓存' if initial else '结果',seq,event['state'],event['barcode']))
            scan_error=status.get('scan_error','')
            monitor=status.get('monitor_values',{})
            warning=(monitor.get('scan_seq'),scan_error)
            if scan_error.startswith('扫码数据无效') and warning!=self._last_scan_warning:
                self._last_scan_warning=warning
                self._log('扫码格式异常，仅记录提示，不作为完整条码：'+scan_error,'WARNING')
            elif not scan_error:
                self._last_scan_warning=None
            key=(status.get('connected'),status.get('read_only'),status.get('error',''))
            if key!=self._last_plc_diagnostic:
                changed=True
                self._last_plc_diagnostic=key
                self._log('PLC {}{}'.format('只读已连接' if status.get('connected') and status.get('read_only') else
                    '读写已连接（不等待机械回执）' if status.get('connected') else '未连接',
                    '：'+status['error'] if status.get('error') else ''),'INFO' if status.get('connected') else 'WARNING')
            # Polls update the display, but never resume a recovered/uncertain task.
            if changed:
                self._save_and_emit_locked()

    def replace_plc(self,config):
        old=self.plc_config
        same=old is not None and old.fingerprint==config.fingerprint
        enabling=old is not None and not old.write_enabled and config.write_enabled and replace(old,write_enabled=True,fingerprint=config.fingerprint)==config
        if not self.configuration_idle() and old is not None and not same and not enabling:
            raise ControllerError('任务尚未结束，禁止更换PLC点表或连接参数')
        self.disconnect_plc()
        with self.lock:
            self.plc_config=config
            self.plc_service=LightService(config,self._status_callback())

    def _status_callback(self):
        epoch=self._connection_epoch
        def callback(status):
            with self.lock:
                if epoch==self._connection_epoch and not self._closing:
                    self.handle_plc_status(status)
        return callback

    def start_plc(self):
        if self._plc_manual_enabled and self.plc_service:
            if self.dispatch_stopped: self.plc_service.suspend_writes()
            self.plc_service.start()

    def disconnect_plc(self):
        with self.lock:
            self._connection_epoch+=1
            old=self.plc_service
            self.plc_service=None
            try: self.handle_plc_status(dict(connected=False,ready=False,read_only=True,values={},error='用户断开PLC'))
            except (StateStoreError,OSError) as error:
                if not self.dispatch_stopped: raise
                self._log('PLC已停止，状态保存失败：'+str(error),'ERROR')
        if old: old.stop()

    def _robot_action_in_progress_locked(self):
        return bool(self._target_pending) or super()._robot_action_in_progress_locked()

    def _schedule_robot_locked(self):
        if self.dispatch_stopped or self._target_pending or self._legacy_owner: return
        super()._schedule_robot_locked()

    def _target_for_locked(self,station,target_index):
        if self._legacy_owner:
            raise ValueError('存在旧PLC未结束周期，请先核对现场并确认夹具已清')
        if not self.plc_service or not self._plc_status.get('ready'):
            raise ValueError('PLC未读写连接；连接并允许业务写入后报警重试')
        if time.monotonic()-self._plc_status.get('read_at',0)>self.plc_config.stale_seconds:
            raise ValueError('PLC最近通信已过期，请重新连接')
        placement=station.plan.placements[target_index]
        if self.tool is None: raise ValueError('夹具尺寸模型尚未配置')
        targets=self.tool.targets(station.plan.specs[placement.spec_code],station.plan.execution_metadata.get('gripper'))
        self.tool.verify(dict(actual_length=targets['target_length'],actual_width=targets['target_width']),targets,station.plan.execution_metadata)
        key=(placement.spec_code,targets['target_length'],targets['target_width'],self.tool.fingerprint)
        return placement,targets,key

    def _rcs_resources_valid(self,station):
        try:
            if self.rcs_bridge is not None:self.rcs_bridge.check_execution(station.station_id)
        except ControllerError as exc:
            self._set_alarm_locked(station,dict(code='RCS_RESOURCE_NOT_READY',message=str(exc)))
            return False
        error=self.rcs.auto.resource_error(station) if self.rcs is not None and self.rcs.auto else ''
        if error:
            if station.station_id not in self._rcs_waiting:self._log(error,'WARNING')
            self._rcs_waiting.add(station.station_id)
            if station.inflight_index is None and station.pending_pick is None:station.state=StationState.WAIT_RESOURCES
            return False
        self._rcs_waiting.discard(station.station_id)
        return True

    def _send_photo_locked(self,station,target_index,prefetch):
        if self.dispatch_stopped or self.grip_blocked: return
        if not self._rcs_resources_valid(station):return
        if self.vision_operation is not None or self._target_pending or station.plan is None:
            return
        if not 0<=target_index<len(station.plan.placements): return
        if prefetch and station.inflight_index is None:
            # A delayed prefetch retry may become the current box after PLACED.
            if target_index!=station.cursor: return
            prefetch=False
        try:
            placement,targets,key=self._target_for_locked(station,target_index)
            # Prefetch must never resize the shared tool while a carton is held.
            if prefetch:
                if self._target_key==key:
                    return super()._send_photo_locked(station,target_index,True)
                self._log('工位{}变距状态已失效，跳过预拍；当前箱码放完成后重新准备尺寸并拍照。'.format(station.station_id),'WARNING')
                return
            if any(s.pending_pick is not None or s.inflight_index is not None for s in self.stations.values()):
                raise ValueError('机器人仍有未结束抓取／码放，不能开始新的拆垛拍照或变距')
            if self._target_key==key:
                return super()._send_photo_locked(station,target_index,False)
            self._tool_seq=(self._tool_seq+1)&0xffffffff or 1
            pending=dict(station=station.station_id,cursor=station.cursor,task=station.plan.task_id,
                         target_index=target_index,placement=placement.placement_id,
                         epoch=self._connection_epoch,key=key,seq=self._tool_seq)
            self._target_pending=pending
            station.state=StationState.WAIT_GRIPPER
            # Persist before writing; only the transport acknowledgment permits the photo.
            self._save_and_emit_locked()
            def done(ok,error):
                with self.lock:
                    if self.dispatch_stopped or self._target_pending is not pending or self._closing or pending['epoch']!=self._connection_epoch: return
                    self._target_pending=None
                    current=self.stations[pending['station']]
                    valid=(current.plan and current.plan.task_id==pending['task'] and current.cursor==pending['cursor']
                           and current.plan.placements[target_index].placement_id==pending['placement']
                           and current.resources_ready() and current.state==StationState.WAIT_GRIPPER)
                    if not valid: return
                    if not ok:
                        self._target_key=None
                        self._set_alarm_locked(current,dict(code='TOOL_WRITE_FAILED',message='变距目标写入失败／不确定：'+error))
                    else:
                        self._target_key=key
                        self._target_applied=dict(targets,sku=placement.spec_code,request_seq=pending['seq'])
                        self._log('变距目标已写入 #{} SKU {}：{:g} × {:g} mm；未确认机械到位，即将触发拆垛拍照'.format(pending['seq'],placement.spec_code,targets['target_length'],targets['target_width']))
                        if current.resources_ready() and self._rcs_resources_valid(current):
                            super(LightWorkbenchController,self)._send_photo_locked(current,target_index,False)
                    self._save_and_emit_locked()
            self.plc_service.submit(self._tool_seq,targets,done)
        except (ValueError,OSError,RuntimeError,Full) as exc:
            if prefetch:
                self._log('工位{}跳过预拍：{}；码放完成后重新准备尺寸并拍照。'.format(station.station_id,exc),'WARNING')
                return
            self._target_pending=None
            self._set_alarm_locked(station,dict(code='TOOL_WRITE_FAILED',message=str(exc)))

    def _send_box_task_locked(self,station,detection):
        if self.dispatch_stopped or self.grip_blocked: return
        if not self._rcs_resources_valid(station):return
        if self._target_pending: return
        if not station.resources_ready():
            station.prefetch=None
            self._sync_resources_locked(station)
            self._log('工位{}识别后资源状态已改变，等待资源到位后重新拍照。'.format(station.station_id),'WARNING')
            return
        try:
            _,_,key=self._target_for_locked(station,detection.target_index)
            if self._target_key!=key:
                # A reconnect invalidates the image captured under the old tool state.
                station.prefetch=None
                self._log('工位{}拍照后的变距状态已失效，废弃旧识别，重新准备尺寸并拍照。'.format(station.station_id),'WARNING')
                return self._send_photo_locked(station,detection.target_index,False)
            self._rcs_arm_clear.pop(station.station_id,None)
            return super()._send_box_task_locked(station,detection)
        except (ValueError,OSError,RuntimeError) as exc:
            self._set_alarm_locked(station,dict(code='TOOL_WRITE_FAILED',message=str(exc)))

    def recover_as_placed(self,station_id):
        if self.dispatch_stopped: raise ControllerError('Host调度已停止；请核对现场并清空，不允许恢复旧任务')
        if self._legacy_owner: raise ControllerError('旧PLC周期未核对，禁止直接计为已码放；请核对并确认夹具已清')
        if self.grip_blocked:return self.request_grip_retry(station_id,confirmed=True,resolution='placed')
        return super().recover_as_placed(station_id)

    def recover_as_cleared(self,station_id):
        with self.lock:
            if self.dispatch_stopped: raise ControllerError('Host调度已停止；请核对现场并清空，不允许恢复旧任务')
            if self.grip_blocked:raise ControllerError('请人工核对旧流程已结束后，使用“重新识别当前箱”')
            if self._legacy_owner:
                if int(self._legacy_owner['station'])!=station_id: raise ControllerError('请核对旧周期所属工位')
                station=self._station(station_id)
                self._require_strict_recovery_locked(station_id)
                if station.state!=StationState.RECOVERY_REQUIRED or station.plan is None or not verify_plan_files(station.plan):
                    raise ControllerError('旧周期恢复计划不可用；保留记录，请先人工核对')
                self.legacy_migration_audit['light_plc_cleared_owner']=deepcopy(self._legacy_owner)
                self._legacy_owner=None
                self._target_key=None
            return super().recover_as_cleared(station_id)

    def resume_after_restart(self,station_id):
        with self.lock:
            if self.grip_blocked:raise ControllerError('抓取异常未解除，请核对后使用“重新识别当前箱”')
            if self.dispatch_stopped: raise ControllerError('Host调度已停止；请核对现场并清空，不允许恢复旧任务')
            if self._legacy_owner: raise ControllerError('旧PLC周期需先核对夹具已清')
            self._require_strict_recovery_locked(station_id)
            return super().resume_after_restart(station_id)

    def clear_all_state(self):
        self.request_dispatch_stop()
        with self.lock:
            if self._legacy_owner or self._target_pending or any(s.pending_pick or s.inflight_index is not None for s in self.stations.values()):
                raise ControllerError('仍有在途动作或旧周期，禁止直接清空；若要放弃任务，请先停止并核对现场，断开机器人、视觉和PLC后，在界面点击“清空状态”确认中止。')
            self._target_key=None
            return super().clear_all_state()

    def abandon_all_tasks(self,*,confirmed=False):
        """Archive and discard local execution intent without resuming the old plan."""
        self.request_dispatch_stop()
        with self.lock:
            if not confirmed:
                raise ControllerError('须明确确认现场动作已停止、纸箱和夹具已核对，才能中止并清空任务')
            stamp=datetime.now().astimezone()
            archive=self.store.path.parent/'abandoned_tasks'/(
                stamp.strftime('%Y%m%d_%H%M%S_%f')+'_'+uuid4().hex[:8]+'.json')
            # Save before touching pending/inflight records, including invalid or missing plans.
            JsonStateStore(archive).save(dict(
                action='operator_abandon_all_tasks',time=stamp.isoformat(),
                confirmed_equipment_stopped_and_checked=True,
                strict_restore_errors=deepcopy(self._strict_restore_errors),
                snapshot=self._snapshot_locked(include_transient=True)))
            operation=self.algorithm_operation or {}
            if operation.get('request_id'):
                self._abandoned_requests.add(str(operation['request_id']))
            if operation.get('service_task_id'):
                self._abandoned_service_tasks.add(str(operation['service_task_id']))
            self._legacy_owner=None
            self._target_pending=None
            self._target_key=None
            self._target_applied={}
            self.prepared_request=None
            self.active_context={}
            self._rcs_reconcile={}
            self._rcs_arm_clear={}
            self._rcs_waiting=set()
            self._discard_grip()
            # Keep the PLC request counter and scan history; never reset PLC memory here.
            super().clear_all_state()
            self._stop_cleared=True
            try: self._save_and_emit_locked()
            except Exception:
                self._stop_cleared=False
                raise
            self._log('已中止并清空全部订单及两个工位；Host保持停止，等待手动开始新订单。原任务留档：'+str(archive),'WARNING')
            return archive

    def shutdown(self):
        self._closing=True
        self._cancel_grip_timer()
        if self.rcs is not None:self.rcs.close()
        self.disconnect_plc()
        super().shutdown()

