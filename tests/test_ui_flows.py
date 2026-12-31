"""Real Qt event loop and worker queues. The only external actions are test doubles."""

import time

import pytest
from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QScreen
from PySide6.QtWidgets import QPushButton, QScrollArea

from byte.ai.commands import as_template
from byte.ai.voice import Recording
from byte.core.spec import parse_scenario
from byte.core.templates import STUDY
from byte.core.types import ByteError, Op, Rights
from byte.music.simulator import MemoryVault, Player
from byte.storage.library import Entry, imported
from byte.ui import runtime
from byte.ui.editor import Editor, VerifyDialog
from byte.ui.forms import RootForm
from byte.ui.scenario_forms import StepForm, ValuesDialog
from byte.ui.settings import PAGES, Settings
from byte.ui.theme import apply_theme
from byte.windows.hotkey import MOD_NOREPEAT, ScenarioKeys

ENTER = Qt.Key.Key_Return
CLICK = Qt.MouseButton.LeftButton


def timer_entry(minutes=12):
    return Entry(
        parse_scenario(
            {
                "version": 1,
                "id": "timer",
                "name": "Рабочий блок",
                "phrases": ["мой таймер"],
                "steps": [{"id": "s1", "op": "timer.start", "minutes": minutes, "label": "Задача"}],
            }
        ),
        {},
    )


@pytest.fixture
def session(monkeypatch, qapp, store, launcher, qtbot):
    apply_theme(qapp)
    monkeypatch.setattr(runtime, "discover", lambda *_: 0)
    monkeypatch.setattr(runtime, "WindowsLauncher", lambda: launcher)
    monkeypatch.setattr(runtime.QSystemTrayIcon, "isSystemTrayAvailable", lambda: False)
    store.put("hotkey_off", "1")
    store.put("setup.done", "1")
    original = qapp.quitOnLastWindowClosed()
    client = runtime.Runtime(qapp, store)
    client.runner.services.music.vault = MemoryVault()
    client.start()
    client.clock.stop()
    try:
        yield client
    finally:
        client.close()
        qapp.setQuitOnLastWindowClosed(original)


def submit(qtbot, p, text, mode):
    p.command.setText(text)
    qtbot.keyClick(p.command, ENTER)
    qtbot.waitUntil(lambda: p.mode == mode, timeout=5000)


def test_all_sections_and_companion(session, qtbot, store):
    s = session.settings
    session.open_settings("welcome")
    for key in PAGES:
        s.select(key)
        qtbot.waitUntil(s.stack.currentWidget().isVisible)
        assert not s.stack.currentWidget().grab().isNull()
    assert not session.pet.isVisible()
    s.pet_check.setChecked(True)
    session.pet.status("Проверяю")
    qtbot.waitUntil(session.pet.isVisible)
    qtbot.mouseClick(session.pet, CLICK, pos=session.pet.rect().center())
    qtbot.waitUntil(session.palette.isVisible)
    session.pet.disabled.emit()
    assert store.get("pet") == "0" and not session.pet.isVisible()
    assert not session.palette.mic.isVisible()
    session.open_settings("model")
    s.model_page.voice.setChecked(True)
    s.accept()
    qtbot.waitUntil(session.palette.mic.isVisible)
    session.open_settings("welcome")
    s.test_editor()
    assert session.palette.command.text() == "Открой редактор"


def test_settings_cancel_pending_direct_request(session, qtbot):
    p = session.palette
    triggered = []
    p.flow._job("Проверяю…", lambda _: True, triggered.append)
    assert p.mode == "checking"
    cancelled = p._cancel
    session.open_settings("welcome")
    assert cancelled.is_set()
    assert p.mode == "home" and not p.isVisible()
    qtbot.wait(80)
    assert not triggered


