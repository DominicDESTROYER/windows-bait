"""Entry point for python -m byte and the Windows GUI build."""

import os
import sys
import tempfile
from pathlib import Path

from PySide6.QtCore import QLibraryInfo, QLocale, QStandardPaths, QTranslator
from PySide6.QtWidgets import QApplication, QMessageBox

from byte import __version__
from byte.core.executor import Executor
from byte.core.resources import packaged, prepare_runtime, resource
from byte.core.templates import REST
from byte.core.types import ByteError
from byte.search.indexer import IndexService
from byte.storage.database import Store
from byte.storage.library import Entry
from byte.ui.jobs import Jobs
from byte.ui.palette import Palette
from byte.ui.runtime import Instance, Runtime
from byte.ui.settings import Settings
from byte.ui.theme import apply_theme
from byte.windows.filesystem import user_error
from byte.windows.hotkey import Hotkey
from byte.windows.launcher import WindowsLauncher


def data_folder() -> Path:
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA")
        if not base:
            raise ByteError("local", "Не найдена папка LOCALAPPDATA текущего пользователя.")
        return Path(base) / "ByteAssistant"
    return Path(
        QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppLocalDataLocation)
    )


def check_components():
    """Offline packaging checks. No discovery, account lookup, network or audio input."""
    if os.name == "nt":
        import pythoncom
        import win32cred
        import win32crypt
        import win32timezone
        from win32com.shell import shell

        assert (
            shell.CLSID_ShellLink
            and pythoncom.IID_IPersistFile
            and win32timezone.TimeZoneInfo
            and win32cred.CredRead
            and win32crypt.CryptProtectData
            and win32crypt.CryptUnprotectData
        )
    if packaged() is None:
        return
    import certifi
    import requests
    import sounddevice
    import yandex_music
    from websockets.sync.client import connect
    from yandex_music.ynison import YnisonClient

    from byte.ai.voice import Transcriber
    from byte.music.yandex import VERSION

    assert sounddevice.RawInputStream and requests.Session and Path(certifi.where()).is_file()
    assert yandex_music.__version__ == VERSION and YnisonClient and connect
    assert (resource("assets") / "DejaVuSans.ttf").is_file()
    transcriber = Transcriber()
    assert transcriber.available()
    transcriber.decode(b"\0" * 16000, 16000)


def smoke_test(app: QApplication) -> int:
    from byte.diagnostics import run_checks, summary

    check_components()
    diagnostics = run_checks()
    if sys.stdout:
        try:
            print(summary(diagnostics))
        except UnicodeEncodeError:
            # A redirected Windows console may still use a legacy code page.
            for result in diagnostics:
                print(f"{result.code} {result.milliseconds} ms")
    if any(row.code != "ok" for row in diagnostics):
        return 1
    with tempfile.TemporaryDirectory() as work:
        db = Store(Path(work) / "test.sqlite")
        jobs = Jobs(db.close)
        palette = Palette(db, Executor(db, WindowsLauncher()), jobs, tray=False)
        palette.present()
        app.processEvents()
        ok = not palette.grab().isNull() and palette.width() <= 720 and not db.roots()
        settings = Settings(db, IndexService(db), Hotkey(None), runner=palette.runner, jobs=jobs)
        settings.show_page("scenarios")
        app.processEvents()
        checked = palette.runner.prepare(Entry(REST, {}), probe=False)
        ok = ok and not settings.grab().isNull() and len(checked.steps) == 2
        settings.hide()
        settings.music_page.shutdown()
        palette.runner.services.music.close()
        app.removeEventFilter(palette)
        palette.hide()
        jobs.close()
        db.close()
        if sys.stdout:
            print("Byte Assistant GUI OK" if ok else "Byte Assistant GUI failed")
        return 0 if ok else 1


def main() -> int:
    # Plain text on the process command line is never a Byte command.
    check = sys.argv[1:] == ["--check"]
    prepare_runtime()
    app = QApplication([sys.argv[0]])
    app.setApplicationName("ByteAssistant")
    app.setApplicationDisplayName("Байт")
    app.setApplicationVersion(__version__)
    QLocale.setDefault(QLocale("ru_RU"))
    translator = QTranslator()
    if translator.load("qtbase_ru", QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath)):
        app.installTranslator(translator)
    apply_theme(app)
    if check:
        return smoke_test(app)
    try:
        base = data_folder()
        instance = Instance(base)
        if not instance.acquire():
            return 0
        try:
            runtime = Runtime(app, Store(base / "byte.sqlite3"))
            instance.activated.connect(runtime.show_palette)
            runtime.start()
            return app.exec()
        finally:
            instance.close()
    except Exception as exc:
        QMessageBox.critical(None, "Байт · Ошибка запуска", str(user_error(exc)))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
