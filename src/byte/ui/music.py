"""Opt-in account connections, explicit player selection and live confirmation matrix."""

import contextlib
import threading
import time

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QLineEdit,
    QPlainTextEdit,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from byte.core.compiler import TITLES
from byte.core.executor import Executor
from byte.core.types import ActionPlan, ByteError, Op
from byte.music.provider import NAMES
from byte.music.spotify import REDIRECT, login_spotify
from byte.music.yandex import VERSION, complete_login, request_login
from byte.ui.inventory import fill, inventory, selection
from byte.ui.options import Page
from byte.ui.scenario_forms import dropdown
from byte.ui.widgets import ask, button, horizontal, label


class ConnectDialog(QDialog):
    def __init__(self, parent, owner, provider):
        super().__init__(parent)
        self.owner = owner
        self.hub = owner.runner.services.music
        self.jobs = owner.jobs
        self.provider = provider
        self.cancel = threading.Event()
        self.pending = None
        self.setWindowTitle("Байт · " + NAMES[provider])
        self.setFixedWidth(530)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(26, 21, 26, 20)
        outer.setSpacing(12)
        outer.addWidget(label("Подключить " + NAMES[provider], "title"))
        self.code = label("", "title")
        self.code.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.code.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        if provider == "spotify":
            outer.addWidget(
                label(
                    "Укажите публичный Client ID приложения Spotify. Добавьте этот адрес возврата в Dashboard Spotify.",
                    "muted",
                    wrap=True,
                )
            )
            url = label(REDIRECT, "path")
            url.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            outer.addWidget(url)
            self.client_id = QLineEdit()
            self.client_id.setMaxLength(64)
            self.client_id.setPlaceholderText("Client ID · 32 символа")
            self.client_id.setAccessibleName("Client ID Spotify")
            outer.addWidget(self.client_id)
            self.scope = QCheckBox("Отдельно запросить доступ к приватным плейлистам")
            outer.addWidget(self.scope)
            outer.addWidget(
                label(
                    "Авторизация через браузер с PKCE. Байт запросит чтение состояния и управление плеером. Для управления требуется Premium.",
                    "muted",
                    wrap=True,
                )
            )
        else:
            outer.addWidget(
                label(
                    f"Для входа используется неофициальная библиотека yandex-music {VERSION}. Разрешения определяет Яндекс. Сервис может изменить или отключить API.",
                    "muted",
                    wrap=True,
                )
            )
            outer.addWidget(self.code)
        outer.addWidget(
            label(
                "Пароль вводится только на сайте сервиса. Данные входа сохраняются в диспетчере учётных данных Windows.",
                "muted",
                wrap=True,
            )
        )
        self.info = label("", "accent", wrap=True)
        outer.addWidget(self.info)
        self.error = label("", "error", wrap=True)
        self.error.hide()
        outer.addWidget(self.error)
        actions = horizontal()
        actions.addStretch()
        actions.addWidget(button("Отмена", self.reject))
        self.submit = button(
            "Получить код" if provider == "yandex" else "Войти в браузере",
            self.start,
            "primary",
            "open",
        )
        actions.addWidget(self.submit)
        outer.addLayout(actions)
        self.finished.connect(self.stop)

    def stop(self, *args):
        self.cancel.set()
        self.timer.stop()
        self.pending = None
        self.code.clear()

    def tick(self):
        if self.pending:
            seconds = max(0, int(self.pending.expires - time.monotonic()))
            self.info.setText(f"{self.pending.url}  ·  осталось {seconds // 60}:{seconds % 60:02d}")
            self.submit.setEnabled(seconds > 0)

    def start(self):
        if self.pending:
            try:
                self.hub.browse(self.pending.url)
            except Exception:
                self.error.setText("Откройте показанный адрес в браузере вручную.")
                self.error.show()
            return
        self.submit.setEnabled(False)
        self.error.hide()
        event = self.cancel
        hub = self.hub
        if self.provider == "yandex":
            self.info.setText("Запрашиваю одноразовый код у Яндекса…")
            self.jobs.run(request_login, self.receive, self.failure)
        else:
            client_id = self.client_id.text().strip()
            private = self.scope.isChecked()
            self.info.setText("Подтвердите доступ в системном браузере в течение трёх минут.")
            self.jobs.run(
                lambda: login_spotify(hub.vault, client_id, private, hub.browse, event),
                self.success,
                self.failure,
            )

    def receive(self, login):
        if self.cancel.is_set():
            return
        self.pending = login
        self.code.setText(login.display)
        self.timer.start(1000)
        self.tick()
        self.submit.setText("Открыть Яндекс")
        self.submit.setEnabled(True)
        self.adjustSize()
        vault, event = self.hub.vault, self.cancel
        self.jobs.run(lambda: complete_login(login, vault, event), self.success, self.failure)

    def success(self, client):
        if self.cancel.is_set():
            # The credential may have been committed between a final cancellation check
            # and completion of the worker. Remove that orphaned login.
            client.disconnect()
            if not self.hub.account(client.id):
                with contextlib.suppress(ByteError):
                    self.hub.vault.delete(client.id)
            return
        try:
            self.hub.attach(client)
            self.accept()
        except ByteError as exc:
            self.failure(exc)

    def failure(self, exc):
        if self.cancel.is_set():
            return
        self.timer.stop()
        self.pending = None
        self.info.clear()
        self.code.clear()
        self.error.setText(str(exc))
        self.error.show()
        self.submit.setText("Повторить вход")
        self.submit.setEnabled(True)
        self.adjustSize()


