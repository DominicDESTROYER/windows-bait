import fnmatch
import os
import stat
import threading
import time
from collections.abc import Callable
from contextlib import ExitStack
from pathlib import Path

from byte.core.types import ByteError, FileRef, Root
from byte.storage.database import Store
from byte.windows.filesystem import check_name, linked, pinned_directory, snapshot, user_error
from byte.windows.watch import DirectoryWatch

BATCH_SIZE = 500
_EXCLUDED = {
    "node_modules",
    "__pycache__",
    "venv",
    "env",
    "$recycle.bin",
    "system volume information",
    "desktop.ini",
    "thumbs.db",
}
_TEMP = (".tmp", ".temp", ".part", ".crdownload", ".swp", "~")


def excluded(name: str, info: os.stat_result, patterns: tuple[str, ...]) -> bool:
    key = name.casefold()
    return (
        linked(info)
        or bool(
            getattr(info, "st_file_attributes", 0)
            & (stat.FILE_ATTRIBUTE_HIDDEN | stat.FILE_ATTRIBUTE_SYSTEM)
        )
        or key.startswith((".", "~$"))
        or key in _EXCLUDED
        or key.endswith(_TEMP)
        or any(fnmatch.fnmatchcase(key, pattern.casefold()) for pattern in patterns)
    )


def scan(
    store: Store,
    root: Root,
    cancelled: Callable[[], bool] = lambda: False,
    watch: DirectoryWatch | None = None,
    started: Callable[[], None] = lambda: None,
) -> bool:
    """Reconcile a root in bounded commits. No document is opened or read."""
    generation = store.start_scan(root)
    if generation is None:
        return False
    try:
        started()
        return _reconcile(store, root, generation, cancelled, watch)
    except Exception as exc:
        # A failed batch must not leave the settings page saying "scanning" indefinitely.
        # Never put raw Python or SQLite errors in the index.
        store.finish_scan(root, generation, "stale", f"Сбой обновления. {user_error(exc)}")
        raise


def _reconcile(
    store: Store,
    root: Root,
    generation: int,
    cancelled: Callable[[], bool],
    watch: DirectoryWatch | None,
) -> bool:
    def end(state: str, reason: str = "") -> bool:
        valid = store.finish_scan(root, generation, state, reason)
        return valid and state == "ready"

    if watch:
        watch.begin_scan()
    entries: list[FileRef] = []
    skipped = 0
    detail = ""

    def skip(path: str, exc: Exception) -> None:
        nonlocal skipped, detail
        skipped += 1
        if not detail:
            detail = f"{path} — {user_error(exc)}"

    pending = [root.path]
    while pending:
        if cancelled():
            return end("pending")
        directory = pending.pop()
        try:
            with ExitStack() as stack:
                fd = stack.enter_context(pinned_directory(directory, root))
                if watch and watch.handle:
                    watch.track(directory, directory.lstat().st_mtime_ns)
                origin: int | Path = directory
                if fd is not None:
                    origin = os.open(".", os.O_RDONLY | os.O_DIRECTORY, dir_fd=fd)
                    stack.callback(os.close, origin)
                listing = stack.enter_context(os.scandir(origin))
                for item in listing:
                    if cancelled():
                        return end("pending")
                    path = directory / item.name
                    relative = path.relative_to(root.path).as_posix()
                    try:
                        check_name(item.name)
                        # DirEntry.stat() may return zero for the file ID on Windows.
                        info = (
                            path.lstat()
                            if fd is None
                            else os.stat(item.name, dir_fd=fd, follow_symlinks=False)
                        )
                        if excluded(item.name, info, root.excludes):
                            continue
                        ref = snapshot(root, relative, info)
                        if ref.is_dir:
                            pending.append(path)
                        entries.append(ref)
                    except (ByteError, OSError) as exc:
                        skip(relative, exc)
                        continue
                    if len(entries) >= BATCH_SIZE:
                        if not store.batch(root, generation, entries):
                            return False
                        entries.clear()
        except (ByteError, OSError) as exc:
            if directory == root.path:
                return end("offline", str(user_error(exc)))
            skip(directory.relative_to(root.path).as_posix(), exc)

    try:
        # A removable volume may have gone away after the last directory read.
        with pinned_directory(root.path, root):
            if cancelled():
                return end("pending")
            if entries and not store.batch(root, generation, entries):
                return False
            return end("ready", f"Пропущено объектов: {skipped}. {detail}" if skipped else "")
    except (ByteError, OSError) as exc:
        return end("offline", str(user_error(exc)))


class IndexService:
    """Serial worker. Notifications are hints; a periodic full pass repairs lost events."""

    def __init__(
        self,
        store: Store,
        on_change: Callable[[], None] = lambda: None,
        *,
        interval: float = 600,
        fallback: float = 20,
        poll: float = 0.6,
    ):
        self.store = store
        self.on_change = on_change
        self.interval, self.fallback, self.poll = interval, fallback, poll
        self.paused = store.get("paused") == "1"
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="byte-index", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def refresh(self) -> None:
        self._wake.set()

    def pause(self, value: bool) -> None:
        self.paused = value
        self.refresh()
        self.store.put("paused", "1" if value else "0")

    def close(self) -> None:
        self._stop.set()
        self.refresh()
        if self._thread.is_alive():
            self._thread.join(timeout=3)

    def _cancelled(self) -> bool:
        return self._wake.is_set() or self._stop.is_set() or self.paused

    def _run(self) -> None:
        watches: dict[str, DirectoryWatch] = {}
        due: dict[str, float] = {}
        try:
            while not self._stop.is_set():
                if self._wake.is_set():
                    self._wake.clear()
                    due.clear()
                    for watch in watches.values():
                        watch.close()
                    watches.clear()
                if not self.paused:
                    for root in self.store.roots():
                        if self._cancelled():
                            break
                        if not root.rights.search:
                            continue
                        watch = watches.get(root.id)
                        if (not watch or not watch.dirty()) and time.monotonic() < due.get(
                            root.id, 0
                        ):
                            continue
                        try:
                            if not watch or not watch.handle:
                                with pinned_directory(root.path, root):
                                    watch = watches[root.id] = DirectoryWatch(root.path)
                        except (ByteError, OSError):
                            watch = None
                        try:
                            ready = scan(self.store, root, self._cancelled, watch, self.on_change)
                        except Exception:
                            # A new generation on the next pass reconciles partial batches.
                            ready = False
                        if not ready and watch:
                            watch.close()
                        delay = self.interval if ready and watch and watch.handle else self.fallback
                        due[root.id] = time.monotonic() + delay
                        self.on_change()
                self._wake.wait(self.poll)
        finally:
            for watch in watches.values():
                watch.close()
            self.store.close()
