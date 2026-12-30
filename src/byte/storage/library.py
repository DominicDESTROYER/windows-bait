"""Portable definitions and local-only bindings, permissions and revision stamps."""

import json
import re
import sqlite3
from dataclasses import dataclass
from urllib.parse import urlsplit
from uuid import uuid4

from byte.core.spec import Scenario, parse_scenario, safe_text
from byte.core.types import ByteError, FileRef, Identity, changed, root_ref
from byte.search.text import norm
from byte.storage.database import Store
from byte.windows.hotkey import parse


def identifier():
    return "sc_" + uuid4().hex


def local_ref(ref: FileRef) -> str:
    """This snapshot belongs only to the local bindings column."""
    return "@" + json.dumps(
        [
            ref.root_id,
            ref.revision,
            ref.relative,
            ref.identity.encode(),
            ref.is_dir,
            ref.mtime_ns,
            ref.size,
        ],
        ensure_ascii=False,
        separators=(",", ":"),
    )


def resolve_ref(store: Store, key: str, folder: bool) -> FileRef:
    if key.startswith("@"):
        try:
            root, rev, relative, stamp, is_dir, mtime, size = json.loads(key[1:])
            if is_dir is not folder or rev != store.root(root).revision:
                raise changed()
            return FileRef(root, rev, relative, Identity.decode(stamp), is_dir, mtime, size)
        except (ValueError, TypeError, AttributeError) as exc:
            raise changed() from exc
    if not folder:
        raise changed()
    return root_ref(store.root(key))


@dataclass(frozen=True, slots=True)
class Entry:
    scenario: Scenario
    bindings: dict[str, str]
    revision: int = 0
    trusted: str = ""
    favourite: bool = False
    enabled: bool = True
    hotkey: str = ""

    def duplicate(self, name: str = "") -> "Entry":
        raw = self.scenario.model_dump(mode="json")
        raw.update(
            id=identifier(), name=(name or self.scenario.name + " · копия")[:100], phrases=[]
        )
        return Entry(parse_scenario(raw), dict(self.bindings))


def read_entry(row) -> Entry:
    return Entry(
        parse_scenario(row["definition"]),
        json.loads(row["bindings"]),
        row["revision"],
        row["trusted"],
        bool(row["favourite"]),
        bool(row["enabled"]),
        row["hotkey"],
    )


def imported(raw: bytes | str) -> Entry:
    value = parse_scenario(raw)
    # Even importing one's own export creates a new, untrusted draft.
    return Entry(value.model_copy(update={"id": identifier()}), {})


def https_url(url: str) -> str:
    try:
        parts = urlsplit(url)
        if (
            len(url) > 2048
            or parts.scheme != "https"
            or not parts.hostname
            or parts.username is not None
            or parts.password is not None
            or not url.lower().startswith("https://")
            or re.search(r'[\s\\<>"\x00-\x1f\x7f\u202a-\u202e\u2066-\u2069]', url)
            or re.search(r"%(?:00|0a|0d)", url, re.I)
            or not re.fullmatch(
                r"[a-z0-9._:\-\[\]]+", parts.hostname.encode("idna").decode("ascii"), re.I
            )
            or parts.port == 0
        ):
            raise ValueError()
    except (ValueError, UnicodeError) as exc:
        raise ByteError("url", "Нужен полный HTTPS-адрес без логина, пароля и пробелов.") from exc
    return url


@dataclass(frozen=True, slots=True)
class Site:
    id: str
    name: str
    url: str


