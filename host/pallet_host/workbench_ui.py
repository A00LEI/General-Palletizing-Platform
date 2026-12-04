"""The normal Host workbench: explicit equipment connections, no simulators."""
from copy import deepcopy
from datetime import datetime
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import time

from PySide6.QtCore import QObject, Signal, QRunnable, QThreadPool, QTimer, Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QApplication,QCheckBox,QComboBox,QDialog,QDialogButtonBox,
    QDoubleSpinBox,QFileDialog,QFormLayout,QGroupBox,QHBoxLayout,QHeaderView,QLabel,QLineEdit,
    QMessageBox,QPlainTextEdit,QPushButton,QScrollArea,QSpinBox,QSplitter,QTabWidget,
    QTableWidget,QTableWidgetItem,QVBoxLayout,QWidget)

from .persistence import JsonStateStore
from .qt_ui import PalletHostWindow
from .plc.service import PlcService
from .plc.config import PlcConfig
from .plc_interlock import ToolModel
from .workbench_network import ManualEndpoint,ObservedTransport,PointRecorder
from .workbench_help import POINT_LABELS,feedback_guide
from .workbench_settings import (defaults,connection_defaults,validate_recipe,validate_connections,
    import_rows,freeze_request,PLANNING_FIELDS,INTEGER_FIELDS,tool_coverage_errors,confirm_active_tool)


class _Signals(QObject):
    success=Signal(object)
    error=Signal(str)
    done=Signal()


class _Job(QRunnable):
    def __init__(self,work):
        super().__init__()
        self.work,self.signals=work,_Signals()

    def run(self):
        try:
            self.signals.success.emit(self.work())
        except Exception as error:
            self.signals.error.emit(str(error))
        finally:
            self.signals.done.emit()


def spin(value,lo=0,hi=100000,integer=False):
    widget=QSpinBox() if integer else QDoubleSpinBox()
    if not integer:
        widget.setDecimals(3)
    widget.setRange(lo,hi)
    widget.setValue(value or 0)
    return widget


