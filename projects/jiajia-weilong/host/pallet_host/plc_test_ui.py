"""Custom-order controls for the isolated PLC simulation, not the production Host."""
from copy import deepcopy
import json
from pathlib import Path
import re

from PySide6.QtCore import QObject, Signal, QRunnable, QThreadPool, QTimer, Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QCheckBox,QComboBox,QDialog,QDialogButtonBox,QDockWidget,
    QDoubleSpinBox,QFileDialog,QFormLayout,QGroupBox,QHBoxLayout,QLabel,QPlainTextEdit,
    QPushButton,QTableWidget,QTableWidgetItem,QTabWidget,QVBoxLayout,QWidget)

from .plc_test_settings import (TestSettingsStore,default_settings,import_excel,restore_order,
    validate_settings,fit_planning_gripper,fill_test_barcodes,prepare_test)
from .qt_ui import PalletHostWindow


class _JobSignals(QObject):
    success = Signal(object)
    error = Signal(str)
    done = Signal()


class _Job(QRunnable):
    def __init__(self,work):
        super().__init__()
        self.work,self.signals = work,_JobSignals()

    def run(self):
        try:
            self.signals.success.emit(self.work())
        except Exception as error:
            self.signals.error.emit(str(error))
        finally:
            self.signals.done.emit()


PALLET = [('length_mm','托盘长'),('width_mm','托盘宽'),('max_height_mm','最大码垛高度')]
GRIPPER = [('length_mm','规划包络长'),('width_mm','规划包络宽'),('horizontal_clearance_mm','每侧水平余量'),
           ('contact_height_mm','主体距箱顶高度'),('body_height_mm','主体高度')]
TOOL = [('offset_l','第一轴目标偏置'),('offset_w','第二轴目标偏置'),('margin_l','长轴额外总外廓'),
        ('margin_w','宽轴额外总外廓'),('clearance','每侧外廓余量'),('contact_height','主体距箱顶高度'),
        ('body_height','主体高度'),('tolerance_mm','实际尺寸允许偏差'),('min_l','第一轴最小尺寸'),
        ('max_l','第一轴最大尺寸'),('min_w','第二轴最小尺寸'),('max_w','第二轴最大尺寸')]