class MusicPage(Page):
    def __init__(self, owner):
        super().__init__(owner)
        self.hub = self.runner.services.music
        self.executor = Executor(self.store, self.runner.launcher, services=self.runner.services)
        self.matrix = {}
        self.session = None
        self.listing = {}
        self.locked = False
        self.closed = threading.Event()
        self.current = []
        top = horizontal()
        self.provider = dropdown(NAMES.items(), self.store.get("music.default", "yandex"))
        self.provider.setAccessibleName("Музыкальный сервис")
        self.provider.currentIndexChanged.connect(self.switched)
        top.addWidget(self.provider, 1)
        self.default = button("По умолчанию", self.set_default, "soft")
        top.addWidget(self.default)
        self.auth = button("Подключить", self.connect_account, "primary")
        self.leave = button("Выйти", self.disconnect, "danger")
        top.addWidget(self.auth)
        top.addWidget(self.leave)
        self.page.addLayout(top)
        self.note = label("", "muted", wrap=True)
        self.page.addWidget(self.note)
        self.notice = label("", "path", wrap=True)
        self.page.addWidget(self.notice)
        self.tabs = QTabWidget()
        self.page.addWidget(self.tabs, 1)
        self._player(self.tab("Плеер"))
        self._catalog(self.tab("Каталог"))
        self._diagnostics(self.tab("Диагностика"))
        self.sync()

    def tab(self, name):
        widget = QWidget()
        col = QVBoxLayout(widget)
        col.setContentsMargins(14, 14, 14, 14)
        col.setSpacing(10)
        self.tabs.addTab(widget, name)
        return col

    @property
    def name(self):
        return self.provider.currentData()

    def _player(self, page):
        page.addWidget(label("Активное устройство", "heading"))
        page.addWidget(
            label(
                "Начните воспроизведение в клиенте и обновите список. Байт управляет только выбранным активным устройством.",
                "muted",
                wrap=True,
            )
        )
        row = horizontal()
        self.device = dropdown([("", "Нет данных")])
        self.device.setAccessibleName("Устройство воспроизведения")
        row.addWidget(self.device, 1)
        self.refresh = button("Обновить", self.devices, "", "refresh")
        row.addWidget(self.refresh)
        self.pick = button("Выбрать", self.select, "soft")
        row.addWidget(self.pick)
        page.addLayout(row)
        self.target = label("", "accent", wrap=True)
        page.addWidget(self.target)
        controls = horizontal(5)
        self.actions = {}
        for op, caption in (
            (Op.PREVIOUS, "Назад"),
            (Op.PAUSE, "Пауза"),
            (Op.RESUME, "Продолжить"),
            (Op.NEXT, "Дальше"),
            (Op.STATE, "Что играет?"),
        ):
            control = button(
                caption,
                lambda checked=False, value=op: self.command(value),
                "primary" if op == Op.RESUME else "",
            )
            self.actions[op] = control
            controls.addWidget(control)
        controls.addStretch()
        page.addLayout(controls)
        volume = horizontal()
        self.percent = QSpinBox()
        self.percent.setRange(0, 100)
        self.percent.setSuffix(" %")
        self.percent.setValue(30)
        self.percent.setAccessibleName("Громкость музыки")
        volume.addWidget(self.percent)
        self.actions[Op.VOLUME] = button(
            "Применить к музыке", lambda: self.command(Op.VOLUME), "soft"
        )
        volume.addWidget(self.actions[Op.VOLUME])
        volume.addStretch()
        page.addLayout(volume)
        page.addWidget(label("Системная громкость Windows при этом не меняется.", "small"))
        page.addStretch()

    def _catalog(self, page):
        row = horizontal()
        self.kind = dropdown(
            [
                ("playlist", "Плейлист"),
                ("artist", "Исполнитель"),
                ("album", "Альбом"),
                ("track", "Трек"),
            ]
        )
        self.kind.setMaximumWidth(159)
        row.addWidget(self.kind)
        self.query = QLineEdit()
        self.query.setMaxLength(200)
        self.query.setPlaceholderText("Название")
        self.query.setAccessibleName("Поиск по музыкальному каталогу")
        self.query.returnPressed.connect(self.search)
        row.addWidget(self.query, 1)
        self.go = button("Найти", self.search, "soft", "search")
        row.addWidget(self.go)
        page.addLayout(row)
        filters = horizontal()
        self.mine = button("Мои плейлисты", lambda: self.catalog("own"))
        filters.addWidget(self.mine)
        filters.addWidget(button("Привязки", lambda: self.catalog("saved")))
        filters.addStretch()
        self.unsave = button("Забыть", self.forget, "danger")
        filters.addWidget(self.unsave)
        page.addLayout(filters)
        self.items = inventory("Треки, артисты и плейлисты")
        self.items.itemDoubleClicked.connect(lambda *_: self.detail())
        self.items.currentRowChanged.connect(self.select_item)
        page.addWidget(self.items, 1)
        self.hint = label(
            "Ищите по названию или откройте свои плейлисты. Для запуска выберите результат и посмотрите доступные действия.",
            "muted",
            wrap=True,
        )
        page.addWidget(self.hint)
        self.details = button("Показать действия", self.detail, "soft", "music")
        page.addWidget(self.details, alignment=Qt.AlignmentFlag.AlignRight)
        page.addStretch()

    def _diagnostics(self, page):
        page.addWidget(label("Проверка на вашем устройстве", "heading"))
        page.addWidget(
            label(
                "Выполните действия на соседних вкладках. Здесь появятся результаты для каждого клиента. Байт не посылает команды автоматически.",
                "muted",
                wrap=True,
            )
        )
        self.table = QPlainTextEdit()
        self.table.setReadOnly(True)
        self.table.setAccessibleName("Матрица операций")
        self.table.setMinimumHeight(155)
        page.addWidget(self.table, 1)
        page.addWidget(
            button("Скопировать отчёт без названий и ID", self.copy, "soft", "copy"),
            alignment=Qt.AlignmentFlag.AlignRight,
        )

    def copy(self):
        QGuiApplication.clipboard().setText(self.table.toPlainText())
        self.notice.setText("Отчёт скопирован.")

    def trial(self, plan, result):
        service = plan.service
        if service.account and service.account == self.hub.account(service.provider):
            self.record(TITLES[plan.op], result, provider=service.provider, device=service.device)

    def record(self, operation, result, *, provider=None, device=None):
        name = provider or self.name
        selected = self.hub.selection(name)[0] if device is None else device
        kind = next(
            (d.kind for d, caps in self.current if name == self.name and d.id == selected), ""
        )
        # No account, device name, playlist, request, token or catalog details in the report.
        group = self.matrix.setdefault((name, selected), {"kind": kind})
        if kind:
            group["kind"] = kind
        group[operation] = result
        self.diagnostic_text()

    def diagnostic_text(self):
        rows = [
            f"Яндекс Музыка · yandex-music {VERSION}"
            if self.name == "yandex"
            else "Spotify · Web API + PKCE"
        ]
        number = 0
        operations = [
            TITLES[op]
            for op in (Op.STATE, Op.PAUSE, Op.RESUME, Op.NEXT, Op.PREVIOUS, Op.VOLUME, Op.PLAY)
        ]
        for (provider, device), trial in self.matrix.items():
            if provider != self.name:
                continue
            if device:
                kind = trial.get("kind") or "плеер"
                # Device type only, never the friendly device name.
                if kind.lower() not in {
                    "desktop",
                    "computer",
                    "phone",
                    "smartphone",
                    "tablet",
                    "speaker",
                    "tv",
                    "browser",
                    "mobile",
                    "web",
                }:
                    kind = "плеер"
                number += 1
                rows.append(f"\nКлиент {number} · {kind}")
            else:
                rows.append("\nПодключение")
            for operation, result in trial.items():
                if operation != "kind" and (not device or operation not in operations):
                    rows.append(f"{operation}  —  {result}")
            if device:
                for operation in operations:
                    empty = "проверка не проводилась"
                    if operation == TITLES[Op.PLAY] and provider == "yandex":
                        empty = "доступна только ссылка"
                    rows.append(f"{operation}  —  {trial.get(operation, empty)}")
        if len(rows) == 1:
            rows.append("\nДействия ещё не проверены.")
        rows.append("\nПодтверждение старта плейлиста проверяется отдельно.")
        self.table.setPlainText("\n".join(rows))

    def busy(self, flag):
        self.locked = flag
        self.tabs.setEnabled(not flag)
        self.provider.setEnabled(not flag)
        self.auth.setEnabled(not flag)
        self.leave.setEnabled(not flag)
        self.default.setEnabled(not flag and self.name != self.store.get("music.default", "yandex"))

    def run(self, caption, operation, done):
        if self.locked:
            return
        active = self.closed
        device = self.hub.selection(self.name)[0] if caption in TITLES.values() else None
        self.busy(True)
        self.notice.setText("Проверяю · " + caption)

        def ready(value):
            if active.is_set():
                return
            self.busy(False)
            if isinstance(value, ByteError):
                self.record(caption, value.code, device=device)
                self.notice.setText(str(value))
                if value.code in {"device_changed", "device", "auth", "permission"}:
                    self.controls()
                return
            self.record(caption, "подтверждено", device=device)
            try:
                done(value)
            except ByteError as exc:
                self.notice.setText(str(exc))

        self.jobs.run(operation, ready, ready)

    def switched(self):
        self.query.clear()
        self.current = []
        self.device.clear()
        self.sync()

    def sync(self):
        logged = bool(self.hub.account(self.name))
        self.default.setEnabled(
            not self.locked and self.name != self.store.get("music.default", "yandex")
        )
        self.auth.setVisible(not logged)
        self.leave.setVisible(logged)
        self.note.setText(
            (
                f"Неофициальный API · yandex-music {VERSION} и Ynison. Доступность зависит от клиента. Дистанционный запуск плейлиста отключён."
                if self.name == "yandex"
                else "Официальный Web API. Нужны приложение Spotify и права аккаунта. Для управления требуется Premium. Поддержку плейлистов проверьте в каталоге."
            )
            + " Байт не скачивает аудио."
        )
        self.notice.setText(
            "Аккаунт подключён. Обновите устройства."
            if logged
            else "Для плеера и каталога подключите аккаунт. Остальные команды доступны без входа."
        )
        for w in (self.refresh, self.mine, self.go, self.query):
            w.setEnabled(logged)
        self.fill_items([])
        self.controls()
        self.diagnostic_text()

    def controls(self):
        key, name = self.hub.selection(self.name)
        selected = next(
            (caps for device, caps in self.current if device.id == key and device.active),
            frozenset(),
        )
        self.target.setText("Выбрано · " + name if key else "Устройство не выбрано")
        self.device.setEnabled(bool(self.current))
        self.pick.setEnabled(bool(self.current))
        for op, widget in self.actions.items():
            widget.setEnabled(op in selected)
        self.percent.setEnabled(Op.VOLUME in selected)

    def set_default(self):
        self.store.put("music.default", self.name)
        self.owner.changed.emit()
        self.default.setEnabled(False)
        self.notice.setText(
            f"Для обычных команд выбрана {NAMES[self.name]}. Автоматического переключения между сервисами нет."
        )

    def connect_account(self):
        dlg = self.session = ConnectDialog(self, self.owner, self.name)
        connected = dlg.exec()
        self.session = None
        if connected:
            self.record("Вход", "подтверждено")
            self.owner.player_changed.emit()
            self.sync()
            self.devices()

    def disconnect(self):
        if not ask(
            self,
            "Выйти из " + NAMES[self.name] + "?",
            "Байт удалит локальные данные входа и привязки плейлистов.",
            "Выйти",
        ):
            return
        name = self.name

        def done(_):
            self.matrix = {k: v for k, v in self.matrix.items() if k[0] != name}
            self.current = []
            self.device.clear()
            self.query.clear()
            self.owner.changed.emit()
            self.sync()

        self.run("Выход", lambda: self.hub.sign_out(name), done)

    def devices(self):
        name = self.name

        def done(available):
            self.current = available
            self.device.clear()
            for device, _caps in available:
                caption = device.name + (" · активен" if device.active else " · неактивен")
                self.device.addItem(caption, device.id)
                if device.active:
                    self.device.setCurrentIndex(self.device.count() - 1)
            self.controls()
            self.notice.setText(
                "Проверьте устройство и нажмите «Выбрать»."
                if available
                else "Плееры не найдены. Запустите музыкальный клиент."
            )

        self.run("Устройства", lambda: self.hub.devices(name), done)

    def select(self):
        key = self.device.currentData()
        name = self.name

        def done(caps):
            self.controls()
            self.owner.player_changed.emit()
            self.notice.setText("Выбран активный плеер. Доступны команды с подсвеченными кнопками.")
            self.record("Выбор устройства", "подтверждено")
            if len(caps) == 1 and self.name == "spotify":
                self.notice.setText(
                    "Доступно только чтение состояния. Для управления требуется Spotify Premium."
                )

        self.run("Выбор устройства", lambda: self.hub.select(name, key), done)

    def command(self, op):
        try:
            snapshot = self.hub.snapshot(
                self.name, percent=self.percent.value() if op == Op.VOLUME else 0
            )
        except ByteError as exc:
            self.notice.setText(str(exc))
            return

        def done(result):
            self.notice.setText(result.message)
            if result.message.startswith("Уже"):
                self.record(TITLES[op], "уже выполнено")

        active = self.closed
        self.run(
            TITLES[op],
            lambda: self.executor.execute(
                ActionPlan(op, service=snapshot), cancelled=active.is_set
            ),
            done,
        )

    def search(self):
        if self.query.text().strip():
            self.catalog("search")
        else:
            self.notice.setText("Введите название для поиска.")

    def catalog(self, view):
        self.view = view
        name = self.name
        if view == "saved":
            self.fill_items(self.hub.saved(name))
            return
        key = self.kind.currentData() if view == "search" else "playlist"
        query = self.query.text().strip() if view == "search" else ""

        def done(items):
            self.fill_items([(i.id, i) for i in items])
            self.notice.setText("Результатов · " + str(len(items)))

        self.run(
            "Поиск" if view == "search" else "Мои плейлисты",
            lambda: self.hub.catalog(name, query, key),
            done,
        )

    def fill_items(self, items):
        self.listing = dict(items)
        fill(self.items, [(k, "music", i.name, i.subtitle) for k, i in items])
        self.details.setVisible(bool(items))
        self.unsave.setVisible(bool(items and getattr(self, "view", "") == "saved"))
        self.select_item()

    def select_item(self):
        item = self.listing.get(selection(self.items))
        self.hint.setText(item.url if item else "Ищите по названию или откройте свои плейлисты.")

    def detail(self):
        if item := self.listing.get(selection(self.items)):
            self.owner.accept()
            self.owner.music_item.emit(item)

    def forget(self):
        key = selection(self.items)
        if key and ask(
            self, "Забыть плейлист?", "Привязку для сценариев нужно будет выбрать заново.", "Забыть"
        ):
            self.hub.forget(key)
            self.owner.changed.emit()
            self.catalog("saved")

    def shutdown(self):
        self.closed.set()
        if self.session:
            self.session.reject()
