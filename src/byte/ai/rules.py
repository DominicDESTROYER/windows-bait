"""Russian stage-1 rules produce choices only. No launch or filesystem writes."""

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from byte.core.context import Context
from byte.core.documents import FORMATS, templates
from byte.core.types import (
    ActionPlan,
    App,
    Creation,
    FileRef,
    Op,
    Project,
    Root,
    Template,
    root_ref,
)
from byte.search.query import name_forms, parse_query, search
from byte.search.text import alias_key, norm
from byte.storage.database import Store
from byte.windows.catalog import match_apps
from byte.windows.filesystem import SOURCES, path_for


@dataclass(frozen=True, slots=True)
class Choice:
    title: str
    detail: str
    source: str
    plan: ActionPlan
    remember: str = ""
    meta: str = ""


@dataclass(frozen=True, slots=True)
class Suggestions:
    items: tuple[Choice, ...] = ()
    message: str = ""
    action: str = ""  # local UI navigation, never an OS action
    choose: bool = False
    listing: bool = False

    @property
    def refs(self) -> tuple[FileRef, ...]:
        return tuple(item.plan.target for item in self.items if item.plan.target is not None)


_ORDINALS = (
    {"первый", "первую", "первое", "1", "первого"},
    {"второй", "вторую", "второе", "2", "второго"},
    {"третий", "третью", "третье", "3", "третьего"},
    {"четвертый", "четвертую", "четвертое", "4"},
    {"пятый", "пятую", "пятое", "5"},
)
_VSCODE = r"(?:коде|вс коде|вс код|vs ?code|visual studio code|вскод)"
_ANOTHER_ACTION = re.compile(
    r"(?:\s+и\s+|\s+затем\s+|[,;]\s*)(?:откро|запуст|созда|удал|замен|включ|постав|найд|отправ|выполн)\w*",
    re.I,
)


def unquote(text: str) -> str:
    text = text.strip()
    if (text[:1], text[-1:]) in {("«", "»"), ('"', '"'), ("“", "”"), ("„", "“")}:
        return text[1:-1]
    return text


def _match_name(roots: list[Root], name: str) -> list[Root]:
    return [r for r in roots if norm(unquote(name)) in name_forms(r.name)]


def _apps(apps: list[App], phrase: str, source: str) -> list[Choice]:
    return [
        Choice(
            a.name,
            str(a.path),
            source,
            ActionPlan(Op.APP, app=a),
            alias_key(phrase) if len(apps) > 1 and phrase else "",
            "" if a.approved else "Проверить",
        )
        for a in apps
    ]


def _pick_projects(projects: list[Project], name: str, preferred: str) -> list[Project]:
    if name:
        return [p for p in projects if norm(p.name) == norm(unquote(name))]
    selected = [p for p in projects if p.id == preferred]
    return selected or projects


