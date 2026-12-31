"""Local settings. Removing a binding never deletes an application or user document."""

from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QStandardPaths, Qt, Signal
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLineEdit,
    QScrollArea,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from byte import __version__
from byte.core.types import ActionPlan, ByteError, Op, Project, root_ref
from byte.core.workflow import Runner
from byte.search.indexer import IndexService
from byte.search.text import norm
from byte.storage.database import Store
from byte.ui.forms import AliasForm, ProjectForm, RootForm, choose_dir
from byte.ui.inventory import EmptyList, fill, inventory, selection
from byte.ui.jobs import Jobs
from byte.ui.widgets import Dropdown, ask, brand, button, group, horizontal, label, tool
from byte.windows.catalog import inspect_app, verify_app
from byte.windows.filesystem import path_for, user_error
from byte.windows.hotkey import Hotkey, parse
from byte.windows.launcher import WindowsLauncher

PAGES = {
    "welcome": ("Быстрый старт", "cat"),
    "scenarios": ("Сценарии", "scenarios"),
    "roots": ("Папки", "folder"),
    "apps": ("Программы", "apps"),
    "projects": ("Проекты", "project"),
    "sites": ("Сайты", "site"),
    "timers": ("Таймеры", "timer"),
    "music": ("Музыка", "music"),
    "model": ("Модель и голос", "model"),
    "journal": ("Журнал", "history"),
    "settings": ("Настройки", "settings"),
}


