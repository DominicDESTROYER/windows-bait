"""Block editor shared by templates, local plans, scenarios and untrusted imports."""

import threading
from dataclasses import replace
from html import escape

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QIcon, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QDialog,
    QFormLayout,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QScrollArea,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from byte.core.compiler import TITLES
from byte.core.spec import parse_scenario
from byte.core.types import ByteError
from byte.core.workflow import Runner
from byte.storage.library import Entry, identifier
from byte.ui.inventory import inventory
from byte.ui.scenario_forms import (
    BIND_KINDS,
    KINDS,
    BindingPicker,
    ParameterForm,
    StepForm,
    ValuesDialog,
)
from byte.ui.theme import graphic
from byte.ui.widgets import button, dialog_fields, horizontal, label, tool
from byte.windows.filesystem import user_error


def symbol_for(op):
    return {
        "app": "apps",
        "document": "note",
        "note": "note-add",
        "folder": "folder",
        "project": "project",
        "site": "site",
        "timer": "timer",
        "reminder": "calendar",
        "music": "music",
    }.get(op.partition(".")[0], "scenarios")


def step_text(raw):
    details = []
    for key in (
        "project",
        "folder",
        "file",
        "app",
        "name",
        "site",
        "minutes",
        "provider",
        "percent",
        "playlist",
        "label",
        "at",
        "after_minutes",
    ):
        if key in raw:
            suffix = (
                " мин" if key in {"minutes", "after_minutes"} else "%" if key == "percent" else ""
            )
            details.append(str(raw[key]) + suffix)
    if raw.get("open_after"):
        details.append("открыть")
    return " · ".join(details)


def choose_values(parent, store, entry, initial=None):
    if not entry.scenario.parameters:
        return {}
    dlg = ValuesDialog(parent, store, entry, initial)
    if dlg.exec():
        return dlg.values
    return None


class VerifyDialog(QDialog):
    """A read-only check has its own runner. It cannot consume another preview."""

    def __init__(self, parent, runner, jobs, entry, values, *, trust=False):
        super().__init__(parent)
        self.setWindowTitle("Байт · Проверка сценария")
        self.resize(636, min(508, self.screen().availableGeometry().height() - 54))
        self.worker = Runner(runner.store, runner.launcher, runner.services)
        self.cancel = threading.Event()
        self.plan = None
        self.saved = None
        self.trust = trust
        outer = QVBoxLayout(self)
        outer.setContentsMargins(23, 22, 23, 20)
        outer.setSpacing(12)
        outer.addWidget(label(entry.scenario.name, "title", wrap=True))
        self.info = label(
            "Проверяю цели. Файлы и приложения останутся без изменений.", "muted", wrap=True
        )
        outer.addWidget(self.info)
        self.text = QPlainTextEdit()
        self.text.setReadOnly(True)
        self.text.setAccessibleName("Результат проверки")
        outer.addWidget(self.text)
        if trust:
            outer.addWidget(
                label(
                    "После одобрения точная фраза и настроенное расписание смогут запустить эту версию без предпросмотра.",
                    "muted",
                    wrap=True,
                )
            )
        actions = horizontal()
        actions.addStretch()
        actions.addWidget(button("Закрыть", self.reject))
        self.approve = button("Доверять этой версии", self.grant, "primary", "shield")
        self.approve.setVisible(trust)
        self.approve.setEnabled(False)
        actions.addWidget(self.approve)
        outer.addLayout(actions)
        self.finished.connect(lambda *_: self.cancel.set())
        jobs.run(
            lambda: self.worker.prepare(entry, values, cancelled=self.cancel.is_set),
            self.ready,
            self.failed,
        )

    def ready(self, plan):
        if self.cancel.is_set():
            return
        self.plan = plan
        rows = []
        for i, s in enumerate(plan.steps, 1):
            required = "обязательный" if s.required else "можно пропустить"
            rows.append(
                f"{i}. {s.title} · {required}\n"
                + s.detail
                + ("\n" + s.error if s.error else "\nПроверено")
            )
        self.text.setPlainText("\n\n".join(rows))
        if self.trust and not plan.trustable:
            self.info.setText(
                "Для плана с записью, параметрами, плейлистом или ошибкой требуется ручное подтверждение."
            )
        elif plan.runnable:
            self.info.setText(
                "Проверка завершена. План можно запустить."
                if not any(s.error for s in plan.steps)
                else "Обязательные шаги доступны. Остальные ошибки показаны ниже."
            )
        else:
            self.info.setText("Сначала исправьте цели или конфликты имён в редакторе.")
        self.approve.setEnabled(plan.trustable)

    def failed(self, exc):
        if not self.cancel.is_set():
            self.info.setText(str(exc))

    def grant(self):
        try:
            self.saved = self.worker.trust(self.plan)
        except ByteError as exc:
            self.failed(exc)
        else:
            self.accept()


