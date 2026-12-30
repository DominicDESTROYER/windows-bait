"""One validation path for typed commands, clicks, projects and creation results."""

import threading
import time
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import replace
from datetime import date
from pathlib import Path
from typing import Protocol
from uuid import uuid4

from byte.core.documents import LAYOUTS, check_options, generate, tree
from byte.core.types import (
    ActionPlan,
    App,
    ByteError,
    Creation,
    FileRef,
    Identity,
    Op,
    Preview,
    Result,
    Root,
    changed,
    denied,
)
from byte.storage.database import Store
from byte.storage.journal import Journal
from byte.windows import filesystem as fs
from byte.windows.catalog import source_editor, verify_app
from byte.windows.launcher import Launcher

CREATION = {Op.NOTE, Op.FOLDER}
FUTURE = Identity(0, 0)
SERVICES = set(Op) - CREATION - {Op.OPEN, Op.REVEAL, Op.APP, Op.PROJECT}


class ServicePort(Protocol):
    def validate(self, plan: ActionPlan) -> None: ...
    def perform(self, plan: ActionPlan, cancelled: Callable[[], bool]) -> Result: ...


def invalid() -> ByteError:
    return ByteError("invalid", "Не удалось проверить план. Уточните команду.")


def render(creation: Creation, today: date) -> bytes:
    return generate(creation, today)[0]


