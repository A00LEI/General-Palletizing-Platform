"""Manual-workbench adapter, retaining the established PLC execution interlock."""
from copy import deepcopy
from dataclasses import replace
import json
from pathlib import Path

from .controller import ControllerError
from .models import StationState
from .plc_controller import PlcMasterController
from .plc.service import PlcService
from .workbench_settings import verify_effective_result


class WorkbenchController(PlcMasterController):
    def __init__(self,*args,**kwargs):
        self.prepared_request = None
        self.active_context = {}
        self._plc_manual_enabled = False
        self._last_plc_diagnostic = None
        super().__init__(*args,**kwargs)

    def handle_plc_status(self,status):
        super().handle_plc_status(status)
        key=(status.get('connected'),status.get('ready'),status.get('read_only'),status.get('error',''))
        if key!=self._last_plc_diagnostic:
            self._last_plc_diagnostic=key
            detail=status.get('error','')
            state='只读监视已连接' if status.get('connected') and status.get('read_only') else '业务就绪' if status.get('ready') else '读通讯已连接，等待业务握手' if status.get('connected') else '通讯未连接'
            self._log('PLC {}{}'.format(state,'：'+detail if detail else ''),'WARNING' if detail else 'INFO')

    def start_plc(self):
        if self._plc_manual_enabled:
            super().start_plc()

    def _load_snapshot(self):
        super()._load_snapshot()
        self.active_context=deepcopy((self.store.load() or {}).get('workbench_active',{}))

    def _snapshot_locked(self,include_transient=False):
        value=super()._snapshot_locked(include_transient=include_transient)
        value['workbench_active']=deepcopy(self.active_context)
        return value

    def configuration_idle(self):
        with self.lock:
            return not (self.interlock.owner or self.algorithm_operation or self._pending_pallet_plans or
                any(s.plan or s.state!=StationState.IDLE for s in self.stations.values()))

    def set_recipe_request(self,prepared,catalog,tool):
        with self.lock:
            if not self.configuration_idle():
                raise ControllerError('当前订单或物理周期尚未结束，新配方仅可保存，不能应用')
            self.prepared_request = deepcopy(prepared)
            self.catalog,self.tool = catalog,tool

    def _start_new_order_locked(self,manual):
        if not manual:
            self.auto_new_order_pending=False
            return None
        if not self.prepared_request:
            raise ControllerError('请先准备当前订单')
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

    def replace_plc(self,config):
        same = self.plc_config is not None and self.plc_config.fingerprint==config.fingerprint
        readonly_enable = (self.plc_config is not None and not self.plc_config.write_enabled and config.write_enabled
            and replace(self.plc_config,write_enabled=True,fingerprint=config.fingerprint)==config)
        if self.interlock.owner and (self.interlock.owner.phase!='recovery' or not same):
            raise ControllerError('物理周期未恢复，禁止更换PLC点表或连接配置')
        if not self.configuration_idle() and self.plc_config is not None and not same and not readonly_enable:
            raise ControllerError('任务尚未结束，禁止更换PLC点表或连接配置')
        if self.plc_service:
            self.plc_service.stop()
        with self.lock:
            self.plc_config=config
            self.plc_configuration_error=''
            self.plc_service=PlcService(config,self.interlock.session,self.handle_plc_status)
            self._plc_status=dict(connected=False,ready=False,fresh=False,values={},read_at=0,error='尚未连接')

    def disconnect_plc(self):
        if self.plc_service:
            self.plc_service.stop()
        self.handle_plc_status(dict(connected=False,ready=False,fresh=False,values={},read_at=0,error='用户断开PLC'))
        self.plc_service=None
