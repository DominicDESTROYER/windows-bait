import json
import sqlite3
import threading
from dataclasses import replace
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

from byte.core.alarms import Alarms, app_stamp, daily_after, valid_date
from byte.core.spec import Scenario, parse_scenario
from byte.core.templates import CODING, REST, STUDY, TEMPLATES
from byte.core.types import ByteError, Op, Rights
from byte.core.workflow import Runner
from byte.storage.database import _SCHEMA, Store
from byte.storage.journal import Journal
from byte.storage.library import Entry, Library, imported


@pytest.fixture
def runner(store, launcher):
    return Runner(store, launcher, today=lambda: date(2026, 1, 2))


def draft(*steps, params=None, bindings=None):
    raw = {
        "version": 1,
        "id": "draft",
        "name": "Проверка",
        "parameters": params or [],
        "steps": [{"id": f"s{i}", **step} for i, step in enumerate(steps, 1)],
    }
    return Entry(parse_scenario(raw), bindings or {})


def test_schema_examples():
    import jsonschema

    base = Path(__file__).parent.parent
    schema = json.loads((base / "schemas/scenario-v1.schema.json").read_text(encoding="utf-8"))
    assert schema == {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        **Scenario.model_json_schema(),
    }
    guide = (base / "docs/SCENARIOS.md").read_text(encoding="utf-8")
    example = guide.split("```json", 1)[1].split("```", 1)[0].strip()
    jsonschema.validate(json.loads(example), schema)
    assert parse_scenario(example).name == "Самостоятельная работа"
    for source in TEMPLATES:
        raw = (base / "examples" / (source.id + ".json")).read_bytes()
        jsonschema.validate(json.loads(raw), schema)
        assert parse_scenario(raw) == source
        assert parse_scenario(source.export()) == source


@pytest.mark.parametrize(
    "changes",
    [
        {"version": True},
        {"version": 2},
        {"version": "1"},
        {"trusted": True},
        {"hotkey": "Alt+X"},
        {"token": "secret"},
        {"phrases": ["НЕЙРАЛ", "нейрал"]},
        {"name": "C:\\Private\\Docs"},
        {"name": "Bearer abcdef"},
        {"name": "https://my.domain/a"},
        {"steps": []},
        {"parameters": [{"id": "x", "kind": "date", "label": "Дата", "default": "bad"}]},
        {"steps": [{"id": "s", "op": "timer.start", "minutes": True}]},
        {"steps": [{"id": "s", "op": "timer.start", "minutes": "10"}]},
        {"steps": [{"id": "s", "op": "timer.start", "minutes": 181}]},
        {"steps": [{"id": "s", "op": "app.launch", "app": "folder.f"}]},
        {"steps": [{"id": "s", "op": "app.launch", "app": "app.a", "args": ["x"]}]},
        {"steps": [{"id": "s", "op": "scenario.run", "scenario": "other"}]},
        {"steps": [{"id": "s", "op": "app.launch", "app": "app.a", "on_error": "retry"}]},
        {"steps": [{"id": "s", "op": "folder.open", "folder": "result.s"}]},
        {"steps": [{"id": "s", "op": "note.create", "folder": "folder.f", "name": "{missing}.md"}]},
        {
            "steps": [
                {"id": "s", "op": "document.open", "file": "result.s1"},
                {"id": "s1", "op": "note.create", "folder": "folder.f", "name": "a.md"},
            ]
        },
        {"steps": [{"id": "s", "op": "timer.start", "minutes": 4}] * 2},
        {"steps": [{"id": f"s{i}", "op": "timer.start", "minutes": 5} for i in range(21)]},
    ],
)
def test_bad_definition(changes):
    raw = CODING.model_dump(mode="json")
    with pytest.raises(ByteError):
        parse_scenario({**raw, **changes})


@pytest.mark.parametrize(
    "raw",
    [b'{"version":1,"version":1}', b'{"version":NaN}', b"{", b"\xff", b" " * 131073],
    ids=["duplicate", "nan", "incomplete", "bad-encoding", "too-large"],
)
def test_reject_bad_json(raw):
    with pytest.raises(ByteError):
        imported(raw)