class TestParametersDialog(QDialog):
    __test__ = False

    def __init__(self,settings,orders,parent=None):
        super().__init__(parent)
        self.draft,self.orders = deepcopy(settings),tuple(orders)
        self.setWindowTitle('PLC测试参数与SKU条码')
        self.resize(940,670)
        self.fields = {}
        layout = QVBoxLayout(self)
        tabs = QTabWidget()
        layout.addWidget(tabs)
        base = QWidget()
        base_layout = QVBoxLayout(base)
        row = QHBoxLayout()
        for area,title,items in [('pallet','托盘尺寸（mm）',PALLET),('gripper','规划夹具包络（mm）',GRIPPER)]:
            box = QGroupBox(title)
            form = QFormLayout(box)
            for key,caption in items:
                form.addRow(caption,self._spin(area,key,settings[area][key]))
            row.addWidget(box)
        base_layout.addLayout(row)
        fit = QPushButton('按当前订单匹配规划包络')
        fit.setToolTip('按当前吸盘映射与订单尺寸计算覆盖全部SKU的包络，不缩小真实工具尺寸或放宽校验')
        fit.clicked.connect(self.fit)
        fit.setEnabled(bool(orders))
        base_layout.addWidget(fit)
        note = QLabel('规划包络用于路径校验；可变吸盘的实际目标在“吸盘尺寸映射”中设置。\n'
                      '参数只应用到下一次测试，已开始的规划及持箱周期保持原配置。时间与节点限制均不设置。')
        note.setWordWrap(True)
        base_layout.addWidget(note)
        base_layout.addStretch()
        tabs.addTab(base,'托盘与规划包络')
        tool = QWidget()
        tool_row = QHBoxLayout(tool)
        for part in (TOOL[:6],TOOL[6:]):
            box = QGroupBox('可变吸盘模型（mm）')
            form = QFormLayout(box)
            if part==TOOL[:6]:
                self.axis = QComboBox()
                self.axis.addItem('LW：第一轴=长，第二轴=宽','LW')
                self.axis.addItem('WL：第一轴=宽，第二轴=长','WL')
                self.axis.setCurrentIndex(0 if settings['tool']['axis_order']=='LW' else 1)
                form.addRow('工具轴映射',self.axis)
            for key,caption in part:
                form.addRow(caption,self._spin('tool',key,settings['tool'][key]))
            tool_row.addWidget(box)
        tabs.addTab(tool,'吸盘尺寸映射')
        codes = QWidget()
        codes_layout = QVBoxLayout(codes)
        hint = QLabel('SKU名称与Excel完全一致。多个合法条码用英文逗号或换行分隔；前导0保留。\n'
                      '“生成虚拟测试条码”只补齐空项，用于本机模拟，不代表真实箱码。')
        hint.setWordWrap(True)
        codes_layout.addWidget(hint)
        self.table = QTableWidget(0,4)
        self.table.setHorizontalHeaderLabels(['SKU','纸箱长×宽×高（mm）','数量','合法条码'])
        self.table.setColumnWidth(0,280)
        self.table.setColumnWidth(1,175)
        self.table.setColumnWidth(2,65)
        self.table.horizontalHeader().setStretchLastSection(True)
        codes_layout.addWidget(self.table)
        generate = QPushButton('生成虚拟测试条码（仅补空项）')
        generate.clicked.connect(self.generate)
        generate.setEnabled(bool(orders))
        codes_layout.addWidget(generate)
        tabs.addTab(codes,'SKU条码')
        self.error = QLabel('')
        self.error.setWordWrap(True)
        layout.addWidget(self.error)
        buttons = QDialogButtonBox(QDialogButtonBox.Save|QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Save).setText('保存设置')
        buttons.button(QDialogButtonBox.Cancel).setText('取消')
        buttons.accepted.connect(self.save)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self._load_codes(settings['materials'])

    def _spin(self,area,key,value):
        field = QDoubleSpinBox()
        field.setDecimals(1)
        field.setRange(-100000 if key in {'offset_l','offset_w'} else 0,100000)
        field.setSuffix(' mm')
        field.setValue(value)
        self.fields[area,key] = field
        return field

    def _load_codes(self,materials):
        specs = {o.order_id:o for o in self.orders}
        skus = list(specs)+sorted(set(materials)-set(specs))
        self.table.setRowCount(len(skus))
        for row,sku in enumerate(skus):
            spec = specs.get(sku)
            values = [sku,'{:g}×{:g}×{:g}'.format(spec.length,spec.width,spec.height) if spec else '已保存目录',
                      str(spec.quantity) if spec else '—']
            for col,text in enumerate(values):
                item = QTableWidgetItem(text)
                item.setToolTip(text)
                item.setFlags(Qt.ItemIsEnabled|Qt.ItemIsSelectable)
                self.table.setItem(row,col,item)
            edit = QPlainTextEdit('\n'.join(materials.get(sku,[])))
            edit.setPlaceholderText('填写箱码，或点击下方生成虚拟码')
            self.table.setCellWidget(row,3,edit)
            self.table.setRowHeight(row,64)

    def value(self):
        data = deepcopy(self.draft)
        for (area,key),widget in self.fields.items():
            data[area][key] = widget.value()
        data['tool']['axis_order'] = self.axis.currentData()
        for row in range(self.table.rowCount()):
            sku = self.table.item(row,0).text()
            data['materials'][sku] = [x.strip() for x in re.split('[,\n]',self.table.cellWidget(row,3).toPlainText()) if x.strip()]
        return data

    def fit(self):
        try:
            result = fit_planning_gripper(self.value(),self.orders)
            for key,value in result['gripper'].items():
                self.fields['gripper',key].setValue(value)
            self.error.setStyleSheet('color:#16803b')
            self.error.setText('已按当前订单和吸盘外廓匹配规划包络；点击保存后用于下次测试。')
        except Exception as error:
            self._error(error)

    def generate(self):
        try:
            data = fill_test_barcodes(self.value(),self.orders)
            for row in range(self.table.rowCount()):
                sku = self.table.item(row,0).text()
                self.table.cellWidget(row,3).setPlainText('\n'.join(data['materials'].get(sku,[])))
            self.error.setStyleSheet('color:#16803b')
            self.error.setText('已补齐空白SKU的虚拟条码；已有条码保持原值。')
        except Exception as error:
            self._error(error)

    def save(self):
        try:
            data = self.value()
            validate_settings(data)
            self.result_settings = data
            self.accept()
        except Exception as error:
            self._error(error)

    def _error(self,error):
        self.error.setStyleSheet('color:#b42318')
        self.error.setText(str(error))


