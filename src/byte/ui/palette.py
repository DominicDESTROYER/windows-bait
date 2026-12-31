"""A single, keyboard-first window. All effects go through Executor."""

import re
import threading
import time
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import QEvent, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QCursor, QGuiApplication, QPainter
from PySide6.QtWidgets import (
    QAbstractButton,
    QApplication,
    QCheckBox,
    QFrame,
    QLineEdit,
    QPlainTextEdit,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from byte.ai.commands import Intent, from_action
from byte.ai.rules import Choice, Planner, Suggestions
from byte.core.context import Conversation
from byte.core.executor import CREATION, Executor
from byte.core.services import Services
from byte.core.types import ActionPlan, ByteError, Op, Preview, Result, Template
from byte.core.workflow import Runner
from byte.storage.database import Store
from byte.ui.dialogue import Dialogue
from byte.ui.forms import CreateForm, path_box
from byte.ui.jobs import Jobs
from byte.ui.theme import GREEN, VIOLET, graphic
from byte.ui.widgets import OptionRow, brand, button, clear_layout, horizontal, label, tool
from byte.windows.catalog import source_editor
from byte.windows.filesystem import SOURCES, path_for


def describe(plan: ActionPlan) -> tuple[str, str]:
    if plan.op == Op.APP:
        return "apps", "Запустить"
    if plan.op == Op.PROJECT:
        return "project", "Открыть проект"
    if plan.op == Op.NOTE:
        return "note-add", "Заметка"
    if plan.op == Op.FOLDER:
        return "folder-add", "Папка"
    if plan.op == Op.REVEAL:
        return "reveal", "Показать"
    if plan.target and plan.target.is_dir:
        return "folder", "Открыть папку"
    ext = Path(plan.target.name).suffix.casefold() if plan.target else ""
    symbol = "pdf" if ext == ".pdf" else "image" if ext in {".jpg", ".png"} else "note"
    return symbol, "Открыть " + (ext[1:].upper() if ext else "файл")


class Palette(QWidget):
    settings_requested = Signal(str)
    refresh_requested = Signal()
    quit_requested = Signal()

    def __init__(
        self,
        store: Store,
        executor: Executor,
        jobs: Jobs,
        *,
        tray: bool = True,
        runner: Runner | None = None,
    ):
        flags = (
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | (Qt.WindowType.Tool if tray else Qt.WindowType.Window)
        )
        super().__init__(None, flags)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setWindowTitle("Байт · Панель команд")
        self.setFixedWidth(718)
        self.store, self.executor, self.jobs = store, executor, jobs
        self.planner = Planner(store)
        self.tray = tray
        self.memory = Conversation()
        self._edit_memory = self.memory.branch()
        self._previous_text = ""
        self.rows: list[OptionRow] = []
        self.actions: list[Callable] = []
        self.selected = -1
        self.mode = ""
        self.view = Suggestions()
        self.preview: Preview | None = None
        self.remember: QCheckBox | None = None
        self.primary: Callable | None = None
        self.last_activity = time.monotonic()
        self._query_id = 0
        self._cancel = threading.Event()
        self._enter_pending = False
        self._busy = False
        self._screen = None
        self._setup()
        if not executor.services:
            executor.services = (
                runner.services if runner else Services(store, executor.launcher.browse)
            )
            executor.validator.services = executor.services
        self.runner = runner or Runner(store, executor.launcher, executor.services)
        self.flow = Dialogue(self, self.runner)
        self.mic.pressed.connect(self.flow.voice_start)
        self.mic.released.connect(self.flow.voice_release)
        self.voice_limit = QTimer(self)
        self.voice_limit.setSingleShot(True)
        self.voice_limit.timeout.connect(self.flow.voice_release)
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.setInterval(110)
        self.timer.timeout.connect(self._query)
        self.expiry = QTimer(self)
        self.expiry.setInterval(10_000)
        self.expiry.timeout.connect(self._expire)
        self.expiry.start()
        self.command.textChanged.connect(self._edited)
        QApplication.instance().installEventFilter(self)
        self.home()

    def _setup(self):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(8, 8, 8, 10)
        panel = QFrame()
        panel.setObjectName("surface")
        outer.addWidget(panel)
        self.main_layout = main = QVBoxLayout(panel)
        main.setContentsMargins(1, 1, 1, 1)
        main.setSpacing(0)
        head = horizontal(8)
        head.setContentsMargins(20, 10, 15, 9)
        head.addLayout(brand())
        head.addStretch()
        self.key_badge = label("", "key")
        self.key_badge.hide()
        head.addWidget(self.key_badge, 0, Qt.AlignmentFlag.AlignVCenter)
        head.addSpacing(2)
        self.gear = tool("settings", "Настройки", lambda: self.settings_requested.emit("roots"))
        head.addWidget(self.gear)
        head.addWidget(tool("close", "Скрыть панель" if self.tray else "Закрыть", self.dismiss))
        main.addLayout(head)
        field = horizontal()
        field.setContentsMargins(18, 0, 18, 0)
        frame = QFrame()
        frame.setObjectName("query")
        frame.setFixedHeight(54)
        edit = horizontal(12)
        edit.setContentsMargins(15, 9, 10, 9)
        frame.setLayout(edit)
        symbol = label()
        symbol.setPixmap(graphic("search", 23, VIOLET))
        edit.addWidget(symbol)
        self.command = QLineEdit()
        self.command.setObjectName("command")
        self.command.setAccessibleName("Команда")
        self.command.setPlaceholderText("Что найти или открыть?")
        self.command.setMaxLength(512)
        self.command.setMinimumHeight(34)
        edit.addWidget(self.command, 1)
        self.mic = tool("voice", "Удерживайте для ввода голосом · F4", lambda: None)
        self.mic.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        edit.addWidget(self.mic)
        self.clear_button = tool("close", "Очистить команду", self.reset)
        self.clear_button.hide()
        edit.addWidget(self.clear_button)
        field.addWidget(frame)
        main.addLayout(field)
        self.area = QScrollArea()
        self.area.setWidgetResizable(True)
        self.area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.area.viewport().setAutoFillBackground(False)
        content = QWidget()
        self.body = QVBoxLayout(content)
        self.body.setSpacing(3)
        self.body.setContentsMargins(14, 14, 14, 14)
        self.area.setWidget(content)
        content.setAutoFillBackground(False)
        main.addWidget(self.area)
        footer = QFrame()
        footer.setObjectName("footer")
        footer_row = horizontal()
        footer_row.setContentsMargins(20, 10, 19, 10)
        footer.setLayout(footer_row)
        self.keys = horizontal(5)
        footer_row.addLayout(self.keys)
        footer_row.addStretch()
        shield = label()
        shield.setPixmap(graphic("shield", 16, GREEN))
        footer_row.addWidget(shield)
        self.status = label("Локально", "small")
        footer_row.addWidget(self.status)
        main.addWidget(footer)

    def set_shortcut(self, text: str):
        self.key_badge.setText(text.replace("+", " + "))
        self.key_badge.setVisible(bool(text))

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        for radius in range(7, 0, -1):
            painter.setBrush(QColor(21, 21, 54, 2 + (7 - radius)))
            painter.drawRoundedRect(
                QRectF(self.rect()).adjusted(8 - radius, 10 - radius, radius - 8, radius - 8),
                18 + radius,
                18 + radius,
            )
        painter.end()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and event.position().y() < 65:
            self.windowHandle().startSystemMove()
        super().mousePressEvent(event)

    def present(self):
        self.last_activity = time.monotonic()
        self._screen = QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()
        rect = self._screen.availableGeometry()
        self.setFixedWidth(min(718, rect.width()))
        self._fit()
        self.move(
            rect.center().x() - self.width() // 2,
            rect.top() + max(0, (rect.height() - self.height()) // 3),
        )
        self.show()
        self.raise_()
        self.activateWindow()
        self.command.setFocus()
        self.command.selectAll()

    def _fit(self):
        screen = self._screen or self.screen()
        rect = screen.availableGeometry()
        self.body.invalidate()
        self.body.activate()
        desired = self.body.sizeHint().height()
        if self.body.hasHeightForWidth():
            desired = max(desired, self.body.heightForWidth(self.width() - 24))
        self.area.setFixedHeight(min(max(120, desired), max(110, rect.height() - 211)))
        self.main_layout.invalidate()
        self.main_layout.activate()
        self.layout().invalidate()
        self.layout().activate()
        self.setFixedHeight(self.layout().sizeHint().height())
        if self.isVisible() and self.geometry().bottom() > rect.bottom():
            self.move(self.x(), max(rect.top(), rect.bottom() - self.height() + 1))

    def _footer(self, enter: str = "Выбрать", esc: str = "Скрыть"):
        clear_layout(self.keys)
        if self.rows:
            self.keys.addWidget(label("↑ ↓", "key"))
            self.keys.addWidget(label("Выбор", "small"))
            self.keys.addSpacing(8)
        if enter:
            self.keys.addWidget(label("Enter", "key"))
            self.keys.addWidget(label(enter, "small"))
            self.keys.addSpacing(8)
        self.keys.addWidget(label("Esc", "key"))
        self.keys.addWidget(label(esc, "small"))
        self.status.setText("Индекс на паузе" if self.store.get("paused") == "1" else "Локально")
        # Qt posts a Show event for children added to an already visible layout.
        # Measure them after those events, before the next paint.
        if self.isVisible():
            QTimer.singleShot(0, self._fit)
        else:
            self._fit()

    def _stage(self, mode: str):
        self.mode = mode
        self.area.widget().setEnabled(True)
        self.selected = -1
        self.rows.clear()
        self.actions.clear()
        self.primary = self.preview = self.remember = None
        self.command.setReadOnly(mode in {"preview", "approval", "busy", "running", "listening"})
        self.clear_button.setVisible(
            bool(self.command.text()) and mode not in {"busy", "running", "listening"}
        )
        self.mic.setEnabled(mode not in {"busy", "running"})
        clear_layout(self.body)
        self.area.verticalScrollBar().setValue(0)

    def _section(self, title: str, hint: str = ""):
        row = horizontal()
        row.setContentsMargins(9, 1, 10, 5)
        row.addWidget(label(title, "overline"))
        row.addStretch()
        if hint:
            row.addWidget(label(hint, "small"))
        self.body.addLayout(row)

    def _add(self, row: OptionRow, callback: Callable):
        index = len(self.rows)
        row.clicked.connect(lambda checked=False: self._activate(index))
        self.rows.append(row)
        self.actions.append(callback)
        self.body.addWidget(row)

    def _select(self, index: int):
        if not self.rows:
            return
        self.selected = index % len(self.rows)
        for i, row in enumerate(self.rows):
            row.setChecked(i == self.selected)
        if self.mode == "suggestions" and self.view.listing:
            ref = self.view.items[self.selected].plan.target
            if ref:
                self.memory.select(ref)
        self.area.ensureWidgetVisible(self.rows[self.selected], 0, 3)

    def _activate(self, index: int):
        if (
            self._busy
            or self.mode not in {"home", "suggestions", "options"}
            or index < 0
            or index >= len(self.actions)
        ):
            return
        self._select(index)
        self.actions[index]()

    def _invalidate(self):
        self._query_id += 1
        self.timer.stop()
        self._cancel.set()
        self._enter_pending = False

    def reset(self):
        if self._busy:
            return
        self._invalidate()
        self.executor.cancel()
        self.flow.editing()
        self.flow.abort_voice()
        self.flow.study = False
        self.flow.clear_voice()
        self.command.blockSignals(True)
        self.command.clear()
        self.command.blockSignals(False)
        self.home()
        self.command.setFocus()

    def home(self):
        self._previous_text = ""
        self._edit_memory = self.memory.branch()
        self._stage("home")
        self.view = Suggestions()
        roots = self.store.roots()
        searchable = any(root.rights.search for root in roots)
        self._section("Быстрые действия", "Введите команду или выберите действие")
        if searchable:
            self._add(
                OptionRow("search", "Найти файл", "По имени, формату или дате изменения", "Поиск"),
                lambda: self.prefill("Найди "),
            )
        else:
            self._add(
                OptionRow(
                    "folder-add",
                    "Выбрать папку для поиска",
                    "Байт будет искать только там, где вы разрешите",
                    "Настройка",
                ),
                lambda: self.settings_requested.emit("roots"),
            )
        self._add(
            OptionRow(
                "note-add", "Создать документ", "Заметка, таблица, исходник или PDF", "Документы"
            ),
            lambda: self.compose(False),
        )
        self._add(
            OptionRow("folder", "Создать папку", "Выбрать место и проверить имя", "Папки"),
            lambda: self.compose(True),
        )
        self._add(
            OptionRow("apps", "Запустить программу", "По названию или псевдониму", "Каталог"),
            lambda: self.prefill("Запусти ")
            if self.store.apps()
            else self.settings_requested.emit("apps"),
        )
        self._add(
            OptionRow("project", "Открыть проект", "В VS Code или Проводнике", "Проекты"),
            lambda: self.prefill("Открой проект")
            if self.store.projects()
            else self.settings_requested.emit("projects"),
        )
        shortcuts = horizontal(6)
        shortcuts.addWidget(
            button(
                "Сценарии", lambda: self.settings_requested.emit("scenarios"), "soft", "scenarios"
            )
        )
        shortcuts.addWidget(
            button("Таймеры", lambda: self.settings_requested.emit("timers"), "", "timer")
        )
        shortcuts.addWidget(
            button("Музыка", lambda: self.settings_requested.emit("music"), "", "music")
        )
        shortcuts.addStretch()
        if any(e.favourite for e in self.runner.library.entries(enabled=True)):
            shortcuts.addWidget(
                button("Избранное", lambda: self.prefill("Избранное"), "soft", "star")
            )
        elif self.store.get("setup.done") != "1":
            shortcuts.addWidget(
                button("Быстрый старт", lambda: self.settings_requested.emit("welcome"), "", "next")
            )
        self.body.addSpacing(5)
        self.body.addLayout(shortcuts)
        self._select(0)
        self._footer("Перейти")

    def prefill(self, text: str):
        self.flow.clear_voice()
        self.command.setReadOnly(False)
        self.command.setText(text)
        self.command.setFocus()
        self.command.end(False)

    def _edited(self, text: str):
        self.last_activity = time.monotonic()
        self._invalidate()
        self.executor.cancel()
        self.flow.editing()
        if self.flow.review_edit(text):
            return
        if not text.strip():
            self.home()
            return
        # A slow "Открой второй" may produce many temporary search results.
        # Interpret the entire edit against the order seen before the first key.
        prev = self._previous_text
        if not prev or not (text.startswith(prev) or prev.startswith(text)):
            self._edit_memory = self.memory.branch()
        self._previous_text = text
        self.mode = "waiting"
        self.area.widget().setEnabled(False)
        self.clear_button.show()
        self.timer.start()

    def _query(self):
        self.timer.stop()
        text = self.command.text()
        if not text.strip() or self._busy:
            return
        if self.flow.voice_text and "…" in text:
            self._enter_pending = False
            self._stage("dictation")
            self._message(
                "warning",
                "Часть фразы не распознана",
                "Замените многоточие в строке или запишите команду ещё раз. Проверьте числа и отрицания.",
            )
            self._footer("", "Отмена")
            self.command.setFocus()
            return
        request_id = self._query_id
        cancel = self._cancel = threading.Event()
        context = self._edit_memory.snapshot()
        previous, study = self.flow.previous, self.flow.study
        self.mode = "loading"
        self.flow.status.emit("Ищу")

        def ready(view: Suggestions):
            if request_id != self._query_id:
                return
            submit = self._enter_pending
            self._enter_pending = False
            self.memory = self._edit_memory.branch()
            if isinstance(view, Intent):
                self.flow.show(view)
            else:
                self.show_view(view)
            # Parsing an unknown utterance must leave the text in place. Opening
            # settings here would discard the user's opportunity to correct it.
            empty_voice = self.flow.voice_text and (
                view.kind == "message" if isinstance(view, Intent) else not view.items
            )
            if submit and not empty_voice:
                self._enter()

        def failed(exc: ByteError):
            if request_id == self._query_id:
                self._enter_pending = False
                self.show_error(exc)

        self.jobs.run(
            lambda: self.flow.router.route(
                text, context, previous, study=study, cancelled=cancel.is_set
            ),
            ready,
            failed,
        )

    def show_view(self, view: Suggestions):
        self.flow.status.emit("Нашёл" if view.items else "Уточните")
        self._stage("suggestions")
        self.view = view
        if view.listing:
            self.memory.show(view.refs, self.command.text())
        if not view.items:
            self._empty(view)
            return
        self._section(
            view.message or "Результаты",
            "Уточните выбор стрелками" if view.choose else "Команда распознана",
        )
        for choice in view.items[:5]:
            symbol, verb = describe(choice.plan)
            reveal = bool(choice.plan.target and choice.plan.op in (Op.OPEN, Op.PROJECT))
            row = OptionRow(
                symbol,
                choice.title,
                choice.detail,
                f"{verb} · {choice.source}",
                choice.meta,
                can_reveal=reveal,
            )
            if reveal:
                row.reveal.connect(
                    lambda ref=choice.plan.target: self.perform(ActionPlan(Op.REVEAL, ref))
                )
            self._add(row, lambda item=choice: self._choose(item))
        remember = next((item.remember for item in view.items if item.remember), "")
        if remember:
            self.remember = QCheckBox(f"Всегда использовать выбранную программу для «{remember}»")
            self.body.addSpacing(6)
            self.body.addWidget(self.remember)
        if not view.choose:
            self._select(0)
        self._footer("Выбрать" if view.choose else "Выполнить", "Назад")

    def _empty(self, view: Suggestions):
        if view.action == "clear_context":
            self.primary = self.clear_context
            message = "Очистить список последних результатов и незавершённый план?"
            caption = "Очистить"
        else:
            message = view.message or "Введите имя или команду."
            caption = {
                "roots": "Выбрать папки",
                "apps": "Указать программу",
                "projects": "Настроить проект",
                "note": "Новая заметка",
                "folder": "Новая папка",
                "refresh": "Повторить поиск",
            }.get(view.action, "")
            if view.action in {"apps", "projects", "roots"}:
                self.primary = lambda: self.settings_requested.emit(view.action)
            elif view.action in {"folder", "note"}:
                self.primary = lambda: self.compose(view.action == "folder")
            elif view.action == "refresh":
                self.primary = self.retry_query
                # The worker may have finished between the query and its queued UI callback.
                if not any(s.state in {"pending", "scanning"} for s in self.store.states()):
                    QTimer.singleShot(0, self.index_updated)
        self._message("search", message)
        if self.primary:
            self.body.addWidget(
                button(caption, self.primary, "soft"), alignment=Qt.AlignmentFlag.AlignHCenter
            )
        self._footer(caption, "Назад")

    def _message(self, symbol: str, title: str, detail: str = ""):
        self.body.addSpacing(7)
        row = horizontal(14)
        row.setContentsMargins(10, 7, 10, 7)
        pic = label()
        pic.setPixmap(graphic(symbol, 42, tile=True))
        row.addWidget(pic)
        text = QVBoxLayout()
        text.setSpacing(4)
        text.addWidget(label(title, "heading", wrap=True))
        if detail:
            text.addWidget(label(detail, "muted", wrap=True))
        row.addLayout(text, 1)
        self.body.addLayout(row)
        self.body.addSpacing(7)

    def _choose(self, choice: Choice):
        remember = choice.remember if self.remember and self.remember.isChecked() else ""
        if self.flow.voice_text and remember:
            # Explicit aliases belong to the catalog. Keep this decision separate
            # from the per-utterance permission to remember a transcript.
            self._approval(choice.plan, remember)
            return
        if (
            self.flow.voice_text
            and choice.plan.op not in CREATION
            and not (choice.plan.app and not choice.plan.app.approved)
        ):
            try:
                self.flow.prepare(
                    Intent("plan", choice.title, entry=from_action(choice.plan), source="Голос"),
                    automatic=False,
                )
            except ByteError as exc:
                self.show_error(exc)
            return
        self.perform(choice.plan, remember)

    def perform(self, plan: ActionPlan, remember: str = ""):
        if self._busy:
            return
        self._invalidate()
        self.runner.discard()
        if plan.op in CREATION:
            self._submit(lambda: self.executor.preview(plan), plan)
        elif plan.app and not plan.app.approved:
            self._approval(plan, remember)
        else:
            self._submit(lambda: self.executor.execute(plan, remember=remember), plan)

    def _submit(self, operation: Callable, plan: ActionPlan):
        if self._busy:
            return
        self._invalidate()
        ticket = self._query_id
        self._busy = True
        self._stage("busy")
        self.gear.setEnabled(False)
        self._message("shield", "Проверяю доступ и цель…")
        self._footer("", "Скрыть")

        def finished(value):
            self._busy = False
            self.gear.setEnabled(True)
            if ticket != self._query_id:
                self.executor.cancel()
                self.reset()
                return
            if isinstance(value, ByteError):
                self.show_error(value, plan)
            elif isinstance(value, Preview):
                self.show_preview(value)
            else:
                self.show_result(value, plan)

        self.jobs.run(operation, finished, finished)

    def _approval(self, plan: ActionPlan, remember: str):
        app = plan.app
        assert app
        self._stage("approval")
        title = f"Запустить «{app.name}»?" if app.approved else f"Доверять программе «{app.name}»?"
        note = (
            ""
            if app.approved
            else (
                "Проверьте полный путь. Байт не проверяет издателя. Подтверждение сохранится на этом ПК."
            )
        )
        if remember:
            note = (
                note + f" После запуска Байт запомнит псевдоним «{remember}» для этой программы."
            ).strip()
        self._message("apps", title, note)
        self.body.addWidget(path_box(str(app.path)))
        self.body.addSpacing(9)

        def approve():
            accepted = plan if app.approved else replace(plan, app=self.executor.approve(app))
            return self.executor.execute(accepted, remember=remember)

        self.primary = lambda: self._submit(approve, plan)
        row = horizontal()
        row.addStretch()
        row.addWidget(button("Отмена", self.cancel_plan))
        row.addWidget(button("Подтвердить и запустить", self.primary, "primary"))
        self.body.addLayout(row)
        self._footer("Подтвердить", "Отмена")
        self.command.setFocus()

    def compose(self, directory: bool, plan: ActionPlan | None = None):
        if not any(r.rights.create for r in self.store.roots()):
            self._stage("error")
            self._message(
                "folder",
                "Разрешите создание в нужной папке",
                "В разделе «Папки» выберите корень и отметьте «Создавать» в правах.",
            )
            self.primary = lambda: self.settings_requested.emit("roots")
            self.body.addWidget(
                button("Настроить папки", self.primary, "soft"),
                alignment=Qt.AlignmentFlag.AlignHCenter,
            )
            self._footer("Настроить", "Назад")
            return
        form = CreateForm(self, self.store, directory=directory, plan=plan)
        if form.exec() and form.plan:
            self.executor.cancel()
            self.perform(form.plan)
        self.command.setFocus()

    def show_preview(self, preview: Preview):
        self.flow.remember_action(preview.plan)
        self._stage("preview")
        self.preview = preview
        plan = preview.plan
        c = plan.creation
        assert c
        folder = plan.op == Op.FOLDER
        info = f"{c.template.value}   ·   {preview.path.suffix[1:].upper()}   ·   {len(preview.content)} байт"
        self._section("Предпросмотр", "Запись только после подтверждения")
        self._message(
            "warning" if preview.conflict else "folder-add" if folder else "note-add",
            "Имя уже занято"
            if preview.conflict
            else "Создать папку"
            if folder
            else "Создать документ",
            "Существующий объект останется без изменений."
            if preview.conflict
            else "После создания Байт откроет результат."
            if c.open_after
            else "Структура новой папки показана ниже."
            if folder
            else info,
        )
        self.body.addWidget(path_box(str(preview.path)))
        if folder:
            self.body.addWidget(label(preview.sample, "muted", wrap=True))
        else:
            self.body.addSpacing(6)
            if c.open_after or preview.conflict:
                self.body.addWidget(label(info, "muted"))
            if preview.sample:
                content = QPlainTextEdit()
                content.setAccessibleName("Содержимое нового файла")
                content.setReadOnly(True)
                content.setPlainText(preview.sample)
                content.document().setDocumentMargin(0)
                content.setFixedHeight(166)
                self.body.addWidget(content)
        self.body.addSpacing(9)
        actions = horizontal()
        actions.addWidget(button("Отмена", self.cancel_plan))
        actions.addWidget(button("Изменить", lambda: self.compose(folder, plan)))
        actions.addStretch()
        if preview.conflict:
            self.body.addWidget(
                label("Свободное имя  ·  " + preview.alternative, "heading", wrap=True)
            )
            self.body.addSpacing(6)
            actions.addWidget(button("Открыть имеющийся", lambda: self.open_existing(preview)))
            self.primary = lambda: self._submit(
                lambda: self.executor.rename_conflict(preview), plan
            )
            proceed = "Выбрать новое имя"
        else:
            self.primary = lambda: self._submit(lambda: self.executor.confirm(preview), plan)
            proceed = "Создать и открыть" if c.open_after else "Создать"
        primary = button(proceed, self.primary, "primary")
        primary.setObjectName("confirm")
        actions.addWidget(primary)
        self.body.addLayout(actions)
        self._footer(proceed, "Отмена")
        self.command.setFocus()

    def open_existing(self, preview: Preview):
        self.executor.cancel()
        app = (
            source_editor(self.store)
            if preview.conflict
            and not preview.conflict.is_dir
            and preview.path.suffix.casefold() in SOURCES
            else None
        )
        self.perform(ActionPlan(Op.OPEN, preview.conflict, app))

    def show_result(self, result: Result, plan: ActionPlan):
        self.flow.remember_action(plan)
        self.flow.status.emit("Готово" if not result.warning else "Нужна проверка")
        self._previous_text = ""
        self._stage("result")
        self._message("warning" if result.warning else "check", result.message, result.warning)
        self.flow.finish_voice(not result.warning)
        if result.target:
            project_id = plan.project.id if plan.project else ""
            if not project_id and result.target.is_dir and plan.op == Op.OPEN:
                matching = [
                    p.id
                    for p in self.store.projects()
                    if p.folder.identity == result.target.identity
                    and p.folder.root_id == result.target.root_id
                ]
                if len(matching) == 1:
                    project_id = matching[0]
            self.memory.select(result.target, project_id)
            try:
                root = self.store.root(result.target.root_id)
                self.body.addWidget(path_box(str(path_for(root, result.target.relative))))
            except ByteError:
                pass
        self.body.addSpacing(8)
        row = horizontal()
        if self.flow.previous:
            row.addWidget(button("Сохранить как сценарий", self.flow.save_current, "soft"))
        row.addStretch()
        if result.target and plan.op != Op.REVEAL:
            row.addWidget(
                button(
                    "Показать в папке",
                    lambda: self.perform(ActionPlan(Op.REVEAL, result.target)),
                    "",
                    "reveal",
                )
            )
        row.addWidget(button("К командам", self.reset, "primary"))
        self.body.addLayout(row)
        self.primary = self.reset
        self._footer("К командам")
        self.command.setFocus()
        self.command.selectAll()
        if plan.op in CREATION:
            self.refresh_requested.emit()

    def show_error(self, error: ByteError, plan: ActionPlan | None = None):
        self.flow.pending_voice = None
        self.flow.status.emit("Ошибка")
        self._stage("error")
        self._message("warning", "Действие не выполнено", str(error))
        row = horizontal()
        row.addStretch()
        row.addWidget(button("Назад", self.cancel_plan))
        if error.code in {"changed", "missing"}:
            self.refresh_requested.emit()
            previous = self.memory.snapshot()
            if plan and plan.target in previous.shown and previous.search_text:

                def rerun_search():
                    self.reset()
                    self.prefill(previous.search_text)

                self.primary = rerun_search
            else:
                self.primary = self.retry_query
            caption = "Обновить результаты"
        elif error.code == "module" and plan and plan.creation:
            c = replace(
                plan.creation,
                name=Path(plan.creation.name).stem + ".md",
                template=Template.NOTE,
                text="",
            )
            self.primary = lambda: self.compose(False, replace(plan, creation=c))
            caption = "Выбрать Markdown"
        elif (
            error.code in {"name", "format", "conflict", "content", "json", "template", "table"}
            and plan
            and plan.op in CREATION
        ):
            self.primary = lambda: self.compose(plan.op == Op.FOLDER, plan)
            caption = "Изменить"
        elif error.code in {"approval", "app", "app_changed", "editor", "unsafe_app"}:
            self.primary = lambda: self.settings_requested.emit("apps")
            caption = "Программы"
        elif error.code in {"denied", "access", "link", "development"}:
            self.primary = lambda: self.settings_requested.emit("roots")
            caption = "Права на папки"
        elif error.code == "format" and plan and plan.target:
            self.primary = lambda: self.perform(ActionPlan(Op.REVEAL, plan.target))
            caption = "Показать в папке"
        else:
            self.primary = self.reset
            caption = "К командам"
        row.addWidget(button(caption, self.primary, "soft"))
        self.body.addLayout(row)
        self._footer(caption, "Назад")
        self.command.setFocus()
        self.command.selectAll()

    def index_updated(self):
        # Never change an existing list under the user's cursor, or re-submit Enter.
        if self.isVisible() and self.mode == "suggestions" and self.view.action == "refresh":
            self.retry_query()

    def catalog_updated(self):
        if not self.isVisible() or self._busy or self.mode != "suggestions" or self.view.items:
            return
        # An unmatched "Открой ..." falls back to file search. A newly installed
        # application can satisfy this request as well. Never replay Enter.
        if self.view.action == "apps" or re.match(
            r"^\s*(?:байт[,!]?\s+)?(?:открой|открыть|запусти|запустить)\s+",
            self.command.text(),
            re.I,
        ):
            self.retry_query()

    def retry_query(self):
        if self.command.text().strip():
            self._edited(self.command.text())
            self._query()
        else:
            self.reset()

    def cancel_plan(self):
        self.flow.pending_voice = None
        self.executor.cancel()
        self.retry_query()
        self.command.setFocus()
        self.command.selectAll()

    def _enter(self):
        if self._busy:
            return
        if self.mode in {"waiting", "loading"}:
            self._enter_pending = True
            if self.mode == "waiting":
                self._query()
        elif self.primary:
            self.primary()
        elif self.rows:
            if self.selected == -1:
                self._select(0)
            else:
                self._activate(self.selected)

    def eventFilter(self, obj, event):
        if (
            event.type() in {QEvent.Type.WindowDeactivate, QEvent.Type.Hide}
            and obj is self
            and hasattr(self, "flow")
            and self.flow.recording
        ):
            self.flow.abort_voice()
            self.reset()
        if (
            event.type() in {QEvent.Type.KeyPress, QEvent.Type.KeyRelease}
            and isinstance(obj, QWidget)
            and obj.window() is self
            and event.key() == Qt.Key.Key_F4
            and (
                not event.modifiers()
                or event.type() == QEvent.Type.KeyRelease
                and self.flow.recording
            )
            and self.mic.isVisible()
        ):
            if not event.isAutoRepeat():
                if event.type() == QEvent.Type.KeyPress:
                    self.flow.voice_start()
                else:
                    self.flow.voice_release()
            return True
        if (
            event.type() != QEvent.Type.KeyPress
            or not isinstance(obj, QWidget)
            or obj.window() is not self
        ):
            return False
        self.last_activity = time.monotonic()
        key = event.key()
        if key in {Qt.Key.Key_Return, Qt.Key.Key_Enter}:
            if not event.isAutoRepeat():
                if isinstance(obj, QAbstractButton) and obj is not self.remember:
                    obj.click()
                else:
                    self._enter()
            return True
        if key == Qt.Key.Key_Escape:
            if not event.isAutoRepeat():
                if self.mode in {"home", "result", "busy", "running", "report"}:
                    self.dismiss()
                elif self.mode in {"preview", "approval"}:
                    self.cancel_plan()
                else:
                    self.reset()
            return True
        if self.mode in {"home", "suggestions", "options"} and self.rows:
            if key == Qt.Key.Key_Down:
                self._select(self.selected + 1)
                return True
            if key == Qt.Key.Key_Up:
                self._select(self.selected - 1 if self.selected >= 0 else -1)
                return True
        return False

    def _expire(self):
        if not self._busy:
            self.flow.stale()
        if self.mode != "home" and not self._busy and time.monotonic() - self.last_activity >= 600:
            self.clear_context()

    def clear_context(self):
        self.flow.clear()
        self.memory.clear()
        self._edit_memory.clear()
        self._previous_text = ""
        if self._busy:
            self._invalidate()
        else:
            self.reset()

    def dismiss(self):
        if self.tray:
            self.hide()
            if self._busy:
                self._invalidate()
            else:
                self.reset()
        else:
            self.quit_requested.emit()

    def closeEvent(self, event):
        event.ignore()
        self.dismiss()