class RecipeDialog(QDialog):
    def __init__(self,recipe,parent=None):
        super().__init__(parent)
        self.draft=deepcopy(recipe)
        self.fields={}
        self.field_labels={}
        self.setWindowTitle('完整规划参数与可变吸盘')
        self.resize(850,740)
        layout=QVBoxLayout(self)
        tabs=QTabWidget()
        layout.addWidget(tabs)
        for area,title in [('pallet','托盘与夹具包络'),('settings','算法规划参数'),('tool','可变吸盘模型')]:
            page=QWidget()
            form=QFormLayout(page)
            if area=='pallet':
                mode=QComboBox()
                mode.addItem('固定夹具','fixed')
                mode.addItem('可变距夹具（最小机械外廓）','variable_minimum')
                mode.setCurrentIndex(max(0,mode.findData(recipe['gripper'].get('geometry_mode','fixed'))))
                self.fields['gripper','geometry_mode']=mode
                mode.setToolTip('固定模式填写固定本体；可变距模式填写最小机械外廓，按每箱尺寸形成有效包络。')
                form.addRow('夹具几何模型',mode)
                items=[('pallet','length_mm','托盘长（mm）'),('pallet','width_mm','托盘宽（mm）'),
                    ('pallet','max_height_mm','最大码垛高度（mm）'),
                    ('gripper','length_mm','规划夹具包络长（mm）'),('gripper','width_mm','规划夹具包络宽（mm）'),
                    ('gripper','horizontal_clearance_mm','夹具每侧水平余量（mm）'),
                    ('gripper','contact_height_mm','夹具主体距箱顶高度（mm）'),('gripper','body_height_mm','夹具主体高度（mm）')]
                for section,key,caption in items:
                    self.fields[section,key]=widget=spin(recipe[section][key])
                    self.field_labels[section,key]=label=QLabel(caption)
                    form.addRow(label,widget)
                self.minimum_button=QPushButton('按吸盘模型填入最小机械外廓')
                self.minimum_button.clicked.connect(self.use_minimum_footprint)
                form.addRow(self.minimum_button)
                hint=QLabel('可变距模式：有效长／宽取当前纸箱尺寸与最小机械外廓加余量的较大值。吸盘实际展开须落在该范围内；该预览范围不代表真实伸缩位置。')
                hint.setWordWrap(True)
                form.addRow(hint)
            elif area=='settings':
                for key,caption,lo,hi,_ in PLANNING_FIELDS:
                    self.fields[area,key]=widget=spin(recipe[area][key],lo,hi,key in INTEGER_FIELDS)
                    widget.setToolTip('本次请求显式提交此值；0上限保存为null，不继承服务缺省值。' if 'limit' in key or key=='max_search_nodes' else caption)
                    form.addRow(caption,widget)
                for key,caption,choices in [('compaction_mode','紧凑化策略',['adaptive','deep','off']),
                                            ('search_strategy','搜索策略',['hybrid','legacy'])]:
                    widget=QComboBox()
                    widget.addItems(choices)
                    widget.setCurrentText(recipe[area][key])
                    self.fields[area,key]=widget
                    form.addRow(caption,widget)
                widget=QCheckBox('保存算法诊断指标')
                widget.setChecked(recipe[area]['collect_diagnostics'])
                self.fields[area,'collect_diagnostics']=widget
                form.addRow(widget)
            else:
                names={'offset_l':'第一轴目标偏置','offset_w':'第二轴目标偏置','margin_l':'长轴额外总外廓',
                    'margin_w':'宽轴额外总外廓','clearance':'每侧外廓余量','contact_height':'主体距箱顶高度',
                    'body_height':'主体高度','tolerance_mm':'实际尺寸允许偏差','min_l':'第一轴最小尺寸',
                    'max_l':'第一轴最大尺寸','min_w':'第二轴最小尺寸','max_w':'第二轴最大尺寸'}
                for key,caption in names.items():
                    self.fields[area,key]=widget=spin(recipe[area][key],-10000 if key.startswith('offset') else 0)
                    form.addRow(caption+'（mm）',widget)
                axis=QComboBox()
                axis.addItems(['LW','WL'])
                axis.setCurrentText(recipe[area]['axis_order'])
                self.fields[area,'axis_order']=axis
                form.addRow('轴映射（第一／第二轴）',axis)
                confirmed=QCheckBox('已核对设备实际轴映射、机械行程和外廓')
                confirmed.setChecked(recipe[area]['commissioned'])
                self.fields[area,'commissioned']=confirmed
                form.addRow(confirmed)
            scroll=QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setWidget(page)
            tabs.addTab(scroll,title)
        self.tool_report=QPlainTextEdit()
        self.tool_report.setReadOnly(True)
        self.tool_report.setMaximumHeight(160)
        self.tool_report.setMinimumHeight(100)
        self.tool_report.hide()
        layout.addWidget(self.tool_report)
        self.error=QLabel()
        self.error.setWordWrap(True)
        self.error.setStyleSheet('color:#b42318')
        layout.addWidget(self.error)
        buttons=QDialogButtonBox(QDialogButtonBox.Save|QDialogButtonBox.Cancel)
        self.tool_check_button=buttons.addButton('检查本订单夹具匹配',QDialogButtonBox.ActionRole)
        self.tool_check_button.setToolTip('按当前订单和目标尺寸检查全部SKU，不连接PLC，不保存或修改参数；实际反馈在执行时另行检查。')
        self.tool_check_button.clicked.connect(self.check_tool)
        buttons.accepted.connect(self.save)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.fields['gripper','geometry_mode'].currentIndexChanged.connect(self._mode_changed)
        for widget in self.fields.values():
            signal=widget.toggled if isinstance(widget,QCheckBox) else widget.currentIndexChanged if isinstance(widget,QComboBox) else widget.valueChanged
            signal.connect(self.tool_report.hide)
        self._mode_changed()

    def _mode_changed(self,*_args):
        variable=self.fields['gripper','geometry_mode'].currentData()=='variable_minimum'
        self.field_labels['gripper','length_mm'].setText('夹具最小机械外廓长（mm）' if variable else '规划夹具包络长（mm）')
        self.field_labels['gripper','width_mm'].setText('夹具最小机械外廓宽（mm）' if variable else '规划夹具包络宽（mm）')
        self.minimum_button.setEnabled(variable)

    def use_minimum_footprint(self):
        try:
            data=self.value()
            model=ToolModel(data['tool'],'offline')
            length,width=model.minimum_footprint()
            self.fields['gripper','length_mm'].setValue(length)
            self.fields['gripper','width_mm'].setValue(width)
            self.fields['gripper','horizontal_clearance_mm'].setValue(model.data['clearance']+model.data['tolerance_mm'])
            self.fields['gripper','contact_height_mm'].setValue(model.data['contact_height'])
            self.fields['gripper','body_height_mm'].setValue(model.data['body_height'])
            self.error.setText('已按最小轴行程、外廓增量及反馈容差计算；保存前请核对完整机械外廓。')
        except Exception as error:
            self.error.setText(str(error))

    def check_tool(self):
        try:
            data=self.value()
            validate_recipe(data,require_order=True,use_barcode_catalog=not getattr(self.parent(),'_light',False))
            errors=tool_coverage_errors(data)
            self.tool_report.setPlainText('本次检查快照：按目标尺寸预检，未读取PLC反馈；参数修改后请重新检查。\n\n'+
                ('\n\n'.join(errors) if errors else '本订单全部{}个SKU的目标夹具外廓均在规划包络内。此预检不代表机械已经到位；执行联锁以当前PLC协议为准。'.format(len(data['rows']))))
            self.tool_report.show()
            self.error.clear()
        except ValueError as error:
            self.tool_report.hide()
            self.error.setText(str(error))

    def value(self):
        data=deepcopy(self.draft)
        for (area,key),widget in self.fields.items():
            value=widget.isChecked() if isinstance(widget,QCheckBox) else widget.currentData() if key=='geometry_mode' else widget.currentText() if isinstance(widget,QComboBox) else widget.value()
            if key in {'time_limit_seconds','max_search_nodes'} and value==0:
                value=None
            data[area][key]=value
        return data

    def save(self):
        try:
            validate_recipe(self.value(),use_barcode_catalog=not getattr(self.parent(),'_light',False))
            self.accept()
        except Exception as error:
            self.error.setText(str(error))


