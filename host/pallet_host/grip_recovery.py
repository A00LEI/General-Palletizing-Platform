"""Host-only manual regrip. Equipment keeps its original untagged protocol.

Fresh TCP sessions discard buffered old-link data. This is not message identity:
operators must stop old equipment jobs; replay on a new link cannot be inferred.
"""
from copy import deepcopy
from uuid import uuid4

from .controller import ControllerError
from .excel_io import verify_plan_files
from .models import StationState
from .protocol import command_matches


class GripRecoveryMixin:
    def _init_grip(self):
        self._grip_guard=False;self._grip_hold={};self._grip_attempt={}
        self._grip_epoch=0;self._grip_link_reset=None;self._grip_timer=None

    @property
    def grip_blocked(self):return bool(self._grip_hold)

    def set_grip_link_reset(self,callback):
        self._grip_link_reset=callback

    def _load_grip(self,saved):
        value=saved.get('grip_recovery') or {}
        self._grip_guard=False;self._grip_hold=deepcopy(value.get('hold') or {})
        intent=value.get('attempt') or next(iter((value.get('tasks') or {}).values()),None)
        if not self._grip_hold and intent:
            station=self.stations.get(intent.get('station'))
            if station and station.plan and station.plan.task_id==intent.get('order_id') and station.cursor==intent.get('index'):
                self._grip_hold=dict(station=station.station_id,order_id=station.plan.task_id,index=station.cursor)
        self._grip_attempt={};self._grip_epoch+=1
        if self._grip_hold:
            self._grip_hold={k:self._grip_hold[k] for k in ['station','order_id','index']}
            self._grip_hold.update(phase='REVIEW',reason='Host已重启或由r1迁移；请人工核对后重新识别，无需编号回显')
        # Old r1 guarded/tasks/nonce fields never force an equipment protocol upgrade.

    def grip_view(self):
        return dict(version=2,mode='host_only',guarded=False,hold=deepcopy(self._grip_hold),
            attempt=deepcopy(self._grip_attempt),transport_epoch=self._grip_epoch)

    def _cancel_grip_timer(self):
        if self._grip_timer:self._grip_timer.cancel()
        self._grip_timer=None

    def _discard_grip(self):
        self._cancel_grip_timer();self._grip_epoch+=1;self._grip_hold={};self._grip_attempt={}

    def _hold_grip_locked(self,station,reason):
        if self.grip_blocked:
            self._log('抓取异常恢复尚未完成：'+reason,'WARNING');return
        self._cancel_robot_timer_locked();self._cancel_vision_timer_locked()
        self._grip_epoch+=1;self._grip_attempt={}
        self.vision_operation=None;self._target_pending=None;self._target_key=None
        self._rcs_arm_clear.clear()
        for other in self.stations.values():other.prefetch=None
        self._grip_hold=dict(station=station.station_id,order_id=station.plan.task_id if station.plan else '',
            index=station.cursor,phase='REVIEW',reason=reason)
        station.state=StationState.RECOVERY_REQUIRED;station.ready_since=None
        station.alarm=dict(code='GRIP_RECOVERY_REQUIRED',message=reason+'；请核对后重新识别当前箱')
        self.active_station_id=station.station_id
        self._save_and_emit_locked()
        self._log('共享机器人暂停新任务／RCS自动衔接；'+reason,'ERROR')

    def request_grip_retry(self,station_id,*,confirmed=False,resolution='retry'):
        if not confirmed:raise ControllerError('须人工确认旧机器人和视觉作业均已终止、不会重发旧反馈，夹具及纸箱去向已核对')
        with self.lock:
            if self.dispatch_stopped:raise ControllerError('Host调度已停止，不能重抓旧任务')
            station=self._station(station_id)
            if resolution not in {'retry','placed'}:raise ControllerError('恢复方式无效')
            if station.plan is None or station.current_placement is None:raise ControllerError('该工位没有可重新识别的当前箱')
            if resolution=='placed' and station.pending_pick is None and station.inflight_index is None:
                raise ControllerError('当前没有可人工提交的机器人纸箱，不能确认已码放')
            self._require_strict_recovery_locked(station_id)
            if not verify_plan_files(station.plan):raise ControllerError('订单／结果文件已改变，不能重抓')
            if self._legacy_owner:raise ControllerError('先按原流程核对旧PLC周期')
            if self.grip_blocked and self._grip_hold['station']!=station_id:raise ControllerError('请先处理另一工位的共享机器人异常')
            if any(s.station_id!=station_id and (s.pending_pick or s.inflight_index is not None) for s in self.stations.values()):
                raise ControllerError('另一工位仍有机器人在途动作，不能重新识别本工位')
            if station.state not in {StationState.WAIT_PICKED,StationState.WAIT_PLACED,StationState.ALARM,StationState.RECOVERY_REQUIRED}:
                raise ControllerError('当前没有抓取异常或待确认的机器人任务')
            if self.grip_blocked and self._grip_hold.get('phase')=='RESET_LINKS':raise ControllerError('正在刷新本次通讯，请勿重复申请')
            if self._grip_link_reset is None:raise ControllerError('尚未配置机器人／视觉通讯刷新；请在正式Host工作台连接后使用')
            if not self.grip_blocked:self._hold_grip_locked(station,'人工申请恢复当前箱')
            if self._grip_hold['order_id']!=station.plan.task_id or self._grip_hold['index']!=station.cursor:
                raise ControllerError('异常记录与当前订单／箱号不一致，禁止恢复')
            local_id=uuid4().hex;generation=self._dispatch_generation
            self._grip_hold.update(phase='RESET_LINKS',local_id=local_id,resolution=resolution,
                reason='Host刷新机器人和视觉TCP连接，丢弃旧连接缓冲；不发送设备握手')
            try:self._save_and_emit_locked()
            except Exception:
                self._grip_hold.update(phase='REVIEW',local_id='',reason='恢复意图保存失败，未刷新通讯；修复后重新确认')
                raise
        def cancelled():
            return (self.dispatch_stopped or self._closing or self._dispatch_generation!=generation or
                    self._grip_hold.get('local_id')!=local_id)
        try:
            if not self._grip_link_reset(cancelled):raise ControllerError('通讯刷新未完成')
        except Exception as exc:
            with self.lock:
                if self._grip_hold.get('local_id')==local_id:
                    self._grip_hold.update(phase='REVIEW',local_id='',reason='通讯刷新失败，保持原箱号：'+str(exc))
                    self._save_and_emit_locked()
            raise ControllerError('未重新拍照：'+str(exc)) from exc
        with self.lock:
            if cancelled():return False
            if (not station.plan or station.plan.task_id!=self._grip_hold['order_id'] or station.cursor!=self._grip_hold['index']
                    or not verify_plan_files(station.plan)):
                self._grip_hold.update(phase='REVIEW',local_id='',reason='通讯刷新后订单或箱号已改变，停止恢复')
                self._save_and_emit_locked();raise ControllerError('订单或当前箱号已改变，未重新拍照')
            self._grip_epoch+=1
            self._grip_attempt=dict(station=station_id,order_id=station.plan.task_id,index=station.cursor,phase='PHOTO')
            self._grip_hold={}
            self._log('人工核对完成，旧连接及识别缓存已清；沿用d,工位号／9字段结果／24字段机器人任务')
            if resolution=='placed':
                self._grip_attempt={};super().recover_as_placed(station_id);return True
            station.pending_pick=None;station.inflight_index=None;station.prefetch=None
            station.pending_alarm=None;station.pending_source_empty=False;station.alarm=None;station.vision_failures=0
            self.active_station_id=station_id
            self._save_and_emit_locked()
            self._sync_resources_locked(station);self._pump_locked();self._save_and_emit_locked()
            return True

    def _grip_robot_line(self,line):
        fields=[v.strip() for v in line.split(',')]
        if fields[0] in {'RETRY_READY','RETRY_PREPARE','TASK_CONTEXT'}:
            self._log('忽略旧r1扩展报文：'+line,'WARNING');return None
        events={self.protocol_commands[k]:k for k in ['robot_picked','robot_placed','robot_pick_failed','robot_place_failed']}
        event=next((v for k,v in events.items() if command_matches(fields[0],k)),None)
        if not event:return line
        if self.grip_blocked:
            self._log('异常恢复期间机器人反馈仅记录：'+line,'WARNING');return None
        if event in {'robot_picked','robot_placed'}:
            if len(fields)!=2:
                self._log('忽略非原两字段机器人回执：'+line,'WARNING');return None
            try:station=self._station(int(fields[1]))
            except (ValueError,ControllerError):return line
            if event=='robot_picked' and (station.state!=StationState.WAIT_PICKED or station.pending_pick is None):return None
            if event=='robot_placed' and (station.state!=StationState.WAIT_PLACED or station.inflight_index is None):return None
            if event=='robot_placed' and self._grip_attempt.get('station')==station.station_id:self._grip_attempt={}
        return line

    def _grip_vision_line(self,line):
        if self.grip_blocked:
            self._log('异常恢复期间旧视觉反馈仅记录：'+line,'WARNING');return None
        fields=line.split(',')
        if len(fields)==10:
            self._log('忽略旧r1带编号视觉反馈；当前只使用原9字段','WARNING');return None
        return line

    def _handle_pick_failed_locked(self,fields):
        if len(fields)<2:raise ControllerError('PICK_FAILED字段不足')
        station=self._station(int(fields[1]))
        if not station.plan or station.pending_pick is None and station.inflight_index is None:
            self._log('忽略没有当前抓取任务的失败通知：'+','.join(fields),'WARNING');return
        self._hold_grip_locked(station,','.join(fields[2:]) or '机器人抓取失败')

    def _on_robot_timeout(self,token,station_id,placement_id,action):
        with self.lock:
            if token!=self._robot_timer_token:return
            self._hold_grip_locked(self._station(station_id),'机器人{}超时，动作结果不确定'.format(action))

    def _handle_robot_disconnect_locked(self):
        if self.grip_blocked:
            if self._grip_hold.get('phase')!='RESET_LINKS':
                self._grip_hold.update(phase='REVIEW',reason='机器人断线，请在处理旧流程后重新识别')
                self._save_and_emit_locked()
            return
        station=next((s for s in self.stations.values() if s.pending_pick or s.inflight_index is not None),None)
        if station:self._hold_grip_locked(station,'机器人断线，当前箱结果不确定')
        else:super()._handle_robot_disconnect_locked()

    def _pump_locked(self):
        if not self.grip_blocked:return super()._pump_locked()

    def retry_alarm(self,station_id):
        if self.grip_blocked:raise ControllerError('抓取异常请人工核对后使用“重新识别当前箱”')
        return super().retry_alarm(station_id)

    def _robot_action_in_progress_locked(self):return self.grip_blocked or super()._robot_action_in_progress_locked()

    def _should_prefetch_locked(self,station):
        if self._grip_attempt.get('station')==station.station_id:return False
        return super()._should_prefetch_locked(station)

    def _send_photo_locked(self,station,target_index,prefetch):
        if not self.grip_blocked:return super()._send_photo_locked(station,target_index,prefetch)

    def _send_box_task_locked(self,station,detection):
        if self.grip_blocked:return
        if self._grip_attempt.get('station')==station.station_id:
            self._grip_attempt['phase']='WAIT_PICKED';self._save_and_emit_locked()
        super()._send_box_task_locked(station,detection)
        if self._grip_attempt.get('station')==station.station_id and station.pending_pick is None:
            self._hold_grip_locked(station,'重抓任务未成功发送或结果不确定，请核对后重试')
