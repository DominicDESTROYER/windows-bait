"""Native controls for typed parameters, steps and local symbolic references."""

from datetime import date
from pathlib import Path

from pydantic import TypeAdapter, ValidationError
from PySide6.QtCore import QDate, Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QDateEdit,
    QDialog,
    QFileDialog,
    QFormLayout,
    QLineEdit,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from byte.core.compiler import TITLES, parameter_values
from byte.core.spec import Parameter, Step
from byte.core.types import ByteError
from byte.music.provider import NAMES
from byte.storage.library import Library, local_ref, resolve_ref
from byte.ui.forms import Form, choose_dir
from byte.ui.widgets import Dropdown, button, horizontal, label, tool
from byte.windows import filesystem as fs

KINDS = {"text": "Текст", "number": "Число", "date": "Дата", "project": "Проект", "folder": "Папка"}
BIND_KINDS = {
    **KINDS,
    "app": "Программа",
    "file": "Документ",
    "site": "Сайт",
    "playlist": "Плейлист",
}


def dropdown(options, value=None):
    combo = Dropdown()
    combo.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
    combo.setMinimumWidth(140)
    for key, text in options:
        combo.addItem(text, key)
    if value is not None:
        combo.setCurrentIndex(max(0, combo.findData(value)))
    return combo


def bindings_for(store, kind, music=None, provider=None):
    if kind == "app":
        return [(a.id, f"{a.name} · {a.path}") for a in store.apps() if a.approved]
    if kind == "project":
        return [
            (p.id, f"{p.name} · {fs.path_for(store.root(p.folder.root_id), p.folder.relative)}")
            for p in store.projects()
        ]
    if kind == "folder":
        return [
            (r.id, f"{r.name} · {r.path}")
            for r in store.roots()
            if r.rights.open or r.rights.create
        ]
    if kind == "site":
        return [(s.id, f"{s.name} · {s.url}") for s in Library(store).sites()]
    if kind == "playlist" and music:
        return [
            (key, f"{item.name} · {NAMES[name]}")
            for name in NAMES
            if not provider or name == provider
            for key, item in music.saved(name)
        ]
    return []


class BindingPicker(QWidget):
    """Stores a local ID. Absolute paths from an imported file are never accepted."""

    def __init__(self, store, kind, current="", *, music=None, provider=None, optional=False):
        super().__init__()
        self.store, self.kind = store, kind
        row = horizontal(4)
        self.setLayout(row)
        choices = bindings_for(store, kind, music, provider)
        if current.startswith("@") and kind in {"file", "folder"}:
            try:
                ref = resolve_ref(store, current, kind == "folder")
                choices.insert(
                    0, (current, str(fs.path_for(store.root(ref.root_id), ref.relative)))
                )
            except ByteError:
                pass
        self.box = dropdown(
            [("", "По умолчанию" if optional else "Выбрать на этом ПК…"), *choices], current
        )
        self.box.setAccessibleName(BIND_KINDS[kind])
        self.box.currentTextChanged.connect(self.box.setToolTip)
        self.box.setToolTip(self.box.currentText())
        self.box.setMaxVisibleItems(8)
        row.addWidget(self.box, 1)
        if kind in {"file", "folder"}:
            row.addWidget(tool("folder", "Выбрать в разрешённой папке", self.pick))
        self.error = label("", "error", wrap=True)
        self.error.hide()

    def pick(self):
        path = choose_dir(self) if self.kind == "folder" else None
        if self.kind == "file":
            filename = QFileDialog.getOpenFileName(
                self,
                "Выберите документ",
                "",
                "Документы ("
                + " ".join("*" + ext for ext in sorted(fs.DOCUMENTS | fs.SOURCES))
                + ")",
            )[0]
            path = Path(filename) if filename else None
        if not path:
            return
        try:
            root = next((r for r in self.store.roots() if path.is_relative_to(r.path)), None)
            if not root or not root.rights.open and (self.kind == "file" or not root.rights.create):
                raise ByteError("denied", "Выберите объект в разрешённой папке Байта.")
            if self.kind == "folder":
                ref = fs.folder_ref(root, path)
            else:
                ref = fs.snapshot(root, path.relative_to(root.path).as_posix(), path.lstat())
                with fs.checked(root, ref):
                    pass
            self.box.addItem(str(path), local_ref(ref))
            self.box.setCurrentIndex(self.box.count() - 1)
        except (ByteError, OSError) as exc:
            from PySide6.QtWidgets import QMessageBox

            QMessageBox.warning(self, "Байт", str(fs.user_error(exc)))

    def value(self):
        return self.box.currentData() or ""


