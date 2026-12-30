"""Single-use approval, sequential execution, progress and targeted, rechecked retry."""

import hashlib
import threading
import time
from dataclasses import dataclass, field, replace
from datetime import date
from uuid import uuid4

from byte.core.compiler import Checked, Compiler
from byte.core.executor import CREATION, FUTURE
from byte.core.services import Services
from byte.core.spec import parse_scenario, references
from byte.core.types import ByteError, FileRef, Op, Preview, changed
from byte.storage.journal import Journal
from byte.storage.library import Entry, Library, identifier, local_ref
from byte.windows.filesystem import user_error


@dataclass(frozen=True, slots=True)
class Prepared:
    entry: Entry
    steps: tuple[Checked, ...]
    params: tuple[tuple[str, int | str], ...]
    token: str
    expires: float
    stamp: str
    day: date
    transient: tuple = field(default=(), repr=False)

    @property
    def runnable(self):
        return (
            self.entry.enabled
            and any(not checked.error for checked in self.steps)
            and not any(
                row.error and (row.required or row.code == "conflict") for row in self.steps
            )
        )

    @property
    def trustable(self):
        return (
            self.runnable
            and bool(self.entry.revision)
            and not self.entry.scenario.parameters
            and not self.transient
            and not any(row.step.op in CREATION | {Op.REMINDER, Op.PLAY} for row in self.steps)
        )

    @property
    def trusted(self):
        return self.trustable and self.entry.trusted == self.stamp


@dataclass(frozen=True, slots=True)
class Outcome:
    step_id: str
    state: str
    code: str
    message: str
    duration_ms: int = 0
    target: FileRef | None = None


@dataclass(frozen=True, slots=True)
class Report:
    plan: Prepared
    run_id: str
    state: str
    outcomes: tuple[Outcome, ...]


def signature(entry, steps, params):
    # The DB receives a digest only. IDs, file snapshots, device and rights revisions
    # are part of the approval. Grant tokens and duration are deliberately not included.
    parts = (
        entry.scenario.export(),
        sorted(entry.bindings.items()),
        entry.revision,
        params,
        [(s.action, s.project, s.code) for s in steps],
    )
    return hashlib.sha256(repr(parts).encode()).hexdigest()


