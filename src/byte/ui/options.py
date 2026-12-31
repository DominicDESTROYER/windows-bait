"""Opt-in features, timers, sites and metadata-only local diagnostics."""

import threading
import time
from datetime import datetime

from PySide6.QtCore import QDateTime, Qt, QTimer
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QCheckBox,
    QDateTimeEdit,
    QDialog,
    QHeaderView,
    QLineEdit,
    QPlainTextEdit,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from byte.ai.commands import single
from byte.ai.model import MODELS, Candidate, Ollama, interpret
from byte.ai.voice import Transcriber
from byte.core.alarms import display_time
from byte.core.compiler import TITLES
from byte.core.types import ByteError
from byte.ui.forms import Form
from byte.ui.inventory import EmptyList, fill, inventory, selection
from byte.ui.scenario_forms import dropdown
from byte.ui.speech import VoiceDictionary
from byte.ui.widgets import ask, button, group, horizontal, label


class Page(QWidget):
    def __init__(self, owner):
        super().__init__()
        self.owner = owner
        self.runner, self.jobs, self.store = owner.runner, owner.jobs, owner.store
        self.library = self.runner.library
        self.page = QVBoxLayout(self)
        self.page.setContentsMargins(0, 0, 0, 0)
        self.page.setSpacing(12)


