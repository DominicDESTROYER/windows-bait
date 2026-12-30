"""The only Windows launch boundary. No command text, URL or arbitrary argv here."""

import os
import subprocess
from pathlib import Path
from typing import Protocol

from byte.core.types import ByteError


class Launcher(Protocol):
    def open(self, path: Path) -> None: ...
    def reveal(self, path: Path) -> None: ...
    def launch(self, exe: Path, target: Path | None = None) -> None: ...
    def browse(self, url: str) -> None: ...


class WindowsLauncher:
    @staticmethod
    def _windows() -> None:
        if os.name != "nt":
            raise ByteError("platform", "Эта операция доступна только в Windows.")

    def open(self, path: Path) -> None:
        self._windows()
        os.startfile(str(path), "open")

    def browse(self, url: str) -> None:
        from byte.storage.library import https_url

        self._windows()
        os.startfile(https_url(url), "open")

    def reveal(self, path: Path) -> None:
        self._windows()
        import ctypes
        from ctypes import wintypes

        # Use the absolute PIDL, not a string interpreted by explorer.exe's command parser.
        ole = ctypes.OleDLL("ole32")
        shell = ctypes.OleDLL("shell32")
        ole.CoInitialize(None)
        pidl = ctypes.c_void_p()
        try:
            parse = shell.SHParseDisplayName
            parse.argtypes = (
                wintypes.LPCWSTR,
                ctypes.c_void_p,
                ctypes.POINTER(ctypes.c_void_p),
                wintypes.DWORD,
                ctypes.c_void_p,
            )
            parse(str(path), None, ctypes.byref(pidl), 0, None)
            select = shell.SHOpenFolderAndSelectItems
            select.argtypes = (ctypes.c_void_p, wintypes.UINT, ctypes.c_void_p, wintypes.DWORD)
            select(pidl, 0, None, 0)
        finally:
            ctypes.WinDLL("ole32").CoTaskMemFree(pidl)
            ctypes.WinDLL("ole32").CoUninitialize()

    def launch(self, exe: Path, target: Path | None = None) -> None:
        self._windows()
        args = [str(exe)]
        if target is not None:
            args.append(str(target))
        subprocess.Popen(args, executable=str(exe), shell=False, cwd=exe.parent, close_fds=True)