class Library:
    def __init__(self, store: Store):
        self.store = store

    def entries(self, *, enabled=False) -> list[Entry]:
        rows = self.store.db.execute("SELECT * FROM scenarios ORDER BY favourite DESC,rowid")
        return [read_entry(row) for row in rows if row["enabled"] or not enabled]

    def match(self, text: str) -> list[Entry]:
        value = norm(text)
        return [
            e
            for e in self.entries(enabled=True)
            if value in {norm(p) for p in (e.scenario.name, *e.scenario.phrases)}
        ]

    def entry(self, key: str) -> Entry:
        row = self.store.db.execute("SELECT * FROM scenarios WHERE id=?", (key,)).fetchone()
        if row is None:
            raise ByteError("missing", "Сценарий больше не доступен.")
        return read_entry(row)

    def save(self, entry: Entry) -> Entry:
        sc = parse_scenario(entry.scenario.export())
        hotkey = parse(entry.hotkey).text if entry.hotkey else ""
        if hotkey and hotkey == self.store.get("hotkey", "Alt+Space"):
            raise ByteError("key", "Это сочетание открывает панель Байта. Выберите другое.")
        if not set(entry.bindings) <= set(sc.bindings()) or any(
            not isinstance(v, str) or not v or len(v) > 4096 for v in entry.bindings.values()
        ):
            raise ByteError("binding", "Проверьте локальные привязки сценария.")
        bindings = json.dumps(entry.bindings, ensure_ascii=False, sort_keys=True)
        try:
            with self.store.write() as db:
                row = db.execute("SELECT * FROM scenarios WHERE id=?", (sc.id,)).fetchone()
                if (row["revision"] if row else 0) != entry.revision:
                    raise ByteError("revision", "Сценарий изменён. Вернитесь к сохранённой версии.")
                # Never accept a trust flag from the caller.
                same = bool(
                    row
                    and row["definition"] == sc.export()
                    and row["bindings"] == bindings
                    and row["hotkey"] == hotkey
                    and row["enabled"] == entry.enabled
                )
                rev = entry.revision + int(not same)
                trusted = row["trusted"] if same else ""
                db.execute(
                    """INSERT INTO scenarios VALUES(?,?,?,?,?,?,?,?)
                 ON CONFLICT(id) DO UPDATE SET revision=excluded.revision,definition=excluded.definition,
                 bindings=excluded.bindings,trusted=excluded.trusted,favourite=excluded.favourite,
                 enabled=excluded.enabled,hotkey=excluded.hotkey""",
                    (
                        sc.id,
                        rev,
                        sc.export(),
                        bindings,
                        trusted,
                        entry.favourite,
                        entry.enabled,
                        hotkey,
                    ),
                )
                if not same:
                    db.execute("UPDATE schedules SET enabled=0 WHERE scenario_id=?", (sc.id,))
        except sqlite3.IntegrityError as exc:
            raise ByteError("key", "Это сочетание уже назначено другому сценарию.") from exc
        return self.entry(sc.id)

    def mark_trusted(self, entry: Entry, stamp: str) -> Entry:
        with self.store.write() as db:
            if (
                not entry.revision
                or not db.execute(
                    "UPDATE scenarios SET trusted=? WHERE id=? AND revision=? AND enabled=1",
                    (stamp, entry.scenario.id, entry.revision),
                ).rowcount
            ):
                raise ByteError("revision", "Проверьте и сохраните актуальную версию сценария.")
        return self.entry(entry.scenario.id)

    def remove(self, entry: Entry):
        with self.store.write() as db:
            if not db.execute(
                "DELETE FROM scenarios WHERE id=? AND revision=?",
                (entry.scenario.id, entry.revision),
            ).rowcount:
                raise changed()

    def sites(self) -> list[Site]:
        return [Site(*r) for r in self.store.db.execute("SELECT * FROM sites ORDER BY name,id")]

    def site(self, key: str) -> Site:
        row = self.store.db.execute("SELECT * FROM sites WHERE id=?", (key,)).fetchone()
        if not row:
            raise ByteError("site", "Укажите сохранённый сайт.")
        return Site(key, row["name"], https_url(row["url"]))

    def add_site(self, name: str, url: str) -> Site:
        try:
            safe_text(name)
            if len(name) > 100:
                raise ValueError()
        except ValueError as exc:
            raise ByteError("site", "Укажите короткое название сайта без адреса.") from exc
        site = Site(uuid4().hex, name.strip(), https_url(url.strip()))
        with self.store.write() as db:
            db.execute("INSERT INTO sites VALUES(?,?,?)", (site.id, site.name, site.url))
        return site

    def remove_site(self, key: str):
        with self.store.write() as db:
            db.execute("DELETE FROM sites WHERE id=?", (key,))