class ModelPage(Page):
    def __init__(self, owner):
        super().__init__(owner)
        self.cancel = threading.Event()
        box, col = group()
        col.addWidget(label("Локальная модель · Ollama", "heading"))
        col.addWidget(
            label(
                "Поиск, создание, псевдонимы, плеер и сохранённые сценарии работают без ИИ. Для свободных формулировок Байт может обратиться к Ollama на 127.0.0.1:11434.",
                "muted",
                wrap=True,
            )
        )
        self.enabled = QCheckBox("Предлагать локальный разбор по нажатию Enter")
        self.enabled.setChecked(self.store.get("model.enabled") == "1")
        self.enabled.toggled.connect(lambda x: self.set_option("model.enabled", str(int(x))))
        col.addWidget(self.enabled)
        tools = horizontal()
        self.select = dropdown(
            [(k, k) for k in reversed(MODELS)], self.store.get("model.name", "qwen3:4b")
        )
        self.select.setAccessibleName("Модель Qwen")
        self.select.currentIndexChanged.connect(
            lambda *_: self.set_option("model.name", self.select.currentData())
        )
        tools.addWidget(self.select, 1)
        self.check_button = button("Проверить", self.check, "soft", "refresh")
        self.compare = button("Сравнить на этом ПК", lambda: self.check(True))
        tools.addWidget(self.check_button)
        tools.addWidget(self.compare)
        col.addLayout(tools)
        self.note = label(
            "В Ollama установите qwen3:4b или qwen3:1.7b. Байт сам ничего не скачивает.",
            "muted",
            wrap=True,
        )
        col.addWidget(self.note)
        self.stop = button("Остановить сравнение", self._stop)
        self.stop.hide()
        col.addWidget(self.stop, alignment=Qt.AlignmentFlag.AlignLeft)
        col.addWidget(
            label(
                "Модель получает текст и до восьми коротких названий. Пути, файлы и токены не передаются. Перед запуском показывается план.",
                "small",
                wrap=True,
            )
        )
        self.page.addWidget(box)
        mic, body = group()
        body.addWidget(label("Голосовой ввод · Vosk", "heading"))
        self.voice = QCheckBox("Удерживать F4 или микрофон в строке команды")
        self.voice.setChecked(self.store.get("voice") == "1")
        self.voice.toggled.connect(lambda on: self.set_option("voice", str(int(on))))
        body.addWidget(self.voice)
        self.mode = dropdown(
            [("commands", "Типовые команды"), ("free", "Свободная диктовка")],
            self.store.get("voice.mode", "commands"),
        )
        self.mode.setAccessibleName("Режим распознавания речи")
        self.mode.currentIndexChanged.connect(
            lambda *_: self.set_option("voice.mode", self.mode.currentData())
        )
        body.addWidget(self.mode)
        row = horizontal()
        self.learn = QCheckBox("Запоминать команды и исправления")
        self.learn.setChecked(self.store.get("voice.learn", "1") == "1")
        self.learn.toggled.connect(lambda on: self.set_option("voice.learn", str(int(on))))
        row.addWidget(self.learn)
        row.addStretch()
        row.addWidget(button("Мои команды", self.show_dictionary, "soft"))
        body.addLayout(row)
        body.addWidget(
            label(
                "До 100 выполненных фраз хранятся под защитой вашей учётной записи Windows. "
                "Отключение приостановит запоминание и применение правок.",
                "muted",
                wrap=True,
            )
        )
        available = Transcriber().available()
        body.addWidget(
            label(
                (
                    "Русская модель установлена. "
                    if available
                    else "Нужна полная сборка с русской моделью Vosk. "
                )
                + "Запись длится до 30 секунд и не сохраняется. Отпустите кнопку, проверьте текст, отрицания и числа. Для произвольных имён выберите диктовку.",
                "muted",
                wrap=True,
            )
        )
        self.voice.setEnabled(available)
        self.page.addWidget(mic)
        self.page.addStretch()

    def show_dictionary(self):
        dialog = VoiceDictionary(self.owner)
        try:
            dialog.exec()
        finally:
            dialog.deleteLater()

    def set_option(self, key, value):
        self.store.put(key, value)
        self.owner.changed.emit()

    def _stop(self):
        self.cancel.set()
        self.note.setText("Останавливаю после текущего запроса…")

    def check(self, compare=False):
        self.cancel.set()
        event = self.cancel = threading.Event()
        self.select.setEnabled(False)
        self.check_button.setEnabled(False)
        self.compare.setEnabled(False)
        self.stop.setVisible(compare)
        self.note.setText(
            "Сравниваю на трёх вымышленных командах. Первый ответ может занять до 15 секунд."
            if compare
            else "Проверяю установленные модели…"
        )

        def work():
            names = Ollama().installed()
            if not names:
                return "Совместимые локальные модели не найдены. Установите одну из двух версий Qwen3 в Ollama."
            if not compare:
                return "Доступно на этом ПК · " + ", ".join(names)
            results = []
            options = (Candidate("folder.f", "Учёба", "x"), Candidate("app.a", "Telegram", "y"))
            for name in sorted(names):
                elapsed = []
                correct = 0
                for text, op in [
                    ("Открой папку Учёба", "folder.open"),
                    ("Запусти Telegram", "app.launch"),
                    ("Засеки 12 минут", "timer.start"),
                ]:
                    if event.is_set():
                        return "Сравнение остановлено."
                    start = time.monotonic()
                    try:
                        reply = interpret(Ollama(name), text, options, event.is_set)
                        correct += int(
                            len(reply.scenario.steps) == 1 and reply.scenario.steps[0].op == op
                        )
                    except ByteError:
                        pass
                    elapsed.append(time.monotonic() - start)
                results.append(f"{name} · {correct}/3 верно · максимум {max(elapsed):.1f} с")
            return (
                "\n".join(results)
                + "\nЕсли ответы дольше 5 с, выберите меньшую модель или отключите локальный разбор."
            )

        def done(value):
            if event is not self.cancel:
                return
            self.select.setEnabled(True)
            self.check_button.setEnabled(True)
            self.compare.setEnabled(True)
            self.stop.hide()
            self.note.setText(str(value))

        self.jobs.run(work, done, done)

    def sync(self):
        for widget, value in (
            (self.voice, self.store.get("voice") == "1"),
            (self.learn, self.store.get("voice.learn", "1") == "1"),
            (self.enabled, self.store.get("model.enabled") == "1"),
        ):
            widget.blockSignals(True)
            widget.setChecked(value)
            widget.blockSignals(False)
        for widget, key, default in (
            (self.select, "model.name", "qwen3:4b"),
            (self.mode, "voice.mode", "commands"),
        ):
            widget.blockSignals(True)
            widget.setCurrentIndex(max(0, widget.findData(self.store.get(key, default))))
            widget.blockSignals(False)