def test_lab_dialog_replaces_original_preview_and_runs_only_approved_version(
    session, qtbot, store, tmp_path, launcher
):
    folder = tmp_path / "Электроника"
    folder.mkdir()
    store.add_root(folder, Rights(True, True, True))
    p = session.palette
    submit(qtbot, p, "Подготовь всё для лабы", "options")
    qtbot.waitUntil(lambda: p.flow.study)
    submit(qtbot, p, "Электроника, четвёртая", "plan")
    first = p.flow.approved
    path = folder / "ЛР4.md"
    assert first.steps[1].preview.path == path and not path.exists()
    submit(qtbot, p, "Вместо 25 поставь 40 и добавь музыку", "plan")
    current = p.flow.approved
    assert current.token != first.token
    assert any(step.step.op == Op.RESUME for step in current.steps)
    with pytest.raises(ByteError):
        session.runner.run(first)
    assert not path.exists() and not launcher.calls
    qtbot.keyClick(p.command, ENTER)
    qtbot.waitUntil(lambda: p.mode == "report", timeout=5000)
    assert p.flow.last_report.state == "partial"
    assert path.is_file() and any(call[1] == path for call in launcher.calls)
    remaining = session.runner.services.alarms.pending()
    assert len(remaining) == 1 and 2370 < remaining[0].due - time.time() <= 2401


def test_import_check_edit_revert_and_double_launch(qtbot, session, store):
    r = session.runner
    entry = imported(timer_entry().scenario.export())
    draft = Editor(session.settings, r, session.jobs, entry)
    qtbot.addWidget(draft)
    draft.show()
    assert draft.shortcut.text() == "" and not entry.trusted
    draft.name.setText("Работа по таймеру")
    draft.favourite.setChecked(True)
    draft.shortcut.setText("Ctrl+Alt+9")
    draft.save()
    saved = draft.saved
    assert saved.revision == 1 and not saved.trusted and saved.favourite
    check = VerifyDialog(session.settings, r, session.jobs, saved, {})
    qtbot.addWidget(check)
    check.show()
    qtbot.waitUntil(lambda: bool(check.plan))
    assert check.plan.runnable and not r.services.alarms.pending()
    check.reject()
    edit = Editor(session.settings, r, session.jobs, saved)
    qtbot.addWidget(edit)
    edit.name.setText("Изменения")
    edit.revert()
    assert edit.name.text() == saved.scenario.name
    assert edit.candidate() == saved
    session.menu_state()
    assert len(session.favourites.actions()) == 1
    session.favourites.actions()[0].trigger()
    p = session.palette
    qtbot.waitUntil(lambda: p.mode == "plan")
    assert not r.services.alarms.pending()
    start = p.findChild(QPushButton, "runPlan")
    assert start.isEnabled()
    start.click()
    qtbot.keyClick(p.command, ENTER)
    qtbot.waitUntil(lambda: p.mode == "report")
    assert len(r.services.alarms.pending()) == 1
    assert store.db.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 1
    assert not r.library.entry(saved.scenario.id).trusted


def test_short_screen_keeps_confirmation_visible(session, qtbot, root, store, monkeypatch):
    # A 1364 × 1024 display at 175%. Test the dialog layout even on a large CI screen.
    bounds = QRect(0, 0, 779, 585)
    monkeypatch.setattr(QScreen, "availableGeometry", lambda screen: bounds)
    dialogs = (
        Editor(session.settings, session.runner, session.jobs, as_template(store, STUDY)),
        RootForm(session.settings, store, root.path, root),
    )
    for window in dialogs:
        qtbot.addWidget(window)
        window.show()
        area = window.findChild(QScrollArea, "dialogFields")
        assert area and area.isVisible()
        assert window.height() <= bounds.height() - 48
        assert window.width() < bounds.width()
        assert area.horizontalScrollBar().maximum() == 0
        corner = window.submit.mapTo(window, window.submit.rect().bottomRight())
        assert window.rect().contains(corner)
        bar = area.verticalScrollBar()
        bar.setValue(bar.maximum())
        assert window.submit.isVisible()
        assert window.submit.mapTo(window, window.submit.rect().bottomRight()) == corner
        window.reject()


