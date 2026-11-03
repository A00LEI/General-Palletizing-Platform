from __future__ import annotations

import logging
from bisect import bisect_left
from pathlib import Path
import tempfile
from typing import Optional

from PySide6.QtCore import QEvent, QMetaObject, QTimer, Qt, QUrl, Signal, Slot
from PySide6.QtGui import QColor, QImage, QShowEvent
from PySide6.QtQuick import QQuickView, QSGRendererInterface
from PySide6.QtWidgets import QLabel, QStackedLayout, QWidget

from palletizing_algorithm import PackingResult, Placement
from palletizing_algorithm.environment import data_root
from palletizing_viewer.visualization import (
    CARTON_BAND_INSTANCE_COUNT, build_carton_detail_xml, build_instance_xml, build_scene_payload,
)


LOGGER = logging.getLogger("palletizing.viewer.qtquick3d")


class Pallet3DView(QWidget):
    """GPU-backed pallet scene embedded in the existing QWidget application."""

    box_selected = Signal(object)
    playback_step_requested = Signal(int)
    backend_changed = Signal(str, bool)
    qml_error = Signal(str)

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setMinimumSize(540, 200)
        self._result: Optional[PackingResult] = None
        self._pallet_index = -1
        self._placements: list[Placement] = []
        self._boxes = []
        self._highlight_sku = ""
        self._highlight_cache = {}
        self._highlight_indices = []
        self._pending_view: Optional[
            tuple[PackingResult, int, int, bool, bool, bool, int]
        ] = None
        self._generation = 0
        self._closed = False

        project_root = data_root()
        cache_root = project_root / "runtime" / "cache" / "viewer_qtquick3d"
        cache_root.mkdir(parents=True, exist_ok=True)
        self._temporary = tempfile.TemporaryDirectory(
            prefix="scene_", dir=str(cache_root)
        )
        self._empty_instances = Path(self._temporary.name) / "empty.xml"
        self._empty_instances.write_text("<InstanceTable />", encoding="utf-8")

        self._quick_view = QQuickView()
        self._quick_view.setResizeMode(QQuickView.ResizeMode.SizeRootObjectToView)
        self._quick_view.setColor(QColor("#F7F9FC"))
        self._quick_view.statusChanged.connect(self._on_qml_status)
        self._quick_view.sceneGraphInitialized.connect(
            self._report_backend,
            Qt.ConnectionType.DirectConnection,
        )

        self._container = QWidget.createWindowContainer(self._quick_view, self)
        self._container.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        # Native Quick windows receive keys separately from their QWidget host.
        # Scope navigation to this view, not the order table or parameter editors.
        self._quick_view.installEventFilter(self)
        self._container.installEventFilter(self)
        self.installEventFilter(self)
        self.setToolTip("点击三维区后，← / ↓ 上一箱，→ / ↑ 下一箱")
        self._error_label = QLabel(
            "Qt Quick 3D场景加载失败\n请查看运行日志和显卡驱动。",
            self,
        )
        self._error_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._error_label.setStyleSheet(
            "background:#FFF4F4;color:#A61B1B;border:1px solid #F0B8B8;"
        )
        stack = QStackedLayout(self)
        stack.setContentsMargins(0, 0, 0, 0)
        stack.addWidget(self._container)
        stack.addWidget(self._error_label)
        self._stack = stack

        qml_path = Path(__file__).resolve().parent / "qml" / "PalletScene.qml"
        self._quick_view.setSource(QUrl.fromLocalFile(str(qml_path)))
        self.highlight_sku(None)

    @property
    def quick_view(self) -> QQuickView:
        return self._quick_view

    @property
    def qml_ready(self) -> bool:
        return self._quick_view.status() == QQuickView.Status.Ready

    @property
    def renderer_name(self) -> str:
        return self._graphics_api_name(self._current_graphics_api())

    def show_result(
        self,
        result: PackingResult,
        pallet_index: int,
        visible_count: Optional[int],
        show_gripper: bool,
        show_labels: bool = True,
        show_transition: bool = True,
        active_index: Optional[int] = None,
    ) -> None:
        if not 0 <= pallet_index < len(result.pallets):
            return
        total = len(result.pallets[pallet_index].placements)
        visible = total if visible_count is None else max(0, min(visible_count, total))
        active = visible - 1 if active_index is None else int(active_index)
        active = active if 0 <= active < total else -1
        if not self.qml_ready or self._quick_view.rootObject() is None:
            self._pending_view = (
                result,
                pallet_index,
                visible,
                show_gripper,
                show_labels,
                show_transition,
                active,
            )
            return

        scene_changed = result is not self._result or pallet_index != self._pallet_index
        if scene_changed:
            self._load_scene(result, pallet_index)
        root = self._quick_view.rootObject()
        if root is None:
            return
        root.setProperty("visibleCount", visible)
        root.setProperty("activeIndex", active)
        root.setProperty("showGripper", bool(show_gripper))
        root.setProperty("showLabels", bool(show_labels))
        root.setProperty("showTransition", bool(show_transition))
        if int(root.property("selectedIndex")) >= visible:
            self.clear_selection()
        self._update_highlight_visibility()

    @property
    def selected_placement(self) -> Optional[Placement]:
        root = self._quick_view.rootObject()
        if root is not None:
            index = int(root.property("selectedIndex"))
            if 0 <= index < min(int(root.property("visibleCount")), len(self._placements)):
                return self._placements[index]
        return None

    def clear_selection(self) -> None:
        root = self._quick_view.rootObject()
        if root is not None:
            root.setProperty("selectedIndex", -1)
        self.box_selected.emit(None)

    def highlight_sku(self, order_id: Optional[str]) -> None:
        """One cached GPU batch per SKU/pallet; playback only clips its count."""
        self._highlight_sku = order_id or ""
        root = self._quick_view.rootObject()
        if root is None:
            return
        sku = self._highlight_sku
        if not sku or not self._boxes:
            self._highlight_indices = []
            root.setProperty("skuOutlineSource", QUrl.fromLocalFile(str(self._empty_instances)))
        else:
            if sku not in self._highlight_cache:
                indices = [i for i, box in enumerate(self._boxes) if box["orderId"] == sku]
                path = Path(self._temporary.name) / f"highlight_{self._generation}_{len(self._highlight_cache)}.xml"
                path.write_text(build_carton_detail_xml([self._boxes[i] for i in indices], "highlight"), encoding="utf-8")
                self._highlight_cache[sku] = (path, indices)
            path, self._highlight_indices = self._highlight_cache[sku]
            root.setProperty("skuOutlineSource", QUrl.fromLocalFile(str(path)))
        root.setProperty("highlightedOrderId", sku)
        root.setProperty("highlightedSkuIndex", next(
            (box["skuIndex"] for box in self._boxes if box["orderId"] == sku), -1,
        ))
        self._update_highlight_visibility()

    def _update_highlight_visibility(self) -> None:
        root = self._quick_view.rootObject()
        if root is not None:
            root.setProperty("highlightedVisibleCount", bisect_left(
                self._highlight_indices, int(root.property("visibleCount")),
            ))

    def reset_view(self) -> None:
        root = self._quick_view.rootObject()
        if root is not None:
            QMetaObject.invokeMethod(root, "resetCamera")

    def clear_result(self) -> None:
        self._result = None
        self._pallet_index = -1
        self._placements = []
        self._boxes = []
        self._highlight_cache.clear()
        self.highlight_sku(None)
        self._pending_view = None
        root = self._quick_view.rootObject()
        if root is not None:
            root.setProperty("visibleCount", 0)
            root.setProperty("activeIndex", -1)
            root.setProperty("selectedIndex", -1)
            root.setProperty("boxData", [])
            root.setProperty("orderLegend", [])
            root.setProperty("usedHeight", 0)

    def grab_image(self) -> QImage:
        return self._quick_view.grabWindow()

    def eventFilter(self, watched, event) -> bool:  # noqa: N802 - Qt API name.
        if event.type() == QEvent.Type.MouseButtonPress and watched is self._quick_view:
            self._container.setFocus(Qt.FocusReason.MouseFocusReason)
        if (
            event.type() in (QEvent.Type.ShortcutOverride, QEvent.Type.KeyPress)
            and event.modifiers() == Qt.KeyboardModifier.NoModifier
        ):
            delta = {
                Qt.Key.Key_Left: -1,
                Qt.Key.Key_Down: -1,
                Qt.Key.Key_Right: 1,
                Qt.Key.Key_Up: 1,
            }.get(event.key())
            if delta is not None:
                event.accept()
                if event.type() == QEvent.Type.KeyPress:
                    self.playback_step_requested.emit(delta)
                return True
        return super().eventFilter(watched, event)

    def _load_scene(self, result: PackingResult, pallet_index: int) -> None:
        payload = build_scene_payload(result, pallet_index)
        self._result = result
        self._pallet_index = pallet_index
        self._placements = sorted(
            result.pallets[pallet_index].placements,
            key=lambda item: item.sequence,
        )
        self._boxes = payload["boxes"]
        self._highlight_cache.clear()
        self._generation += 1
        instance_path = (
            Path(self._temporary.name) / "instances_{:04d}.xml".format(self._generation)
        )
        instance_path.write_text(
            build_instance_xml(payload["boxes"], kraft=True),
            encoding="utf-8",
        )

        root = self._quick_view.rootObject()
        if root is None:
            return
        root.setProperty("boxData", payload["boxes"])
        root.setProperty("orderLegend", payload["orderLegend"])
        root.setProperty("palletLength", payload["palletLength"])
        root.setProperty("palletWidth", payload["palletWidth"])
        root.setProperty("palletHeight", payload["palletHeight"])
        root.setProperty("usedHeight", payload["usedHeight"])
        root.setProperty("selectedIndex", -1)
        root.setProperty("instanceSource", QUrl.fromLocalFile(str(instance_path)))
        root.setProperty("bandInstancesPerBox", CARTON_BAND_INSTANCE_COUNT)
        for kind in ("bands", "tape", "edges"):
            path = Path(self._temporary.name) / f"{kind}_{self._generation:04d}.xml"
            path.write_text(build_carton_detail_xml(payload["boxes"], kind), encoding="utf-8")
            root.setProperty(kind + "Source", QUrl.fromLocalFile(str(path)))
        QMetaObject.invokeMethod(root, "resetCamera")
        self.box_selected.emit(None)
        self.highlight_sku(self._highlight_sku)

    @Slot(QQuickView.Status)
    def _on_qml_status(self, status: QQuickView.Status) -> None:
        if status == QQuickView.Status.Error:
            details = "\n".join(str(error) for error in self._quick_view.errors())
            LOGGER.error("Qt Quick 3D QML load failed:\n%s", details)
            self._error_label.setText(
                "Qt Quick 3D场景加载失败\n{}".format(details or "未知错误")
            )
            self._stack.setCurrentWidget(self._error_label)
            self.qml_error.emit(details)
            return
        if status != QQuickView.Status.Ready:
            return
        self._stack.setCurrentWidget(self._container)
        root = self._quick_view.rootObject()
        if root is not None:
            signal = getattr(root, "boxPicked", None)
            if signal is not None:
                signal.connect(self._on_box_picked)
        if self._pending_view is not None:
            pending = self._pending_view
            self._pending_view = None
            self.show_result(*pending)
        QTimer.singleShot(0, self._report_backend)

    @Slot(int)
    def _on_box_picked(self, index: int) -> None:
        root = self._quick_view.rootObject()
        if root is None:
            return
        visible_count = int(root.property("visibleCount") or 0)
        if not 0 <= index < min(visible_count, len(self._placements)):
            root.setProperty("selectedIndex", -1)
            self.box_selected.emit(None)
            return
        root.setProperty("selectedIndex", index)
        self.box_selected.emit(self._placements[index])

    @Slot()
    def _report_backend(self) -> None:
        api = self._current_graphics_api()
        name = self._graphics_api_name(api)
        accelerated = api in {
            QSGRendererInterface.GraphicsApi.OpenGL,
            QSGRendererInterface.GraphicsApi.Direct3D11,
            QSGRendererInterface.GraphicsApi.Direct3D12,
            QSGRendererInterface.GraphicsApi.Vulkan,
            QSGRendererInterface.GraphicsApi.Metal,
        }
        self.backend_changed.emit(name, accelerated)

    def _current_graphics_api(self) -> QSGRendererInterface.GraphicsApi:
        api = self._quick_view.rendererInterface().graphicsApi()
        if api == QSGRendererInterface.GraphicsApi.Unknown:
            api = QQuickView.graphicsApi()
        return api

    @staticmethod
    def _graphics_api_name(api: QSGRendererInterface.GraphicsApi) -> str:
        names = {
            QSGRendererInterface.GraphicsApi.OpenGL: "OpenGL",
            QSGRendererInterface.GraphicsApi.Direct3D11: "Direct3D 11",
            QSGRendererInterface.GraphicsApi.Direct3D12: "Direct3D 12",
            QSGRendererInterface.GraphicsApi.Vulkan: "Vulkan",
            QSGRendererInterface.GraphicsApi.Metal: "Metal",
            QSGRendererInterface.GraphicsApi.Software: "Software",
            QSGRendererInterface.GraphicsApi.Null: "Null",
            QSGRendererInterface.GraphicsApi.OpenVG: "OpenVG",
            QSGRendererInterface.GraphicsApi.Unknown: "Unknown",
        }
        return names.get(api, str(api))

    def showEvent(self, event: QShowEvent) -> None:  # noqa: N802 - Qt API name.
        super().showEvent(event)
        QTimer.singleShot(250, self._report_backend)

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt API name.
        if not self._closed:
            self._closed = True
            self._quick_view.setSource(QUrl())
            self._quick_view.close()
            self._temporary.cleanup()
        super().closeEvent(event)
