"""Review dictated text before parsing. Only completed actions can update memory."""

import sqlite3
from dataclasses import dataclass, field
from html import escape

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QHeaderView,
    QLineEdit,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from byte.ai.personal import Transcript
from byte.core.phrases import eligible, pairable
from byte.core.types import ByteError
from byte.search.text import norm
from byte.storage.voice import LIMIT, VoiceMemory
from byte.ui.theme import font
from byte.ui.widgets import ask, button, horizontal, label


@dataclass(frozen=True, slots=True)
class VoiceDraft:
    transcript: Transcript
    command: str = field(repr=False)
    save: bool

    def original(self):
        # Built-in pronunciations are tied to the current catalog, never to a past app.
        if self.transcript.source == "По словарю" and norm(self.command) == norm(
            self.transcript.text
        ):
            return self.command
        return self.transcript.heard


class VoiceReview:
    def __init__(self, palette, transcript: Transcript, *, resume: VoiceDraft | None = None):
        p = self.p = palette
        self.transcript = transcript
        if resume is None:
            p.command.blockSignals(True)
            p.command.setText(transcript.text)
            p.command.blockSignals(False)
        p._stage("dictation")
        p._message(
            "voice",
            "Проверьте распознанный текст",
            "Исправьте имена, числа и отрицания в строке. Команда пока не выполнена.",
        )
        row = horizontal()
        self.heard = label("", "muted", wrap=True)
        self.revert = button("Вернуть услышанное", self.restore, "soft")
        row.addWidget(self.heard, 1)
        row.addWidget(self.revert)
        p.body.addLayout(row)
        self.hint = label("", "muted", wrap=True)
        p.body.addWidget(self.hint)
        row = horizontal()
        self.save = QCheckBox("Запомнить после выполнения")
        self.save.setChecked(resume.save if resume else transcript.learning)
        self.save.setVisible(transcript.learning)
        self.save.toggled.connect(self.edited)
        row.addWidget(self.save)
        row.addStretch()
        self.parse = button("Разобрать команду", self.submit, "primary")
        row.addWidget(self.parse)
        p.body.addLayout(row)
        self.edited()
        p.command.setFocus()
        if resume is None:
            p.command.end(False)

    def restore(self):
        self.p.command.setText(self.transcript.heard)
        self.p.command.setFocus()
        self.p.command.end(False)

    def edited(self):
        p = self.p
        text = p.command.text().strip()
        changed = norm(text) != norm(self.transcript.heard)
        source = self.transcript.source if norm(text) == norm(self.transcript.text) else ""
        heading = f"{source} · услышано" if source else "Услышано"
        self.heard.setText(f"{heading} «{self.transcript.heard}»")
        self.heard.setVisible(changed)
        self.revert.setVisible(changed)
        ready = bool(text) and "…" not in text and "..." not in text
        self.parse.setEnabled(ready)
        p.primary = self.submit if ready else None
        p.clear_button.setVisible(bool(text))
        p._footer("Разобрать" if ready else "", "Отмена")
        can_save = self.transcript.learning and eligible(text)
        self.save.setEnabled(can_save)
        hint = self.transcript.error
        if not ready:
            hint = (
                "Часть фразы не распознана. Замените многоточие или запишите команду ещё раз."
                if text
                else "Введите команду или запишите её ещё раз."
            )
        elif self.transcript.learning and not can_save:
            hint = "Эту фразу Байт не запомнит."
        elif can_save and self.save.isChecked():
            if not pairable(self.transcript.heard):
                hint = "Байт запомнит только готовую команду."
            elif not changed and self.transcript.source == "Ваше исправление":
                hint = "Выполните исходную команду, чтобы убрать прежнюю правку."
            elif changed and source != "По словарю":
                hint = "В следующий раз Байт предложит эту правку для той же фразы."
        self.hint.setText(hint)
        self.hint.setVisible(bool(hint))

    def submit(self):
        p = self.p
        if p.flow.review is not self or not self.parse.isEnabled():
            return
        p.flow.pending_voice = VoiceDraft(
            self.transcript, p.command.text(), self.transcript.learning and self.save.isChecked()
        )
        p.flow.review = None
        p.retry_query()
        p._enter()


def remember_result(p, phrase: VoiceDraft):
    """A dictionary failure must not turn a successful action into a failed one."""
    memory = VoiceMemory(p.store)
    try:
        if not phrase.save or p.store.get("voice") != "1" or p.command.text() != phrase.command:
            return
        saved = memory.remember(phrase.original(), phrase.command)
    except (ByteError, sqlite3.Error):
        p.body.addWidget(
            label(
                "Не удалось сохранить фразу. Проверьте память голоса в настройках.",
                "error",
                wrap=True,
            )
        )
        return
    if saved is None:
        return
    row = horizontal()
    caption = label(
        "Запомнил исправление" if saved.changed else "Запомнил голосовую команду",
        "muted",
        wrap=True,
    )
    row.addWidget(caption, 1)

    def undo():
        try:
            memory.forget(saved)
        except (ByteError, sqlite3.Error):
            caption.setText("Не удалось удалить фразу")
            return
        caption.setText("Фраза удалена из памяти голоса")
        forget.hide()

    forget = button("Забыть", undo)
    row.addWidget(forget)
    p.body.addLayout(row)


