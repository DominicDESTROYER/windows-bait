"""A short-lived, in-memory snapshot of the order the user actually saw."""

import time
from collections.abc import Callable
from dataclasses import dataclass

from byte.core.types import FileRef


@dataclass(frozen=True, slots=True)
class Context:
    shown: tuple[FileRef, ...] = ()
    selected: FileRef | None = None
    project_id: str = ""
    search_text: str = ""


class Conversation:
    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self._clock = clock
        self.clear()

    def clear(self) -> None:
        self._context = Context()
        self._expires = 0.0

    def snapshot(self) -> Context:
        if self._clock() >= self._expires:
            self.clear()
        return self._context

    def branch(self) -> "Conversation":
        """Isolate a live edit without renewing the lifetime of the previous result."""
        branch = Conversation(self._clock)
        branch._context = self.snapshot()
        branch._expires = self._expires
        return branch

    def show(self, refs: tuple[FileRef, ...], search_text: str = "") -> None:
        self._context = Context(refs, None, self.snapshot().project_id, search_text)
        self._expires = self._clock() + 600

    def select(self, ref: FileRef, project_id: str = "") -> None:
        old = self.snapshot()
        self._context = Context(old.shown, ref, project_id or old.project_id, old.search_text)
        self._expires = self._clock() + 600