def test_migrate_v1_and_reset_does_not_touch_real_files(tmp_path):
    p = tmp_path / "old.sqlite"
    db = sqlite3.connect(p)
    db.executescript(_SCHEMA)
    db.execute("INSERT INTO settings VALUES('paused','1')")
    db.commit()
    db.close()
    store = Store(p)
    assert store.get("paused") == "1" and store.db.execute("PRAGMA user_version").fetchone()[0] == 2
    folder = tmp_path / "Docs"
    folder.mkdir()
    root = store.add_root(folder)
    (folder / "keep.txt").write_bytes(b"untouched")
    Library(store).save(Entry(REST, {}))
    store.reset()
    assert not store.roots() and not Library(store).entries() and not store.get("paused")
    assert (root.path / "keep.txt").read_bytes() == b"untouched"
    store.close()


def test_t07_import_check_rebind_single_use_and_trust(runner, root, app_factory, launcher, store):
    app = app_factory()
    project = store.save_project("Neural Tycoon", root.id, root.path, app.id)
    lib = runner.library
    imported_entry = imported(CODING.export())
    assert not imported_entry.trusted and not imported_entry.hotkey and not imported_entry.bindings
    assert imported_entry.scenario.id != CODING.id
    assert not runner.prepare(imported_entry).runnable
    saved = lib.save(
        replace(
            imported_entry,
            bindings={"app.vscode": app.id, "project.neural": project.id},
            hotkey="ctrl+alt+c",
            trusted="forged",
        )
    )
    assert not saved.trusted and saved.hotkey == "Ctrl+Alt+C"
    checked = runner.prepare(saved)
    assert checked.runnable and "Музыка" not in checked.steps[0].detail
    assert str(root.path) in checked.steps[0].detail and not launcher.calls
    assert not runner.services.alarms.pending()
    assert not list(root.path.iterdir())
    first = runner.run(checked)
    assert first.state == "partial" and first.outcomes[2].code == "auth"
    with pytest.raises(ByteError):
        runner.run(checked)
    assert launcher.calls == [("launch", app.path, root.path), ("open", root.path)]
    assert len(runner.services.alarms.pending()) == 1
    trusted = runner.trust(runner.prepare(saved))
    assert trusted.trusted and runner.prepare(trusted).trusted
    assert lib.match("пора КОДИТЬ") == [trusted]
    assert runner.run(runner.prepare(trusted), automatic=True).state == "partial"
    raw = trusted.scenario.export()
    assert app.id not in raw and str(root.path) not in raw and trusted.trusted not in raw
    assert not imported(raw).trusted
    new = lib.save(replace(trusted, hotkey=""))
    assert new.revision > saved.revision and new.trusted == ""
    with pytest.raises(ByteError):
        lib.save(saved)
    disabled = lib.save(replace(new, enabled=False))
    assert not lib.match("пора кодить")
    with pytest.raises(ByteError):
        runner.prepare(disabled)


def test_competing_run_and_cancel(runner, launcher, store, app_factory):
    app = app_factory()
    entry = draft(
        {"op": "app.launch", "app": "app.a"},
        {"op": "timer.start", "minutes": 10},
        bindings={"app.a": app.id},
    )
    checked = runner.prepare(entry)
    ready, keep = threading.Event(), threading.Event()
    reports = []

    def on_progress(token, rows):
        if len(rows) == 1:
            ready.set()
            keep.wait(10)

    def launch():
        try:
            reports.append(runner.run(checked, progress=on_progress))
        finally:
            store.close()

    background = threading.Thread(target=launch)
    background.start()
    try:
        assert ready.wait(8)
        assert runner.running is checked and len(runner.progress) == 1
        with pytest.raises(ByteError, match="запущен"):
            runner.run(checked)
        runner.stop()
    finally:
        keep.set()
        background.join(8)
    assert reports[0].state == "cancelled" and len(launcher.calls) == 1
    assert not runner.services.alarms.pending()


