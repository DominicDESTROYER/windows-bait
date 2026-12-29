import os
import threading
import time
from datetime import date, datetime

import pytest

from byte.ai.rules import Planner
from byte.core.types import ByteError, Rights
from byte.search.indexer import IndexService, scan
from byte.search.query import parse_query, search


def names(store, text, **kwargs):
    query = parse_query(text, store.roots(), **kwargs)
    return [h.ref.name for h in search(store, query)]


def test_initial_empty_and_explicit_roots(tmp_path, store):
    (tmp_path / "secret.pdf").touch()
    assert not store.roots() and not Planner(store).suggest("Найди PDF").items
    allowed = tmp_path / "visible"
    allowed.mkdir()
    folder = store.add_root(allowed, Rights(False, True, True))
    assert not scan(store, folder) and not names(store, "secret")
    assert store.states()[0].state == "off"


def test_exclusions_and_names_only(store, root):
    root = store.update_root(root.id, root.rights, excludes=("архив", "*.bak"))
    for name in (".git", ".hidden", "__pycache__", "node_modules", ".venv", "venv", "Архив"):
        path = root.path / name
        path.mkdir()
        (path / "private.txt").touch()
    for name in ("notes.bak", "~$plan.docx", "part.tmp", ".env", "download.crdownload"):
        (root.path / name).touch()
    (root.path / "Цель.md").write_text("private", encoding="utf-8")
    assert scan(store, root)
    assert store.states()[0].count == 1
    assert names(store, "private") == []
    assert names(store, "Цель") == ["Цель.md"]


def test_week_filters_and_yo_synonyms(store, root, tmp_path):
    other = tmp_path / "Институт"
    other.mkdir()
    extra = store.add_root(other)
    for folder in (root.path, other):
        for i, (day, ext) in enumerate(
            [(20, "pdf"), (21, "pdf"), (27, "pdf"), (26, "md"), (28, "pdf")]
        ):
            doc = folder / f"Дискретная математика {i}.{ext}"
            doc.touch()
            stamp = datetime(2026, 12, day, 0).timestamp()
            os.utime(doc, (stamp, stamp))
    scan(store, root)
    scan(store, extra)
    query = parse_query(
        "PDF по дискретке за прошлую неделю в Учебе", store.roots(), today=date(2026, 12, 29)
    )
    assert query.root_ids == (root.id,)
    assert query.extension == ".pdf"
    assert [h.ref.name for h in search(store, query)] == [
        "Дискретная математика 1.pdf",
        "Дискретная математика 2.pdf",
    ]


def test_exact_order_words_and_fuzzy(store, root):
    for name in ("Отчёт весна.md", "Весна отчёт итог.pdf", "Акт.txt", "Библиотека.docx"):
        (root.path / name).touch()
    scan(store, root)
    assert names(store, "  ОТЧЕТ  Весна ") == ["Отчёт весна.md", "Весна отчёт итог.pdf"]
    assert names(store, "весна итог") == ["Весна отчёт итог.pdf"]
    close = Planner(store).suggest("Открой Библиотка")
    assert close.choose and close.items[0].source == "Похоже"


def test_ties_new_search_and_stable_order(store, root):
    for i in [3, 5, 2, 1, 0, 4]:
        doc = root.path / f"Лаба {i}.pdf"
        doc.touch()
        os.utime(doc, (1700000000, 1700000000))
    assert scan(store, root)
    view = Planner(store).suggest("Открой последнюю лабу")
    assert view.choose and [r.name for r in view.refs] == [f"Лаба {i}.pdf" for i in range(5)]
    with pytest.raises(ByteError) as err:
        parse_query("последний открытый через Байта", [root])
    assert err.value.code == "history"


