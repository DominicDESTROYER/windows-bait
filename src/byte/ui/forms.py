"""Modal edits never launch a program or write to a user's files."""

from pathlib import Path

from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFileDialog,
    QLineEdit,
    QPlainTextEdit,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from byte.core.documents import FORMATS, templates
from byte.core.types import ActionPlan, ByteError, Creation, Op, Project, Rights, Root, Template
from byte.search.text import alias_key
from byte.storage.database import Store
from byte.ui.widgets import Dropdown, ask, button, dialog_fields, group, horizontal, label, tool
from byte.windows.filesystem import check_name, folder_ref, path_for, user_error


def choose_dir(parent: QWidget, start: str = "") -> Path | None:
    raw = QFileDialog.getExistingDirectory(
        parent,
        "Выберите папку",
        start,
        QFileDialog.Option.ShowDirsOnly | QFileDialog.Option.DontResolveSymlinks,
    )
    return Path(raw) if raw else None


def path_box(text: str) -> QPlainTextEdit:
    widget = QPlainTextEdit()
    widget.setReadOnly(True)
    widget.setPlainText(text)
    widget.document().setDocumentMargin(0)
    widget.setFixedHeight(62)
    widget.setAccessibleName("Полный путь")
    return widget


class Form(QDialog):
    def __init__(self, parent: QWidget, store: Store, title: str, action: str):
        super().__init__(parent)
        self.store = store
        self.setWindowTitle(f"Байт · {title}")
        self.setFixedWidth(508)
        self.outer = QVBoxLayout(self)
        self.outer.setContentsMargins(26, 22, 26, 22)
        self.outer.setSpacing(12)
        self.outer.addWidget(label(title, "title"))
        available = self.screen().availableGeometry().height()
        self.body = dialog_fields(self.outer, scroll=available < 710)
        self.setMaximumHeight(max(320, available - 54))
        self.error = label("", "error", wrap=True)
        self.error.hide()
        self.outer.addWidget(self.error)
        footer = horizontal()
        footer.addStretch()
        footer.addWidget(button("Отмена", self.reject))
        self.submit = button(action, self.save, "primary")
        self.submit.setObjectName("submit")
        footer.addWidget(self.submit)
        self.outer.addLayout(footer)

    def field(self, title: str, widget: QWidget) -> None:
        self.body.addWidget(label(title, "overline"))
        widget.setAccessibleName(title)
        if isinstance(widget, Dropdown):
            widget.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            widget.setToolTip(widget.currentText())
            widget.currentTextChanged.connect(widget.setToolTip)
        self.body.addWidget(widget)
        if isinstance(widget, QLineEdit) and widget is getattr(self, "name", None):
            widget.setFocus()

    def showEvent(self, event):
        super().showEvent(event)
        if self.body.parentWidget() is not self:
            # Qt limits the automatic dialog size to two thirds of the screen.
            # Use the remaining space before asking users to scroll.
            content = self.body.sizeHint().height()
            padding = self.height() - self.body.parentWidget().parentWidget().height()
            self.resize(
                self.width(), min(self.maximumHeight(), max(self.height(), content + padding))
            )

    def save(self):
        try:
            self.apply()
        except Exception as exc:
            self.error.setText(str(user_error(exc)))
            self.error.show()
        else:
            self.accept()

    def apply(self):
        raise NotImplementedError


