"""Exercise real Qt events and worker callbacks with fake launches."""

import threading

import pytest
from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import QApplication, QPlainTextEdit, QPushButton

from byte.core.types import Rights, Template
from byte.search.indexer import IndexService, scan
from byte.ui.forms import CreateForm, RootForm
from byte.ui.jobs import Jobs
from byte.ui.palette import Palette
from byte.ui.settings import Settings
from byte.ui.theme import apply_theme
from byte.windows.hotkey import Hotkey

ENTER, DOWN = Qt.Key.Key_Return, Qt.Key.Key_Down
CLICK = Qt.MouseButton.LeftButton


@pytest.fixture
def palette(store, executor, qapp, qtbot):
    apply_theme(qapp)
    jobs = Jobs(store.close)
    w = Palette(store, executor, jobs)
    qtbot.addWidget(w)
    w.present()
    qtbot.waitUntil(w.isVisible)
    yield w
    qapp.removeEventFilter(w)
    w._invalidate()
    jobs.close()
    w.hide()


def submit(qtbot, palette, text, mode):
    palette.command.setText(text)
    qtbot.keyClick(palette.command, ENTER)
    qtbot.waitUntil(lambda: palette.mode == mode, timeout=3000)


def test_preview_needs_new_enter_and_esc_cancels(qtbot, root, palette, launcher):
    assert palette.width() <= 720 and len(palette.rows) == 5
    submit(qtbot, palette, "Создай заметку Идеи и открой её", "preview")
    preview = palette.preview
    assert not preview.path.exists()
    repeat = QKeyEvent(QEvent.Type.KeyPress, ENTER, Qt.KeyboardModifier.NoModifier, "", True, 2)
    QApplication.sendEvent(palette.command, repeat)
    assert palette.mode == "preview"
    primary = palette.findChild(QPushButton, "confirm")
    qtbot.waitUntil(lambda: primary.isVisible() and palette.area.verticalScrollBar().maximum() == 0)
    assert not preview.path.exists()
    qtbot.keyClick(palette.command, Qt.Key.Key_Escape)
    qtbot.waitUntil(lambda: palette.mode == "suggestions")
    assert not launcher.calls and not preview.path.exists()
    qtbot.keyClick(palette.command, ENTER)
    qtbot.waitUntil(lambda: palette.mode == "preview")
    qtbot.keyClick(palette.command, ENTER)
    qtbot.waitUntil(lambda: palette.mode == "result")
    assert launcher.calls == [("open", preview.path)]
    assert preview.path.read_bytes() == preview.content


def test_conflict_requires_preview_of_new_target(qtbot, root, palette, launcher):
    old = root.path / "Идеи.md"
    old.write_bytes(b"old")
    submit(qtbot, palette, "Создай заметку Идеи и открой", "preview")
    assert palette.preview.conflict
    qtbot.keyClick(palette.command, ENTER)
    qtbot.waitUntil(lambda: palette.mode == "preview" and palette.preview.conflict is None)
    assert palette.preview.path.name == "Идеи (2).md" and not palette.preview.path.exists()
    assert not launcher.calls
    qtbot.keyClick(palette.command, ENTER)
    qtbot.waitUntil(lambda: palette.mode == "result")
    assert old.read_bytes() == b"old"
    assert launcher.calls == [("open", root.path / "Идеи (2).md")]


def test_two_studios_keyboard_choice(qtbot, store, app_factory, palette, launcher):
    code = app_factory()
    app_factory("devenv.exe", "Visual Studio")
    palette.command.setText("Запусти студию")
    qtbot.waitUntil(lambda: palette.mode == "suggestions")
    assert len(palette.rows) == 2 and palette.selected == -1
    qtbot.keyClick(palette.command, ENTER)
    assert not launcher.calls and palette.selected == 0
    qtbot.keyClick(palette.command, DOWN)
    assert palette.selected == 1
    palette.remember.setChecked(True)
    qtbot.keyClick(palette.command, ENTER)
    qtbot.waitUntil(lambda: palette.mode == "result")
    assert launcher.calls == [("launch", code.path, None)]
    assert store.aliases()["студия"] == code.id


def test_find_only_and_explorer_button(qtbot, store, root, palette, launcher):
    for i in range(10):
        (root.path / f"отчёт {i}.pdf").touch()
    scan(store, root)
    submit(qtbot, palette, "Найди PDF", "suggestions")
    assert not launcher.calls and len(palette.rows) == 5
    button = palette.rows[1].reveal_button
    qtbot.waitUntil(button.isVisible)
    qtbot.mouseClick(button, CLICK)
    qtbot.waitUntil(lambda: palette.mode == "result")
    assert launcher.calls == [("reveal", root.path / "отчёт 1.pdf")]
    submit(qtbot, palette, "Открой третий", "result")
    qtbot.waitUntil(lambda: len(launcher.calls) == 2)
    assert launcher.calls[-1] == ("open", root.path / "отчёт 2.pdf")