def test_narrow_navigation_is_labelled_and_usable(session, qtbot, store, monkeypatch):
    bounds = QRect(0, 0, 682, 512)
    monkeypatch.setattr(QScreen, "availableGeometry", lambda screen: bounds)
    window = Settings(
        store, session.index, session.hotkey, runner=session.runner, jobs=session.jobs
    )
    qtbot.addWidget(window)
    window.show_page("welcome")
    assert window.width() < bounds.width() and window.height() <= bounds.height() - 48
    for index, (caption, _) in enumerate(PAGES.values()):
        nav = window.nav.button(index)
        assert nav.toolTip() == nav.accessibleName() == caption
        nav.click()
        assert nav.isChecked() and window.stack.currentIndex() == index
        area = window.stack.currentWidget()
        qtbot.waitUntil(area.isVisible)
        assert area.horizontalScrollBar().maximum() == 0
    window.reject()


def test_editor_blocks_bindings_and_invalid_dependency(session, qtbot, root, store):
    r = session.runner
    subject = as_template(store, STUDY)
    editor = Editor(session.settings, r, session.jobs, subject)
    qtbot.addWidget(editor)
    editor.show()
    assert editor.steps.count() == 4 and editor.params.count() == 1
    editor.steps.setCurrentRow(2)
    editor.move_step(-1)
    with pytest.raises(ByteError):
        editor.candidate()
    editor.revert()
    assert editor.candidate().scenario == subject.scenario
    values = ValuesDialog(editor, store, subject, {"subject": root.id})
    qtbot.addWidget(values)
    values.collect()
    assert values.values["subject"] == root.id
    action = StepForm(
        editor, store, {"id": "s5", "op": "timer.start"}, {}, [], [], r.services.music
    )
    qtbot.addWidget(action)
    action.show()
    action.fields["minutes"].setText("181")
    action.apply()
    assert action.error.isVisible() and not action.step
    action.fields["minutes"].setText("17")
    action.apply()
    assert action.step["minutes"] == 17
    editor._put_step(action.step)
    assert len(editor.candidate().scenario.steps) == 5
    editor.reject()


def test_timer_alarm_and_separate_click(session, store, app_factory, launcher, qtbot):
    alarms = session.runner.services.alarms
    current = [time.time()]
    alarms.clock = lambda: current[0]
    app = app_factory()
    alarms.start(1, "Разработка")
    alarms.remind("Открыть редактор", current[0] + 61, app)
    session.host.locked.emit()
    current[0] += 62
    session.tick()
    assert not session.notice and len(alarms.pending()) == 2
    session.host.unlocked.emit()
    first = session.notice
    assert first and first.action is None and not alarms.pending()
    session.tick()
    assert not launcher.calls and len(session._notices) == 1
    first.reject()
    qtbot.waitUntil(lambda: session.notice is not None)
    assert not launcher.calls and session.notice.action.isVisible()
    session.notice.action.click()
    qtbot.waitUntil(lambda: len(launcher.calls) == 1)
    assert launcher.calls == [("launch", app.path, None)]
    session.tick()
    assert not session.notice and not session._notices


def test_schedule_requires_opt_in_and_current_trust(session, store, qtbot):
    r = session.runner
    alarms = r.services.alarms
    current = [time.time()]
    alarms.clock = lambda: current[0]
    entry = r.library.save(timer_entry())
    alarms.schedule(entry, current[0] + 1, False)
    current[0] += 1.2
    session.tick()
    assert not session.notice and not alarms.pending()
    store.put("scheduling", "1")
    alarms.schedule(entry, current[0] + 1, False)
    current[0] += 1.2
    session.tick()
    assert session.notice.action and not alarms.pending()
    session.notice.reject()
    entry = r.trust(r.prepare(entry))
    alarms.schedule(entry, current[0] + 1, False)
    session.host.locked.emit()
    current[0] += 1.2
    session.host.unlocked.emit()
    assert not alarms.pending() and not session.notice
    alarms.schedule(entry, current[0] + 1, False)
    current[0] += 1.2
    session.tick()
    qtbot.waitUntil(lambda: session.palette.mode == "report")
    assert len(alarms.pending()) == 1
    session.tick()
    assert len(alarms.pending()) == 1


