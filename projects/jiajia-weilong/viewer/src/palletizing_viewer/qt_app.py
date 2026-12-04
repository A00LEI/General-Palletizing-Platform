from __future__ import annotations

import json
import logging
import os
import sys
import time
from pathlib import Path
from typing import Iterable, List, Optional

from PySide6.QtCore import QObject, QPoint, QSignalBlocker, QThread, QTimer, Qt, Signal, Slot
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QAbstractSpinBox,
    QApplication,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSlider,
    QScrollArea,
    QSizePolicy,
    QStyle,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QToolButton,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

from palletizing_algorithm import (
    GripperSpec,
    Order,
    PackingResult,
    PalletSpec,
    analyze_order,
    generate_orders,
    result_to_contract,
)
from palletizing_algorithm.io import export_result_excel
from palletizing_viewer.planning import PlanningConfig, PlanningEngine
from palletizing_viewer.live_status import HostStatusMonitor
from palletizing_viewer.qtquick3d_view import Pallet3DView
from palletizing_viewer.result_adapter import packing_result_from_contract
from palletizing_viewer.settings import load_ui_settings, save_ui_settings
from palletizing_viewer.single_instance import SingleInstanceGuard
from palletizing_viewer.ui_components import DimensionsDelegate, OrderTableWidget
from palletizing_viewer.carton_preview import CartonPreview
from palletizing_viewer.visualization import build_order_colors
from palletizing_viewer.parameter_help import PARAMETER_HELP, parameter_tooltip
from palletizing_viewer.service_runtime import LocalServiceRuntime
from palletizing_viewer.service_status import ServiceMonitor, ServiceStatusDialog, describe_state


LOGGER = logging.getLogger("palletizing.viewer")
VIEWER_WINDOW_TITLE = "纸箱混合码垛工作台 · Next"
VIEWER_INSTANCE_NAME = "Local\\JiajiaWeilong.PalletizingViewer"


class PlanningWorker(QObject):
    progress = Signal(int, int)
    completed = Signal(object)
    failed = Signal(str)

    def __init__(
        self,
        engine: PlanningEngine,
        orders: List[Order],
        config: PlanningConfig,
        preflight=None,
    ) -> None:
        super().__init__()
        self._engine = engine
        self._orders = list(orders)
        self._config = config
        self._cancelled = False
        self._preflight = preflight

    @Slot()
    def run(self) -> None:
        try:
            if self._preflight is not None:
                self._preflight()
            result = self._engine.optimize(
                self._orders,
                self._config,
                progress_callback=lambda current, total: self.progress.emit(
                    current, total
                ),
                cancel_check=lambda: self._cancelled,
            )
        except Exception as exc:  # UI boundary: translate backend errors to text.
            LOGGER.exception("Next-generation planning failed")
            self.failed.emit(str(exc))
            return
        self.completed.emit(result)

    @Slot()
    def cancel(self) -> None:
        self._cancelled = True