class Validator:
    def __init__(self, store: Store, services: ServicePort | None = None):
        self.store = store
        self.services = services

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
    def check(
        self, plan: ActionPlan, *, future: bool = False
    ) -> Iterator[tuple[Root | None, Path]]:
        if not isinstance(plan.op, Op):
            raise invalid()
        with ExitStack() as stack:
            if plan.op in SERVICES:
                if (
                    not self.services
                    or not plan.service
                    or plan.target
                    or plan.project
                    or plan.creation
                    or (plan.app and plan.op != Op.REMINDER)
                ):
                    raise invalid()
                if plan.app:
                    self._app(plan.app, stack)
                self.services.validate(plan)
                yield None, Path()
                return
            if plan.service:
                raise invalid()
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
                if not c or not ref.is_dir or plan.project:
                    raise invalid()
                if not root.rights.create or c.open_after and not root.rights.open:
                    raise denied()
                fs.check_name(c.name)
                check_options(c, plan.op == Op.FOLDER)
                if plan.op == Op.NOTE and Path(c.name).suffix.casefold() in fs.SOURCES:
                    if not self.store.development(root.id):
                        raise ByteError(
                            "development", "Отметьте папку разработки в разделе «Папки»."
                        )
                    if c.open_after:
                        if not plan.app or not plan.app.vscode:
                            raise ByteError("editor", "Для открытия исходника назначьте VS Code.")
                        self._app(plan.app, stack)
                    elif plan.app:
                        raise invalid()
                elif plan.app:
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
                    if (
                        plan.op == Op.OPEN
                        and not ref.is_dir
                        and (
                            ext in fs.SOURCES
                            or plan.app
                            and ext in {".md", ".txt", ".json", ".csv"}
                        )
                    ):
                        if not plan.app or not plan.app.vscode:
                            raise ByteError(
                                "editor",
                                "Для открытия в редакторе выберите VS Code в «Программах».",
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
            if future:
                if ref.identity != FUTURE or plan.op not in CREATION | {Op.OPEN, Op.REVEAL}:
                    raise invalid()
                yield root, fs.path_for(root, ref.relative)
                return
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
        services: ServicePort | None = None,
        log: bool = True,
    ):
        self.store, self.launcher = store, launcher
        self.validator = Validator(store, services)
        self.services = services
        self.log = log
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

    def preview(self, plan: ActionPlan, *, future: bool = False) -> Preview:
        self.cancel()
        if plan.op not in CREATION:
            raise invalid()
        if (
            plan.op == Op.NOTE
            and plan.creation
            and plan.creation.open_after
            and not plan.app
            and Path(plan.creation.name).suffix.casefold() in fs.SOURCES
        ):
            plan = replace(plan, app=source_editor(self.store))
        try:
            with self.store.lock, self.validator.check(plan, future=future):
                pass
            c = plan.creation
            assert c
            directory = plan.op == Op.FOLDER
            content, sample = (b"", tree(c)) if directory else generate(c, self._today())
            with self.store.lock, self.validator.check(plan, future=future) as (root, folder):
                c, parent = plan.creation, plan.target
                assert root and parent and c
                conflict = None if future else fs.existing(root, parent, c.name)
                alternative = fs.alternative(root, parent, c.name, directory) if conflict else ""
                preview = Preview(
                    uuid4().hex, plan, folder / c.name, content, conflict, alternative, sample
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

    @contextmanager
    def _record(self, op: Op):
        if not self.log or not isinstance(op, Op):
            yield
            return
        journal = Journal(self.store)
        start = time.monotonic()
        run = journal.begin((op.value,))
        journal.start_step(run, 1)
        try:
            yield
        except Exception as exc:
            elapsed = time.monotonic() - start
            journal.result(
                run, 1, "error", exc.code if isinstance(exc, ByteError) else "internal", elapsed
            )
            journal.finish(run, "error", elapsed)
            raise
        else:
            elapsed = time.monotonic() - start
            journal.result(run, 1, "done", "ok", elapsed)
            journal.finish(run, "done", elapsed)

    def confirm(
        self, preview: Preview, *, parent_result: FileRef | None = None
    ) -> Result | Preview:
        self._consume(preview)
        if preview.conflict:
            raise ByteError("conflict", "Сначала выберите свободное имя.")
        if parent_result:
            target = preview.plan.target
            if (
                not target
                or target.identity != FUTURE
                or not parent_result.is_dir
                or (target.root_id, target.relative, target.revision)
                != (parent_result.root_id, parent_result.relative, parent_result.revision)
            ):
                raise changed()
            preview = replace(preview, plan=replace(preview.plan, target=parent_result))
        with self._record(preview.plan.op):
            return self._confirm(preview)

    def _confirm(self, preview: Preview) -> Result | Preview:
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
                if created.is_dir:
                    try:
                        for name in LAYOUTS[c.layout]:
                            fs.create_new(root, created, name, b"", True)
                    except (ByteError, OSError) as exc:
                        raise ByteError(
                            "partial", "Папка создана частично. Проверьте вложенные папки."
                        ) from exc
        except FileExistsError:
            return self.preview(plan)
        except OSError as exc:
            raise fs.user_error(exc) from exc
        message = (
            f"Создана папка «{created.name}»" if created.is_dir else f"Создан файл «{created.name}»"
        )
        if c.open_after:
            try:
                self.execute(ActionPlan(Op.OPEN, target=created, app=plan.app))
            except ByteError as exc:
                return Result(message, created, f"Открыть не удалось. {exc}")
            message += " и открыт" + ("а" if created.is_dir else "")
        return Result(message, created)

    def execute(
        self, plan: ActionPlan, *, remember: str = "", cancelled: Callable[[], bool] = lambda: False
    ) -> Result:
        if plan.op in CREATION:
            raise ByteError("preview", "Подтвердите создание в карточке предпросмотра.")
        if remember and (plan.op != Op.APP or not 1 <= len(remember.strip()) <= 80):
            raise invalid()
        with self._record(plan.op):
            return self._execute(plan, remember, cancelled)

    def _execute(self, plan, remember, cancelled):
        try:
            if cancelled():
                raise ByteError("cancel", "Выполнение остановлено.")
            if plan.op in SERVICES:
                with self.store.lock, self.validator.check(plan):
                    pass
                assert self.services
                return self.services.perform(plan, cancelled)
            with self.store.lock, self.validator.check(plan) as (_, path):
                if cancelled():
                    raise ByteError("cancel", "Выполнение остановлено.")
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
                    self.store.record_open(plan.target)
                    return Result(f"Открыто в {plan.app.name}", plan.target)
                self.launcher.open(path)
                self.store.record_open(plan.target)
                return Result(f"Открыто «{path.name or path}»", plan.target)
        except OSError as exc:
            raise fs.user_error(exc) from exc
