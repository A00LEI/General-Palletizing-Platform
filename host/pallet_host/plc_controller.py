"""PLC-required execution controller. Legacy controller remains independently usable."""
import time
import logging
import importlib.util

from .async_controller import AsyncMasterController
from .controller import ControllerError
from .excel_io import verify_plan_files
from .models import DetectionResult, StationState
from .plc.protocol import CommandKind
from .plc.service import PlcService
from .plc_interlock import PlcInterlock


class PlcMasterController(AsyncMasterController):
    def __init__(self, *args, plc_config=None, catalog=None, tool=None, configuration_error='', **kwargs):
        self.plc_config, self.catalog, self.tool = plc_config, catalog, tool
        self.plc_configuration_error = configuration_error
        self.interlock = PlcInterlock()
        self.plc_service = None
        self._plc_status = dict(ready=False, connected=False, fresh=False, values={}, read_at=0.0,
                                error=configuration_error or 'PLC尚未连接')
        self._restored_plc = {}
        self._scan_history = {}
        self._admission_errors = {}
        self._plc_closing = False
        super().__init__(*args, **kwargs)
        self.interlock.restore_uncertain(self._restored_plc)
        if self.interlock.owner:
            cycle = self.interlock.owner
            fingerprints = dict(configuration_fingerprint=plc_config.fingerprint if plc_config else '',
                                catalog_fingerprint=catalog.fingerprint if catalog else '',
                                tool_fingerprint=tool.fingerprint if tool else '')
            if any(self._restored_plc.get(k) != v for k,v in fingerprints.items()):
                cycle.approved = False
                cycle.error += '；配置/物料/工具版本已变化，原校验不能复用'
            self.stations[cycle.station].state = StationState.RECOVERY_REQUIRED
            self.stations[cycle.station].alarm = dict(code='PLC_RESTART_RECOVERY', message=cycle.error)
            self.active_station_id = cycle.station
        self.connections['plc'] = False
        if plc_config is not None:
            self.plc_service = PlcService(plc_config, self.interlock.session, self.handle_plc_status)

    def start_plc(self):
        if self.plc_service:
            if importlib.util.find_spec('pymodbus') is None:
                self.plc_configuration_error = '缺少pymodbus运行依赖，请使用PLC专用环境或离线安装清单'
                self._plc_status['error'] = self.plc_configuration_error
                return
            self.plc_service.start()

    def reconnect_plc(self):
        if not self.plc_service:
            raise ControllerError(self.plc_configuration_error or 'PLC配置不完整')
        self.plc_service.reconnect()

    def _ready_plc(self):
        status = self._plc_status
        return bool(self.plc_config and self.plc_config.write_enabled and not self.plc_configuration_error
                    and status.get('ready') and status.get('fresh')
                    and time.monotonic()-status.get('read_at',0) < self.plc_config.stale_seconds)

    def plc_view(self):
        cycle = self.interlock.owner
        values = self._plc_status.get('values', {})
        return dict(enabled=True, mode=self.plc_config.mode if self.plc_config else 'configuration_error',
                    connected=self._plc_status.get('connected', False), ready=self._ready_plc(),
                    read_only=not bool(self.plc_config and self.plc_config.write_enabled),
                    error=self.plc_configuration_error or self._plc_status.get('error',''),
                    session=self.interlock.session, owner=cycle.snapshot() if cycle else None,
                    actual=[values.get('actual_length'),values.get('actual_width')],
                    expected_sku=cycle.sku if cycle else '', phase=cycle.phase if cycle else 'idle',
                    scans=dict(self._scan_history), values=dict(values),
                    configuration_fingerprint=self.plc_config.fingerprint if self.plc_config else '')

    def _persist_plc(self):
        # Persist before every command with possible physical consequences.
        self._save_and_emit_locked()

    def _issue(self, kind, *, phase, **kwargs):
        if not self._ready_plc():
            raise ControllerError('PLC未就绪，禁止提交新动作')
        cycle = self.interlock.owner
        command = self.interlock.command(kind, **kwargs)
        cycle.phase = phase
        cycle.pending_command = command.command_id
        cycle.pending_kind = int(kind)
        cycle.deadline = time.monotonic()+self.plc_config.command_seconds
        self._persist_plc()
        self.plc_service.submit(command)

    def _fault_cycle(self, message, *, rejected=False):
        cycle = self.interlock.owner
        if cycle is None:
            return
        if cycle.phase not in {'recovery','scan_rejected'}:
            cycle.previous_phase = cycle.phase
        cycle.phase = 'scan_rejected' if rejected else 'recovery'
        cycle.error = message
        cycle.deadline = 0
        station = self.stations[cycle.station]
        station.state = StationState.ALARM if rejected else StationState.RECOVERY_REQUIRED
        station.alarm = dict(code='BARCODE_REJECTED' if rejected else 'PLC_RECOVERY_REQUIRED', message=message)
        station.prefetch = None
        self.active_station_id = station.station_id  # A fault is NOT release of the physical tool.
        self._cancel_robot_timer_locked()
        self._log(message, 'ERROR')
        self._persist_plc()

    def handle_plc_status(self, status):
        with self.lock:
            if self._plc_closing:
                return
            previous_boot = self.interlock.last_boot
            self._plc_status = dict(status)
            self.connections['plc'] = bool(status.get('connected'))
            values = status.get('values', {})
            if values:
                self.interlock.last_boot = values['plc_boot']
            cycle = self.interlock.owner
            try:
                if cycle and cycle.phase != 'recovery':
                    if not self._ready_plc():
                        raise ControllerError(status.get('error') or 'PLC数据/会话不可用')
                    if previous_boot is not None and previous_boot != values.get('plc_boot'):
                        raise ControllerError('PLC重启，旧周期不可自动续作')
                    if cycle.deadline and time.monotonic() > cycle.deadline:
                        raise ControllerError('PLC阶段超时：' + cycle.phase)
                    self._advance_plc(values)
                self._pump_locked()
            except Exception as error:
                self._fault_cycle(str(error))
            for listener in list(self.listeners):
                try:
                    listener('plc', self.plc_view())
                except Exception:
                    logging.getLogger(__name__).exception('PLC状态监听器异常')

    def _done(self, values):
        cycle = self.interlock.owner
        if values['done_command'] != cycle.pending_command:
            return False
        if values['command_error']:
            raise ControllerError('PLC拒绝命令，故障码{}'.format(values['command_error']))
        return True

    def _check_owner(self):
        cycle = self.interlock.owner
        station = self.stations[cycle.station]
        if (not station.plan or station.plan.task_id != cycle.task_id
                or cycle.target_index >= len(station.plan.placements)
                or station.plan.placements[cycle.target_index].placement_id != cycle.placement_id):
            raise ControllerError('PLC周期与计划身份不一致')
        expected_cursor = cycle.target_index+int(cycle.committed)
        if station.cursor != expected_cursor:
            raise ControllerError('PLC周期游标不一致')
        if self.interlock.source_generations[cycle.station] != cycle.source_generation:
            raise ControllerError('PLC周期的来料批次已变化，禁止复用原识别/扫码')
        return station

    def _advance_plc(self, values):
        cycle = self.interlock.owner
        station = self._check_owner()
        if values.get('accepted_session') != self.interlock.session:
            raise ControllerError('PLC会话不匹配')
        if cycle.phase == 'gripper' and self._done(values):
            if values['adjust_done'] != cycle.pending_command or values['adjust_busy']:
                return
            self.tool.verify(values, cycle.targets, station.plan.execution_metadata)
            self._after_gripper(station)
        elif cycle.phase == 'arm' and self._done(values):
            if values['armed_cycle'] != cycle.cycle or values['station'] != cycle.station:
                raise ControllerError('PLC本箱准备身份不一致')
            if not values['robot_empty'] or values['adjust_busy']:
                raise ControllerError('本箱准备后夹具物理状态异常')
            self.tool.verify(values, cycle.targets, station.plan.execution_metadata)
            detection = DetectionResult.from_dict(cycle.detection)
            cycle.phase = 'picked'
            cycle.deadline = 0  # Existing robot timeout remains authoritative.
            station.pending_pick = detection
            self._persist_plc()
            super()._send_box_task_locked(station, detection)
            if station.state != StationState.WAIT_PICKED:
                raise ControllerError('机器人任务发送结果不确定，请核对后恢复')
        elif cycle.phase == 'picked':
            self._try_picked(values)
        elif cycle.phase == 'scan':
            if (values['cycle'] != cycle.cycle or values['station'] != cycle.station
                    or values['scan_cycle'] != cycle.cycle or values['scan_attempt'] != cycle.attempt
                    or values['picked_cycle'] != cycle.cycle or not values['at_scan'] or values['robot_empty']):
                return
            if values['scan_state'] not in {2,3} or not values['scan_version']:
                return
            barcode = values['barcode']
            matched = values['scan_state'] == 2 and self.catalog.match(cycle.sku, barcode)
            cycle.result_version = values['scan_version']
            cycle.approved = matched
            self._scan_history[str(cycle.station)] = dict(expected=cycle.sku, barcode=barcode,
                actual=self.catalog.by_barcode.get(barcode,''), matched=matched,
                cycle=cycle.cycle, attempt=cycle.attempt)
            station.state = StationState.WAIT_SCAN_RELEASE
            self._issue(CommandKind.DECIDE, phase='permit' if matched else 'reject_pending',
                        result=cycle.result_version, decision=int(matched))
        elif cycle.phase == 'reject_pending' and self._done(values):
            self._fault_cycle('条码读取失败、未知或与当前SKU不符；禁止码放', rejected=True)
        elif cycle.phase == 'rescan' and self._done(values):
            cycle.phase = 'scan'
            cycle.deadline = time.monotonic()+self.plc_config.phase_seconds
            station.state = StationState.WAIT_SCAN
            self._persist_plc()
        elif cycle.phase == 'permit' and self._done(values):
            if (values['permit_cycle'] != cycle.cycle or values['permit_result'] != cycle.result_version
                    or not values['permit_consumed']):
                return
            cycle.phase = 'placed'
            cycle.deadline = 0
            station.state = StationState.WAIT_PLACED
            self._arm_robot_timeout_locked(cycle.station, cycle.placement_id, '等待PLACED')
            self._persist_plc()
            self._try_commit(values)
        elif cycle.phase == 'placed':
            self._try_commit(values)
        elif cycle.phase == 'finish' and self._done(values):
            if values['cycle_active'] or not values['robot_empty'] or not values['motion_idle']:
                return
            clear = cycle.close_action == 'clear'
            self.interlock.owner = None
            self.active_station_id = None
            station.alarm = None
            if clear:
                station.pending_pick = station.inflight_index = station.prefetch = None
                station.pending_alarm = None
                station.pending_source_empty = False
                station.vision_failures = 0
                station.state = StationState.RECOVERY_REQUIRED
                station.alarm = dict(code='PLC_EMPTY_CONFIRMED', message='夹具已清且PLC周期已结束，请核对来料后点击恢复任务')
            else:
                super()._post_commit_locked(station)
            self._persist_plc()

    def _try_commit(self, values):
        cycle = self.interlock.owner
        if not cycle.placed_signal or not cycle.approved or cycle.committed:
            return
        if (values['placed_cycle'] != cycle.cycle or values['permit_cycle'] != cycle.cycle
                or values['permit_result'] != cycle.result_version or not values['permit_consumed']
                or not values['robot_empty'] or not values['motion_idle']):
            return
        self._commit_cycle()

    def _commit_cycle(self):
        cycle = self.interlock.owner
        station = self._check_owner()
        self._cancel_robot_timer_locked()
        station.pending_pick = None
        station.inflight_index = None
        self._commit_locked(station, cycle.target_index)
        cycle.committed = True
        station.state = StationState.WAIT_PLC_FINISH
        self._issue(CommandKind.FINISH, phase='finish')

    def _after_gripper(self, station):
        cycle = self.interlock.owner
        cycle.phase, cycle.deadline = 'vision', 0
        station.state = StationState.READY
        self._persist_plc()
        super()._start_ready_station_locked(station)

    def _validate_plan(self, plan):
        if not self.catalog or not self.tool:
            raise ControllerError(self.plc_configuration_error or '条码/夹具配置不完整')
        self.catalog.validate_skus(plan.specs)
        for spec in plan.specs.values():
            targets = self.tool.targets(spec,plan.execution_metadata.get('gripper'))
            self.tool.verify(dict(actual_length=targets['target_length'],actual_width=targets['target_width']),
                             targets, plan.execution_metadata)

    def _split_pallet_plans(self, plan):
        try:
            self._validate_plan(plan)
        except (ValueError, ControllerError) as error:
            self._admission_errors[plan.task_id] = str(error)
        return super()._split_pallet_plans(plan)

    def _start_ready_station_locked(self, station):
        if self.interlock.owner:
            return
        if not self._ready_plc():
            return  # Planning and manual resource preparation remain available.
        try:
            if station.plan.task_id in self._admission_errors:
                raise ControllerError(self._admission_errors[station.plan.task_id])
            self._validate_plan(station.plan)
            values = self._plc_status['values']
            if not values['robot_empty'] or not values['motion_idle'] or not values['safe_adjust'] or values['adjust_busy'] or values['cycle_active']:
                return
            targets = self.tool.targets(station.plan.specs[station.current_placement.spec_code],
                                        station.plan.execution_metadata.get('gripper'))
            cycle = self.interlock.reserve(station, targets, self.plc_config.command_seconds)
            self.active_station_id = station.station_id
            station.state = StationState.WAIT_GRIPPER
            try:
                self.tool.verify(values, targets, station.plan.execution_metadata)
            except ValueError:
                self._issue(CommandKind.ADJUST, phase='gripper', dimensions=targets)
            else:
                self._after_gripper(station)
        except Exception as error:
            if self.interlock.owner:
                self._fault_cycle(str(error))
            else:
                super()._set_alarm_locked(station, dict(code='PLC_EXECUTION_BLOCKED',message=str(error)))

    def _send_box_task_locked(self, station, detection):
        cycle = self.interlock.owner
        if cycle is None:
            # The old post-commit/prefetch fast path re-enters the same admission.
            station.prefetch = detection
            self._sync_resources_locked(station)
            self._schedule_robot_locked()
            return
        if cycle.station != station.station_id or cycle.target_index != detection.target_index or cycle.phase != 'vision':
            self._fault_cycle('识别结果与PLC当前周期不一致')
            return
        try:
            values = self._plc_status.get('values',{})
            if (not self._ready_plc() or not values.get('robot_empty') or not values.get('motion_idle')
                    or not values.get('safe_adjust') or values.get('adjust_busy') or values.get('cycle_active')):
                raise ControllerError('准备本箱前PLC/夹具物理状态已变化')
            self.tool.verify(values, cycle.targets, station.plan.execution_metadata)
            cycle.detection = detection.to_dict()
            station.state = StationState.WAIT_PLC_ARM
            # Always communicate this source's raw carton recipe, even when no mechanical
            # resize is necessary. ARM must not itself move the adjustment axes.
            self._issue(CommandKind.ARM, phase='arm', dimensions=cycle.targets)
        except Exception as error:
            self._fault_cycle(str(error))

    def _handle_picked_locked(self, fields):
        cycle = self.interlock.owner
        if len(fields) != 2 or cycle is None or fields[1] != str(cycle.station):
            raise ControllerError('PICKED与当前PLC周期不一致')
        if cycle.phase != 'picked':
            if self.stations[cycle.station].inflight_index is not None:
                return
            self._fault_cycle('未准备本箱就收到抓取完成')
            return
        cycle.picked_signal = True
        self._persist_plc()
        if self._ready_plc():
            self._try_picked(self._plc_status['values'])

    def _try_picked(self, values):
        cycle = self.interlock.owner
        if (not cycle.picked_signal or values.get('picked_cycle') != cycle.cycle
                or values.get('cycle') != cycle.cycle or values.get('station') != cycle.station
                or values.get('robot_empty')):
            return
        # A station-only TCP hint cannot trigger prefetch before this PLC cycle
        # confirms the physical pick. This also tolerates either message arriving first.
        super()._handle_picked_locked(['PICKED',str(cycle.station)])
        self._cancel_robot_timer_locked()
        cycle.phase = 'scan'
        cycle.deadline = time.monotonic()+self.plc_config.phase_seconds
        self.stations[cycle.station].state = StationState.WAIT_SCAN
        self._persist_plc()

    def _handle_placed_locked(self, fields):
        cycle = self.interlock.owner
        if cycle is None:
            return  # Completed/duplicate legacy hint; no cursor can move here.
        if len(fields) != 2 or fields[1] != str(cycle.station):
            self._fault_cycle('PLACED工位与PLC周期不一致')
            return
        if cycle.committed:
            return
        if not cycle.approved or cycle.phase not in {'permit','placed'}:
            self._fault_cycle('未获本箱扫码许可就收到PLACED，禁止提交')
            return
        cycle.placed_signal = True
        self._persist_plc()
        if self._ready_plc():
            self._try_commit(self._plc_status['values'])

    def _schedule_robot_locked(self):
        if self.interlock.owner or not self._ready_plc():
            return
        super()._schedule_robot_locked()

    def _robot_action_in_progress_locked(self):
        return self.interlock.owner is not None or super()._robot_action_in_progress_locked()

    def _release_source_for_replenish_locked(self, station):
        if self.interlock.owner and self.interlock.owner.station == station.station_id:
            self._fault_cycle('连续未识别不等于空垛；请人工核对来料，未自动撤料')
            return
        super()._release_source_for_replenish_locked(station)

    def _sync_resources_locked(self, station):
        if self.interlock.owner and self.interlock.owner.station == station.station_id:
            return
        super()._sync_resources_locked(station)

    def _set_recovery_locked(self, station, message):
        if self.interlock.owner and self.interlock.owner.station == station.station_id:
            self._fault_cycle(message)
        else:
            super()._set_recovery_locked(station, message)

    def _set_alarm_locked(self, station, alarm):
        if self.interlock.owner and self.interlock.owner.station == station.station_id:
            self._fault_cycle(alarm.get('message', str(alarm)))
        else:
            super()._set_alarm_locked(station, alarm)

    def request_rescan(self, station_id):
        with self.lock:
            c = self.interlock.owner
            v = self._plc_status.get('values',{})
            if (not c or c.station != station_id or c.phase != 'scan_rejected' or not self._ready_plc()
                    or not v.get('at_scan') or v.get('robot_empty') or v.get('permit_consumed')
                    or v.get('cycle') != c.cycle or v.get('station') != c.station):
                raise ControllerError('当前箱不满足安全重读条件；不能重新抓取或绕过PLC')
            if c.attempt >= 65535:
                raise ControllerError('重读尝试号耗尽')
            c.attempt += 1
            c.approved = False
            c.error = ''
            self.stations[station_id].alarm = None
            self.stations[station_id].state = StationState.WAIT_SCAN
            self._issue(CommandKind.RESCAN, phase='rescan')

    def _resource_change_safe(self, station_id):
        if self.interlock.owner and self.interlock.owner.station == station_id:
            raise ControllerError('当前工位有PLC物理周期，禁止变更来料/托盘确认')

    def mark_source_ready(self, station_id):
        with self.lock:
            self._resource_change_safe(station_id)
            self.interlock.source_generations[station_id] += 1
            return super().mark_source_ready(station_id)

    def mark_source_cleared(self, station_id):
        with self.lock:
            self._resource_change_safe(station_id)
            return super().mark_source_cleared(station_id)

    def mark_output_ready(self, station_id):
        with self.lock:
            self._resource_change_safe(station_id)
            return super().mark_output_ready(station_id)

    def mark_output_cleared(self, station_id):
        with self.lock:
            self._resource_change_safe(station_id)
            return super().mark_output_cleared(station_id)

    def retry_alarm(self, station_id):
        with self.lock:
            if self.interlock.owner:
                raise ControllerError('物理周期未结束，请使用重读或受控恢复，不能重新抓取')
            return super().retry_alarm(station_id)

    def _empty_for_recovery(self):
        v = self._plc_status.get('values',{})
        return self._ready_plc() and v.get('robot_empty') and v.get('motion_idle') and not v.get('adjust_busy')

    def recover_as_cleared(self, station_id, *, confirmed=False):
        with self.lock:
            if not confirmed:
                raise ControllerError('需要操作员明确确认物理夹具已清')
            c = self.interlock.owner
            if not c:
                if not self._empty_for_recovery() or self._plc_status['values'].get('cycle_active'):
                    raise ControllerError('PLC未确认空夹具，禁止恢复')
                return super().recover_as_cleared(station_id)
            if c.station != station_id or c.phase != 'recovery' or not self._empty_for_recovery():
                raise ControllerError('需先物理清离夹具并确认PLC状态，再恢复当前周期')
            if c.committed:
                c.close_action = 'commit'
            else:
                c.close_action = 'clear'
            if not verify_plan_files(self.stations[station_id].plan):
                raise ControllerError('恢复计划文件已变更')
            self.stations[station_id].state = StationState.WAIT_PLC_FINISH
            self._issue(CommandKind.FINISH, phase='finish')

    def recover_as_placed(self, station_id, *, confirmed=False):
        with self.lock:
            if not confirmed:
                raise ControllerError('需要操作员明确核对当前纸箱已码放')
            c = self.interlock.owner
            if (not c or c.station != station_id or c.phase != 'recovery'
                    or not c.approved or c.committed or not self._empty_for_recovery()):
                raise ControllerError('缺少本箱SKU校验和空夹具依据，不能人工提交')
            if not verify_plan_files(self.stations[station_id].plan):
                raise ControllerError('恢复计划文件已变更')
            self._log('人工核对已码放；仅提交已通过SKU校验的持久化周期{}'.format(c.cycle), 'WARNING')
            self._commit_cycle()

    def resume_after_restart(self, station_id):
        with self.lock:
            if self.interlock.owner or not self._empty_for_recovery() or self._plc_status['values'].get('cycle_active'):
                raise ControllerError('需先核对/结束PLC物理周期，禁止直接续作')
            self._validate_plan(self.stations[station_id].plan)
            return super().resume_after_restart(station_id)

    def clear_all_state(self):
        with self.lock:
            if (self.interlock.owner or any(s.pending_pick or s.inflight_index is not None for s in self.stations.values())
                    or self._plc_status.get('values',{}).get('cycle_active')):
                raise ControllerError('PLC周期/持箱未结束，禁止清空状态')
            if any(s.plan is not None for s in self.stations.values()) and not self._empty_for_recovery():
                raise ControllerError('PLC未确认物理空闲，禁止删除现场相关任务状态')
            return super().clear_all_state()

    def shutdown(self):
        with self.lock:
            self._plc_closing = True
            self._persist_plc()
        if self.plc_service:
            self.plc_service.stop()
        super().shutdown()

    def _snapshot_locked(self, include_transient=False):
        payload = super()._snapshot_locked(include_transient=include_transient)
        payload['plc_state'] = dict(self.interlock.snapshot(),
            configuration_fingerprint=self.plc_config.fingerprint if self.plc_config else '',
            catalog_fingerprint=self.catalog.fingerprint if self.catalog else '',
            tool_fingerprint=self.tool.fingerprint if self.tool else '')
        payload['plc'] = self.plc_view()
        return payload

    def _load_snapshot(self):
        super()._load_snapshot()
        self._restored_plc = (self.store.load() or {}).get('plc_state', {})
