"""Scenario library and calendar. Imports always open an untrusted editor first."""

from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import QDateTime, Signal
from PySide6.QtWidgets import QCheckBox, QDateTimeEdit, QFileDialog, QMenu, QVBoxLayout, QWidget

from byte.ai.commands import as_template
from byte.core.spec import MAX_JSON
from byte.core.templates import TEMPLATES
from byte.storage.library import imported
from byte.ui.editor import Editor, VerifyDialog, choose_values
from byte.ui.forms import Form
from byte.ui.inventory import EmptyList, fill, inventory, selection
from byte.ui.widgets import ask, button, group, horizontal, label
from byte.windows.filesystem import user_error


class ScheduleForm(Form):
    def __init__(self, parent, runner, entry):
        super().__init__(parent, runner.store, "Расписание", "Сохранить")
        self.alarms = runner.services.alarms
        self.entry = entry
        self.body.addWidget(label(entry.scenario.name, "heading", wrap=True))
        active = next(
            (x for x in self.alarms.schedules() if x.scenario_id == entry.scenario.id), None
        )
        self.when = QDateTimeEdit()
        self.when.setDisplayFormat("dd.MM.yyyy   HH:mm")
        self.when.setCalendarPopup(True)
        self.when.setDateTime(
            QDateTime.fromSecsSinceEpoch(int(active.due))
            if active and active.enabled
            else QDateTime.currentDateTime().addSecs(3600)
        )
        self.field("Первый запуск · местное время", self.when)
        self.daily = QCheckBox("Повторять каждый день в это время")
        self.daily.setChecked(bool(active and active.daily))
        self.body.addWidget(self.daily)
        self.on = QCheckBox("Расписание для этого сценария")
        self.on.setChecked(True)
        self.body.addWidget(self.on)
        self.body.addWidget(
            label(
                "Пропущенные запуски не повторяются. Без доверия и для записи на диск Байт покажет план и дождётся подтверждения.",
                "muted",
                wrap=True,
            )
        )
        if self.store.get("scheduling") != "1":
            self.body.addWidget(
                label(
                    "Общее расписание отключено. Включите его в разделе «Таймеры».",
                    "accent",
                    wrap=True,
                )
            )

    def apply(self):
        if self.on.isChecked():
            selected = self.when.dateTime()
            timestamp = selected.toSecsSinceEpoch() - selected.time().second()
            self.alarms.schedule(self.entry, timestamp, self.daily.isChecked())
        else:
            self.alarms.unschedule(self.entry.scenario.id)