def test_music_buttons_and_device_change(session, qtbot, launcher):
    hub = session.runner.services.music
    client = Player()
    hub.attach(client)
    session.open_settings("music")
    m = session.settings.music_page
    m.devices()
    qtbot.waitUntil(lambda: not m.locked)
    assert m.device.count() == 2 and not m.actions[Op.NEXT].isEnabled()
    m.pick.click()
    qtbot.waitUntil(lambda: not m.locked)
    assert m.actions[Op.NEXT].isEnabled()
    for op in (Op.PAUSE, Op.PAUSE, Op.RESUME, Op.NEXT):
        m.actions[op].click()
        qtbot.waitUntil(lambda: not m.locked)
    assert [effect[0] for effect in client.controlled] == ["pause", "resume", "next"]
    m.catalog("own")
    qtbot.waitUntil(lambda: not m.locked)
    assert m.items.count() == 2
    text = m.table.toPlainText()
    assert "подтверждено" in text
    assert not any(word in text for word in ("Трек", "Автор", "Телефон", "ПК", client.account))
    client.switch()
    m.command(Op.VOLUME)
    qtbot.waitUntil(lambda: not m.locked)
    assert len(client.controlled) == 3 and not hub.selection("yandex")[0]
    assert not m.actions[Op.NEXT].isEnabled() and not launcher.calls


def test_dictation_correction_and_abort(session, store, qtbot, monkeypatch):
    store.put("voice", "1")
    session.sync()
    p = session.palette

    def capture(self, _):
        assert self._released.wait(timeout=3)
        return "Поставь таймер на 50 минут"

    monkeypatch.setattr(Recording, "capture", capture)
    qtbot.keyPress(p.command, Qt.Key.Key_F4)
    assert p.mode == "listening" and p.flow.recording.held
    qtbot.keyRelease(p.command, Qt.Key.Key_F4)
    qtbot.waitUntil(lambda: p.mode == "dictation")
    assert "50" in p.command.text() and not p.command.isReadOnly()
    submit(qtbot, p, "Поставь таймер на 15 минут", "plan")
    assert not p.runner.services.alarms.pending()
    qtbot.keyClick(p.command, ENTER)
    qtbot.waitUntil(lambda: p.mode == "report")
    assert 870 < p.runner.services.alarms.pending()[0].due - time.time() <= 901
    qtbot.keyPress(p.command, Qt.Key.Key_F4)
    p.hide()
    assert not p.flow.recording
    p.present()
    qtbot.wait(80)
    assert p.mode == "home"


def test_reset_only_within_assistant(session, root, store, qtbot, monkeypatch):
    sample = root.path / "Сохранить.md"
    sample.write_text("личный текст", encoding="utf-8")
    hub = session.runner.services.music
    hub.attach(Player())
    hub.vault.write("yandex", {"example": "fixture"})
    session.runner.library.save(timer_entry())
    store.put("pet", "1")
    session.runner.services.alarms.start(8)
    session.open_settings()
    monkeypatch.setattr("byte.ui.settings.ask", lambda *_: True)
    monkeypatch.setattr(session.host.registration, "supported", False)
    session.settings.confirm_reset()
    qtbot.waitUntil(lambda: not session._resetting)
    assert not store.roots() and not session.runner.library.entries()
    assert not session.runner.services.alarms.pending()
    assert sample.read_text(encoding="utf-8") == "личный текст"
    assert not hub.vault.data and not hub.account("yandex")
    assert not session.pet.isVisible() and not session.notice