class RootForm(Form):
    def __init__(self, parent: QWidget, store: Store, path: Path, existing: Root | None = None):
        super().__init__(
            parent,
            store,
            "Права на папку" if existing else "Добавление папки",
            "Сохранить" if existing else "Добавить",
        )
        self.path, self.existing = path, existing
        self.body.addWidget(path_box(str(path)))
        self.name = QLineEdit(existing.name if existing else path.name)
        self.name.setMaxLength(80)
        self.field("Имя в командах", self.name)
        panel, layout = group(5)
        self.search = QCheckBox("Искать по именам и датам")
        self.open = QCheckBox("Открывать в Windows")
        self.create = QCheckBox("Создавать папки и документы")
        self.dev = QCheckBox("Папка разработки · создавать C, C++, H и Python")
        self.dev.setChecked(bool(existing and store.development(existing.id)))
        self.create.toggled.connect(self.dev.setEnabled)
        self.default = QCheckBox("Сохранять сюда заметки по умолчанию")
        self.create.toggled.connect(self.default.setEnabled)
        rights = existing.rights if existing else Rights()
        self.search.setChecked(rights.search)
        self.open.setChecked(rights.open)
        self.create.setChecked(rights.create)
        self.default.setEnabled(rights.create)
        self.dev.setEnabled(rights.create)
        self.default.setChecked(bool(existing and existing.id == store.get("notes")))
        for check in (self.search, self.open, self.create, self.default, self.dev):
            layout.addWidget(check)
        self.body.addWidget(panel)
        self.patterns = QLineEdit(", ".join(existing.excludes) if existing else "")
        self.patterns.setPlaceholderText("Например, Архив, *.bak, сборка*")
        self.field("Дополнительные исключения из поиска", self.patterns)
        self.body.addWidget(
            label(
                "Содержимое файлов не читается. Скрытые и системные папки, "
                "ссылки, .git, node_modules и временные файлы пропускаются.",
                "muted",
                wrap=True,
            )
        )
        self.saved_id = ""

    def apply(self):
        rights = Rights(self.search.isChecked(), self.open.isChecked(), self.create.isChecked())
        exclusions = tuple(s.strip() for s in self.patterns.text().split(",") if s.strip())
        if self.existing:
            root = self.store.update_root(self.existing.id, rights, self.name.text(), exclusions)
        else:
            root = self.store.add_root(self.path, rights, self.name.text(), exclusions)
        if self.default.isChecked() and rights.create:
            self.store.put("notes", root.id)
        elif self.store.get("notes") == root.id:
            self.store.put("notes", "")
        self.store.set_development(root.id, self.dev.isChecked() and rights.create)
        self.saved_id = root.id


class AliasForm(Form):
    def __init__(self, parent: QWidget, store: Store, app_id: str, initial: str = ""):
        super().__init__(parent, store, "Новый псевдоним", "Сохранить")
        self.app_id = app_id
        app = store.app(app_id)
        self.body.addWidget(label(app.name, "heading"))
        self.body.addWidget(path_box(str(app.path)))
        self.name = QLineEdit(initial)
        self.name.setMaxLength(80)
        self.name.setPlaceholderText("Например, студия")
        self.field("Слово или фраза после «Запусти»", self.name)
        self.body.addWidget(label("Байт запомнит этот выбор на данном компьютере.", "muted"))
        self.name.returnPressed.connect(self.save)

    def apply(self):
        value = self.name.text()
        old_id = self.store.aliases().get(alias_key(value))
        if (
            old_id
            and old_id != self.app_id
            and not ask(
                self,
                "Заменить привязку?",
                f"Сейчас выбрано «{self.store.app(old_id).name}».",
                "Заменить",
            )
        ):
            raise ByteError("cancel", "Привязка сохранена без изменений.")
        self.store.bind(value, self.app_id)


