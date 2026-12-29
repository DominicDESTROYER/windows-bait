"""Local filesystem boundary. The same Windows name policy is tested on POSIX."""

import errno
import os
import re
import stat
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path

from byte.core.types import ByteError, FileRef, Identity, Root, changed

DOCUMENTS = {".txt", ".md", ".pdf", ".docx", ".xlsx", ".pptx", ".csv", ".json", ".png", ".jpg"}
SOURCES = {".c", ".cpp", ".h", ".py"}
_DEVICES = re.compile(r"(?:con|prn|aux|nul|conin\$|conout\$|(?:com|lpt)[0-9¹²³])", re.I)
_BAD = re.compile(r'[\\/:*?"<>|\x00-\x1f\x7f\u202a-\u202e\u2066-\u2069\ud800-\udfff]')


def check_name(name: str) -> None:
    if (
        not name
        or name[-1] in ". "
        or _BAD.search(name)
        or _DEVICES.fullmatch(name.partition(".")[0].rstrip())
        or len(name.encode("utf-16-le")) > 510
    ):
        raise ByteError("name", "Недопустимое имя для Windows. Укажите одно имя без пути.")


def local_path(path: Path) -> None:
    if not path.is_absolute() or ".." in path.parts or str(path).startswith(("\\\\", "//")):
        raise ByteError("path", "Выберите локальный абсолютный путь без переходов «..».")
    if os.name == "nt":
        import ctypes

        if not re.fullmatch(r"[a-zA-Z]:", path.drive) or ctypes.windll.kernel32.GetDriveTypeW(
            path.anchor
        ) not in {2, 3, 5, 6}:
            raise ByteError("path", "Выберите папку на локальном диске.")
    for name in path.parts[1:]:
        check_name(name)


def path_for(root: Root, relative: str) -> Path:
    if not relative:
        return root.path
    parts = relative.split("/")
    for name in parts:
        check_name(name)
    return root.path.joinpath(*parts)


def linked(info: os.stat_result) -> bool:
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def identity(info: os.stat_result) -> Identity:
    return Identity(info.st_dev, info.st_ino)


def snapshot(root: Root, relative: str, info: os.stat_result) -> FileRef:
    if linked(info) or not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)):
        raise ByteError("link", "Ссылки, точки повторной обработки и особые файлы запрещены.")
    return FileRef(
        root.id,
        root.revision,
        relative,
        identity(info),
        stat.S_ISDIR(info.st_mode),
        info.st_mtime_ns,
        info.st_size,
    )


def verify(ref: FileRef, info: os.stat_result) -> None:
    if (
        linked(info)
        or ref.identity != identity(info)
        or ref.is_dir != stat.S_ISDIR(info.st_mode)
        or not ref.is_dir
        and (
            not stat.S_ISREG(info.st_mode)
            or ref.size != info.st_size
            or ref.mtime_ns != info.st_mtime_ns
        )
    ):
        raise changed()