def test_only_unique_exact_or_strict_latest_can_open_directly(store, root):
    for i, name in enumerate(("Отчёт.pdf", "Отчёт 2.pdf", "Отчёт 3.docx")):
        doc = root.path / name
        doc.touch()
        stamp = 1700000000 + i * 3600
        os.utime(doc, (stamp, stamp))
    scan(store, root)
    planner = Planner(store)
    exact = planner.suggest("Открой Отчёт")
    assert exact.refs[0].name == "Отчёт.pdf" and not exact.choose
    assert planner.suggest("Найди Отчёт").choose
    assert planner.suggest("Открой последний отчёт").choose
    latest = planner.suggest("Открой последний отчёт PDF")
    assert latest.refs[0].name == "Отчёт 2.pdf" and not latest.choose
    assert planner.suggest("Найди последний отчёт PDF").choose
    assert planner.suggest("Открой последние отчёты PDF").choose
    os.utime(root.path / "Отчёт.pdf", (1700003600, 1700003600))
    (root.path / "Отчёт.md").touch()
    scan(store, root)
    assert planner.suggest("Открой Отчёт").choose
    assert planner.suggest("Открой последний отчёт PDF").choose


def test_batch_sizes_and_cancelled_workers(store, root, monkeypatch):
    sizes = []
    original = store.batch

    def observe(root, generation, entries):
        sizes.append(len(entries))
        return original(root, generation, entries)

    for i in range(1001):
        (root.path / f"{i}.txt").touch()
    monkeypatch.setattr(store, "batch", observe)
    assert scan(store, root)
    assert sizes == [500, 500, 1]
    stale = store.start_scan(root)
    fresh = store.start_scan(root)
    assert not original(root, stale, [])
    assert not store.finish_scan(root, stale, "ready")
    assert store.finish_scan(root, fresh, "pending")
    assert store.states()[0].count == 1001
    assert not scan(store, root, lambda: True)
    assert store.states()[0].count == 1001


def test_revoke_with_worker_in_flight(store, root, monkeypatch):
    started = threading.Event()
    release = threading.Event()
    original = store.batch
    (root.path / "в процессе.pdf").touch()

    def hold(*args):
        started.set()
        release.wait(5)
        return original(*args)

    monkeypatch.setattr(store, "batch", hold)
    worker = threading.Thread(target=scan, args=(store, root))
    worker.start()
    try:
        assert started.wait(3)
        store.update_root(root.id, Rights(False, True, False))
    finally:
        release.set()
        worker.join(timeout=3)
    assert not worker.is_alive()
    assert not store.db.execute("SELECT * FROM files").fetchall()
    assert store.states()[0].state == "off"


def test_unavailable_root_keeps_index_but_is_not_returned(store, root, tmp_path):
    (root.path / "Смета.xlsx").touch()
    scan(store, root)
    away = tmp_path / "Отсоединён"
    root.path.rename(away)
    assert not scan(store, root)
    assert store.states()[0].state == "offline" and store.states()[0].count == 1
    assert not names(store, "Смета")
    away.rename(root.path)
    assert scan(store, root)
    assert names(store, "Смета") == ["Смета.xlsx"]


def test_failed_batch_reports_stale_state_and_recovers(store, root, monkeypatch):
    (root.path / "Лекция.pdf").touch()
    assert scan(store, root)
    states = []

    def fail(*args):
        raise RuntimeError("sensitive diagnostic")

    with monkeypatch.context() as local:
        local.setattr(store, "batch", fail)
        with pytest.raises(RuntimeError):
            scan(store, root, started=lambda: states.append(store.states()[0].state))
    state = store.states()[0]
    assert states == ["scanning"] and state.state == "stale"
    assert "sensitive" not in state.detail and "Сбой" in state.detail
    assert Planner(store).suggest("Открой Лекция.pdf").choose
    assert scan(store, root)
    assert store.states()[0].state == "ready" and not store.states()[0].detail


def test_background_reconciliation_pause_resume(store, root):
    changed = threading.Event()
    service = IndexService(store, changed.set, interval=0.15, fallback=0.10, poll=0.02)

    def await_names(expected):
        end = time.monotonic() + 4
        while time.monotonic() < end:
            if names(store, ".txt") == expected:
                return
            changed.wait(0.1)
            changed.clear()
        pytest.fail(f"Timeout waiting for {expected}")

    service.start()
    try:
        assert changed.wait(2)
        original = root.path / "Один.txt"
        original.touch()
        await_names(["Один.txt"])
        renamed = root.path / "Два.txt"
        original.rename(renamed)
        await_names(["Два.txt"])
        service.pause(True)
        store.clear_index()
        assert not names(store, "Два")
        service.pause(False)
        await_names(["Два.txt"])
        renamed.unlink()
        await_names([])
    finally:
        service.close()
