"""Changing catalogs. Synthetic empty executables are never launched."""

import os
import threading

import pytest

from byte.storage.database import Store
from byte.windows import catalog, catalog_watch


def test_duplicates_and_removed_apps_do_not_reappear(store, tmp_path):
    target = tmp_path / "Инструмент.exe"
    target.touch()
    rows = [[("Первая программа", target, "Меню «Пуск»")], [("Вторая", target, "Реестр")]]
    assert catalog.ingest(store, rows) == 1
    (found,) = store.apps()
    assert found.name == "Первая программа" and not found.approved
    assert catalog.ingest(store, rows) == 0
    store.remove_app(found.id)
    assert store.hidden_apps() == 1
    assert catalog.ingest(store, rows) == 0
    assert store.apps() == []
    reopened = Store(store.path)
    try:
        assert catalog.ingest(reopened, rows) == 0
        reopened.restore_apps()
        assert catalog.ingest(reopened, rows) == 1
        assert not reopened.apps()[0].approved
        reopened.remove_app(reopened.apps()[0].id)
        app = reopened.save_app(catalog.inspect_app(target, approve=True))
        assert reopened.hidden_apps() == 0
        assert app.approved
        assert catalog.ingest(reopened, rows) == 0
        assert reopened.apps() == [app]
    finally:
        reopened.close()


def test_in_progress_scan_cannot_override_user_decisions(store, app_factory, tmp_path):
    actual = app_factory()
    pending = catalog.inspect_app(actual.path, "Заново")
    store.remove_app(actual.id)
    assert not store.register_discovery(pending, lambda: False)
    store.restore_apps()
    assert not store.register_discovery(pending, lambda: True)
    assert not store.apps()
    with pytest.raises(ValueError):
        store.register_discovery(actual, lambda: False)
    user_choice = store.save_app(actual)
    store.bind("редактор", user_choice.id)
    assert not store.register_discovery(pending, lambda: False)
    assert store.app(actual.id).approved and store.aliases()["редактор"] == actual.id
    store.remove_app(actual.id)
    store.reset()
    assert not store.hidden_apps()


def test_watch_cleanup_and_recovery_when_notifications_missing():
    stop = threading.Event()
    opened = []
    closed = []

    def subscribe(stack):
        index = len(opened)
        opened.append(index)
        stack.callback(closed.append, index)
        if not index:
            raise OSError("Unavailable")
        return [lambda: True]

    # The periodic fallback must run even if an entire watch is unavailable.
    def changed():
        if len(opened) == 2:
            stop.set()

    catalog_watch.monitor(stop, changed, subscribe=subscribe, poll=0.001, interval=0.005)
    assert opened == closed == [0, 1]


def test_discovery_never_accepts_missing_or_blocked_targets(store, tmp_path):
    bad = tmp_path / "Setup.exe"
    bad.touch()
    absent = tmp_path / "Ожидается.exe"
    items = [[("Мастер", bad, "Реестр"), ("Название", absent, "Меню «Пуск»")]]
    assert catalog.ingest(store, items) == 0
    absent.touch()
    assert catalog.ingest(store, items) == 1 and not store.apps()[0].approved


@pytest.mark.skipif(os.name != "nt", reason="Windows shell events")
def test_windows_live_shortcut_arrives_after_start(store, tmp_path, monkeypatch):
    import pythoncom
    from win32com.shell import shell

    menu = tmp_path / "Программы"
    menu.mkdir()
    target = tmp_path / "Календарь.exe"
    target.touch()
    monkeypatch.setattr(catalog, "start_folders", lambda: iter((menu,)))
    monkeypatch.setattr(catalog, "registry_views", lambda: ())
    assert catalog.discover(store) == 0
    event = threading.Event()
    stop = threading.Event()
    ready = threading.Event()

    def subscribe(stack):
        handles = catalog_watch.sources(stack)
        if handles:
            ready.set()
        return handles

    worker = threading.Thread(
        target=catalog_watch.monitor,
        args=(stop, event.set),
        kwargs=dict(subscribe=subscribe, poll=0.04),
        daemon=True,
    )
    pythoncom.CoInitialize()
    worker.start()
    try:
        assert ready.wait(5)
        shortcut = pythoncom.CoCreateInstance(
            shell.CLSID_ShellLink, None, pythoncom.CLSCTX_INPROC_SERVER, shell.IID_IShellLink
        )
        shortcut.SetPath(str(target))
        shortcut.QueryInterface(pythoncom.IID_IPersistFile).Save(str(menu / "Календарь.lnk"), 1)
        assert event.wait(5)
        assert catalog.discover(store) == 1
        (new,) = store.apps()
        assert not new.approved and new.path == target
        assert catalog.discover(store) == 0
    finally:
        stop.set()
        worker.join(2)
        pythoncom.CoUninitialize()
    assert not worker.is_alive()