class HostWorkbenchWindow(PalletHostWindow):
    def __init__(self,controller,config,*,root,workdir=None,auto_prepare=True):
        self._light=bool(getattr(controller,'light_plc',False))
        self.root=Path(root).resolve()
        self.workdir=Path(workdir or self.root/'runtime/host_workbench').resolve()
        self.recorder=PointRecorder()
        self._jobs=[]
        self._busy=False
        self._trace=[]
        self._connection_details={}
        self._algorithm_message=''
        self._preparing_algorithm=False
        self._plc_connected_requested=False
        self._active_connections=None
        self._active_recipe=None
        self._plc_migrated=False
        self.recipe=defaults()
        from .workbench_settings import light_connection_defaults
        self.connection_settings=light_connection_defaults() if self._light else connection_defaults()
        self.recipe_store=JsonStateStore(self.workdir/'recipe.json')
        self.connection_store=JsonStateStore(self.workdir/'connections.json')
        self._startup_error=''
        try:
            value=self.recipe_store.load()
            if value is not None:
                validate_recipe(value,use_barcode_catalog=not self._light)
                self.recipe=value
            value=self.connection_store.load()
            if value is not None:
                if self._light:
                    from .plc.light import migrate_connections,PROTOCOL
                    self._plc_migrated=value.get('points',{}).get('protocol_version')!=PROTOCOL
                    value=migrate_connections(value)
                validate_connections(value)
                self.connection_settings=value
        except Exception as error:
            self._startup_error=str(error)
        active=controller.active_context
        if not controller.configuration_idle() and active:
            self._active_connections=deepcopy(active['connections'])
            self._active_recipe=deepcopy(active['recipe'])
            self.connection_settings=deepcopy(self._active_connections)
        super().__init__(controller,config)
        self.setWindowTitle('纸箱码垛上位机')
        production=self.takeCentralWidget()
        self.tabs=QTabWidget()
        self.setCentralWidget(self.tabs)
        self.tabs.addTab(self._order_page(),'订单与参数')
        self.tabs.addTab(production,'双工位执行')
        self.tabs.addTab(self._communication_page(),'通讯设置')
        self.tabs.addTab(self._point_page(),'PLC点表与诊断')
        for button in production.findChildren(QPushButton):
            if button.text() in {'提前计算下一订单','重置订单处理状态','重连','PLC重连'}:
                button.hide()
        self._fill_rows()
        if self._light and (self._plc_migrated or getattr(controller,'_plc_configuration_migrated',False)):
            self.order_notice.setText('旧PLC配置已在内存迁移为6项固定16位ASCII，135停用，业务写入已关闭；请核对后保存并显式允许写入。原配置文件未自动覆盖。')
        self._timer=QTimer(self)
        self._timer.timeout.connect(self.refresh_workbench)
        self._timer.start(300)
        if self._startup_error:
            self.order_notice.setText('设置文件读取失败，原文件未覆盖：'+self._startup_error)
            self.start_button.setEnabled(False)
        if auto_prepare:
            QTimer.singleShot(0,self.prepare_algorithm)

    def _build_clients(self):
        self.endpoints={}
        for name,receive in [('vision',self.controller.handle_vision_line),('robot',self.controller.handle_robot_line),('algorithm',self.controller.handle_algorithm_line)]:
            self.endpoints[name]=ManualEndpoint(name,receive,
                lambda n,c,d:self.bridge.connection_event.emit(n,c,d),self.trace)
        self.vision_client=self.endpoints['vision']
        self.robot_client=self.endpoints['robot']
        self.algorithm_client=self.endpoints['algorithm']
        self.clients=list(self.endpoints.values())

    def trace(self,name,direction,text):
        self._trace.append('{} {} {} {}'.format(datetime.now().strftime('%H:%M:%S.%f')[:-3],name,direction,text))
        self._trace=self._trace[-500:]
        self.controller._log('{} {} {}'.format(name,direction,text),'DEBUG')

    def job(self,work,success=lambda _:None):
        if self._busy:
            raise ValueError('正在处理上一项操作，请稍候')
        self._busy=True
        self.refresh_workbench()
        job=_Job(work)
        self._jobs.append(job)
        job.signals.success.connect(success,Qt.QueuedConnection)
        job.signals.error.connect(self.show_error,Qt.QueuedConnection)
        def done():
            self._busy=False
            self._jobs.remove(job)
            self.refresh_workbench()
        job.signals.done.connect(done,Qt.QueuedConnection)
        QThreadPool.globalInstance().start(job)

    def show_error(self,text):
        self.order_notice.setText(str(text))
        if self._preparing_algorithm:
            self._algorithm_message=str(text)
            self._preparing_algorithm=False

    def _on_connection_event(self,name,connected,detail):
        self._connection_details[name]=detail
        super()._on_connection_event(name,connected,detail)

    def _order_page(self):
        page=QWidget()
        layout=QVBoxLayout(page)
        title=QLabel('订单与完整规划参数')
        title.setStyleSheet('font-size:22px;font-weight:600')
        layout.addWidget(title)
        bar=QHBoxLayout()
        self.import_button=QPushButton('导入Excel订单')
        self.import_button.clicked.connect(self.import_excel)
        bar.addWidget(self.import_button)
        for caption,callback in [('添加SKU',self.add_row),('删除选中SKU',self.delete_row),
            ('规划与吸盘参数',self.edit_recipe),('保存订单和设置',self.save_recipe),
            ('导入配方',self.import_recipe),('导出配方',self.export_recipe)]:
            button=QPushButton(caption)
            button.clicked.connect(lambda checked=False,method=callback:self._invoke(method))
            bar.addWidget(button)
        layout.addLayout(bar)
        self.order_name=QLineEdit(self.recipe['order_name'])
        form=QFormLayout()
        form.addRow('订单名称',self.order_name)
        layout.addLayout(form)
        self.order_table=QTableWidget(0,7)
        self.order_table.setHorizontalHeaderLabels(['SKU','长（mm）','宽（mm）','高（mm）','数量','重量（kg）','合法条码（英文逗号分隔）'])
        self.order_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        layout.addWidget(self.order_table,1)
        self.recipe_summary=QLabel()
        self.recipe_summary.setWordWrap(True)
        layout.addWidget(self.recipe_summary)
        self.order_notice=QLabel('先导入订单或添加SKU；设备在“通讯设置”中手动连接。')
        self.order_notice.setWordWrap(True)
        layout.addWidget(self.order_notice)
        buttons=QHBoxLayout()
        self.start_button=QPushButton('开始当前订单规划')
        self.start_button.clicked.connect(lambda:self._invoke(self.start_order))
        buttons.addWidget(self.start_button)
        link=QPushButton('打开联动Viewer')
        link.clicked.connect(lambda:self._invoke(self.open_viewer))
        buttons.addWidget(link)
        result=QPushButton('打开结果与请求目录')
        result.clicked.connect(self.open_results)
        buttons.addWidget(result)
        buttons.addStretch()
        layout.addLayout(buttons)
        return page

    def _fill_rows(self):
        self.order_name.setText(self.recipe['order_name'])
        self.order_table.setRowCount(0)
        for row in self.recipe['rows']:
            self.add_row(row)

    def add_row(self,row=None):
        row=row if isinstance(row,dict) else dict(sku='',length_mm=300,width_mm=200,height_mm=150,quantity=1)
        index=self.order_table.rowCount()
        self.order_table.insertRow(index)
        values=[row[k] for k in ('sku','length_mm','width_mm','height_mm','quantity')]+[row.get('weight_kg',0),','.join(self.recipe['materials'].get(row['sku'],[]))]
        for col,value in enumerate(values):
            self.order_table.setItem(index,col,QTableWidgetItem(str(value)))

    def delete_row(self):
        for row in sorted({i.row() for i in self.order_table.selectedIndexes()},reverse=True):
            self.order_table.removeRow(row)

    def current_recipe(self):
        data=deepcopy(self.recipe)
        data['order_name']=self.order_name.text().strip() or '自定义订单'
        data['rows']=[]
        data['materials']={}
        for row in range(self.order_table.rowCount()):
            text=lambda col:self.order_table.item(row,col).text().strip() if self.order_table.item(row,col) else ''
            item=dict(sku=text(0),length_mm=float(text(1)),width_mm=float(text(2)),height_mm=float(text(3)),quantity=float(text(4)))
            weight = float(text(5) or '0')
            if weight:
                item['weight_kg'] = weight
            data['rows'].append(item)
            data['materials'][item['sku']]=[v.strip() for v in text(6).replace('\n',',').split(',') if v.strip()]
        validate_recipe(data,use_barcode_catalog=not self._light)
        return data

    def import_excel(self):
        path,_=QFileDialog.getOpenFileName(self,'导入订单','','Excel订单 (*.xlsx)')
        if path:
            self.job(lambda:import_rows(path),lambda rows:self._imported(rows,Path(path).stem))

    def _imported(self,rows,name):
        self.recipe['rows']=rows
        self.recipe['order_name']=name
        self._fill_rows()
        self.order_notice.setText('已导入{}个SKU；填写箱码后保存，原Excel未修改。'.format(len(rows)))

    def edit_recipe(self):
        dialog=RecipeDialog(self.current_recipe(),self)
        if dialog.exec()==QDialog.Accepted:
            self.recipe=dialog.value()
            self.save_recipe()

    def save_recipe(self):
        if self._startup_error:
            raise ValueError('已有设置损坏，请先备份并修复该文件：'+self._startup_error)
        data=self.current_recipe()
        def saved(_):
            self.recipe=data
            self.order_notice.setText('订单、完整规划参数及条码已保存；当前任务使用原快照。')
        self.job(lambda:self.recipe_store.save(data),saved)

    def import_recipe(self):
        path,_=QFileDialog.getOpenFileName(self,'导入Host配方','','JSON (*.json)')
        if path:
            def read():
                value=json.loads(Path(path).read_text(encoding='utf-8-sig'))
                validate_recipe(value,use_barcode_catalog=not self._light)
                return value
            def loaded(value):
                self.recipe=value
                self._fill_rows()
                self.order_notice.setText('配方已载入；点击保存后跨次启动保留。')
            self.job(read,loaded)

    def export_recipe(self):
        data=self.current_recipe()
        path,_=QFileDialog.getSaveFileName(self,'导出Host配方',str(self.workdir/'recipe_export.json'),'JSON (*.json)')
        if path:
            self.job(lambda:JsonStateStore(Path(path)).save(data),lambda _:self.order_notice.setText('配方已导出'))

    def start_order(self):
        if not self.controller.configuration_idle():
            raise ValueError('请先完成当前订单及资源清理，再开始下一次测试')
        if not self.controller.connections.get('algorithm'):
            raise ValueError('算法未连接，请在通讯设置中准备算法服务')
        data=self.current_recipe()
        communication=self.connections_value()
        for name,endpoint in self.endpoints.items():
            if endpoint.connected and endpoint.options!=communication[name]:
                raise ValueError('已连接的{}仍使用旧通讯设置，请先恢复界面设置或断开后重新连接。'.format(name))
        if self.controller.plc_service and self.controller.plc_config and self.controller.plc_config.fingerprint!=validate_connections(communication).fingerprint:
            raise ValueError('PLC仍使用旧点表／通讯设置，请先恢复设置或断开后重新连接。')
        catalog,tool=validate_recipe(data,require_order=True,require_codes=not self._light,use_barcode_catalog=not self._light)
        if self.controller.plc_config and self.controller.plc_config.write_enabled:
            self._check_plc_recipe(self.controller.plc_config,data)
        def prepare():
            request_directory = ('data/host/requests' if getattr(sys, 'frozen', False)
                                 else 'test_data/host_workbench/requests')
            frozen=freeze_request(data,self.root/request_directory,use_barcode_catalog=not self._light)
            self.recipe_store.save(data)
            return frozen
        def prepared(value):
            try:
                self.recipe=data
                self._active_recipe=deepcopy(data)
                self._active_connections=deepcopy(communication)
                self.controller.active_context=dict(recipe=deepcopy(data),connections=deepcopy(self._active_connections))
                self.controller.set_recipe_request(value,catalog,tool)
                self.controller.request_new_order()
                self.order_notice.setText('已提交当前订单和全部参数；计算完成后请到“双工位执行”确认现场资源。')
                self.tabs.setCurrentIndex(1)
            except Exception as error:
                self.show_error(str(error))
        self.job(prepare,prepared)

    def _communication_page(self):
        page=QWidget()
        layout=QVBoxLayout(page)
        layout.addWidget(QLabel('机器人／视觉使用TCP服务端通讯助手；PLC使用Modbus TCP服务端。Host均为客户端。'))
        self.connection_fields={}
        self.connection_states={}
        for name,title in [('algorithm','算法服务'),('robot','机器人'),('vision','视觉'),('plc','PLC / Modbus TCP')]:
            box=QGroupBox(title)
            form=QHBoxLayout(box)
            options=self.connection_settings[name]
            host=QLineEdit(options['host'])
            port=spin(options['port'],1,65535,True)
            self.connection_fields[name]=dict(host=host,port=port)
            form.addWidget(QLabel('IP'))
            form.addWidget(host)
            form.addWidget(QLabel('端口'))
            form.addWidget(port)
            if name!='plc':
                for key,caption in [('send_terminator','发送结束符'),('receive_terminator','接收结束符')]:
                    edit=QLineEdit(options[key].replace('\r','\\r').replace('\n','\\n'))
                    edit.setMaximumWidth(90)
                    edit.setToolTip('支持\\r、\\n；空白保持现有无结束符模式。')
                    self.connection_fields[name][key]=edit
                    form.addWidget(QLabel(caption))
                    form.addWidget(edit)
                check=QCheckBox('自动重连')
                check.setChecked(options['reconnect'])
                self.connection_fields[name]['reconnect']=check
                form.addWidget(check)
            else:
                unit=spin(options['unit_id'],1,247,True)
                write=QCheckBox('允许业务写入')
                write.setChecked(options['write_enabled'])
                self.connection_fields[name].update(unit_id=unit,write_enabled=write)
                form.addWidget(QLabel('Unit ID'))
                form.addWidget(unit)
                form.addWidget(write)
            state=QLabel('未连接')
            self.connection_states[name]=state
            form.addWidget(state,1)
            connect=QPushButton('准备并连接' if name=='algorithm' else '连接')
            connect.clicked.connect(lambda checked=False,n=name:self._invoke(self.prepare_algorithm) if n=='algorithm' else self._invoke(self.connect_endpoint,n))
            form.addWidget(connect)
            stop=QPushButton('断开')
            stop.clicked.connect(lambda checked=False,n=name:self._invoke(self.disconnect_endpoint,n))
            form.addWidget(stop)
            layout.addWidget(box)
        self.plc_connection_detail=QLabel('PLC尚未连接；可先只读查看，不会写入设备。')
        self.plc_connection_detail.setWordWrap(True)
        layout.addWidget(self.plc_connection_detail)
        timings=QGroupBox('PLC时序（秒）')
        row=QHBoxLayout(timings)
        timing_fields=[('poll_seconds','轮询'),('response_seconds','响应'),('stale_seconds','读值过期')]
        if not self._light:
            timing_fields += [('heartbeat_seconds','Host心跳'),('command_seconds','命令超时'),('phase_seconds','执行阶段超时')]
        for key,caption in timing_fields:
            widget=spin(self.connection_settings['plc'][key],.01,3600)
            self.connection_fields['plc'][key]=widget
            row.addWidget(QLabel(caption))
            row.addWidget(widget)
        layout.addWidget(timings)
        save=QPushButton('保存通讯和点表设置（连接时应用）')
        save.clicked.connect(lambda:self._invoke(self.save_connections))
        layout.addWidget(save)
        self.wait_label=QLabel('尚未执行订单')
        self.wait_label.setWordWrap(True)
        self.wait_label.setStyleSheet('background:#eef4ff;padding:12px')
        layout.addWidget(self.wait_label)
        self.wire_log=QPlainTextEdit()
        self.wire_log.setReadOnly(True)
        self.wire_log.setPlaceholderText('实际TCP收发记录；PLC读写值见点表页。')
        layout.addWidget(self.wire_log,1)
        return page

    def _point_page(self):
        page=QWidget()
        layout=QVBoxLayout(page)
        note=QLabel('以下为暂拟对接点表，地址是PDU零起始偏移；40001通常对应偏移0。修改在断开且无任务时应用。\n'
            'Host→PLC由业务流程写入；PLC→Host请在外部Modbus服务端修改。最近值过期时不会当作有效反馈。')
        note.setWordWrap(True)
        layout.addWidget(note)
        self.point_connection_detail=QLabel('PLC尚未连接')
        self.point_connection_detail.setWordWrap(True)
        layout.addWidget(self.point_connection_detail)
        options=QHBoxLayout()
        self.map_fields={}
        mapping=self.connection_settings['points']
        choices_list=[('encoding','条码编码',['ascii'] if self._light else ['ascii','utf-8','gb18030'])]
        if self._light:
            from .plc.data_layout import DATA_FORMATS,format_name
            widget=QComboBox()
            widget.addItems(list(DATA_FORMATS))
            widget.setCurrentText(format_name(mapping))
            widget.setToolTip('32位数值的字节排列。ABCD=原big/big，CDAB=big/little，BADC=little/big，DCBA=little/little；兼容原配置。')
            self.map_fields['data_format']=widget
            options.addWidget(QLabel('数值排列（32位）'))
            options.addWidget(widget)
        else:
            choices_list=[('byte_order','字节序',['big','little']),('word_order','字序',['big','little'])]+choices_list
        for key,title,choices in choices_list:
            widget=QComboBox()
            widget.addItems(choices)
            widget.setCurrentText(mapping[key])
            self.map_fields[key]=widget
            options.addWidget(QLabel(title))
            options.addWidget(widget)
        scale=spin(mapping['dimension_scale'],.001,10000)
        self.map_fields['dimension_scale']=scale
        options.addWidget(QLabel('尺寸缩放倍率'))
        options.addWidget(scale)
        layout.addLayout(options)
        self.point_names=list(mapping['points'])
        self.point_table=QTableWidget(len(self.point_names),10)
        self.point_table.setHorizontalHeaderLabels(['信息名称','方向','区域','地址(0起)','类型','数量','位号(空=整值)','最近值','更新时间','状态'])
        self.point_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        self.point_table.horizontalHeader().setSectionResizeMode(7,QHeaderView.Stretch)
        for row,name in enumerate(self.point_names):
            point=mapping['points'][name]
            from .plc.light import LABELS
            values=[(LABELS if self._light else POINT_LABELS).get(name,name)+' ('+name+')','PLC→Host' if point['direction']=='read' else 'Host→PLC',point['area'],str(point['address']),
                    point['kind'],str(point['count']),str(point.get('bit','')),'—','—','未读取']
            for col,value in enumerate(values):
                item=QTableWidgetItem(value)
                if col not in {2,3,5,6}:
                    item.setFlags(Qt.ItemIsEnabled|Qt.ItemIsSelectable)
                self.point_table.setItem(row,col,item)
        self.point_table.setColumnWidth(0,290)
        self.point_table.horizontalHeader().setSectionResizeMode(0,QHeaderView.Interactive)
        self.point_table.setColumnWidth(9,230)
        self.point_table.horizontalHeader().setSectionResizeMode(9,QHeaderView.Interactive)
        layout.addWidget(self.point_table,1)
        bar=QHBoxLayout()
        for caption,callback in [('保存点表',self.save_connections),('导出点表',self.export_points),
            ('导入点表',self.import_points),('当前步骤填写示例',self.show_feedback_guide),('复制当前联调上下文',self.copy_context)]:
            button=QPushButton(caption)
            button.clicked.connect(lambda checked=False,method=callback:self._invoke(method))
            bar.addWidget(button)
        layout.addLayout(bar)
        self.point_notice=QLabel('没有设备连接；不自动写入状态，不提供强制放行。')
        self.point_notice.setWordWrap(True)
        layout.addWidget(self.point_notice)
        return page

    def connections_value(self):
        value=deepcopy(self.connection_settings)
        for name,fields in self.connection_fields.items():
            for key,widget in fields.items():
                v=widget.isChecked() if isinstance(widget,QCheckBox) else widget.text().strip() if isinstance(widget,QLineEdit) else widget.value()
                if key.endswith('terminator'):
                    v=v.replace('\\r','\r').replace('\\n','\n')
                value[name][key]=v
        for key,widget in self.map_fields.items():
            if key=='data_format':
                from .plc.data_layout import apply_format
                apply_format(value['points'],widget.currentText())
            else:
                value['points'][key]=widget.currentText() if isinstance(widget,QComboBox) else widget.value()
        for row,name in enumerate(self.point_names):
            item=value['points']['points'][name]
            item.update(area=self.point_table.item(row,2).text().strip(),address=int(self.point_table.item(row,3).text()),
                        count=int(self.point_table.item(row,5).text()))
            bit=self.point_table.item(row,6).text().strip()
            item.pop('bit',None)
            if bit:
                item['bit']=int(bit)
        validate_connections(value)
        return value

    def save_connections(self):
        if self._startup_error:
            raise ValueError('设置损坏，原文件未覆盖：'+self._startup_error)
        data=self.connections_value()
        self.job(lambda:self.connection_store.save(data),lambda _:self._connections_saved(data))

    def _connections_saved(self,data):
        self.connection_settings=data
        self.order_notice.setText('通讯与点表已保存；当前连接保持原配置，下次连接时应用。')
        self.point_notice.setText('设置已保存。当前任务和连接不热替换。')

    def _check_plc_recipe(self,config,recipe):
        catalog,_=validate_recipe(recipe,require_order=True,require_codes=True)
        ToolModel(recipe['tool'],'site')
        if catalog:
            for codes in catalog.materials.values():
                for code in codes:
                    if len(code.encode(config.encoding))>config.points['barcode'].count*2:
                        raise ValueError('条码超出PLC配置容量')

    def connect_endpoint(self,name):
        if self._busy:
            raise ValueError('后台操作尚未结束')
        data=self.connections_value()
        active=not self.controller.configuration_idle()
        if active and self._active_connections is not None and data!=self._active_connections:
            compare=deepcopy(data)
            compare['plc']['write_enabled']=self._active_connections['plc']['write_enabled']
            enabling=(name=='plc' and not self.controller.interlock.owner and data['plc']['write_enabled']
                and not self._active_connections['plc']['write_enabled'] and compare==self._active_connections)
            if not enabling:
                raise ValueError('当前订单未结束；请保持本次冻结的通讯与点表设置，修改保存仅用于下次')
        if name=='plc':
            config=validate_connections(data)
            if config.write_enabled:
                recipe=self._active_recipe if active and self._active_recipe else self.current_recipe()
                if active and not recipe['tool'].get('commissioned'):
                    values=self.controller._plc_status.get('values',{})
                    cycle_active=bool(self.controller.interlock.owner or values.get('cycle_active') or
                        any(s.pending_pick or s.inflight_index is not None for s in self.controller.stations.values()))
                    recipe=confirm_active_tool(recipe,self.current_recipe(),cycle_active=cycle_active)
                self._check_plc_recipe(config,recipe)
                catalog,tool=validate_recipe(recipe,require_order=True,require_codes=True)
                self.controller.catalog,self.controller.tool=catalog,tool
                if active:
                    self._active_recipe=deepcopy(recipe)
                    self.controller.active_context['recipe']=deepcopy(recipe)
            if active and self._active_connections is not None:
                self._active_connections=deepcopy(data)
                self.controller.active_context['connections']=deepcopy(data)
                with self.controller.lock:
                    self.controller._save_and_emit_locked()
            def connect():
                self.controller.replace_plc(config)
                self.recorder=PointRecorder()
                self.controller.plc_service=PlcService(config,self.controller.interlock.session,self.controller.handle_plc_status,
                    transport_factory=lambda c:ObservedTransport(c,self.recorder),auto_reconnect=False,
                    monitor_unready=not config.write_enabled)
                self.controller._plc_manual_enabled=True
                self.controller.start_plc()
            self.job(connect,lambda _:self.point_notice.setText('PLC连接已启动；TCP连接不等于会话或设备就绪。'))
        else:
            self.job(lambda:self.endpoints[name].connect(data[name]))

    def disconnect_endpoint(self,name):
        # Explicitly stopping a connection during a cycle goes through existing loss/recovery handling.
        if name=='plc':
            self.job(self.controller.disconnect_plc)
        else:
            self.job(self.endpoints[name].stop)

    def prepare_algorithm(self):
        if self._busy:
            return
        data=self.connections_value()['algorithm']
        if not self.controller.configuration_idle() and self._active_connections is not None and data!=self._active_connections['algorithm']:
            raise ValueError('当前任务未结束，不能切换算法服务地址。')
        def prepare():
            if data['host'] not in {'127.0.0.1','localhost'} or data['port']!=9000:
                message='自定义算法地址：仅连接，不启动或替换服务'
            else:
                if getattr(sys, 'frozen', False):
                    import service_control as module
                    from palletizing_runtime import service_config
                    config = service_config()
                else:
                    path=self.root/'deployment/service_control.py'
                    spec=importlib.util.spec_from_file_location('_host_service_control',path)
                    module=importlib.util.module_from_spec(spec)
                    spec.loader.exec_module(module)
                    shared=self.root/'test_data/integration/service_config.json'
                    config = shared if shared.is_file() else self.root/'algorithm/service_config.json'
                module.perform('start',config)
                message='算法服务已核验'
            self.endpoints['algorithm'].connect(data)
            return message
        self.connection_states['algorithm'].setText('正在准备…')
        self._preparing_algorithm=True
        self._algorithm_message='正在准备…'
        def prepared(message):
            self._preparing_algorithm=False
            self._algorithm_message=message
            self.connection_states['algorithm'].setText(message)
        self.job(prepare,prepared)

    def export_points(self):
        value=self.connections_value()['points']
        path,_=QFileDialog.getSaveFileName(self,'导出点表',str(self.workdir/'plc_points.json'),'JSON (*.json)')
        if path:
            self.job(lambda:JsonStateStore(Path(path)).save(value))

    def import_points(self):
        path,_=QFileDialog.getOpenFileName(self,'导入点表','','JSON (*.json)')
        if path:
            # Capture widgets on the GUI thread before any file work.
            options=deepcopy(self.connections_value()['plc'])
            def load():
                value=json.loads(Path(path).read_text(encoding='utf-8-sig'))
                if self._light:
                    from .plc.light import LightConfig,migrate_point_map
                    value=migrate_point_map(value)
                    LightConfig.parse(options,value)
                else:
                    PlcConfig.parse(dict(options,mode='site'),value)
                return value
            def loaded(value):
                for key,widget in self.map_fields.items():
                    if key=='data_format':
                        from .plc.data_layout import format_name
                        widget.setCurrentText(format_name(value))
                    else:
                        widget.setCurrentText(value[key]) if isinstance(widget,QComboBox) else widget.setValue(value[key])
                for row,name in enumerate(self.point_names):
                    point=value['points'][name]
                    for col,key in [(2,'area'),(3,'address'),(5,'count'),(6,'bit')]:
                        self.point_table.item(row,col).setText(str(point.get(key,'')))
                self.point_notice.setText('点表已载入，保存后下次连接生效。')
                if self._light:
                    self.connection_fields['plc']['write_enabled'].setChecked(False)
                    self.point_notice.setText('6项点表已载入，135停用、固定16位ASCII；写入开关已关闭，请核对后保存并显式启用。')
            self.job(load,loaded)

    def copy_context(self):
        view=self.controller.plc_view()
        values=view.get('values',{})
        context=dict(host_session=view.get('session'),owner=view.get('owner'),
            last_plc_values=values,notice='仅供外部工具参考；Host没有代写PLC状态。快照按奇数更新、偶数提交，心跳持续变化。')
        QApplication.clipboard().setText(json.dumps(context,ensure_ascii=False,indent=2))
        self.point_notice.setText('已复制当前会话／周期／扫码尝试及反馈，供外部工具填写对应字段。')

    def show_feedback_guide(self):
        config=self.controller.plc_config or validate_connections(self.connections_value())
        text=feedback_guide(self.controller.plc_view(),config,self.controller.catalog,self.recorder.snapshot())
        dialog=QDialog(self)
        dialog.setWindowTitle('当前步骤反馈填写示例（只读）')
        dialog.resize(1080,680)
        layout=QVBoxLayout(dialog)
        content=QPlainTextEdit(text)
        content.setReadOnly(True)
        layout.addWidget(content)
        copy=QPushButton('复制全部示例')
        copy.clicked.connect(lambda:QApplication.clipboard().setText(text))
        layout.addWidget(copy)
        dialog.exec()

    def open_viewer(self):
        path=self.controller._viewer_status_store.path
        if getattr(sys, 'frozen', False):
            entry = self.root/'apps/viewer/PalletViewer.exe'
            if not entry.is_file():
                raise ValueError('当前目录未包含Viewer组件。')
            subprocess.Popen([str(entry),'--host-status',str(path),'--follow-host'],
                             cwd=str(self.root),creationflags=subprocess.CREATE_NO_WINDOW)
            self.order_notice.setText('已请求Viewer绑定本Host。')
            return
        entry=self.root/'viewer/run_viewer.py'
        if not entry.is_file():
            raise ValueError('当前仅部署Host，未找到独立Viewer入口。请先安装Viewer组件。')
        candidates=[self.root/'.runtime/Scripts/pythonw.exe',self.root/'.venv/Scripts/pythonw.exe',Path(sys.executable).with_name('pythonw.exe')]
        python=next((p for p in candidates if p.is_file()),Path(sys.executable))
        command=[str(python),str(entry),
                 '--host-status',str(path),'--follow-host']
        subprocess.Popen(command,cwd=str(self.root),creationflags=subprocess.CREATE_NO_WINDOW)
        self.order_notice.setText('已请求Viewer绑定本Host；若正在独立规划，Viewer会拒绝切换并显示原因。')

    def open_results(self):
        paths=[j.result_path for j in self.controller.jobs if j.result_path]
        fallback = 'data/host/requests' if getattr(sys, 'frozen', False) else 'test_data/host_workbench/requests'
        target=Path(paths[-1]).parent if paths else self.root/fallback
        target.mkdir(parents=True,exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(target)))

    def refresh_workbench(self):
        if not hasattr(self,'start_button'):
            return
        idle=self.controller.configuration_idle()
        self.start_button.setEnabled(not self._busy and not self._startup_error and idle and bool(self.controller.connections.get('algorithm')))
        self.import_button.setEnabled(not self._busy)
        p,g,s=self.recipe['pallet'],self.recipe['gripper'],self.recipe['settings']
        self.recipe_summary.setText('待提交配方：托盘 {:g}×{:g}×{:g} mm；间隙 {:g}；支撑 {:.0%}；过渡高度／水平 {:g}／{:g}；夹具 {:g}×{:g}。\n运行中的订单使用冻结快照。'.format(
            p['length_mm'],p['width_mm'],p['max_height_mm'],s['box_gap'],s['support_ratio'],s['transition_height_factor'],s['transition_horizontal_factor'],g['length_mm'],g['width_mm']))
        for name,endpoint in self.endpoints.items():
            message='已连接' if endpoint.connected else self._algorithm_message if name=='algorithm' and self._algorithm_message else '未连接'
            self.connection_states[name].setText(message)
            self.connection_states[name].setToolTip(self._connection_details.get(name,''))
        view=self.controller.plc_view()
        self.connection_states['plc'].setText('业务就绪' if view['ready'] else '只读已连接' if view['connected'] and view['read_only'] else '已连接，等待握手' if view['connected'] else '未连接')
        self.connection_states['plc'].setToolTip(view.get('error',''))
        error=view.get('error','')
        if view['connected'] and view['read_only']:
            detail='Modbus读取正常；只读监视，不执行任何写入。'+('业务未就绪：'+error if error else '启用执行还需完整业务握手。')
        elif view['connected']:
            detail='PLC业务就绪。' if view['ready'] else 'Modbus读取正常；等待PLC接受Host会话及业务握手。'
        else:
            detail='PLC未连接：'+(error or '请检查服务端、IP、端口和点表后手动连接。')
        self.plc_connection_detail.setText(detail)
        self.point_connection_detail.setText(detail)
        owner=view.get('owner') or {}
        messages=dict(gripper='等待PLC确认吸盘调整完成及实际尺寸',vision='等待视觉返回抓取位姿与尺寸',
            arm='等待PLC确认本箱准备完成',picked='等待机器人PICKED和PLC picked_cycle',scan='等待PLC提交本箱扫码结果',
            permit='等待PLC消费本箱放行许可',placed='等待机器人PLACED与PLC码放／空手／停稳反馈',
            finish='等待PLC结束本箱周期',scan_rejected='扫码已拦截；保留当前箱，核对后点击重读当前箱',
            reject_pending='等待PLC拒绝确认',rescan='等待PLC准备新扫码尝试',recovery='需要人工核对后恢复')
        self.wait_label.setText('当前工位{} · SKU {} · 周期{} · 尝试{}\n{}\n{}'.format(owner.get('station','—'),owner.get('sku','—'),
            owner.get('cycle','—'),owner.get('attempt','—'),messages.get(owner.get('phase'),'等待订单、资源或设备就绪'),view.get('error','')))
        latest=self.recorder.snapshot()
        stale=not view['connected']
        age=self.controller.plc_config.stale_seconds if self.controller.plc_config else 5
        for row,name in enumerate(self.point_names):
            item=latest.get(name)
            if item:
                last=item.get('last_write')
                state=item['state']
                if last:
                    state+='；最近{} @{}'.format(last['state'],last['time'])
                for col,text in [(7,str(item['value'])),(8,item['time']),
                    (9,'过期（上次值）' if stale or time.monotonic()-item['at']>age else state)]:
                    if self.point_table.item(row,col).text()!=text:
                        self.point_table.item(row,col).setText(text)
        self.wire_log.setPlainText('\n'.join(self._trace[-100:]))
        self.wire_log.verticalScrollBar().setValue(self.wire_log.verticalScrollBar().maximum())

    def closeEvent(self,event):
        if self._busy:
            self.order_notice.setText('后台操作尚未结束，请稍候再关闭。')
            event.ignore()
            return
        super().closeEvent(event)
        if event.isAccepted():
            self._timer.stop()