class VoiceDictionary(QDialog):
    def __init__(self, owner):
        super().__init__(owner)
        self.setWindowTitle("Мои голосовые команды")
        self.owner = owner
        self.memory = VoiceMemory(owner.store)
        area = self.screen().availableGeometry()
        self.resize(min(742, area.width() - 28), min(516, area.height() - 60))
        column = QVBoxLayout(self)
        column.setContentsMargins(20, 18, 20, 18)
        column.setSpacing(10)
        column.addWidget(label("Мои голосовые команды", "title"))
        column.addWidget(
            label(
                f"Байт помнит до {LIMIT} последних команд. Правка действует при совпадении всей фразы. "
                "Выберите строку, чтобы вставить команду в панель или забыть её.",
                "muted",
                wrap=True,
            )
        )
        self.search = QLineEdit()
        self.search.setPlaceholderText("Найти команду или исходную фразу")
        self.search.setAccessibleName("Поиск голосовых команд")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self.filter)
        column.addWidget(self.search)
        self.table = QTableWidget(0, 3)
        self.table.setObjectName("voicePhrases")
        self.table.setFont(font(14))
        self.table.setAccessibleName("Запомненные фразы")
        self.table.setHorizontalHeaderLabels(["Команда", "Услышано до правки", "Раз"])
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(38)
        header = self.table.horizontalHeader()
        header.setFont(font(13, True))
        header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        header.setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        header.resizeSection(2, 60)
        self.table.horizontalHeaderItem(2).setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        self.table.setWordWrap(False)
        self.table.setShowGrid(False)
        self.table.itemSelectionChanged.connect(self.choose)
        column.addWidget(self.table, 1)
        self.info = label("", "muted", wrap=True)
        column.addWidget(self.info)
        actions = horizontal()
        self.insert = button("Вставить", self.prefill, "soft")
        self.delete = button("Забыть", self.forget)
        self.erase = button("Очистить всё", self.clear_all, "danger")
        actions.addWidget(self.insert)
        actions.addWidget(self.delete)
        actions.addWidget(self.erase)
        actions.addStretch()
        actions.addWidget(button("Готово", self.accept, "primary"))
        column.addLayout(actions)
        self.load()

    def load(self):
        self.problem = ""
        try:
            self.entries = self.memory.entries()
        except ByteError as exc:
            self.entries = ()
            self.problem = str(exc)
        self.erase.setEnabled(bool(self.entries or self.problem))
        self.filter()

    def filter(self):
        query = norm(self.search.text())
        self.matches = [
            r for r in self.entries if query in norm(r.heard) or query in norm(r.command)
        ]
        self.table.blockSignals(True)
        self.table.setRowCount(0)
        self.table.setRowCount(len(self.matches))
        for index, row in enumerate(self.matches):
            for col, text in enumerate(
                (row.command, row.heard if row.changed else "—", str(row.uses))
            ):
                item = QTableWidgetItem(text)
                if col == 2:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                item.setToolTip(f"<qt>{escape(text)}</qt>")
                self.table.setItem(index, col, item)
        if self.matches:
            self.table.selectRow(0)
        self.table.blockSignals(False)
        self.info.setText(
            self.problem
            or (
                f"Показано {len(self.matches)} из {len(self.entries)}"
                if self.matches
                else "Ничего не найдено"
                if self.entries
                else "Пока нет запомненных команд"
            )
        )
        self.choose()

    def selected(self):
        rows = self.table.selectionModel().selectedRows()
        return self.matches[rows[0].row()] if rows else None

    def choose(self):
        enabled = self.selected() is not None
        self.insert.setEnabled(enabled)
        self.delete.setEnabled(enabled)

    def prefill(self):
        if record := self.selected():
            self.accept()
            self.owner.accept()
            self.owner.prefill.emit(record.command)

    def forget(self):
        if record := self.selected():
            try:
                self.memory.forget(record)
            except (ByteError, sqlite3.Error):
                self.info.setText("Не удалось удалить фразу.")
                return
            self.owner.changed.emit()
            self.load()

    def clear_all(self):
        if not ask(
            self,
            "Забыть все голосовые команды?",
            "Байт удалит все фразы и исправления из памяти голоса. Сценарии и псевдонимы сохранятся.",
            "Забыть всё",
        ):
            return
        try:
            self.memory.clear()
        except ByteError:
            self.info.setText("Не удалось очистить память голоса.")
            return
        self.owner.changed.emit()
        self.load()