class SiteForm(Form):
    def __init__(self, parent, owner):
        super().__init__(parent, owner.store, "Добавить сайт", "Сохранить")
        self.library = owner.runner.library
        self.name = QLineEdit()
        self.name.setMaxLength(100)
        self.name.setPlaceholderText("Репозиторий проекта")
        self.url = QLineEdit()
        self.url.setMaxLength(2048)
        self.url.setPlaceholderText("https://…")
        self.field("Имя после «Открой»", self.name)
        self.field("Адрес HTTPS", self.url)
        self.body.addWidget(
            label(
                "Ссылка сохранится только на этом ПК. Не добавляйте адреса с секретами и разовыми кодами.",
                "muted",
                wrap=True,
            )
        )

    def apply(self):
        self.site = self.library.add_site(self.name.text(), self.url.text())


class SitePage(Page):
    def __init__(self, owner):
        super().__init__(owner)
        self.page.addWidget(
            label(
                "Байт открывает вручную добавленные адреса в системном браузере. Команда «Открой репозиторий проекта» ищет здесь точное имя.",
                "muted",
                wrap=True,
            )
        )
        self.list = inventory("Избранные сайты")
        self.empty = EmptyList(
            "site", "Добавьте первый сайт", "Укажите адрес HTTPS и короткое название для запуска."
        )
        self.page.addWidget(self.list, 1)
        self.page.addWidget(self.empty, 1)
        tools = horizontal()
        tools.addWidget(button("Добавить сайт", self.add, "primary", "add"))
        self.open = button("Открыть", self.open_site, "", "open")
        tools.addWidget(self.open)
        tools.addStretch()
        self.remove = button("Забыть сайт", self.forget, "danger")
        tools.addWidget(self.remove)
        self.page.addLayout(tools)
        self.refresh()

    def add(self):
        form = SiteForm(self, self.owner)
        if form.exec():
            self.owner.changed.emit()
            self.refresh(form.site.id)

    def forget(self):
        if ask(
            self, "Забыть сайт?", "В сценариях с этим сайтом понадобится новая привязка.", "Забыть"
        ):
            self.library.remove_site(selection(self.list))
            self.owner.changed.emit()
            self.refresh()

    def open_site(self):
        self.owner.intent(
            single(
                "Открыть сайт",
                {"op": "site.open", "site": "site.a"},
                bindings={"site.a": selection(self.list)},
            )
        )

    def refresh(self, key=""):
        sites = self.library.sites()
        fill(self.list, [(s.id, "site", s.name, s.url) for s in sites], key)
        self.open.setEnabled(bool(sites))
        self.remove.setEnabled(bool(sites))
        self.empty.setVisible(not sites)


class AlarmForm(Form):
    def __init__(self, parent, store, reminder):
        super().__init__(parent, store, "Напоминание" if reminder else "Таймер", "К предпросмотру")
        self.reminder = reminder
        self.name = QLineEdit("" if reminder else "Таймер")
        self.name.setMaxLength(100)
        self.field("Текст уведомления", self.name)
        if reminder:
            self.date = QDateTimeEdit()
            self.date.setDisplayFormat("dd.MM.yyyy   HH:mm")
            self.date.setCalendarPopup(True)
            self.date.setDateTime(QDateTime.currentDateTime().addSecs(3600))
            self.field("Местное время", self.date)
            self.app = dropdown(
                [("", "Только уведомить"), *((a.id, a.name) for a in store.apps() if a.approved)]
            )
            self.field("Предложить запуск по нажатию", self.app)
        else:
            self.amount = QSpinBox()
            self.amount.setRange(1, 180)
            self.amount.setValue(25)
            self.field("Минуты · 1–180", self.amount)

    def apply(self):
        title = self.name.text().strip()
        if self.reminder:
            step = {
                "op": "reminder.add",
                "label": title,
                "at": self.date.dateTime().toString("yyyy-MM-dd HH:mm"),
            }
            args = {}
            if self.app.currentData():
                step["app"] = "app.selected"
                args[step["app"]] = self.app.currentData()
            self.value = single("Напоминание", step, bindings=args)
        else:
            self.value = single(
                "Таймер", {"op": "timer.start", "minutes": self.amount.value(), "label": title}
            )


