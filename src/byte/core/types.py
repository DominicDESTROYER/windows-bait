"""Values shared by the rule engine, catalog and executor. No Qt or OS calls."""

from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path, PurePosixPath


class ByteError(Exception):
    """Expected failure with a short, safe message for the user."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def denied() -> ByteError:
    return ByteError("denied", "Нет доступа. Проверьте разрешения в разделе «Папки».")


def changed() -> ByteError:
    return ByteError("changed", "Объект изменён или перемещён. Обновите результаты поиска.")


@dataclass(frozen=True, slots=True)
class Rights:
    search: bool = True
    open: bool = True
    create: bool = False


@dataclass(frozen=True, slots=True)
class Identity:
    # NTFS/ReFS can report a file ID wider than SQLite's signed 64 bits.
    device: int
    inode: int

    def encode(self) -> str:
        return f"{self.device}:{self.inode}"

    @classmethod
    def decode(cls, value: str) -> "Identity":
        a, b = value.split(":")
        return cls(int(a), int(b))


@dataclass(frozen=True, slots=True)
class Root:
    id: str
    path: Path
    name: str
    rights: Rights
    revision: int
    identity: Identity
    excludes: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class FileRef:
    """Snapshot, not a path string to be resolved later by search."""

    root_id: str
    revision: int
    relative: str
    identity: Identity
    is_dir: bool
    mtime_ns: int
    size: int

    @property
    def name(self) -> str:
        return PurePosixPath(self.relative).name


def root_ref(root: Root) -> FileRef:
    return FileRef(root.id, root.revision, "", root.identity, True, 0, 0)


@dataclass(frozen=True, slots=True)
class App:
    id: str
    name: str
    path: Path
    identity: Identity
    size: int
    mtime_ns: int
    approved: bool
    source: str

    @property
    def vscode(self) -> bool:
        return self.path.name.casefold() in {"code.exe", "code - insiders.exe"}


@dataclass(frozen=True, slots=True)
class Project:
    id: str
    name: str
    folder: FileRef
    app_id: str | None


class Op(StrEnum):
    OPEN = "document.open"
    REVEAL = "document.reveal"
    APP = "app.launch"
    PROJECT = "project.open"
    NOTE = "note.create"
    FOLDER = "folder.create"
    TIMER = "timer.start"
    REMINDER = "reminder.add"
    SITE = "site.open"
    STATE = "music.state"
    PAUSE = "music.pause"
    RESUME = "music.resume"
    NEXT = "music.next"
    PREVIOUS = "music.previous"
    VOLUME = "music.volume"
    PLAY = "music.play_context"


class Template(StrEnum):
    NOTE = "Заметка"
    TASKS = "Список задач"
    EMPTY = "Пустой файл"
    TEXT = "Свой текст"
    STARTER = "Заготовка кода"
    TABLE = "Таблица"


@dataclass(frozen=True, slots=True)
class Creation:
    name: str
    template: Template = Template.NOTE
    text: str = ""
    open_after: bool = False
    separator: str = ","
    layout: str = "empty"


@dataclass(frozen=True, slots=True)
class Service:
    """Local reference or device snapshot. Never a URL, shell argument or secret."""

    key: str = ""
    label: str = ""
    value: int = 0
    due: float = 0.0
    provider: str = ""
    device: str = ""
    account: str = ""
    open_link: bool = False
    stamp: str = ""


@dataclass(frozen=True, slots=True)
class ActionPlan:
    """Only these combinations are accepted by Validator; no free-form arguments."""

    op: Op
    target: FileRef | None = None
    app: App | None = None
    project: Project | None = None
    creation: Creation | None = None
    service: Service | None = None


@dataclass(frozen=True, slots=True)
class Preview:
    token: str
    plan: ActionPlan
    path: Path
    content: bytes
    conflict: FileRef | None = None
    alternative: str = ""
    sample: str = ""


@dataclass(frozen=True, slots=True)
class Result:
    message: str
    target: FileRef | None = None
    warning: str = ""
