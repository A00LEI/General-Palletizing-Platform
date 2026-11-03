"""Compact editors for the desktop workbench; no additional UI dependencies."""
from PySide6.QtCore import QRegularExpression, QSize, Qt, Signal
from PySide6.QtGui import QRegularExpressionValidator
from PySide6.QtWidgets import QLineEdit, QStyledItemDelegate, QTableWidget


class OrderTableWidget(QTableWidget):
    rowActivatedByUser = Signal(int)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.cellClicked.connect(lambda row, _column: self.rowActivatedByUser.emit(row))

    def keyPressEvent(self, event):
        editing = self.state() == QTableWidget.EditingState
        super().keyPressEvent(event)
        if not editing and self.state() != QTableWidget.EditingState and event.key() in (
            Qt.Key_Up, Qt.Key_Down, Qt.Key_Home, Qt.Key_End,
            Qt.Key_PageUp, Qt.Key_PageDown, Qt.Key_Return, Qt.Key_Enter,
        ) and self.currentRow() >= 0:
            self.rowActivatedByUser.emit(self.currentRow())

    def sizeHint(self):
        # Word-wrapped detail labels make the surrounding scroll content use a
        # height-for-width layout. Qt's default 192px table hint would otherwise
        # force scrolling even when shrinking the table would fit all details.
        return QSize(super().sizeHint().width(), self.minimumHeight())


class DimensionsDelegate(QStyledItemDelegate):
    """Present L/W/H together while preserving the numeric table model columns."""

    def initStyleOption(self, option, index):
        super().initStyleOption(option, index)
        option.text = " × ".join(str(index.siblingAtColumn(c).data() or "") for c in (1, 2, 3))

    def createEditor(self, parent, option, index):
        editor = QLineEdit(parent)
        number = r"(?:[0-9]+(?:\.[0-9]+)?)"
        editor.setValidator(QRegularExpressionValidator(
            QRegularExpression(r"\s*" + number + r"\s*[xX×,，]\s*" + number
                               + r"\s*[xX×,，]\s*" + number + r"\s*"), editor))
        editor.setToolTip("长 × 宽 × 高，单位 mm；例如 400 × 300 × 200")
        return editor

    def setEditorData(self, editor, index):
        editor.setText(" × ".join(str(index.siblingAtColumn(c).data() or "") for c in (1, 2, 3)))

    def setModelData(self, editor, model, index):
        import re
        values = re.split(r"[xX×,，]", editor.text())
        try:
            dimensions = [float(v.strip()) for v in values]
        except ValueError:
            return
        if len(dimensions) == 3 and all(v > 0 for v in dimensions):
            for column, value in zip((1, 2, 3), dimensions):
                model.setData(index.siblingAtColumn(column), f"{value:g}", Qt.EditRole)