class WorkbenchWindow(QMainWindow):
    def __init__(
        self,
        engine: Optional[PlanningEngine] = None,
        *,
        host_status_path: Optional[Path] = None,
        follow_host: bool = False,
        manage_service: bool = False,
        service_monitor=None,
    ) -> None:
        super().__init__()
        self.engine = engine or PlanningEngine()
        self.orders: List[Order] = []
        self.result: Optional[PackingResult] = None
        self._sku_pallets: dict[str, dict[int, int]] = {}
        self._highlighted_sku = ""
        self._thread: Optional[QThread] = None
        self._worker: Optional[PlanningWorker] = None
        # main() enables management. Embedding/tests can supply their own engine
        # without launching any process merely by constructing this widget.
        self._manage_service = manage_service or service_monitor is not None
        self._service_ready = not self._manage_service
        self._service_monitor = service_monitor
        self._service_details_dialog = None
        self._service_state = dict(state='checking', message='正在检查算法服务')
        self._closing = False
        self._settings = load_ui_settings()
        self._planning_started_at: Optional[float] = None
        self._host_status_path = (
            Path(host_status_path).resolve() if host_status_path is not None else None
        )
        self._host_status_monitor: Optional[HostStatusMonitor] = None
        self._host_status: Optional[dict] = None
        self._host_result_path = ""
        self._host_station_id: Optional[int] = None
        self._live_placed_count = 0
        self._live_active_index: Optional[int] = None

        self.setWindowTitle(VIEWER_WINDOW_TITLE)
        self.resize(1440, 900)
        self.setMinimumSize(1180, 720)
        self._build_ui()
        self._apply_style()
        self._generate_sample()
        if self._host_status_path is not None:
            self._host_status_monitor = HostStatusMonitor(
                self._host_status_path, parent=self
            )
            self._host_status_monitor.status_changed.connect(
                self._on_host_status_changed
            )
            self._host_status_monitor.read_failed.connect(
                self._on_host_status_failed
            )
            self._host_status_monitor.start()
            self.follow_host_check.setChecked(bool(follow_host))
        self._refresh_plan_availability()
        if self._manage_service:
            QTimer.singleShot(0, self._start_service_monitor)

    def _build_ui(self) -> None:
        root = QWidget()
        root_layout = QVBoxLayout(root)
        root_layout.setContentsMargins(20, 14, 20, 12)
        root_layout.setSpacing(10)

        header = QHBoxLayout()
        title_box = QHBoxLayout()
        title_box.setSpacing(18)
        title = QLabel("生产码垛控制台")
        title.setObjectName("pageTitle")
        subtitle = QLabel("订单试算 · 三维回放")
        subtitle.setObjectName("subtitle")
        title_box.addWidget(title)
        title_box.addWidget(subtitle)
        header.addLayout(title_box)
        header.addStretch()
        self.duration_label = QLabel("总耗时：—")
        self.duration_label.setObjectName("durationChip")
        header.addWidget(self.duration_label)
        self.status_label = QLabel("● 待机")
        self.status_label.setObjectName("statusChip")
        header.addWidget(self.status_label)
        root_layout.addLayout(header)

        main_splitter = self.main_splitter = QSplitter(Qt.Horizontal)
        main_splitter.setChildrenCollapsible(False)
        main_splitter.setHandleWidth(10)
        main_splitter.addWidget(self._build_control_panel())
        main_splitter.addWidget(self._build_visual_panel())
        main_splitter.setStretchFactor(0, 0)
        main_splitter.setStretchFactor(1, 1)
        main_splitter.setSizes([390, 1010])
        root_layout.addWidget(main_splitter, 1)
        root_layout.addWidget(self._build_log_panel())
        self.setCentralWidget(root)
        self.order_table.cellChanged.connect(self._on_order_input_changed)
        self.order_table.itemSelectionChanged.connect(self._update_order_detail)
        self.order_table.rowActivatedByUser.connect(self._locate_order_sku)
        for spin in self.parameter_content.findChildren(QDoubleSpinBox):
            spin.valueChanged.connect(self._update_result_state)

    def _build_control_panel(self) -> QWidget:
        container = QWidget()
        container.setMinimumWidth(350)
        container.setMaximumWidth(620)
        outer = QVBoxLayout(container)
        outer.setContentsMargins(0, 0, 0, 0)

        self.parameter_panel = QFrame()
        self.parameter_panel.setObjectName("card")
        parameter_layout = QVBoxLayout(self.parameter_panel)
        parameter_layout.setContentsMargins(14, 10, 14, 10)
        parameter_layout.setSpacing(7)
        parameter_header = QHBoxLayout()
        self.save_parameters_button = QPushButton("保存设置")
        self.save_parameters_button.setToolTip("保存全部规划参数，供下次打开Viewer使用；不修改算法服务配置")
        self.save_parameters_button.clicked.connect(self._save_planning_settings)
        self.parameter_toggle = QPushButton("展开参数")
        self.parameter_toggle.setIcon(self.style().standardIcon(QStyle.SP_ArrowRight))
        self.parameter_toggle.setCheckable(True)
        self.parameter_toggle.setChecked(False)
        self.parameter_toggle.setToolTip("隐藏或显示规划参数")
        self.parameter_toggle.toggled.connect(
            self._set_parameter_panel_expanded
        )
        parameter_header.addWidget(self.parameter_toggle)
        parameter_header.addStretch()
        parameter_header.addWidget(self.save_parameters_button)
        parameter_layout.addLayout(parameter_header)

        self.pallet_length = self._dimension_spin(self._settings["pallet_length"])
        self.pallet_width = self._dimension_spin(self._settings["pallet_width"])
        self.pallet_height = self._dimension_spin(self._settings["pallet_height"])
        self.box_gap = self._dimension_spin(self._settings["box_gap"], allow_zero=True)
        self.support_ratio = QDoubleSpinBox()
        self.support_ratio.setRange(0.01, 1.0)
        self.support_ratio.setSingleStep(0.01)
        self.support_ratio.setValue(float(self._settings["support_ratio"]))
        self.support_ratio.setButtonSymbols(
            QAbstractSpinBox.ButtonSymbols.NoButtons
        )
        self.layer_threshold = QDoubleSpinBox()
        self.layer_threshold.setRange(0.01, 1.0)
        self.layer_threshold.setSingleStep(0.01)
        self.layer_threshold.setValue(float(self._settings["layer_threshold"]))
        self.layer_threshold.setButtonSymbols(
            QAbstractSpinBox.ButtonSymbols.NoButtons
        )
        self.time_limit = self._dimension_spin(self._settings["time_limit"], allow_zero=True)
        self.node_limit = self._dimension_spin(self._settings["node_limit"], allow_zero=True)
        self.node_limit.setDecimals(0)
        self.squeeze_risk_clearance = self._dimension_spin(self._settings["squeeze_risk_clearance"], allow_zero=True)
        self.transition_height_factor = QDoubleSpinBox()
        self.transition_horizontal_factor = QDoubleSpinBox()
        for name, minimum in (("transition_height_factor", 0.01),
                              ("transition_horizontal_factor", 0.0)):
            spin = getattr(self, name)
            spin.setRange(minimum, 100.0)
            spin.setDecimals(2)
            spin.setSingleStep(0.1)
            spin.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.NoButtons)
            spin.setValue(float(self._settings[name]))
        self.transition_height_factor.setToolTip("过渡点高度差 = 系数 × 箱高；必须大于0")
        self.transition_horizontal_factor.setToolTip("水平偏移 = 系数 × 旋转后对应轴的箱尺寸；方向由算法选择，0表示无水平偏移")
        self.gripper_length = self._dimension_spin(self._settings["gripper_length"])
        self.gripper_width = self._dimension_spin(self._settings["gripper_width"])
        self.gripper_clearance = self._dimension_spin(
            self._settings["gripper_clearance"], allow_zero=True
        )
        self.gripper_contact_height = self._dimension_spin(
            self._settings["gripper_contact_height"], allow_zero=True
        )
        self.gripper_body_height = self._dimension_spin(
            self._settings["gripper_body_height"]
        )
        self.parameter_help_buttons = {}
        self.parameter_labels = {}
        for name in PARAMETER_HELP:
            getattr(self, name).setObjectName(name)

        self.parameter_content = QWidget()
        columns = QVBoxLayout(self.parameter_content)
        columns.setContentsMargins(0, 0, 0, 0)
        columns.setSpacing(10)
        columns.addWidget(
            self._build_parameter_group(
                "托盘与间距",
                (
                    ("托盘长 / mm", self.pallet_length),
                    ("托盘宽 / mm", self.pallet_width),
                    ("最大高度 / mm", self.pallet_height),
                    ("箱间净距 / mm", self.box_gap),
                ),
            )
        )
        columns.addWidget(
            self._build_parameter_group(
                "算法约束",
                (
                    ("非底层支撑率", self.support_ratio),
                    ("整层占用率", self.layer_threshold),
                    ("计算上限 / 秒", self.time_limit),
                    ("节点上限", self.node_limit),
                    ("挤压风险间距 / mm", self.squeeze_risk_clearance),
                    ("过渡高度系数", self.transition_height_factor),
                    ("过渡水平系数", self.transition_horizontal_factor),
                ),
            )
        )
        columns.addWidget(
            self._build_parameter_group(
                "夹具规划基准",
                (
                    ("基准长 / mm", self.gripper_length),
                    ("基准宽 / mm", self.gripper_width),
                    ("水平余量 / mm", self.gripper_clearance),
                    ("吸盘伸出 / mm", self.gripper_contact_height),
                    ("本体高度 / mm", self.gripper_body_height),
                ),
            )
        )
        self.parameter_scroll = QScrollArea()
        self.parameter_scroll.setWidgetResizable(True)
        self.parameter_scroll.setFrameShape(QFrame.NoFrame)
        self.parameter_scroll.setWidget(self.parameter_content)
        self.parameter_scroll.setMaximumHeight(250)
        parameter_layout.addWidget(self.parameter_scroll)
        self.parameter_scope_label = QLabel("保存仅影响 Viewer；不修改服务配置或 Host 订单参数。")
        self.parameter_scope_label.setObjectName("subtitle")
        self.parameter_scope_label.setWordWrap(True)
        parameter_layout.addWidget(self.parameter_scope_label)

        order_panel = self.order_panel = QFrame()
        order_panel.setObjectName("card")
        layout = QVBoxLayout(order_panel)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(10)
        order_header = QHBoxLayout()
        order_heading = QLabel("订单信息")
        order_heading.setObjectName("cardTitle")
        order_header.addWidget(order_heading)
        order_header.addStretch()
        self.order_count_label = QLabel()
        self.order_count_label.setObjectName("subtitle")
        order_header.addWidget(self.order_count_label)
        layout.addLayout(order_header)

        import_row = QHBoxLayout()
        self.import_button = QPushButton("导入订单Excel")
        self.import_button.setIcon(self.style().standardIcon(QStyle.SP_DialogOpenButton))
        self.import_button.clicked.connect(self._import_order)
        self.sample_button = QPushButton("生成测试订单")
        self.sample_button.setToolTip("生成固定种子42的6种规格测试订单，便于重复比较规划结果")
        self.sample_button.clicked.connect(self._generate_sample)
        import_row.addWidget(self.import_button)
        import_row.addWidget(self.sample_button)
        layout.addLayout(import_row)

        self.order_table = OrderTableWidget(0, 8)
        self.order_table.setHorizontalHeaderLabels(
            ["规格", "尺寸 / mm", "宽", "高", "数量", "单层最大", "占用率", "打底资格"]
        )
        table_header = self.order_table.horizontalHeader()
        table_header.setSectionResizeMode(QHeaderView.Interactive)
        table_header.setMinimumSectionSize(40)
        table_header.setStretchLastSection(False)
        for column, width in enumerate((110, 158, 72, 72, 50, 88, 82, 88)):
            self.order_table.setColumnWidth(column, width)
        for column in (2, 3, 5, 6, 7):
            self.order_table.setColumnHidden(column, True)
        # Stretch the name, not the quantity: the final visible cell tracks the
        # viewport's right edge at every splitter width. Dimensions stay editable.
        table_header.setSectionResizeMode(0, QHeaderView.Stretch)
        table_header.setSectionResizeMode(4, QHeaderView.ResizeToContents)
        self.order_table.setItemDelegateForColumn(1, DimensionsDelegate(self.order_table))
        self.order_table.setToolTip("双击编辑；尺寸格式为长 × 宽 × 高。单层容量与打底资格见下方选中规格信息。")
        self.order_table.verticalHeader().hide()
        self.order_table.verticalHeader().setDefaultSectionSize(40)
        self.order_table.setAlternatingRowColors(True)
        self.order_table.setSelectionBehavior(QTableWidget.SelectRows)
        self.order_table.setMinimumHeight(90)
        # Short screens (especially with logs open) must scroll, not compress
        # the fixed-size schematic over the metrics or planning controls.
        order_content = QWidget()
        order_content.setObjectName("orderContent")
        content_layout = QVBoxLayout(order_content)
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.setSpacing(10)
        content_layout.addWidget(self.order_table, 1)
        self.order_scroll = QScrollArea()
        self.order_scroll.setFrameShape(QFrame.NoFrame)
        self.order_scroll.setWidgetResizable(True)
        self.order_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.order_scroll.setWidget(order_content)
        self.order_scroll.setMinimumHeight(120)
        layout.addWidget(self.order_scroll, 1)

        buttons = QHBoxLayout()
        self.optimize_button = QPushButton("开始规划")
        self.optimize_button.setObjectName("primaryButton")
        self.optimize_button.clicked.connect(self._start_planning)
        self.cancel_button = QPushButton("取消")
        self.cancel_button.setEnabled(False)
        self.cancel_button.clicked.connect(self._cancel_planning)
        add_button = QPushButton("新增规格")
        self.add_order_button = add_button
        add_button.setObjectName("linkButton")
        add_button.clicked.connect(self._add_order_row)
        remove_button = QPushButton("删除规格")
        self.remove_order_button = remove_button
        remove_button.setObjectName("linkButton")
        remove_button.clicked.connect(self._remove_order_rows)
        buttons.addWidget(add_button)
        buttons.addWidget(remove_button)
        buttons.addStretch()
        content_layout.addLayout(buttons)
        self.order_detail = QFrame()
        self.order_detail.setObjectName("detailPanel")
        detail_layout = QVBoxLayout(self.order_detail)
        detail_layout.setContentsMargins(14, 12, 14, 12)
        self.detail_title = QLabel("选中规格信息")
        self.detail_title.setObjectName("cardTitle")
        self.detail_title.setWordWrap(True)
        self.detail_dimensions = QLabel("请选择订单中的规格")
        self.detail_dimensions.setObjectName("subtitle")
        self.detail_dimensions.setWordWrap(True)
        self.detail_metrics = QLabel()
        self.detail_metrics.setWordWrap(True)
        self.detail_foundation = QLabel()
        self.detail_foundation.setWordWrap(True)
        detail_heading = QHBoxLayout()
        detail_heading.setSpacing(10)
        self.carton_preview = CartonPreview()
        detail_heading.addWidget(self.carton_preview)
        detail_text = QVBoxLayout()
        detail_text.setSpacing(6)
        detail_text.addStretch()
        detail_text.addWidget(self.detail_title)
        detail_text.addWidget(self.detail_dimensions)
        detail_text.addStretch()
        detail_heading.addLayout(detail_text, 1)
        detail_layout.addLayout(detail_heading)
        for widget in (self.detail_metrics, self.detail_foundation):
            detail_layout.addWidget(widget)
        content_layout.addWidget(self.order_detail)
        layout.addWidget(self.parameter_panel)
        planning_buttons = QHBoxLayout()
        self.optimize_button.setIcon(self.style().standardIcon(QStyle.SP_MediaPlay))
        self.optimize_button.setMinimumHeight(42)
        planning_buttons.addWidget(self.optimize_button, 1)
        planning_buttons.addWidget(self.cancel_button)
        layout.addLayout(planning_buttons)

        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.setTextVisible(True)
        layout.addWidget(self.progress)

        self._set_parameter_panel_expanded(False)
        outer.addWidget(order_panel)
        return container

    def _build_parameter_group(
        self, title: str, rows: Iterable[tuple[str, QWidget]]
    ) -> QWidget:
        group = QFrame()
        group.setObjectName("parameterGroup")
        layout = QVBoxLayout(group)
        layout.setContentsMargins(10, 8, 10, 8)
        layout.setSpacing(6)
        heading = QLabel(title)
        heading.setObjectName("parameterTitle")
        layout.addWidget(heading)
        form = QFormLayout()
        form.setHorizontalSpacing(7)
        form.setVerticalSpacing(3)
        form.setLabelAlignment(Qt.AlignRight | Qt.AlignVCenter)
        for label, widget in rows:
            widget.setMinimumWidth(82)
            widget.setMaximumWidth(126)
            widget.setMinimumHeight(24)
            widget.setMaximumHeight(28)
            label_box = QWidget()
            label_row = QHBoxLayout(label_box)
            label_row.setContentsMargins(0, 0, 0, 0)
            label_row.setSpacing(4)
            caption = QLabel(label)
            self.parameter_labels[widget.objectName()] = caption
            caption.setBuddy(widget)
            label_row.addWidget(caption)
            help_button = QToolButton()
            help_button.setText("i")
            help_button.setObjectName("parameterHelp")
            help_button.setFixedSize(18, 18)
            help_button.setFocusPolicy(Qt.StrongFocus)
            help_button.setAccessibleName(label + "说明")
            key = widget.objectName()
            minimum, maximum = (0, 1) if isinstance(widget, QCheckBox) else (widget.minimum(), widget.maximum())
            tip = parameter_tooltip(key, label, minimum, maximum)
            help_button.setToolTip(tip)
            help_button.setToolTipDuration(20000)
            widget.setToolTip(tip)
            help_button.clicked.connect(lambda _checked=False, button=help_button: QToolTip.showText(
                button.mapToGlobal(QPoint(0, button.height())), button.toolTip(), button,
            ))
            self.parameter_help_buttons[key] = help_button
            label_row.addWidget(help_button)
            form.addRow(label_box, widget)
        layout.addLayout(form)
        layout.addStretch()
        return group

    def _build_visual_panel(self) -> QWidget:
        panel = QFrame()
        panel.setObjectName("card")
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(14, 14, 14, 12)
        result_header = QHBoxLayout()
        heading = QLabel("三维码垛结果")
        heading.setObjectName("cardTitle")
        result_header.addWidget(heading)
        result_header.addStretch()
        self.open_result_button = QPushButton("打开垛型结果")
        self.open_result_button.setIcon(self.style().standardIcon(QStyle.SP_DialogOpenButton))
        self.open_result_button.setToolTip("打开已计算的结果JSON，直接查看和回放垛型")
        self.open_result_button.clicked.connect(self._open_result_json)
        result_header.addWidget(self.open_result_button)
        self.export_result_button = QPushButton("导出结果")
        self.export_result_button.setIcon(self.style().standardIcon(QStyle.SP_DialogSaveButton))
        self.export_result_button.setEnabled(False)
        self.export_result_button.setToolTip("导出当前显示的规划结果")
        export_menu = QMenu(self.export_result_button)
        export_menu.addAction("JSON（保存与回放）", self._export_json)
        export_menu.addAction("Excel（查看坐标表）", self._export_excel)
        self.export_result_button.setMenu(export_menu)
        result_header.addWidget(self.export_result_button)
        layout.addLayout(result_header)

        self.result_state_label = QLabel("输入已修改，当前显示上次结果")
        self.result_state_label.setWordWrap(True)
        self.result_state_label.setStyleSheet("color: #9A5B00; background: #FFF4DE; padding: 6px 8px; border-radius: 6px;")
        self.result_state_label.setToolTip("当前订单或规划参数与已加载结果不一致；导出仍保存当前显示的结果。重新规划后更新。")
        self.result_state_label.hide()
        layout.addWidget(self.result_state_label)

        controls = QHBoxLayout()
        self.pallet_selector = QComboBox()
        self.pallet_selector.setMinimumWidth(110)
        self.pallet_selector.currentIndexChanged.connect(self._on_pallet_changed)
        controls.addWidget(self.pallet_selector)
        self.pallet_count_label = QLabel("暂无结果")
        self.pallet_count_label.setObjectName("subtitle")
        controls.addWidget(self.pallet_count_label)
        self.follow_host_check = QCheckBox("跟随Host")
        self.follow_host_check.setToolTip("自动显示上位机当前工位、垛位和码放进度")
        self.follow_host_check.setEnabled(self._host_status_path is not None)
        self.follow_host_check.toggled.connect(self._set_follow_host)
        controls.addWidget(self.follow_host_check)
        self.host_station_selector = QComboBox()
        self.host_station_selector.addItem("自动工位", 0)
        self.host_station_selector.addItem("工位1", 1)
        self.host_station_selector.addItem("工位2", 2)
        self.host_station_selector.setEnabled(False)
        self.host_station_selector.currentIndexChanged.connect(
            self._apply_host_status
        )
        controls.addWidget(self.host_station_selector)
        self.host_link_label = QLabel("Host：未跟随")
        self.host_link_label.setObjectName("subtitle")
        self.host_link_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        controls.addStretch()
        reset_view_button = QPushButton("重置视角")
        reset_view_button.setIcon(self.style().standardIcon(QStyle.SP_BrowserReload))
        reset_view_button.clicked.connect(self._reset_3d_view)
        controls.addWidget(reset_view_button)
        layout.addLayout(controls)
        self.sku_focus_bar = QWidget()
        sku_layout = QHBoxLayout(self.sku_focus_bar)
        sku_layout.setContentsMargins(0, 0, 0, 0)
        self.sku_focus_label = QLabel()
        self.sku_focus_label.setTextFormat(Qt.PlainText)
        self.sku_focus_label.setWordWrap(True)
        self.sku_focus_label.setStyleSheet("color: #246BCE;")
        sku_layout.addWidget(self.sku_focus_label, 1)
        self.clear_sku_button = QPushButton("清除高亮")
        self.clear_sku_button.setObjectName("linkButton")
        self.clear_sku_button.clicked.connect(self._clear_sku_highlight)
        sku_layout.addWidget(self.clear_sku_button)
        self.sku_focus_bar.hide()
        layout.addWidget(self.sku_focus_bar)
        display_controls = QHBoxLayout()
        self.gripper_check = QCheckBox("显示夹具")
        self.gripper_check.setToolTip(
            "夹具按规划基准长宽显示，随纸箱方向旋转，不表示设备实时尺寸。"
            "红色区域为当前结果的规划校验范围，可能随箱尺寸变化。")
        self.gripper_check.setChecked(bool(self._settings["show_gripper"]))
        self.gripper_check.toggled.connect(self._refresh_canvas)
        display_controls.addWidget(self.gripper_check)
        self.transition_check = QCheckBox("显示过渡点")
        self.transition_check.setChecked(True)
        self.transition_check.toggled.connect(self._refresh_canvas)
        display_controls.addWidget(self.transition_check)
        self.labels_check = QCheckBox("显示当前序号")
        self.labels_check.setChecked(True)
        self.labels_check.toggled.connect(self._refresh_canvas)
        display_controls.addWidget(self.labels_check)

        self.canvas = Pallet3DView()
        self.canvas.box_selected.connect(self._on_box_selected)
        self.canvas.playback_step_requested.connect(self._step_playback)
        self.canvas.backend_changed.connect(self._on_renderer_backend)
        self.canvas.qml_error.connect(
            lambda message: self._append_log(
                "Qt Quick 3D场景加载失败：{}".format(message)
            )
        )
        layout.addWidget(self.canvas, 1)
        playback = QHBoxLayout()
        self.playback_timer = QTimer(self)
        self.playback_timer.setInterval(650)
        self.playback_timer.timeout.connect(self._advance_playback)
        self.previous_button = QPushButton()
        self.previous_button.setIcon(self.style().standardIcon(QStyle.SP_MediaSkipBackward))
        self.previous_button.setToolTip("上一箱")
        self.previous_button.setAccessibleName("上一箱")
        self.previous_button.clicked.connect(lambda: self._step_playback(-1))
        self.play_button = QPushButton()
        self.play_button.setObjectName("primaryButton")
        self.play_button.setIcon(self.style().standardIcon(QStyle.SP_MediaPlay))
        self.play_button.setToolTip("播放 / 暂停逐箱回放")
        self.play_button.setAccessibleName("播放 / 暂停逐箱回放")
        self.play_button.setCheckable(True)
        self.play_button.toggled.connect(self._toggle_playback)
        self.next_button = QPushButton()
        self.next_button.setIcon(self.style().standardIcon(QStyle.SP_MediaSkipForward))
        self.next_button.setToolTip("下一箱")
        self.next_button.setAccessibleName("下一箱")
        self.next_button.clicked.connect(lambda: self._step_playback(1))
        for button in (self.previous_button, self.play_button, self.next_button):
            button.setFixedSize(36, 34)
            button.setEnabled(False)
            playback.addWidget(button)
        self.playback_slider = QSlider(Qt.Horizontal)
        self.playback_slider.setToolTip("← / ↓ 上一箱，→ / ↑ 下一箱；点击三维区后同样可用")
        self.playback_slider.setRange(0, 0)
        self.playback_slider.valueChanged.connect(self._refresh_canvas)
        playback.addWidget(self.playback_slider, 1)
        self.playback_label = QLabel("0 / 0")
        playback.addWidget(self.playback_label)
        self.selection_label = QLabel("未选中纸箱")
        self.selection_label.setObjectName("subtitle")
        self.selection_label.setWordWrap(True)
        self.selection_label.setTextFormat(Qt.PlainText)
        self.placement_coordinates = QLabel()
        self.placement_coordinates.setObjectName("subtitle")
        self.placement_coordinates.setWordWrap(True)
        self.placement_coordinates.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.renderer_label = QLabel("3D：检测中…")
        self.renderer_label.setObjectName("subtitle")
        layout.addLayout(playback)
        inspector = QHBoxLayout()
        inspector.addWidget(self.selection_label, 1)
        inspector.addLayout(display_controls)
        layout.addLayout(inspector)
        layout.addWidget(self.placement_coordinates)
        self.selection_label.setMinimumHeight(22)
        return panel

    def _build_log_panel(self) -> QWidget:
        panel = QFrame()
        panel.setObjectName("logCard")
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(10, 4, 10, 4)
        header = QHBoxLayout()
        self.log_toggle = QPushButton("活动日志")
        self.log_toggle.setObjectName("linkButton")
        self.log_toggle.setIcon(self.style().standardIcon(QStyle.SP_ArrowRight))
        self.log_toggle.setCheckable(True)
        header.addWidget(self.log_toggle)
        header.addStretch()
        header.addWidget(self.host_link_label)
        header.addWidget(self.renderer_label)
        self.connection_label = QLabel("算法：正在检查…" if self._manage_service else "算法：由调用方管理")
        self.connection_label.setObjectName("subtitle")
        header.addWidget(self.connection_label)
        self.service_retry_button = QPushButton("重试")
        self.service_details_button = QPushButton("详情")
        for button in (self.service_retry_button, self.service_details_button):
            button.setObjectName('linkButton')
            button.setVisible(self._manage_service)
            header.addWidget(button)
        self.service_retry_button.setEnabled(False)
        self.service_retry_button.clicked.connect(self._retry_service)
        self.service_details_button.clicked.connect(self._show_service_details)
        layout.addLayout(header)
        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumBlockCount(1000)
        self.log_view.setFixedHeight(112)
        self.log_view.hide()
        self.log_toggle.toggled.connect(self.log_view.setVisible)
        self.log_toggle.toggled.connect(lambda expanded: self.log_toggle.setIcon(
            self.style().standardIcon(QStyle.SP_ArrowDown if expanded else QStyle.SP_ArrowRight)))
        layout.addWidget(self.log_view)
        return panel

    def _start_service_monitor(self):
        if self._closing:
            return
        try:
            if self._service_monitor is None:
                client = self.engine.client
                runtime = LocalServiceRuntime(host=client.host, port=client.port)
                self._service_monitor = ServiceMonitor(runtime)
            self._service_monitor.changed.connect(self._on_service_state)
            self._service_monitor.start()
        except Exception as error:
            self._on_service_state(dict(state='error', message='算法服务准备失败', detail=str(error)))

    @Slot(object)
    def _on_service_state(self, state):
        if self._closing:
            return
        previous = self._service_state
        self._service_state = state
        self._service_ready = state['state'] == 'ready'
        self.connection_label.setText('算法：' + state['message'])
        self.connection_label.setToolTip(describe_state(state))
        color = '#16835b' if self._service_ready else '#9c650c' if state['state'] in {'checking', 'starting'} else '#b42332'
        self.connection_label.setStyleSheet('color: ' + color + ';')
        if (previous.get('state'), previous.get('detail')) != (state['state'], state.get('detail')):
            self._append_log(state['message'] + ('：' + state['detail'] if state.get('detail') else ''))
        self._refresh_plan_availability()

    def _refresh_plan_availability(self):
        idle = self._thread is None
        self.optimize_button.setEnabled(self._service_ready and idle and not self.follow_host_check.isChecked())
        self.service_retry_button.setEnabled(idle and self._service_state['state'] not in {'checking', 'starting'})

    @Slot()
    def _retry_service(self):
        if self._thread is not None or self._closing:
            return
        self._on_service_state(dict(state='checking', message='正在检查算法服务'))
        if self._service_monitor is None:
            self._start_service_monitor()
        else:
            self._service_monitor.retry()

    @Slot()
    def _show_service_details(self):
        if self._service_monitor is None:
            QMessageBox.information(self, '算法服务状态', describe_state(self._service_state))
            return
        if self._service_details_dialog is None:
            self._service_details_dialog = ServiceStatusDialog(self._service_monitor, self)
        self._service_details_dialog.show_state(self._service_state)
        self._service_details_dialog.show()
        self._service_details_dialog.raise_()

    @staticmethod
    def _dimension_spin(value: object, allow_zero: bool = False) -> QDoubleSpinBox:
        spin = QDoubleSpinBox()
        spin.setDecimals(0)
        spin.setRange(0.0 if allow_zero else 1.0, 10000.0)
        spin.setValue(float(value))
        spin.setSingleStep(10.0)
        spin.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.NoButtons)
        return spin

    @Slot(bool)
    def _set_parameter_panel_expanded(self, expanded: bool) -> None:
        """Keep settings accessible without widening the order sidebar."""
        self.parameter_content.setVisible(expanded)
        self.parameter_scope_label.setVisible(expanded)
        self.parameter_scroll.setVisible(expanded)
        self.parameter_scroll.setMaximumHeight(16777215 if expanded else 250)
        self.parameter_scroll.setMinimumHeight(180 if expanded else 0)
        self.parameter_toggle.setText("收起参数" if expanded else "展开参数")
        self.parameter_toggle.setIcon(self.style().standardIcon(
            QStyle.SP_ArrowDown if expanded else QStyle.SP_ArrowRight))
        self.order_detail.setVisible(not expanded)
        # Settings occupy the same sidebar rather than squeezing its order table
        # into an unusable strip on 1180x720 industrial displays.
        for widget in (self.order_table, self.import_button, self.sample_button,
                       self.add_order_button, self.remove_order_button, self.order_scroll):
            widget.setVisible(not expanded)

    def _update_order_detail(self) -> None:
        self.order_count_label.setText(f"{self.order_table.rowCount()} 种规格")
        row = self.order_table.currentRow()
        if (row < 0 or row >= self.order_table.rowCount()
                or not self.order_table.selectionModel().hasSelection()):
            self.detail_title.setText("选中规格信息")
            self.detail_dimensions.setText("请选择订单中的规格")
            self.detail_metrics.clear()
            self.detail_foundation.clear()
            self.carton_preview.set_carton()
            self.order_detail.setToolTip("")
            return
        def value(column):
            item = self.order_table.item(row, column)
            return item.text() if item is not None else "—"
        self.detail_title.setText(value(0))
        self.detail_dimensions.setText(" × ".join(value(c) for c in (1, 2, 3)) + " mm")
        self.detail_metrics.setText(f"单层容量  {value(5)} 箱       占用率  {value(6)}")
        self.detail_foundation.setText(f"打底资格  {value(7)}")
        # Match the displayed result even while the user edits a stale order.
        # New/unplanned SKUs use the same full-order palette function, never a
        # per-row or per-pallet palette. Dimensions always reflect the editor.
        colors = build_order_colors([
            self.order_table.item(r, 0).text()
            for r in range(self.order_table.rowCount())
            if self.order_table.item(r, 0) is not None
        ])
        if self.result is not None:
            colors.update(build_order_colors([o.order_id for o in self.result.orders]))
        self.carton_preview.set_carton(
            [value(c) for c in (1, 2, 3)] if value(0).strip() else None,
            colors.get(value(0)), value(0),
        )
        item = self.order_table.item(row, 7)
        self.order_detail.setToolTip(item.toolTip() if item is not None else "")

    def _on_pallet_changed(self, *_args) -> None:
        self.play_button.setChecked(False)
        self._configure_playback()
        self._refresh_canvas()

    def _reset_result_inspection(self) -> None:
        self._sku_pallets = {}
        if self.result is not None:
            for index, plan in enumerate(self.result.pallets):
                for box in plan.placements:
                    counts = self._sku_pallets.setdefault(box.order_id, {})
                    counts[index] = counts.get(index, 0) + 1
        self._clear_sku_highlight()
        self.canvas.clear_selection()

    def _orders_match_result(self) -> bool:
        if self.result is None:
            return False
        try:
            return sorted(self._orders_from_table(), key=lambda order: order.order_id) == sorted(
                self.result.orders, key=lambda order: order.order_id,
            )
        except (ValueError, TypeError):
            return False

    @Slot(int)
    def _locate_order_sku(self, row: int) -> None:
        """Explicit mouse/keyboard activation only; never called by model refresh."""
        item = self.order_table.item(row, 0) if 0 <= row < self.order_table.rowCount() else None
        if item is None:
            return
        sku = item.text().strip()
        message = ""
        if self.result is None:
            message = "暂无规划结果；请先计算订单或打开垛型结果。"
        elif not self._orders_match_result():
            message = "订单已修改，当前结果与订单不一致；请重新规划后定位 SKU。"
        elif sku not in self._sku_pallets:
            message = "当前结果中没有该 SKU 的码放箱体：" + sku
        if message:
            self._clear_sku_highlight()
            self.sku_focus_label.setText(message)
            self.sku_focus_label.setToolTip(message)
            self.clear_sku_button.setText("关闭提示")
            self.sku_focus_bar.show()
            return
        self._highlighted_sku = sku
        self.canvas.highlight_sku(sku)
        if not self.follow_host_check.isChecked():
            self.play_button.setChecked(False)
            first_pallet = next(iter(self._sku_pallets[sku]))
            self.pallet_selector.setCurrentIndex(first_pallet)
            self.canvas.clear_selection()
            self.playback_slider.setValue(self.playback_slider.maximum())
        self._refresh_canvas()

    @Slot()
    def _clear_sku_highlight(self) -> None:
        self._highlighted_sku = ""
        self.canvas.highlight_sku(None)
        self.sku_focus_label.clear()
        self.sku_focus_label.setToolTip("")
        self.sku_focus_bar.hide()

    def _update_sku_focus(self) -> None:
        sku = self._highlighted_sku
        if not sku or self.result is None:
            return
        counts = self._sku_pallets.get(sku, {})
        index = self.pallet_selector.currentIndex()
        root = self.canvas.quick_view.rootObject()
        visible = int(root.property("highlightedVisibleCount")) if root is not None else 0
        pallet_ids = [str(self.result.pallets[i].pallet_id) for i in counts]
        distribution = "、".join(pallet_ids[:4])
        if len(pallet_ids) > 4:
            distribution += f"等 {len(pallet_ids)}"
        name = sku[:18] + "…" if len(sku) > 18 else sku
        text = f"SKU：{name} · 本垛显示 {visible}/{counts.get(index, 0)} 箱 · 分布第 {distribution} 垛"
        if self.follow_host_check.isChecked():
            text += "；取消跟随后可跳垛查看完整分布"
        self.sku_focus_label.setText(text)
        self.sku_focus_label.setToolTip(f"{sku}\n分布于第 {'、'.join(pallet_ids)} 垛。蓝色轮廓标记已显示的同 SKU 箱体；其他箱体柔和降色但保持真实遮挡。白色角标表示手动选中的单箱。")
        self.clear_sku_button.setText("清除高亮")
        self.sku_focus_bar.show()

    def _toggle_playback(self, playing: bool) -> None:
        if playing and (self.follow_host_check.isChecked() or not self.playback_slider.maximum()):
            self.play_button.setChecked(False)
            return
        self.play_button.setIcon(self.style().standardIcon(
            QStyle.SP_MediaPause if playing else QStyle.SP_MediaPlay))
        if playing:
            if self.playback_slider.value() >= self.playback_slider.maximum():
                self.playback_slider.setValue(0)
            self.playback_timer.start()
        else:
            self.playback_timer.stop()

    def _step_playback(self, delta: int) -> None:
        if not self.playback_slider.isEnabled():
            return  # Host-confirmed progress must not be changed by local keys.
        self.play_button.setChecked(False)
        self.playback_slider.setValue(self.playback_slider.value() + delta)

    def _advance_playback(self) -> None:
        self.playback_slider.setValue(self.playback_slider.value() + 1)
        if self.playback_slider.value() >= self.playback_slider.maximum():
            self.play_button.setChecked(False)

    def _apply_style(self) -> None:
        self.setFont(QFont("Microsoft YaHei UI", 10))
        self.setStyleSheet(
            """
            QMainWindow { background: #F5F7FA; }
            QWidget { color: #172033; font-family: "Microsoft YaHei UI", "Microsoft YaHei"; font-size: 14px; }
            QFrame#card, QFrame#logCard { background: #FFFFFF; border: 1px solid #DFE5ED; border-radius: 8px; }
            QFrame#detailPanel { background: #F3F6FA; border: 1px solid #DFE5ED; border-radius: 6px; }
            QWidget#orderContent { background: #FFFFFF; }
            QToolButton#parameterHelp { color: #446789; background: #EDF3F9; border: 1px solid #BACADB; border-radius: 9px; font-size: 12px; font-weight: bold; }
            QToolButton#parameterHelp:hover, QToolButton#parameterHelp:focus { color: #1677FF; border-color: #1677FF; }
            QLabel#pageTitle { font-size: 24px; font-weight: 700; color: #111827; }
            QLabel#subtitle { color: #6B7280; }
            QLabel#cardTitle { font-size: 16px; font-weight: 650; color: #1F2937; }
            QLabel#parameterTitle { font-size: 12px; font-weight: 650; color: #334155; }
            QLabel#statusChip { color: #087A4B; background: #E8F8F0; border-radius: 12px; padding: 6px 12px; font-weight: 600; }
            QLabel#durationChip { color: #334155; background: #EEF2F7; border-radius: 12px; padding: 6px 12px; font-weight: 600; }
            QFrame#parameterGroup { background: #F8FAFC; border: 1px solid #E5EAF1; border-radius: 9px; }
            QFrame#parameterGroup QDoubleSpinBox { padding: 1px 5px; min-height: 20px; }
            QPushButton { background: #FFFFFF; border: 1px solid #CCD6E3; border-radius: 5px; padding: 7px 10px; }
            QPushButton#linkButton { background: transparent; border: 0; color: #166AD8; padding: 5px 6px; }
            QPushButton:hover { border-color: #6A9FF8; background: #F4F8FF; }
            QPushButton#primaryButton { background: #1677FF; color: white; border: 0; font-weight: 650; padding: 9px 18px; }
            QPushButton#primaryButton:hover { background: #0F68E5; }
            QPushButton:disabled { background: #E5E7EB; color: #9CA3AF; }
            QMenu { background: #FFFFFF; border: 1px solid #CCD3DE; padding: 4px; }
            QMenu::item { padding: 8px 18px; }
            QMenu::item:selected { background: #EEF4FF; color: #0A66D8; }
            QTableWidget, QPlainTextEdit { background: #FFFFFF; alternate-background-color: #F8FAFD; border: 1px solid #DDE3EC; border-radius: 3px; gridline-color: #E8ECF2; selection-background-color: #E8F1FF; selection-color: #163762; }
            QHeaderView::section { background: #F2F5F9; border: 0; border-bottom: 1px solid #DDE3EC; padding: 7px; font-weight: 600; }
            QDoubleSpinBox, QComboBox { background: #FFFFFF; border: 1px solid #CCD3DE; border-radius: 7px; padding: 5px 8px; min-height: 24px; }
            QProgressBar { background: #E8ECF2; border: 0; border-radius: 5px; text-align: center; height: 10px; }
            QProgressBar::chunk { background: #1677FF; border-radius: 5px; }
            QSplitter::handle { background: transparent; width: 10px; }
            QSplitter::handle:horizontal { width: 10px; }
            QSlider::groove:horizontal { background: #DDE4EE; height: 6px; border-radius: 3px; }
            QSlider::sub-page:horizontal { background: #1677FF; border-radius: 3px; }
            QSlider::handle:horizontal { background: #1677FF; border: 2px solid #FFFFFF; width: 16px; margin: -6px 0; border-radius: 9px; }
            QScrollArea { background: transparent; border: 0; }
            QLineEdit { background: #FFFFFF; border: 1px solid #1677FF; padding: 4px; }
            """
        )

    @Slot()
    def _import_order(self) -> None:
        path, _filter = QFileDialog.getOpenFileName(
            self,
            "选择订单",
            str(Path.cwd() / "input"),
            "Excel 工作簿 (*.xlsx)",
        )
        if not path:
            return
        try:
            self.orders = self.engine.load_order(path)
        except Exception as exc:
            QMessageBox.critical(self, "订单导入失败", str(exc))
            return
        self._populate_orders()
        self._append_log(f"已导入订单：{path}，共 {len(self.orders)} 种规格。")

    @Slot()
    def _generate_sample(self) -> None:
        self.orders = generate_orders(42, 6)
        self._populate_orders()
        self._append_log("已生成随机种子 42 的确定性样例。")

    def _populate_orders(self, result: Optional[PackingResult] = None) -> None:
        blocker = QSignalBlocker(self.order_table)
        self.order_table.setRowCount(len(self.orders))
        try:
            if result is not None and result.sku_layer_analysis:
                analyses = {item["order_id"]: item for item in result.sku_layer_analysis}
            else:
                analyses = {
                    item.order_id: item.to_dict()
                    for item in analyze_order(
                        result.pallet if result is not None else PalletSpec(
                            self.pallet_length.value(), self.pallet_width.value(),
                            self.pallet_height.value()),
                        self.orders,
                        box_gap=result.box_gap if result is not None else self.box_gap.value(),
                        coverage_threshold=(result.full_layer_coverage_threshold if result is not None
                                            else self.layer_threshold.value()))}
        except ValueError:
            analyses = {}
        for row, order in enumerate(self.orders):
            analysis = analyses.get(order.order_id)
            priority = (analysis or {}).get("foundation_priority")
            qualification = {"full_layers": "整层优先", "with_remainder": "余数候选", "none": "否"}.get(
                priority, "是（旧规则）" if analysis and analysis.get("eligible_foundation") else "否")
            values = (
                order.order_id,
                f"{order.length:g}",
                f"{order.width:g}",
                f"{order.height:g}",
                str(order.quantity),
                str(analysis["max_boxes_per_layer"]) if analysis else "—",
                f"{analysis['coverage_ratio']:.1%}" if analysis else "—",
                qualification,
            )
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                if analysis and column >= 5:
                    members = "、".join(analysis.get("group_members", [order.order_id]))
                    threshold = analysis.get("coverage_threshold", result.full_layer_coverage_threshold
                                             if result is not None else self.layer_threshold.value())
                    detail = ("服务/结果分析" if result is not None else "当前输入预分析")
                    detail += f"；阈值 {threshold:.1%}\n同尺寸组：{members}"
                    if "group_quantity" in analysis:
                        detail += (f"\n合计 {analysis['group_quantity']} 箱："
                                   f"{analysis['full_layers']} 整层＋{analysis['remainder']} 箱余数")
                    if "realized_complete_layers" in analysis:
                        detail += f"\n结果实际形成 {analysis['realized_complete_layers']} 个完整层"
                    item.setToolTip(detail)
                if column > 0:
                    item.setTextAlignment(Qt.AlignCenter)
                self.order_table.setItem(row, column, item)
        del blocker
        if self.order_table.currentRow() < 0 and self.order_table.rowCount():
            self.order_table.selectRow(0)
        self._update_order_detail()
        self._update_result_state()

    def _on_order_input_changed(self, _row: int, column: int) -> None:
        if column < 5:
            # Do not present a capacity computed for a different size/quantity
            # as if it were a fresh analysis after editing.
            with QSignalBlocker(self.order_table):
                for derived in (5, 6, 7):
                    item = self.order_table.item(_row, derived)
                    if item is not None:
                        item.setText("待计算")
                        item.setToolTip("订单已编辑，重新规划后刷新预分析。")
            self._update_order_detail()
            self._update_result_state()

    def _update_result_state(self, *_args: object) -> None:
        """Compare editable inputs with the displayed result, not a sticky dirty flag."""
        self.export_result_button.setEnabled(self.result is not None)
        if self.result is None:
            self.result_state_label.hide()
            return
        result = self.result
        try:
            orders = self._orders_from_table()
            config = self._planning_config()
            changed = sorted(orders, key=lambda item: item.order_id) != sorted(
                result.orders, key=lambda item: item.order_id
            ) or any((
                config.pallet != result.pallet,
                config.gripper != result.gripper,
                config.support_ratio != result.support_ratio_threshold,
                config.box_gap != result.box_gap,
                config.full_layer_coverage_threshold != result.full_layer_coverage_threshold,
                config.transition_height_factor != result.transition_height_factor,
                config.transition_horizontal_factor != result.transition_horizontal_factor,
                config.squeeze_risk_clearance != result.squeeze_risk_clearance,
                config.time_limit_seconds != result.time_limit_seconds,
                config.max_search_nodes != result.max_search_nodes,
                config.strict_construction_height != result.strict_construction_height,
            ))
        except (ValueError, TypeError):
            changed = True
        self.result_state_label.setVisible(changed)
        if self._highlighted_sku and not self._orders_match_result():
            self._clear_sku_highlight()
        self.export_result_button.setToolTip(
            "当前输入与结果不一致；导出的是当前显示的上次结果"
            if changed else "导出当前显示的规划结果"
        )

    def _planning_config(self) -> PlanningConfig:
        return PlanningConfig(
            pallet=PalletSpec(
                self.pallet_length.value(),
                self.pallet_width.value(),
                self.pallet_height.value(),
            ),
            gripper=GripperSpec(
                self.gripper_length.value(),
                self.gripper_width.value(),
                self.gripper_clearance.value(),
                self.gripper_contact_height.value(),
                self.gripper_body_height.value(),
                self._settings.get('gripper_geometry_mode', 'fixed'),
            ),
            box_gap=self.box_gap.value(),
            support_ratio=self.support_ratio.value(),
            full_layer_coverage_threshold=self.layer_threshold.value(),
            squeeze_risk_clearance=self.squeeze_risk_clearance.value(),
            transition_height_factor=self.transition_height_factor.value(),
            transition_horizontal_factor=self.transition_horizontal_factor.value(),
            time_limit_seconds=(self.time_limit.value() or None),
            max_search_nodes=(int(self.node_limit.value()) or None),
            strict_construction_height=True,
        )

    @Slot()
    def _start_planning(self) -> None:
        if not self.orders or self._thread is not None or not self._service_ready:
            return
        try:
            config = self._planning_config()
        except ValueError as exc:
            QMessageBox.warning(self, "参数无效", str(exc))
            return

        try:
            self.orders = self._orders_from_table()
        except ValueError as exc:
            QMessageBox.warning(self, "订单无效", str(exc))
            return
        self.progress.setValue(0)
        self._planning_started_at = time.perf_counter()
        self.duration_label.setText("总耗时：计算中…")
        self.optimize_button.setEnabled(False)
        self.open_result_button.setEnabled(False)
        self.cancel_button.setEnabled(True)
        self.status_label.setText("● 规划中")
        self._append_log(
            f"已向算法服务提交整单规划：{len(self.orders)} 种规格，"
            f"{sum(order.quantity for order in self.orders)} 箱。"
        )
        if config.strict_construction_height:
            self._append_log("严格施工高度模式已启用；同SKU仍连续码放，可能改变垛数与垛高。")

        thread = QThread(self)
        preflight = self._service_monitor.runtime.require_ready if self._service_monitor is not None else None
        worker = PlanningWorker(self.engine, self.orders, config, preflight=preflight)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.progress.connect(self._on_progress)
        worker.completed.connect(self._on_completed)
        worker.failed.connect(self._on_failed)
        worker.completed.connect(thread.quit)
        worker.failed.connect(thread.quit)
        thread.finished.connect(worker.deleteLater)
        thread.finished.connect(thread.deleteLater)
        thread.finished.connect(self._release_worker)
        self._thread = thread
        self._worker = worker
        thread.start()

    @Slot(int, int)
    def _on_progress(self, current: int, total: int) -> None:
        self.progress.setValue(round(100 * current / max(total, 1)))

    @Slot(int, float)
    def _on_pallet_ready(self, pallet_id: int, progress: float) -> None:
        self._append_log(
            f"第 {pallet_id} 垛已封存，整单规划进度 {progress:.1%}。"
        )

    @Slot(object)
    def _on_completed(self, result: PackingResult) -> None:
        self.play_button.setChecked(False)
        self.result = result
        self._reset_result_inspection()
        self.orders = list(result.orders)
        self._populate_orders(result)
        total_seconds = self._finish_timing(result.runtime_seconds)
        self.progress.setValue(100)
        self.status_label.setText("● 规划完成")
        self._refresh_plan_availability()
        self.cancel_button.setEnabled(False)
        self.pallet_selector.blockSignals(True)
        self.pallet_selector.clear()
        self.pallet_selector.addItems(
            [f"第 {plan.pallet_id} 垛" for plan in result.pallets]
        )
        self.pallet_selector.blockSignals(False)
        self.pallet_selector.setCurrentIndex(0)
        self._configure_playback()
        self._refresh_canvas()
        self._append_log(
            f"规划完成：{result.pallet_count} 垛，{result.box_count} 箱，"
            f"体积利用率 {result.overall_utilization:.1%}，"
            f"总耗时 {total_seconds:.2f} 秒（算法 {result.runtime_seconds:.2f} 秒）。"
        )

    @Slot(str)
    def _on_failed(self, message: str) -> None:
        self._finish_timing()
        self.status_label.setText("● 规划失败")
        self._refresh_plan_availability()
        self.cancel_button.setEnabled(False)
        self._append_log(f"规划失败：{message}")
        QMessageBox.critical(self, "码垛规划失败", message)

    @Slot()
    def _release_worker(self) -> None:
        self._thread = None
        self._worker = None
        self.open_result_button.setEnabled(not self.follow_host_check.isChecked())
        self._refresh_plan_availability()

    @Slot()
    def _configure_playback(self) -> None:
        enabled = bool(self.result and self.result.pallets) and not self.follow_host_check.isChecked()
        for button in (self.previous_button, self.play_button, self.next_button):
            button.setEnabled(enabled)
        self.pallet_count_label.setText(f"共 {len(self.result.pallets)} 垛" if self.result else "暂无结果")
        if self.result is None or not self.result.pallets:
            self.playback_slider.setRange(0, 0)
            self.playback_label.setText("0 / 0")
            self.selection_label.setText("暂无纸箱")
            self.placement_coordinates.clear()
            self.placement_coordinates.setToolTip("")
            self.selection_label.setToolTip("")
            self.canvas.clear_result()
            return
        index = max(0, self.pallet_selector.currentIndex())
        count = len(self.result.pallets[index].placements)
        self.playback_slider.setRange(0, count)
        self.playback_slider.setValue(count)

    def _refresh_canvas(self, *_signal_args: object) -> None:
        if self.result is None or not self.result.pallets:
            return
        index = max(0, self.pallet_selector.currentIndex())
        index = min(index, len(self.result.pallets) - 1)
        count = len(self.result.pallets[index].placements)
        if self.playback_slider.maximum() != count:
            if self.follow_host_check.isChecked():
                self.playback_slider.setRange(0, count)
            else:
                self._configure_playback()
        following = self.follow_host_check.isChecked() and self._host_station_id is not None
        visible = (
            max(0, min(self._live_placed_count, count))
            if following
            else self.playback_slider.value()
        )
        active_index = self._live_active_index if following else None
        self.playback_label.setText(
            f"已码放 {visible} / {count}" if following else f"{visible} / {count}"
        )
        self.canvas.show_result(
            self.result,
            index,
            visible,
            self.gripper_check.isChecked(),
            self.labels_check.isChecked(),
            self.transition_check.isChecked(),
            active_index,
        )
        placements = sorted(self.result.pallets[index].placements, key=lambda box: box.sequence)
        current = active_index if active_index is not None else visible - 1
        selected = self.canvas.selected_placement
        if selected is not None:
            self._show_box_information(selected, manual=True)
        elif 0 <= current < len(placements):
            self._show_box_information(placements[current], manual=False)
        else:
            self.selection_label.setText("尚未码放纸箱")
            self.selection_label.setToolTip("")
            self.placement_coordinates.clear()
            self.placement_coordinates.setToolTip("")
        self._update_sku_focus()

    @Slot()
    def _save_planning_settings(self) -> None:
        try:
            self._planning_config()  # Validate before replacing the saved settings.
            values = {name: getattr(self, name).value() for name in (
                "pallet_length", "pallet_width", "pallet_height", "box_gap",
                "support_ratio", "layer_threshold", "time_limit", "node_limit",
                "squeeze_risk_clearance", "transition_height_factor", "transition_horizontal_factor",
                "gripper_length", "gripper_width", "gripper_clearance",
                "gripper_contact_height", "gripper_body_height")}
            values["show_gripper"] = self.gripper_check.isChecked()
            # Preserve legacy request metadata without exposing equipment modes
            # as controls in the general-purpose Viewer.
            values['gripper_geometry_mode'] = self._settings.get('gripper_geometry_mode', 'fixed')
            values["strict_construction_height"] = True
            path = save_ui_settings(values)
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "保存设置失败", str(exc))
            return
        self._settings.update(values)
        self._append_log(f"规划参数已保存：{path}；下次启动自动恢复。算法服务配置未修改。")

    @Slot(bool)
    def bind_host(self, path) -> None:
        """Explicit binding only; an in-progress independent plan is never interrupted."""
        if self._thread is not None:
            raise ValueError('Viewer正在独立规划，完成或取消本次规划后再切换Host联动。')
        from palletizing_viewer.live_status import load_host_viewer_status
        path = Path(path).resolve()
        load_host_viewer_status(path)
        if self._host_status_monitor is not None:
            self._host_status_monitor.stop()
            self._host_status_monitor.deleteLater()
        self._host_status_path = path
        self._host_status = None
        self._host_result_path = ''
        self._host_station_id = None
        self._host_status_monitor = HostStatusMonitor(path, parent=self)
        self._host_status_monitor.status_changed.connect(self._on_host_status_changed)
        self._host_status_monitor.read_failed.connect(self._on_host_status_failed)
        self.follow_host_check.setEnabled(True)
        self.follow_host_check.setChecked(True)
        self._set_follow_host(True)
        self._host_status_monitor.start()

    def _set_follow_host(self, enabled: bool) -> None:
        self.play_button.setChecked(False)
        for button in (self.previous_button, self.play_button, self.next_button):
            button.setEnabled(not enabled and bool(self.result and self.result.pallets))
        self.host_station_selector.setEnabled(enabled)
        self.pallet_selector.setEnabled(not enabled)
        self.playback_slider.setEnabled(not enabled)
        self.import_button.setEnabled(not enabled)
        self.sample_button.setEnabled(not enabled)
        self.open_result_button.setEnabled(not enabled and self._thread is None)
        self._refresh_plan_availability()
        if enabled:
            if self._host_status_path is None:
                self.host_link_label.setText("Host：未配置状态文件")
                return
            self._apply_host_status()
        else:
            self._host_station_id = None
            self._live_active_index = None
            self.host_link_label.setText("Host：未跟随")
            if self.progress.maximum() == 0:
                self.progress.setRange(0, 100)
                self.progress.setValue(0)
            self._refresh_canvas()

    @Slot(object)
    def _on_host_status_changed(self, payload: object) -> None:
        if not isinstance(payload, dict):
            return
        self._host_status = payload
        if self.follow_host_check.isChecked():
            self._apply_host_status()

    @Slot(str)
    def _on_host_status_failed(self, message: str) -> None:
        if self.follow_host_check.isChecked():
            self.host_link_label.setText("Host：状态不可用")
        self._append_log(message)

    @Slot()
    def _apply_host_status(self, *_signal_args: object) -> None:
        if not self.follow_host_check.isChecked():
            return
        payload = self._host_status
        if not isinstance(payload, dict):
            self.host_link_label.setText("Host：等待状态文件")
            return
        stations = payload.get("stations", {})
        requested = int(self.host_station_selector.currentData() or 0)
        station_id: Optional[int] = requested or None
        if station_id is None:
            active = payload.get("active_station_id")
            if active is not None and str(active) in stations:
                station_id = int(active)
            elif self._host_station_id is not None:
                previous = stations.get(str(self._host_station_id), {})
                if previous.get("task_id") or previous.get("result_path"):
                    station_id = self._host_station_id
            if station_id is None:
                for candidate in (1, 2):
                    item = stations.get(str(candidate), {})
                    if item.get("task_id") or item.get("result_path"):
                        station_id = candidate
                        break
        if station_id is None or not isinstance(stations.get(str(station_id)), dict):
            self._host_station_id = None
            self.host_link_label.setText("Host：空闲")
            self.status_label.setText("● Host 空闲")
            return

        station = stations[str(station_id)]
        self._host_station_id = station_id
        state = str(station.get("state") or "UNKNOWN")
        online = bool(payload.get("host_online", True))
        order_name = str(station.get("order_name") or "")
        task_id = str(station.get("task_id") or "")
        result_path = str(station.get("result_path") or "")
        prefix = "Host" if online else "Host已退出 · 最后状态"
        detail = order_name or task_id or "暂无订单"
        self.host_link_label.setText(
            "{} · 工位{} · {} · {}".format(prefix, station_id, state, detail)
        )
        self.status_label.setText("● Host · 工位{} {}".format(station_id, state))

        if not result_path:
            planning = payload.get("planning")
            if isinstance(planning, dict):
                self.progress.setRange(0, 0)
                self.status_label.setText("● Host · 订单计算中")
            return
        try:
            resolved = str(Path(result_path).resolve())
            if resolved != self._host_result_path:
                result = packing_result_from_contract(resolved)
                self.result = result
                self._reset_result_inspection()
                self.orders = list(result.orders)
                self._populate_orders(result)
                self.pallet_selector.blockSignals(True)
                self.pallet_selector.clear()
                self.pallet_selector.addItems(
                    [f"第 {plan.pallet_id} 垛" for plan in result.pallets]
                )
                self.pallet_selector.blockSignals(False)
                self._host_result_path = resolved
                self._append_log("已跟随Host加载结果：{}".format(resolved))
        except Exception as exc:
            self.host_link_label.setText("Host：结果读取失败")
            self._append_log("Host结果读取失败：{}".format(exc))
            return
        if self.result is None or not self.result.pallets:
            return

        pallet_no = station.get("pallet_no")
        pallet_index = next(
            (
                index
                for index, plan in enumerate(self.result.pallets)
                if int(plan.pallet_id) == int(pallet_no)
            ),
            0,
        ) if pallet_no is not None else 0
        self.pallet_selector.blockSignals(True)
        self.pallet_selector.setCurrentIndex(pallet_index)
        self.pallet_selector.blockSignals(False)
        count = len(self.result.pallets[pallet_index].placements)
        placed = max(0, min(int(station.get("placed_count", 0)), count))
        active_index_value = station.get("active_index")
        active_index = (
            int(active_index_value) if active_index_value is not None else None
        )
        if active_index is not None and not 0 <= active_index < count:
            active_index = None
        self._live_placed_count = placed
        self._live_active_index = active_index
        self.playback_slider.blockSignals(True)
        self.playback_slider.setRange(0, count)
        self.playback_slider.setValue(placed)
        self.playback_slider.blockSignals(False)
        self.progress.setRange(0, 100)
        self.progress.setValue(round(100 * placed / max(count, 1)))
        self._refresh_canvas()

    @Slot()
    def _reset_3d_view(self) -> None:
        self.canvas.reset_view()

    @Slot(object)
    def _on_box_selected(self, placement: object) -> None:
        self._show_box_information(placement, manual=True)

    def _show_box_information(self, placement: object, *, manual: bool) -> None:
        if placement is None:
            self.selection_label.setText("未选中纸箱")
            self.selection_label.setToolTip("")
            self.placement_coordinates.clear()
            self.placement_coordinates.setToolTip("")
            return
        self.selection_label.setText(
            ("已选箱 " if manual else "当前箱 ") +
            "#{sequence}  {order}  ·  {length:g}×{width:g}×{height:g} mm  ·  支撑 {support:.1%}".format(
                sequence=placement.sequence,
                order=(placement.order_id[:22] + "…" if len(placement.order_id) > 22 else placement.order_id),
                length=placement.length,
                width=placement.width,
                height=placement.height,
                support=placement.support_ratio,
            )
        )
        self.selection_label.setToolTip(
            f"{placement.order_id}\n箱底最小角点 XYZ=({placement.x:g}, {placement.y:g}, {placement.z:g}) mm\n"
            f"码放位姿：{placement.placement_pose}\n过渡位姿：{placement.transition_pose}")
        x, y, z = placement.placement_pose[:3]
        self.placement_coordinates.setText(
            f"码放点（上表面中心）  X={x:.1f}   Y={y:.1f}   Z={z:.1f} mm"
        )
        self.placement_coordinates.setToolTip(
            "托盘用户原点下的右手坐标；不是三维场景坐标。\n"
            f"原始码放位姿：{placement.placement_pose}\n过渡位姿：{placement.transition_pose}"
        )

    @Slot(str, bool)
    def _on_renderer_backend(self, name: str, accelerated: bool) -> None:
        self.renderer_label.setText(
            "3D：{}{}".format(name, " · GPU" if accelerated else " · 软件渲染")
        )
        self.renderer_label.setStyleSheet(
            "color:#087A4B;" if accelerated else "color:#B45309;"
        )

    def _append_log(self, message: str) -> None:
        self.log_view.appendPlainText(message)
        self.log_toggle.setToolTip(message)

    def _finish_timing(self, algorithm_seconds: Optional[float] = None) -> float:
        if self._planning_started_at is None:
            elapsed = max(0.0, float(algorithm_seconds or 0.0))
            self.duration_label.setText(
                f"结果耗时：{elapsed:.2f} 秒" if elapsed else "总耗时：—"
            )
            return elapsed
        elapsed = max(0.0, time.perf_counter() - self._planning_started_at)
        self._planning_started_at = None
        self.duration_label.setText(f"总耗时：{elapsed:.2f} 秒")
        return elapsed

    @Slot()
    def _cancel_planning(self) -> None:
        if self._worker is not None:
            self._worker.cancel()
            self._append_log("已请求取消算法任务；等待服务确认。")

    def _add_order_row(self) -> None:
        row = self.order_table.rowCount()
        self.order_table.insertRow(row)
        for column, value in enumerate((f"SKU-{row + 1}", "400", "300", "250", "1")):
            self.order_table.setItem(row, column, QTableWidgetItem(value))
        self._update_result_state()
        self.order_table.selectRow(row)

    def _remove_order_rows(self) -> None:
        for row in sorted({item.row() for item in self.order_table.selectedItems()}, reverse=True):
            self.order_table.removeRow(row)
        self._update_result_state()
        self._update_order_detail()

    def _orders_from_table(self) -> List[Order]:
        orders = []
        for row in range(self.order_table.rowCount()):
            values = [
                self.order_table.item(row, column).text().strip()
                if self.order_table.item(row, column) is not None
                else ""
                for column in range(5)
            ]
            try:
                orders.append(
                    Order(values[0], float(values[1]), float(values[2]), float(values[3]), int(values[4]))
                )
            except (TypeError, ValueError) as exc:
                raise ValueError("订单第{}行数据无效。".format(row + 1)) from exc
        if not orders:
            raise ValueError("订单不能为空。")
        return orders

    def _open_result_json(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "打开标准结果", str(Path.cwd()), "JSON (*.json)")
        if not path:
            return
        try:
            self._on_completed(packing_result_from_contract(path))
        except Exception as exc:
            QMessageBox.critical(self, "结果读取失败", str(exc))

    def _export_json(self) -> None:
        if self.result is None:
            QMessageBox.information(self, "暂无结果", "请先完成规划或打开结果JSON。")
            return
        path, _ = QFileDialog.getSaveFileName(self, "导出标准结果", "pallet_result.json", "JSON (*.json)")
        if path:
            Path(path).write_text(
                json.dumps(result_to_contract(self.result), ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )

    def _export_excel(self) -> None:
        if self.result is None:
            QMessageBox.information(self, "暂无结果", "请先完成规划或打开结果JSON。")
            return
        path, _ = QFileDialog.getSaveFileName(self, "导出码垛结果", "pallet_result.xlsx", "Excel (*.xlsx)")
        if path:
            export_result_excel(self.result, path)

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt API name.
        self.playback_timer.stop()
        if self._host_status_monitor is not None:
            self._host_status_monitor.stop()
        if self._worker is not None:
            self._worker.cancel()
        if self._thread is not None:
            if not self._thread.wait(5000):
                self.status_label.setText("● 正在安全停止规划")
                self._append_log("正在取消规划，请稍候再关闭窗口。")
                event.ignore()
                return
        super().closeEvent(event)
        if event.isAccepted():
            self._closing = True
            if self._service_monitor is not None:
                self._service_monitor.stop()
            app = QApplication.instance()
            if app is not None:
                app.quit()


def main(
    *,
    host_status_path: Optional[Path] = None,
    follow_host: bool = False,
) -> int:
    os.environ.setdefault("QSG_INFO", "1")
    instance_guard = SingleInstanceGuard(
        VIEWER_INSTANCE_NAME,
        VIEWER_WINDOW_TITLE,
    )
    if not instance_guard.acquire():
        if follow_host and host_status_path is not None:
            app = QApplication.instance() or QApplication(sys.argv)
            from palletizing_viewer.host_link import request_binding
            error = request_binding(host_status_path)
            if error:
                app = QApplication.instance() or QApplication(sys.argv)
                QMessageBox.warning(None, 'Viewer联动未切换', error)
        instance_guard.activate_existing_window()
        return 0
    try:
        app = QApplication.instance() or QApplication(sys.argv)
        app.setApplicationName("纸箱混合码垛工作台")
        app.setOrganizationName("Palletizing Next")
        window = WorkbenchWindow(
            host_status_path=host_status_path,
            follow_host=follow_host,
            manage_service=True,
        )
        from palletizing_viewer.host_link import HostLinkServer
        window._host_link_server = HostLinkServer(window)
        window.show()
        window.raise_()
        window.activateWindow()
        return app.exec()
    finally:
        instance_guard.release()