class TimersPage(Page):
    def __init__(self, owner):
        super().__init__(owner)
        self.alarms = self.runner.services.alarms
        actions = horizontal()
        actions.addWidget(button("Новый таймер", lambda: self.add(False), "primary", "timer"))
        actions.addWidget(button("Напоминание", lambda: self.add(True), "soft", "add"))
        actions.addStretch()
        self.remove = button("Отменить", self.cancel, "danger")
        actions.addWidget(self.remove)
        self.page.addLayout(actions)
        self.list = inventory("Активные таймеры и напоминания")
        self.empty = EmptyList(
            "timer",
            "Сейчас нет таймеров",
            "Напишите «Поставь таймер на 15 минут» или «Завтра в 9 открыть расписание».",
        )
        self.page.addWidget(self.list, 1)
        self.page.addWidget(self.empty, 1)
        panel, body = group()
        self.schedule = QCheckBox("Включить запуск сценариев по расписанию")
        self.schedule.toggled.connect(self.toggle)
        body.addWidget(self.schedule)
        body.addWidget(
            label(
                "Задайте время в разделе «Сценарии». Пропущенные события не повторяются. Для работы Байт должен оставаться запущенным.",
                "muted",
                wrap=True,
            )
        )
        self.upcoming = label("", "accent", wrap=True)
        body.addWidget(self.upcoming)
        body.addWidget(
            button("К сценариям", lambda: owner.select("scenarios"), "soft"),
            alignment=Qt.AlignmentFlag.AlignLeft,
        )
        self.page.addWidget(panel)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.timer.setInterval(1000)
        self.refresh()

    def showEvent(self, event):
        self.timer.start()
        self.refresh()
        super().showEvent(event)

    def hideEvent(self, event):
        self.timer.stop()
        super().hideEvent(event)

    def add(self, reminder):
        form = AlarmForm(self, self.store, reminder)
        if form.exec():
            self.owner.intent(form.value)

    def cancel(self):
        key = selection(self.list)
        if key:
            try:
                self.alarms.cancel(key)
            except ByteError as exc:
                self.owner._error(exc)
            self.refresh()

    def toggle(self, active):
        self.store.put("scheduling", str(int(active)))
        self.owner.changed.emit()
        self.refresh()

    def refresh(self):
        active = self.alarms.pending()
        self.remove.setEnabled(bool(active))
        self.empty.setVisible(not active)
        fill(
            self.list,
            [
                (
                    a.id,
                    "timer" if a.kind == "timer" else "calendar",
                    a.label,
                    display_time(a.due) + " · " + a.remaining(self.alarms.clock()),
                )
                for a in active
            ],
        )
        self.schedule.blockSignals(True)
        self.schedule.setChecked(self.store.get("scheduling") == "1")
        self.schedule.blockSignals(False)
        scheduled = [
            f"{self.library.entry(s.scenario_id).scenario.name} · {s.text}"
            for s in self.alarms.schedules()
            if s.enabled
        ]
        self.upcoming.setText("\n".join(scheduled) if scheduled else "Запуски пока не назначены.")


STATE_LABELS = {
    "done": "Готово",
    "running": "Выполняется",
    "waiting": "Ожидает",
    "skipped": "Пропущено",
    "interrupted": "Прервано",
    "warning": "Предупреждение",
    "error": "Ошибка",
    "partial": "Частично",
    "cancelled": "Остановлено",
}


