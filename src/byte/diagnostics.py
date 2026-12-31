"""User-initiated offline checks. Operate on fresh fixtures, never the active profile."""

import io
import re
import tempfile
import time
import zipfile
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from byte import __version__
from byte.ai.commands import Router
from byte.ai.model import verify_proposal
from byte.ai.personal import Vocabulary
from byte.ai.rules import Planner
from byte.core.alarms import Alarms
from byte.core.context import Context
from byte.core.documents import generate
from byte.core.executor import Executor
from byte.core.services import Services
from byte.core.templates import REST
from byte.core.types import ActionPlan, ByteError, Creation, Op, Rights, Template, root_ref
from byte.core.workflow import Runner
from byte.music.hub import MusicHub
from byte.music.simulator import MemoryVault, Player, TestClock, matrix
from byte.search.indexer import scan
from byte.storage.database import Store
from byte.storage.library import Library, imported
from byte.storage.voice import VoiceMemory
from byte.windows.catalog import ingest, inspect_app


@dataclass(frozen=True)
class Check:
    title: str
    code: str
    milliseconds: int


def summary(results):
    passed = sum(c.code == "ok" for c in results)
    lines = [
        f"Байт {__version__} · Самопроверка · {passed} из {len(CHECKS)}",
        "Временные файлы и имитаторы. Без сети, аккаунтов и микрофона.",
    ]
    for row in results:
        status = "Готово" if row.code == "ok" else f"Ошибка · {row.code}"
        lines.append(f"{row.title} — {status} · {row.milliseconds} мс")
    return "\n".join(lines)


def _require(condition):
    if not condition:
        raise ByteError("check", "Результат не совпал с ожидаемым.")


def _blocked(action):
    try:
        action()
    except ByteError:
        return
    _require(False)


class _Recorder:
    def __init__(self):
        self.opened = []

    def launch(self, path, target=None):
        self.opened.append(target or path)

    def open(self, path):
        self.opened.append(path)

    def browse(self, _url):
        raise RuntimeError()

    def reveal(self, _path):
        raise RuntimeError()


@contextmanager
def _fixture():
    with tempfile.TemporaryDirectory(prefix="ByteCheck-") as work:
        base = Path(work)
        store = Store(base / "check.sqlite3")
        try:
            path = base / "Учёба"
            path.mkdir()
            yield store, store.add_root(path, Rights(True, True, True)), _Recorder()
        finally:
            store.close()


def _search():
    with _fixture() as (store, root, recorder):
        target = root.path / "Лабораторная №4.pdf"
        target.touch()
        scan(store, root)
        router = Router(Planner(store))
        result = router.route("Найди PDF", Context())
        _require(len(result.refs) == 1 and result.refs[0].name == target.name)
        action = router.route("Открой первый", Context(shown=result.refs)).items[0].plan
        target.rename(root.path / "Другой.pdf")
        target.touch()
        _blocked(lambda: Executor(store, recorder).execute(action))
        _require(not recorder.opened)


def _rules():
    with _fixture() as (store, root, recorder):
        for exe, name in (("Code.exe", "Visual Studio Code"), ("devenv.exe", "Visual Studio")):
            path = root.path.parent / exe
            path.touch()
            store.save_app(inspect_app(path, name, approve=True))
        router = Router(Planner(store))
        studios = router.route("Запусти студию", Context())
        _require(studios.choose and len(studios.items) == 2)
        choice = studios.items[0].plan
        store.bind("редактор", choice.app.id)
        chosen = router.route("Открой редактор", Context())
        _require(len(chosen.items) == 1 and chosen.items[0].plan.app == choice.app)
        Executor(store, recorder).execute(chosen.items[0].plan)
        _require(recorder.opened == [choice.app.path])
        _require(not router.route("Не запускай редактор", Context()).items)
        for raw in ('{"kind":"plan","steps":[{"op":"app.launch","app":"app.unknown"}]}', "{"):
            _blocked(lambda value=raw: verify_proposal("Открой редактор", (), value))


def _write():
    with _fixture() as (store, root, recorder):
        engine = Executor(store, recorder)
        plan = ActionPlan(Op.NOTE, root_ref(root), creation=Creation("Идеи.md", open_after=True))
        first = engine.preview(plan)
        first.path.write_bytes(b"fixture")
        conflict = engine.confirm(first)
        revised = engine.rename_conflict(conflict)
        engine.confirm(revised)
        _require(revised.path.name == "Идеи (2).md" and recorder.opened == [revised.path])
        _require(
            first.path.read_bytes() == b"fixture" and revised.path.read_bytes() == revised.content
        )
        scan(store, root)
        _require(store.states()[0].count == 2)
        pending = engine.preview(ActionPlan(Op.NOTE, root_ref(root), creation=Creation("План.md")))
        store.update_root(root.id, Rights(False, False, False))
        _blocked(lambda: engine.confirm(pending))
        _require(not pending.path.exists() and not store.states()[0].count)