def test_late_query_cannot_replace_active_one(qtbot, palette, monkeypatch, app_factory, launcher):
    real = palette.planner.suggest
    entered, finish = threading.Event(), threading.Event()
    app_factory()

    def delayed(raw, context, **kwargs):
        if raw == "Открой код":
            entered.set()
            finish.wait(3)
        return real(raw, context)

    monkeypatch.setattr(palette.planner, "suggest", delayed)
    palette.command.setText("Открой код")
    qtbot.keyClick(palette.command, ENTER)
    qtbot.waitUntil(entered.is_set)
    palette.command.setText("Не открывай код")
    qtbot.waitUntil(lambda: palette.mode == "suggestions")
    finish.set()
    qtbot.waitUntil(lambda: not palette.jobs._handlers)
    assert palette.rows == [] and not launcher.calls


def test_slowly_typed_ordinal_preserves_previous_order(qtbot, store, root, palette, launcher):
    for name in ("А.pdf", "Б.pdf", "В.pdf", "Один.txt", "Орех.md", "Осень.txt"):
        (root.path / name).touch()
    scan(store, root)
    submit(qtbot, palette, "Найди PDF", "suggestions")
    shown = palette.view.refs
    assert shown[1].name == "Б.pdf"
    for part in ("О", "Откр", "Открой", "Открой вто", "Открой второй"):
        palette.command.setText(part)
        qtbot.waitUntil(lambda: palette.mode == "suggestions")
        if part == "О":
            assert palette.view.refs != shown
    assert palette.view.refs == (shown[1],)
    qtbot.keyClick(palette.command, ENTER)
    qtbot.waitUntil(lambda: palette.mode == "result")
    assert palette.memory.snapshot().shown == shown
    assert launcher.calls == [("open", root.path / "Б.pdf")]
    submit(qtbot, palette, "Покажи его в папке", "result")
    assert launcher.calls[-1] == ("reveal", root.path / "Б.pdf")


def test_new_empty_search_and_clear_action_reset_context(qtbot, store, root, palette, launcher):
    for name in ("Один.pdf", "Два.pdf", "Очистить контекст.txt"):
        (root.path / name).touch()
    scan(store, root)
    for query in ("Найди марсианина", "Очистить контекст"):
        submit(qtbot, palette, "Найди PDF", "suggestions")
        assert len(palette.memory.snapshot().shown) == 2
        submit(qtbot, palette, query, "home" if query.startswith("Очистить") else "suggestions")
        assert not palette.memory.snapshot().shown
        submit(qtbot, palette, "Открой первый", "suggestions")
        assert not palette.rows and not launcher.calls


def test_arrow_selection_can_be_revealed_by_pronoun(qtbot, store, root, palette, launcher):
    for name in ("А.pdf", "Б.pdf"):
        (root.path / name).touch()
    scan(store, root)
    submit(qtbot, palette, "Найди PDF", "suggestions")
    qtbot.keyClick(palette.command, DOWN)
    submit(qtbot, palette, "Покажи его в папке", "result")
    assert launcher.calls == [("reveal", root.path / "Б.pdf")]


def test_initial_scan_refreshes_only_an_empty_waiting_query(qtbot, store, root, palette, launcher):
    (root.path / "Доклад.pdf").touch()
    submit(qtbot, palette, "Открой Доклад.pdf", "suggestions")
    assert palette.view.action == "refresh"
    scan(store, root)
    palette.index_updated()
    qtbot.waitUntil(lambda: len(palette.rows) == 1 and palette.mode == "suggestions")
    assert not launcher.calls
    before = palette.view
    (root.path / "Копия Доклад.pdf").touch()
    scan(store, root)
    palette.index_updated()
    assert palette.view is before and not launcher.calls


def test_retry_after_rename_repeats_search_without_opening(qtbot, store, root, palette, launcher):
    for name in ("А.pdf", "Б.pdf"):
        (root.path / name).touch()
    scan(store, root)
    submit(qtbot, palette, "Найди PDF", "suggestions")
    (root.path / "Б.pdf").rename(root.path / "В.pdf")
    submit(qtbot, palette, "Открой второй", "error")
    scan(store, root)
    qtbot.keyClick(palette.command, ENTER)
    qtbot.waitUntil(lambda: palette.mode == "suggestions")
    assert palette.command.text() == "Найди PDF"
    assert [r.name for r in palette.view.refs] == ["А.pdf", "В.pdf"]
    assert not launcher.calls


def test_last_project_opened_in_explorer_is_used_for_note(qtbot, store, root, palette, launcher):
    for name in ("Атлас", "Мир"):
        folder = root.path / name
        folder.mkdir()
        store.save_project(name, root.id, folder, None)
    submit(qtbot, palette, "Открой проект Мир", "result")
    submit(qtbot, palette, "Создай в проекте заметку Идеи", "preview")
    assert palette.preview.path == root.path / "Мир" / "Идеи.md"
    assert launcher.calls == [("open", root.path / "Мир")]