class Runner:
    def __init__(self, store, launcher, services=None, *, today=date.today, clock=time.monotonic):
        self.store = store
        self.launcher = launcher
        self.services = services or Services(store, launcher.browse)
        self.library = Library(store)
        self.journal = Journal(store)
        self.clock = clock
        self.today = today
        self._lock = threading.Lock()
        self._epoch = 0
        self._pending = None
        self._running = None
        self._stop = threading.Event()
        self._progress: tuple[Outcome, ...] = ()

    @property
    def running(self):
        with self._lock:
            return self._running

    @property
    def progress(self):
        with self._lock:
            return self._progress

    def stop(self):
        with self._lock:
            self._stop.set()
            self._discard()

    def _discard(self):
        self._epoch += 1
        self._pending = None

    def discard(self):
        with self._lock:
            self._discard()

    def _revision(self, entry):
        if not entry.enabled:
            raise ByteError("disabled", "Сценарий отключён.")
        if entry.revision:
            actual = self.library.entry(entry.scenario.id)
            if (
                not actual.enabled
                or actual.revision != entry.revision
                or actual.scenario != entry.scenario
                or actual.bindings != entry.bindings
            ):
                raise ByteError(
                    "revision", "Сценарий или привязки изменились. Проверьте план заново."
                )
            return actual
        return replace(entry, trusted="")

    def prepare(
        self, entry: Entry, values=None, *, probe=True, cancelled=lambda: False, items=None
    ) -> Prepared:
        """Check all objects without side effects. A newer request invalidates earlier tickets."""
        with self._lock:
            if self._running:
                raise ByteError("busy", "Сценарий уже выполняется. Откройте его прогресс.")
            self._discard()
            epoch = self._epoch

        def stale():
            return cancelled() or self._epoch != epoch

        entry = self._revision(
            replace(
                entry,
                scenario=parse_scenario(entry.scenario.export()),
                bindings=dict(entry.bindings),
            )
        )
        today = self.today()
        compiler = Compiler(self.services, self.launcher, today, self.clock)
        params = tuple(sorted((values or {}).items()))
        steps = compiler.compile(entry, dict(params), probe=probe, cancelled=stale, items=items)
        plan = Prepared(
            entry,
            steps,
            params,
            uuid4().hex,
            self.clock() + 600,
            signature(entry, steps, params),
            today,
            tuple((items or {}).items()),
        )
        with self._lock:
            if stale():
                raise ByteError("expired", "План заменён новой командой.")
            self._pending = plan
        return plan

    def _verify(self, plan):
        if (
            self._pending is not plan
            or self.clock() >= plan.expires
            or plan.day != self.today()
            or signature(plan.entry, plan.steps, plan.params) != plan.stamp
        ):
            raise ByteError("expired", "План устарел. Проверьте его заново.")
        if not plan.runnable:
            raise ByteError("blocked", "Сначала исправьте обязательные шаги и конфликты имён.")
        return self._revision(plan.entry)

    def trust(self, plan: Prepared):
        with self._lock:
            actual = self._verify(plan)
            if not plan.trustable:
                raise ByteError("trust", "Для этого плана требуется подтверждение перед запуском.")
            self._discard()
            return self.library.mark_trusted(actual, plan.stamp)

    def alternative(self, plan: Prepared, index: int) -> Entry:
        with self._lock:
            if self._pending is not plan or self.clock() >= plan.expires:
                raise changed()
            checked = plan.steps[index]
            if not checked.preview or not checked.preview.alternative:
                raise changed()
            self._discard()
        raw = plan.entry.scenario.model_dump(mode="json")
        raw["steps"][index]["name"] = checked.preview.alternative
        return Entry(parse_scenario(raw), dict(plan.entry.bindings))

    def retry(self, report: Report, index: int) -> Prepared:
        """Materialize successful dependencies as snapshots. No earlier steps are replayed."""
        previous = report.plan
        self._revision(previous.entry)
        row = previous.steps[index]
        raw = row.step.model_dump(exclude_none=True)
        bindings = dict(previous.entry.bindings)
        if row.dependency:
            output = next((x for x in report.outcomes if x.step_id == row.dependency), None)
            if not output or not output.target:
                raise ByteError("dependency", "Нужный результат не создан. Проверьте сценарий.")
            for key, ref in references(row.step).items():
                if ref == "result." + row.dependency:
                    symbol = ("folder" if output.target.is_dir else "file") + ".retry"
                    raw[key] = symbol
                    bindings[symbol] = local_ref(output.target)
        sc = parse_scenario(
            {
                "version": 1,
                "id": identifier(),
                "name": "Повтор одного шага",
                "parameters": [p.model_dump() for p in previous.entry.scenario.parameters],
                "steps": [raw],
            }
        )
        return self.prepare(
            Entry(sc, {k: v for k, v in bindings.items() if k in sc.bindings()}),
            dict(previous.params),
            items=dict(previous.transient),
        )

    def _perform(self, row: Checked, targets):
        if row.dependency and row.dependency not in targets:
            return Outcome(
                row.step.id, "skipped", "dependency", "Пропущено. Нет результата предыдущего шага."
            )
        if row.error:
            return Outcome(row.step.id, "error", row.code, row.error)
        action = row.action
        if row.project and row.project not in self.store.projects():
            raise changed()
        actual = None
        if row.dependency:
            actual = targets[row.dependency]
            target = action.target
            if (
                not target
                or (target.root_id, target.relative, target.revision, target.is_dir)
                != (actual.root_id, actual.relative, actual.revision, actual.is_dir)
                or target.identity != FUTURE
                and target.identity != actual.identity
            ):
                raise changed()
            action = replace(action, target=actual)
        if self._stop.is_set():
            raise ByteError("cancel", "Выполнение остановлено.")
        if row.preview:
            parent = actual if row.action.target.identity == FUTURE else None
            result = row.engine.confirm(row.preview, parent_result=parent)
            if isinstance(result, Preview):
                raise ByteError(
                    "conflict",
                    "Имя заняли после проверки. Повторите только этот шаг и выберите новое имя.",
                )
        else:
            result = row.engine.execute(action, cancelled=self._stop.is_set)
        if result.target:
            targets[row.step.id] = result.target
        return Outcome(
            row.step.id,
            "warning" if result.warning else "done",
            "warning" if result.warning else "ok",
            " ".join(filter(None, [result.message, result.warning])),
            target=result.target,
        )

    def run(self, plan: Prepared, *, automatic=False, progress=None) -> Report:
        with self._lock:
            if self._running:
                raise ByteError("busy", "Сценарий уже запущен.")
            current = self._verify(plan)
            if automatic and (not plan.trusted or current.trusted != plan.stamp):
                raise ByteError("preview", "Сначала подтвердите эту версию плана.")
            self._discard()
            self._stop.clear()
            self._running = plan
            self._progress = ()
        start = self.clock()
        outcomes = []
        targets = {}
        stopped = False
        try:
            run_id = self.journal.begin(tuple(row.step.op for row in plan.steps))
            for i, row in enumerate(plan.steps, 1):
                started = self.clock()
                if self._stop.is_set():
                    result = Outcome(row.step.id, "skipped", "cancel", "Остановлено пользователем.")
                elif stopped:
                    result = Outcome(row.step.id, "skipped", "stopped", "Пропущено после ошибки.")
                else:
                    self.journal.start_step(run_id, i)
                    try:
                        self._revision(plan.entry)
                        result = self._perform(row, targets)
                    except Exception as exc:
                        error = user_error(exc)
                        result = Outcome(
                            row.step.id,
                            "skipped" if error.code == "cancel" else "error",
                            error.code,
                            str(error),
                        )
                    if (
                        result.state in {"error", "skipped", "warning"}
                        and row.required
                        or result.code in {"revision", "disabled"}
                    ):
                        stopped = True
                elapsed = max(0, self.clock() - started)
                self.journal.result(run_id, i, result.state, result.code, elapsed)
                outcomes.append(replace(result, duration_ms=round(elapsed * 1000)))
                with self._lock:
                    self._progress = tuple(outcomes)
                if progress:
                    progress(plan.token, self._progress)
            state = (
                "cancelled"
                if self._stop.is_set()
                else "error"
                if stopped
                else "partial"
                if any(r.state != "done" for r in outcomes)
                else "done"
            )
            self.journal.finish(run_id, state, self.clock() - start)
            return Report(plan, run_id, state, tuple(outcomes))
        finally:
            with self._lock:
                self._running = None
                self._progress = ()