class ScenarioPage(QWidget):
    changed = Signal()
    launch = Signal(object)

    def __init__(self, runner, jobs):
        super().__init__()
        self.runner, self.jobs, self.library = runner, jobs, runner.library
        page = QVBoxLayout(self)
        page.setContentsMargins(0, 0, 0, 0)
        page.setSpacing(11)
        box, body = group(9)
        body.addWidget(label("Начать с шаблона", "heading"))
        body.addWidget(
            label(
                "Выберите проект и VS Code для работы, папку предмета для учёбы или плеер для перерыва.",
                "muted",
                wrap=True,
            )
        )
        actions = horizontal()
        for sc, symbol in zip(TEMPLATES, ("project", "note", "timer"), strict=True):
            actions.addWidget(
                button(
                    sc.name,
                    lambda checked=False, t=sc: self.edit(as_template(self.runner.store, t)),
                    "soft",
                    symbol,
                )
            )
        actions.addStretch()
        body.addLayout(actions)
        page.addWidget(box)
        toolbar = horizontal()
        toolbar.addWidget(label("Мои сценарии", "heading"))
        toolbar.addStretch()
        toolbar.addWidget(button("Импорт", self.load))
        toolbar.addWidget(button("Создать", lambda: self.edit(None), "primary", "add"))
        page.addLayout(toolbar)
        self.list = inventory("Сохранённые сценарии")
        self.list.setMinimumHeight(155)
        self.list.currentRowChanged.connect(self.update_info)
        self.list.itemDoubleClicked.connect(lambda *_: self.edit(self.current()))
        page.addWidget(self.list, 1)
        self.empty = EmptyList(
            "scenarios",
            "Соберите первый сценарий",
            "Добавьте действия по одному или сохраните план из строки команд.",
        )
        page.addWidget(self.empty, 1)
        self.tools = QWidget()
        panel = QVBoxLayout(self.tools)
        panel.setContentsMargins(0, 0, 0, 0)
        self.info = label("", "muted", wrap=True)
        panel.addWidget(self.info)
        buttons = horizontal(6)
        self.run_button = button("Запустить", self.run, "primary", "play")
        buttons.addWidget(self.run_button)
        buttons.addWidget(button("Изменить", lambda: self.edit(self.current()), "", "edit"))
        buttons.addWidget(button("Проверить", self.check))
        self.schedule = button("Расписание", self.schedule_entry, "", "calendar")
        buttons.addWidget(self.schedule)
        self.more = button("Ещё", self.more_menu)
        buttons.addWidget(self.more)
        buttons.addStretch()
        panel.addLayout(buttons)
        page.addWidget(self.tools)
        self.alert = label("", "error", wrap=True)
        self.alert.hide()
        page.addWidget(self.alert)
        self.refresh()

    def failed(self, exc):
        self.alert.setText(str(user_error(exc)))
        self.alert.show()

    def refresh(self, key=""):
        self.alert.hide()
        self.entries = {e.scenario.id: e for e in self.library.entries()}
        rows = []
        for k, e in self.entries.items():
            status = "Отключён" if not e.enabled else "Доверенный" if e.trusted else "С проверкой"
            detail = f"{len(e.scenario.steps)} шаг.   ·   {status}   ·   Версия {e.revision}"
            if e.hotkey:
                detail += "   ·   " + e.hotkey
            rows.append((k, "star" if e.favourite else "scenarios", e.scenario.name, detail))
        fill(self.list, rows, key)
        self.empty.setVisible(not rows)
        self.tools.setVisible(bool(rows))
        self.update_info()

    def current(self):
        return self.entries.get(selection(self.list))

    def update_info(self):
        entry = self.current()
        if not entry:
            return
        self.run_button.setEnabled(entry.enabled)
        self.schedule.setEnabled(entry.enabled)
        text = "Фразы  ·  " + ", ".join(entry.scenario.phrases or [entry.scenario.name])
        active = next(
            (
                s
                for s in self.runner.services.alarms.schedules()
                if s.scenario_id == entry.scenario.id
            ),
            None,
        )
        if active and active.enabled:
            text += "\n" + active.text
            if self.runner.store.get("scheduling") != "1":
                text += " · Общая настройка выключена"
        self.info.setText(text)

    def edit(self, entry, *, message=""):
        editor = Editor(self, self.runner, self.jobs, entry, message=message)
        if editor.exec():
            self.changed.emit()
            self.refresh(editor.saved.scenario.id)

    def load(self):
        name = QFileDialog.getOpenFileName(self, "Импортировать сценарий", "", "Сценарии (*.json)")[
            0
        ]
        if name:
            try:
                with Path(name).open("rb") as source:
                    entry = imported(source.read(MAX_JSON + 1))
                self.edit(
                    entry,
                    message="Импортированная копия. Свяжите объекты на этом ПК. Доверие и сочетание клавиш отключены.",
                )
            except Exception as exc:
                self.failed(exc)

    def export(self):
        entry = self.current()
        path = QFileDialog.getSaveFileName(
            self, "Экспортировать сценарий", entry.scenario.id + ".json", "Сценарии (*.json)"
        )[0]
        if not path:
            return
        try:
            dest = Path(path)
            if dest.suffix.lower() != ".json":
                dest = dest.with_name(dest.name + ".json")
            with dest.open("x", encoding="utf-8") as file:
                file.write(entry.scenario.export() + "\n")
            self.info.setText("Сохранена копия без локальных привязок · " + str(dest))
        except Exception as exc:
            self.failed(exc)

    def check(self, trust=False):
        entry = self.current()
        if not entry:
            return
        try:
            values = choose_values(self, self.runner.store, entry)
            if values is None:
                return
            dlg = VerifyDialog(
                self,
                self.runner,
                self.jobs,
                entry if entry.enabled else replace(entry, revision=0, enabled=True),
                values,
                trust=trust,
            )
            if dlg.exec() and dlg.saved:
                self.changed.emit()
                self.refresh(entry.scenario.id)
        except Exception as exc:
            self.failed(exc)

    def run(self):
        if self.current() and self.current().enabled:
            self.launch.emit(self.current())

    def schedule_entry(self):
        e = self.current()
        if e and ScheduleForm(self, self.runner, e).exec():
            self.changed.emit()
            self.refresh(e.scenario.id)

    def more_menu(self):
        entry = self.current()
        if not entry:
            return
        menu = QMenu(self)
        duplicate = menu.addAction("Создать копию")
        fav = menu.addAction("Убрать из избранного" if entry.favourite else "Добавить в избранное")
        enabled = menu.addAction("Отключить" if entry.enabled else "Включить")
        trust = menu.addAction("Отозвать доверие" if entry.trusted else "Проверить и доверять…")
        trust.setEnabled(entry.enabled)
        export = menu.addAction("Экспортировать JSON")
        menu.addSeparator()
        remove = menu.addAction("Удалить сценарий")
        action = menu.exec(self.more.mapToGlobal(self.more.rect().bottomLeft()))
        try:
            if action == duplicate:
                self.edit(entry.duplicate())
                return
            if action == export:
                self.export()
                return
            if action == fav:
                self.library.save(replace(entry, favourite=not entry.favourite))
            elif action == enabled:
                self.library.save(replace(entry, enabled=not entry.enabled))
            elif action == trust:
                if not entry.trusted:
                    self.check(trust=True)
                    return
                self.library.mark_trusted(entry, "")
            elif action == remove and ask(
                self, "Удалить сценарий?", entry.scenario.name, "Удалить"
            ):
                self.library.remove(entry)
            else:
                return
            self.changed.emit()
            self.refresh(entry.scenario.id)
        except Exception as exc:
            self.failed(exc)
