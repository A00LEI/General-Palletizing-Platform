"""Six-point fixed-ASCII manual workbench, sharing order and double-station UI only."""
from copy import deepcopy
import json
from threading import Event
from PySide6.QtCore import Qt,QThreadPool
from PySide6.QtWidgets import (QApplication,QCheckBox,QDialog,QGroupBox,QLabel,QMessageBox,
    QPlainTextEdit,QPushButton,QVBoxLayout)

from .workbench_ui import HostWorkbenchWindow,_Job,spin
from .workbench_network import PointRecorder
from .workbench_settings import validate_connections,validate_recipe,tool_coverage_errors,HOST_UPDATE_REVISION
from .plc.light import LightService,LightTransport
from .persistence import StateStoreError


class LightHostWorkbenchWindow(HostWorkbenchWindow):
    def __init__(self,*args,**kwargs):
        self._work_generation=0
        self._work_events={}
        self._stop_jobs=[]
        self._stop_pool=None
        super().__init__(*args,**kwargs)
        from .rcs_service import RcsService
        from .rcs_ui import RcsPage
        if self.controller.rcs is None:
            self.controller.attach_rcs(RcsService(self.workdir,log=self.controller._log))
        self.rcs_page=RcsPage(self,self.controller.rcs)
        self.tabs.addTab(self.rcs_page,'RCS来料调度')

    def _build_clients(self):
        super()._build_clients()
        from .workbench_network import refresh_grip_endpoints
        def reset(cancelled):
            ok=refresh_grip_endpoints(self.endpoints,cancelled,closing=lambda:self.controller._closing)
            if ok:
                for name in ['robot','vision']:
                    self.controller.set_connection(name,self.endpoints[name].connected,'重抓前Host已刷新TCP连接')
            return ok
        self.controller.set_grip_link_reset(reset)

    def _on_connection_event(self,name,connected,detail):
        if name in {'robot','vision'} and self.controller._grip_epoch>1:
            endpoint=self.endpoints.get(name)
            if endpoint and endpoint.connected!=connected:return
        return super()._on_connection_event(name,connected,detail)

    def _build_ui(self):
        super()._build_ui()
        self.dispatch_stop_label=QLabel()
        self.dispatch_stop_label.setWordWrap(True)
        self.dispatch_stop_label.setStyleSheet('color:#b42318;background:#fff1f2;padding:8px;font-weight:600;')
        self.centralWidget().layout().insertWidget(1,self.dispatch_stop_label)
        self.dispatch_stop_label.hide()

    def _communication_page(self):
        from PySide6.QtWidgets import QHBoxLayout
        page=super()._communication_page()
        group=QGroupBox('视觉纸箱长宽校验')
        layout=QVBoxLayout(group)
        row=QHBoxLayout()
        self.vision_absolute=spin(self.controller.absolute_tolerance,0,1000)
        self.vision_relative_percent=spin(self.controller.relative_tolerance*100,0,100)
        for caption,widget in [('绝对容差（mm）',self.vision_absolute),('比例容差（%）',self.vision_relative_percent)]:
            row.addWidget(QLabel(caption));row.addWidget(widget)
        self.vision_tolerance_save=QPushButton('保存并应用视觉容差')
        self.vision_tolerance_save.clicked.connect(lambda:self._invoke(self.save_vision_tolerance))
        row.addWidget(self.vision_tolerance_save)
        layout.addLayout(row)
        hint=QLabel('长、宽分别允许误差=max(绝对容差，标称该边尺寸×比例)。允许长宽互换；比例填0时只使用绝对容差。\n'
                    '无在途动作或识别请求时可应用，包括尺寸不符报警后；保存不会自动重试报警，也不改变规划／夹具参数。')
        hint.setWordWrap(True);layout.addWidget(hint)
        self.vision_absolute.setToolTip(hint.text())
        self.vision_relative_percent.setToolTip('直接填写百分数，例如2表示2%；保存文件中记录为0.02。')
        self.vision_tolerance_status=QLabel()
        layout.addWidget(self.vision_tolerance_status)
        layout.addWidget(QLabel('Host功能更新：'+HOST_UPDATE_REVISION))
        parent=page.layout()
        index=next((i+1 for i in range(parent.count()) if isinstance(parent.itemAt(i).widget(),QGroupBox)
                    and parent.itemAt(i).widget().title()=='视觉'),1)
        parent.insertWidget(index,group)
        self._render_vision_tolerance()
        return page

    def _render_vision_tolerance(self):
        self.vision_tolerance_status.setText('当前生效：绝对{:g}mm，比例{:g}%；保存后跨启动保留。'.format(
            self.controller.absolute_tolerance,self.controller.relative_tolerance*100))

    def save_vision_tolerance(self):
        value=dict(absolute_mm=self.vision_absolute.value(),relative=self.vision_relative_percent.value()/100)
        def apply():
            try: return dict(ok=True,value=self.controller.apply_vision_tolerance(value))
            except (ValueError,RuntimeError,OSError) as error: return dict(ok=False,error=str(error))
        def saved(result):
            self._render_vision_tolerance()
            if not result['ok']:
                self.vision_tolerance_status.setText('未应用：'+result['error']+'\n'+self.vision_tolerance_status.text())
                self.order_notice.setText(self.vision_tolerance_status.text())
                return
            self.order_notice.setText('视觉长宽容差已保存并应用。若存在尺寸不符报警，请核对后在工位点击“报警重试”。')
        self.job(apply,saved)

    def _render_dispatch_stop(self):
        if not hasattr(self,'dispatch_stop_label'): return
        self.dispatch_stop_label.setVisible(self.controller.dispatch_stopped)
        if self.controller.dispatch_stopped:
            message=('任务已清空，等待手动开始新订单。' if self.controller._stop_cleared else
                     '正在后台收尾，现场已有动作需核对。' if self._stop_jobs else
                     '原任务记录保留，核对现场后可再次点击“清空状态”。')
            self.dispatch_stop_label.setText('Host调度已停止 · '+message+' 未发送机器人急停。')

    def _render_station_actions(self):
        # Derive both directions on every render; disabling must not become a UI latch.
        for widgets in self.station_widgets.values():
            for button in widgets['buttons'].values():
                button.setEnabled(not self.controller.dispatch_stopped)
        hold=self.controller.grip_view()['hold']
        for sid,widgets in self.station_widgets.items():
            notice=widgets.get('grip_notice')
            if notice:
                notice.setVisible(bool(hold))
                notice.setText('共享机器人暂停 · 工位{} · {}\n{}'.format(hold.get('station','—'),hold.get('phase','—'),hold.get('reason','')))
            if hold:
                for caption in ('报警重试','恢复任务','确认夹具已清','来料已清','成品已清'):
                    if caption in widgets['buttons']:widgets['buttons'][caption].setEnabled(False)
            button=widgets['buttons'].get('重新识别当前箱')
            if button:
                st=self.controller.stations[sid]
                button.setEnabled(not self.controller.dispatch_stopped and st.plan is not None and st.current_placement is not None
                    and st.state.value in {'WAIT_PICKED','WAIT_PLACED','ALARM','RECOVERY_REQUIRED'}
                    and (not hold or hold['station']==sid and hold['phase']!='RESET_LINKS'))

    def job(self,work,success=lambda _:None):
        if self._busy: raise ValueError('正在处理上一项操作，请稍候')
        generation=self._work_generation
        started,finished=Event(),Event()
        def execute():
            started.set()
            try:
                if generation==self._work_generation: return work()
            finally: finished.set()
        task=_Job(execute)
        self._jobs.append(task)
        self._work_events[task]=(generation,started,finished)
        self._busy=True
        self.refresh_workbench()
        task.signals.success.connect(lambda value:success(value) if generation==self._work_generation else None,Qt.QueuedConnection)
        task.signals.error.connect(lambda error:self.show_error(error) if generation==self._work_generation else None,Qt.QueuedConnection)
        def done():
            self._jobs.remove(task)
            self._work_events.pop(task,None)
            self._busy=any(item[0]==self._work_generation for item in self._work_events.values())
            self.refresh_workbench()
        task.signals.done.connect(done,Qt.QueuedConnection)
        QThreadPool.globalInstance().start(task)

    def _stop_job(self,work,success):
        if self._stop_pool is None:
            self._stop_pool=QThreadPool(self)
            self._stop_pool.setMaxThreadCount(1)
        task=_Job(work)
        self._stop_jobs.append(task)
        task.signals.success.connect(success,Qt.QueuedConnection)
        def failed(error):
            self.order_notice.setText('Host保持停止，清理未完成：'+error+'。处理后再次点击“清空状态”。')
            self.wait_label.setText('Host调度已停止；原任务记录保留。')
        task.signals.error.connect(failed,Qt.QueuedConnection)
        def done():
            self._stop_jobs.remove(task)
            self.refresh_workbench()
        task.signals.done.connect(done,Qt.QueuedConnection)
        self._stop_pool.start(task,100)

    def _clear_state(self):
        # Latch before a lock, confirmation, background queue or file operation.
        self.controller.request_dispatch_stop()
        self._render_dispatch_stop()
        self._render_station_actions()
        self.start_button.setEnabled(False)
        self.wait_label.setText('Host调度已停止；通讯连接保持，正在后台取消规划。未发送机器人急停。')
        if self._stop_jobs: return
        old_work=list(self._work_events.values())
        self._work_generation+=1
        self._busy=False
        self._preparing_algorithm=False
        self.order_notice.setText('Host已停止后续下发，正在后台收尾；已有设备动作需核对现场。')
        def cleanup():
            warnings=self.controller.settle_dispatch_stop()
            # Running work may finish its I/O, but its success/error callback is invalidated.
            # Queued work will fail the generation check before executing.
            for _,started,finished in old_work:
                if started.is_set(): finished.wait()
            return warnings
        self._stop_job(cleanup,self._confirm_clear)

    def _confirm_clear(self,warnings):
        answer=QMessageBox.question(self,'中止订单并清空',
            'Host已停止后续下发，算法、机器人、视觉和PLC通讯连接保持；没有发送机器人急停。\n'
            '请确认：现场已有动作已处理，纸箱、夹具及两个工位已核对。\n\n'
            '继续将放弃全部未完成订单，清空两个工位的本地进度和报警，并保留中止前记录。'
            '不会恢复旧计划，也不会向机器人或PLC发送停止、复位或移动指令。\n\n'
            '选择“否”会保留任务并保持停止，不会恢复运行。\n'
            '已保存的订单配方、规划参数、通讯和PLC点表，以及原订单和结果文件均保留。确认清空？'+
            '\nRCS停止新的业务发送，原远端任务不取消，料架占用保留并标记待核对。'+
            ('\n后台提示：'+'；'.join(warnings) if warnings else ''),
            QMessageBox.Yes|QMessageBox.No,QMessageBox.No)
        if answer!=QMessageBox.Yes:
            self.order_notice.setText('Host保持停止，原任务保留。现场处理后可再次点击“清空状态”。')
            return
        def done(archive):
            self._active_recipe=None
            self._active_connections=None
            self.order_notice.setText('任务已中止并清空，原记录：'+str(archive)+'。通讯保持，Host等待手动开始新订单。')
        self._stop_job(lambda:self.controller.abandon_all_tasks(confirmed=True),done)

    def prepare_algorithm(self):
        return super().prepare_algorithm()

    def connect_endpoint(self,name):
        return self._connect_endpoint(name)

    def closeEvent(self,event):
        if self._stop_jobs:
            self.order_notice.setText('Host已停止下发，后台清理尚未结束，请稍后关闭。')
            event.ignore()
            return
        return super().closeEvent(event)

    def _show_plc_details(self):
        dialog=QMessageBox(self)
        dialog.setWindowTitle('6点PLC只读诊断')
        dialog.setText('显示通讯、变距目标下发及最近扫码；不包含机械完成或扫码放行。')
        dialog.setDetailedText(json.dumps(self.controller.plc_view(),ensure_ascii=False,indent=2))
        dialog.exec()

    def _station_card(self,station_id):
        group=super()._station_card(station_id)
        # The base legacy panel only offers resume together with rescan.
        button=QPushButton('恢复任务')
        button.clicked.connect(lambda:self._station_action(self.controller.resume_after_restart,station_id))
        group.layout().addWidget(button)
        self.station_widgets[station_id]['buttons']['恢复任务']=button
        button=QPushButton('重新识别当前箱')
        button.clicked.connect(lambda:self._reidentify_current(station_id))
        group.layout().addWidget(button)
        self.station_widgets[station_id]['buttons']['重新识别当前箱']=button
        notice=QLabel();notice.setWordWrap(True);notice.setStyleSheet('color:#b42318;background:#fff1f2;padding:6px;')
        notice.hide();group.layout().addWidget(notice);self.station_widgets[station_id]['grip_notice']=notice
        for label in group.findChildren(QLabel):
            if label.text()=='扫码校验': label.setText('扫码说明')
            elif label.text()=='PLC周期': label.setText('变距下发')
        return group

    def _reidentify_current(self,station_id):
        text=('请先在机器人侧处理异常，并确认：\n'
            '1. 已终止旧机器人流程及旧视觉计算，旧指令不会继续执行或重新回传；\n'
            '2. 夹具无纸箱，本箱尚未放入目标托盘；\n'
            '3. 机械臂已让开拍照区域，当前料架未更换。\n\n'
            '确认后Host刷新机器人和视觉TCP连接，丢弃旧缓冲，再发送原拍照指令与24字段任务。'
            '不要求设备握手或编号。新连接若重发旧结果，Host无法自动区分。\n'
            '订单、垛型、箱号和已完成数保持。纸箱已经码好时请选择“确认已码放”。继续？')
        if QMessageBox.question(self,'人工确认重抓',text,QMessageBox.Yes|QMessageBox.No,QMessageBox.No)==QMessageBox.Yes:
            self.job(lambda:self.controller.request_grip_retry(station_id,confirmed=True))

    def _station_action(self,method,station_id):
        if self.controller.dispatch_stopped:
            self.order_notice.setText('Host调度已停止，请先核对现场并清空任务；不会恢复旧任务。')
            return
        if method.__name__ in {'recover_as_placed','recover_as_cleared'}:
            text='请核对现场纸箱、夹具和机器人状态。此操作不会停止设备。\n确认已码放将人工提交进度；确认夹具已清将重新尝试当前箱。继续？'
            if QMessageBox.question(self,'人工核对',text,QMessageBox.Yes|QMessageBox.No,QMessageBox.No)!=QMessageBox.Yes: return
        if method.__name__=='recover_as_placed' and self.controller.grip_blocked:
            self.job(lambda:method(station_id));return
        self._invoke(method,station_id)

    def _check_plc_recipe(self,config,recipe):
        _,tool=validate_recipe(recipe,require_order=True,use_barcode_catalog=False)
        errors=tool_coverage_errors(recipe,tool)
        if errors: raise ValueError('\n'.join(errors))

    def _order_page(self):
        page=super()._order_page()
        # A barcode dictionary remains optional order metadata, never a production gate.
        self.order_table.setHorizontalHeaderLabels(['SKU','长(mm)','宽(mm)','高(mm)','数量','重量(kg)','条码（选填，仅资料）'])
        return page

    def _point_page(self):
        page=super()._point_page()
        layout=page.layout()
        note=layout.itemAt(0).widget()
        note.setText('仅6个核心点，地址为PDU零起始偏移。变距先写长宽，再写请求序号；不等待完成回执。\n'
                     '扫码只显示和记录，不比对SKU、不发送放行。现场变距到位联锁仍待确认。')
        # Hide representation details during everyday operation; keep all editable mapping.
        options=layout.takeAt(2)
        advanced=QGroupBox('高级点表设置（ABCD排列、编码、区域与宽度）')
        advanced.setCheckable(True); advanced.setChecked(False)
        body=QGroupBox(); body.setLayout(options.layout())
        box=QVBoxLayout(advanced); box.addWidget(body); body.hide()
        advanced.toggled.connect(body.setVisible)
        for col in (2,4,5,6): self.point_table.setColumnHidden(col,True)
        advanced.toggled.connect(lambda checked:[self.point_table.setColumnHidden(c,not checked) for c in (2,4,5)])
        layout.insertWidget(2,advanced)
        self.point_table.setColumnWidth(9,240)
        row=self.point_names.index('barcode')
        self.point_table.item(row,5).setFlags(Qt.ItemIsEnabled|Qt.ItemIsSelectable)
        self.point_table.item(row,7).setToolTip('固定读取16字节ASCII，占136～143；135已停用。大小写原样保留，不能有空字节。')
        self.point_notice.setText('扫码不是抓取／码放确认；机器人仍使用PICKED／PLACED。')
        return page

    def _connect_endpoint(self,name):
        if name!='plc': return super().connect_endpoint(name)
        if self._busy: raise ValueError('后台操作尚未结束')
        data=self.connections_value()
        config=validate_connections(data)
        active=not self.controller.configuration_idle()
        if active and self._active_connections is not None and data!=self._active_connections:
            compare=deepcopy(data)
            compare['plc']['write_enabled']=self._active_connections['plc']['write_enabled']
            if not (data['plc']['write_enabled'] and not self._active_connections['plc']['write_enabled'] and compare==self._active_connections):
                raise ValueError('当前订单未结束，禁止更换冻结的通讯与点表；仅允许从只读切换为读写')
        recipe=self._active_recipe if active and self._active_recipe else self.current_recipe()
        if config.write_enabled:
            self._check_plc_recipe(config,recipe)
            self.controller.catalog,self.controller.tool=validate_recipe(recipe,require_order=True,use_barcode_catalog=False)
        if active and self._active_connections is not None:
            self._active_connections=deepcopy(data)
            self.controller.active_context['connections']=deepcopy(data)
        def connect():
            self.controller.replace_plc(config)
            self.recorder=PointRecorder()
            self.controller.plc_service=LightService(config,self.controller._status_callback(),
                transport_factory=lambda c:LightTransport(c,self.recorder))
            self.controller._plc_manual_enabled=True
            self.controller.start_plc()
        self.job(connect,lambda _:self.point_notice.setText('正在连接6点PLC；无需版本、启动号、心跳或OPEN_SESSION。'))

    def _render_plc(self,view):
        if not hasattr(self,'plc_status_label'): return
        connected=view.get('connected')
        state='读写已连接' if view.get('ready') else '只读已连接' if connected else '未连接'
        self.plc_status_label.setText('PLC 6点 · '+state+' · 现场机械到位联锁待确认')
        self.plc_status_label.setStyleSheet('color:#16803b' if connected else 'color:#b45309')
        t=view.get('targets') or {}
        self.gripper_status_label.setText('变距目标 {} × {} mm · 请求#{} · 未确认机械到位'.format(
            t.get('target_length','—'),t.get('target_width','—'),t.get('request_seq','—')))
        for widgets in self.station_widgets.values():
            widgets['scan'].setText('扫码在“PLC点表与诊断”统一显示；不绑定单箱')
            widgets['cycle'].setText('业务写入已暂停，通讯监视保持' if self.controller.dispatch_stopped else
                                     '正在写入变距目标' if view.get('target_pending') else '无需PLC周期回执')
        self._render_station_actions()

    def refresh_workbench(self):
        self._render_dispatch_stop()
        if self.controller.dispatch_stopped and not self.controller._stop_cleared and self._stop_jobs:
            if hasattr(self,'start_button'): self.start_button.setEnabled(False)
            return
        super().refresh_workbench()
        self._render_station_actions()
        if self.controller.dispatch_stopped:
            if hasattr(self,'wait_label'):
                self.wait_label.setText('Host调度已停止；'+('任务已清空，等待手动开始新订单。' if self.controller._stop_cleared else '原任务保留，请核对现场后点击“清空状态”。'))
        if not hasattr(self,'point_notice'): return
        view=self.controller.plc_view()
        state='读写已连接' if view.get('ready') else '只读已连接' if view.get('connected') else '未连接'
        self.connection_states['plc'].setText(state)
        detail='6点精简协议 · '+state+'。不等待机械回执；现场变距到位联锁待确认。'
        if view.get('error'): detail+=' '+view['error']
        self.plc_connection_detail.setText(detail); self.point_connection_detail.setText(detail)
        scan=view.get('last_scan') or {}
        scan_state={0:'无结果(0)',2:'读码成功(2)',3:'读码失败(3)'}.get(scan.get('state'),str(scan.get('state','—')))
        scan_text='已提交扫码#{} · {} · 原文：{} · {}{}'.format(scan.get('seq','—'),scan_state,
            scan.get('barcode','—'),scan.get('time','—'),'（旧协议历史记录）' if scan.get('historical') else '（连接时缓存）' if scan.get('cached_on_connect') else '')
        live=view.get('monitor_values',view.get('values',{}))
        live_text='实时扫码序号：{} · 固定16字节ASCII · 135已停用'.format(live.get('scan_seq','—'))
        self.point_notice.setText(live_text+'\n'+scan_text+'\n'+view.get('scan_error','')+'\n仅显示和记录，不校验、不拦截、不放行；未绑定具体纸箱。')
        self.wait_label.setText(('存在旧PLC未完成周期：核对现场后，在所属工位确认夹具已清。\n' if view.get('legacy_recovery') else '')+
            ('正在下发变距目标；等待Modbus写入响应（非机械完成）。' if view.get('target_pending') else
             '变距只下发；机器人PICKED后等待PLACED提交进度。扫码不参与生产状态机。'))
        if self.controller.dispatch_stopped:
            self.wait_label.setText('Host调度已停止；'+('任务已清空，等待手动开始新订单。' if self.controller._stop_cleared else '原任务保留，请核对现场后点击“清空状态”。'))

    def copy_context(self):
        QApplication.clipboard().setText(json.dumps(self.controller.plc_view(),ensure_ascii=False,indent=2))
        self.point_notice.setText('已复制6点通讯与最近扫码记录；没有会话或放行周期。')

    def show_feedback_guide(self):
        config=self.controller.plc_config or validate_connections(self.connections_value())
        p=config.points
        text=('6点精简协议；以下地址均为PDU零起始。\n无需初始化版本、启动号、心跳或会话。\n\n'
              'Host写入：长@{}、宽@{}（u32，倍率{}），最后更新请求序号@{}。\n'
              '写入成功即触发本SKU拆垛拍照；Hsl无需回复调整完成。不能据此认定机械已到位。\n\n'
              '扫码示例（同一服务端本地发布）：\n1. scan_seq@{} 写奇数1，表示更新中；\n'
              '2. scan_state@{} 写2成功／3失败；135已停用，无需填写长度。\n'
              '3. barcode@{}固定8个寄存器，String/ASCII一次写完整1020038889uKnUdV，关闭字符串字节反转；不要用UInt32替代文本。\n'
              '4. scan_seq提交偶数2；下次使用3→4、5→6。u32使用ABCD／big-big，避免跨字写出假提交。\n'
              '扫码仅显示记录，不影响机器人PICKED/PLACED。断线期间不保证捕获全部扫码。').format(
                  p['target_length'].address,p['target_width'].address,config.dimension_scale,p['tool_request_seq'].address,
                  p['scan_seq'].address,p['scan_state'].address,p['barcode'].address)
        dialog=QDialog(self); dialog.setWindowTitle('Hsl六点操作示例（只读）'); dialog.resize(960,650)
        layout=QVBoxLayout(dialog); content=QPlainTextEdit(text); content.setReadOnly(True); layout.addWidget(content)
        button=QPushButton('复制示例'); button.clicked.connect(lambda:QApplication.clipboard().setText(text)); layout.addWidget(button)
        dialog.exec()