def test_approval_is_bound_to_discovered_target(qtbot, palette, launcher, app_factory, store):
    app = app_factory(approved=False)
    submit(qtbot, palette, "Открой код", "approval")
    assert not launcher.calls
    app.path.write_bytes(b"changed")
    qtbot.keyClick(palette.command, ENTER)
    qtbot.waitUntil(lambda: palette.mode == "error")
    assert not store.app(app.id).approved and not launcher.calls


def test_form_is_not_confirmation(qtbot, store, root, palette):
    form = CreateForm(palette, store)
    qtbot.addWidget(form)
    form.show()
    form.name.setText("Тест")
    form.format.setCurrentIndex(1)
    form.template.setCurrentText(Template.TEXT.value)
    form.text.setPlainText("текст из формы")
    qtbot.mouseClick(form.submit, CLICK)
    assert form.plan.creation.name == "Тест.txt"
    assert not (root.path / "Тест.txt").exists()
    palette.perform(form.plan)
    qtbot.waitUntil(lambda: palette.mode == "preview")
    assert palette.preview.content == "текст из формы".encode()
    assert not palette.preview.path.exists()
    assert any(
        box.toPlainText() == "текст из формы" for box in palette.findChildren(QPlainTextEdit)
    )


def test_root_form_default_rights_and_edit(qtbot, store, tmp_path, palette):
    folder = tmp_path / "Лекции"
    folder.mkdir()
    new = RootForm(palette, store, folder)
    qtbot.addWidget(new)
    new.show()
    assert not new.create.isChecked() and not new.default.isEnabled()
    new.save()
    root = store.root(new.saved_id)
    assert root.rights == Rights()
    edit = RootForm(palette, store, folder, root)
    qtbot.addWidget(edit)
    edit.create.setChecked(True)
    edit.default.setChecked(True)
    edit.save()
    assert store.root(root.id).rights.create and store.get("notes") == root.id


def test_settings_pages_have_bound_items(qtbot, store, root, app_factory, palette):
    code = app_factory()
    store.save_project("Тест", root.id, root.path, code.id)
    settings = Settings(store, IndexService(store), Hotkey(None))
    qtbot.addWidget(settings)
    settings.show_page()
    assert settings.roots.count() == settings.apps.count() == settings.projects.count() == 1
    for page in ("apps", "projects", "settings", "roots"):
        settings.select(page)
        assert not settings.stack.currentWidget().grab().isNull()
    settings.toggle_pause()
    assert store.get("paused") == "1"
    settings.toggle_pause()
    assert store.get("paused") == "0"


def test_settings_closing_emits_navigation_signal(qtbot, store, palette):
    settings = Settings(store, IndexService(store), Hotkey(None))
    qtbot.addWidget(settings)
    settings.show_page("apps")
    qtbot.waitUntil(settings.isVisible)
    with qtbot.waitSignal(settings.finished, timeout=1000):
        qtbot.keyClick(settings, Qt.Key.Key_Escape)
    assert not settings.isVisible()


def test_runtime_tray_pause_revoke_and_session_lock(
    qtbot, qapp, store, root, launcher, monkeypatch
):
    from byte.ui import runtime

    monkeypatch.setattr(runtime, "discover", lambda *args: 0)
    monkeypatch.setattr(runtime, "WindowsLauncher", lambda: launcher)
    monkeypatch.setattr(runtime.QSystemTrayIcon, "isSystemTrayAvailable", lambda: False)
    monkeypatch.setattr("byte.ui.settings.ask", lambda *args: True)
    store.put("hotkey_off", "1")
    (root.path / "Лекция.pdf").touch()
    original_quit = qapp.quitOnLastWindowClosed()
    session = runtime.Runtime(qapp, store)
    try:
        session.start()
        qtbot.waitUntil(lambda: store.states()[0].state == "ready")
        session.palette.hide()
        session.open_action.trigger()
        qtbot.waitUntil(session.palette.isVisible)
        session.pause_action.trigger()
        assert session.index.paused and "Продолжить" in session.pause_action.text()
        session.pause_action.trigger()
        assert not session.index.paused and "Приостановить" in session.pause_action.text()
        submit(qtbot, session.palette, "Найди PDF", "suggestions")
        assert session.palette.memory.snapshot().shown
        session.host.locked.emit()
        assert not session.palette.memory.snapshot().shown
        session.host.unlocked.emit()
        submit(qtbot, session.palette, "Создай заметку План", "preview")
        old = session.palette.preview
        qtbot.mouseClick(session.palette.gear, CLICK)
        qtbot.waitUntil(session.settings.isVisible)
        qtbot.mouseClick(session.settings.revoke_button, CLICK)
        assert not store.roots() and session.settings.root_empty.isVisible()
        assert (
            not session.settings.roots.isVisible() and not session.settings.root_actions.isVisible()
        )
        session.settings.accept()
        qtbot.waitUntil(session.palette.isVisible)
        assert session.palette.mode == "home" and not old.path.exists()
        assert store.db.execute("SELECT COUNT(*) FROM files").fetchone()[0] == 0
        assert not launcher.calls
    finally:
        session.close()
        qapp.setQuitOnLastWindowClosed(original_quit)
        session.deleteLater()
    assert not session.index._thread.is_alive()
