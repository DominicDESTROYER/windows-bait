"""Tray lifecycle, single-instance activation and Win32 message delivery."""

import hashlib
import os
import sqlite3
import threading
import time
from collections import deque
from contextlib import suppress
from pathlib import Path

from PySide6.QtCore import QCoreApplication, QLockFile, QObject, QTimer, Signal
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon, QWidget

from byte.core.executor import Executor
from byte.core.types import ByteError
from byte.music.provider import NAMES
from byte.search.indexer import IndexService
from byte.storage.database import Store
from byte.ui.jobs import Jobs
from byte.ui.overlay import Companion, Notice
from byte.ui.palette import Palette
from byte.ui.settings import Settings
from byte.ui.theme import app_icon, icon
from byte.windows.catalog import discover
from byte.windows.catalog_watch import CatalogMonitor
from byte.windows.hotkey import (
    WM_HOTKEY,
    WM_WTSSESSION_CHANGE,
    WTS_SESSION_LOCK,
    Hotkey,
    ScenarioKeys,
    WindowsRegistration,
)
from byte.windows.launcher import WindowsLauncher


class Instance(QObject):
    """Only 'show the palette' can cross this local boundary. No command data is read."""

    activated = Signal()

    def __init__(self, base: Path):
        super().__init__()
        base.mkdir(parents=True, exist_ok=True)
        self.lock = QLockFile(str(base / "instance.lock"))
        self.lock.setStaleLockTime(0)
        self.name = "ByteAssistant-" + hashlib.sha256(str(base).encode()).hexdigest()[:20]
        self.server = QLocalServer(self)
        self.server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
        self.server.newConnection.connect(self._receive)

    def acquire(self) -> bool:
        if not self.lock.tryLock(0):
            if self.lock.error() != QLockFile.LockError.LockFailedError:
                raise ByteError("lock", "Не удалось создать файл блокировки в папке приложения.")
            client = QLocalSocket()
            client.connectToServer(self.name)
            client.waitForConnected(600)
            client.disconnectFromServer()
            return False
        if os.name != "nt":
            QLocalServer.removeServer(self.name)
        if not self.server.listen(self.name):
            self.lock.unlock()
            raise ByteError("ipc", "Не удалось создать локальный канал для панели.")
        return True

    def _receive(self):
        while self.server.hasPendingConnections():
            client = self.server.nextPendingConnection()
            client.disconnectFromServer()
            client.deleteLater()
        self.activated.emit()

    def close(self):
        self.server.close()
        if self.lock.isLocked():
            self.lock.unlock()


class NativeHost(QWidget):
    """An invisible, stable HWND survives hiding, resizing and moving the palette."""

    activated = Signal()
    locked = Signal()
    unlocked = Signal()
    scenario = Signal(str)
    resumed = Signal()

    def __init__(self):
        super().__init__()
        self.registration = WindowsRegistration(int(self.winId()))
        self.hotkey = Hotkey(self.registration)
        self.shortcuts = ScenarioKeys(self.registration)

    def nativeEvent(self, event_type, message):
        if os.name == "nt" and hasattr(self, "hotkey"):
            from ctypes.wintypes import MSG

            msg = MSG.from_address(int(message))
            if msg.message == WM_HOTKEY:
                if self.hotkey.active and msg.wParam == self.hotkey.key_id:
                    self.activated.emit()
                    return True, 0
                if key := self.shortcuts.target(msg.wParam):
                    self.scenario.emit(key)
                    return True, 0
            if msg.message == WM_WTSSESSION_CHANGE:
                if msg.wParam == WTS_SESSION_LOCK:
                    self.locked.emit()
                elif msg.wParam == 8:  # WTS_SESSION_UNLOCK
                    self.unlocked.emit()
            if msg.message == 0x218 and msg.wParam in (7, 18):  # WM_POWERBROADCAST resume
                self.resumed.emit()
        return super().nativeEvent(event_type, message)

    def release(self):
        self.hotkey.disable()
        self.shortcuts.close()
        self.registration.close()


