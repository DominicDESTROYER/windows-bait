"""Compile every source into an immutable sequence of checked, concrete ActionPlans."""

from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from byte.core.alarms import display_time, valid_date
from byte.core.documents import LAYOUTS
from byte.core.executor import CREATION, FUTURE, SERVICES, Executor
from byte.core.services import Services, site_snapshot
from byte.core.spec import SLOT, Step, references, safe_text
from byte.core.types import (
    ActionPlan,
    ByteError,
    Creation,
    FileRef,
    Op,
    Preview,
    Project,
    Service,
    Template,
)
from byte.music.provider import MUSIC, NAMES, Item
from byte.storage.library import Entry, resolve_ref
from byte.windows import filesystem as fs
from byte.windows.catalog import source_editor

TITLES = {
    "project.open": "Открыть проект",
    "app.launch": "Запустить программу",
    "folder.open": "Открыть папку",
    "document.open": "Открыть файл",
    "document.reveal": "Показать в папке",
    "note.create": "Создать документ",
    "folder.create": "Создать папку",
    "timer.start": "Запустить таймер",
    "reminder.add": "Напомнить",
    "site.open": "Открыть сайт",
    "music.pause": "Пауза",
    "music.resume": "Продолжить музыку",
    "music.next": "Следующий трек",
    "music.previous": "Предыдущий трек",
    "music.volume": "Громкость музыки",
    "music.state": "Что играет",
    "music.play_context": "Включить плейлист",
}


@dataclass(frozen=True, slots=True)
class Checked:
    step: Step
    action: ActionPlan | None = None
    detail: str = ""
    dependency: str = ""
    project: Project | None = None
    preview: Preview | None = None
    engine: Executor | None = field(default=None, repr=False, compare=False)
    code: str = ""
    error: str = ""
    item: Item | None = None

    @property
    def title(self):
        return TITLES[self.step.op]

    @property
    def required(self):
        return self.step.on_error == "stop"


def parameter_values(entry: Entry, raw: dict, today: date):
    result = {"today": today.isoformat()}
    if not set(raw) <= {p.id for p in entry.scenario.parameters}:
        raise ByteError("parameter", "Есть лишний параметр. Проверьте форму.")
    for p in entry.scenario.parameters:
        value = raw.get(p.id, p.default)
        if value is None:
            raise ByteError("parameter", f"Заполните параметр «{p.label}».")
        try:
            if p.kind == "number":
                if type(value) is not int or abs(value) > 1_000_000_000:
                    raise ValueError()
            elif not isinstance(value, str) or not value.strip():
                raise ValueError()
            elif p.kind == "date":
                value = date.fromisoformat(value).isoformat()
            elif p.kind == "text":
                safe_text(value)
                if len(value) > 100:
                    raise ValueError()
        except (ValueError, TypeError) as exc:
            raise ByteError("parameter", f"Проверьте значение параметра «{p.label}».") from exc
        result[p.id] = value
    return result


def fill(text: str, values: dict):
    return SLOT.sub(lambda m: str(values[m[1]]), text)


def require_binding(ref):
    raise ByteError("binding", f"Укажите локальную привязку для {ref}.")


