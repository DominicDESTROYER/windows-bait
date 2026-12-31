"""One SQLite connection per thread. WAL readers never wait for a directory walk."""

import hashlib
import json
import sqlite3
import threading
import time
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from byte.core.types import App, ByteError, FileRef, Identity, Project, Rights, Root, denied
from byte.search.text import alias_key, norm, words
from byte.windows.filesystem import folder_ref, root_identity

_SCHEMA = """
BEGIN IMMEDIATE;
CREATE TABLE IF NOT EXISTS roots(
 id TEXT PRIMARY KEY, path TEXT UNIQUE NOT NULL, name TEXT NOT NULL, identity TEXT NOT NULL,
 can_search INTEGER NOT NULL, can_open INTEGER NOT NULL, can_create INTEGER NOT NULL,
 revision INTEGER NOT NULL DEFAULT 1, excludes TEXT NOT NULL DEFAULT '[]',
 generation INTEGER NOT NULL DEFAULT 0, state TEXT NOT NULL DEFAULT 'pending',
 updated REAL, detail TEXT NOT NULL DEFAULT '', count INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS files(
 root_id TEXT NOT NULL REFERENCES roots ON DELETE CASCADE,
 relative TEXT NOT NULL, name TEXT NOT NULL, extension TEXT NOT NULL, is_dir INTEGER NOT NULL,
 size INTEGER NOT NULL, mtime_ns INTEGER NOT NULL, identity TEXT NOT NULL,
 generation INTEGER NOT NULL, scanned REAL NOT NULL, normalized TEXT NOT NULL,
 stem TEXT NOT NULL, terms TEXT NOT NULL, path_terms TEXT NOT NULL,
 PRIMARY KEY(root_id, relative)) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS files_ext ON files(extension, mtime_ns DESC);
CREATE INDEX IF NOT EXISTS files_mtime ON files(mtime_ns DESC);
CREATE INDEX IF NOT EXISTS files_name ON files(normalized);
CREATE TABLE IF NOT EXISTS apps(
 id TEXT PRIMARY KEY, name TEXT NOT NULL, path TEXT NOT NULL, path_key TEXT UNIQUE NOT NULL,
 identity TEXT NOT NULL, size INTEGER NOT NULL, mtime_ns INTEGER NOT NULL,
 approved INTEGER NOT NULL, source TEXT NOT NULL, launch_type TEXT NOT NULL DEFAULT 'exe');
CREATE TABLE IF NOT EXISTS aliases(
 phrase TEXT PRIMARY KEY, app_id TEXT NOT NULL REFERENCES apps ON DELETE CASCADE);
CREATE TABLE IF NOT EXISTS projects(
 id TEXT PRIMARY KEY, name TEXT NOT NULL, root_id TEXT NOT NULL REFERENCES roots ON DELETE CASCADE,
 relative TEXT NOT NULL, identity TEXT NOT NULL, app_id TEXT REFERENCES apps ON DELETE RESTRICT);
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
PRAGMA user_version=1;
COMMIT;
"""

