from __future__ import annotations

from html import escape
from typing import Any, Dict

from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QComboBox,
    QFormLayout,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QProgressBar,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from .async_controller import AsyncMasterController
import json
from .network import ReconnectingLineClient


class _UiBridge(QObject):
    controller_event = Signal(str, object)
    connection_event = Signal(str, bool, str)


class PalletHostWindow(QMainWindow):
    """不依赖三维组件的PySide6双工位生产界面。"""

    def __init__(
        self,
        controller: AsyncMasterController,
        config: Dict[str, Any],
    ) -> None:
        super().__init__()
        self.controller = controller
        self.config = config
        self.bridge = _UiBridge(self)
        self.bridge.controller_event.connect(self._on_controller_event)
        self.bridge.connection_event.connect(self._on_connection_event)
        self.connection_labels: Dict[str, QLabel] = {}
        self.station_widgets: Dict[int, Dict[str, Any]] = {}
        self._log_events: list[Dict[str, Any]] = []
        self._log_buffer_limit = max(100, int(config.get("ui_log_buffer_limit", 2000)))
        title = str(config.get("application", {}).get("window_title", "纸箱码垛工作台"))
        self.setWindowTitle(title)
        self.resize(1440, 900)
        self._build_ui()
        self._build_clients()
        controller.subscribe(
            lambda event_type, payload: self.bridge.controller_event.emit(event_type, payload)
        )
        controller.set_senders(
            self.vision_client.send,
            self.robot_client.send,
            self.algorithm_client.send,
        )
        self._render_snapshot(controller.snapshot())
        for client in self.clients:
            client.start()
        if hasattr(controller, 'start_plc'):
            controller.start_plc()

    def _build_clients(self) -> None:
        common = str(self.config.get("tcp_protocol", {}).get("message_terminator", ""))

        def create(name: str, callback: Any) -> ReconnectingLineClient:
            key = "pallet_algorithm" if name == "algorithm" else name
            item = self.config.get(key, {})
            if item.get('enabled',True) is not True:
                bridge = self.bridge
                class DisabledClient:
                    def start(self):
                        bridge.connection_event.emit(name,False,'此配置未启用该连接')
                    def stop(self):
                        pass
                    def reconnect(self):
                        self.start()
                    def send(self, _line):
                        return False
                return DisabledClient()
            default_port = {"vision": 9101, "robot": 9102, "algorithm": 9000}[name]
            return ReconnectingLineClient(
                name,
                str(item.get("host", "127.0.0.1")),
                int(item.get("port", default_port)),
                callback,
                lambda source, connected, detail: self.bridge.connection_event.emit(
                    source, connected, detail
                ),
                float(item.get("reconnect_seconds", 2.0)),
                message_terminator=common,
                send_terminator=str(item.get("send_terminator", common)),
                receive_terminator=str(item.get("receive_terminator", common)),
            )

        self.vision_client = create("vision", self.controller.handle_vision_line)
        self.robot_client = create("robot", self.controller.handle_robot_line)
        self.algorithm_client = create("algorithm", self.controller.handle_algorithm_line)
        self.clients = [self.vision_client, self.robot_client, self.algorithm_client]

    def _build_ui(self) -> None:
        root = QWidget(self)
        self.setCentralWidget(root)
        page = QVBoxLayout(root)
        header = QHBoxLayout()
        title = QLabel("纸箱码垛生产控制")
        title.setStyleSheet("font-size:22px;font-weight:700")
        header.addWidget(title)
        for name, caption in (("vision", "视觉"), ("robot", "机器人"), ("algorithm", "算法")):
            label = QLabel("● {} 断开".format(caption))
            label.setStyleSheet("color:#8a8f98;padding:6px")
            self.connection_labels[name] = label
            header.addWidget(label)
        header.addStretch(1)
        self.station_choice = QComboBox()
        self.station_choice.addItems(["优先工位1", "优先工位2"])
        self.station_choice.currentIndexChanged.connect(
            lambda index: self._invoke(self.controller.set_preferred_station, index + 1)
        )
        header.addWidget(self.station_choice)
        new_order = QPushButton("提前计算下一订单")
        new_order.clicked.connect(lambda: self._invoke(self.controller.request_new_order))
        header.addWidget(new_order)
        cancel = QPushButton("取消计算")
        cancel.clicked.connect(lambda: self._invoke(self.controller.cancel_current_plan))
        header.addWidget(cancel)
        reconnect = QPushButton("重连")
        reconnect.clicked.connect(lambda: [client.reconnect() for client in self.clients])
        header.addWidget(reconnect)
        reset_orders = QPushButton("重置订单处理状态")
        reset_orders.setToolTip("保留Excel、历史任务和结果文件，使目录中的已处理订单可再次计算")
        reset_orders.clicked.connect(self._reset_order_processing_state)
        header.addWidget(reset_orders)
        clear = QPushButton("清空状态")
        clear.clicked.connect(self._clear_state)
        header.addWidget(clear)
        page.addLayout(header)

        plc_row = QHBoxLayout()
        self.plc_status_label = QLabel('PLC未启用（旧流程，不具备本轮扫码联锁）')
        self.plc_status_label.setWordWrap(True)
        self.gripper_status_label = QLabel('共用夹具：—')
        self.gripper_status_label.setWordWrap(True)
        plc_row.addWidget(self.plc_status_label, 2)
        plc_row.addWidget(self.gripper_status_label, 2)
        plc_reconnect = QPushButton('PLC重连')
        plc_reconnect.setEnabled(hasattr(self.controller,'reconnect_plc'))
        plc_reconnect.clicked.connect(lambda: self._invoke(self.controller.reconnect_plc))
        plc_row.addWidget(plc_reconnect)
        plc_details = QPushButton('PLC诊断详情')
        plc_details.clicked.connect(self._show_plc_details)
        plc_row.addWidget(plc_details)
        page.addLayout(plc_row)

        split = QSplitter()
        production = QWidget()
        production_layout = QVBoxLayout(production)
        cards = QHBoxLayout()
        for station_id in (1, 2):
            cards.addWidget(self._station_card(station_id))
        production_layout.addLayout(cards)
        self.jobs = QTableWidget(0, 5)
        self.jobs.setHorizontalHeaderLabels(["任务", "工位", "状态", "订单", "结果/错误"])
        self.jobs.horizontalHeader().setStretchLastSection(True)
        production_layout.addWidget(self.jobs)
        split.addWidget(production)
        log_panel = QWidget()
        log_layout = QVBoxLayout(log_panel)
        log_header = QHBoxLayout()
        log_header.addWidget(QLabel("运行日志"))
        log_header.addStretch(1)
        log_header.addWidget(QLabel("显示范围"))
        self.log_scope = QComboBox()
        self.log_scope.addItem("用户日志", "USER")
        self.log_scope.addItem("调试日志", "DEBUG")
        self.log_scope.setToolTip("用户日志显示拍照、视觉反馈、机器人任务与回执；调试日志另含算法原始数据等详细信息")
        self.log_scope.currentIndexChanged.connect(self._render_log_events)
        log_header.addWidget(self.log_scope)
        self.clear_log_button = QPushButton("清空日志")
        self.clear_log_button.setToolTip("清空运行日志的显示和缓存；保留磁盘日志，不改变订单、工位和设备连接")
        self.clear_log_button.clicked.connect(self._clear_log_events)
        log_header.addWidget(self.clear_log_button)
        log_layout.addLayout(log_header)
        self.activity = QTextEdit()
        self.activity.setReadOnly(True)
        self.activity.setPlaceholderText("订单、调度、报警与恢复信息")
        log_layout.addWidget(self.activity, 1)
        split.addWidget(log_panel)
        split.setSizes([1000, 400])
        page.addWidget(split, 1)

    def _station_card(self, station_id: int) -> QGroupBox:
        group = QGroupBox("工位{}".format(station_id))
        layout = QVBoxLayout(group)
        form = QFormLayout()
        state = QLabel("IDLE")
        task = QLabel("—")
        next_box = QLabel("—")
        box_size = QLabel("—")
        box_weight = QLabel('—')
        resources = QLabel("—")
        form.addRow("状态", state)
        form.addRow("任务", task)
        form.addRow("下一箱", next_box)
        form.addRow("当前箱尺寸", box_size)
        form.addRow('单箱重量', box_weight)
        form.addRow("资源", resources)
        scan = QLabel('—')
        scan.setWordWrap(True)
        cycle = QLabel('—')
        form.addRow('扫码校验', scan)
        form.addRow('PLC周期', cycle)
        layout.addLayout(form)
        progress = QProgressBar()
        progress.setRange(0, 100)
        layout.addWidget(progress)
        buttons = QGridLayout()
        actions = (
            ("来料到位", self.controller.mark_source_ready),
            ("空托盘到位", self.controller.mark_output_ready),
            ("来料已清", self.controller.mark_source_cleared),
            ("成品已清", self.controller.mark_output_cleared),
            ("报警重试", self.controller.retry_alarm),
            ("确认已码放", self.controller.recover_as_placed),
            ("确认夹具已清", self.controller.recover_as_cleared),
        )
        if hasattr(self.controller,'request_rescan'):
            actions += (('重读当前箱',self.controller.request_rescan),
                        ('恢复任务',self.controller.resume_after_restart))
        action_buttons = {}
        for index, (caption, callback) in enumerate(actions):
            button = QPushButton(caption)
            button.clicked.connect(
                lambda _checked=False, method=callback, sid=station_id: self._station_action(method, sid)
            )
            buttons.addWidget(button, index // 2, index % 2)
            action_buttons[caption] = button
        layout.addLayout(buttons)
        self.station_widgets[station_id] = {
            "state": state,
            "task": task,
            "next": next_box,
            "size": box_size,
            'weight': box_weight,
            "resources": resources,
            "progress": progress,
            'scan':scan, 'cycle':cycle, 'buttons':action_buttons,
        }
        return group

    def _on_controller_event(self, event_type: str, payload: object) -> None:
        if event_type == "snapshot" and isinstance(payload, dict):
            self._render_snapshot(payload)
        elif event_type == 'plc' and isinstance(payload,dict):
            self._render_plc(payload)
        elif event_type == "log" and isinstance(payload, dict):
            event = dict(payload)
            message = str(event.get("message", ""))
            if str(event.get("level", "INFO")).upper() == "DEBUG" and len(message) > 1200:
                event["message"] = message[:1200] + "…（界面已截断，完整内容见运行日志文件）"
            self._log_events.append(event)
            if len(self._log_events) > self._log_buffer_limit:
                del self._log_events[: len(self._log_events) - self._log_buffer_limit]
            if self._log_event_visible(event):
                self._append_log_event(event)

    def _on_connection_event(self, name: str, connected: bool, detail: str) -> None:
        self.controller.set_connection(name, connected, detail)
        captions = {"vision": "视觉", "robot": "机器人", "algorithm": "算法"}
        label = self.connection_labels[name]
        label.setText("● {} {}".format(captions[name], "已连接" if connected else "断开"))
        label.setStyleSheet("color:{};padding:6px".format("#18864b" if connected else "#9b3a3a"))

    def _render_snapshot(self, snapshot: Dict[str, Any]) -> None:
        self.station_choice.blockSignals(True)
        self.station_choice.setCurrentIndex(int(snapshot.get("preferred_station_id", 1)) - 1)
        self.station_choice.blockSignals(False)
        for station_id in (1, 2):
            data = snapshot.get("stations", {}).get(str(station_id), {})
            widgets = self.station_widgets[station_id]
            state = str(data.get("state", "IDLE"))
            widgets["state"].setText(state)
            widgets["state"].setStyleSheet(
                "font-weight:700;color:{}".format(
                    "#b42318" if state in {"ALARM", "RECOVERY_REQUIRED"} else "#155eef"
                )
            )
            plan = data.get("plan") or {}
            widgets["task"].setText(str(plan.get("task_id", "—")))
            placements = plan.get("placements", [])
            cursor = int(data.get("cursor", 0))
            current = placements[cursor] if cursor < len(placements) else None
            widgets["next"].setText(
                "{} / 垛{}序{}".format(
                    current.get("spec_code"), current.get("pallet_no"), current.get("sequence")
                )
                if current
                else "—"
            )
            specs = plan.get("specs", {})
            spec = specs.get(str(current.get("spec_code")), {}) if current else {}
            widgets["size"].setText(self._format_box_size(spec))
            weight = spec.get('weight_kg', 0) if spec else None
            widgets['weight'].setText('—' if weight is None else ('未知（发送0，机器人保守速度）' if weight == 0 else '{:g} kg'.format(weight)))
            widgets["resources"].setText(
                "来料:{}  托盘:{}".format(
                    data.get("requested_source_spec") or data.get("source_spec") or "—",
                    data.get("requested_output_pallet") or data.get("output_pallet") or "—",
                )
            )
            total = max(1, len(placements))
            widgets["progress"].setValue(round(cursor * 100 / total))
        jobs = snapshot.get("jobs", [])
        self.jobs.setRowCount(len(jobs))
        for row, job in enumerate(jobs):
            values = (
                job.get("task_id", ""),
                job.get("station_id", ""),
                job.get("status", ""),
                job.get("order_path", ""),
                job.get("error") or job.get("result_path") or "",
            )
            for column, value in enumerate(values):
                item = QTableWidgetItem(str(value))
                if str(job.get("status")) == "FAILED":
                    item.setForeground(QColor("#b42318"))
                self.jobs.setItem(row, column, item)
        self._render_plc(snapshot.get('plc',{}))

    def _render_plc(self, view):
        if not view.get('enabled'):
            self.plc_status_label.setText('PLC未启用（旧流程，不具备本轮扫码联锁）')
            return
        mode = {'site':'现场','simulation':'本机仿真','configuration_error':'配置不完整'}.get(view.get('mode'),'未配置')
        state = '就绪' if view.get('ready') else ('只读监控' if view.get('connected') and view.get('read_only') else '未就绪')
        reason = view.get('error','')
        self.plc_status_label.setText('PLC {} · {}{}'.format(mode,state,' · '+reason if reason else ''))
        self.plc_status_label.setStyleSheet('color:{}'.format('#16803b' if view.get('ready') else '#b45309'))
        owner = view.get('owner') or {}
        targets = owner.get('targets') or {}
        actual = view.get('actual') or [None,None]
        def number(value):
            return '—' if value is None else '{:g}'.format(float(value))
        self.gripper_status_label.setText('共用夹具 目标{}×{} / 实际{}×{} mm'.format(
            number(targets.get('target_length')),number(targets.get('target_width')),number(actual[0]),number(actual[1])))
        phases = dict(gripper='等待吸盘调整',vision='视觉识别',arm='准备本箱',picked='等待抓取',
                      scan='等待扫码',permit='等待PLC许可确认',placed='等待码放',finish='结束周期',
                      scan_rejected='扫码拒绝，仍持箱',reject_pending='等待拒绝确认',rescan='准备重读',recovery='需要人工恢复')
        for station_id, widgets in self.station_widgets.items():
            current = owner.get('station') == station_id
            scan = (view.get('scans') or {}).get(str(station_id),{})
            if current and (scan.get('cycle') != owner.get('cycle') or scan.get('attempt') != owner.get('attempt')):
                widgets['scan'].setText('本箱待扫码 · 计划{}'.format(owner.get('sku','—')))
                widgets['scan'].setStyleSheet('color:#667085')
            elif scan:
                widgets['scan'].setText('计划{} · 读码{} · {}{}'.format(scan.get('expected'),scan.get('barcode') or '空码',
                    '匹配' if scan.get('matched') else '不匹配', ' / 实读SKU '+scan.get('actual') if scan.get('actual') else ''))
                widgets['scan'].setStyleSheet('color:{}'.format('#16803b' if scan.get('matched') else '#b42318'))
            widgets['cycle'].setText('{} · #{} · 尝试{}'.format(phases.get(owner.get('phase'),owner.get('phase')),
                owner.get('cycle'),owner.get('attempt')) if current else '—')
            for caption in ('来料到位','空托盘到位','来料已清','成品已清','报警重试'):
                if caption in widgets['buttons']:
                    widgets['buttons'][caption].setEnabled(not current)
            if '重读当前箱' in widgets['buttons']:
                widgets['buttons']['重读当前箱'].setEnabled(bool(current and owner.get('phase')=='scan_rejected' and view.get('ready')))
                widgets['buttons']['恢复任务'].setEnabled(bool(not owner and view.get('ready') and widgets['state'].text()=='RECOVERY_REQUIRED'))

    def _station_action(self, method, station_id):
        if hasattr(self.controller,'plc_view') and method.__name__ in {'recover_as_placed','recover_as_cleared'}:
            text = ('请核对现场物理纸箱与工位。此操作不能代替扫码校验，不能使机器人安全停止。\n'
                    '确认已码放只适用于本周期已通过SKU校验的纸箱；确认夹具已清后仍需核对来料再恢复。继续？')
            if QMessageBox.question(self,'人工核对',text,QMessageBox.Yes|QMessageBox.No,QMessageBox.No) != QMessageBox.Yes:
                return
            self._invoke(lambda: method(station_id,confirmed=True))
        else:
            self._invoke(method,station_id)

    def _show_plc_details(self):
        view = self.controller.plc_view() if hasattr(self.controller,'plc_view') else dict(enabled=False)
        dialog = QMessageBox(self)
        dialog.setWindowTitle('PLC只读诊断')
        dialog.setText('显示PLC模式、周期、实际反馈和故障信息。不提供任意地址写入。')
        dialog.setDetailedText(json.dumps(view,ensure_ascii=False,indent=2))
        dialog.exec()

    def _log_event_visible(self, event: Dict[str, Any]) -> bool:
        return self.log_scope.currentData() == "DEBUG" or str(
            event.get("level", "INFO")
        ).upper() != "DEBUG"

    def _append_log_event(self, event: Dict[str, Any]) -> None:
        level = str(event.get("level", "INFO")).upper()
        captions = {
            "DEBUG": "调试",
            "INFO": "信息",
            "WARNING": "警告",
            "ERROR": "错误",
            "CRITICAL": "严重错误",
        }
        colors = {
            "DEBUG": "#667085",
            "INFO": "#1f2937",
            "WARNING": "#b54708",
            "ERROR": "#b42318",
            "CRITICAL": "#7a271a",
        }
        time_text = escape(str(event.get("time", "")))
        message = escape(str(event.get("message", ""))).replace("\n", "<br>")
        caption = captions.get(level, level)
        self.activity.append(
            '<span style="color:#667085">[{time}]</span> '
            '<span style="color:{color};font-weight:{weight}">[{caption}]</span> '
            '<span style="color:{color}">{message}</span>'.format(
                time=time_text,
                color=colors.get(level, "#1f2937"),
                weight="600" if level in {"WARNING", "ERROR", "CRITICAL"} else "400",
                caption=escape(caption),
                message=message,
            )
        )

    def _render_log_events(self, _index: int = 0) -> None:
        self.activity.clear()
        for event in self._log_events:
            if self._log_event_visible(event):
                self._append_log_event(event)

    def _clear_log_events(self, _checked: bool = False) -> None:
        self._log_events.clear()
        self.activity.clear()

    @staticmethod
    def _format_box_size(spec: Any) -> str:
        if not isinstance(spec, dict):
            return "—"
        try:
            values = [float(spec[name]) for name in ("length", "width", "height")]
        except (KeyError, TypeError, ValueError):
            return "—"

        def display(value: float) -> str:
            return str(int(value)) if value.is_integer() else ("{:.3f}".format(value).rstrip("0").rstrip("."))

        return "{} × {} × {} mm".format(*(display(value) for value in values))

    def _invoke(self, callback: Any, *args: Any) -> None:
        try:
            callback(*args)
        except Exception as exc:
            QMessageBox.warning(self, "操作未执行", str(exc))

    def _clear_state(self) -> None:
        answer = QMessageBox.question(self, "确认清空", "确认清空全部订单、工位进度和报警？")
        if answer == QMessageBox.StandardButton.Yes:
            self._invoke(self.controller.clear_all_state)

    def _reset_order_processing_state(self) -> None:
        answer = QMessageBox.question(
            self,
            "确认重置",
            "确认重置订单目录的处理状态？\n\n"
            "已处理的.xlsx订单将可再次计算；原订单、历史任务和结果文件不会删除。",
        )
        if answer == QMessageBox.StandardButton.Yes:
            self._invoke(self.controller.reset_order_processing_state)

    def closeEvent(self, event: Any) -> None:
        if hasattr(self.controller,'plc_view') and self.controller.plc_view().get('owner'):
            answer = QMessageBox.question(self,'仍有PLC物理周期',
                '当前可能正在调整、持箱或码放。关闭Host不会安全停止设备，也不会自动退夹、断气或放行。\n确认已安排现场设备处理后关闭？',
                QMessageBox.Yes|QMessageBox.No,QMessageBox.No)
            if answer != QMessageBox.Yes:
                event.ignore()
                return
        for client in self.clients:
            client.stop()
        self.controller.shutdown()
        event.accept()