def _scenario():
    with _fixture() as (store, _root, recorder):
        hub = MusicHub(store, recorder.browse, MemoryVault())
        try:
            player = Player()
            hub.attach(player)
            hub.select(player.id, "desktop")
            runner = Runner(store, recorder, Services(store, recorder.browse, music=hub))
            entry = runner.library.save(imported(REST.export()))
            _require(not entry.trusted and not entry.hotkey)
            alarms = runner.services.alarms
            plan = runner.prepare(entry)
            _require(not player.controlled and not alarms.pending())
            player.error = "offline"
            report = runner.run(plan)
            _require(report.state == "partial" and len(alarms.pending()) == 1)
            _blocked(lambda: runner.run(plan))
            _require(len(alarms.pending()) == 1)
            cancelled = runner.run(runner.prepare(entry), progress=lambda *_: runner.stop())
            _require(cancelled.state == "cancelled" and len(alarms.pending()) == 1)
            run_id = runner.journal.begin(("note.create", "app.launch"))
            runner.journal.start_step(run_id, 1)
            _require(runner.journal.recover() == 1 and runner.journal.recover() == 0)
            _require(not recorder.opened)
        finally:
            hub.close()


def _clock():
    with _fixture() as (store, _root, _recorder):
        clock = TestClock()
        alarms = Alarms(store, clock.now)
        entry = Library(store).save(imported(REST.export()))
        store.put("scheduling", "1")
        alarms.schedule(entry, 60, False)
        alarms.start(1)
        alarms.remind("Проверка", 60)
        clock.advance(61)
        due, actions = alarms.tick(resuming=True)
        _require(len(due) == 2 and not actions and alarms.tick() == ([], []))
        alarms.schedule(entry, 90, False)
        clock.advance(29)
        _require(alarms.tick() == ([], [entry]) and alarms.tick() == ([], []))


def _documents():
    for ext, key in (("docx", "word/document.xml"), ("xlsx", "xl/workbook.xml"), ("pdf", "")):
        creation = Creation(f"Проба.{ext}", Template.TABLE if ext == "xlsx" else Template.NOTE)
        content, _ = generate(creation, date.today())
        if key:
            with zipfile.ZipFile(io.BytesIO(content)) as archive:
                _require(key in archive.namelist() and archive.testzip() is None)
        else:
            _require(content.startswith(b"%PDF-") and content.rstrip().endswith(b"%%EOF"))


def _dictation():
    with _fixture() as (store, root, _):
        app = root.path.parent / "Demo.exe"
        app.touch()
        _require(ingest(store, [[("Планер", app, "Проверка")]]) == 1)
        raw = "пора планировать"
        target = "запусти планер"
        _require(target in Vocabulary(store).extra)
        memory = VoiceMemory(store)
        memory.remember(raw, target)
        store.close()
        _require(Vocabulary(store).suggest(raw).text == target)
        _require(not Vocabulary(store).suggest("не " + raw).source)
        _require(not store.apps()[0].approved)
        memory.clear()
        _require(not memory.entries())


CHECKS = (
    ("Индекс и подмена файла", _search),
    ("Псевдонимы, отрицания и проверка ответа ИИ", _rules),
    ("Новая программа и память голоса", _dictation),
    ("Занятое имя и отзыв доступа", _write),
    ("Сценарии, остановка и восстановление журнала", _scenario),
    ("Таймеры, напоминания и пропущенный запуск", _clock),
    ("DOCX, XLSX и PDF", _documents),
    ("Имитаторы Яндекса и Spotify на ПК и телефоне", matrix),
)


def run_checks(cancelled=lambda: False):
    results = []
    for title, check in CHECKS:
        if cancelled():
            break
        started = time.monotonic()
        code = "ok"
        try:
            check()
        except ByteError as exc:
            code = exc.code if re.fullmatch("[a-z_]{1,36}", exc.code) else "check"
        except OSError:
            code = "io"
        except Exception:
            code = "internal"
        results.append(Check(title, code, round((time.monotonic() - started) * 1000)))
    return tuple(results)