_MIGRATE_V2 = """
BEGIN IMMEDIATE;
CREATE TABLE scenarios(
 id TEXT PRIMARY KEY, revision INTEGER NOT NULL, definition TEXT NOT NULL, bindings TEXT NOT NULL,
 trusted TEXT NOT NULL DEFAULT '', favourite INTEGER NOT NULL DEFAULT 0,
 enabled INTEGER NOT NULL DEFAULT 1, hotkey TEXT NOT NULL DEFAULT '');
CREATE UNIQUE INDEX scenario_key ON scenarios(hotkey) WHERE enabled=1 AND hotkey<>'';
CREATE TABLE runs(
 id TEXT PRIMARY KEY, started REAL NOT NULL, state TEXT NOT NULL, duration_ms INTEGER);
CREATE TABLE step_results(
 run_id TEXT NOT NULL REFERENCES runs ON DELETE CASCADE, position INTEGER NOT NULL,
 op TEXT NOT NULL, started REAL NOT NULL, state TEXT NOT NULL,
 duration_ms INTEGER NOT NULL DEFAULT 0, code TEXT NOT NULL DEFAULT '',
 PRIMARY KEY(run_id,position));
CREATE INDEX runs_time ON runs(started);
CREATE TABLE timers(
 id TEXT PRIMARY KEY, kind TEXT NOT NULL, label TEXT NOT NULL, due REAL NOT NULL,
 app_id TEXT REFERENCES apps ON DELETE SET NULL, app_stamp TEXT NOT NULL);
CREATE INDEX timers_time ON timers(due);
CREATE TABLE schedules(
 scenario_id TEXT PRIMARY KEY REFERENCES scenarios ON DELETE CASCADE,
 due REAL NOT NULL, daily INTEGER NOT NULL, enabled INTEGER NOT NULL, revision INTEGER NOT NULL);
CREATE TABLE sites(id TEXT PRIMARY KEY, name TEXT NOT NULL, url TEXT NOT NULL);
CREATE TABLE playlists(id TEXT PRIMARY KEY, provider TEXT NOT NULL, account TEXT NOT NULL,
 item TEXT NOT NULL, label TEXT NOT NULL, UNIQUE(provider,account,item));
CREATE TABLE opened(
 root_id TEXT NOT NULL REFERENCES roots ON DELETE CASCADE, identity TEXT NOT NULL,
 last_opened REAL NOT NULL, PRIMARY KEY(root_id,identity));
CREATE TRIGGER root_changed AFTER UPDATE OF revision ON roots BEGIN
 UPDATE scenarios SET trusted='' WHERE trusted<>'';
 DELETE FROM opened WHERE root_id=NEW.id AND (NEW.can_open=0 OR NEW.can_search=0);
END;
CREATE TRIGGER root_removed AFTER DELETE ON roots BEGIN
 UPDATE scenarios SET trusted='' WHERE trusted<>'';
 DELETE FROM settings WHERE key='development.'||OLD.id;
END;
CREATE TRIGGER app_changed AFTER UPDATE ON apps BEGIN
 UPDATE scenarios SET trusted='' WHERE trusted<>'' AND
 (OLD.identity<>NEW.identity OR OLD.approved<>NEW.approved OR OLD.mtime_ns<>NEW.mtime_ns);
END;
CREATE TRIGGER app_removed AFTER DELETE ON apps BEGIN
 UPDATE scenarios SET trusted='' WHERE trusted<>'';
END;
CREATE TRIGGER project_saved AFTER INSERT ON projects BEGIN
 UPDATE scenarios SET trusted='' WHERE trusted<>'' AND instr(bindings,NEW.id)>0;
END;
CREATE TRIGGER project_removed AFTER DELETE ON projects BEGIN
 UPDATE scenarios SET trusted='' WHERE trusted<>'' AND instr(bindings,OLD.id)>0;
END;
CREATE TRIGGER site_removed AFTER DELETE ON sites BEGIN
 UPDATE scenarios SET trusted='' WHERE trusted<>'' AND instr(bindings,OLD.id)>0;
END;
PRAGMA user_version=2;
COMMIT;
"""

_MIGRATE_V3 = """
BEGIN IMMEDIATE;
CREATE TABLE hidden_apps(path_hash TEXT PRIMARY KEY) WITHOUT ROWID;
CREATE TABLE voice_memory(
 id INTEGER PRIMARY KEY CHECK (id=1), content BLOB NOT NULL);
PRAGMA user_version=3;
COMMIT;
"""


