from collections.abc import Callable
from html import escape

from PySide6.QtCore import QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (
    QAbstractButton,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLayout,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from byte.ui.theme import INK, MUTED, SOFT, VIOLET, cat, font, graphic, icon


class Dropdown(QComboBox):
    """Keep the arrow visible under Fusion with the application's field outline."""

    def paintEvent(self, event):
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        pen = QPen(QColor(VIOLET if self.hasFocus() else MUTED), 1.6)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        x, y = self.width() - 17, self.height() // 2
        painter.drawLine(x - 4, y - 2, x, y + 2)
        painter.drawLine(x, y + 2, x + 4, y - 2)
        painter.end()


def label(text: str = "", role: str = "", *, wrap: bool = False) -> QLabel:
    widget = QLabel()
    widget.setTextFormat(Qt.TextFormat.PlainText)
    widget.setText(text)
    widget.setWordWrap(wrap)
    if role:
        widget.setProperty("role", role)
    return widget


def button(
    text: str, callback: Callable | None = None, role: str = "", symbol: str = ""
) -> QPushButton:
    btn = QPushButton(text)
    btn.setAutoDefault(False)
    btn.setCursor(Qt.CursorShape.PointingHandCursor)
    if role:
        btn.setProperty("role", role)
    if symbol:
        btn.setIcon(
            icon(symbol, "#FFFFFF" if role == "primary" else VIOLET if role == "soft" else MUTED)
        )
        btn.setIconSize(QSize(17, 17))
    if callback:
        btn.clicked.connect(callback)
    return btn


def tool(symbol: str, tip: str, callback: Callable) -> QToolButton:
    btn = QToolButton()
    btn.setAccessibleName(tip)
    btn.setToolTip(tip)
    btn.setCursor(Qt.CursorShape.PointingHandCursor)
    btn.setIcon(icon(symbol))
    btn.setIconSize(QSize(18, 18))
    btn.setFixedSize(32, 32)
    btn.clicked.connect(callback)
    return btn


def horizontal(spacing: int = 8) -> QHBoxLayout:
    row = QHBoxLayout()
    row.setContentsMargins(0, 0, 0, 0)
    row.setSpacing(spacing)
    return row


def dialog_fields(parent: QVBoxLayout, *, scroll: bool, spacing: int = 8) -> QVBoxLayout:
    """Keep the title and confirmation buttons outside the scrolling region."""
    fields = QVBoxLayout()
    fields.setSpacing(spacing)
    if not scroll:
        parent.addLayout(fields, 1)
        return fields
    panel = QWidget()
    panel.setObjectName("fields")
    panel.setStyleSheet("QWidget#fields { background: white; }")
    panel.setLayout(fields)
    fields.setContentsMargins(0, 0, 6, 0)
    area = QScrollArea()
    area.setWidgetResizable(True)
    area.setWidget(panel)
    area.setObjectName("dialogFields")
    area.setSizeAdjustPolicy(QScrollArea.SizeAdjustPolicy.AdjustToContents)
    parent.addWidget(area, 1)
    return fields


def brand(*, compact: bool = False) -> QHBoxLayout:
    row = horizontal(9)
    logo = label()
    logo.setPixmap(cat(42))
    logo.setAccessibleName("Байт")
    row.addWidget(logo)
    if not compact:
        row.addWidget(label("Байт", "brand"))
    return row


def group(spacing: int = 10) -> tuple[QFrame, QVBoxLayout]:
    panel = QFrame()
    panel.setObjectName("panel")
    layout = QVBoxLayout(panel)
    layout.setContentsMargins(16, 15, 16, 15)
    layout.setSpacing(spacing)
    return panel, layout


def clear_layout(layout: QLayout) -> None:
    while layout.count():
        child = layout.takeAt(0)
        if child.widget():
            child.widget().hide()
            child.widget().deleteLater()
        elif child.layout():
            clear_layout(child.layout())


def ask(parent: QWidget, title: str, text: str, action: str) -> bool:
    box = QMessageBox(parent)
    box.setWindowTitle("Байт")
    box.setTextFormat(Qt.TextFormat.PlainText)
    box.setText(title)
    box.setInformativeText(text)
    yes = box.addButton(action, QMessageBox.ButtonRole.AcceptRole)
    no = box.addButton("Отмена", QMessageBox.ButtonRole.RejectRole)
    box.setDefaultButton(no)
    box.setEscapeButton(no)
    box.exec()
    return box.clickedButton() == yes


class OptionRow(QAbstractButton):
    """Paint the two text columns with middle-elision for long, selectable targets."""

    reveal = Signal()

    def __init__(
        self,
        symbol: str,
        title: str,
        detail: str,
        tag: str = "",
        meta: str = "",
        *,
        can_reveal: bool = False,
    ):
        super().__init__()
        self.symbol, self.title, self.detail, self.tag, self.meta = symbol, title, detail, tag, meta
        self.setAccessibleName(f"{title}. {tag}. {detail}")
        self.setToolTip(f"<qt>{escape(detail)}</qt>")
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setCheckable(True)
        self.setFixedHeight(64)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)
        self.reveal_button = (
            tool("reveal", "Показать в Проводнике", self.reveal.emit) if can_reveal else None
        )
        if self.reveal_button:
            self.reveal_button.setParent(self)
            self.reveal_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)

    def resizeEvent(self, event):
        if self.reveal_button:
            self.reveal_button.move(self.width() - 43, 16)
        super().resizeEvent(event)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if self.isChecked() or self.underMouse():
            painter.setBrush(QColor(SOFT if self.isChecked() else "#F7F7FB"))
            painter.setPen(QPen(QColor("#E2DDFD" if self.isChecked() else "#F7F7FB"), 1))
            painter.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 11, 11)
        painter.drawPixmap(13, 12, graphic(self.symbol, 40, tile=True))
        right = self.width() - 54 if self.reveal_button else self.width() - 43
        if not self.reveal_button:
            painter.drawPixmap(
                self.width() - 32,
                23,
                graphic(
                    "enter" if self.isChecked() else "next",
                    18,
                    VIOLET if self.isChecked() else "#9497A9",
                ),
            )
        painter.setFont(font(12))
        metrics = painter.fontMetrics()
        tag_width = min(
            max(metrics.horizontalAdvance(self.tag), metrics.horizontalAdvance(self.meta)) + 4,
            max(0, self.width() // 3),
        )
        text_width = max(0, right - tag_width - 80)
        align = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        painter.setPen(QColor(VIOLET if self.isChecked() else MUTED))
        painter.drawText(
            QRect(right - tag_width, 10 if self.meta else 21, tag_width, 22),
            align,
            metrics.elidedText(self.tag, Qt.TextElideMode.ElideRight, tag_width),
        )
        painter.setPen(QColor(MUTED))
        if self.meta:
            painter.drawText(
                QRect(right - tag_width, 32, tag_width, 21),
                align,
                metrics.elidedText(self.meta, Qt.TextElideMode.ElideRight, tag_width),
            )
        painter.setFont(font(15, True))
        painter.setPen(QColor(INK))
        painter.drawText(
            QRect(66, 9, text_width, 23),
            Qt.AlignmentFlag.AlignVCenter,
            painter.fontMetrics().elidedText(self.title, Qt.TextElideMode.ElideMiddle, text_width),
        )
        painter.setFont(font(13))
        painter.setPen(QColor(MUTED))
        painter.drawText(
            QRect(66, 32, text_width, 22),
            Qt.AlignmentFlag.AlignVCenter,
            painter.fontMetrics().elidedText(self.detail, Qt.TextElideMode.ElideMiddle, text_width),
        )
        painter.end()