class DiagnosticDialog(QDialog):
    def __init__(self, owner, jobs):
        super().__init__(owner)
        self.jobs = jobs
        self.cancel = threading.Event()
        self.finished.connect(lambda _result: self.cancel.set())
        self.setWindowTitle("Байт · Самопроверка")
        self.resize(665, 420)
        body = QVBoxLayout(self)
        body.setSpacing(12)
        body.setContentsMargins(22, 20, 22, 18)
        body.addWidget(label("Проверить Байт на этом компьютере", "heading"))
        body.addWidget(
            label(
                "Байт создаст и удалит тестовые файлы во временной папке. Ваши папки и база останутся без изменений. Запуск программ и плеер заменены имитаторами.",
                "muted",
                wrap=True,
            )
        )
        self.report = QPlainTextEdit()
        self.report.setAccessibleName("Результаты самопроверки")
        self.report.setReadOnly(True)
        self.report.setPlaceholderText("Здесь появятся результаты семи проверок.")
        body.addWidget(self.report, 1)
        actions = horizontal()
        self.copy = button("Скопировать отчёт", self.clipboard, "soft", "copy")
        self.copy.setEnabled(False)
        actions.addWidget(self.copy)
        actions.addStretch()
        actions.addWidget(button("Закрыть", self.reject))
        self.run_button = button("Проверить", self.start, "primary", "shield")
        actions.addWidget(self.run_button)
        body.addLayout(actions)

    def clipboard(self):
        QGuiApplication.clipboard().setText(self.report.toPlainText())
        self.copy.setText("Скопировано")

    def start(self):
        from byte.diagnostics import run_checks, summary

        self.copy.setEnabled(False)
        self.copy.setText("Скопировать отчёт")
        self.run_button.setEnabled(False)
        self.report.setPlainText("Проверяю локальные функции…")

        def finish(results):
            if self.cancel.is_set():
                return
            ok = not isinstance(results, ByteError)
            self.report.setPlainText(summary(results) if ok else "Не удалось выполнить проверку.")
            self.run_button.setEnabled(True)
            self.copy.setEnabled(ok)

        self.jobs.run(lambda: run_checks(self.cancel.is_set), finish, finish)


class JournalPage(Page):
    def __init__(self, owner):
        super().__init__(owner)
        self.page.addWidget(
            label(
                "Последние 7 дней · до 250 операций. Журнал не содержит запросов, путей, названий файлов или токенов.",
                "muted",
                wrap=True,
            )
        )
        self.table = QTableWidget(0, 4)
        self.table.setAccessibleName("Журнал операций")
        self.table.setHorizontalHeaderLabels(["Когда", "Операция", "Результат · код", "Время"])
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.verticalHeader().hide()
        self.table.setShowGrid(False)
        self.table.setAlternatingRowColors(True)
        self.table.setStyleSheet(
            "QTableWidget {border:1px solid #E5E5EF;border-radius:8px;alternate-background-color:#F8F8FC;background:white;} QHeaderView::section {background:#F2EFFF;border:0;padding:7px;}"
        )
        self.table.setMinimumHeight(190)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.page.addWidget(self.table, 1)
        action = horizontal()
        action.addWidget(button("Обновить", self.refresh, "soft", "refresh"))
        action.addWidget(button("Самопроверка", self.diagnostics, "", "shield"))
        action.addStretch()
        action.addWidget(button("Очистить историю", self.clear, "danger"))
        self.page.addLayout(action)
        self.history = QCheckBox("Запоминать открытые через Байта документы для поиска")
        self.history.toggled.connect(self.toggle)
        self.page.addWidget(self.history)
        self.page.addWidget(
            label(
                "При включении хранятся только идентификатор файла и время открытия. Спросите «Найди последний открытый через Байта PDF».",
                "muted",
                wrap=True,
            )
        )
        self.refresh()

    def diagnostics(self):
        dialog = DiagnosticDialog(self, self.jobs)
        dialog.exec()
        dialog.deleteLater()

    def refresh(self):
        self.history.blockSignals(True)
        self.history.setChecked(self.store.get("history") == "1")
        self.history.blockSignals(False)
        rows = self.runner.journal.rows()
        self.table.setRowCount(len(rows))
        for i, row in enumerate(rows):
            state = STATE_LABELS.get(row["state"], row["state"])
            if row["run_state"] == "interrupted":
                state += " · запуск прерван"
            elif row["code"] not in {"ok", ""}:
                state += " · " + row["code"]
            cells = [
                datetime.fromtimestamp(row["started"]).strftime("%d.%m %H:%M:%S"),
                TITLES.get(row["op"], row["op"]),
                state,
                f"{row['duration_ms']} мс",
            ]
            for j, text in enumerate(cells):
                self.table.setItem(i, j, QTableWidgetItem(text))

    def clear(self):
        if ask(
            self,
            "Очистить историю?",
            "Будут удалены завершённые записи журнала и история открытия документов.",
            "Очистить",
        ):
            self.store.clear_history()
            self.owner.changed.emit()
            self.refresh()

    def toggle(self, on):
        self.store.put("history", str(int(on)))
        if not on:
            with self.store.write() as db:
                db.execute("DELETE FROM opened")
        self.owner.changed.emit()
