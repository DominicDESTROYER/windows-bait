"""One validation path for typed commands, clicks, projects and creation results."""

import threading
import time
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import replace
from datetime import date
from pathlib import Path
from uuid import uuid4

from byte.core.types import (
    ActionPlan,
    App,
    ByteError,
    Creation,
    Op,
    Preview,
    Result,
    Root,
    Template,
    changed,
    denied,
)
from byte.storage.database import Store
from byte.windows import filesystem as fs
from byte.windows.catalog import verify_app
from byte.windows.launcher import Launcher

CREATION = {Op.NOTE, Op.FOLDER}


def invalid() -> ByteError:
    return ByteError("invalid", "Не удалось проверить план. Уточните команду.")


def render(creation: Creation, today: date) -> bytes:
    title = Path(creation.name).stem
    markdown = creation.name.casefold().endswith(".md")
    if creation.template is Template.TEXT:
        text = creation.text
    elif creation.template is Template.EMPTY:
        text = ""
    elif creation.template in (Template.NOTE, Template.TASKS):
        heading = "# " if markdown else ""
        section = "## Задачи" if markdown else "Задачи"
        tasks = "- [ ] " if markdown else "☐ "
        if creation.template is Template.TASKS:
            section = ""
        text = f"{heading}{title}\n\n{today:%d.%m.%Y}\n\n"
        text += (section + "\n" if section else "") + tasks + "\n"
    else:
        raise invalid()
    return text.encode("utf-8")


class Validator:
    def __init__(self, store: Store):
        self.store = store

    def _app(self, app: App, stack: ExitStack) -> None:
        if self.store.app(app.id) != app:
            raise ByteError("app_changed", "Привязка изменилась. Выберите программу заново.")
        if not app.approved:
            raise ByteError("approval", "Сначала подтвердите путь к программе.")
        try:
            stack.enter_context(fs.pinned_file(app.path))
        except OSError as exc:
            raise ByteError("app_changed", "Программа недоступна. Проверьте привязку.") from exc
        verify_app(app)

    @contextmanager
    def check(self, plan: ActionPlan) -> Iterator[tuple[Root | None, Path]]:
        if not isinstance(plan.op, Op):
            raise invalid()
        with ExitStack() as stack:
            if plan.op == Op.APP:
                if not plan.app or plan.target or plan.project or plan.creation:
                    raise invalid()
                self._app(plan.app, stack)
                yield None, plan.app.path
                return

            ref = plan.target
            if ref is None:
                raise invalid()
            root = self.store.root(ref.root_id)
            if ref.revision != root.revision:
                raise denied()
            if plan.op in CREATION:
                c = plan.creation
                if not c or not ref.is_dir or plan.app or plan.project:
                    raise invalid()
                if not root.rights.create or c.open_after and not root.rights.open:
                    raise denied()
                fs.check_name(c.name)
                if plan.op == Op.NOTE and Path(c.name).suffix.casefold() not in {".md", ".txt"}:
                    raise ByteError("format", "Заметку можно создать в формате MD или TXT.")
                if plan.op == Op.FOLDER and c.text:
                    raise invalid()
            else:
                if not root.rights.open:
                    raise denied()
                if plan.creation:
                    raise invalid()
                if plan.op == Op.PROJECT:
                    if (
                        not ref.is_dir
                        or not plan.app
                        or not plan.app.vscode
                        or not plan.project
                        or plan.project.folder != ref
                        or (plan.project.app_id and plan.project.app_id != plan.app.id)
                        or plan.project not in self.store.projects()
                    ):
                        raise ByteError("project", "Проверьте папку проекта и привязку VS Code.")
                    self._app(plan.app, stack)
                elif plan.op in {Op.OPEN, Op.REVEAL}:
                    if plan.project:
                        raise invalid()
                    ext = Path(ref.name).suffix.casefold()
                    if plan.op == Op.OPEN and not ref.is_dir and ext in fs.SOURCES:
                        if not plan.app or not plan.app.vscode:
                            raise ByteError(
                                "editor", "Для исходников выберите VS Code в «Программах»."
                            )
                        self._app(plan.app, stack)
                    elif plan.app:
                        raise invalid()
                    elif plan.op == Op.OPEN and not ref.is_dir and ext not in fs.DOCUMENTS:
                        raise ByteError(
                            "format", "Открытие этого формата запрещено. Покажите файл в папке."
                        )
                else:
                    raise invalid()
            path = stack.enter_context(fs.checked(root, ref))
            yield root, path