def test_study_dependencies_conflict_actual_result_retry_and_privacy(runner, root, launcher, store):
    params = {"subject": root.id}
    plan = runner.prepare(Entry(STUDY, {}), params)
    assert not plan.trustable and plan.runnable
    target = root.path / "Конспект 2026-01-02.md"
    assert str(target) in plan.steps[1].detail
    assert not target.exists()
    with pytest.raises(ByteError):
        runner.run(plan, automatic=True)
    target.write_bytes(b"original")
    report = runner.run(plan)
    assert report.state == "error" and report.outcomes[1].code == "conflict"
    assert launcher.calls == [("open", root.path)]
    check = runner.prepare(Entry(STUDY, {}), params)
    assert not check.runnable and check.steps[1].preview.conflict
    updated = runner.alternative(check, 1)
    report = runner.run(runner.prepare(updated, params))
    actual = root.path / "Конспект 2026-01-02 (2).md"
    assert actual.exists() and target.read_bytes() == b"original"
    assert launcher.calls[-1] == ("open", actual)
    assert report.state == "done"
    before = len(launcher.calls)
    retry = runner.retry(report, 2)
    assert len(retry.steps) == 1 and retry.steps[0].action.target == report.outcomes[1].target
    runner.run(retry)
    assert len(launcher.calls) == before + 1 and launcher.calls[-1] == ("open", actual)
    assert len(runner.services.alarms.pending()) == 1
    log = str([tuple(r) for r in runner.journal.rows()])
    assert "Конспект" not in log and str(root.path) not in log and "note.create" in log


def test_nested_folder_create_document_and_open(runner, root, launcher):
    entry = draft(
        {"op": "folder.create", "folder": "folder.a", "name": "Сессия"},
        {"op": "note.create", "folder": "result.s1", "name": "Тема.json", "template": "empty"},
        {"op": "document.open", "file": "result.s2"},
        bindings={"folder.a": root.id},
    )
    plan = runner.prepare(entry)
    target = root.path / "Сессия" / "Тема.json"
    assert not target.parent.exists() and str(target) in plan.steps[1].detail
    assert runner.run(plan).state == "done" and json.loads(target.read_text(encoding="utf-8")) == {}
    assert launcher.calls == [("open", target)]


def test_revoke_after_preview_and_skip_missing_dependency(runner, store, root, launcher):
    entry = draft(
        {"op": "note.create", "folder": "folder.f", "name": "Новая.md", "on_error": "continue"},
        {"op": "document.open", "file": "result.s1", "on_error": "continue"},
        {"op": "timer.start", "minutes": 1},
        bindings={"folder.f": root.id},
    )
    checked = runner.prepare(entry)
    store.update_root(root.id, Rights())
    report = runner.run(checked)
    assert [r.code for r in report.outcomes] == ["denied", "dependency", "ok"]
    assert not list(root.path.iterdir()) and not launcher.calls


def test_parameters_forms_revision_and_expiry(runner, root, store):
    entry = draft(
        {"op": "note.create", "name": "{title} {when}.md", "folder": "param.f"},
        {"op": "timer.start", "minutes": "param.m"},
        params=[
            {"id": "title", "kind": "text", "label": "Название"},
            {"id": "when", "kind": "date", "label": "Дата", "default": "2026-10-10"},
            {"id": "f", "kind": "folder", "label": "Папка"},
            {"id": "m", "kind": "number", "label": "Минуты"},
        ],
    )
    args = {"title": "Работа", "f": root.id, "m": 40}
    for params in (
        {},
        {**args, "when": "20.12"},
        {**args, "m": "5"},
        {**args, "title": "../outside"},
    ):
        with pytest.raises(ByteError):
            runner.prepare(entry, params)
    assert not runner.prepare(entry, {**args, "m": 181}).runnable
    plan = runner.prepare(entry, args)
    assert plan.steps[0].preview.path.name == "Работа 2026-10-10.md"
    assert plan.steps[1].action.service.value == 40
    runner.prepare(entry, {**args, "m": 20})
    with pytest.raises(ByteError):
        runner.run(plan)
    again = runner.prepare(entry, args)
    runner.clock = lambda: again.expires
    with pytest.raises(ByteError):
        runner.run(again)


