"""Commissioning and one-session automatic logistics controls."""
from copy import deepcopy
import json
from PySide6.QtWidgets import (QWidget,QVBoxLayout,QHBoxLayout,QFormLayout,QLabel,QComboBox,QLineEdit,
    QCheckBox,QDoubleSpinBox,QSpinBox,QTableWidget,QTableWidgetItem,QDialog,QDialogButtonBox,QTabWidget,QScrollArea)


class AutoConfigDialog(QDialog):
    def __init__(self,page):
        super().__init__(page);self.page=page;self.setWindowTitle('自动联动参数与现场点位核准');self.resize(880,710)
        self.config=deepcopy(page.service.config);self.fields={};self.rule_fields={}
        outer=QVBoxLayout(self);tabs=QTabWidget();outer.addWidget(tabs)
        common=QWidget();form=QFormLayout(common);tabs.addTab(common,'轮询与订单衔接')
        for key,label,lo,hi in [('poll_seconds','每架轮询间隔（秒）',.1,60),('timeout_seconds','单次读取超时（秒）',.1,30),
                ('stable_seconds','稳定持续时长（秒）',0.,60),('freshness_seconds','观测有效期（秒）',.5,120),('stage_timeout_seconds','阶段等待超时（秒）',1,86400)]:
            field=QDoubleSpinBox();field.setRange(lo,hi);field.setDecimals(2);field.setValue(self.config['automation'][key]);form.addRow(label,field);self.fields[key]=field
        field=QSpinBox();field.setRange(1,20);field.setValue(self.config['automation']['stable_samples']);self.fields['stable_samples']=field;form.addRow('连续稳定样本数',field)
        def update_stability():
            single=self.fields['stable_samples'].value()==1
            self.fields['stable_seconds'].setEnabled(not single)
        self.fields['stable_samples'].valueChanged.connect(update_stability);update_stability()
        self.fields['stable_samples'].setToolTip('1表示收到一次身份、地图和目标位置均正确的新响应即可推进，不叠加稳定持续时长。')
        self.fields['freshness_seconds'].setToolTip('已确认在位后，短暂查询失败可沿用本次会话的有效证据；超过有效期暂停新动作。保存时至少为3倍轮询间隔加读取超时。')
        for key,label in [('production_auto','自动交付已绑定订单资源，并在有效PLACED后申请撤料'),('task_query_enabled','启用文档任务查询（只读，需现场测试）'),
                ('task_query_verified','已核实任务查询的身份、状态及FINISHED完成含义')]:
            field=QCheckBox(label);field.setChecked(self.config['automation'][key]);form.addRow(field);self.fields[key]=field
        note=QLabel('建议每架5秒、样本数1；单次有效位置即可推进。样本数1时不等待稳定持续时长。有效期至少为3倍轮询间隔加超时，短暂失败不立即撤销已确认在位。未核准阶段保持人工；文档任务查询默认关闭。')
        note.setWordWrap(True);form.addRow(note)
        labels={'arrival_verified':'已核准：到位标识仅在实物停妥、可以作业后出现','wait_verified':'已核准：该点为带架等待，原送料模板可在此continue',
            'clear_verified':'已核准：经过该点后旧架已退出下一架进站范围','return_verified':'已核准：这些返库点代表已放架且原模板任务已结束',
            'return_wait_verified':'已核准：该点为撤料带架等待，可continue；不能判断空车等待'}
        for key,rule in self.config['automation']['positions'].items():
            sid,pos=key.split('.');body=QWidget();layout=QFormLayout(body);fields={}
            scroll=QScrollArea();scroll.setWidgetResizable(True);scroll.setWidget(body);tabs.addTab(scroll,'工位'+sid+('拆垛' if pos=='source' else '码垛'))
            for name,label in [('map_code','地图mapCode'),('arrival_site','工位到位标识')]:
                field=QLineEdit(rule[name]);layout.addRow(label,field);fields[name]=field
            field=QComboBox();field.addItems(['siteName','siteCode']);field.setCurrentText(rule['site_field']);layout.addRow('匹配字段',field);fields['site_field']=field
            for name,label in [('wait_sites','送料带架等待点'),('clear_sites','撤离放行点'),('return_sites','返库完成点'),('return_wait_sites','撤料带架等待点')]:
                field=QLineEdit(','.join(rule[name]));field.setPlaceholderText('多个标识用英文逗号分隔；未知留空，不填仓库样例点');layout.addRow(label,field);fields[name]=field
            for name,label in labels.items():
                field=QCheckBox(label);field.setChecked(rule[name]);layout.addRow(field);fields[name]=field
            self.rule_fields[key]=fields
        self.error=QLabel();self.error.setWordWrap(True);outer.addWidget(self.error)
        buttons=QDialogButtonBox(QDialogButtonBox.Save|QDialogButtonBox.Cancel);buttons.accepted.connect(self.save);buttons.rejected.connect(self.reject);outer.addWidget(buttons)

    def save(self):
        cfg=deepcopy(self.config);auto=cfg['automation']
        for key,field in self.fields.items():auto[key]=field.isChecked() if isinstance(field,QCheckBox) else field.value()
        for key,fields in self.rule_fields.items():
            for name,field in fields.items():
                if isinstance(field,QCheckBox):value=field.isChecked()
                elif isinstance(field,QComboBox):value=field.currentText()
                else:
                    value=field.text().strip()
                    if name.endswith('_sites'):value=[s.strip() for s in value.split(',') if s.strip()]
                auto['positions'][key][name]=value
        try:self.page.service.save_config(cfg)
        except Exception as exc:self.error.setText('未保存：'+str(exc));return
        self.accept()


