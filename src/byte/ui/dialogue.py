"""Palette orchestration. Only the current request may update the UI or start a run."""

import threading
import time
from dataclasses import replace
from uuid import uuid4

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QFrame, QInputDialog, QPlainTextEdit, QVBoxLayout

from byte.ai.commands import Intent, Router, from_action, save_as, single
from byte.ai.model import Ollama, candidates_for, interpret
from byte.ai.personal import Dictation
from byte.ai.voice import Recording, Transcriber
from byte.core.alarms import display_time
from byte.core.executor import CREATION
from byte.core.types import ActionPlan, ByteError, Op, Template
from byte.core.workflow import Prepared, Report, Runner
from byte.music.provider import MUSIC, NAMES, Item
from byte.search.text import norm
from byte.storage.library import Entry
from byte.ui.editor import Editor, choose_values, symbol_for
from byte.ui.speech import VoiceReview, remember_result
from byte.ui.theme import graphic
from byte.ui.widgets import OptionRow, ask, button, horizontal, label
from byte.windows.filesystem import user_error


def current_intent(plan):
    return Intent(
        "plan",
        plan.entry.scenario.name,
        entry=plan.entry,
        values=dict(plan.params),
        items=plan.transient,
    )


class Dialogue(QObject):
    progress = Signal(str, object)
    changed = Signal()
    status = Signal(str)
    trial = Signal(object, str)

    def destination(self, entry):
        names = list(
            dict.fromkeys(NAMES[s.provider] for s in entry.scenario.steps if s.op in MUSIC)
        )
        if names:
            self.p.status.setText(" · ".join(names))
        elif any(s.op == Op.SITE for s in entry.scenario.steps):
            self.p.status.setText("HTTPS")

    def __init__(self, palette, runner: Runner):
        super().__init__(palette)
        self.p = palette
        self.store = palette.store
        self.runner = runner
        self.router = Router(palette.planner)
        self.music = runner.services.music
        self.alarms = runner.services.alarms
        self.progress.connect(self._progress, Qt.ConnectionType.QueuedConnection)
        self.previous = None
        self.expires = 0
        self.study = False
        self.approved = None
        self.last_report = None
        self._active_token = ""
        self.transcriber = Transcriber()
        self.recording = None
        self.clear_voice()
        self.sync()

    def sync(self):
        enabled = self.store.get("voice") == "1"
        self.p.mic.setVisible(enabled)
        self.transcriber.commands = self.store.get("voice.mode", "commands") == "commands"
        if not enabled:
            self.abort_voice()
            self.pending_voice = None

    def clear(self):
        self.runner.discard()
        self.abort_voice()
        self.study = False
        self.previous = None
        self.approved = None
        self.expires = 0
        self.last_report = None
        self.clear_voice()

    def clear_voice(self):
        self.voice_text = False
        self.review = None
        self.pending_voice = None

    def finish_voice(self, success):
        pending = self.pending_voice
        self.clear_voice()
        if success and pending:
            remember_result(self.p, pending)

    def review_edit(self, text):
        if self.p.mode == "dictation" and self.review:
            self.review.edited()
            return True
        draft = self.pending_voice
        if draft and draft.command != text:
            # The user can notice an error after seeing a plan or an empty search.
            # Review again, preserving both the caret and the per-utterance opt-out.
            self.pending_voice = None
            self.review = VoiceReview(self.p, draft.transcript, resume=draft)
            return True
        return False

    def stale(self):
        if self.expires and time.monotonic() >= self.expires:
            self.clear()
            return True
        return False

    def editing(self):
        self.runner.discard()
        self.approved = None
        self.last_report = None
        self.stale()

    def remember(self, intent):
        self.previous = intent
        self.expires = time.monotonic() + 600
        self.study = False

    def remember_action(self, plan):
        try:
            entry = from_action(plan)
        except ByteError:
            self.previous = None
            return
        note = (
            "В сценарии сохраняется структура. Введённый текст документа исключён."
            if plan.creation and plan.creation.template == Template.TEXT
            else ""
        )
        self.remember(Intent("plan", entry.scenario.name, note, entry))

    def error(self, exc):
        self.status.emit("Ошибка")
        self.p.show_error(user_error(exc))

    def _job(self, caption, work, ready, *, error=None, symbol="shield", esc="Назад"):
        p = self.p
        p._invalidate()
        ticket = p._query_id
        cancel = p._cancel = threading.Event()
        p._stage("checking")
        p._message(symbol, caption)
        p._footer("", esc)
        if symbol == "music":
            p.status.setText("Музыкальный сервис")
        elif symbol == "model":
            p.status.setText("Ollama · локально")
        self.status.emit("Проверяю")

        def done(value):
            if ticket != p._query_id or cancel.is_set():
                return
            try:
                if isinstance(value, ByteError):
                    (error or self.error)(value)
                else:
                    ready(value)
            except Exception as exc:
                self.error(exc)

        p.jobs.run(lambda: work(cancel.is_set), done, done)

    def show(self, intent: Intent):
        p = self.p
        p._stage("options")
        p.view = None
        self.status.emit("Нашёл" if intent.kind != "message" else "Уточните")
        if intent.kind == "message":
            p._message("warning", intent.title, intent.detail)
            if intent.key:
                p.primary = lambda: p.settings_requested.emit(intent.key)
                p.body.addWidget(
                    button("Открыть настройки", p.primary, "soft"),
                    alignment=Qt.AlignmentFlag.AlignHCenter,
                )
            p._footer("Настройки" if p.primary else "", "Назад")
            return
        multiple = intent.kind == "choose"
        options = intent.choices if multiple else (intent,)
        p._section(
            intent.title if multiple else "Команда",
            "Уточните выбор" if multiple else "Нажмите Enter",
        )
        for choice in options[:5]:
            icon = {
                "model": "model",
                "catalog": "music",
                "playlist": "music",
                "timer_info": "timer",
                "timer_cancel": "timer",
                "timer_id": "timer",
                "copy": "copy",
                "pin": "star",
                "stop": "stop",
                "study": "note",
                "forget": "apps",
                "edit": "edit",
            }.get(choice.kind, "scenarios")
            if choice.entry and len(choice.entry.scenario.steps) == 1:
                icon = symbol_for(choice.entry.scenario.steps[0].op)
            detail = choice.detail
            if choice.entry and choice.entry.scenario.steps[0].op in MUSIC:
                step = choice.entry.scenario.steps[0]
                device = self.music.selection(step.provider)[1]
                detail = f"{NAMES[step.provider]} · {device or 'Устройство не выбрано'}"
            p._add(
                OptionRow(icon, choice.title, detail or "Открыть действие", choice.source),
                lambda opt=choice: self.dispatch(opt),
            )
        if not multiple:
            p._select(0)
        if intent.kind == "model":
            p.body.addWidget(
                button(
                    "Без ИИ · показать результаты поиска",
                    lambda: p.show_view(intent.target),
                    "soft",
                )
            )
        p._footer(
            "Выбрать"
            if multiple
            else ("Продолжить" if self.voice_text or not intent.direct else "Выполнить"),
            "Назад",
        )
        if intent.provider:
            p.status.setText(NAMES[intent.provider])
        elif intent.entry:
            self.destination(intent.entry)

    def dispatch(self, intent: Intent):
        p = self.p
        try:
            if intent.kind == "plan":
                self.prepare(intent)
            elif intent.kind == "model":
                self.interpret(intent)
            elif intent.kind in {"edit", "new"}:
                self.editor(intent, save=True, preserve=False)
            elif intent.kind == "study":
                self.study_prompt()
            elif intent.kind in {"timer_info", "timer_cancel", "timer_id"}:
                self.timer_action(intent)
            elif intent.kind in {"catalog", "playlist"}:
                self.lookup(intent)
            elif intent.kind == "item":
                self.item(intent.target)
            elif intent.kind == "stop":
                self.runner.stop()
                self.message("Остановка запрошена")
            elif intent.kind == "copy":

                def path(_):
                    with (
                        self.runner.store.lock,
                        p.executor.validator.check(ActionPlan(Op.REVEAL, intent.target)) as (
                            _,
                            target,
                        ),
                    ):
                        return str(target)

                def copied(value):
                    QGuiApplication.clipboard().setText(value)
                    self.message("Путь скопирован", value, completed=True)

                self._job("Проверяю путь…", path, copied)
            elif intent.kind == "pin":
                if self.voice_text and not ask(p, "Закрепить проект?", intent.detail, "Закрепить"):
                    return
                with self.store.lock:
                    if intent.target not in self.store.projects():
                        raise ByteError("changed", "Укажите проект заново.")
                    self.store.put("project", intent.key)
                self.message("Основной проект · " + intent.detail, completed=True)
            elif intent.kind == "forget":
                if ask(p, intent.title + "?", intent.detail, "Забыть"):
                    with self.store.lock:
                        if self.store.aliases().get(intent.key) != intent.target:
                            raise ByteError("changed", "Псевдоним уже изменён.")
                        self.store.forget(intent.key)
                    self.message("Псевдоним удалён")
            else:
                self.show(intent)
        except Exception as exc:
            self.error(exc)

    def message(self, title, detail="", *, symbol="check", completed=False):
        p = self.p
        p._stage("result")
        p._message(symbol, title, detail)
        self.finish_voice(completed)
        p.primary = p.reset
        p.body.addWidget(
            button("К командам", p.reset, "soft"), alignment=Qt.AlignmentFlag.AlignRight
        )
        p._footer("К командам")
        p.command.setFocus()
        p.command.selectAll()
        self.status.emit("Готово")

    def study_prompt(self):
        p = self.p
        self.study = True
        self.expires = time.monotonic() + 600
        p._stage("options")
        p._message(
            "note",
            "Учёба · какой предмет и номер работы?",
            "Напишите, например, «Электроника, четвёртая». Байт покажет файл и таймер до создания.",
        )
        subjects = [r for r in self.store.roots() if r.rights.open and r.rights.create]
        for root in subjects[:5]:
            p._add(
                OptionRow("folder", root.name, str(root.path), "Предмет"),
                lambda name=root.name: p.prefill(name + ", "),
            )
        if not subjects:
            p.primary = lambda: p.settings_requested.emit("roots")
            p.body.addWidget(button("Добавить папку предмета", p.primary, "soft"))
        p._footer("Предмет" if subjects else "Папки", "Назад")
        p.command.setFocus()
        p.command.selectAll()

    def timer_action(self, intent):
        if intent.kind == "timer_id":
            alarm = next((x for x in self.alarms.pending("timer") if x.id == intent.key), None)
            if not alarm:
                raise ByteError("timer", "Таймер уже завершён или отменён.")
            if intent.query == "timer_cancel":
                if self.voice_text and not ask(
                    self.p, "Остановить таймер?", alarm.label, "Остановить"
                ):
                    return
                self.alarms.cancel(alarm.id)
                self.message("Таймер отменён", alarm.label)
            else:
                self.message(
                    alarm.label,
                    "Осталось " + alarm.remaining(self.alarms.clock()),
                    symbol="timer",
                    completed=True,
                )
            return
        active = [
            x
            for x in self.alarms.pending("timer")
            if not intent.query or norm(x.label) == norm(intent.query)
        ]
        if not active:
            self.message(
                "Нет активных таймеров с таким названием"
                if intent.query
                else "Нет активных таймеров",
                symbol="timer",
            )
            return
        choices = tuple(
            Intent(
                "timer_id",
                x.label,
                "Осталось " + x.remaining(self.alarms.clock()) + " · " + display_time(x.due),
                key=x.id,
                query=intent.kind,
            )
            for x in active
        )
        if len(choices) == 1:
            self.timer_action(choices[0])
        else:
            self.show(Intent("choose", "Выберите таймер", choices=choices))

    def interpret(self, intent):
        name = self.store.get("model.name", "qwen3:4b")

        def work(cancelled):
            if self.store.get("model.enabled") != "1":
                raise ByteError("model", "Локальная модель отключена.")
            return interpret(
                Ollama(name), intent.query, candidates_for(self.store, intent.query), cancelled
            )

        def received(proposal):
            entry = Entry(proposal.scenario, proposal.bindings)
            self.prepare(Intent("plan", entry.scenario.name, entry=entry, source=name))

        def failed(exc):
            p = self.p
            p._stage("error")
            p._message("model", "Уточните команду", str(exc))
            controls = horizontal()
            controls.addWidget(button("Настройки", lambda: p.settings_requested.emit("model")))
            controls.addStretch()
            controls.addWidget(button("Повторить", lambda: self.interpret(intent)))
            p.primary = lambda: p.show_view(intent.target)
            controls.addWidget(button("Поиск без ИИ", p.primary, "primary"))
            p.body.addLayout(controls)
            p._footer("Поиск без ИИ", "Отмена")

        self._job(
            f"Разбираю команду на этом ПК · {name}", work, received, error=failed, symbol="model"
        )

    def scenario(self, entry, *, automatic=True):
        if self.p._busy:
            self.p.present()
            return
        self.p.reset()
        self.p.present()
        self.p.command.blockSignals(True)
        self.p.command.setText(entry.scenario.name)
        self.p.command.blockSignals(False)
        self.prepare(Router.scenario(entry), automatic=automatic)

    def prepare(self, intent, *, automatic=True):
        p = self.p
        entry = intent.entry
        if not entry or self.runner.running or p._busy:
            return
        values = dict(intent.values)
        if entry.scenario.parameters and any(a.id not in values for a in entry.scenario.parameters):
            values = choose_values(p, self.store, entry, values)
            if values is None:
                return
        self.remember(replace(intent, values=values))

        def ready(plan):
            self.approved = plan
            direct = (
                automatic
                and intent.direct
                and len(plan.steps) == 1
                and plan.steps[0].step.op in (MUSIC | {Op.TIMER}) - {Op.PLAY}
            )
            trusted = automatic and intent.source == "Сценарий" and plan.trusted
            if not self.voice_text and plan.runnable and (direct or trusted):
                self.execute(plan, automatic=trusted)
            else:
                self.card(plan, intent.source)

        self._job(
            "Проверяю все шаги…",
            lambda stop: self.runner.prepare(
                entry, values, cancelled=stop, items=dict(intent.items)
            ),
            ready,
        )
        self.destination(entry)

    def editor(self, intent, *, save, preserve=False):
        p = self.p
        if p._busy:
            return
        self.pending_voice = None
        original = intent.entry
        message = intent.detail if intent.kind == "edit" else ""
        if save and intent.kind not in {"edit", "new"} and original:
            if original.revision:
                original = original.duplicate()
            else:
                original = save_as(intent, original.scenario.name).entry
            if intent.items:
                message = "Сначала запомните плейлист в разделе «Музыка», затем укажите привязку."
            elif "Введённый текст" in intent.detail:
                message = intent.detail
        dlg = Editor(p, self.runner, p.jobs, original, save=save, message=message)
        if not dlg.exec():
            return
        self.changed.emit()
        entry = dlg.saved
        if not save or preserve and entry.enabled:
            vals = {
                param.id: intent.values[param.id]
                for param in entry.scenario.parameters
                if param.id in intent.values
            }
            self.prepare(
                Intent(
                    "plan",
                    entry.scenario.name,
                    "",
                    entry,
                    vals,
                    source="Редактор",
                    items=intent.items if not save else (),
                ),
                automatic=False,
            )
        elif self.previous and intent.kind == "edit" and intent.source == "Диалог":
            self.prepare(self.previous, automatic=False)
        else:
            self.message(
                "Сценарий сохранён",
                entry.scenario.name + " · Для запуска выберите его в «Сценариях».",
            )

    def save_current(self):
        if self.previous and not self.stale():
            self.editor(self.previous, save=True, preserve=self.p.mode == "plan")

    def _open_existing(self, preview):
        self.runner.discard()
        self.p.open_existing(preview)

    def alternative(self, plan, index):
        try:
            candidate = self.runner.alternative(plan, index)
            self.prepare(replace(current_intent(plan), entry=candidate), automatic=False)
        except Exception as exc:
            self.error(exc)

    def _step_panel(self, i, row, *, status="", note="", danger=False):
        p = self.p
        frame = QFrame()
        frame.setObjectName("problem" if danger else "step")
        line = horizontal(12)
        frame.setLayout(line)
        line.setContentsMargins(11, 9, 13, 9)
        picture = label()
        picture.setPixmap(graphic("warning" if danger else symbol_for(row.step.op), 34, tile=True))
        line.addWidget(picture, 0, Qt.AlignmentFlag.AlignTop)
        col = QVBoxLayout()
        col.setSpacing(3)
        line.addLayout(col, 1)
        title = horizontal()
        title.addWidget(label(f"{i + 1}. {row.title}", "heading", wrap=True), 1)
        title.addWidget(
            label(
                status or ("Обязательный" if row.required else "При ошибке продолжить"),
                "small" if not danger else "error",
            )
        )
        col.addLayout(title)
        if note:
            content = label(note, "muted", wrap=True)
            content.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            col.addWidget(content)
        p.body.addWidget(frame)
        return col

    def card(self, plan: Prepared, source="План"):
        p = self.p
        self.approved = plan
        p._stage("plan")
        self.status.emit("Подтвердите" if plan.runnable else "Нужна правка")
        hint = "Голос · проверьте текст и числа" if self.voice_text else source
        p._section(plan.entry.scenario.name, hint)
        for i, row in enumerate(plan.steps):
            col = self._step_panel(i, row, note=row.detail, danger=bool(row.error))
            preview = row.preview
            if preview and row.action.op == Op.NOTE and preview.sample and not row.error:
                sample = QPlainTextEdit()
                sample.setReadOnly(True)
                sample.setAccessibleName("Предпросмотр создаваемого файла")
                sample.setPlainText(preview.sample)
                sample.setFixedHeight(min(122, max(51, 26 + preview.sample.count("\n") * 18)))
                col.addWidget(sample)
            if row.error:
                col.addWidget(label(row.error, "error", wrap=True))
            if preview and preview.conflict:
                controls = horizontal()
                controls.addWidget(
                    button(
                        "Открыть имеющийся", lambda checked=False, v=preview: self._open_existing(v)
                    )
                )
                controls.addWidget(
                    button(
                        "Выбрать " + preview.alternative[:35],
                        lambda checked=False, n=i: self.alternative(plan, n),
                        "soft",
                    )
                )
                controls.addStretch()
                col.addLayout(controls)
            elif row.code == "link" and row.item:
                col.addWidget(
                    button(
                        "Открыть страницу",
                        lambda checked=False, item=row.item: self.open_link(item),
                        "soft",
                    ),
                    alignment=Qt.AlignmentFlag.AlignLeft,
                )
            elif row.error and row.step.op in MUSIC:
                col.addWidget(
                    button("Настроить плеер", lambda: p.settings_requested.emit("music"), "soft"),
                    alignment=Qt.AlignmentFlag.AlignLeft,
                )
        controls = horizontal(6)
        controls.addWidget(button("Отмена", p.reset))
        controls.addWidget(
            button("Изменить", lambda: self.editor(current_intent(plan), save=False))
        )
        controls.addWidget(button("Сохранить как сценарий", self.save_current, "soft"))
        controls.addStretch()
        if plan.runnable:
            p.primary = lambda: self.execute(plan)
            submit = button("Выполнить", p.primary, "primary", "play")
            submit.setObjectName("runPlan")
            controls.addWidget(submit)
        else:
            controls.addWidget(
                button(
                    "Проверить снова",
                    lambda: self.prepare(current_intent(plan), automatic=False),
                    "primary",
                )
            )
        p.body.addSpacing(8)
        p.body.addLayout(controls)
        p._footer("Выполнить" if plan.runnable else "", "Отмена")
        self.destination(plan.entry)
        p.command.setFocus()
        p.command.selectAll()
        p._previous_text = ""

    def execute(self, plan, *, automatic=False):
        p = self.p
        if p._busy:
            return
        p._invalidate()
        ticket = p._query_id
        self._active_token = plan.token
        self.approved = None
        p._busy = True
        p.gear.setEnabled(False)

        def done(result):
            p._busy = False
            p.gear.setEnabled(True)
            self._active_token = ""
            if isinstance(result, Report) and any(x.step.op in CREATION for x in result.plan.steps):
                p.refresh_requested.emit()
            if ticket != p._query_id:
                p.reset()
                self.status.emit("Завершено")
                return
            if isinstance(result, ByteError):
                self.error(result)
            else:
                self.results(result)

        self._render_run(plan, ())
        p.jobs.run(
            lambda: self.runner.run(plan, automatic=automatic, progress=self.progress.emit),
            done,
            done,
        )

    def _progress(self, token, results):
        p = self.p
        plan = self.runner.running
        if self._active_token == token and p.mode == "running" and plan and plan.token == token:
            self._render_run(plan, results)

    def _render_run(self, plan, results):
        p = self.p
        p._stage("running")
        self.status.emit("Выполняю")
        p._section(plan.entry.scenario.name, f"Выполнено {len(results)} из {len(plan.steps)}")
        for i, row in enumerate(plan.steps):
            outcome = results[i] if i < len(results) else None
            self._step_panel(
                i,
                row,
                status="Готово"
                if outcome and outcome.state == "done"
                else "Ошибка"
                if outcome
                else "Выполняю…"
                if i == len(results)
                else "Ожидает",
                note=outcome.message if outcome else row.detail,
                danger=bool(outcome and outcome.state != "done"),
            )
        p.body.addWidget(
            button("Остановить сценарий", self.runner.stop, "danger", "stop"),
            alignment=Qt.AlignmentFlag.AlignRight,
        )
        p._footer("", "Скрыть")
        self.destination(plan.entry)

    def results(self, report: Report):
        p = self.p
        p._stage("report")
        self.last_report = report
        self.remember(current_intent(report.plan))
        title = {
            "done": "Готово",
            "partial": "Выполнено частично",
            "cancelled": "Остановлено",
            "error": "Остановлено после ошибки",
        }[report.state]
        self.status.emit(title)
        p._section(title, report.plan.entry.scenario.name[:42])
        self.finish_voice(report.state == "done")
        for i, (row, out) in enumerate(zip(report.plan.steps, report.outcomes, strict=True)):
            if (
                row.step.op in MUSIC
                and row.action
                and row.action.service
                and out.state != "skipped"
            ):
                result = "подтверждено" if out.state == "done" else out.code
                if out.message.startswith("Уже"):
                    result = "уже выполнено"
                self.trial.emit(row.action, result)
            state = {
                "done": "Готово",
                "error": "Ошибка",
                "warning": "Предупреждение",
                "skipped": "Пропущено",
            }[out.state]
            col = self._step_panel(
                i, row, status=state, note=out.message, danger=out.state != "done"
            )
            if out.target:
                p.memory.select(out.target, row.project.id if row.project else "")
            if out.target or out.state != "done":
                actions = horizontal()
                if out.target:
                    actions.addWidget(
                        button(
                            "Открыть папку",
                            lambda checked=False, t=out.target: p.perform(
                                ActionPlan(Op.OPEN if t.is_dir else Op.REVEAL, t)
                            ),
                            "",
                            "reveal",
                        )
                    )
                if out.state != "done" and out.code != "dependency":
                    actions.addWidget(
                        button(
                            "Повторить этот шаг",
                            lambda checked=False, n=i: self.retry(report, n),
                            "soft",
                            "refresh",
                        )
                    )
                if out.state != "done":
                    if row.step.op in MUSIC:
                        actions.addWidget(
                            button("Исправить привязку", lambda: p.settings_requested.emit("music"))
                        )
                    else:
                        actions.addWidget(
                            button(
                                "Исправить привязку", lambda: self.editor(self.previous, save=False)
                            )
                        )
                actions.addStretch()
                col.addLayout(actions)
        controls = horizontal()
        controls.addWidget(button("Сохранить как сценарий", self.save_current, "soft"))
        controls.addStretch()
        controls.addWidget(button("К командам", p.reset, "primary"))
        p.body.addSpacing(8)
        p.body.addLayout(controls)
        p.primary = p.reset
        p._footer("К командам")
        self.destination(report.plan.entry)
        p._previous_text = ""
        p.command.setFocus()
        p.command.selectAll()
        self.changed.emit()

    def retry(self, report, index):
        def ready(plan):
            self.remember(current_intent(plan))
            self.card(plan, "Повтор одного шага")

        self._job("Проверяю выбранный шаг…", lambda stop: self.runner.retry(report, index), ready)

    def lookup(self, intent):
        def work(stop):
            if intent.kind == "playlist":
                saved = [
                    i
                    for k, i in self.music.saved(intent.provider)
                    if norm(i.name) == norm(intent.query)
                ]
                if saved:
                    return saved
            return self.music.catalog(intent.provider, intent.query, intent.key)

        def done(items):
            if not items:
                self.message(
                    "Музыка не найдена",
                    "Уточните название или проверьте доступ к плейлистам.",
                    symbol="music",
                )
                return
            rows = tuple(
                Intent("item", item.name, item.subtitle, source=NAMES[item.provider], target=item)
                for item in items[:5]
            )
            self.show(Intent("choose", "Выберите в " + NAMES[intent.provider], choices=rows))

        def error(exc):
            self.show(Intent("message", "Проверьте подключение", str(exc), key="music"))

        self._job("Ищу в " + NAMES[intent.provider] + "…", work, done, error=error, symbol="music")

    def open_link(self, item):
        self._job(
            "Открываю страницу сервиса…",
            lambda stop: self.music.open(item) if not stop() else None,
            lambda result: self.message(result.message, symbol="music", completed=True),
            symbol="music",
        )

    def _remember_playlist(self, item):
        name, ok = QInputDialog.getText(
            self.p, "Байт · Плейлист", "Использовать после «Включи плейлист…»", text=item.name[:100]
        )
        if ok:
            try:
                self.music.remember(item, name)
                self.changed.emit()
                self.item(item, notice="Сохранено · " + name)
            except Exception as exc:
                self.error(exc)

    def start_item(self, item):
        key = next((k for k, i in self.music.saved(item.provider) if i.id == item.id), "")
        transient = ()
        if not key:
            key = uuid4().hex
            transient = ((key, item),)
        intent = single(
            "Включить плейлист",
            {
                "op": "music.play_context",
                "provider": item.provider,
                "playlist": "playlist.selected",
            },
            item.name,
            bindings={"playlist.selected": key},
            items=transient,
        )
        self.prepare(intent)

    def test_item(self, item):
        try:
            s = self.music.snapshot(item.provider, item=item)
            plan = ActionPlan(Op.PLAY, service=s)
            if not ask(
                self.p,
                "Проверить запуск Spotify?",
                f"Байт один раз запустит «{item.name}» на устройстве «{s.label}». Текущая очередь может измениться.",
                "Проверить запуск",
            ):
                return

            def work(stop):
                with self.p.executor.validator.check(plan):
                    pass
                return self.music.test_playlist(plan, stop)

            def finish(result):
                self.trial.emit(
                    plan, result.code if isinstance(result, ByteError) else "подтверждено"
                )
                self.item(
                    item, notice=str(result) if isinstance(result, ByteError) else result.message
                )

            self._job(
                "Ожидаю подтверждения плейлиста…",
                work,
                finish,
                error=finish,
                symbol="music",
            )
        except Exception as exc:
            self.error(exc)

    def item(self, item: Item, notice=""):
        p = self.p
        p._stage("music_item")
        p._message("music", item.name, item.subtitle)
        p.body.addWidget(label(item.url, "path", wrap=True))
        if notice:
            p.body.addWidget(label(notice, "muted", wrap=True))
        controls = horizontal(6)
        controls.addWidget(button("Назад", p.retry_query))
        controls.addWidget(button("Открыть ссылку", lambda: self.open_link(item), "", "open"))
        controls.addStretch()
        if item.playlist:
            controls.addWidget(button("Запомнить", lambda: self._remember_playlist(item), "soft"))
            controls.addWidget(button("Проверить план", lambda: self.start_item(item), "primary"))
        p.body.addLayout(controls)
        if item.provider == "spotify" and item.playlist:
            p.body.addWidget(
                button("Проверить запуск на устройстве…", lambda: self.test_item(item), "soft"),
                alignment=Qt.AlignmentFlag.AlignRight,
            )
        p._footer("", "Назад")
        p.status.setText(NAMES[item.provider])

    def voice_start(self):
        p = self.p
        if self.recording or p._busy or self.store.get("voice") != "1":
            return
        p._invalidate()
        self.editing()
        self.clear_voice()
        p.last_activity = time.monotonic()
        p.executor.cancel()
        ticket = p._query_id
        recording = self.recording = Recording()
        p.voice_limit.start(30000)
        p._stage("listening")
        p._message(
            "voice",
            "Микрофон включён",
            "Говорите, пока удерживаете кнопку или F4. Отпустите для распознавания. До 30 секунд.",
        )
        p.status.setText("Микрофон")
        self.status.emit("Слушаю")
        p._footer("", "Отмена")
        p.status.setText("Микрофон")

        def done(value):
            if self.recording is not recording:
                return
            p.voice_limit.stop()
            self.recording = None
            p.status.setText("Локально")
            if ticket != p._query_id:
                return
            if isinstance(value, ByteError):
                self.error(value)
            elif not value:
                self.message(
                    "Запись не получена", "Удерживайте микрофон до конца фразы.", symbol="voice"
                )
            else:
                self.voice_text = True
                self.review = VoiceReview(p, value)
                self.status.emit("Проверьте текст")

        p.jobs.run(lambda: Dictation(self.store, self.transcriber).listen(recording), done, done)

    def voice_release(self):
        self.p.voice_limit.stop()
        if self.recording and self.recording.held:
            self.recording.release()
            self.p._stage("listening")
            self.p.status.setText("Локально")
            self.p._message("voice", "Микрофон выключен", "Распознаю речь на этом ПК…")
            self.p._footer("", "Отмена")

    def abort_voice(self):
        if self.recording:
            self.p.voice_limit.stop()
            self.recording.cancel()
            self.recording = None
            self.p.status.setText("Локально")