class ParameterForm(Form):
    def __init__(self, parent, store, current=None):
        super().__init__(parent, store, "Параметр сценария", "Применить")
        self.param = None
        raw = current or {}
        self.key = QLineEdit(raw.get("id", ""))
        self.key.setPlaceholderText("Например, subject или minutes")
        self.key.setMaxLength(48)
        self.field("ID · латинские буквы, цифры и знак _", self.key)
        self.name = QLineEdit(raw.get("label", ""))
        self.name.setMaxLength(100)
        self.field("Подпись в форме", self.name)
        self.kind = dropdown(KINDS.items(), raw.get("kind"))
        self.field("Тип", self.kind)
        self.initial = QLineEdit(str(raw.get("default", "")))
        self.field("Значение по умолчанию · необязательно", self.initial)
        self.kind.currentIndexChanged.connect(self.update_kind)
        self.update_kind()

    def update_kind(self):
        kind = self.kind.currentData()
        self.initial.setEnabled(kind not in {"project", "folder"})
        self.initial.setPlaceholderText(
            {"date": "ГГГГ-ММ-ДД", "number": "Целое число", "text": "Текст"}.get(
                kind, "Выбор на этом ПК перед запуском"
            )
        )

    def apply(self):
        kind = self.kind.currentData()
        raw = {"id": self.key.text(), "label": self.name.text(), "kind": kind}
        try:
            value = self.initial.text().strip()
            if value and self.initial.isEnabled():
                raw["default"] = int(value) if kind == "number" else value
            self.param = Parameter.model_validate(raw).model_dump(exclude_none=True)
        except (ValueError, ValidationError) as exc:
            raise ByteError(
                "parameter",
                "Проверьте подпись, начальное значение и ID. Начните ID со строчной латинской буквы.",
            ) from exc


class ValuesDialog(QDialog):
    def __init__(self, parent, store, entry, initial=None):
        super().__init__(parent)
        self.entry = entry
        self.values = {}
        self.controls = {}
        self.setWindowTitle("Байт · Параметры")
        self.setMinimumWidth(490)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(22, 20, 22, 18)
        outer.setSpacing(10)
        outer.addWidget(label(entry.scenario.name, "title", wrap=True))
        outer.addWidget(label("Проверьте параметры этого запуска.", "muted"))
        area = QScrollArea()
        area.setWidgetResizable(True)
        box = QWidget()
        form = QVBoxLayout(box)
        form.setContentsMargins(0, 4, 10, 6)
        for p in entry.scenario.parameters:
            value = (initial or {}).get(p.id, p.default)
            if p.kind in {"folder", "project"}:
                item = BindingPicker(store, p.kind, value or "")
            elif p.kind == "date":
                item = QDateEdit()
                item.setCalendarPopup(True)
                item.setDisplayFormat("dd.MM.yyyy")
                item.setDate(
                    QDate.fromString(str(value), "yyyy-MM-dd") if value else QDate.currentDate()
                )
            else:
                item = QLineEdit("" if value is None else str(value))
                item.setPlaceholderText(KINDS[p.kind])
                item.setMaxLength(100)
            form.addWidget(label(p.label, "overline"))
            item.setAccessibleName(p.label)
            self.controls[p.id] = item
            form.addWidget(item)
        form.addStretch()
        area.setWidget(box)
        available = self.screen().availableGeometry().height()
        area.setMinimumHeight(min(430, 86 * len(self.controls) + 10, max(90, available - 325)))
        self.setMaximumHeight(max(320, available - 54))
        outer.addWidget(area)
        self.error = label("", "error", wrap=True)
        outer.addWidget(self.error)
        footer = horizontal()
        footer.addStretch()
        footer.addWidget(button("Отмена", self.reject))
        footer.addWidget(button("Проверить план", self.collect, "primary"))
        outer.addLayout(footer)

    def collect(self):
        result = {}
        for p in self.entry.scenario.parameters:
            item = self.controls[p.id]
            try:
                if isinstance(item, BindingPicker):
                    value = item.value()
                elif isinstance(item, QDateEdit):
                    value = item.date().toString("yyyy-MM-dd")
                else:
                    value = int(item.text()) if p.kind == "number" else item.text().strip()
            except ValueError:
                self.error.setText(f"Введите целое число в поле «{p.label}».")
                return
            result[p.id] = value
        try:
            parameter_values(self.entry, result, date.today())
        except ByteError as exc:
            self.error.setText(str(exc))
            return
        self.values = result
        self.accept()


