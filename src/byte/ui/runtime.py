"""Tray lifecycle, single-instance activation and Win32 message delivery."""

import hashlib
import os
import threading
from pathlib import Path

from PySide6.QtCore import QCoreApplication, QLockFile, QObject, Signal
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon, QWidget

from byte.core.executor import Executor
from byte.core.types import ByteError
from byte.search.indexer import IndexService
from byte.storage.database import Store
from byte.ui.jobs import Jobs
from byte.ui.palette import Palette
from byte.ui.settings import Settings
from byte.ui.theme import app_icon, icon
from byte.windows.catalog import discover
from byte.windows.hotkey import (
    WM_HOTKEY,
    WM_WTSSESSION_CHANGE,
    WTS_SESSION_LOCK,
    Hotkey,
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

    def __init__(self):
        super().__init__()
        self.registration = WindowsRegistration(int(self.winId()))
        self.hotkey = Hotkey(self.registration)

    def nativeEvent(self, event_type, message):
        if os.name == "nt" and hasattr(self, "hotkey"):
            from ctypes.wintypes import MSG

            msg = MSG.from_address(int(message))
            if msg.message == WM_HOTKEY and self.hotkey.active and msg.wParam == self.hotkey.key_id:
                self.activated.emit()
                return True, 0
            if msg.message == WM_WTSSESSION_CHANGE and msg.wParam == WTS_SESSION_LOCK:
                self.locked.emit()
        return super().nativeEvent(event_type, message)

    def release(self):
        self.hotkey.disable()
        self.registration.close()


class Runtime(QObject):
    def __init__(self, app: QApplication, store: Store):
        super().__init__(app)
        self.app, self.store = app, store
        app.setQuitOnLastWindowClosed(False)
        self._stop = threading.Event()
        self.jobs = Jobs(store.close)
        self.index = IndexService(store, self.jobs.indexed.emit)
        self.host = NativeHost()
        self.hotkey = self.host.hotkey
        self.executor = Executor(store, WindowsLauncher())
        self.has_tray = QSystemTrayIcon.isSystemTrayAvailable()
        self.palette = Palette(store, self.executor, self.jobs, tray=self.has_tray)
        self.settings = Settings(store, self.index, self.hotkey)
        self.host.activated.connect(self.show_palette)
        self.host.locked.connect(self.locked)
        self.palette.settings_requested.connect(self.open_settings)
        self.palette.refresh_requested.connect(self.index.refresh)
        self.palette.quit_requested.connect(self.quit)
        self.settings.quit_requested.connect(self.quit)
        self.settings.changed.connect(self.changed)
        self.settings.request.connect(self.palette.perform)
        self.settings.finished.connect(self._settings_closed)
        self.settings.discover.connect(self.scan_apps)
        self.settings.shortcut.connect(self.sync)
        self.jobs.indexed.connect(self._indexed)
        self._tray()
        app.aboutToQuit.connect(self.close)

    def _tray(self):
        self.tray = QSystemTrayIcon(app_icon(), self)
        self.menu = QMenu()
        self.open_action = self.menu.addAction(icon("search"), "Открыть команду", self.show_palette)
        self.menu.addSeparator()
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

    def _activated(self, reason):
        if reason in (
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        ):
            self.show_palette()

    def start(self):
        key_error = False
        if os.name == "nt" and self.store.get("hotkey_off") != "1":
            try:
                self.hotkey.change(self.store.get("hotkey", "Alt+Space"))
            except ByteError as exc:
                self.settings.key_error.setText(str(exc))
                key_error = True
        self.sync()
        self.index.start()
        self.scan_apps()
        if key_error:
            self.open_settings("settings")
        else:
            self.show_palette()

    def scan_apps(self):
        if not self.settings.scan_button.isEnabled():
            return
        self.settings.scan_button.setEnabled(False)
        self.settings.app_empty.setText("Проверяю меню «Пуск» и реестр…")

        def finished(value):
            self.settings.scan_button.setEnabled(True)
            self.settings.app_empty.setText(
                "Программа не найдена. Укажите установленный EXE вручную."
                if not isinstance(value, ByteError)
                else "Не удалось обновить каталог. Укажите EXE вручную."
            )
            self.settings.refresh_apps()

        self.jobs.run(lambda: discover(self.store, self._stop.is_set), finished, finished)

    def sync(self):
        key = self.hotkey.active.text if self.hotkey.active else ""
        self.palette.set_shortcut(key)
        self.tray.setToolTip("Байт" + ("  ·  " + key if key else ""))
        self.open_action.setText("Открыть команду" + ("    " + key if key else ""))
        self.pause_action.setText(
            "Продолжить индексирование" if self.index.paused else "Приостановить индексирование"
        )
        self.pause_action.setIcon(icon("play" if self.index.paused else "pause"))
        self.key_action.setText("Отключить горячую клавишу" if key else "Включить горячую клавишу")

    def toggle_key(self):
        if self.hotkey.active:
            self.settings.disable_key()
        else:
            self.settings.sync_shortcut()
            self.settings.apply_key()
            if not self.hotkey.active:
                self.open_settings("settings")

    def changed(self):
        self.sync()
        self.palette.clear_context()

    def _indexed(self):
        self.palette.index_updated()
        if self.settings.isVisible():
            self.settings.refresh_roots()

    def _settings_closed(self, result):
        if not self._stop.is_set():
            self.palette.present()

    def show_palette(self):
        modal = self.app.activeModalWidget()
        if modal:
            modal.raise_()
            modal.activateWindow()
        elif self.settings.isVisible():
            self.settings.accept()
        else:
            self.palette.present()

    def open_settings(self, page: str = "settings"):
        if self.app.activeModalWidget():
            return
        self.palette.hide()
        self.settings.show_page(page)

    def locked(self):
        self.palette.clear_context()
        if self.has_tray:
            self.palette.hide()

    def quit(self):
        QCoreApplication.exit(0)

    def close(self):
        if self._stop.is_set():
            return
        self._stop.set()
        self.tray.hide()
        self.host.release()
        self.app.removeEventFilter(self.palette)
        self.index.close()
        self.jobs.close()
        self.palette.hide()
        self.settings.hide()
        self.store.close()
