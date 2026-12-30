"""Reusable two-line lists for actions, paths, accounts and local bindings."""

from html import escape

from PySide6.QtCore import QRect, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPen
from PySide6.QtWidgets import (
    QFrame,
    QListWidget,
    QListWidgetItem,
    QStyle,
    QStyledItemDelegate,
    QVBoxLayout,
)

from byte.ui.theme import INK, MUTED, SOFT, VIOLET, font, graphic
from byte.ui.widgets import label


class InventoryRow(QStyledItemDelegate):
    """Keep long paths readable regardless of Windows' default item font."""

    def paint(self, painter, option, index):
        painter.save()
        try:
            rect = option.rect
            selected = bool(option.state & QStyle.StateFlag.State_Selected)
            hovered = bool(option.state & QStyle.StateFlag.State_MouseOver)
            if selected or hovered:
                painter.setRenderHint(QPainter.RenderHint.Antialiasing)
                painter.setPen(QPen(QColor("#E2DDFD" if selected else "#F7F7FB"), 1))
                painter.setBrush(QColor(SOFT if selected else "#F7F7FB"))
                painter.drawRoundedRect(QRectF(rect).adjusted(0.5, 0.5, -0.5, -0.5), 9, 9)
            x, y = rect.x(), rect.y()
            badge = index.data(Qt.ItemDataRole.DecorationRole)
            badge.paint(painter, QRect(x + 12, y + 12, 36, 36))
            title, _, path = index.data().partition("\n")
            for value, top, face, color in (
                (title, 8, font(14, True), VIOLET if selected else INK),
                (path, 30, font(13), MUTED),
            ):
                painter.setFont(face)
                painter.setPen(QColor(color))
                box = QRect(x + 60, y + top, max(0, rect.width() - 72), 22)
                elided = painter.fontMetrics().elidedText(
                    value, Qt.TextElideMode.ElideMiddle, box.width()
                )
                painter.drawText(box, Qt.AlignmentFlag.AlignVCenter, elided)
        finally:
            painter.restore()


class EmptyList(QFrame):
    def __init__(self, symbol: str, title: str, hint: str):
        super().__init__()
        self.setObjectName("empty")
        self.setMinimumHeight(180)
        column = QVBoxLayout(self)
        column.setContentsMargins(30, 18, 30, 18)
        column.setSpacing(9)
        column.addStretch()
        picture = label()
        picture.setPixmap(graphic(symbol, 56, tile=True))
        column.addWidget(picture, 0, Qt.AlignmentFlag.AlignHCenter)
        column.addWidget(label(title, "heading"), 0, Qt.AlignmentFlag.AlignHCenter)
        self.hint = label(hint, "muted", wrap=True)
        self.hint.setFixedWidth(390)
        self.hint.setMinimumHeight(56)
        self.hint.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)
        column.addWidget(self.hint, 0, Qt.AlignmentFlag.AlignHCenter)
        column.addStretch()

    def setText(self, text):
        self.hint.setText(text)


def inventory(title: str) -> QListWidget:
    widget = QListWidget()
    widget.setAccessibleName(title)
    widget.setItemDelegate(InventoryRow(widget))
    widget.setMouseTracking(True)
    widget.setIconSize(QSize(36, 36))
    widget.setTextElideMode(Qt.TextElideMode.ElideMiddle)
    widget.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    widget.setMinimumHeight(145)
    widget.setUniformItemSizes(True)
    return widget


def fill(widget: QListWidget, entries: list[tuple[str, str, str, str]], preferred: str = ""):
    prior = preferred or selection(widget)
    widget.blockSignals(True)
    widget.clear()
    idx = 0
    for i, (key, symbol, name, path) in enumerate(entries):
        item = QListWidgetItem(QIcon(graphic(symbol, 36, tile=True)), f"{name}\n{path}")
        item.setData(Qt.ItemDataRole.UserRole, key)
        item.setToolTip(f"<qt>{escape(path)}</qt>")
        item.setSizeHint(QSize(100, 60))
        widget.addItem(item)
        if key == prior:
            idx = i
    widget.blockSignals(False)
    widget.setCurrentRow(idx if entries else -1)
    widget.setVisible(bool(entries))


def selection(widget: QListWidget) -> str:
    item = widget.currentItem()
    return item.data(Qt.ItemDataRole.UserRole) if item else ""
