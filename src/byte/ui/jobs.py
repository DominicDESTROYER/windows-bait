"""Cancellable background jobs. Only the queued slot invokes UI callbacks."""

import itertools
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor

from PySide6.QtCore import QObject, Qt, Signal, Slot

from byte.windows.filesystem import user_error


class Jobs(QObject):
    done = Signal(int, object)
    indexed = Signal()

    def __init__(self, cleanup: Callable[[], None] | None = None):
        super().__init__()
        self._cleanup = cleanup
        self._pool = ThreadPoolExecutor(max_workers=3, thread_name_prefix="byte-work")
        self._ids = itertools.count()
        self._handlers: dict[int, tuple[Callable, Callable]] = {}
        self.done.connect(self._receive, Qt.ConnectionType.QueuedConnection)

    def _invoke(self, work: Callable):
        try:
            return work()
        finally:
            # sqlite3 connections must be closed in the thread that owns them.
            # Thread-local destruction alone can leave a reference cycle until GC.
            if self._cleanup:
                self._cleanup()

    def run(self, work: Callable, success: Callable, error: Callable) -> Future:
        key = next(self._ids)
        self._handlers[key] = success, error
        future = self._pool.submit(self._invoke, work)
        future.add_done_callback(lambda result: self.done.emit(key, result))
        return future

    @Slot(int, object)
    def _receive(self, key: int, future: Future) -> None:
        handlers = self._handlers.pop(key, None)
        if not handlers or future.cancelled():
            return
        success, error = handlers
        try:
            result = future.result()
        except Exception as exc:
            error(user_error(exc))
        else:
            success(result)

    def close(self) -> None:
        self._handlers.clear()
        self._pool.shutdown(wait=True, cancel_futures=True)