class Planner:
    def __init__(self, store: Store):
        self.store = store

    def _code(self) -> App | None:
        apps = self.store.apps()
        default = self.store.aliases().get("редактор")
        available = [a for a in apps if a.approved and a.vscode]
        if len(available) == 1:
            return available[0]
        return next((a for a in available if a.id == default), None)

    def _file(self, ref: FileRef, source: str, op: Op = Op.OPEN) -> Choice:
        root = self.store.root(ref.root_id)
        path = path_for(root, ref.relative)
        app = None
        if not ref.is_dir and op == Op.OPEN and path.suffix.casefold() in SOURCES:
            app = self._code()
        return Choice(
            ref.name or root.name,
            str(path),
            source,
            ActionPlan(op, target=ref, app=app),
            meta=""
            if not ref.mtime_ns
            else datetime.fromtimestamp(ref.mtime_ns / 1e9).strftime("%d.%m.%Y %H:%M"),
        )

    def _project(self, project: Project, explicit_code: bool = False) -> Choice | None:
        root = self.store.root(project.folder.root_id)
        app = self.store.app(project.app_id) if project.app_id else None
        if explicit_code and not app:
            app = self._code()
            if not app:
                return None
        path = path_for(root, project.folder.relative)
        plan = (
            ActionPlan(Op.PROJECT, project.folder, app, project)
            if app
            else ActionPlan(Op.OPEN, project.folder)
        )
        return Choice(
            project.name, str(path), "Проект", plan, meta=app.name if app else "Проводник"
        )

    def _creation(self, text: str, context: Context) -> Suggestions:
        text, after = re.subn(
            r"\s+и\s+откро(?:й|ть)(?:\s+(?:его|е[её]|это|файл|папку))?$", "", text, flags=re.I
        )
        if _ANOTHER_ACTION.search(text):
            return Suggestions(message="Укажите одно действие за раз.")
        project = re.search(r"(?:^|\s)в\s+(?:этом\s+)?проекте\b", text, re.I)
        project_name = ""
        if project:
            before, rest = text[: project.start()].strip(), text[project.end() :].strip()
            if before:
                text, project_name = before, rest
            else:
                first = re.search(r"\b(?:заметку|папку|файл|список|документ)\b", rest, re.I)
                if first:
                    text, project_name = rest[first.start() :], rest[: first.start()].strip()
                else:
                    text = rest
        dest = re.search(r"\s+в\s+папке\s+(.+)$", text, re.I)
        if dest:
            text = text[: dest.start()]
        text = text.strip()
        directory = bool(re.match(r"^(?:папку|каталог)\b", text, re.I))
        template = Template.NOTE
        fmt = ".md"
        if norm(text) in {"список задач", "список задач в markdown", "список задач в md"}:
            name, template = "Задачи.md", Template.TASKS
        elif norm(text) in {"пустой текстовый файл", "пустой txt", "текстовый файл"}:
            name, template = "Без названия.txt", Template.EMPTY
        else:
            if re.match(r"^(?:пустой )?(?:текстовый файл|txt)\b", text, re.I):
                fmt = ".txt"
                template = Template.EMPTY
            name = re.sub(
                r"^(?:папку|каталог|заметку|документ|(?:пустой )?текстовый файл|файл|txt)\b",
                "",
                text,
                flags=re.I,
            ).strip()
            name = unquote(name)
            if not name:
                return Suggestions(
                    message="Укажите имя и папку.", action="folder" if directory else "note"
                )
            if not directory and not Path(name).suffix and not name.endswith("."):
                name += fmt
        suffix = Path(name).suffix.casefold()
        if not directory:
            if suffix not in FORMATS:
                return Suggestions(
                    message="Этот формат не поддерживается. Уточните формат.", action="note"
                )
            if template not in templates(suffix):
                template = Template.STARTER if suffix in SOURCES else templates(suffix)[0]
        writable = [r for r in self.store.roots() if r.rights.create]
        if project:
            projects = _pick_projects(
                self.store.projects(), project_name, context.project_id or self.store.get("project")
            )
            if not projects:
                return Suggestions(
                    message="Укажите папку проекта в разделе «Проекты».", action="projects"
                )
            folders = [p.folder for p in projects if p.folder.root_id in {r.id for r in writable}]
        else:
            if dest:
                writable = _match_name(writable, dest.group(1))
            else:
                selected = [r for r in writable if r.id == self.store.get("notes")]
                writable = selected or writable
            folders = [root_ref(r) for r in writable]
        if not folders:
            return Suggestions(message="Выберите папку с разрешением «Создавать».", action="roots")
        options = []
        for parent in folders[:5]:
            root = self.store.root(parent.root_id)
            plan = ActionPlan(
                Op.FOLDER if directory else Op.NOTE,
                parent,
                creation=Creation(name, template, open_after=bool(after)),
            )
            options.append(
                Choice(
                    name,
                    str(path_for(root, parent.relative) / name),
                    "Правило",
                    plan,
                    meta="Создать и открыть" if after else "Предпросмотр",
                )
            )
        return Suggestions(
            tuple(options),
            "Выберите папку" if len(options) > 1 else "Перед созданием",
            choose=len(options) > 1,
        )

    def _files(
        self, text: str, *, find: bool, reveal: bool, cancelled: Callable[[], bool]
    ) -> Suggestions:
        roots = self.store.roots()
        if not any(r.rights.search for r in roots):
            return Suggestions(
                message="Добавьте папку и включите право «Искать».", action="roots", listing=True
            )
        query = parse_query(text, roots, history=self.store.get("history") == "1")
        hits = search(self.store, query, cancelled=cancelled)
        states = [
            s
            for s in self.store.states()
            if s.root.rights.search and (not query.root_ids or s.root.id in query.root_ids)
        ]
        scanning = any(s.state in {"pending", "scanning"} for s in states)
        if not hits:
            if states and all(s.state == "offline" for s in states):
                return Suggestions(
                    message="Папки недоступны. Проверьте подключение диска.",
                    action="roots",
                    listing=True,
                )
            if self.store.get("paused") == "1":
                return Suggestions(
                    message="Ничего не найдено. Индексирование на паузе.",
                    action="roots",
                    listing=True,
                )
            if scanning:
                return Suggestions(
                    message="Индекс обновляется. Байт повторит поиск, когда папка будет готова.",
                    action="refresh",
                    listing=True,
                )
            return Suggestions(
                message="Совпадений нет. Измените запрос или проверьте папки.",
                action="roots",
                listing=True,
            )
        choices = tuple(
            self._file(
                hit.ref, "Похоже" if hit.fuzzy else "Индекс", Op.REVEAL if reveal else Op.OPEN
            )
            for hit in hits
        )
        # A partial hit alongside the one exact match is not a second exact match.
        unique_exact = hits[0].exact and not any(hit.exact for hit in hits[1:])
        strict_latest = bool(
            query.latest
            and query.extension
            and (query.groups or query.root_ids or query.since)
            and not hits[0].fuzzy
            and not re.search(r"\bпоследние\b", text, re.I)
            and (len(hits) == 1 or hits[0].ref.mtime_ns > hits[1].ref.mtime_ns)
        )
        incomplete = scanning or any(s.state == "stale" for s in states)
        choose = find or incomplete or not (strict_latest if query.latest else unique_exact)
        label = "По дате изменения" if query.latest else "Поиск по именам"
        if query.history:
            label = "По истории открытий"
            choose = (
                find
                or incomplete
                or hits[0].fuzzy
                or (len(hits) > 1 and hits[0].opened == hits[1].opened)
            )
        if hits[0].fuzzy:
            label = "Похожие имена"
        return Suggestions(choices, label, choose=choose, listing=True)

    def suggest(
        self,
        raw: str,
        context: Context | None = None,
        *,
        cancelled: Callable[[], bool] = lambda: False,
    ) -> Suggestions:
        context = context or Context()
        text = re.sub(r"^\s*байт\s*[,!]\s*|^\s*байт\s+", "", raw, flags=re.I).strip()
        if not text:
            return Suggestions()
        if len(text) > 512:
            return Suggestions(message="Сократите запрос до 512 символов.")
        if norm(text) == "очистить контекст":
            return Suggestions(action="clear_context")
        if re.search(r"\b(?:не|нельзя|никогда|запрещаю|отмени|нет)\b", text, re.I):
            return Suggestions(message="Действие отменено. Ничего не запущено.")
        if re.search(
            r"^(?:удал\w*|замени\w*|перезапиш\w*|установ\w*|выполни\w*|отправ\w*)\b", text, re.I
        ):
            return Suggestions(message="Байт не удаляет и не заменяет файлы, не выполняет код.")
        if re.match(r"^(?:создай|создать|сделай|подготовь)\b", text, re.I):
            return self._creation(
                text.split(maxsplit=1)[1] if len(text.split()) > 1 else "", context
            )
        if _ANOTHER_ACTION.search(text):
            return Suggestions(message="Укажите одно действие за раз.")
        match = re.match(
            r"^(найди|найти|поищи|открой|открыть|покажи|запусти|запустить)\b\s*", text, re.I
        )
        verb = norm(match.group(1)) if match else ""
        phrase = text[match.end() :].strip() if match else text
        key = norm(unquote(phrase))
        reveal = bool(re.search(r"\bв (?:папке|проводнике)$", key) and verb == "покажи")
        if reveal:
            key = re.sub(r"\bв (?:папке|проводнике)$", "", key).strip()
            phrase = key
        if verb in {"открой", "открыть", "покажи"} and (reveal or key):
            slot = next((i for i, forms in enumerate(_ORDINALS) if key in forms), None)
            if slot is not None or key in {"его", "ее", "это", "этот файл", ""}:
                ref = (
                    context.shown[slot]
                    if slot is not None and slot < len(context.shown)
                    else context.selected
                    if slot is None
                    else None
                )
                if not ref:
                    return Suggestions(message="Сначала выберите файл из результатов поиска.")
                return Suggestions(
                    (self._file(ref, "Из результатов", Op.REVEAL if reveal else Op.OPEN),)
                )
        if not key:
            if verb in {"запусти", "запустить"}:
                return Suggestions(message="Введите имя или псевдоним программы.", action="apps")
            return Suggestions(message="Введите имя, формат или часть названия.")
        if verb in {"найди", "найти", "поищи", "покажи"} or reveal:
            return self._files(phrase, find=True, reveal=reveal, cancelled=cancelled)

        explicit_code = bool(re.search(rf"\s+в\s+{_VSCODE}$", key))
        explicit_project = bool(re.match(r"^(?:(?:этот|мой) )?проект\b", key))
        folder = bool(re.match(r"^(?:папку|папка|каталог)\b", key))
        app_only = verb in {"запусти", "запустить"} or key.startswith(("программу ", "приложение "))
        if app_only:
            key = re.sub(r"^(?:программу|приложение)\s+", "", key)
        if folder:
            folder_key = re.sub(r"^(?:папку|папка|каталог)\s*", "", key)
            folder_key = re.sub(r"^с ", "", folder_key)
            if folder_key == "кодом":
                folder_key = "код"
            roots = _match_name(self.store.roots(), folder_key)
            if roots:
                return Suggestions(
                    tuple(self._file(root_ref(r), "Папка") for r in roots[:5]),
                    choose=len(roots) > 1,
                )
            if not folder_key.startswith("проекта"):
                return self._files(
                    "папку " + folder_key, find=False, reveal=False, cancelled=cancelled
                )

        project_key = re.sub(r"^(?:(?:этот|мой) )?проект\b\s*|^папку проекта\b\s*", "", key)
        project_key = re.sub(rf"(?:^|\s+)в\s+{_VSCODE}$", "", project_key)
        projects = (
            []
            if app_only
            else _pick_projects(
                self.store.projects(), project_key, context.project_id or self.store.get("project")
            )
        )
        options: list[Choice] = []
        for project in projects:
            choice = (
                self._file(project.folder, "Папка проекта")
                if folder
                else self._project(project, explicit_code)
            )
            if choice:
                options.append(choice)
        if explicit_project or explicit_code or folder:
            if not options:
                if projects and explicit_code:
                    return Suggestions(
                        message="Укажите и подтвердите VS Code в «Программах».", action="apps"
                    )
                return Suggestions(message="Выберите папку и редактор проекта.", action="projects")
            return Suggestions(tuple(options[:5]), "Проекты", choose=len(options) > 1)

        apps, source = match_apps(self.store, key, partial=app_only or not verb)
        options += _apps(apps, key, source)
        if options:
            must_choose = len(options) > 1 or source == "По имени" or not verb
            return Suggestions(
                tuple(options[:5]),
                "Выберите вариант" if must_choose else "Совпадение",
                choose=must_choose,
            )
        if app_only or key in {
            "редактор",
            "студию",
            "студия",
            "телегу",
            "телеграм",
            "браузер",
            "вс код",
            "вскод",
            "vs code",
            "vscode",
        }:
            return Suggestions(
                message="Программа не найдена. Укажите установленный EXE.", action="apps"
            )
        return self._files(phrase, find=not verb, reveal=False, cancelled=cancelled)