class AutoPanel(QWidget):
    def __init__(self,page):
        super().__init__(page);self.page=page;self.engine=page.service.auto;self.rendered=None
        layout=QVBoxLayout(self);row=QHBoxLayout();layout.addLayout(row)
        for text,fn in [('开始只读监视',self.engine.observe),('开始自动联动',self.start),('暂停自动（保留监视）',lambda:self.engine.pause('人工暂停，保留只读监视')),
                ('自动联动参数与点位核准',lambda:AutoConfigDialog(page).exec())]:page.button(row,text,fn)
        self.status=QLabel('尚未启用监视；自动规则默认未核准');self.status.setWordWrap(True);layout.addWidget(self.status)
        row=QHBoxLayout();layout.addLayout(row);page.button(row,'将填写架号加入监视',lambda:self.engine.add_watch(page.carrier.text().strip()))
        self.phase=QComboBox()
        for text,value in [('仓库','WAREHOUSE'),('带架等待','WAITING_WITH_RACK'),('工位停妥','AT_STATION'),('开始撤离','LEAVING'),('允许下一架进入','ENTRY_CLEAR'),('返库结束','RETURNED')]:self.phase.addItem(text,value)
        row.addWidget(self.phase);page.button(row,'标注实物阶段（只写记录）',self.mark)
        page.button(row,'核对并接管所选任务',self.adopt);page.button(row,'所选任务转人工',self.manual)
        self.table=QTableWidget(0,7);self.table.setHorizontalHeaderLabels(['工位／位置','料架','最近位置','更新时间','当前动作','下一步等待条件','查询异常'])
        self.table.setEditTriggers(QTableWidget.NoEditTriggers);self.table.setMinimumHeight(120);self.table.setMaximumHeight(215)
        for col,width in enumerate([110,95,150,180,80,420]):self.table.setColumnWidth(col,width)
        self.table.horizontalHeader().setStretchLastSection(True);self.table.hide();layout.addWidget(self.table)

    def start(self):
        if self.page.confirm('请核对四位置及通道，未知在位架已登记，RCS模板与核准点位一致。\n'
                '新任务会按核准规则自动continue、确认到位、交付已关联资源，并在有效PLACED后撤料。'
                '未核准阶段保持人工；旧任务须接管，不盲重发；不恢复已停止的生产订单。开启本次自动联动？'):
            self.engine.start(positions_checked=True)

    def mark(self):
        carrier=self.page.carrier.text().strip()
        if not carrier:raise ValueError('先填写需要标注的真实架号')
        return '实物阶段已记录：'+str(self.engine.mark(carrier,self.phase.currentData()))

    def adopt(self):
        job=self.page.selected()
        if self.page.confirm('请核对原任务号、载具、位置和当前阶段；撤料任务还须确认机械臂退出、允许继续搬架。\n接管后等待新观测，不盲重发。确认接管？'):
            self.engine.adopt(job['id'],checked=True,arm_clear=job['kind']=='RETURN')

    def manual(self):
        job=self.page.selected()
        if self.page.confirm('确认已核对任务和实物，将所选任务交人工处理？不取消远端任务，不发送移动。'):
            self.engine.manual(job['id'],checked=True)

    def refresh(self,view):
        value=view['automation'];mode=value.get('mode','off')
        self.status.setText({'off':'监视未启用','observe':'只读监视','auto':'自动联动'}.get(mode,mode)+'｜'+value.get('reason',''))
        rows=value.get('rows',[]);watched=value.get('watched',[]);self.table.setVisible(mode!='off')
        key=json.dumps([rows,watched],sort_keys=True,ensure_ascii=False)
        if self.rendered==key:return
        self.rendered=key;self.table.setRowCount(len(rows)+len(watched))
        for index,item in enumerate(rows+watched):
            position=('工位'+str(item['station'])+('拆垛' if item['position']=='source' else '码垛')) if 'station' in item else '额外监视'
            values=[position,item['carrier'],item['site'],item.get('updated_at',''),{'DELIVERY':'送料','RETURN':'撤料','REGISTERED':'登记','WAIT_RESOURCE':'资源申请'}.get(item.get('action'),'只读'),item.get('wait','仅记录，不触发动作'),item.get('error','')]
            for col,text in enumerate(values):
                item=QTableWidgetItem(text);item.setToolTip(text);self.table.setItem(index,col,item)
        self.table.resizeRowsToContents()