def test_revision_saved_target_and_alias_conflicts(runner, store, root):
    entry = draft({"op": "folder.open", "folder": "folder.a"}, bindings={"folder.a": root.id})
    saved = runner.library.save(replace(entry, hotkey="Alt+F9"))
    duplicate = saved.duplicate()
    with pytest.raises(ByteError):
        runner.library.save(replace(duplicate, hotkey="Alt+F9"))
    plan = runner.prepare(saved)
    new = runner.library.save(replace(saved, bindings={}))
    with pytest.raises(ByteError):
        runner.run(plan)
    with pytest.raises(ByteError):
        runner.trust(runner.prepare(new))
    trusted = runner.trust(
        runner.prepare(runner.library.save(replace(new, bindings=saved.bindings)))
    )
    store.update_root(root.id, root.rights, name="Папка")
    assert not runner.library.entry(trusted.scenario.id).trusted


def test_t12_interrupted_recovery_no_replay(runner, store, root, launcher):
    entry = draft(
        {"op": "note.create", "name": "Идеи.md", "folder": "folder.a"},
        {"op": "document.open", "file": "result.s1"},
        bindings={"folder.a": root.id},
    )

    def crash(token, rows):
        raise SystemExit(99)

    with pytest.raises(SystemExit):
        runner.run(runner.prepare(entry), progress=crash)
    assert not launcher.calls and (root.path / "Идеи.md").exists()
    store.close()
    reopened = Store(store.path)
    try:
        j = Journal(reopened)
        assert j.recover() == 1 and j.recover() == 0
        assert [r["state"] for r in j.rows()] == ["done", "skipped"]
        assert {r["run_state"] for r in j.rows()} == {"interrupted"}
        assert len(list(root.path.iterdir())) == 1 and not launcher.calls
    finally:
        reopened.close()


def test_timer_once_cancel_reminder_and_dormant_schedule(store, app_factory):
    now = [datetime(2026, 2, 2, 14).timestamp()]
    alarms = Alarms(store, lambda: now[0])
    for n in (False, 0, 181, -5, 2.1):
        with pytest.raises(ByteError):
            alarms.start(n)
    timer = alarms.start(1)
    assert timer.remaining(now[0]) == "1 мин 00 с"
    alarms.cancel(alarms.start(180).id)
    app = app_factory()
    reminder = alarms.remind("Проверить", now[0] + 120, app)
    assert reminder.app_stamp == app_stamp(app)
    sc = Library(store).save(Entry(REST, {}))
    store.put("scheduling", "1")
    alarms.schedule(sc, now[0] + 60, True)
    now[0] += 60
    assert alarms.tick(resuming=True) == ([timer], [])
    assert alarms.tick() == ([], [])
    first = alarms.schedules()[0]
    assert first.due == daily_after(now[0], now[0])
    now[0] += 60
    assert alarms.tick() == ([reminder], [])
    assert alarms.notification_action(reminder).op == Op.APP
    now[0] = first.due
    assert alarms.tick() == ([], [sc])
    assert alarms.tick() == ([], [])
    alarms.schedule(sc, now[0] + 60, False)
    now[0] += 90
    assert alarms.tick() == ([], []) and not alarms.schedules()[0].enabled
    assert valid_date("2026-02-05 13:15", now[0]) > now[0]
    with pytest.raises(ByteError):
        valid_date("2025-01-01 11:00", now[0])


def test_journal_purge_and_site_target(runner, store, launcher):
    site = Library(store).add_site("Репозиторий проекта", "https://example.org/repo")
    entry = draft({"op": "site.open", "site": "site.a"}, bindings={"site.a": site.id})
    checked = runner.prepare(entry)
    assert not launcher.calls
    runner.run(checked)
    assert launcher.calls == [("browse", site.url)]
    checked = runner.prepare(entry)
    Library(store).remove_site(site.id)
    assert runner.run(checked).state == "error" and len(launcher.calls) == 1
    journal = Journal(store, lambda: datetime.now().timestamp() + timedelta(days=8).total_seconds())
    journal.recover()
    assert not store.db.execute("SELECT id FROM runs").fetchall()