class ProjectForm(Form):
    def __init__(self, parent: QWidget, store: Store, existing: Project | None = None):
        super().__init__(
            parent, store, "Параметры проекта" if existing else "Новый проект", "Сохранить"
        )
        self.existing = existing
        self.path: Path | None = None
        self.name = QLineEdit(existing.name if existing else "")
        self.name.setPlaceholderText("Например, Neural Tycoon")
        self.name.setMaxLength(100)
        self.field("Название", self.name)
        row = horizontal()
        row.addWidget(label("Папка в разрешённом корне", "overline"))
        row.addStretch()
        row.addWidget(button("Выбрать", self.browse, "soft", "folder"))
        self.body.addLayout(row)
        self.path_value = path_box("")
        if existing:
            self.path = path_for(store.root(existing.folder.root_id), existing.folder.relative)
            self.path_value.setPlainText(str(self.path))
        self.body.addWidget(self.path_value)
        self.editor = Dropdown()
        self.editor.addItem("Проводник", "")
        for app in store.apps():
            if app.vscode and app.approved:
                self.editor.addItem(f"{app.name}  ·  {app.path}", app.id)
        self.editor.setCurrentIndex(
            max(0, self.editor.findData(existing.app_id or ""))
            if existing
            else (1 if self.editor.count() == 2 else 0)
        )
        self.field("Открывать с помощью", self.editor)
        if self.editor.count() == 1:
            self.body.addWidget(
                label(
                    "Для открытия кода сначала подтвердите Code.exe в «Программах».",
                    "muted",
                    wrap=True,
                )
            )
        self.default = QCheckBox("Использовать в команде «Открой проект»")
        self.default.setChecked(bool(existing and store.get("project") == existing.id))
        self.body.addWidget(self.default)
        self.saved_id = ""

    def browse(self):
        roots = [r for r in self.store.roots() if r.rights.open]
        selected = choose_dir(self, str(self.path or (roots[0].path if roots else "")))
        if selected:
            self.path = selected
            self.path_value.setPlainText(str(selected))
            if not self.name.text().strip():
                self.name.setText(selected.name)

    def apply(self):
        if not self.path:
            raise ByteError("path", "Выберите папку проекта.")
        root = next(
            (r for r in self.store.roots() if r.rights.open and self.path.is_relative_to(r.path)),
            None,
        )
        if not root:
            raise ByteError("root", "Добавьте эту папку в «Папки» с правом «Открывать».")
        project = self.store.save_project(
            self.name.text(),
            root.id,
            self.path,
            self.editor.currentData() or None,
            self.existing.id if self.existing else "",
        )
        if self.default.isChecked():
            self.store.put("project", project.id)
        elif self.store.get("project") == project.id:
            self.store.put("project", "")
        self.saved_id = project.id