class PlcTestWindow(PalletHostWindow):
    def __init__(self,rig,root,*,settings_path=None,library=None):
        self.rig,self.root = rig,Path(root)
        self.settings_store = TestSettingsStore(settings_path or self.root/'runtime'/'host_plc_workbench'/'settings.json',self.root)
        self.library = Path(library or self.root/'test_data'/'plc_simulation'/'orders')
        self.imported = None
        self._workers = set()
        self.pool = QThreadPool()
        self._scan_signature = None
        self._last_scan_notice = ''
        self._reported_rejection = None
        self._reported_done = None
        self._saved = self.settings_store.store.path.is_file()
        load_error = ''
        try:
            self.settings = self.settings_store.load()
        except Exception as error:
            self.settings = default_settings(self.root)
            load_error = '上次设置读取失败，请检查并保存：'+str(error)
        super().__init__(rig.controller,rig.config)
        self._build_test_controls()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._tick)
        self.timer.start(100)
        if load_error:
            self.message(load_error,True)
        elif self.settings.get('last_order'):
            record = deepcopy(self.settings['last_order'])
            self._work(lambda:restore_order(record),lambda order:self._loaded(order,restored=True),'正在恢复上次订单…')
        else:
            self.message('请导入自己的Excel订单，在“测试参数与条码”中确认参数后开始。')

    def _build_test_controls(self):
        for button in self.findChildren(QPushButton):
            if button.text()=='提前计算下一订单':
                self.start_button = button
                button.setText('开始当前订单测试')
                button.setEnabled(False)
                button.clicked.disconnect()
                button.clicked.connect(self.start_test)
            elif button.text()=='重置订单处理状态':
                button.hide()  # Each explicit trial gets a fresh input snapshot.
        dock = QDockWidget('PLC联动测试准备（仅本机仿真）',self)
        dock.setFeatures(QDockWidget.NoDockWidgetFeatures)
        pane = QWidget()
        page = QVBoxLayout(pane)
        top = QHBoxLayout()
        self.import_button = QPushButton('导入Excel订单')
        self.import_button.clicked.connect(self.choose_order)
        self.parameters_button = QPushButton('测试参数与条码')
        self.parameters_button.clicked.connect(self.edit_settings)
        self.save_button = QPushButton('保存设置')
        self.save_button.clicked.connect(self.save_settings)
        results = QPushButton('打开结果目录')
        results.clicked.connect(lambda:QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.rig.manager.output_directory))))
        for button in [self.import_button,self.parameters_button,self.save_button,results]:
            top.addWidget(button)
        self.order_label = QLabel('尚未导入订单')
        self.order_label.setWordWrap(True)
        top.addWidget(self.order_label,1)
        page.addLayout(top)
        self.parameters_label = QLabel()
        self.parameters_label.setWordWrap(True)
        page.addWidget(self.parameters_label)
        scan = QHBoxLayout()
        self.automatic = QCheckBox('自动正确扫码')
        self.automatic.setChecked(self.settings['automatic_scan'])
        self.automatic.toggled.connect(self.set_automatic)
        scan.addWidget(self.automatic)
        self.other_code = QComboBox()
        self.other_code.setMinimumWidth(280)
        self.other_code.setMaximumWidth(520)
        self.other_code.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.other_code.setMinimumContentsLength(20)
        self.other_code.currentIndexChanged.connect(lambda:self.other_code.setToolTip(self.other_code.currentText()))
        scan.addWidget(self.other_code,1)
        self.scan_buttons = {}
        for title,kind in [('发送正确码','correct'),('模拟所选SKU错码','other'),('模拟读码失败','failed'),('模拟未知码','unknown')]:
            button = QPushButton(title)
            button.setEnabled(False)
            button.clicked.connect(lambda checked=False,k=kind:self.send_scan(k))
            scan.addWidget(button)
            self.scan_buttons[kind] = button
        page.addLayout(scan)
        self.feedback = QLabel('')
        self.feedback.setWordWrap(True)
        page.addWidget(self.feedback)
        tip = QLabel('取消“自动正确扫码”可逐箱停在扫码点；选择其他SKU后模拟错码，拦截后使用工位卡片“重读当前箱”。保存设置不改变当前任务。')
        tip.setWordWrap(True)
        tip.setStyleSheet('color:#667085')
        page.addWidget(tip)
        dock.setWidget(pane)
        self.addDockWidget(Qt.TopDockWidgetArea,dock)
        self._refresh_summary()

    def message(self,text,error=False):
        self.feedback.setStyleSheet('color:'+('#b42318' if error else '#16803b'))
        self.feedback.setText(text)

    def _work(self,work,done,message):
        if self._workers:
            self.message('正在处理上一项操作，请稍候。',True)
            return
        self.message(message)
        job = _Job(work)
        self._workers.add(job)
        self.start_button.setEnabled(False)
        for button in [self.import_button,self.parameters_button,self.save_button]:
            button.setEnabled(False)
        job.signals.success.connect(done,Qt.QueuedConnection)
        job.signals.error.connect(lambda error:self.message(error,True),Qt.QueuedConnection)
        def finished():
            self._workers.discard(job)
            self._tick()
        job.signals.done.connect(finished,Qt.QueuedConnection)
        self.pool.start(job)

    def choose_order(self):
        path,_ = QFileDialog.getOpenFileName(self,'导入PLC联动测试订单','','Excel订单 (*.xlsx)')
        if path:
            self.import_order(path)

    def import_order(self,path):
        self._work(lambda:import_excel(path,self.library),self._loaded,'正在读取并校验Excel…')

    def _loaded(self,order,restored=False):
        self.imported = order
        self.settings['last_order'] = order.record()
        for item in order.orders:
            self.settings['materials'].setdefault(item.order_id,[])
        self._saved = restored
        self._refresh_summary()
        missing = [o.order_id for o in order.orders if not self.settings['materials'].get(o.order_id)]
        self.message('订单已导入；请在“测试参数与条码”中补齐条码，也可生成虚拟测试条码。' if missing
                     else '订单已导入，可确认参数并开始测试。')

    def edit_settings(self):
        dialog = TestParametersDialog(self.snapshot_settings(),self.imported.orders if self.imported else (),self)
        if dialog.exec()==QDialog.DialogCode.Accepted:
            self.settings = dialog.result_settings
            self._saved = False
            self._refresh_summary()
            self.save_settings()

    def snapshot_settings(self):
        data = deepcopy(self.settings)
        data['automatic_scan'] = self.automatic.isChecked()
        data['last_order'] = self.imported.record() if self.imported else data.get('last_order')
        return data

    def save_settings(self):
        data = self.snapshot_settings()
        def save():
            self.settings_store.save(data)
            return data
        def saved(value):
            self._saved = self.snapshot_settings()==value
            self._refresh_summary()
            self.message('设置已保存，下一次打开自动恢复；运行中的任务保持原配置。')
        self._work(save,saved,'正在保存测试设置…')

    def start_test(self):
        if self.imported is None:
            self.message('请先导入Excel订单。',True)
            return
        if not self.rig.idle_for_settings():
            self.message('当前任务尚未结束；可保存下次设置，不能覆盖当前规划或持箱周期。',True)
            return
        data,order = self.snapshot_settings(),self.imported
        def prepare():
            prepared = prepare_test(order,data,self.rig.directory/'tests')
            self.settings_store.save(data)
            return prepared
        def start(prepared):
            try:
                task_id = self.rig.start_prepared(prepared)
                self._saved = self.snapshot_settings()==data
                self._refresh_summary()
                self.message('已开始测试 '+task_id+'；参数和订单已冻结，可通过“打开结果目录”查看输出。')
            except Exception as error:
                self.message(str(error),True)
        self._work(prepare,start,'正在冻结订单与本次参数…')

    def set_automatic(self,enabled):
        self.settings['automatic_scan'] = enabled
        with self.rig._fault_lock:
            self.rig.automatic_scan = enabled
        self._saved = False
        self._refresh_summary()

    def send_scan(self,kind):
        try:
            item = self.other_code.currentData() or {}
            self.rig.queue_scan(kind,**item if kind=='other' else {})
            self.message('已准备下一次扫码：'+dict(correct='正确码',other='所选其他SKU条码',failed='读取失败',unknown='未知条码')[kind])
        except Exception as error:
            self.message(str(error),True)

    def _refresh_summary(self):
        if self.imported:
            name = Path(self.imported.source).name
            self.order_label.setText('订单：{} · {} SKU / {} 箱'.format(name,len(self.imported.orders),sum(o.quantity for o in self.imported.orders)))
            self.order_label.setToolTip(self.imported.source)
        pallet,gripper = self.settings['pallet'],self.settings['gripper']
        self.parameters_label.setText('下次测试：托盘 {:g}×{:g}×{:g} mm · 规划夹具 {:g}×{:g} mm · {}'.format(
            pallet['length_mm'],pallet['width_mm'],pallet['max_height_mm'],gripper['length_mm'],gripper['width_mm'],
            '已保存' if self._saved else '有未保存更改'))

    def _tick(self):
        self.rig.prepare_resources()
        c = self.controller
        with c.lock:
            owner = deepcopy(c.interlock.owner)
            catalog = deepcopy(c.catalog.materials if c.catalog else {})
            ready = c._ready_plc() and all(c.connections.get(k) for k in ['algorithm','vision','robot'])
        active_sku = owner.sku if owner else ''
        signature = (active_sku,json.dumps(catalog,sort_keys=True))
        if signature!=self._scan_signature:
            old = self.other_code.currentData()
            self.other_code.clear()
            for sku,codes in catalog.items():
                if sku!=active_sku:
                    for code in codes:
                        self.other_code.addItem(sku+' · '+code,dict(sku=sku,barcode=code))
            for index in range(self.other_code.count()):
                if self.other_code.itemData(index)==old:
                    self.other_code.setCurrentIndex(index)
            self._scan_signature = signature
        self.start_button.setEnabled(bool(self.imported and ready and not self._workers and self.rig.idle_for_settings()))
        for button in [self.import_button,self.parameters_button,self.save_button]:
            button.setEnabled(not self._workers)
        can_scan = bool(owner and owner.phase in {'vision','arm','picked','scan'})
        if owner and (owner.cycle,owner.attempt)==self.rig._last_emitted:
            can_scan = False
        for kind,button in self.scan_buttons.items():
            button.setEnabled(bool(ready and can_scan and (kind!='other' or self.other_code.count())))
        notice = self.rig.scan_notice
        if notice!=self._last_scan_notice:
            self._last_scan_notice = notice
            if notice.startswith(('所选SKU不是','先前扫码指令已过期')):
                self.automatic.setChecked(False)
                self.message(notice,True)
            elif notice.startswith('已发送'):
                self.message(notice+'；校验结果见工位卡片。')
        rejection = (owner.cycle,owner.attempt) if owner and owner.phase=='scan_rejected' else None
        if rejection and rejection!=self._reported_rejection:
            self._reported_rejection = rejection
            self.message('当前箱扫码已拦截，未计入码放；请点击该工位“重读当前箱”。',True)
        trial = getattr(self.rig,'current_test',None)
        if trial and self.rig.idle_for_settings() and self._reported_done!=trial['task_id']:
            with c.lock:
                job = next((item for item in c.jobs if item.task_id==trial['task_id']),None)
                done = job is not None and job.status=='DONE'
            if done:
                self._reported_done = trial['task_id']
                self.message('当前订单测试已完成；可直接再次开始测试，或导入其他订单。')

    def closeEvent(self,event):
        if self._workers:
            self.message('正在导入或保存，请稍候再关闭。',True)
            event.ignore()
            return
        self.timer.stop()
        super().closeEvent(event)
        if not event.isAccepted():
            self.timer.start(100)