class StepForm(QDialog):
    def __init__(self, parent, store, step, bindings, parameters, previous, music):
        super().__init__(parent)
        self.store, self.original, self.bindings, self.params, self.previous, self.music = (
            store,
            step,
            dict(bindings),
            parameters,
            previous,
            music,
        )
        self.step = None
        self.setMinimumWidth(565)
        self.setWindowTitle("Байт · Действие")
        self.setMaximumHeight(max(420, self.screen().availableGeometry().height() - 88))
        outer = QVBoxLayout(self)
        outer.setContentsMargins(24, 18, 24, 20)
        outer.setSpacing(12)
        top = horizontal()
        top.addWidget(label("Шаг сценария", "title"))
        top.addStretch()
        top.addWidget(label("ID · " + step["id"], "key"))
        outer.addLayout(top)
        self.operation = dropdown(TITLES.items(), step.get("op"))
        self.operation.setAccessibleName("Действие")
        outer.addWidget(self.operation)
        self.area = QScrollArea()
        self.area.setWidgetResizable(True)
        box = QWidget()
        self.form = QFormLayout(box)
        self.form.setContentsMargins(0, 4, 8, 4)
        self.form.setVerticalSpacing(10)
        self.form.setHorizontalSpacing(12)
        self.form.setFormAlignment(Qt.AlignmentFlag.AlignTop)
        self.form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        self.area.setWidget(box)
        outer.addWidget(self.area)
        self.required = QCheckBox("Обязательный шаг · остановиться при ошибке")
        self.required.setChecked(step.get("on_error", "stop") == "stop")
        outer.addWidget(self.required)
        self.error = label("", "error", wrap=True)
        self.error.hide()
        outer.addWidget(self.error)
        footer = horizontal()
        footer.addStretch()
        footer.addWidget(button("Отмена", self.reject))
        footer.addWidget(button("Применить", self.apply, "primary"))
        outer.addLayout(footer)
        self.operation.currentIndexChanged.connect(self.redraw)
        self.redraw()

    def _row(self, caption, widget):
        widget.setAccessibleName(caption)
        self.form.addRow(label(caption, "overline"), widget)

    def _text(self, key, caption, placeholder="", default=""):
        box = QLineEdit(str(self.data.get(key, default)))
        box.setMaxLength(255 if key == "name" else 100)
        box.setPlaceholderText(placeholder)
        self._row(caption, box)
        self.fields[key] = box

    def _choice(self, key, caption, choices):
        box = dropdown(choices, self.data.get(key))
        self._row(caption, box)
        self.fields[key] = box
        return box

    def _check(self, key, caption):
        box = QCheckBox(caption)
        box.setChecked(bool(self.data.get(key, False)))
        self.form.addRow(box)
        self.fields[key] = box

    def _ref(self, key, kind, caption, *, optional=False):
        current = self.data.get(key, "")
        choices = []
        for symbol in self.local_symbols:
            if symbol.startswith(kind + ".") or kind == "folder" and symbol.startswith("project."):
                choices.append((symbol, "Привязка · " + symbol))
        if current and current not in {k for k, _ in choices}:
            choices.insert(0, (current, "Привязка · " + current))
        for p in self.params:
            if p["kind"] == kind or kind == "folder" and p["kind"] == "project":
                choices.append(("param." + p["id"], "Параметр · " + p["label"]))
        for s in self.previous:
            output = {
                "note.create": "file",
                "folder.create": "folder",
                "project.open": "folder",
            }.get(s["op"])
            if output == kind:
                choices.append(("result." + s["id"], f"Результат {s['id']} · {TITLES[s['op']]}"))
        source = dropdown([("local", "Выбрать объект"), *choices], current or "local")
        self._row(caption, source)
        picker = BindingPicker(
            self.store, kind, self.bindings.get(current, ""), music=self.music, optional=optional
        )
        self.form.addRow("", picker)

        def changed():
            picker.setVisible(source.currentData() == "local")

        source.currentIndexChanged.connect(changed)
        changed()
        self.refs[key] = (kind, source, picker, optional)

    def redraw(self):
        while self.form.rowCount():
            self.form.removeRow(0)
        self.error.hide()
        op = self.operation.currentData()
        self.data = self.original if self.original.get("op") == op else {}
        self.refs = {}
        self.fields = {}
        self.local_symbols = sorted(self.bindings)
        if op == "app.launch":
            self._ref("app", "app", "Программа")
        elif op == "project.open":
            self._ref("project", "project", "Проект")
            self._ref("app", "app", "VS Code", optional=True)
        elif op in {"folder.open", "folder.create", "note.create"}:
            self._ref("folder", "folder", "Папка")
            if op != "folder.open":
                self._text(
                    "name",
                    "Имя",
                    "Например, ЛР{number}.md",
                    "Конспект {today}.md" if op == "note.create" else "",
                )
                if op == "note.create":
                    self._choice(
                        "template",
                        "Содержимое",
                        [
                            ("note", "Заметка"),
                            ("empty", "Пустой документ"),
                            ("tasks", "Задачи"),
                            ("starter", "Исходник по шаблону"),
                            ("table", "Таблица"),
                        ],
                    )
                    sep = self._choice(
                        "separator", "Разделитель CSV", [(",", "Запятая"), (";", "Точка с запятой")]
                    )
                    self.form.setRowVisible(
                        sep, self.fields["name"].text().lower().endswith(".csv")
                    )
                    self.fields["name"].textChanged.connect(
                        lambda t: self.form.setRowVisible(sep, t.lower().endswith(".csv"))
                    )
                else:
                    self._choice(
                        "layout",
                        "Структура",
                        [("empty", "Одна папка"), ("study", "Учёба"), ("project", "Проект")],
                    )
                self._check("open_after", "Открыть после создания")
        elif op.startswith("document."):
            self._ref("file", "file", "Файл")
            if op == "document.open":
                self._ref("app", "app", "VS Code для текста", optional=True)
        elif op == "site.open":
            self._ref("site", "site", "Сайт")
        elif op == "timer.start":
            self._text("minutes", "Минуты", "Число от 1 до 180 или param.id", 25)
            self._text("label", "Название", "", "Таймер")
        elif op == "reminder.add":
            self._text("label", "Напомнить", "Текст уведомления")
            self._text(
                "at",
                "Когда",
                "ГГГГ-ММ-ДД ЧЧ:ММ или +60",
                "+" + str(self.data.get("after_minutes", 60)),
            )
            self._ref("app", "app", "По нажатию", optional=True)
        elif op.startswith("music."):
            self._choice("provider", "Сервис", NAMES.items())
            if op == "music.volume":
                self._text("percent", "Проценты", "От 0 до 100 или param.id", 30)
            elif op == "music.play_context":
                self._ref("playlist", "playlist", "Плейлист")
                self._check("open_link", "Открыть ссылку при недоступности запуска")
        if op in {"timer.start", "reminder.add", "note.create", "folder.create", "music.volume"}:
            keys = [
                "{" + p["id"] + "}" for p in self.params if p["kind"] not in {"folder", "project"}
            ]
            detail = (
                "В названии можно использовать {today}"
                + (" и " + ", ".join(keys) if keys else "")
                + ". Числовой параметр укажите как param.id."
            )
            self.form.addRow(label(detail, "small", wrap=True))
        self.area.setMinimumHeight(
            min(
                max(125, self.form.sizeHint().height() + 24),
                max(186, self.screen().availableGeometry().height() - 390),
            )
        )
        self.adjustSize()

    def apply(self):
        try:
            raw = {
                "id": self.original["id"],
                "op": self.operation.currentData(),
                "on_error": "stop" if self.required.isChecked() else "continue",
            }
            bindings = dict(self.bindings)
            for key, box in self.fields.items():
                if isinstance(box, QLineEdit):
                    value = box.text().strip()
                    if key == "at" and value.startswith("+"):
                        raw["after_minutes"] = int(value[1:])
                        continue
                    if key in {"minutes", "percent"} and not value.startswith("param."):
                        value = int(value)
                elif isinstance(box, QCheckBox):
                    value = box.isChecked()
                else:
                    value = box.currentData()
                raw[key] = value
            for key, (kind, source, picker, optional) in self.refs.items():
                ref = source.currentData()
                if ref == "local":
                    bound = picker.value()
                    if optional and not bound:
                        continue
                    ref = kind + "." + raw["id"]
                    if ref in bindings and bindings[ref] != bound:
                        ref = next(
                            f"{kind}.link{i}"
                            for i in range(1, 100)
                            if f"{kind}.link{i}" not in bindings
                        )
                    if bound:
                        bindings[ref] = bound
                raw[key] = ref
            self.step = TypeAdapter(Step).validate_python(raw).model_dump(exclude_none=True)
            self.bindings = bindings
            self.accept()
        except (ValidationError, ValueError, StopIteration):
            self.error.setText(
                "Проверьте имя и аргументы. Для таймера допустимо 1–180 минут, для громкости 0–100%."
            )
            self.error.show()