class Settings(QDialog):
    changed = Signal()
    request = Signal(object)
    discover = Signal()
    watch_apps = Signal()
    shortcut = Signal()
    quit_requested = Signal()
    scenario = Signal(object)
    command = Signal(object)
    music_item = Signal(object)
    player_changed = Signal()
    prefill = Signal(str)
    reset_requested = Signal()

    def __init__(
        self,
        store: Store,
        index: IndexService,
        hotkey: Hotkey,
        *,
        runner: Runner | None = None,
        jobs: Jobs | None = None,
    ):
        from byte.ui.music import MusicPage
        from byte.ui.options import JournalPage, ModelPage, SitePage, TimersPage
        from byte.ui.scenarios import ScenarioPage

        super().__init__()
        self.store, self.index, self.hotkey = store, index, hotkey
        self.runner = runner or Runner(store, WindowsLauncher())
        self.jobs = jobs or Jobs(store.close)
        if jobs is None:
            self.destroyed.connect(self.jobs.close)
        self.setWindowTitle("Байт · Настройки")
        screen = self.screen().availableGeometry()
        self.setMinimumSize(min(780, screen.width() - 12), min(510, screen.height() - 48))
        self.resize(min(980, screen.width() - 12), min(732, screen.height() - 48))
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        side = QFrame()
        side.setObjectName("sidebar")
        narrow = self.width() < 810
        compact = self.width() < 765
        side.setFixedWidth(72 if compact else 190 if narrow else 206)
        nav = QVBoxLayout(side)
        inset = 6 if narrow else 14
        nav.setContentsMargins(inset, 9 if compact else 20, inset, 9 if compact else 16)
        nav.setSpacing(5)
        logo = brand(compact=compact)
        if compact:
            logo.insertStretch(0)
        logo.addStretch()
        nav.addLayout(logo)
        nav.addSpacing(3 if compact else 12)
        rail = QScrollArea()
        rail.setWidgetResizable(True)
        rail.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        rail.setStyleSheet("QScrollArea, QWidget#rail { background: transparent; border: 0; }")
        rail_body = QWidget()
        rail_body.setObjectName("rail")
        links = QVBoxLayout(rail_body)
        links.setContentsMargins(0, 0, 0, 0)
        links.setSpacing(3)
        rail.setWidget(rail_body)
        nav.addWidget(rail, 1)
        self.rail = rail
        self.nav = QButtonGroup(self)
        self.nav.setExclusive(True)
        self.stack = QStackedWidget()
        self.pages = {}
        for i, (key, (name, symbol)) in enumerate(PAGES.items()):
            item = button("" if compact else " " + name, None, "nav", symbol)
            if compact:
                item.setToolTip(name)
                item.setAccessibleName(name)
                item.setStyleSheet("text-align: center; padding: 6px;")
            item.setCheckable(True)
            self.nav.addButton(item, i)
            item.clicked.connect(lambda checked=False, page=key: self.select(page))
            links.addWidget(item)
            panel = QWidget()
            panel.setStyleSheet("QWidget#content { background: white; }")
            panel.setObjectName("content")
            wrapper = QScrollArea()
            wrapper.setWidgetResizable(True)
            wrapper.setWidget(panel)
            self.stack.addWidget(wrapper)
            page = QVBoxLayout(panel)
            margin = 14 if narrow else 18 if self.width() < 850 else 28
            page.setContentsMargins(margin, 26, margin, 20)
            page.setSpacing(13)
            page.addWidget(label(name, "title"))
            self.pages[key] = page
        links.addStretch()
        back = button("" if compact else "К командам", self.accept, "soft", "back")
        back.setAccessibleName("К командам")
        if compact:
            back.setToolTip("К командам")
        nav.addWidget(back)
        nav.addSpacing(6)
        bottom = horizontal()
        if not compact:
            bottom.addWidget(label(f"Байт   ·   {__version__}", "small"))
        bottom.addStretch()
        bottom.addWidget(tool("close", "Выйти из Байта", self.quit_requested.emit))
        if compact:
            bottom.addStretch()
        nav.addLayout(bottom)
        layout.addWidget(side)
        layout.addWidget(self.stack, 1)
        self._build_welcome()
        self._build_roots()
        self._build_apps()
        self._build_projects()
        self._build_settings()
        self.scenario_page = ScenarioPage(self.runner, self.jobs)
        self.scenario_page.changed.connect(self.changed.emit)
        self.scenario_page.launch.connect(self._launch)
        self.model_page = ModelPage(self)
        self.music_page = MusicPage(self)
        self.site_page = SitePage(self)
        self.timers_page = TimersPage(self)
        self.journal_page = JournalPage(self)
        self.extra_pages = {
            "scenarios": self.scenario_page,
            "model": self.model_page,
            "music": self.music_page,
            "sites": self.site_page,
            "timers": self.timers_page,
            "journal": self.journal_page,
        }
        for key, widget in self.extra_pages.items():
            self.pages[key].addWidget(widget, 1)
        self.select("roots")

    def closeEvent(self, event):
        # The close button and Esc must both return to the command window,
        # including installations where a tray isn't available.
        self.reject()
        event.accept()

    def show_page(self, page: str = "roots"):
        self.reload()
        self.select(page)
        self.showNormal()
        self.raise_()
        self.activateWindow()
        if page == "apps":
            self.app_filter.setFocus()

    def select(self, page: str):
        idx = list(PAGES).index(page)
        self.nav.button(idx).setChecked(True)
        self.rail.ensureWidgetVisible(self.nav.button(idx), 0, 3)
        self.stack.setCurrentIndex(idx)
        if page in self.extra_pages:
            current = self.extra_pages[page]
            if page in {"music", "model"}:
                current.sync()
            else:
                current.refresh()
        if page == "settings":
            self.sync_shortcut()
            self.pet_check.blockSignals(True)
            self.pet_check.setChecked(self.store.get("pet") == "1")
            self.pet_check.blockSignals(False)
        if page == "welcome":
            self.welcome_status.setText(
                f"Папок {len(self.store.roots())}    ·    Программ {len(self.store.apps())}    ·    "
                f"Сценариев {len(self.runner.library.entries())}"
            )

    def reload(self):
        self.refresh_roots()
        self.refresh_apps()
        self.refresh_projects()
        self.sync_shortcut()

    def _error(self, exc: Exception):
        from PySide6.QtWidgets import QMessageBox

        box = QMessageBox(self)
        box.setWindowTitle("Байт")
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setText(str(user_error(exc)))
        box.exec()

    def _finish(self, plan: ActionPlan):
        self.accept()
        self.request.emit(plan)

    def intent(self, value):
        self.accept()
        self.command.emit(value)

    def _launch(self, entry):
        self.accept()
        self.scenario.emit(entry)

    def _build_welcome(self):
        page = self.pages["welcome"]
        page.addWidget(
            label(
                "Байт ищет файлы и запускает программы на этом компьютере. Выберите, с чего начать. К любому шагу можно вернуться.",
                "muted",
                wrap=True,
            )
        )
        self.welcome_status = label("", "success")
        page.addWidget(self.welcome_status)
        for title, detail, links in (
            (
                "1   Папки и заметки",
                "Разрешите поиск и открытие в нужных папках. Для заметок выберите одну папку с правом создания.",
                [("roots", "Выбрать папки")],
            ),
            (
                "2   Программы и проекты",
                "Назначьте редактор и браузер. Свяжите проект с папкой и редактором кода.",
                [("apps", "Программы"), ("projects", "Проекты")],
            ),
            (
                "3   По желанию",
                "Правила и поиск работают без модели. Музыка требует отдельного входа. Микрофон по умолчанию выключен.",
                [("model", "Модель и голос"), ("music", "Музыка")],
            ),
            (
                "4   Готовые сценарии",
                "Привяжите проект для «Пора кодить» или папку для «Учёбы». «Перерыв» запустит таймер и без плеера.",
                [("scenarios", "К шаблонам")],
            ),
        ):
            panel, content = group(6)
            row = horizontal()
            row.addWidget(label(title, "heading"), 1)
            for dest, text in links:
                row.addWidget(
                    button(text, lambda _=False, k=dest: self.select(k), "soft", PAGES[dest][1])
                )
            content.addLayout(row)
            content.addWidget(label(detail, "muted", wrap=True))
            page.addWidget(panel)
        page.addStretch()
        actions = horizontal()
        actions.addWidget(button("Проверить «Открой редактор»", self.test_editor, "", "keyboard"))
        actions.addStretch()
        actions.addWidget(button("Перейти к командам", self.finish_setup, "primary", "next"))
        page.addLayout(actions)

    def finish_setup(self):
        self.store.put("setup.done", "1")
        self.accept()

    def test_editor(self):
        self.accept()
        self.prefill.emit("Открой редактор")

    def _build_roots(self):
        page = self.pages["roots"]
        page.addWidget(
            label(
                "Байт ищет по именам и датам только в выбранных папках. "
                "Для каждой можно назначить отдельные права.",
                "muted",
                wrap=True,
            )
        )
        controls = horizontal()
        controls.addWidget(button("Добавить папку", self.add_root, "primary", "add"))
        for title, place in (
            ("Документы", QStandardPaths.StandardLocation.DocumentsLocation),
            ("Загрузки", QStandardPaths.StandardLocation.DownloadLocation),
            ("Проекты", QStandardPaths.StandardLocation.HomeLocation),
        ):
            controls.addWidget(
                button(
                    title,
                    lambda checked=False, p=place: self.add_root(
                        start=QStandardPaths.writableLocation(p)
                    ),
                )
            )
        controls.addStretch()
        self.pause_button = tool("pause", "Приостановить индексирование", self.toggle_pause)
        controls.addWidget(self.pause_button)
        self.refresh_button = tool("refresh", "Обновить индекс", self.refresh_index)
        controls.addWidget(self.refresh_button)
        page.addLayout(controls)
        self.roots = inventory("Разрешённые папки")
        self.roots.currentRowChanged.connect(self._root_info)
        self.roots.itemDoubleClicked.connect(lambda _: self.edit_root())
        self.root_empty = EmptyList(
            "folder-add",
            "С какой папки начать?",
            "Выберите папку выше и проверьте права. Пока список пуст, Байт не индексирует файлы.",
        )
        page.addWidget(self.root_empty, 1)
        page.addWidget(self.roots, 1)
        panel, content = group(7)
        self.permissions = label("", "heading", wrap=True)
        self.root_info = label("", "muted", wrap=True)
        content.addWidget(self.permissions)
        content.addWidget(self.root_info)
        self.root_panel = panel
        page.addWidget(panel)
        actions = horizontal()
        self.edit_root_button = button("Права и исключения", self.edit_root, "", "edit")
        self.open_root_button = button("Открыть", self.open_root)
        self.revoke_button = button("Отозвать доступ", self.remove_root, "danger")
        actions.addWidget(self.edit_root_button)
        actions.addWidget(self.open_root_button)
        actions.addStretch()
        actions.addWidget(self.revoke_button)
        self.root_actions = QWidget()
        self.root_actions.setLayout(actions)
        page.addWidget(self.root_actions)

    def refresh_roots(self, preferred: str = ""):
        from byte.ui.theme import icon

        self.root_states = {s.root.id: s for s in self.store.states()}
        entries = [
            (
                r.id,
                "folder",
                r.name + ("    ·    Для заметок" if r.id == self.store.get("notes") else ""),
                str(r.path),
            )
            for r in (s.root for s in self.root_states.values())
        ]
        fill(self.roots, entries, preferred)
        self.root_empty.setVisible(not entries)
        self.root_panel.setVisible(bool(entries))
        self.root_actions.setVisible(bool(entries))
        self.pause_button.setVisible(bool(entries))
        self.refresh_button.setVisible(bool(entries))
        self.pause_button.setIcon(icon("play" if self.index.paused else "pause"))
        self.pause_button.setToolTip(
            "Продолжить индексирование" if self.index.paused else "Приостановить индексирование"
        )
        self._root_info()

    def _root_info(self):
        state = self.root_states.get(selection(self.roots))
        self.open_root_button.setEnabled(bool(state and state.root.rights.open))
        self.edit_root_button.setEnabled(bool(state))
        self.revoke_button.setEnabled(bool(state))
        if not state:
            return
        rights = state.root.rights
        titles = [
            s
            for on, s in (
                (rights.search, "Искать"),
                (rights.open, "Открывать"),
                (rights.create, "Создавать"),
                (self.store.development(state.root.id), "Разработка"),
            )
            if on
        ]
        self.permissions.setText("   ·   ".join(titles) or "Все права отключены")
        name = {
            "ready": "Индекс готов",
            "scanning": "Идёт сканирование",
            "pending": "Ожидает проверки",
            "offline": "Недоступно",
            "off": "Поиск отключён",
        }.get(state.state, "Устарело")
        if rights.search and self.index.paused:
            name = "Индексирование на паузе"
        date = (
            datetime.fromtimestamp(state.updated).strftime("%d.%m.%Y %H:%M")
            if state.updated
            else ""
        )
        summary = "   ·   ".join(filter(None, (name, f"Объектов {state.count}", date)))
        self.root_info.setText(summary + ("\n" + state.detail if state.detail else ""))

    def add_root(self, checked=False, *, start=""):
        path = choose_dir(self, start)
        if path:
            self._root_form(path)

    def edit_root(self):
        key = selection(self.roots)
        if key:
            root = self.store.root(key)
            self._root_form(root.path, root)

    def _root_form(self, path: Path, existing=None):
        form = RootForm(self, self.store, path, existing)
        if form.exec():
            self.index.refresh()
            self.refresh_roots(form.saved_id)
            self.refresh_projects()
            self.changed.emit()

    def open_root(self):
        key = selection(self.roots)
        if key:
            self._finish(ActionPlan(Op.OPEN, root_ref(self.store.root(key))))

    def remove_root(self):
        key = selection(self.roots)
        if key and ask(
            self,
            "Отозвать все права на папку?",
            "Байт очистит её индекс и привязки проектов. Сами файлы останутся на месте.",
            "Отозвать доступ",
        ):
            self.store.remove_root(key)
            self.index.refresh()
            self.reload()
            self.changed.emit()

    def refresh_index(self):
        if self.index.paused:
            self.toggle_pause()
        else:
            self.index.refresh()
        self.root_info.setText("Обновление запрошено…")

    def toggle_pause(self):
        self.index.pause(not self.index.paused)
        self.refresh_roots()
        self.changed.emit()

    def _build_apps(self):
        page = self.pages["apps"]
        page.addWidget(
            label(
                "Проверьте путь к программе перед первым запуском. "
                "Здесь можно назначить редактор, браузер и свои псевдонимы.",
                "muted",
                wrap=True,
            )
        )
        controls = horizontal()
        self.app_filter = QLineEdit()
        self.app_filter.setPlaceholderText("Название или псевдоним")
        self.app_filter.setClearButtonEnabled(True)
        self.app_filter.textChanged.connect(lambda _: self.refresh_apps())
        controls.addWidget(self.app_filter, 1)
        controls.addWidget(button("Указать EXE", self.add_app, "primary", "add"))
        self.scan_button = tool("refresh", "Проверить меню «Пуск» и реестр", self.discover.emit)
        controls.addWidget(self.scan_button)
        page.addLayout(controls)
        follow = horizontal()
        self.monitor_apps = QCheckBox("Подхватывать новые программы")
        self.monitor_apps.setToolTip("Следить за меню «Пуск» и реестром, пока Байт работает")
        self.monitor_apps.setChecked(self.store.get("apps.watch", "1") == "1")
        self.monitor_apps.toggled.connect(self._toggle_watch)
        follow.addWidget(self.monitor_apps)
        follow.addStretch()
        self.restore_hidden = button("Вернуть скрытые", self._restore_hidden)
        self.restore_hidden.hide()
        follow.addWidget(self.restore_hidden)
        page.addLayout(follow)
        self.apps = inventory("Каталог программ")
        self.apps.currentRowChanged.connect(self._app_info)
        self.apps.itemDoubleClicked.connect(lambda _: self.launch_app())
        self.app_empty = EmptyList(
            "apps", "Поиск программ", "Программа не найдена. Укажите установленный EXE вручную."
        )
        page.addWidget(self.app_empty, 1)
        page.addWidget(self.apps, 1)
        panel, details = group(8)
        self.app_panel = panel
        self.app_state = label("", "muted", wrap=True)
        details.addWidget(self.app_state)
        bindings = horizontal()
        self.aliases = Dropdown()
        self.aliases.setMinimumWidth(132)
        self.aliases.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        bindings.addWidget(self.aliases, 1)
        self.forget_button = tool("close", "Забыть выбранный псевдоним", self.forget)
        bindings.addWidget(self.forget_button)
        bindings.addWidget(button("Псевдоним", lambda: self.bind(""), "", "add"))
        bindings.addWidget(button("Редактор", lambda: self.bind("редактор")))
        bindings.addWidget(button("Браузер", lambda: self.bind("браузер")))
        details.addLayout(bindings)
        page.addWidget(panel)
        actions = horizontal()
        self.launch_button = button("Запустить", self.launch_app, "primary", "play")
        self.approve_button = button("Проверить EXE", self.approve_app)
        self.remove_app_button = button("Убрать из списка", self.remove_app, "danger")
        actions.addWidget(self.launch_button)
        actions.addWidget(self.approve_button)
        actions.addStretch()
        actions.addWidget(self.remove_app_button)
        self.app_actions = QWidget()
        self.app_actions.setLayout(actions)
        page.addWidget(self.app_actions)

    def refresh_apps(self, preferred: str = ""):
        self.monitor_apps.blockSignals(True)
        self.monitor_apps.setChecked(self.store.get("apps.watch", "1") == "1")
        self.monitor_apps.blockSignals(False)
        hidden = self.store.hidden_apps()
        self.restore_hidden.setVisible(bool(hidden))
        self.restore_hidden.setText(f"Вернуть скрытые · {hidden}")
        key = norm(self.app_filter.text())
        aliases = self.store.aliases()
        apps = sorted(self.store.apps(), key=lambda a: (not a.approved, norm(a.name)))
        entries = [
            (a.id, "apps", a.name, str(a.path))
            for a in apps
            if key in norm(a.name)
            or key in norm(a.path.name)
            or any(key in alias and a.id == app_id for alias, app_id in aliases.items())
        ]
        fill(self.apps, entries, preferred)
        self.app_empty.setVisible(not entries)
        self.app_panel.setVisible(bool(entries))
        self.app_actions.setVisible(bool(entries))
        self._app_info()

    def _toggle_watch(self, checked):
        self.store.put("apps.watch", str(int(checked)))
        self.watch_apps.emit()
        if checked:
            self.discover.emit()

    def _restore_hidden(self):
        self.store.restore_apps()
        self.refresh_apps()
        self.discover.emit()

    def _app_info(self):
        key = selection(self.apps)
        for btn in (self.approve_button, self.launch_button, self.remove_app_button):
            btn.setEnabled(bool(key))
        if key:
            app = self.store.app(key)
            self.app_state.setText(
                app.source
                + "   ·   "
                + ("Путь подтверждён" if app.approved else "Ожидает подтверждения")
            )
            aliases = [a for a, app_id in self.store.aliases().items() if app_id == app.id]
            self.aliases.clear()
            self.aliases.addItems(aliases or ["Нет псевдонимов"])
            self.forget_button.setEnabled(bool(aliases))
            self.aliases.setEnabled(bool(aliases))

    def approve_app(self, checked=False, *, path: Path | None = None) -> bool:
        try:
            if path:
                candidate = inspect_app(path, approve=True)
            else:
                app = self.store.app(selection(self.apps))
                candidate = inspect_app(app.path, app.name, approve=True, source=app.source)
            if not ask(
                self,
                f"Доверять программе «{candidate.name}»?",
                f"{candidate.path}\n\nПодтверждайте только известный EXE. "
                "Байт не проверяет издателя.",
                "Подтвердить",
            ):
                return False
            verify_app(candidate)
            saved = self.store.save_app(candidate)
            self.app_filter.clear()
            self.refresh_apps(saved.id)
            self.refresh_projects()
            self.changed.emit()
            return True
        except Exception as exc:
            self._error(exc)
            return False

    def add_app(self):
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Укажите программу",
            "",
            "Программы (*.exe)",
            options=QFileDialog.Option.DontResolveSymlinks,
        )
        if path:
            self.approve_app(path=Path(path))

    def launch_app(self):
        key = selection(self.apps)
        if key:
            self._finish(ActionPlan(Op.APP, app=self.store.app(key)))

    def remove_app(self):
        key = selection(self.apps)
        if key and ask(
            self,
            "Убрать программу и её псевдонимы?",
            "Программа останется на диске. Байт скроет её при следующих проверках. "
            "Вернуть её можно через «Указать EXE» или «Вернуть скрытые».",
            "Убрать",
        ):
            try:
                self.store.remove_app(key)
                self.refresh_apps()
                self.changed.emit()
            except ByteError as exc:
                self._error(exc)

    def bind(self, phrase: str):
        key = selection(self.apps)
        if not key or not (self.store.app(key).approved or self.approve_app()):
            return
        if AliasForm(self, self.store, key, phrase).exec():
            self.refresh_apps(key)
            self.changed.emit()

    def forget(self):
        phrase = self.aliases.currentText()
        if self.aliases.isEnabled() and phrase:
            self.store.forget(phrase)
            self.refresh_apps()
            self.changed.emit()

    def _build_projects(self):
        page = self.pages["projects"]
        page.addWidget(
            label(
                "Свяжите название проекта с папкой и редактором. Для VS Code выберите "
                "подтверждённый Code.exe.",
                "muted",
                wrap=True,
            )
        )
        controls = horizontal()
        controls.addWidget(button("Добавить проект", self.add_project, "primary", "add"))
        controls.addStretch()
        page.addLayout(controls)
        self.projects = inventory("Проекты")
        self.projects.currentRowChanged.connect(self._project_info)
        self.projects.itemDoubleClicked.connect(lambda _: self.open_project())
        self.project_empty = EmptyList(
            "project",
            "Добавьте первый проект",
            "Выберите папку и дайте ей короткое имя. Для проекта «Атлас» введите «Открой Атлас».",
        )
        page.addWidget(self.project_empty, 1)
        page.addWidget(self.projects, 1)
        self.project_info = label("", "muted", wrap=True)
        page.addWidget(self.project_info)
        actions = horizontal()
        self.open_project_button = button("Открыть", self.open_project, "primary", "play")
        self.edit_project_button = button("Изменить", self.edit_project, "", "edit")
        self.remove_project_button = button("Убрать из списка", self.remove_project, "danger")
        actions.addWidget(self.open_project_button)
        actions.addWidget(self.edit_project_button)
        actions.addStretch()
        actions.addWidget(self.remove_project_button)
        self.project_actions = QWidget()
        self.project_actions.setLayout(actions)
        page.addWidget(self.project_actions)

    def refresh_projects(self, preferred: str = ""):
        self.project_items = {p.id: p for p in self.store.projects()}
        entries = []
        for p in self.project_items.values():
            path = path_for(self.store.root(p.folder.root_id), p.folder.relative)
            name = p.name + ("    ·    Основной" if p.id == self.store.get("project") else "")
            entries.append((p.id, "project", name, str(path)))
        fill(self.projects, entries, preferred)
        self.project_empty.setVisible(not entries)
        self.project_actions.setVisible(bool(entries))
        self.project_info.setVisible(bool(entries))
        self._project_info()

    def _project_info(self):
        project = self.project_items.get(selection(self.projects))
        for btn in (self.open_project_button, self.edit_project_button, self.remove_project_button):
            btn.setEnabled(bool(project))
        if project:
            editor = self.store.app(project.app_id).name if project.app_id else "Проводник"
            self.project_info.setText(f"«Открой {project.name}»    →    {editor}")
        else:
            self.project_info.clear()

    def add_project(self):
        if not any(r.rights.open for r in self.store.roots()):
            self.select("roots")
            self.add_root()
        if any(r.rights.open for r in self.store.roots()):
            self.select("projects")
            self._project_form()

    def edit_project(self):
        project = self.project_items.get(selection(self.projects))
        if project:
            self._project_form(project)

    def _project_form(self, project: Project | None = None):
        form = ProjectForm(self, self.store, project)
        if form.exec():
            self.refresh_projects(form.saved_id)
            self.changed.emit()

    def open_project(self):
        project = self.project_items.get(selection(self.projects))
        if project:
            if project.app_id:
                self._finish(
                    ActionPlan(Op.PROJECT, project.folder, self.store.app(project.app_id), project)
                )
            else:
                self._finish(ActionPlan(Op.OPEN, project.folder))

    def remove_project(self):
        key = selection(self.projects)
        if key and ask(
            self, "Удалить привязку проекта?", "Файлы проекта останутся на месте.", "Убрать"
        ):
            self.store.remove_project(key)
            self.refresh_projects()
            self.changed.emit()

    def _build_settings(self):
        page = self.pages["settings"]
        panel, content = group()
        content.addWidget(label("Глобальная горячая клавиша", "heading"))
        row = horizontal()
        self.key_input = QLineEdit()
        self.key_input.setPlaceholderText("Например, Ctrl+Alt+B")
        row.addWidget(self.key_input, 1)
        row.addWidget(button("Применить", self.apply_key, "primary"))
        self.disable_key_button = button("Отключить", self.disable_key)
        row.addWidget(self.disable_key_button)
        content.addLayout(row)
        presets = horizontal()
        for sequence in ("Alt+Space", "Ctrl+Alt+Space"):
            presets.addWidget(
                button(
                    sequence,
                    lambda checked=False, value=sequence: self.key_input.setText(value),
                    "soft",
                )
            )
        presets.addStretch()
        content.addLayout(presets)
        self.key_hint = label("", "muted", wrap=True)
        content.addWidget(self.key_hint)
        self.key_error = label("", "error", wrap=True)
        content.addWidget(self.key_error)
        page.addWidget(panel)
        companion, content = group()
        self.pet_check = QCheckBox("Показывать Байта поверх окон")
        self.pet_check.toggled.connect(self.toggle_pet)
        content.addWidget(self.pet_check)
        content.addWidget(
            label(
                "Щёлкните по коту для ввода команды. Перетащите его в удобное место.",
                "muted",
                wrap=True,
            )
        )
        page.addWidget(companion)
        local, content = group()
        content.addWidget(label("Локальные данные", "heading"))
        content.addWidget(
            label(
                "Байт хранит имена, пути и даты на этом компьютере. Тексты команд "
                "и документов не сохраняются в журнале. Данные входа хранятся отдельно в Windows.",
                "muted",
                wrap=True,
            )
        )
        content.addWidget(label(str(self.store.path), "small", wrap=True))
        controls = horizontal()
        controls.addWidget(button("Очистить индекс", self.clear_index, "danger"))
        controls.addWidget(button("Возобновить поиск", self.refresh_index))
        controls.addStretch()
        content.addLayout(controls)
        self.data_hint = label("", "success", wrap=True)
        content.addWidget(self.data_hint)
        content.addWidget(button("Сбросить данные Байта…", self.confirm_reset, "danger"))
        page.addWidget(local)
        page.addStretch()
        page.addWidget(button("Выйти из Байта", self.quit_requested.emit))

    def toggle_pet(self, checked):
        self.store.put("pet", str(int(checked)))
        self.changed.emit()

    def confirm_reset(self):
        if self.runner.running:
            self.data_hint.setText("Сначала остановите выполнение сценария.")
            return
        if ask(
            self,
            "Сбросить данные Байта?",
            "Будут удалены подключения, индекс, привязки, сценарии, таймеры, журнал и настройки. "
            "Созданные документы, пользовательские папки и программы сохранятся.",
            "Сбросить",
        ):
            self.reset_requested.emit()

    def sync_shortcut(self):
        active = self.hotkey.active
        self.key_input.setText(active.text if active else self.store.get("hotkey", "Alt+Space"))
        self.key_hint.setText(
            f"Сейчас используется {active.text}." if active else "Горячая клавиша отключена."
        )
        self.disable_key_button.setEnabled(bool(active))

    def apply_key(self):
        try:
            wanted = parse(self.key_input.text()).text
            if any(e.hotkey == wanted for e in self.runner.library.entries()):
                raise ByteError("occupied", "Сочетание назначено сценарию. Выберите другое.")
            text = self.hotkey.change(self.key_input.text())
            self.store.put("hotkey", text)
            self.store.put("hotkey_off", "0")
            self.key_error.clear()
            self.sync_shortcut()
            self.shortcut.emit()
        except ByteError as exc:
            self.key_error.setText(str(exc))

    def disable_key(self):
        self.hotkey.disable()
        self.store.put("hotkey_off", "1")
        self.key_error.clear()
        self.sync_shortcut()
        self.shortcut.emit()

    def clear_index(self):
        if ask(
            self,
            "Очистить индекс и приостановить поиск?",
            "Настройки и файлы сохранятся. Индекс можно построить заново.",
            "Очистить",
        ):
            self.index.pause(True)
            self.store.clear_index()
            self.data_hint.setText("Индекс очищен. Индексирование приостановлено.")
            self.refresh_roots()
            self.changed.emit()