@contextmanager
def _windows_pin(path: Path, *, directory: bool = True) -> Iterator[None]:
    """Pin this component against rename/delete. Never follow a final reparse point."""
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    create = kernel.CreateFileW
    create.argtypes = (
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    )
    create.restype = wintypes.HANDLE
    close = kernel.CloseHandle
    close.argtypes = (wintypes.HANDLE,)
    query = kernel.GetFileInformationByHandleEx
    query.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD)
    # A metadata-only handle (0x80) does not participate in share checks. Include
    # FILE_TRAVERSE on directories and FILE_READ_DATA on regular files. Share
    # reads only on directories to prevent reparse edits and rename while in use.
    # OPEN_EXISTING, FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT.
    access = 0x80 | (0x20 if directory else 0x01)
    handle = create(str(path), access, 1 if directory else 3, None, 3, 0x02200000, None)
    if handle == wintypes.HANDLE(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        attrs = (wintypes.DWORD * 2)()
        if not query(handle, 9, attrs, ctypes.sizeof(attrs)):  # FileAttributeTagInfo
            raise ctypes.WinError(ctypes.get_last_error())
        if attrs[0] & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ByteError("link", "Доступ через ссылку или точку повторной обработки запрещён.")
        yield
    finally:
        close(handle)


@contextmanager
def pinned_directory(path: Path, root: Root | None = None) -> Iterator[int | None]:
    """Check all ancestors, including the root's parents, and keep them stable for I/O."""
    local_path(path)
    if root and not path.is_relative_to(root.path):
        raise ByteError("path", "Путь находится за пределами выбранной папки.")
    with ExitStack() as stack:
        current = Path(path.anchor)
        fd = None
        for index, part in enumerate(path.parts):
            if index:
                current /= part
            if os.name == "nt":
                stack.enter_context(_windows_pin(current))
                info = current.lstat()
            else:
                flags = os.O_DIRECTORY | os.O_NOFOLLOW | getattr(os, "O_PATH", os.O_RDONLY)
                try:
                    fd = os.open(part, flags, dir_fd=fd)
                except OSError as exc:
                    if exc.errno in {errno.ENOTDIR, errno.ELOOP}:
                        raise ByteError("link", "Ожидалась папка без ссылок.") from exc
                    raise
                stack.callback(os.close, fd)
                info = os.fstat(fd)
            if linked(info) or not stat.S_ISDIR(info.st_mode):
                raise ByteError("link", "Ожидалась папка без ссылок.")
            if root and current == root.path and identity(info) != root.identity:
                raise changed()
        yield fd


def root_identity(path: Path) -> Identity:
    with pinned_directory(path) as fd:
        return identity(path.lstat() if fd is None else os.fstat(fd))


@contextmanager
def checked(root: Root, ref: FileRef) -> Iterator[Path]:
    if ref.root_id != root.id or ref.revision != root.revision:
        raise changed()
    path = path_for(root, ref.relative)
    try:
        with ExitStack() as stack:
            stack.enter_context(pinned_directory(path if ref.is_dir else path.parent, root))
            if not ref.is_dir and os.name == "nt":
                stack.enter_context(_windows_pin(path, directory=False))
            verify(ref, path.lstat())
            yield path
    except FileNotFoundError as exc:
        raise changed() from exc


def folder_ref(root: Root, path: Path) -> FileRef:
    with pinned_directory(path, root):
        rel = path.relative_to(root.path).as_posix() if path != root.path else ""
        return snapshot(root, rel, path.lstat())


def child_relative(parent: FileRef, name: str) -> str:
    check_name(name)
    return f"{parent.relative}/{name}" if parent.relative else name


def existing(root: Root, parent: FileRef, name: str) -> FileRef | None:
    relative = child_relative(parent, name)
    try:
        return snapshot(root, relative, path_for(root, relative).lstat())
    except FileNotFoundError:
        return None


def alternative(root: Root, parent: FileRef, name: str, directory: bool) -> str:
    stem, suffix = (name, "") if directory else (Path(name).stem, Path(name).suffix)
    for n in range(2, 1002):
        candidate = f"{stem} ({n}){suffix}"
        if existing(root, parent, candidate) is None:
            return candidate
    raise ByteError("conflict", "Слишком много совпадений. Выберите другое имя.")


def create_new(root: Root, parent: FileRef, name: str, content: bytes, directory: bool) -> FileRef:
    """Exclusive creation only. Never truncate, replace, unlink or retry a partial write."""
    relative = child_relative(parent, name)
    path = path_for(root, relative)
    if not parent.is_dir:
        raise changed()
    with pinned_directory(path.parent, root) as fd:
        verify(parent, path.parent.lstat() if fd is None else os.fstat(fd))
        target = path if fd is None else name
        if directory:
            os.mkdir(target, dir_fd=fd)
            info = os.stat(target, dir_fd=fd, follow_symlinks=False)
        else:
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
            out = os.open(target, flags, 0o600, dir_fd=fd)
            try:
                with os.fdopen(out, "wb") as stream:
                    stream.write(content)
                    stream.flush()
                    os.fsync(stream.fileno())
                    written = os.fstat(stream.fileno())
                # Windows may update last-write time only on closing the writing handle.
                info = os.stat(target, dir_fd=fd, follow_symlinks=False)
                if identity(info) != identity(written) or info.st_size != len(content):
                    raise changed()
            except OSError as exc:
                reason = "На диске нет места." if exc.errno == errno.ENOSPC else "Сбой записи."
                raise ByteError(
                    "partial", f"{reason} Файл может быть неполным. Проверьте его."
                ) from exc
        return snapshot(root, relative, info)


def user_error(exc: Exception) -> ByteError:
    if isinstance(exc, ByteError):
        return exc
    if isinstance(exc, FileExistsError):
        return ByteError("conflict", "Имя уже занято. Выберите другое имя.")
    if isinstance(exc, PermissionError):
        return ByteError("access", "Windows отказала в доступе. Проверьте права на объект.")
    if isinstance(exc, FileNotFoundError):
        return ByteError("missing", "Объект не найден. Проверьте путь и подключение диска.")
    if isinstance(exc, OSError):
        if exc.errno == errno.ENOSPC:
            return ByteError("disk_full", "На диске нет свободного места.")
        if getattr(exc, "winerror", None) == 1155:
            return ByteError("association", "В Windows не выбрана программа для этого формата.")
        return ByteError("io", "Не удалось выполнить операцию. Проверьте путь и доступ к диску.")
    return ByteError("internal", "Не удалось выполнить действие. Повторите попытку.")


@contextmanager
def pinned_file(path: Path) -> Iterator[None]:
    with ExitStack() as stack:
        stack.enter_context(pinned_directory(path.parent))
        if os.name == "nt":
            stack.enter_context(_windows_pin(path, directory=False))
        yield
