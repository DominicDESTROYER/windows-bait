"""Non-activating desktop companion and single-shot reminder cards."""

from collections.abc import Callable

from PySide6.QtCore import QPoint, QRect, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QCursor, QGuiApplication, QPainter, QPen, QRegion
from PySide6.QtWidgets import QApplication, QDialog, QMenu, QVBoxLayout, QWidget

from byte.ui.theme import INK, SOFT, VIOLET, cat, font
from byte.ui.widgets import button, horizontal, label, tool


class Companion(QWidget):
    clicked = Signal()
    disabled = Signal()

    def __init__(self, store):
        super().__init__(
            None,
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowDoesNotAcceptFocus,
        )
        self.store = store
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setFixedSize(150, 102)
        self.setAccessibleName("Байт · Открыть панель команд")
        self.setToolTip("Открыть команду · Перетащите для перемещения")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.anchor = None
        self.dragging = False
        self.text = ""
        self.reset = QTimer(self)
        self.reset.setSingleShot(True)
        self.reset.timeout.connect(lambda: self.status(""))
        self.status("")

    def status(self, message):
        self.text = message
        visible = QRegion(QRect(43, 36, 64, 64))
        if message:
            visible = visible.united(QRegion(QRect(0, 0, 150, 35)))
            self.reset.start(4500)
        else:
            self.reset.stop()
        self.setMask(visible)
        self.update()

    def display(self, enabled):
        if not enabled:
            self.hide()
        elif not self.isVisible():
            rect = QGuiApplication.primaryScreen().availableGeometry()
            point = rect.bottomRight() - QPoint(self.width() + 8, self.height() + 14)
            try:
                x, y = self.store.get("pet.position").split(",")
                point = QPoint(int(x), int(y))
            except (ValueError, TypeError, OverflowError):
                pass
            self.place(point)
            self.show()

    def place(self, point):
        screen = QGuiApplication.screenAt(point + QPoint(75, 68)) or QGuiApplication.primaryScreen()
        rect = screen.availableGeometry()
        self.move(
            max(rect.left(), min(rect.right() - self.width() + 1, point.x())),
            max(rect.top(), min(rect.bottom() - self.height() + 1, point.y())),
        )

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.drawPixmap(44, 37, cat(63))
        if self.text:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(QPen(QColor(VIOLET), 1))
            painter.setBrush(QColor("white"))
            painter.drawRoundedRect(1, 1, 147, 31, 14, 14)
            painter.setFont(font(13, True))
            painter.setPen(QColor(INK))
            message = painter.fontMetrics().elidedText(self.text, Qt.TextElideMode.ElideRight, 132)
            painter.drawText(QRect(6, 0, 138, 33), Qt.AlignmentFlag.AlignCenter, message)
        painter.end()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.anchor = event.position().toPoint()
            self.dragging = False
        elif event.button() == Qt.MouseButton.RightButton:
            menu = QMenu(self)
            menu.addAction("Открыть команду", self.clicked.emit)
            menu.addAction("Скрыть Байта", self.disabled.emit)
            menu.exec(event.globalPosition().toPoint())
            menu.deleteLater()

    def mouseMoveEvent(self, event):
        if self.anchor is None:
            return
        delta = event.position().toPoint() - self.anchor
        if self.dragging or delta.manhattanLength() >= QApplication.startDragDistance():
            self.dragging = True
            self.place(event.globalPosition().toPoint() - self.anchor)

    def mouseReleaseEvent(self, event):
        if self.anchor is None or event.button() != Qt.MouseButton.LeftButton:
            return
        self.anchor = None
        if self.dragging:
            self.store.put("pet.position", f"{self.x()},{self.y()}")
        else:
            self.clicked.emit()


class Notice(QDialog):
    """One visible notification per event. No action on timeout or close."""

    def __init__(
        self, title: str, message: str, *, action: str = "", on_click: Callable | None = None
    ):
        super().__init__(
            None,
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setWindowTitle("Байт · " + title)
        self.setObjectName("notice")
        self.setStyleSheet("QDialog#notice {background: white; border: 1px solid " + SOFT + ";}")
        self.setFixedWidth(376)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(17, 12, 17, 17)
        row = horizontal()
        picture = label()
        picture.setPixmap(cat(30))
        row.addWidget(picture)
        row.addWidget(label(title, "heading", wrap=True), 1)
        row.addWidget(tool("close", "Закрыть уведомление", self.reject))
        layout.addLayout(row)
        text = label(message, "muted", wrap=True)
        layout.addWidget(text)
        self.action = None
        if action and on_click:

            def clicked():
                self.action.setEnabled(False)
                self.accept()
                on_click()

            self.action = button(action, clicked, "soft", "next")
            layout.addWidget(self.action)
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.reject)

    def present(self):
        screen = QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()
        rect = screen.availableGeometry()
        self.setFixedWidth(min(rect.width() - 22, 376))
        self.adjustSize()
        self.move(rect.right() - self.width() - 10, rect.bottom() - self.height() - 10)
        self.show()
        self.timer.start(60000 if self.action else 18000)