def test_scenario_key_diff_does_not_reuse_wm_hotkey():
    class Fake:
        def __init__(self):
            self.keys = {}

        def register(self, n, mods, key):
            if key == ord("Z"):
                return False
            assert mods & MOD_NOREPEAT
            self.keys[n] = key
            return True

        def release(self, n):
            del self.keys[n]

    backend = Fake()
    keys = ScenarioKeys(backend)
    assert keys.sync({"a": "Ctrl+Alt+A", "b": "Ctrl+Alt+Z"}) == ["Ctrl+Alt+Z"]
    old = next(iter(backend.keys))
    assert keys.target(old) == "a"
    assert not keys.sync({"a": "Ctrl+Alt+A"})
    assert keys.target(old) == "a"
    assert not keys.sync({"c": "Ctrl+Alt+A"})
    assert not keys.target(old)
    assert keys.target(next(iter(backend.keys))) == "c"
    keys.close()
    assert not backend.keys


def test_player_selection_keeps_report_and_retries_only_music(session, qtbot):
    from byte.core.templates import REST

    hub = session.runner.services.music
    player = Player()
    hub.attach(player)
    entry = session.runner.library.save(Entry(REST, {}))
    p = session.palette
    session.activate(entry.scenario.id)
    qtbot.waitUntil(lambda: p.mode == "plan")
    qtbot.keyClick(p.command, ENTER)
    qtbot.waitUntil(lambda: p.mode == "report")
    report = p.flow.last_report
    assert report.state == "partial" and len(session.runner.services.alarms.pending()) == 1
    assert not player.controlled
    session.open_settings("music")
    m = session.settings.music_page
    m.devices()
    qtbot.waitUntil(lambda: not m.locked)
    m.pick.click()
    qtbot.waitUntil(lambda: not m.locked)
    session.settings.accept()
    assert p.mode == "report" and p.flow.last_report is report
    p.flow.retry(report, 0)
    qtbot.waitUntil(lambda: p.mode == "plan")
    assert len(p.flow.approved.steps) == 1 and not player.controlled
    qtbot.keyClick(p.command, ENTER)
    qtbot.waitUntil(lambda: p.mode == "report")
    assert p.flow.last_report.state == "done" and player.controlled == [
        ("pause", "desktop", {"paused": True})
    ]
    assert len(session.runner.services.alarms.pending()) == 1


def test_new_player_invalidates_confirmation_then_refreshes_plan(session, qtbot):
    from byte.core.templates import REST

    hub = session.runner.services.music
    player = Player()
    hub.attach(player)
    hub.select("yandex", "desktop")
    entry = session.runner.library.save(Entry(REST, {}))
    p = session.palette
    session.activate(entry.scenario.id)
    qtbot.waitUntil(lambda: p.mode == "plan")
    stale = p.flow.approved
    assert stale.steps[0].action.service.device == "desktop"
    session.open_settings("music")
    player.switch()
    m = session.settings.music_page
    m.devices()
    qtbot.waitUntil(lambda: not m.locked)
    m.pick.click()
    qtbot.waitUntil(lambda: not m.locked)
    assert not p.flow.approved
    with pytest.raises(ByteError):
        session.runner.run(stale)
    session.settings.accept()
    qtbot.waitUntil(lambda: p.mode == "plan")
    assert p.flow.approved is not stale
    assert p.flow.approved.steps[0].action.service.device == "phone"
    assert not player.controlled and not session.runner.services.alarms.pending()


def test_offline_diagnostics_dialog_keeps_current_profile_unchanged(session, root, store, qtbot):
    from byte.ui.options import DiagnosticDialog

    session.open_settings("journal")
    dialog = DiagnosticDialog(session.settings, session.jobs)
    dialog.show()
    assert not dialog.copy.isEnabled()
    qtbot.mouseClick(dialog.run_button, CLICK)
    qtbot.waitUntil(dialog.copy.isEnabled, timeout=15000)
    assert "7 из 7" in dialog.report.toPlainText()
    assert not session.runner.journal.rows()
    assert store.roots() == [root] and not list(root.path.iterdir())
    dialog.reject()
    assert dialog.cancel.is_set()


