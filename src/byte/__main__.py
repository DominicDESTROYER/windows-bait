"""Entry point for python -m byte and the Windows GUI build."""

import os
import sys
import tempfile
from pathlib import Path

from PySide6.QtCore import QLibraryInfo, QLocale, QStandardPaths, QTranslator
from PySide6.QtWidgets import QApplication, QMessageBox

from byte import __version__
from byte.core.executor import Executor
from byte.core.types import ByteError
from byte.storage.database import Store
from byte.ui.jobs import Jobs
from byte.ui.palette import Palette
from byte.ui.runtime import Instance, Runtime
from byte.ui.theme import apply_theme
from byte.windows.filesystem import user_error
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


def smoke_test(app: QApplication) -> int:
    if os.name == "nt":
        import pythoncom
        import win32timezone
        from win32com.shell import shell

        assert shell.CLSID_ShellLink and pythoncom.IID_IPersistFile and win32timezone.TimeZoneInfo
    with tempfile.TemporaryDirectory() as work:
        db = Store(Path(work) / "test.sqlite")
        jobs = Jobs(db.close)
        palette = Palette(db, Executor(db, WindowsLauncher()), jobs, tray=False)
        palette.present()
        app.processEvents()
        ok = not palette.grab().isNull() and palette.width() <= 720 and not db.roots()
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