def _app_hash(key: str) -> str:
    return hashlib.sha256(key.casefold().encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class IndexState:
    root: Root
    state: str
    updated: float | None
    detail: str
    count: int


def root_from(row: sqlite3.Row) -> Root:
    rights = Rights(bool(row["can_search"]), bool(row["can_open"]), bool(row["can_create"]))
    return Root(
        row["id"],
        Path(row["path"]),
        row["name"],
        rights,
        row["revision"],
        Identity.decode(row["identity"]),
        tuple(json.loads(row["excludes"])),
    )


def app_from(row: sqlite3.Row) -> App:
    return App(
        row["id"],
        row["name"],
        Path(row["path"]),
        Identity.decode(row["identity"]),
        row["size"],
        row["mtime_ns"],
        bool(row["approved"]),
        row["source"],
    )


def file_from(row: sqlite3.Row) -> FileRef:
    return FileRef(
        row["root_id"],
        row["revision"],
        row["relative"],
        Identity.decode(row["identity"]),
        bool(row["is_dir"]),
        row["mtime_ns"],
        row["size"],
    )


def project_from(row: sqlite3.Row) -> Project:
    folder = FileRef(
        row["root_id"],
        row["revision"],
        row["relative"],
        Identity.decode(row["identity"]),
        True,
        0,
        0,
    )
    return Project(row["id"], row["name"], folder, row["app_id"])


def record(ref: FileRef, generation: int, now: float) -> tuple:
    name = ref.name
    path = Path(name)
    return (
        ref.root_id,
        ref.relative,
        name,
        "" if ref.is_dir else path.suffix.casefold(),
        ref.is_dir,
        ref.size,
        ref.mtime_ns,
        ref.identity.encode(),
        generation,
        now,
        norm(name),
        norm(name if ref.is_dir else path.stem),
        words(name),
        words(ref.relative),
    )


class Store:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self._local = threading.local()
        # Covers the last permission check and a single side effect as well as mutations.
        self.lock = threading.RLock()
        self.db.execute("PRAGMA journal_mode=WAL")
        version = self.db.execute("PRAGMA user_version").fetchone()[0]
        if version == 0:
            self.db.executescript(_SCHEMA)
            version = 1
        if version == 1:
            self.db.executescript(_MIGRATE_V2)
            version = 2
        if version == 2:
            self.db.executescript(_MIGRATE_V3)
        elif version != 3:
            raise ByteError("schema", "Для этой базы нужна более новая версия Байта.")

    @property
    def db(self) -> sqlite3.Connection:
        if not hasattr(self._local, "connection"):
            db = sqlite3.connect(self.path, isolation_level=None, timeout=5)
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            self._local.connection = db
        return self._local.connection

    def close(self) -> None:
        if hasattr(self._local, "connection"):
            self.db.close()
            del self._local.connection

    @contextmanager
    def write(self) -> Iterator[sqlite3.Connection]:
        with self.lock:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                yield self.db
                self.db.commit()
            except BaseException:
                self.db.rollback()
                raise

    def get(self, key: str, default: str = "") -> str:
        row = self.db.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return row[0] if row else default

    def put(self, key: str, value: str) -> None:
        with self.write() as db:
            db.execute("INSERT OR REPLACE INTO settings VALUES(?, ?)", (key, value))

    def development(self, key: str) -> bool:
        return self.get("development." + key) == "1"

    def set_development(self, key: str, value: bool) -> None:
        with self.write() as db:
            root = self.root(key)
            if self.development(key) != value:
                db.execute(
                    "INSERT OR REPLACE INTO settings VALUES(?,?)",
                    ("development." + key, str(int(value))),
                )
                db.execute("UPDATE roots SET revision=revision+1 WHERE id=?", (root.id,))

    def record_open(self, ref: FileRef) -> None:
        if not ref.is_dir and self.get("history") == "1":
            with self.write() as db:
                if self.root(ref.root_id).rights.search:
                    db.execute(
                        "INSERT OR REPLACE INTO opened VALUES(?,?,?)",
                        (ref.root_id, ref.identity.encode(), time.time()),
                    )

    def clear_history(self) -> None:
        with self.write() as db:
            db.execute("DELETE FROM opened")
            db.execute("DELETE FROM runs WHERE state<>'running'")

    def reset(self) -> None:
        """Only Byte metadata. Nothing under a user-selected root is touched."""
        with self.write() as db:
            for table in (
                "scenarios",
                "runs",
                "timers",
                "roots",
                "apps",
                "hidden_apps",
                "voice_memory",
                "sites",
                "playlists",
                "settings",
            ):
                db.execute("DELETE FROM " + table)

    def roots(self) -> list[Root]:
        return [root_from(row) for row in self.db.execute("SELECT * FROM roots ORDER BY rowid")]

    def states(self) -> list[IndexState]:
        return [
            IndexState(root_from(r), r["state"], r["updated"], r["detail"], r["count"])
            for r in self.db.execute("SELECT * FROM roots ORDER BY rowid")
        ]

    def root(self, root_id: str) -> Root:
        row = self.db.execute("SELECT * FROM roots WHERE id=?", (root_id,)).fetchone()
        if not row:
            raise denied()
        return root_from(row)

    def add_root(
        self,
        path: Path,
        rights: Rights | None = None,
        name: str = "",
        excludes: tuple[str, ...] = (),
    ) -> Root:
        rights = rights or Rights()
        stamp = root_identity(path)
        key = uuid4().hex
        name = name.strip() or path.name or str(path)
        with self.write() as db:
            for other in self.roots():
                if (
                    path.is_relative_to(other.path)
                    or other.path.is_relative_to(path)
                    or stamp == other.identity
                ):
                    raise ByteError(
                        "overlap",
                        f"Папки пересекаются с «{other.name}». "
                        "Выберите отдельный корень или добавьте проект внутри него.",
                    )
            db.execute(
                """INSERT INTO roots(id,path,name,identity,can_search,can_open,
                       can_create,excludes,state) VALUES(?,?,?,?,?,?,?,?,?)""",
                (
                    key,
                    str(path),
                    name,
                    stamp.encode(),
                    rights.search,
                    rights.open,
                    rights.create,
                    json.dumps(excludes),
                    "pending" if rights.search else "off",
                ),
            )
        return self.root(key)

    def update_root(
        self,
        key: str,
        rights: Rights,
        name: str | None = None,
        excludes: tuple[str, ...] | None = None,
    ) -> Root:
        with self.write() as db:
            before = self.root(key)
            excludes = before.excludes if excludes is None else excludes
            db.execute(
                """UPDATE roots SET can_search=?, can_open=?, can_create=?, name=?,
                          revision=revision+1, generation=generation+1, excludes=?, state=?,
                          detail='' WHERE id=?""",
                (
                    rights.search,
                    rights.open,
                    rights.create,
                    (name or "").strip() or before.name,
                    json.dumps(excludes),
                    "pending" if rights.search else "off",
                    key,
                ),
            )
            if not rights.search or excludes != before.excludes:
                db.execute("DELETE FROM files WHERE root_id=?", (key,))
                db.execute("UPDATE roots SET count=0, updated=NULL WHERE id=?", (key,))
            if not rights.create:
                db.execute("DELETE FROM settings WHERE key='notes' AND value=?", (key,))
        return self.root(key)

    def remove_root(self, key: str) -> None:
        with self.write() as db:
            db.execute("DELETE FROM settings WHERE key='notes' AND value=?", (key,))
            db.execute(
                """DELETE FROM settings WHERE key='project' AND value IN
                       (SELECT id FROM projects WHERE root_id=?)""",
                (key,),
            )
            db.execute("DELETE FROM roots WHERE id=?", (key,))

    def clear_index(self) -> None:
        with self.write() as db:
            db.execute(
                "UPDATE roots SET generation=generation+1, count=0, updated=NULL, "
                "state=CASE WHEN can_search THEN 'pending' ELSE 'off' END, detail=''"
            )
            db.execute("DELETE FROM files")

    def start_scan(self, root: Root) -> int | None:
        with self.write() as db:
            row = db.execute(
                """UPDATE roots SET state='scanning',generation=generation+1,detail=''
                     WHERE id=? AND revision=? AND can_search=1 RETURNING generation""",
                (root.id, root.revision),
            ).fetchone()
            return row[0] if row else None

    @staticmethod
    def _active(db: sqlite3.Connection, root: Root, generation: int) -> bool:
        return bool(
            db.execute(
                """SELECT 1 FROM roots WHERE id=? AND revision=?
                    AND generation=? AND can_search=1""",
                (root.id, root.revision, generation),
            ).fetchone()
        )

    def batch(self, root: Root, generation: int, entries: Iterable[FileRef]) -> bool:
        now = time.time()
        rows = [
            record(entry, generation, now)
            for entry in entries
            if entry.root_id == root.id and entry.revision == root.revision
        ]
        with self.write() as db:
            # A canceled worker must never repopulate an index after revocation.
            if not self._active(db, root, generation):
                return False
            db.executemany("INSERT OR REPLACE INTO files VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
            return True

    def finish_scan(self, root: Root, generation: int, state: str, detail: str = "") -> bool:
        with self.write() as db:
            if not self._active(db, root, generation):
                return False
            if state == "ready":
                db.execute(
                    "DELETE FROM files WHERE root_id=? AND generation<>?", (root.id, generation)
                )
            db.execute(
                """UPDATE roots SET state=?,detail=?, updated=CASE WHEN ?='ready'
                       THEN ? ELSE updated END, count=(SELECT COUNT(*) FROM files WHERE root_id=?)
                       WHERE id=?""",
                (state, detail, state, time.time(), root.id, root.id),
            )
            return True

    def apps(self, *, recent_first: bool = False) -> list[App]:
        order = "rowid DESC" if recent_first else "name,id"
        return [app_from(row) for row in self.db.execute("SELECT * FROM apps ORDER BY " + order)]

    def app(self, key: str) -> App:
        row = self.db.execute("SELECT * FROM apps WHERE id=?", (key,)).fetchone()
        if not row:
            raise ByteError("app", "Укажите программу заново в разделе «Программы».")
        return app_from(row)

    def register_discovery(self, app: App, cancelled) -> bool:
        """Re-check preferences under the same lock as a concurrent removal/reset."""
        if app.approved:
            raise ValueError("Discovery cannot approve an app")
        with self.lock:
            if (
                cancelled()
                or self.db.execute(
                    "SELECT 1 FROM hidden_apps WHERE path_hash=?", (_app_hash(str(app.path)),)
                ).fetchone()
            ):
                return False
            return self.save_app(app).id == app.id

    def save_app(self, app: App) -> App:
        key = str(app.path).casefold()
        with self.write() as db:
            old = db.execute("SELECT * FROM apps WHERE path_key=?", (key,)).fetchone()
            if old and not app.approved:
                return app_from(old)  # discovery can never replace an approved target
            if app.approved:
                db.execute("DELETE FROM hidden_apps WHERE path_hash=?", (_app_hash(key),))
            app_id = old["id"] if old else app.id
            db.execute(
                """INSERT INTO apps(id,name,path,path_key,identity,size,mtime_ns,approved,source)
                       VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET
                       name=excluded.name,identity=excluded.identity,size=excluded.size,
                       mtime_ns=excluded.mtime_ns,approved=excluded.approved,source=excluded.source""",
                (
                    app_id,
                    app.name,
                    str(app.path),
                    key,
                    app.identity.encode(),
                    app.size,
                    app.mtime_ns,
                    app.approved,
                    app.source,
                ),
            )
        return self.app(app_id)

    def remove_app(self, key: str) -> None:
        with self.write() as db:
            if db.execute("SELECT 1 FROM projects WHERE app_id=?", (key,)).fetchone():
                raise ByteError("in_use", "Сначала измените редактор в привязанных проектах.")
            row = db.execute("SELECT path_key FROM apps WHERE id=?", (key,)).fetchone()
            if row:
                db.execute("INSERT OR IGNORE INTO hidden_apps VALUES (?)", (_app_hash(row[0]),))
                db.execute("DELETE FROM apps WHERE id=?", (key,))

    def hidden_apps(self) -> int:
        return self.db.execute("SELECT COUNT(*) FROM hidden_apps").fetchone()[0]

    def restore_apps(self) -> None:
        with self.write() as db:
            db.execute("DELETE FROM hidden_apps")

    def aliases(self) -> dict[str, str]:
        return dict(self.db.execute("SELECT phrase,app_id FROM aliases ORDER BY phrase"))

    def bind(self, phrase: str, app_id: str) -> None:
        key = alias_key(phrase)
        if not key or len(key) > 80:
            raise ByteError("alias", "Задайте псевдоним длиной от 1 до 80 символов.")
        with self.write() as db:
            if not self.app(app_id).approved:
                raise ByteError("app", "Сначала подтвердите программу.")
            db.execute("INSERT OR REPLACE INTO aliases VALUES(?, ?)", (key, app_id))

    def forget(self, phrase: str) -> None:
        with self.write() as db:
            db.execute("DELETE FROM aliases WHERE phrase=?", (alias_key(phrase),))

    def projects(self) -> list[Project]:
        return [
            project_from(r)
            for r in self.db.execute(
                "SELECT p.*,r.revision FROM projects p JOIN roots r ON p.root_id=r.id ORDER BY p.rowid"
            )
        ]

    def save_project(
        self, name: str, root_id: str, path: Path, app_id: str | None, key: str = ""
    ) -> Project:
        with self.write() as db:
            root = self.root(root_id)
            if not root.rights.open:
                raise denied()
            if app_id:
                app = self.app(app_id)
                if not app.approved or not app.vscode:
                    raise ByteError("editor", "Для папки нужен подтверждённый VS Code.")
            folder = folder_ref(root, path)
            key = key or uuid4().hex
            name = name.strip() or path.name or root.name
            db.execute(
                "INSERT OR REPLACE INTO projects VALUES(?,?,?,?,?,?)",
                (key, name, root_id, folder.relative, folder.identity.encode(), app_id),
            )
        return Project(
            key,
            name,
            FileRef(root_id, root.revision, folder.relative, folder.identity, True, 0, 0),
            app_id,
        )

    def remove_project(self, key: str) -> None:
        with self.write() as db:
            db.execute("DELETE FROM settings WHERE key='project' AND value=?", (key,))
            db.execute("DELETE FROM projects WHERE id=?", (key,))