class Runtime(QObject):
    catalogue_changed = Signal()

    def __init__(self, app: QApplication, store: Store):
        super().__init__(app)
        self.app, self.store = app, store
        app.setQuitOnLastWindowClosed(False)
        self._stop = threading.Event()
        self._scan_cancel = threading.Event()
        self._scan_running = self._scan_again = False
        self.catalog_monitor = CatalogMonitor(self.catalogue_changed.emit)
        self.catalog_delay = QTimer(self)
        self.catalog_delay.setSingleShot(True)
        self.catalog_delay.setInterval(1100)
        self.catalog_delay.timeout.connect(self._auto_scan)
        self.catalogue_changed.connect(self._catalog_event)
        self._locked = self._resetting = False
        self._refresh_player_plan = False
        self._last_tick = 0.0
        self._notices = deque()
        self.notice = None
        self._key_failures = ()
        self.jobs = Jobs(store.close)
        self.index = IndexService(store, self.jobs.indexed.emit)
        self.host = NativeHost()
        self.hotkey = self.host.hotkey
        self.executor = Executor(store, WindowsLauncher())
        self.has_tray = QSystemTrayIcon.isSystemTrayAvailable()
        self.palette = Palette(store, self.executor, self.jobs, tray=self.has_tray)
        self.runner = self.palette.runner
        self.settings = Settings(store, self.index, self.hotkey, runner=self.runner, jobs=self.jobs)
        self.pet = Companion(store)
        self.pet.clicked.connect(self.show_palette)
        self.pet.disabled.connect(lambda: self.settings.toggle_pet(False))
        self.clock = QTimer(self)
        self.clock.setInterval(1000)
        self.clock.timeout.connect(self.tick)
        self.host.activated.connect(self.show_palette)
        self.host.locked.connect(self.locked)
        self.host.unlocked.connect(self.unlock)
        self.host.resumed.connect(self.resume)
        self.host.scenario.connect(self.activate)
        self.palette.settings_requested.connect(self.open_settings)
        self.palette.refresh_requested.connect(self.index.refresh)
        self.palette.quit_requested.connect(self.quit)
        self.palette.flow.status.connect(self.pet.status)
        self.palette.flow.trial.connect(self.settings.music_page.trial)
        self.palette.flow.changed.connect(self.sync)
        self.settings.quit_requested.connect(self.quit)
        self.settings.changed.connect(self.changed)
        self.settings.request.connect(self.palette.perform)
        self.settings.scenario.connect(self.palette.flow.scenario)
        self.settings.music_item.connect(self.palette.flow.item)
        self.settings.player_changed.connect(self.player_changed)
        self.settings.command.connect(self.palette.flow.dispatch)
        self.settings.prefill.connect(self.palette.prefill)
        self.settings.reset_requested.connect(self.reset_data)
        self.settings.finished.connect(self._settings_closed)
        self.settings.discover.connect(self.scan_apps)
        self.settings.watch_apps.connect(self._watch_apps)
        self.settings.shortcut.connect(self.sync)
        self.jobs.indexed.connect(self._indexed)
        self._tray()
        app.aboutToQuit.connect(self.close)

    def _tray(self):
        self.tray = QSystemTrayIcon(app_icon(), self)
        self.menu = QMenu()
        self.open_action = self.menu.addAction(icon("search"), "Открыть команду", self.show_palette)
        self.favourites = self.menu.addMenu(icon("star"), "Избранное")
        self.menu.addAction(icon("scenarios"), "Сценарии", lambda: self.open_settings("scenarios"))
        self.stop_action = self.menu.addAction(
            icon("stop"), "Остановить сценарий", self.runner.stop
        )
        self.menu.aboutToShow.connect(self.menu_state)
        self.menu.addSeparator()
        self.pet_action = self.menu.addAction(icon("cat"), "Байт поверх окон")
        self.pet_action.setCheckable(True)
        self.pet_action.triggered.connect(self.settings.toggle_pet)
        self.pause_action = self.menu.addAction(
            icon("pause"), "Приостановить индексирование", self.settings.toggle_pause
        )
        self.key_action = self.menu.addAction(
            icon("keyboard"), "Отключить горячую клавишу", self.toggle_key
        )
        self.menu.addAction(icon("settings"), "Настройки", lambda: self.open_settings("settings"))
        self.menu.addSeparator()
        self.menu.addAction(icon("close"), "Выход", self.quit)
        self.tray.setContextMenu(self.menu)
        self.tray.activated.connect(self._activated)
        if self.has_tray:
            self.tray.show()

    def menu_state(self):
        self.stop_action.setEnabled(bool(self.runner.running or self.palette.mode == "running"))
        self.favourites.clear()
        for entry in self.runner.library.entries(enabled=True):
            if entry.favourite:
                self.favourites.addAction(
                    entry.scenario.name.replace("&", "&&"),
                    lambda checked=False, k=entry.scenario.id: self.activate(k),
                )
        self.favourites.setEnabled(bool(self.favourites.actions()))

    def _activated(self, reason):
        if reason in (
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        ):
            self.show_palette()

    def start(self):
        interrupted = self.runner.journal.recover()
        key_error = False
        if os.name == "nt" and self.store.get("hotkey_off") != "1":
            try:
                self.hotkey.change(self.store.get("hotkey", "Alt+Space"))
            except ByteError as exc:
                self.settings.key_error.setText(str(exc))
                key_error = True
        self.sync()
        self.index.start()
        self._watch_apps()
        self.scan_apps()
        self.tick()
        self.clock.start()
        if key_error:
            self.open_settings("settings")
        elif self.store.get("setup.done") != "1" and not self.store.roots():
            self.open_settings("welcome")
        else:
            self.show_palette()
        if interrupted:
            self.notify(
                "Выполнение прервано",
                f"Незавершённых запусков {interrupted}. Шаги не повторялись.",
                "Посмотреть журнал",
                lambda: self.open_settings("journal"),
            )

    def _watch_apps(self):
        if self.store.get("apps.watch", "1") == "1" and not self._resetting:
            self.catalog_monitor.start()
        else:
            self.catalog_delay.stop()
            self.catalog_monitor.close()

    def _catalog_event(self):
        if self._stop.is_set() or self._locked or self._resetting:
            return
        # Group installer bursts, without postponing a scan indefinitely.
        if self.store.get("apps.watch", "1") == "1" and not self.catalog_delay.isActive():
            self.catalog_delay.start()

    def _auto_scan(self):
        if not self._stop.is_set() and self.store.get("apps.watch", "1") == "1":
            self.scan_apps()

    def scan_apps(self):
        if self._stop.is_set() or self._locked or self._resetting:
            return
        if self._scan_running:
            self._scan_again = True
            return
        self._scan_running = True
        self._scan_again = False
        self.settings.scan_button.setEnabled(False)
        self.settings.app_empty.setText("Проверяю меню «Пуск» и реестр…")

        def finished(value):
            if stop is not self._scan_cancel or stop.is_set():
                return
            self._scan_running = False
            self.settings.scan_button.setEnabled(True)
            self.settings.app_empty.setText(
                "Программа не найдена. Укажите установленный EXE вручную."
                if not isinstance(value, ByteError)
                else "Не удалось обновить каталог. Укажите EXE вручную."
            )
            if isinstance(value, int) and value:
                self.settings.refresh_apps()
                if self.settings.stack.currentIndex() == 0:
                    self.settings.select("welcome")
                p = self.palette
                if (
                    p.isVisible()
                    and p.mode == "suggestions"
                    and not p.view.items
                    and p.view.action == "apps"
                    and not p._busy
                ):
                    p.retry_query()
            if self._scan_again:
                self.scan_apps()

        stop = self._scan_cancel
        self.jobs.run(lambda: discover(self.store, stop.is_set), finished, finished)

    def sync(self):
        if self._stop.is_set() or self._resetting:
            return
        key = self.hotkey.active.text if self.hotkey.active else ""
        enabled = self.store.get("hotkey_off") != "1"
        self.palette.flow.sync()
        pet = self.store.get("pet") == "1"
        self.pet_action.setChecked(pet)
        self.pet.display(pet and not self._locked)
        if self.host.registration.supported:
            wanted = {
                e.scenario.id: e.hotkey
                for e in self.runner.library.entries(enabled=True)
                if e.hotkey and enabled
            }
            failures = tuple(self.host.shortcuts.sync(wanted))
            if failures and failures != self._key_failures:
                self.notify(
                    "Сочетание занято",
                    "Не удалось зарегистрировать "
                    + ", ".join(failures)
                    + ". Выберите другое сочетание в редакторе сценария.",
                    "Открыть сценарии",
                    lambda: self.open_settings("scenarios"),
                )
            self._key_failures = failures
        self.palette.set_shortcut(key)
        self.tray.setToolTip("Байт" + ("  ·  " + key if key else ""))
        self.open_action.setText("Открыть команду" + ("    " + key if key else ""))
        self.pause_action.setText(
            "Продолжить индексирование" if self.index.paused else "Приостановить индексирование"
        )
        self.pause_action.setIcon(icon("play" if self.index.paused else "pause"))
        self.key_action.setText(
            "Отключить горячие клавиши" if enabled else "Включить горячие клавиши"
        )

    def toggle_key(self):
        if self.store.get("hotkey_off") != "1":
            self.settings.disable_key()
        else:
            self.settings.sync_shortcut()
            self.settings.apply_key()
            if not self.hotkey.active:
                self.open_settings("settings")

    def changed(self):
        self._refresh_player_plan = False
        self.sync()
        self.palette.clear_context()

    def player_changed(self):
        # A report has no execution rights. Keep its one-step retry buttons.
        # Any outstanding approval, on the other hand, is now obsolete.
        self.sync()
        self.runner.discard()
        p = self.palette
        if p.mode == "report" and p.flow.last_report and not p.flow.stale():
            return
        if p.mode == "plan" and p.flow.previous and not p.flow.stale():
            p.flow.approved = None
            p.primary = None
            if self.settings.isVisible():
                self._refresh_player_plan = True
            else:
                p.flow.prepare(p.flow.previous, automatic=False)
        elif self.settings.isVisible():
            p.clear_context()

    def _indexed(self):
        self.palette.index_updated()
        if self.settings.isVisible():
            self.settings.refresh_roots()

    def _settings_closed(self, result):
        if not self._stop.is_set() and not self._locked and not self._resetting:
            if self.store.get("setup.done") != "1":
                self.store.put("setup.done", "1")
                if self.palette.mode == "home":
                    self.palette.reset()
            self.palette.present()
            if self._refresh_player_plan:
                self._refresh_player_plan = False
                flow = self.palette.flow
                if self.palette.mode == "plan" and flow.previous and not flow.stale():
                    flow.prepare(flow.previous, automatic=False)

    def show_palette(self):
        if self._resetting or self._locked:
            return
        modal = self.app.activeModalWidget()
        if modal:
            modal.raise_()
            modal.activateWindow()
        elif self.settings.isVisible():
            self.settings.accept()
        else:
            self.palette.present()

    def open_settings(self, page: str = "settings"):
        if self._resetting or self._locked or self.app.activeModalWidget() or self.palette._busy:
            return
        self.palette.flow.abort_voice()
        # A late reply to Enter must never execute behind the settings window.
        if self.palette.mode in {"waiting", "loading", "checking"}:
            self.palette.reset()
        self.palette.hide()
        self.settings.show_page(page)

    def locked(self):
        self._locked = True
        self._refresh_player_plan = False
        self.runner.stop()
        self.palette.clear_context()
        self.pet.hide()
        if self.notice:
            self.notice.timer.stop()
            self.notice.hide()
        if self.settings.music_page.session:
            self.settings.music_page.session.reject()
        self.settings.model_page.cancel.set()
        if self.has_tray:
            self.palette.hide()

    def unlock(self):
        self._locked = False
        if self.notice:
            self.notice.present()
        else:
            self._show_notice()
        self.sync()
        self.resume()

    def resume(self):
        self._catalog_event()
        self._last_tick = 0
        self.tick()

    def activate(self, key: str, *, revision=None, automatic=True):
        if self._stop.is_set() or self._resetting or self._locked:
            return
        if self.palette._busy or self.runner.running or self.app.activeModalWidget():
            self.show_palette()
            return
        try:
            entry = self.runner.library.entry(key)
            if not entry.enabled or (revision is not None and revision != entry.revision):
                raise ByteError("revision", "Сценарий изменён или отключён. Проверьте его заново.")
        except ByteError as exc:
            self.notify("Байт", str(exc))
            return
        if self.settings.isVisible():
            self.settings.accept()
        self.palette.flow.scenario(entry, automatic=automatic)

    def tick(self):
        if self._locked or self._stop.is_set() or self._resetting:
            return
        now = time.time()
        resuming = not self._last_tick or not 0 <= now - self._last_tick <= 5
        self._last_tick = now
        try:
            alarms, entries = self.runner.services.alarms.tick(resuming=resuming)
        except (ByteError, OSError, sqlite3.Error):
            return
        for alarm in alarms:
            self.notify(
                "Таймер завершён" if alarm.kind == "timer" else "Напоминание",
                alarm.label,
                "Открыть программу" if alarm.app_id else "",
                lambda a=alarm: self.notification_action(a),
            )
        for entry in entries:
            key, rev = entry.scenario.id, entry.revision
            if (
                self.runner.running
                or self.palette._busy
                or self.app.activeModalWidget()
                or self.settings.isVisible()
                or self.palette.mode != "home"
                or not entry.trusted
                or entry.scenario.parameters
            ):
                # Never replace a dialog, outstanding confirmation, or another scenario.
                self.notify(
                    "По расписанию",
                    entry.scenario.name,
                    "Посмотреть план",
                    lambda k=key, r=rev: self.activate(k, revision=r, automatic=False),
                )
            else:
                self.activate(key, revision=rev)

    def notify(self, title, message, action="", on_click=None):
        self._notices.append((title, message, action, on_click))
        self._show_notice()

    def _show_notice(self):
        if (
            self.notice
            or not self._notices
            or self._locked
            or self._stop.is_set()
            or self._resetting
        ):
            return
        title, message, action, callback = self._notices.popleft()
        current = self.notice = Notice(title, message, action=action, on_click=callback)

        def closed():
            self.notice = None
            current.deleteLater()
            QTimer.singleShot(0, self._show_notice)

        current.finished.connect(closed)
        current.present()

    def notification_action(self, alarm):
        if self._locked or self._resetting or self._stop.is_set():
            return
        if self.palette._busy or self.app.activeModalWidget():
            self.notify("Байт занят", "Дождитесь завершения текущего действия.")
            return
        try:
            plan = self.runner.services.alarms.notification_action(alarm)
        except ByteError as exc:
            self.notify("Программа недоступна", str(exc))
            return
        self.show_palette()
        self.palette.perform(plan)

    def clear_notices(self):
        self._notices.clear()
        if self.notice:
            self.notice.reject()

    def reset_data(self):
        if self._resetting or self._stop.is_set() or self.runner.running or self.palette._busy:
            return
        self._resetting = True
        self.settings.setEnabled(False)
        self.settings.data_hint.setText("Отключаю аккаунты и очищаю данные…")
        self.settings.model_page.cancel.set()
        self._scan_cancel.set()
        self._watch_apps()
        self.index.pause(True)
        self.runner.stop()
        self.palette.clear_context()
        self.clear_notices()
        self.pet.hide()
        self.host.shortcuts.close()
        self.hotkey.disable()
        hub = self.runner.services.music
        music = self.settings.music_page
        music.closed.set()

        def clean():
            issues = []
            for name in NAMES:
                if os.name == "nt" or hub.account(name) or name in hub.providers:
                    try:
                        hub.sign_out(name)
                    except ByteError as exc:
                        issues.append(str(exc))
            self.store.reset()
            return issues

        def finished(value):
            self._resetting = False
            self.settings.setEnabled(True)
            self._scan_cancel = threading.Event()
            self._scan_running = self._scan_again = False
            music.matrix.clear()
            music.busy(False)
            music.closed = threading.Event()
            music.provider.setCurrentIndex(0)
            music.switched()
            self.index.pause(False)
            self.settings.key_error.clear()
            self.settings.data_hint.setText("")
            self.settings.reload()
            self.palette.clear_context()
            if self.host.registration.supported:
                self.settings.apply_key()
            self.sync()
            self._watch_apps()
            self.scan_apps()
            self.settings.select("welcome")
            if value:
                self.notify(
                    "Проверьте сброс",
                    str(value) if isinstance(value, ByteError) else "\n".join(value),
                )

        self.jobs.run(clean, finished, finished)

    def quit(self):
        QCoreApplication.exit(0)

    def close(self):
        if self._stop.is_set():
            return
        self._stop.set()
        self._scan_cancel.set()
        self.catalog_delay.stop()
        self.catalog_monitor.close()
        self.clock.stop()
        self.clear_notices()
        self.runner.stop()
        self.palette.flow.abort_voice()
        self.palette._invalidate()
        self.settings.music_page.shutdown()
        self.settings.model_page.cancel.set()
        self.pet.hide()
        self.tray.hide()
        self.host.release()
        self.app.removeEventFilter(self.palette)
        self.index.close()
        self.jobs.close()
        with suppress(ByteError):
            self.runner.services.music.close()
        self.palette.hide()
        self.settings.hide()
        self.store.close()
        for widget in (self.palette, self.settings, self.menu, self.pet, self.host):
            widget.deleteLater()
        self.deleteLater()
