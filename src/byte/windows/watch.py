"""Coalescing Win32 invalidation notifications, used only by the scanner thread."""

import os
from collections import deque
from pathlib import Path

from byte.core.types import ByteError
from byte.windows.filesystem import pinned_directory


class DirectoryWatch:
    def __init__(self, path: Path):
        self.handle = None
        self._directories: deque[tuple[Path, int]] = deque()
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

    def begin_scan(self):
        self._directories.clear()

    def track(self, path: Path, mtime_ns: int) -> None:
        if self.handle:
            self._directories.append((path, mtime_ns))

    def dirty(self) -> bool:
        if not self.handle:
            return False
        state = self.kernel.WaitForSingleObject(self.handle, 0)
        if state == 258:  # WAIT_TIMEOUT
            # Some drivers and compatibility layers lose subdirectory events.
            # Sample only a bounded number of already indexed directories per tick.
            for _ in range(min(len(self._directories), 8)):
                path, stamp = self._directories.popleft()
                try:
                    with pinned_directory(path):
                        if path.lstat().st_mtime_ns != stamp:
                            return True
                except (OSError, ByteError):
                    return True
                self._directories.append((path, stamp))
            return False
        if state or not self.kernel.FindNextChangeNotification(self.handle):
            self.close()
        return True

    def close(self) -> None:
        if self.handle:
            self.kernel.FindCloseChangeNotification(self.handle)
            self.handle = None