class Compiler:
    def __init__(self, services: Services, launcher, today: date, clock):
        self.services = services
        self.store = services.store
        self.library = services.library
        self.launcher = launcher
        self.today = today
        self.clock = clock
        self.outputs: dict[str, FileRef] = {}
        self.creating: set[str] = set()

    def compile(
        self, entry: Entry, values: dict, *, probe=True, cancelled=lambda: False, items=None
    ) -> tuple[Checked, ...]:
        values = parameter_values(entry, values, self.today)
        result = []
        for step in entry.scenario.steps:
            if cancelled():
                raise ByteError("cancel", "Проверка отменена.")
            deps = [v[7:] for v in references(step).values() if v.startswith("result.")]
            dependency = deps[0] if deps else ""
            try:
                checked = self._check(entry, step, values, dependency, probe, items or {})
            except (ByteError, OSError) as exc:
                error = fs.user_error(exc)
                checked = Checked(step, dependency=dependency, code=error.code, error=str(error))
            result.append(checked)
        return tuple(result)

    def _check(self, entry, step, values, dependency, probe, items):
        def resolve(ref):
            kind, key = ref.split(".", 1)
            if kind == "param":
                kind = next(p.kind for p in entry.scenario.parameters if p.id == key)
                return kind, values[key]
            if kind == "result":
                if key not in self.outputs:
                    raise ByteError("dependency", "Нет доступного результата предыдущего шага.")
                return kind, self.outputs[key]
            if not entry.bindings.get(ref):
                require_binding(ref)
            return kind, entry.bindings[ref]

        def number(n):
            return n if type(n) is int else resolve(n)[1]

        def project_by_id(key):
            project = next((x for x in self.store.projects() if x.id == key), None)
            if not project:
                raise ByteError("project", "Выберите доступный проект.")
            return project

        def app_for(ref):
            return self.store.app(resolve(ref)[1])

        project = None
        detail = ""
        preview = None
        item = None
        engine = Executor(
            self.store,
            self.launcher,
            services=self.services,
            log=False,
            today=lambda: self.today,
            clock=self.clock,
        )
        if step.op == "app.launch":
            plan = ActionPlan(Op.APP, app=app_for(step.app))
        elif step.op == "project.open":
            project = project_by_id(resolve(step.project)[1])
            app = (
                app_for(step.app)
                if step.app
                else self.store.app(project.app_id)
                if project.app_id
                else None
            )
            if app:
                plan = ActionPlan(Op.PROJECT, project.folder, app, project)
            else:
                plan = ActionPlan(Op.OPEN, project.folder)
        elif step.op in {"folder.open", "folder.create", "note.create"}:
            kind, key = resolve(step.folder)
            if kind == "project":
                project = project_by_id(key)
                folder = project.folder
            elif kind == "result":
                folder = key
            else:
                folder = resolve_ref(self.store, key, True)
            if step.op == "folder.open":
                plan = ActionPlan(Op.OPEN, folder)
            elif step.op == "folder.create":
                plan = ActionPlan(
                    Op.FOLDER,
                    folder,
                    creation=Creation(
                        fill(step.name, values), open_after=step.open_after, layout=step.layout
                    ),
                )
            else:
                plan = ActionPlan(
                    Op.NOTE,
                    folder,
                    creation=Creation(
                        fill(step.name, values),
                        Template[step.template.upper()],
                        open_after=step.open_after,
                        separator=step.separator,
                    ),
                )
        elif step.op in {"document.open", "document.reveal"}:
            kind, key = resolve(step.file)
            target = key if kind == "result" else resolve_ref(self.store, key, False)
            app = None
            if step.op == "document.open":
                if step.app:
                    app = app_for(step.app)
                elif Path(target.name).suffix.casefold() in fs.SOURCES:
                    app = source_editor(self.store)
            plan = ActionPlan(Op(step.op), target, app)
        elif step.op == "timer.start":
            service = Service(label=fill(step.label, values), value=number(step.minutes))
            plan = ActionPlan(Op.TIMER, service=service)
            detail = f"{service.value} мин · {service.label}"
        elif step.op == "reminder.add":
            now = self.services.alarms.clock()
            due = (
                now + step.after_minutes * 60
                if step.after_minutes
                else valid_date(fill(step.at, values), now)
            )
            service = Service(label=fill(step.label, values), due=due)
            app = app_for(step.app) if step.app else None
            plan = ActionPlan(Op.REMINDER, service=service, app=app)
            detail = f"{display_time(due)} · {service.label}"
            if app:
                detail += f" · По отдельному нажатию — {app.name}"
        elif step.op == "site.open":
            site = self.library.site(resolve(step.site)[1])
            plan = ActionPlan(Op.SITE, service=site_snapshot(site))
            detail = site.name + " · " + site.url
        elif step.op in MUSIC:
            if step.op == Op.PLAY:
                key = resolve(step.playlist)[1]
                item = items.get(key) or dict(self.services.music.saved(step.provider)).get(key)
                if not item:
                    require_binding(step.playlist)
            service = self.services.music.snapshot(
                step.provider,
                item=item,
                percent=number(step.percent) if step.op == Op.VOLUME else 0,
                open_link=getattr(step, "open_link", False),
            )
            plan = ActionPlan(Op(step.op), service=service)
            detail = NAMES[step.provider] + " · " + (service.label or "Нет устройства")
            if step.op == Op.VOLUME:
                detail += f" · {service.value}%"
            if item:
                detail += f" · {item.name} · {item.owner}"
                if service.open_link:
                    detail += " · При недоступности открыть ссылку"
        else:
            raise ByteError("scenario", "Выберите разрешённое действие.")

        future = bool(plan.target and plan.target.identity == FUTURE)
        if plan.op in CREATION:
            preview = engine.preview(plan, future=future)
            plan = preview.plan
            target = plan.target
            c = plan.creation
            detail = str(preview.path)
            if plan.op == Op.NOTE:
                detail += f"\n{c.template.value} · {len(preview.content)} байт"
            else:
                detail += "\n" + preview.sample
            if c.open_after:
                detail += " · Открыть после создания"
            if preview.conflict:
                return Checked(
                    step,
                    plan,
                    detail,
                    dependency,
                    project,
                    preview,
                    engine,
                    "conflict",
                    "Имя занято. Выберите новое имя.",
                )
            paths = {
                str(preview.path).casefold(),
                *(str(preview.path / p).casefold() for p in LAYOUTS[c.layout]),
            }
            if paths & self.creating:
                raise ByteError("conflict", "Это имя уже занято в предыдущем шаге. Измените его.")
            self.creating.update(paths)
            self.outputs[step.id] = FileRef(
                target.root_id,
                target.revision,
                fs.child_relative(target, c.name),
                FUTURE,
                plan.op == Op.FOLDER,
                0,
                len(preview.content),
            )
        else:
            with self.store.lock, engine.validator.check(plan, future=future) as (_, path):
                if plan.op not in SERVICES:
                    detail = str(path)
                    if plan.app:
                        detail = f"{plan.app.name} · " + detail
                        if plan.target:
                            detail += f"\n{plan.app.path}"
                    elif step.op == "document.open":
                        detail = "Приложение Windows по умолчанию · " + detail
                    if step.op == "project.open":
                        self.outputs[step.id] = plan.target
                        if not plan.app:
                            detail = "Проводник · " + detail
            if probe and plan.op in MUSIC:
                try:
                    self.services.music.probe(plan)
                except ByteError as exc:
                    return Checked(
                        step,
                        plan,
                        detail,
                        dependency,
                        project,
                        None,
                        engine,
                        exc.code,
                        str(exc),
                        item,
                    )
        return Checked(step, plan, detail, dependency, project, preview, engine, item=item)
