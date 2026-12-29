"""Coalescing Win32 invalidation notifications, used only by the scanner thread."""

import os
from pathlib import Path


class DirectoryWatch:
    def __init__(self, path: Path):
        self.handle = None
        if os.name != "nt":
            return
        import ctypes
        from ctypes import wintypes

        self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        first = self.kernel.FindFirstChangeNotificationW
        first.argtypes = (wintypes.LPCWSTR, wintypes.BOOL, wintypes.DWORD)
        first.restype = wintypes.HANDLE
        self.kernel.FindNextChangeNotification.argtypes = (wintypes.HANDLE,)
        self.kernel.FindCloseChangeNotification.argtypes = (wintypes.HANDLE,)
        self.kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
        self.kernel.WaitForSingleObject.restype = wintypes.DWORD
        # file/dir name, attributes, size, last write and security
        handle = first(str(path), True, 0x11F)
        if handle != wintypes.HANDLE(-1).value:
            self.handle = handle

    def dirty(self) -> bool:
        if not self.handle:
            return False
        state = self.kernel.WaitForSingleObject(self.handle, 0)
        if state == 258:  # WAIT_TIMEOUT
            return False
        if state or not self.kernel.FindNextChangeNotification(self.handle):
            self.close()
        return True

    def close(self) -> None:
        if self.handle:
            self.kernel.FindCloseChangeNotification(self.handle)
            self.handle = None
