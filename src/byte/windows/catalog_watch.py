"""Watch only the two Start menus and App Paths. No untrusted data crosses the signal."""

import ctypes
import os
import threading
import time
from collections.abc import Callable
from contextlib import ExitStack, suppress

from byte.core.types import ByteError
from byte.windows import catalog
from byte.windows.filesystem import pinned_directory
from byte.windows.watch import DirectoryWatch

# A slow reconciliation is also needed if an installer creates its EXE after its shortcut.
RECONCILE_SECONDS = 60


def watch_key(stack, hive, view) -> Callable[[], bool]:
    """Register a one-shot native notification, including value changes in subkeys."""
    import winreg
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateEventW.argtypes = (ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR)
    kernel.CreateEventW.restype = wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    kernel.WaitForSingleObject.restype = wintypes.DWORD
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    notify = ctypes.WinDLL("advapi32").RegNotifyChangeKeyValue
    notify.argtypes = (wintypes.HKEY, wintypes.BOOL, wintypes.DWORD, wintypes.HANDLE, wintypes.BOOL)
    notify.restype = wintypes.LONG
    event = kernel.CreateEventW(None, True, False, None)
    if not event:
        raise ctypes.WinError(ctypes.get_last_error())
    stack.callback(kernel.CloseHandle, event)
    try:
        key = winreg.OpenKey(hive, catalog.APP_PATHS, 0, winreg.KEY_NOTIFY | view)
        nested = True
    except FileNotFoundError:
        # A user profile can receive its first ever App Paths key while Byte is running.
        parent = catalog.APP_PATHS.rpartition("\\")[0]
        key = winreg.OpenKey(hive, parent, 0, winreg.KEY_NOTIFY | view)
        nested = False
    stack.enter_context(key)
    # REG_NOTIFY_CHANGE_NAME | REG_NOTIFY_CHANGE_LAST_SET. Close key before event.
    code = notify(int(key), nested, 5 if nested else 1, event, True)
    if code:
        raise ctypes.WinError(code)
    return lambda: kernel.WaitForSingleObject(event, 0) != 258


def sources(stack: ExitStack) -> list[Callable[[], bool]]:
    import pythoncom

    pythoncom.CoInitialize()
    stack.callback(pythoncom.CoUninitialize)
    signals = []
    for folder in catalog.start_folders():
        with suppress(OSError, ByteError), pinned_directory(folder):
            watch = DirectoryWatch(folder)
            if watch.handle:
                stack.callback(watch.close)
                signals.append(watch.dirty)
    for hive, view in catalog.registry_views():
        with suppress(OSError):
            signals.append(watch_key(stack, hive, view))
    return signals


def monitor(
    stop: threading.Event,
    changed: Callable[[], None],
    *,
    subscribe=sources,
    poll=0.5,
    interval=RECONCILE_SECONDS,
):
    """Keep the native handles on their registering thread, including during standby."""
    while not stop.is_set():
        with ExitStack() as stack:
            try:
                signals = subscribe(stack)
            except (OSError, RuntimeError, ImportError, AttributeError):
                signals = []
            due = time.monotonic() + interval
            while not stop.wait(poll):
                if time.monotonic() >= due or any(dirty() for dirty in signals):
                    changed()
                    break


class CatalogMonitor:
    def __init__(self, changed: Callable[[], None]):
        self.changed = changed
        self.stop = threading.Event()
        self.thread = None

    def start(self):
        if os.name != "nt" or self.thread:
            return
        self.stop = threading.Event()
        self.thread = threading.Thread(
            name="byte-catalog-events", target=monitor, args=(self.stop, self.changed), daemon=True
        )
        self.thread.start()

    def close(self):
        self.stop.set()
        if self.thread:
            self.thread.join(timeout=1.2)
            self.thread = None
