"""Deterministic regression set for local rules, separate from model benchmarks."""

import csv
import os
from datetime import date, datetime, time, timedelta
from pathlib import Path

import pytest

from byte.ai.commands import Intent, Router
from byte.ai.rules import Planner
from byte.core.context import Context
from byte.core.types import Op, Rights
from byte.core.workflow import Runner
from byte.search.indexer import scan
from byte.storage.database import Store
from byte.windows.catalog import inspect_app

with (Path(__file__).parent / "data" / "commands-ru.tsv").open(encoding="utf-8") as corpus:
    COMMANDS = list(csv.DictReader(corpus, delimiter="\t"))


def test_corpus_includes_100_distinct_commands_and_safety_cases():
    assert len({row["команда"] for row in COMMANDS}) == len(COMMANDS) == 100
    assert sum(row["решение"] in {"отказ", "выбор", "уточнение"} for row in COMMANDS) >= 20


@pytest.fixture(scope="module")
def demo(tmp_path_factory):
    base = tmp_path_factory.mktemp("ru")
    store = Store(base / "index.sqlite")
    try:
        apps = {}
        for file, name in (
            ("Code.exe", "Visual Studio Code"),
            ("devenv.exe", "Visual Studio"),
            ("firefox.exe", "Firefox"),
            ("Telegram.exe", "Telegram"),
        ):
            exe = base / file
            exe.touch()
            apps[file] = store.save_app(inspect_app(exe, name, approve=True))
        code = apps["Code.exe"]
        for alias, file in (
            ("редактор", "Code.exe"),
            ("мой редактор", "Code.exe"),
            ("браузер", "firefox.exe"),
            ("огнелис", "firefox.exe"),
            ("чат", "Telegram.exe"),
        ):
            store.bind(alias, apps[file].id)
        today = date.today()
        last_week = today - timedelta(days=today.weekday() + 4)
        for i, path in enumerate(
            (
                "Учёба/Акт.txt",
                "Учёба/План.md",
                "Учёба/Библиотека.docx",
                "Учёба/Смета.xlsx",
                "Учёба/Лекции/Алгоритмы.pdf",
                "Учёба/Дискретная математика/Графы.pdf",
                "Учёба/Физика/Лабораторная 1.pdf",
                "Учёба/Физика/ЛР 2.pdf",
                "Учёба/Физика/Лабораторная 3.docx",
                "Проекты/Код/main.py",
            )
        ):
            file = base / path
            file.parent.mkdir(parents=True, exist_ok=True)
            file.touch()
            day = today - timedelta(days=100 - i)
            if file.name == "Графы.pdf":
                day = last_week
            elif file.name == "Акт.txt":
                day = today
            elif file.name == "Смета.xlsx":
                day = today - timedelta(days=1)
            stamp = datetime.combine(day, time(12)).timestamp()
            os.utime(file, (stamp, stamp))
        (base / "Проекты/Neural Tycoon").mkdir()
        study = store.add_root(base / "Учёба", Rights(True, True, True))
        projects = store.add_root(base / "Проекты", Rights(True, True, True))
        store.set_development(projects.id, True)
        projects = store.root(projects.id)
        store.put("notes", study.id)
        project = store.save_project(
            "Neural Tycoon", projects.id, projects.path / "Neural Tycoon", code.id
        )
        store.put("project", project.id)
        assert scan(store, study) and scan(store, projects)
        planner = Planner(store)
        shown = planner.suggest("Найди последнюю лабу по физике").refs
        assert [ref.name for ref in shown] == [
            "Лабораторная 3.docx",
            "ЛР 2.pdf",
            "Лабораторная 1.pdf",
        ]
        yield planner, Context(shown, shown[1], project.id)
    finally:
        store.close()


def describe(plan, store):
    if plan.op == Op.APP:
        return f"запуск {plan.app.path.name}"
    ref = plan.target
    location = "/".join(filter(None, (store.root(ref.root_id).name, ref.relative)))
    if plan.creation:
        c = plan.creation
        suffix = " + открыть" if c.open_after else ""
        kind = "папка" if plan.op == Op.FOLDER else c.template.value
        return f"{kind} {location}/{c.name}{suffix}"
    if plan.op == Op.REVEAL:
        return f"показать {location}"
    if plan.app:
        return f"{plan.app.path.name} {location}"
    return f"открыть {location}"


@pytest.mark.parametrize("row", COMMANDS, ids=[row["номер"] for row in COMMANDS])
def test_local_rules(row, demo):
    planner, context = demo
    verify(row, planner, planner.suggest(row["команда"], context))


@pytest.mark.parametrize("row", COMMANDS, ids=[row["номер"] for row in COMMANDS])
def test_full_dialog_router(row, demo, launcher):
    planner, context = demo
    view = Router(planner).route(row["команда"], context)
    if row["номер"] == "097":
        # The single-action P0 rules refuse compound sentences. P1 must show
        # both concrete apps in a new plan without launching either of them.
        assert isinstance(view, Intent) and view.kind == "plan" and not view.direct
        plan = Runner(planner.store, launcher).prepare(view.entry)
        assert plan.runnable and not plan.trusted
        assert [describe(s.action, planner.store) for s in plan.steps] == [
            "запуск Code.exe",
            "запуск firefox.exe",
        ]
    else:
        assert not isinstance(view, Intent)
        verify(row, planner, view)
    assert not launcher.calls


def verify(row, planner, view):
    if view.items:
        mode = (
            "выбор" if view.choose else "предпросмотр" if view.items[0].plan.creation else "команда"
        )
        details = " | ".join(describe(choice.plan, planner.store) for choice in view.items)
    else:
        mode = "уточнение" if view.action else "отказ"
        details = view.action or "—"
        assert view.message
    assert (mode, details) == (row["решение"], row["варианты"]), row["команда"]