class Editor(QDialog):
    def __init__(self, parent, runner, jobs, entry=None, *, save=True, message=""):
        super().__init__(parent)
        self.runner, self.jobs, self.store = runner, jobs, runner.store
        self.existing = entry
        self.persist = save
        self.saved = None
        self.unique = identifier()
        self.setWindowTitle("Байт · Конструктор сценариев")
        area = self.screen().availableGeometry()
        compact = area.height() < 780
        self.resize(min(836, area.width() - 28), min(688, area.height() - 54))
        self.setMinimumSize(min(640, area.width() - 28), min(482, area.height() - 54))
        outer = QVBoxLayout(self)
        if compact:
            outer.setContentsMargins(16, 10, 16, 10)
        else:
            outer.setContentsMargins(24, 18, 24, 17)
        outer.setSpacing(7 if compact else 10)
        head = horizontal()
        title = (
            ("Редактировать сценарий" if entry and entry.revision else "Новый сценарий")
            if save
            else "Изменить план"
        )
        head.addWidget(label(title, "title"))
        head.addStretch()
        head.addWidget(
            button(
                "Вернуть сохранённое" if entry and entry.revision else "Сбросить правки",
                self.revert,
                "",
                "refresh",
            )
        )
        outer.addLayout(head)
        body = dialog_fields(outer, scroll=compact, spacing=outer.spacing())
        if message:
            body.addWidget(label(message, "muted", wrap=True))
        form = QFormLayout()
        form.setVerticalSpacing(7)
        self.name = QLineEdit()
        self.name.setMaxLength(100)
        self.name.setPlaceholderText("Например, Подготовка к паре")
        self.name.setAccessibleName("Название сценария")
        form.addRow(label("Название", "overline"), self.name)
        self.phrases = QLineEdit()
        self.phrases.setPlaceholderText("Разделяйте фразы точкой с запятой")
        self.phrases.setAccessibleName("Точные фразы запуска")
        if save:
            form.addRow(label("Точные фразы", "overline"), self.phrases)
        else:
            self.phrases.hide()
        body.addLayout(form)
        self.tabs = QTabWidget()
        body.addWidget(self.tabs, 1)
        self.steps = inventory("Шаги сценария")
        if compact:
            self.steps.setMinimumHeight(98)
        self.steps.setObjectName("blocks")
        self.steps.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.steps.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.steps.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.steps.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.steps.itemDoubleClicked.connect(lambda *_: self.edit_step())
        page = self._tab("Действия")
        page.addWidget(
            label(
                "Перетащите шаги мышью или используйте Alt + ↑ и Alt + ↓. Двойной щелчок открывает шаг.",
                "muted",
                wrap=True,
            )
        )
        page.addWidget(self.steps, 1)
        bar = horizontal()
        self.add = button("Добавить шаг", self.add_step, "soft", "add")
        self.modify = button("Изменить", self.edit_step, "", "edit")
        self.remove = button("Убрать", self.remove_step, "danger")
        self.up = tool("up", "Поднять шаг · Alt + ↑", lambda: self.move_step(-1))
        self.down = tool("down", "Опустить шаг · Alt + ↓", lambda: self.move_step(1))
        for w in (self.add, self.modify, self.remove):
            bar.addWidget(w)
        bar.addStretch()
        bar.addWidget(self.up)
        bar.addWidget(self.down)
        page.addLayout(bar)
        self.steps.currentRowChanged.connect(self._buttons)
        self.steps.model().rowsMoved.connect(lambda *_: self._buttons())
        QShortcut(QKeySequence("Alt+Up"), self, activated=lambda: self.move_step(-1))
        QShortcut(QKeySequence("Alt+Down"), self, activated=lambda: self.move_step(1))
        page = self._tab("Параметры")
        page.addWidget(
            label(
                "Например, используйте {number} в имени файла и param.minutes в таймере. {today} подставляет дату запуска.",
                "muted",
                wrap=True,
            )
        )
        self.params = QListWidget()
        self.params.setObjectName("blocks")
        self.params.setAccessibleName("Параметры сценария")
        self.params.itemDoubleClicked.connect(lambda *_: self.edit_parameter())
        page.addWidget(self.params, 1)
        actions = horizontal()
        actions.addWidget(
            button("Добавить параметр", lambda: self.edit_parameter(True), "soft", "add")
        )
        actions.addWidget(button("Изменить", self.edit_parameter))
        actions.addWidget(
            button("Убрать", lambda: self.params.takeItem(self.params.currentRow()), "danger")
        )
        actions.addStretch()
        page.addLayout(actions)
        page = self._tab("Привязки")
        page.addWidget(
            label(
                "Выберите локальные объекты. В экспорт попадут только обозначения слева.",
                "muted",
                wrap=True,
            )
        )
        self.link_page = QScrollArea()
        self.link_page.setWidgetResizable(True)
        page.addWidget(self.link_page)
        self.pickers = {}
        self.tabs.currentChanged.connect(self.tab_changed)
        settings = horizontal(14)
        self.favourite = QCheckBox("В избранном")
        self.enabled = QCheckBox("Включён")
        self.shortcut = QLineEdit()
        self.shortcut.setPlaceholderText("Например, Ctrl+Alt+K")
        self.shortcut.setMaxLength(40)
        self.shortcut.setMaximumWidth(195)
        self.shortcut.setAccessibleName("Сочетание клавиш")
        if save:
            settings.addWidget(self.enabled)
            settings.addWidget(self.favourite)
            settings.addStretch()
            settings.addWidget(label("Горячая клавиша", "muted"))
            settings.addWidget(self.shortcut)
            body.addLayout(settings)
        body.addWidget(
            label(
                "Проверка не запускает программы. Изменения шагов и привязок сбрасывают доверие.",
                "small",
                wrap=True,
            )
        )
        self.error = label("", "error", wrap=True)
        self.error.hide()
        outer.addWidget(self.error)
        bottom = horizontal()
        bottom.addWidget(button("Проверить", self.verify, "soft", "shield"))
        bottom.addStretch()
        bottom.addWidget(button("Отмена", self.reject))
        self.submit = button("Сохранить" if save else "К предпросмотру", self.save, "primary")
        bottom.addWidget(self.submit)
        outer.addLayout(bottom)
        self.revert()

    def _tab(self, name):
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(9)
        self.tabs.addTab(widget, name)
        return layout

    def _buttons(self):
        index = self.steps.currentRow()
        self.modify.setEnabled(index >= 0)
        self.remove.setEnabled(index >= 0)
        self.up.setEnabled(index > 0)
        self.down.setEnabled(0 <= index < self.steps.count() - 1)
        self.add.setEnabled(self.steps.count() < 20)
        self.tabs.setTabText(0, f"Действия · {self.steps.count()}")

    def revert(self):
        entry = self.existing
        if entry and entry.revision:
            try:
                entry = self.runner.library.entry(entry.scenario.id)
                self.existing = entry
            except ByteError as exc:
                self.failed(exc)
                return
        self.pickers.clear()
        self.bindings = dict(entry.bindings) if entry else {}
        self.tabs.setCurrentIndex(0)
        self.name.setText(entry.scenario.name if entry else "")
        self.phrases.setText("; ".join(entry.scenario.phrases) if entry else "")
        self.shortcut.setText(entry.hotkey if entry else "")
        self.enabled.setChecked(entry.enabled if entry else True)
        self.favourite.setChecked(bool(entry and entry.favourite))
        self.steps.clear()
        self.params.clear()
        if entry:
            for step in entry.scenario.steps:
                self._put_step(step.model_dump(exclude_none=True))
            for param in entry.scenario.parameters:
                self._put_param(param.model_dump(exclude_none=True))
        self.error.hide()
        self.steps.setCurrentRow(0)
        self._buttons()

    @staticmethod
    def rows(widget):
        return [widget.item(i).data(Qt.ItemDataRole.UserRole) for i in range(widget.count())]

    def _put_step(self, raw, index=-1):
        reaction = (
            "обязательный" if raw.get("on_error", "stop") == "stop" else "при ошибке продолжить"
        )
        line = f"{raw['id']}  ·  {TITLES[raw['op']]}     /     {reaction}\n{step_text(raw)}"
        item = QListWidgetItem(QIcon(graphic(symbol_for(raw["op"]), 36, tile=True)), line)
        item.setToolTip("<qt>" + escape(line).replace("\n", "<br>") + "</qt>")
        item.setData(Qt.ItemDataRole.UserRole, raw)
        item.setSizeHint(QSize(150, 60))
        item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsDropEnabled)
        self.steps.insertItem(index if index >= 0 else self.steps.count(), item)
        self.steps.setCurrentItem(item)

    def _put_param(self, raw, index=-1):
        line = f"{raw['label']}    ·    {KINDS[raw['kind']]}    ·    {raw['id']}"
        if "default" in raw:
            line += f"    ·    {raw['default']}"
        item = QListWidgetItem(line)
        item.setData(Qt.ItemDataRole.UserRole, raw)
        self.params.insertItem(index if index >= 0 else self.params.count(), item)
        self.params.setCurrentItem(item)

    def edit_parameter(self, new=False):
        index = -1 if new else self.params.currentRow()
        if index < 0 and not new:
            return
        current = self.rows(self.params)
        dlg = ParameterForm(self, self.store, current[index] if index >= 0 else None)
        if dlg.exec():
            if any(p["id"] == dlg.param["id"] for i, p in enumerate(current) if i != index):
                self.failed(ByteError("parameter", "Укажите другое имя параметра."))
                return
            if index >= 0:
                self.params.takeItem(index)
            self._put_param(dlg.param, index)

    def add_step(self):
        self._step(-1)

    def edit_step(self):
        if self.steps.currentRow() >= 0:
            self._step(self.steps.currentRow())

    def _step(self, index):
        steps = self.rows(self.steps)
        keys = {x["id"] for x in steps}
        current = (
            steps[index]
            if index >= 0
            else {"id": next(f"s{i}" for i in range(1, 22) if f"s{i}" not in keys)}
        )
        dlg = StepForm(
            self,
            self.store,
            current,
            self.bindings,
            self.rows(self.params),
            steps[:index] if index >= 0 else steps,
            self.runner.services.music,
        )
        if dlg.exec():
            self.bindings = dlg.bindings
            if index >= 0:
                self.steps.takeItem(index)
            self._put_step(dlg.step, index)
            self._buttons()

    def move_step(self, direction):
        if self.tabs.currentIndex() != 0:
            return
        index = self.steps.currentRow()
        dest = index + direction
        if index < 0 or not 0 <= dest < self.steps.count():
            return
        item = self.steps.takeItem(index)
        self.steps.insertItem(dest, item)
        self.steps.setCurrentRow(dest)
        self._buttons()

    def remove_step(self):
        self.steps.takeItem(self.steps.currentRow())
        self._buttons()

    def _collect_links(self):
        for ref, picker in self.pickers.items():
            value = picker.value()
            if value:
                self.bindings[ref] = value
            else:
                self.bindings.pop(ref, None)

    def tab_changed(self, index):
        self._collect_links()
        self.pickers.clear()
        if index != 2:
            return
        box = QWidget()
        layout = QFormLayout(box)
        layout.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        layout.setVerticalSpacing(11)
        for raw in self.rows(self.steps):
            for key in ("app", "file", "folder", "project", "site", "playlist"):
                ref = raw.get(key, "")
                if not ref or ref.startswith(("param.", "result.")) or ref in self.pickers:
                    continue
                kind = ref.partition(".")[0]
                picker = BindingPicker(
                    self.store,
                    kind,
                    self.bindings.get(ref, ""),
                    music=self.runner.services.music,
                    provider=raw.get("provider"),
                )
                self.pickers[ref] = picker
                layout.addRow(label(f"{BIND_KINDS[kind]} · {ref}", "overline", wrap=True), picker)
        if not self.pickers:
            layout.addRow(
                label(
                    "Здесь нет постоянных привязок. Значения параметров запрашиваются перед запуском.",
                    "muted",
                    wrap=True,
                )
            )
        self.link_page.setWidget(box)

    def candidate(self):
        self._collect_links()
        raw = {
            "version": 1,
            "id": self.existing.scenario.id if self.existing else self.unique,
            "name": self.name.text(),
            "phrases": [s.strip() for s in self.phrases.text().split(";") if s.strip()],
            "parameters": self.rows(self.params),
            "steps": self.rows(self.steps),
        }
        if not raw["name"].strip():
            raise ByteError("name", "Введите название сценария.")
        sc = parse_scenario(raw)
        return Entry(
            sc,
            {ref: v for ref, v in self.bindings.items() if ref in sc.bindings()},
            revision=self.existing.revision if self.existing and self.persist else 0,
            enabled=self.enabled.isChecked() if self.persist else True,
            favourite=self.favourite.isChecked(),
            hotkey=self.shortcut.text().strip() if self.persist else "",
        )

    def failed(self, exc):
        self.error.setText(str(user_error(exc)))
        self.error.show()

    def verify(self):
        try:
            entry = replace(self.candidate(), revision=0, enabled=True)
            values = choose_values(self, self.store, entry)
            if values is not None:
                VerifyDialog(self, self.runner, self.jobs, entry, values).exec()
        except Exception as exc:
            self.failed(exc)

    def save(self):
        try:
            candidate = self.candidate()
            self.saved = self.runner.library.save(candidate) if self.persist else candidate
        except Exception as exc:
            self.failed(exc)
            return
        self.accept()