@pytest.mark.parametrize("recognized", ["… открой редактор", "Открой редактор"])
def test_voice_missing_negation_never_executes_on_parse(
    session, store, qtbot, monkeypatch, app_factory, launcher, recognized
):
    store.bind("редактор", app_factory().id)
    store.put("voice", "1")
    session.sync()
    p = session.palette

    def capture(self, _transcriber):
        assert self._released.wait(timeout=5)
        return recognized

    monkeypatch.setattr(Recording, "capture", capture)
    qtbot.keyPress(p.command, Qt.Key.Key_F4)
    assert p.voice_limit.isActive()
    # The user also held Shift when releasing F4. Capture must still end.
    qtbot.keyRelease(p.command, Qt.Key.Key_F4, modifier=Qt.KeyboardModifier.ShiftModifier)
    assert not p.voice_limit.isActive()
    qtbot.waitUntil(lambda: p.mode == "dictation")
    assert not launcher.calls
    qtbot.keyClick(p.command, ENTER)
    if "…" in recognized:
        qtbot.waitUntil(lambda: p.mode == "dictation" and p.primary is None)
        assert not p.flow.approved
    else:
        qtbot.waitUntil(lambda: p.mode == "plan")
        assert p.flow.approved.steps[0].action.op == Op.APP
    assert not launcher.calls
    p.command.setText("Не открывай редактор")
    qtbot.keyClick(p.command, ENTER)
    qtbot.waitUntil(lambda: p.mode not in {"loading", "checking", "waiting"})
    assert not launcher.calls and not p.flow.approved


def test_live_app_event_updates_query_without_running(
    session, qtbot, tmp_path, launcher, monkeypatch
):
    from byte.windows.catalog import ingest

    p = session.palette
    settings = session.settings
    qtbot.waitUntil(lambda: not session._scan_running)
    session.catalog_delay.setInterval(30)
    path = tmp_path / "Планер.exe"
    path.touch()
    calls = []

    def scan(store, cancelled):
        calls.append(1)
        return ingest(store, [[("Планер", path, "Меню «Пуск»")]], cancelled)

    monkeypatch.setattr(runtime, "discover", scan)
    p.command.setText("Запусти планер")
    qtbot.waitUntil(lambda: p.mode == "suggestions")
    assert not p.view.items
    for _ in range(8):
        session.catalogue_changed.emit()
    qtbot.waitUntil(lambda: p.mode == "suggestions" and bool(p.view.items))
    assert len(calls) == 1 and settings.apps.count() == 1 and not launcher.calls
    assert not p.view.items[0].plan.app.approved
    qtbot.keyClick(p.command, ENTER)
    assert p.mode == "approval" and not launcher.calls
    settings.monitor_apps.setChecked(False)
    session.catalogue_changed.emit()
    assert not session.catalog_delay.isActive()
    settings.monitor_apps.setChecked(True)
    qtbot.waitUntil(lambda: len(calls) == 2 and not session._scan_running)
    assert p.mode == "approval" and not launcher.calls


def test_changes_during_scan_run_one_followup(session, qtbot, monkeypatch):
    import threading

    enter = threading.Event()
    resume = threading.Event()
    calls = []

    def slow(*args):
        calls.append(1)
        if len(calls) == 1:
            enter.set()
            assert resume.wait(4)
        return 0

    qtbot.waitUntil(lambda: not session._scan_running)
    monkeypatch.setattr(runtime, "discover", slow)
    session.scan_apps()
    try:
        qtbot.waitUntil(enter.is_set)
        for _ in range(6):
            session.scan_apps()
        assert len(calls) == 1
    finally:
        resume.set()
    qtbot.waitUntil(lambda: len(calls) == 2 and not session._scan_running)
    assert session.settings.scan_button.isEnabled()
