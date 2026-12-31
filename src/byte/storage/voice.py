"""Bounded personal dictionary, separate from history, scenarios, and the execution log.

Only Windows is a distribution target. The Windows codec never falls back to plaintext.
"""

import json
import os
import sqlite3
from dataclasses import dataclass, field

from byte.core.phrases import MAX_LENGTH, eligible, pairable
from byte.core.types import ByteError
from byte.search.text import norm
from byte.storage.database import Store

LIMIT = 100
PROTECTED = b"ByteVoice1\0"
DEV = b"ByteDev1\0"


def _seal(content: bytes) -> bytes:
    if os.name != "nt":
        # Non-Windows development/test databases are never used by the Windows build.
        return DEV + content
    import win32crypt

    # Current user only. CRYPTPROTECT_UI_FORBIDDEN prevents interactive fallbacks.
    return PROTECTED + win32crypt.CryptProtectData(content, "Byte Assistant", None, None, None, 1)


def _open(content: bytes) -> bytes:
    if os.name != "nt" and content.startswith(DEV):
        return content[len(DEV) :]
    if os.name != "nt" or not content.startswith(PROTECTED):
        raise ValueError("Unknown voice dictionary format")
    import win32crypt

    return win32crypt.CryptUnprotectData(content[len(PROTECTED) :], None, None, None, 1)[1]


def unavailable() -> ByteError:
    return ByteError(
        "voice_memory",
        "Не удалось открыть память голоса. Диктовка доступна без подсказок. "
        "Проверьте профиль Windows или очистите память в «Модель и голос».",
    )


@dataclass(frozen=True, slots=True)
class Phrase:
    heard: str = field(repr=False)
    command: str = field(repr=False)
    uses: int = 1

    @property
    def changed(self):
        return norm(self.heard) != norm(self.command)


class VoiceMemory:
    """Most recently confirmed first. One unambiguous correction per exact transcript."""

    def __init__(self, store: Store):
        self.store = store

    def enabled(self):
        return self.store.get("voice.learn", "1") == "1"

    def entries(self) -> tuple[Phrase, ...]:
        try:
            row = self.store.db.execute("SELECT content FROM voice_memory WHERE id=1").fetchone()
            if not row:
                return ()
            if not isinstance(row[0], bytes) or len(row[0]) > 256 * 1024:
                raise ValueError()
            data = json.loads(_open(row[0]))
            if not isinstance(data, list) or len(data) > LIMIT:
                raise ValueError()
            result = []
            for value in data:
                if not isinstance(value, list) or len(value) != 3:
                    raise ValueError()
                heard, command, uses = value
                if not all(
                    isinstance(s, str) and 0 < len(s) <= MAX_LENGTH for s in (heard, command)
                ):
                    raise ValueError()
                if type(uses) is not int or not 1 <= uses <= 1_000_000:
                    raise ValueError()
                result.append(Phrase(heard, command, uses))
            return tuple(result)
        except Exception:
            raise unavailable() from None

    @staticmethod
    def _save(db, entries):
        if not entries:
            db.execute("DELETE FROM voice_memory")
            return
        data = [[row.heard, row.command, row.uses] for row in entries[:LIMIT]]
        try:
            blob = _seal(json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode())
            db.execute("INSERT OR REPLACE INTO voice_memory(id,content) VALUES(1,?)", (blob,))
        except Exception:
            raise unavailable() from None

    def remember(self, heard: str, command: str) -> Phrase | None:
        if not self.enabled() or not eligible(command):
            return None
        command = " ".join(command.split())
        if not pairable(heard):
            # A gap or a negation must never become an alias for a command.
            heard = command
        heard = " ".join(heard.split())
        with self.store.write() as db:
            if not self.enabled():
                return None
            entries = self.entries()
            key = norm(heard)
            prior = next((row for row in entries if norm(row.heard) == key), None)
            count = prior.uses + 1 if prior and norm(prior.command) == norm(command) else 1
            entry = Phrase(heard, command, min(count, 1_000_000))
            self._save(db, [entry, *(row for row in entries if norm(row.heard) != key)])
            return entry

    def forget(self, record: Phrase):
        with self.store.write() as db:
            self._save(db, [row for row in self.entries() if row != record])

    def clear(self):
        # Clearing also works for profiles copied from another Windows user.
        try:
            with self.store.write() as db:
                db.execute("DELETE FROM voice_memory")
        except sqlite3.Error:
            raise unavailable() from None
