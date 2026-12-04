"""Assisted material-rack operations. HTTP stays in RcsService's worker."""
from copy import deepcopy
import json
from PySide6.QtCore import QTimer,Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QWidget,QVBoxLayout,QHBoxLayout,QFormLayout,QGroupBox,
    QLineEdit,QCheckBox,QDoubleSpinBox,QSpinBox,QPushButton,QLabel,QTableWidget,
    QTableWidgetItem,QHeaderView,QAbstractItemView,QFileDialog,QMessageBox,
    QComboBox,QPlainTextEdit,QScrollArea,QApplication)
from .rcs_config import read_rack_mapping
from .rcs_display import task_description,task_feedback,diagnostic,operation_description,context,ACTION_NAMES


class RcsPage(QWidget):
    def __init__(self,window,service):
        super().__init__(window)
        self.window,self.service=window,service
        self.fields={};self._rendered=None
        outer=QVBoxLayout(self);scroll=QScrollArea();scroll.setWidgetResizable(True)
        outer.addWidget(scroll);body=QWidget();scroll.setWidget(body);layout=QVBoxLayout(body)
        title=QLabel('RCS来料架 · 辅助调度');title.setStyleSheet('font-size:20px;font-weight:600')
        layout.addWidget(title)
        hint=QLabel('支持来料预备，以及两工位拆垛位／码垛位的现场载具登记和手动撤料。登记不发送料、不推进生产。\n'
            '现场等待／到位及撤退通道尚需验证，继续送料、执行撤料必须人工核对。关闭Host不会取消远端任务。')
        hint.setWordWrap(True);layout.addWidget(hint)
        group=QGroupBox('通讯与任务配置（保存后生效）');form=QFormLayout(group);layout.addWidget(group)
        for key,label in [('base_url','RCS服务地址'),('api_version','X-lr-version'),
                ('delivery_type','送料任务模板'),('return_type','撤料任务模板'),('return_zone','撤料区域')]:
            field=QLineEdit();self.fields[key]=field;form.addRow(label,field)
        self.timeout=QDoubleSpinBox();self.timeout.setRange(.2,120);self.timeout.setSuffix(' 秒')
        form.addRow('HTTP超时（不自动重发）',self.timeout)
        self.station_fields={};self.output_sites={};self.output_enabled={}
        for n in (1,2):
            row=QHBoxLayout();enabled=QCheckBox('启用工位'+str(n)+'来料');site=QLineEdit();output=QLineEdit()
            row.addWidget(enabled);row.addWidget(QLabel('拆垛站点'));row.addWidget(site)
            out_enabled=QCheckBox('空托盘接入');row.addWidget(out_enabled);self.output_enabled[str(n)]=out_enabled
            row.addWidget(QLabel('码垛站点'));row.addWidget(output);self.output_sites[str(n)]=output
            form.addRow(row);self.station_fields[str(n)]=(enabled,site)
        self.auto_prepare=QCheckBox('接入Host来料请求：自动下发预备送料（需允许业务下发）')
        self.auto_prefetch=QCheckBox('当前来料确认到位后，提前预备本垛的下一SKU（每工位最多一批）')
        self.auto_output=QCheckBox('接入订单空托盘请求（按垛，不受下一SKU预备开关影响）')
        form.addRow(self.auto_prepare);form.addRow(self.auto_prefetch);form.addRow(self.auto_output)
        self.empty_pool=QPlainTextEdit();self.empty_pool.setMaximumHeight(65)
        self.empty_pool.setPlaceholderText('一行一个载具号；添加并保存后，还需确认实际已补好空托盘')
        form.addRow('空托盘载具候选',self.empty_pool)
        ready_row=QHBoxLayout();self.empty_ready_carrier=QLineEdit();self.empty_ready_carrier.setPlaceholderText('已补好空托盘的真实载具号')
        ready_row.addWidget(self.empty_ready_carrier)
        self.button(ready_row,'确认已补好空托盘',self.mark_empty_ready);form.addRow(ready_row)
        self.empty_status=QLabel();self.empty_status.setWordWrap(True);form.addRow(self.empty_status)
        for key,label in [('finished_return_type','成品搬出模板（核准后填写）'),('finished_return_zone','成品搬出区域（核准后填写）')]:
            field=QLineEdit();self.fields[key]=field;form.addRow(label,field)
        advanced=QGroupBox('高级：沿用ApiPost字段和接口路径');advanced.setCheckable(True);advanced.setChecked(False)
        advanced_form=QFormLayout(advanced);advanced_body=QWidget();advanced_layout=QFormLayout(advanced_body)
        for key,label in [('carrier_type','carrierType'),('bin_category','binCategory'),('empty_status','emptyStatus（语义待确认）')]:
            field=QLineEdit();self.fields[key]=field;advanced_layout.addRow(label,field)
        self.paths={}
        for key,label in [('submit','下发路径'),('query','查询路径'),('continue_task','继续路径')]:
            field=QLineEdit();self.paths[key]=field;advanced_layout.addRow(label,field)
        task_query=QLineEdit();self.paths['task_query']=task_query;advanced_layout.addRow('任务查询路径（需现场验证）',task_query)
        self.priority=QSpinBox();self.priority.setRange(1,120);advanced_layout.addRow('优先级',self.priority)
        self.return_compat=QCheckBox('撤料URL同时携带版本与请求号（与请求头使用相同值）')
        advanced_layout.addRow(self.return_compat);advanced_form.addRow(advanced_body)
        advanced.toggled.connect(advanced_body.setVisible);advanced_body.hide();layout.addWidget(advanced)
        mapping_group=QGroupBox('SKU → 料架号（文本，保留前导零；同SKU可有多行候选）')
        mapping_layout=QVBoxLayout(mapping_group);layout.addWidget(mapping_group)
        self.mapping=QTableWidget(0,2);self.mapping.setHorizontalHeaderLabels(['SKU','料架号'])
        self.mapping.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.mapping.setMinimumHeight(150);mapping_layout.addWidget(self.mapping)
        row=QHBoxLayout();mapping_layout.addLayout(row)
        for text,fn in [('添加映射',self.add_mapping),('删除选中行',self.remove_mapping),('导入Excel/CSV/JSON',self.import_mapping),('保存RCS配置与映射',self.save)]:
            self.button(row,text,fn)
        row=QHBoxLayout();layout.addLayout(row)
        self.button(row,'启用RCS通讯',service.connect);self.button(row,'停用RCS通讯',service.disconnect)
        self.writes=QCheckBox('允许业务下发（本次会话）');row.addWidget(self.writes)
        self.writes.toggled.connect(lambda enabled:self.invoke(lambda:service.allow_writes(enabled)))
        self.status=QLabel();self.status.setWordWrap(True);layout.addWidget(self.status)
        from .rcs_auto_ui import AutoPanel
        self.auto_panel=AutoPanel(self);layout.addWidget(self.auto_panel)
        ops=QGroupBox('操作：先查询 → 预备送料 → 确认等待及工位空闲 → 继续送料')
        form=QFormLayout(ops);layout.addWidget(ops)
        self.station=QComboBox();self.station.addItems(['工位1','工位2'])
        self.position=QComboBox();self.position.addItem('拆垛位（来料）','source');self.position.addItem('码垛位（托盘／成品）','output')
        self.sku=QLineEdit();self.carrier=QLineEdit();self.carrier.setPlaceholderText('查询必填；送料可留空使用SKU映射')
        form.addRow('工位',self.station);form.addRow('登记／撤料位置',self.position)
        form.addRow('SKU声明（手动可空，不自动关联生产）',self.sku);form.addRow('RCS载具号（托盘／料架）',self.carrier)
        row=QHBoxLayout();form.addRow(row)
        self.button(row,'登记现场已有载具（不移动）',self.register)
        self.button(row,'查询料架位置',lambda:service.query(self.carrier.text().strip()))
        self.button(row,'申请送料到所选位置',self.prepare)
        self.button(row,'继续所选任务',self.continue_task)
        self.button(row,'申请并执行撤料',self.return_task)
        self.operation_feedback=QLabel('最近操作反馈：尚无接口响应');self.operation_feedback.setWordWrap(True)
        self.operation_feedback.setTextFormat(Qt.PlainText);layout.addWidget(self.operation_feedback)
        self.ledger=QTableWidget(0,13)
        self.ledger.setHorizontalHeaderLabels(['任务号','类型','工位','位置（冻结站点）','SKU声明','载具','目标','受理状态','继续状态','实物登记','待核对','来源／生产关联','最近反馈／原因'])
        self.ledger.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.ledger.setSelectionMode(QAbstractItemView.SingleSelection)
        self.ledger.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.ledger.setMinimumHeight(210);self.ledger.horizontalHeader().setStretchLastSection(True)
        for col,width in enumerate([240,65,50,145,150,95,80,110,100,150,65,180]):self.ledger.setColumnWidth(col,width)
        self._set_full_columns(False)
        self.ledger.itemSelectionChanged.connect(self.select_job)
        layout.addWidget(self.ledger)
        self.task_summary=QLabel();self.task_summary.setWordWrap(True);self.task_summary.setTextFormat(Qt.PlainText)
        self.task_summary.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.task_summary.setStyleSheet('background:#f1f5f9;padding:8px;');layout.addWidget(self.task_summary)
        row=QHBoxLayout();layout.addLayout(row)
        for text,fn in [('重试所选未发送任务',self.retry),('确认物流到位',self.arrived),
                ('确认物流离位',self.departed),('确认旧任务有效',self.review),('结束记录并解除料架占用',self.finish)]:
            self.button(row,text,fn)
        row=QHBoxLayout();layout.addLayout(row)
        self.button(row,'关联当前生产请求（不自动放行）',self.bind_production)
        self.button(row,'补发当前订单资源申请',self.retry_resources)
        row=QHBoxLayout();layout.addLayout(row)
        self.clear_ledger_button=QPushButton('清空本地RCS台账（先归档）')
        self.clear_ledger_button.setToolTip('解除本机任务和料架占用，保留配置；不取消RCS远端任务。实际在位载具需重新登记。')
        self.clear_ledger_button.clicked.connect(lambda:self.invoke(self.clear_ledger))
        row.addWidget(self.clear_ledger_button)
        self.notice=QLabel('选择工位、位置及料架执行操作；接口反馈与实物登记分别显示。');self.notice.setWordWrap(True);layout.addWidget(self.notice)
        self.diagnostic_group=QGroupBox('通讯诊断原文（按需展开）');self.diagnostic_group.setCheckable(True);self.diagnostic_group.setChecked(False)
        diagnostic_layout=QVBoxLayout(self.diagnostic_group);self.diagnostic_body=QWidget();body_layout=QVBoxLayout(self.diagnostic_body)
        self.full_columns=QCheckBox('显示全部任务列（含完整任务号、SKU及生产关联）')
        self.full_columns.toggled.connect(self._set_full_columns);body_layout.addWidget(self.full_columns)
        self.detail_scope=QComboBox();self.detail_scope.addItems(['所选任务原文','最近一次请求原文'])
        self.detail_scope.currentIndexChanged.connect(lambda:self.render_detail(self.service.snapshot()))
        body_layout.addWidget(self.detail_scope)
        self.button(body_layout,'复制当前诊断',lambda:QApplication.clipboard().setText(self.detail.toPlainText()))
        self.detail=QPlainTextEdit();self.detail.setReadOnly(True);self.detail.setMaximumHeight(210);body_layout.addWidget(self.detail)
        diagnostic_layout.addWidget(self.diagnostic_body);self.diagnostic_body.hide()
        self.diagnostic_group.toggled.connect(self.diagnostic_body.setVisible);layout.addWidget(self.diagnostic_group)
        self.load(service.snapshot()['config'])
        self.timer=QTimer(self);self.timer.timeout.connect(self.refresh);self.timer.start(500);self.refresh()

    def button(self,layout,text,fn):
        button=QPushButton(text);button.clicked.connect(lambda:self.invoke(fn));layout.addWidget(button);return button

    def _set_full_columns(self,enabled):
        for col in [0,6,10,11]:self.ledger.setColumnHidden(col,not enabled)

    def invoke(self,fn):
        try:
            result=fn()
            task=next((j for j in self.service.snapshot()['jobs'] if j['id']==result),None) if isinstance(result,str) else None
            text=(context(task)+'｜'+ACTION_NAMES.get(task['kind'],task['kind'])+'请求已记录') if task else ('操作已记录'+('：'+str(result) if result else ''))
            self.notice.setText(text+'；受理及执行状态见任务表。')
        except Exception as exc:
            self.notice.setText(str(exc));self.service._emit(str(exc),'WARNING')
        self.refresh()

    def load(self,config):
        for key,field in self.fields.items():field.setText(config[key])
        for key,field in self.paths.items():field.setText(config['paths'][key])
        self.timeout.setValue(config['timeout_seconds']);self.priority.setValue(config['priority'])
        self.return_compat.setChecked(config['return_query_compat'])
        self.auto_prepare.setChecked(config['auto_prepare']);self.auto_prefetch.setChecked(config['auto_prefetch'])
        self.auto_output.setChecked(config['auto_output']);self.empty_pool.setPlainText('\n'.join(config['empty_carriers']))
        for key,(enabled,site) in self.station_fields.items():
            enabled.setChecked(config['stations'][key]['enabled']);site.setText(config['stations'][key]['source_site'])
            self.output_sites[key].setText(config['stations'][key]['output_site'])
            self.output_enabled[key].setChecked(config['stations'][key]['output_enabled'])
        self.fill_mapping(config['sku_racks'])

    def fill_mapping(self,mapping):
        self.mapping.setRowCount(0)
        for sku,racks in mapping.items():
            for rack in racks:self.add_mapping(sku,rack)

    def add_mapping(self,sku='',rack=''):
        row=self.mapping.rowCount();self.mapping.insertRow(row)
        for col,value in enumerate([sku,rack]):self.mapping.setItem(row,col,QTableWidgetItem(value))

    def remove_mapping(self):
        for row in sorted({i.row() for i in self.mapping.selectedIndexes()},reverse=True):self.mapping.removeRow(row)

    def value(self):
        value=deepcopy(self.service.snapshot()['config'])
        for key,field in self.fields.items():value[key]=field.text().strip()
        value['paths']={k:f.text().strip() for k,f in self.paths.items()}
        value.update(timeout_seconds=self.timeout.value(),priority=self.priority.value(),
            return_query_compat=self.return_compat.isChecked(),auto_prepare=self.auto_prepare.isChecked(),
            auto_prefetch=self.auto_prefetch.isChecked(),sku_racks={})
        value.update(auto_output=self.auto_output.isChecked(),empty_carriers=[s.strip() for s in self.empty_pool.toPlainText().splitlines() if s.strip()])
        value['stations']={k:dict(enabled=e.isChecked(),source_site=s.text().strip(),output_site=self.output_sites[k].text().strip())
            for k,(e,s) in self.station_fields.items()}
        for key in value['stations']:value['stations'][key]['output_enabled']=self.output_enabled[key].isChecked()
        for row in range(self.mapping.rowCount()):
            sku,rack=[self.mapping.item(row,c).text().strip() if self.mapping.item(row,c) else '' for c in (0,1)]
            if not sku and not rack:continue
            value['sku_racks'].setdefault(sku,[]).append(rack)
        return value

    def save(self):self.service.save_config(self.value())

    def clear_ledger(self):
        if not self.confirm('清空前请核对RCS当前任务及四位置实物。\n\n'
                '将自动归档并清空本机RCS任务、位置缓存、料架占用和空盘可用状态。'
                '不会向RCS发送取消、撤料、继续或移动，已发出的任务可能仍在执行。\n'
                '保留RCS配置、订单、规划参数、PLC设置和码放进度；已关联生产资源须重新登记、关联后继续。\n'
                '通讯保持，但将关闭“允许业务下发”。实际在位载具需重新登记，空盘需重新确认。\n\n确认清空本地RCS台账？'):return
        self.clear_ledger_button.setEnabled(False)
        def reset():
            try:return dict(ok=True,archive=str(self.window.controller.clear_local_rcs_ledger(confirmed=True)))
            except Exception as exc:return dict(ok=False,error=str(exc))
        def done(result):
            self.clear_ledger_button.setEnabled(True)
            if result['ok']:
                self.sku.clear();self.carrier.clear();self._rendered=None
                self.notice.setText('本地RCS台账已清空，原记录归档：'+result['archive']+
                    '。未取消远端任务；请核对并重新登记实际在位载具，再允许业务下发。')
            else:self.notice.setText('本地RCS台账清空未完成：'+result['error']+'；原台账保留，请查看提示及归档。')
            self.refresh()
        self.window.job(reset,done)
        return '正在归档并清空本地RCS台账'

    def import_mapping(self):
        path,_=QFileDialog.getOpenFileName(self,'导入SKU料架映射','','映射文件 (*.xlsx *.csv *.json)')
        if not path:return
        self.notice.setText('正在读取料架映射…')
        def read():
            try:return dict(mapping=read_rack_mapping(path))
            except Exception as exc:return dict(error=str(exc))
        def done(result):
            if 'error' in result:
                self.notice.setText('映射导入失败：'+result['error']);return
            self.fill_mapping(result['mapping']);self.notice.setText('已载入映射，请核对并保存；原文件未修改。')
        self.window.job(read,done)

    def selected(self):
        row=self.ledger.currentRow()
        if row<0:raise ValueError('请先选择台账中的任务')
        return next(j for j in self.service.snapshot()['jobs'] if j['id']==self.ledger.item(row,0).text())

    def select_job(self):
        if self.ledger.currentRow()<0 or not self.ledger.item(self.ledger.currentRow(),0):return
        try:job=self.selected()
        except (ValueError,StopIteration):return
        self.station.setCurrentIndex(job['station']-1);self.sku.setText(job['sku']);self.carrier.setText(job['carrier'])
        self.position.setCurrentIndex(1 if job.get('position','source')=='output' else 0)
        self.render_detail(self.service.snapshot())

    def render_detail(self,view):
        try:job=self.selected()
        except (ValueError,StopIteration):job=None
        self.task_summary.setText(task_description(job))
        self.task_summary.setStyleSheet('background:{};color:{};padding:8px;'.format(
            '#fff1f2' if job and job.get('error') else '#f1f5f9','#b42318' if job and job.get('error') else '#1f2937'))
        raw=diagnostic(view,job) if self.detail_scope.currentIndex()==0 else dict(last_request=view.get('last_response'),error=view.get('error',''))
        if self.detail_scope.currentIndex()==0 and self.service.auto:raw['automatic_observations']=self.service.auto.diagnostic(job)
        self.detail.setPlainText(json.dumps(raw,ensure_ascii=False,indent=2))

    def confirm(self,text):
        return QMessageBox.question(self,'现场人工核对',text,QMessageBox.Yes|QMessageBox.No,QMessageBox.No)==QMessageBox.Yes

    def prepare(self):
        if not self.carrier.text().strip():raise ValueError('手动送料请填写真实载具号；无需SKU或订单')
        task=self.service.prepare(self.station.currentIndex()+1,self.sku.text().strip(),self.carrier.text().strip(),
            position=self.position.currentData(),manual=True)
        self.select_task(task);return task

    def mark_empty_ready(self):
        carrier=self.empty_ready_carrier.text().strip()
        if self.confirm('确认载具{}实际已补好空托盘，且无未结束任务占用？此操作只更新空盘可用清单，不发运输。'.format(carrier)):
            self.service.mark_empty_ready(carrier,confirmed=True)

    def bind_production(self):
        job=self.selected();c=self.window.controller
        with c.lock:need=c.rcs_bridge.need(job['station'],job.get('position','source'))
        expected=need['sku'] if need['position']=='source' else '实际承载空托盘'
        if self.confirm('当前订单{}／第{}垛，资源要求：{}。\n请核对所选载具{}的真实内容。确认只建立关联，不触发生产；之后在双工位执行页确认来料／空托盘到位。'.format(
                need['order_id'],need['pallet_no'],expected,job['carrier'])):
            c.rcs_bridge.bind_selected(job['id'])

    def retry_resources(self):
        if self.confirm('仅补发当前生产资源申请；已受理或不确定任务不盲重发。保持现有自动接入开关，实际可下发运输。继续？'):
            self.window.controller.rcs_bridge.retry_pending()

    def select_task(self,task):
        self.refresh()
        for row in range(self.ledger.rowCount()):
            if self.ledger.item(row,0).text()==task:self.ledger.selectRow(row);break

    def register(self):
        if not self.confirm('请核对载具号与所选工位、拆垛／码垛位置的实物一致。\n仅登记本地在位记录，不发送料，不确认生产来料／空托盘到位，不触发视觉或机器人。'):return
        with self.window.controller.lock:
            task=self.service.register_existing(self.station.currentIndex()+1,self.position.currentData(),
                self.carrier.text().strip(),self.sku.text().strip(),confirmed=True)
        self.select_task(task);return task

    def continue_task(self):
        job=self.selected()
        if self.confirm('确认：所选任务已带架到达可继续的等待阶段；旧架已安全离位，工位与通道空闲。\n继续将请求RCS实际移动料架。'):
            self.service.continue_transport(job['id'],confirmed=True,manual=True)

    def return_task(self):
        if not self.confirm('确认机械臂已经让位，现场允许料架撤退。\n这将实际请求RCS搬运当前工位料架至撤料区域。'):return
        c=self.window.controller;station=self.station.currentIndex()+1;position=self.position.currentData()
        with c.lock:
            c.check_rcs_withdrawal(station,position)
            task=self.service.request_return(station,self.sku.text().strip(),carrier=self.carrier.text().strip(),position=position)
            self.service.retry(task,confirmed=True,manual=True)
        self.select_task(task)

    def retry(self):
        job=self.selected()
        if self.confirm('仅重试未发送或明确拒绝的同一任务号。\n请核对远端没有已执行的重复任务；撤料须同时确认机械臂让位及通道允许移动。'):
            with self.window.controller.lock:
                if job['kind']=='RETURN':self.window.controller.check_rcs_withdrawal(job['station'],job.get('position','source'))
                self.service.retry(job['id'],confirmed=True,manual=True)

    def arrived(self):
        job=self.selected()
        if job['kind']=='REGISTERED':raise ValueError('现场登记已记录在位，独立于生产，不用重复确认')
        if job['kind']!='DELIVERY':raise ValueError('请选择送料记录')
        if not self.confirm('确认所选载具{}已在{}对应位置停妥。\n仅记录物流，不校验旧生产SKU、不确认生产就绪、不触发PLC／视觉／机器人。'.format(job['carrier'],job.get('site',''))):return
        self.service.record_arrived(job['id'],confirmed=True)

    def departed(self):
        job=self.selected()
        if not self.confirm('确认所选载具已安全离开其位置及通道。\n只记录物流，不提交码放进度；若已关联正在使用的生产资源，将阻止后续作业并提示核对。'):return
        controller=self.window.controller
        with controller.lock:
            self.service.record_departed(job['id'],confirmed=True)
            controller.rcs_bridge.logistics_departed(job['id'])

    def review(self):
        job=self.selected()
        if self.confirm('已逐项核对RCS原任务、实物料架和工位状态，确认此记录仍有效？\n不会自动重发或解除结果不确定状态。'):
            self.service.review(job['id'],confirmed=True)

    def finish(self):
        job=self.selected()
        if self.confirm('确认此架相关远端任务均已结束或已在RCS处理，实物不占工位、等待位或通道。\n仅解除本地料架占用，不会向RCS发取消；不可用于停止正在移动的AGV。'):
            self.service.finish(job['id'],confirmed=True)

    def refresh(self):
        view=self.service.snapshot()
        self.auto_panel.refresh(view)
        self.operation_feedback.setText(operation_description(view))
        self.writes.blockSignals(True);self.writes.setChecked(view['write_enabled']);self.writes.blockSignals(False)
        self.status.setText(('通讯已启用（不等于已验证连通）' if view['online'] else '通讯未启用')+
            (' · 业务允许' if view['write_enabled'] else ' · 禁止业务下发')+
            (' · 生产停止；独立手动物流可操作，生产和旧请求不恢复' if view['paused'] else '')+
            ('\n旧RCS配置已兼容读取且未覆盖：请核对四位置后保存，再允许业务下发。' if view['config_needs_review'] else '')+
            ('\n'+view['error'] if view['error'] and not view['last_response'] else ''))
        stock_labels={'ready':'已补空盘','reserved':'已占用','needs_replenish':'待重新补盘'}
        self.empty_status.setText('空盘候选状态：'+('；'.join(c+':'+stock_labels.get(view['empty_stock'].get(c),'未确认') for c in view['config']['empty_carriers']) or '尚未配置'))
        key=json.dumps([view['jobs'],view['positions'],view['last_response']],ensure_ascii=False,sort_keys=True)
        if key==self._rendered:return
        self._rendered=key
        selected=self.ledger.item(self.ledger.currentRow(),0)
        selected=selected.text() if selected else None
        jobs=view['jobs'];self.ledger.blockSignals(True);self.ledger.setRowCount(len(jobs))
        labels={'DELIVERY':'送料','RETURN':'撤料','REGISTERED':'现场登记','INBOUND':'待送料','AT_SOURCE':'在拆垛位',
            'AT_OUTPUT':'在码垛位','DEPARTED':'已离位，未解占用','RELEASED':'已解除'}
        states={'NEW':'新建','NONE':'未请求','NOT_SENT':'未发送','QUEUED':'本机排队','SENDING':'请求中',
            'ACCEPTED':'接口已受理','REJECTED':'接口拒绝','UNCERTAIN':'结果不确定','STOPPED_NOT_SENT':'停止，未发送',
            'REGISTERED':'仅本地登记','AWAIT_OPERATOR':'待人工允许撤料'}
        for row,job in enumerate(jobs):
            point=('码垛位' if job.get('position','source')=='output' else '拆垛位')+'('+job.get('site','')+')'
            values=[job['id'],labels[job['kind']],str(job['station']),point,job['sku'],job['carrier'],job['destination'],
                states.get(job['state'],job['state']),states.get(job['continue_state'],job['continue_state']),
                labels[job['physical']],'是' if job['needs_review'] else '否',
                {'manual':'手动','order':'订单','registered':'现场登记','legacy':'旧记录待关联'}.get(job.get('origin'),'旧记录')+
                (' / '+job['binding']['order_id']+' #'+str(job['binding']['pallet_no']) if job.get('binding') else ' / 未关联生产'),task_feedback(job)]
            for col,value in enumerate(values):
                item=QTableWidgetItem(value);item.setToolTip(job['id']+'\n'+job['state']+' / '+job['continue_state']+'\n'+job['error'])
                if (col==12 and job.get('error') or col==7 and job['state'] in {'REJECTED','UNCERTAIN'} or
                        col==8 and job['continue_state'] in {'REJECTED','UNCERTAIN'}):item.setForeground(QColor('#b42318'))
                self.ledger.setItem(row,col,item)
            if job['id']==selected:self.ledger.selectRow(row)
        self.ledger.blockSignals(False)
        self.render_detail(view)