class CreateForm(Form):
    """Provide an editable path and template. Save only creates an ActionPlan."""

    def __init__(
        self,
        parent: QWidget,
        store: Store,
        *,
        directory: bool = False,
        plan: ActionPlan | None = None,
    ):
        super().__init__(
            parent, store, "Новая папка" if directory else "Новый документ", "Предпросмотр"
        )
        self.directory = directory
        self.plan: ActionPlan | None = None
        creation = plan.creation if plan else None
        self.name = QLineEdit(creation.name if creation else "")
        self.name.setPlaceholderText("ЛР4" if directory else "Идеи")
        self.name.setMaxLength(255)
        self.field("Имя", self.name)
        self.where = Dropdown()
        self.roots = [r for r in store.roots() if r.rights.create]
        for root in self.roots:
            self.where.addItem(root.name, root.id)
        self.where.setCurrentIndex(
            max(
                0,
                self.where.findData(
                    plan.target.root_id if plan and plan.target else store.get("notes")
                ),
            )
        )
        self.field("Папка", self.where)
        path_row = horizontal()
        self.path_value = path_box("")
        path_row.addWidget(self.path_value, 1)
        path_row.addWidget(tool("folder", "Выбрать подпапку", self.browse))
        self.body.addLayout(path_row)
        self.open = QCheckBox("Открыть после создания")
        self.format = Dropdown()
        for suffix, description in FORMATS.items():
            self.format.addItem(f"{description} ({suffix})", suffix)
        self.format.setCurrentIndex(
            max(
                0,
                self.format.findData(Path(creation.name).suffix.casefold() if creation else ".md"),
            )
        )
        self.separator = Dropdown()
        self.separator.addItem("Разделитель CSV · запятая", ",")
        self.separator.addItem("Разделитель CSV · точка с запятой", ";")
        self.separator.setCurrentIndex(int(bool(creation and creation.separator == ";")))
        self.structure = Dropdown()
        for value, caption in (
            ("empty", "Пустая папка"),
            ("project", "Проект · src, tests, docs"),
            ("study", "Учёба · Лекции, Практика, Материалы"),
        ):
            self.structure.addItem(caption, value)
        self.structure.setCurrentIndex(
            max(0, self.structure.findData(creation.layout if creation else "empty"))
        )
        self.template = Dropdown()
        for option in templates(self.format.currentData()):
            self.template.addItem(option.value)
        self.template.setCurrentText(creation.template.value if creation else Template.NOTE.value)
        self.text = QPlainTextEdit()
        self.text.setPlaceholderText("Текст заметки")
        self.text.setFixedHeight(108)
        self.text.setPlainText(creation.text if creation else "")
        if not directory:
            self.body.addWidget(label("Формат и содержимое", "overline"))
            row = horizontal()
            row.addWidget(self.format, 1)
            row.addWidget(self.template, 1)
            self.body.addLayout(row)
            self.body.addWidget(self.separator)
            self.body.addWidget(self.text)
            self.template.currentTextChanged.connect(self._template)
            self._template(self.template.currentText())
            self.format.currentIndexChanged.connect(self._format)
            self._format(self.format.currentIndex(), initial=True)
        else:
            self.field("Структура", self.structure)
        self.body.addWidget(self.open)
        self.where.currentIndexChanged.connect(self._location)
        self._location(self.where.currentIndex())
        if plan and plan.target and self.roots:
            self.path = path_for(self.roots[self.where.currentIndex()], plan.target.relative)
            self.path_value.setPlainText(str(self.path))
        self.open.setChecked(bool(creation and creation.open_after and self.open.isEnabled()))
        self.name.returnPressed.connect(self.save)

    def _template(self, text: str):
        self.text.setVisible(text == Template.TEXT.value)
        self.adjustSize()

    def _format(self, index: int, initial: bool = False):
        name = self.name.text()
        suffix = self.format.itemData(index)
        if not initial and Path(name).suffix.casefold() in FORMATS:
            self.name.setText(Path(name).stem + suffix)
        old = self.template.currentText()
        self.template.clear()
        for option in templates(suffix):
            self.template.addItem(option.value)
        self.template.setCurrentText(old)
        self.separator.setVisible(suffix == ".csv")
        self.text.setPlaceholderText(
            "Разделяйте столбцы табуляцией, строки — переносом"
            if suffix in (".csv", ".xlsx")
            else "Вставьте корректный JSON"
            if suffix == ".json"
            else "Текст документа"
        )
        self._template(self.template.currentText())

    def _location(self, index: int):
        if index < 0:
            self.submit.setEnabled(False)
            self.error.setText("Сначала дайте папке право «Создавать».")
            self.error.show()
            return
        root = self.roots[index]
        self.path = root.path
        self.path_value.setPlainText(str(self.path))
        self.open.setEnabled(root.rights.open)
        if not root.rights.open:
            self.open.setChecked(False)

    def browse(self):
        if not self.roots:
            return
        selected = choose_dir(self, str(self.path))
        if selected:
            self.path = selected
            self.path_value.setPlainText(str(selected))

    def apply(self):
        root = self.roots[self.where.currentIndex()]
        parent = folder_ref(root, self.path)
        name = self.name.text()
        check_name(name)
        if not self.directory:
            suffix = self.format.currentData()
            if Path(name).suffix and Path(name).suffix.casefold() != suffix:
                raise ByteError("format", "Расширение не совпадает с выбранным форматом.")
            if not Path(name).suffix:
                name += suffix
        template = Template(self.template.currentText())
        text = self.text.toPlainText() if template == Template.TEXT else ""
        self.plan = ActionPlan(
            Op.FOLDER if self.directory else Op.NOTE,
            parent,
            creation=Creation(
                name,
                template,
                text,
                self.open.isChecked(),
                self.separator.currentData(),
                self.structure.currentData(),
            ),
        )
