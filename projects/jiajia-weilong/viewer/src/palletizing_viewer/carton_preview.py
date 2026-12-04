"""Cached, dimension-driven 2D carton schematic (not another 3D renderer)."""
from __future__ import annotations

import math
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath, QPen, QPolygonF
from PySide6.QtWidgets import QWidget

from palletizing_viewer.visualization import carton_band_height


class CartonPreview(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(112, 120)
        self.setAccessibleName("选中规格的纸箱尺寸示意图")
        self.dimensions = None
        self.color = None
        self._cache_key = None
        self._image = QImage()
        self._render_count = 0
        import sys
        self._texture = QImage(':/palletizing_viewer/qml/textures/kraft.png'
            if getattr(sys, 'frozen', False) else str(Path(__file__).parent / "qml/textures/kraft.png"))
        self._texture = self._texture.scaled(160, 160, Qt.KeepAspectRatio, Qt.SmoothTransformation)

    def set_carton(self, dimensions=None, color=None, sku=""):
        try:
            dimensions = tuple(float(v) for v in dimensions)
            valid = len(dimensions) == 3 and all(math.isfinite(v) and v > 0 for v in dimensions)
        except (TypeError, ValueError, OverflowError):
            valid = False
        if not valid or not QColor(color or "").isValid():
            dimensions, color = None, None
        else:
            color = QColor(color).name()
        self.dimensions, self.color = dimensions, color
        description = (
            f"{sku}：{' × '.join(f'{v:g}' for v in dimensions)} mm。按尺寸比例绘制，非商品实拍图。"
            if dimensions else "请选择尺寸有效的规格以查看纸箱示意图。"
        )
        self.setToolTip(description)
        self.setAccessibleDescription(description)
        self.update()

    def paintEvent(self, event):
        key = (self.dimensions, self.color, self.width(), self.height(), self.devicePixelRatioF())
        if key != self._cache_key:
            self._image = self._render_image()
            self._cache_key = key
        painter = QPainter(self)
        painter.drawImage(QPointF(0, 0), self._image)
        painter.end()

    def _render_image(self):
        self._render_count += 1
        dpr = self.devicePixelRatioF()
        image = QImage(round(self.width() * dpr), round(self.height() * dpr), QImage.Format_ARGB32_Premultiplied)
        image.setDevicePixelRatio(dpr)
        image.fill(Qt.transparent)
        painter = QPainter(image)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setRenderHint(QPainter.SmoothPixmapTransform)
        painter.setPen(QColor("#66758A"))
        font = self.font()
        font.setPixelSize(11)
        painter.setFont(font)
        if self.dimensions is None:
            painter.drawText(QRectF(0, 0, self.width(), self.height()), Qt.AlignCenter, "暂无预览")
            painter.end()
            return image

        # Normalize first, then apply ONE scale to all axes: no forced cube and
        # no overflow when an unfinished edit contains an extremely large value.
        largest = max(self.dimensions)
        length, width, height = (v / largest for v in self.dimensions)
        projected_width = .8660254 * (length + width)
        projected_height = .5 * (length + width) + height
        scale = min((self.width() - 16) / projected_width, (self.height() - 32) / projected_height)
        left = (self.width() - projected_width * scale) / 2
        top = (self.height() - 24 - projected_height * scale) / 2

        def point(x, y, z):
            return QPointF(left + (.8660254 * (x - y + width)) * scale,
                           top + (.5 * (x + y) - z + height) * scale)

        def face(vertices, fill, textured=False):
            polygon = QPolygonF([point(*v) for v in vertices])
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(fill))
            painter.drawPolygon(polygon)
            if textured:
                painter.save()
                clip = QPainterPath()
                clip.addPolygon(polygon)
                painter.setClipPath(clip)
                painter.setOpacity(.16)
                painter.drawImage(QRectF(0, 0, self.width(), self.height()), self._texture)
                painter.restore()
                painter.setPen(QPen(QColor("#977849"), .65))
                painter.setBrush(Qt.NoBrush)
                painter.drawPolygon(polygon)

        face([(0, width, 0), (length, width, 0), (length, width, height), (0, width, height)], "#C4A379", True)
        face([(length, 0, 0), (length, width, 0), (length, width, height), (length, 0, height)], "#B9976A", True)
        face([(0, 0, height), (length, 0, height), (length, width, height), (0, width, height)], "#DBC29A", True)
        band_half = carton_band_height(self.dimensions[2]) / largest / 2
        lower, upper = height * .38 - band_half, height * .38 + band_half
        face([(0, width, lower), (length, width, lower), (length, width, upper), (0, width, upper)], self.color)
        face([(length, 0, lower), (length, width, lower), (length, width, upper), (length, 0, upper)], self.color)
        tape_half = min(42 / largest, min(length, width) * .13) / 2
        face([(0, width / 2 - tape_half, height), (length, width / 2 - tape_half, height),
              (length, width / 2 + tape_half, height), (0, width / 2 + tape_half, height)], "#B9986E")
        face([(length, width / 2 - tape_half, height * .72), (length, width / 2 + tape_half, height * .72),
              (length, width / 2 + tape_half, height), (length, width / 2 - tape_half, height)], "#B9986E")
        face([(length * .68, width * .73, height), (length * .94, width * .73, height),
              (length * .94, width * .89, height), (length * .68, width * .89, height)], self.color)
        painter.setPen(QColor("#66758A"))
        painter.drawText(QRectF(0, self.height() - 20, self.width(), 18), Qt.AlignCenter, "尺寸示意 · 非实拍")
        painter.end()
        return image