class Executor:
    """A preview is a single-use, exact, expiring capability, never a 'confirmed' flag."""

    def __init__(
        self,
        store: Store,
        launcher: Launcher,
        *,
        today: Callable[[], date] = date.today,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.store, self.launcher = store, launcher
        self.validator = Validator(store)
        self._today, self._clock = today, clock
        self._pending: Preview | None = None
        self._expires = 0.0
        self._guard = threading.Lock()

    def cancel(self) -> None:
        with self._guard:
            self._pending = None

    def approve(self, candidate: App) -> App:
        with self.store.lock:
            if self.store.app(candidate.id) != candidate:
                raise changed()
            verify_app(candidate)
            return self.store.save_app(replace(candidate, approved=True))

    def preview(self, plan: ActionPlan) -> Preview:
        self.cancel()
        if plan.op not in CREATION:
            raise invalid()
        try:
            with self.store.lock, self.validator.check(plan) as (root, folder):
                c, parent = plan.creation, plan.target
                assert root and parent and c
                directory = plan.op == Op.FOLDER
                content = b"" if directory else render(c, self._today())
                conflict = fs.existing(root, parent, c.name)
                alternative = fs.alternative(root, parent, c.name, directory) if conflict else ""
                preview = Preview(
                    uuid4().hex, plan, folder / c.name, content, conflict, alternative
                )
                with self._guard:
                    self._pending = preview
                    self._expires = self._clock() + 600
                return preview
        except OSError as exc:
            raise fs.user_error(exc) from exc

    def _consume(self, preview: Preview) -> None:
        with self._guard:
            if self._pending != preview or self._clock() >= self._expires:
                raise ByteError("expired", "План устарел. Откройте предпросмотр заново.")
            self._pending = None

    def rename_conflict(self, preview: Preview) -> Preview:
        self._consume(preview)
        if not preview.alternative or not preview.plan.creation:
            raise invalid()
        renamed = replace(preview.plan.creation, name=preview.alternative)
        return self.preview(replace(preview.plan, creation=renamed))

    def confirm(self, preview: Preview) -> Result | Preview:
        self._consume(preview)
        if preview.conflict:
            raise ByteError("conflict", "Сначала выберите свободное имя.")
        plan = preview.plan
        try:
            with self.store.lock, self.validator.check(plan) as (root, folder):
                c, parent = plan.creation, plan.target
                assert root and c and parent
                if folder / c.name != preview.path:
                    raise changed()
                if fs.existing(root, parent, c.name):
                    return self.preview(plan)
                created = fs.create_new(root, parent, c.name, preview.content, plan.op == Op.FOLDER)
        except FileExistsError:
            return self.preview(plan)
        except OSError as exc:
            raise fs.user_error(exc) from exc
        message = (
            f"Создана папка «{created.name}»" if created.is_dir else f"Создан файл «{created.name}»"
        )
        if c.open_after:
            try:
                self.execute(ActionPlan(Op.OPEN, target=created))
            except ByteError as exc:
                return Result(message, created, f"Открыть не удалось. {exc}")
            message += " и открыт" + ("а" if created.is_dir else "")
        return Result(message, created)

    def execute(self, plan: ActionPlan, *, remember: str = "") -> Result:
        if plan.op in CREATION:
            raise ByteError("preview", "Подтвердите создание в карточке предпросмотра.")
        if remember and (plan.op != Op.APP or not 1 <= len(remember.strip()) <= 80):
            raise invalid()
        try:
            with self.store.lock, self.validator.check(plan) as (_, path):
                if plan.op == Op.APP:
                    assert plan.app
                    self.launcher.launch(path)
                    if remember:
                        self.store.bind(remember, plan.app.id)
                    return Result(f"Запущено приложение «{plan.app.name}»")
                if plan.op == Op.REVEAL:
                    self.launcher.reveal(path)
                    return Result("Показано в Проводнике", plan.target)
                if plan.app:
                    self.launcher.launch(plan.app.path, path)
                    return Result(f"Открыто в {plan.app.name}", plan.target)
                self.launcher.open(path)
                return Result(f"Открыто «{path.name or path}»", plan.target)
        except OSError as exc:
            raise fs.user_error(exc) from exc
