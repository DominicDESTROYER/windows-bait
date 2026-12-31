"""Inventory trusted *locations*, not disks. A discovery is never an approval."""

import os
import re
import stat
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path
from uuid import uuid4

from byte.core.types import App, ByteError
from byte.search.text import alias_key, norm
from byte.storage.database import Store
from byte.windows.filesystem import identity, linked, local_path, pinned_directory

_BLOCKED = {
    "byteassistant",
    "cmd",
    "command",
    "powershell",
    "powershell_ise",
    "pwsh",
    "wt",
    "windowsterminal",
    "openconsole",
    "conhost",
    "wsl",
    "wslhost",
    "bash",
    "sh",
    "zsh",
    "git-bash",
    "mintty",
    "cscript",
    "wscript",
    "mshta",
    "rundll32",
    "regsvr32",
    "reg",
    "regedit",
    "msiexec",
    "winget",
    "choco",
    "msbuild",
    "installutil",
    "mmc",
    "control",
    "explorer",
    "taskmgr",
    "certutil",
    "curl",
    "schtasks",
    "wmic",
    "diskpart",
    "shutdown",
    "java",
    "javaw",
    "js",
    "node",
    "nodejs",
    "deno",
    "bun",
    "php",
    "perl",
    "ruby",
    "rubyw",
    "lua",
    "py",
    "pyw",
    "dotnet",
    "pip",
    "uv",
    "npx",
    "npm",
    "pipx",
    "squirrel",
    "git-cmd",
    "hyper",
    "alacritty",
    "wezterm",
    "wezterm-gui",
    "putty",
    "autoit3",
    "cmdkey",
    "ssh",
    "ftp",
    "telnet",
}
_UNSAFE = re.compile(
    r"setup|install|unins|updat|uninst|установ|удален|powershell|python|autohotkey|"
    r"^pwsh|^cmd[0-9._-]|terminal|^msiexec|^node[0-9._-]",
    re.I,
)


def inspect_app(
    path: Path, name: str = "", *, approve: bool = False, source: str = "Вручную"
) -> App:
    local_path(path)
    name = name.strip() or path.stem
    if (
        path.suffix.casefold() != ".exe"
        or path.stem.casefold() in _BLOCKED
        or _UNSAFE.search(norm(path.stem))
        or _UNSAFE.search(norm(name))
    ):
        raise ByteError(
            "unsafe_app", "Нужна обычная программа EXE без команд, установщиков и оболочек."
        )
    with pinned_directory(path.parent):
        info = path.lstat()
        if linked(info) or not stat.S_ISREG(info.st_mode):
            raise ByteError("unsafe_app", "Нужен прямой путь к EXE без ссылок.")
    return App(
        uuid4().hex, name, path, identity(info), info.st_size, info.st_mtime_ns, approve, source
    )


def verify_app(app: App) -> None:
    try:
        actual = inspect_app(app.path, app.name)
    except OSError as exc:
        raise ByteError("app_changed", "Программа недоступна. Проверьте её привязку.") from exc
    if (actual.identity, actual.size, actual.mtime_ns) != (app.identity, app.size, app.mtime_ns):
        raise ByteError(
            "app_changed", "Программа изменилась. Подтвердите её заново в «Программах»."
        )


def target_from_string(value: str, arguments: str = "") -> Path | None:
    """Parse only a bare, absolute executable. Never split a command line or resolve a link."""
    if arguments.strip():
        return None
    raw = os.path.expandvars(value.strip())
    if raw.startswith('"') and raw.endswith('"'):
        raw = raw[1:-1]
    if '"' in raw or "%" in raw or re.search(r"\.exe\s", raw, re.I):
        return None
    path = Path(raw)
    if not path.is_absolute() or path.suffix.casefold() != ".exe":
        return None
    return path


APP_PATHS = r"Software\Microsoft\Windows\CurrentVersion\App Paths"


def registry_views():
    import winreg

    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
            yield hive, view


def _registry(cancelled: Callable[[], bool]) -> Iterator[tuple[str, Path, str]]:
    import winreg

    for hive, view in registry_views():
        try:
            with winreg.OpenKey(hive, APP_PATHS, 0, winreg.KEY_READ | view) as paths:
                for idx in range(winreg.QueryInfoKey(paths)[0]):
                    if cancelled():
                        return
                    try:
                        entry = winreg.EnumKey(paths, idx)
                        with winreg.OpenKey(paths, entry, 0, winreg.KEY_READ | view) as key:
                            value, kind = winreg.QueryValueEx(key, None)
                            if kind in (winreg.REG_SZ, winreg.REG_EXPAND_SZ):
                                path = target_from_string(value)
                                if path:
                                    yield path.stem, path, "Реестр"
                    except (OSError, ValueError):
                        continue
        except OSError:
            continue


def start_folders() -> Iterator[Path]:
    import pythoncom
    from win32com.shell import shell, shellcon

    for csidl in (shellcon.CSIDL_PROGRAMS, shellcon.CSIDL_COMMON_PROGRAMS):
        try:
            folder = Path(shell.SHGetFolderPath(0, csidl, 0, 0))
            local_path(folder)
            yield folder
        except (ByteError, OSError, pythoncom.com_error):
            continue


def _shortcuts(cancelled: Callable[[], bool]) -> Iterator[tuple[str, Path, str]]:
    import pythoncom
    from win32com.shell import shell

    pythoncom.CoInitialize()
    try:
        for folder in start_folders():
            pending = [folder]
            while pending and not cancelled():
                parent = pending.pop()
                try:
                    with pinned_directory(parent), os.scandir(parent) as listing:
                        for item in listing:
                            if cancelled():
                                return
                            try:
                                if linked(item.stat(follow_symlinks=False)):
                                    continue
                                if item.is_dir(follow_symlinks=False):
                                    pending.append(Path(item.path))
                                    continue
                                if not item.name.casefold().endswith(".lnk"):
                                    continue
                                link = pythoncom.CoCreateInstance(
                                    shell.CLSID_ShellLink,
                                    None,
                                    pythoncom.CLSCTX_INPROC_SERVER,
                                    shell.IID_IShellLink,
                                )
                                link.QueryInterface(pythoncom.IID_IPersistFile).Load(item.path)
                                # SLGP_RAWPATH may contain ANSI replacement characters even
                                # for IShellLinkW. Recover only the link's *own* Unicode PIDL.
                                # Never call Resolve, run the shortcut or pass its arguments.
                                arguments = link.GetArguments() or ""
                                if arguments.strip():
                                    continue
                                raw, _ = link.GetPath(4)
                                if raw and "?" in raw:
                                    raw = shell.SHGetPathFromIDListW(link.GetIDList())
                                path = target_from_string(raw or "", arguments)
                                if path:
                                    yield Path(item.name).stem, path, "Меню «Пуск»"
                            except (OSError, TypeError, ValueError, pythoncom.com_error):
                                continue
                except (ByteError, OSError):
                    continue
    finally:
        pythoncom.CoUninitialize()


def discover(store: Store, cancelled: Callable[[], bool] = lambda: False) -> int:
    if os.name != "nt":
        return 0
    return ingest(store, (_shortcuts(cancelled), _registry(cancelled)), cancelled)


def ingest(
    store: Store,
    sources: Iterable[Iterable[tuple[str, Path, str]]],
    cancelled: Callable[[], bool] = lambda: False,
) -> int:
    known = {str(app.path).casefold() for app in store.apps()}
    count = 0
    for candidates in sources:
        for name, path, source in candidates:
            if cancelled():
                return count
            key = str(path).casefold()
            if key in known:
                continue
            try:
                app = inspect_app(path, name, source=source)
            except (ByteError, OSError, ValueError):
                continue
            count += int(store.register_discovery(app, cancelled))
            known.add(key)
    return count


def source_editor(store: Store) -> App | None:
    """Resolve the approved VS Code adapter without guessing among installations."""
    apps = [a for a in store.apps() if a.approved and a.vscode]
    selected = store.aliases().get("редактор")
    return apps[0] if len(apps) == 1 else next((a for a in apps if a.id == selected), None)


def match_apps(store: Store, phrase: str, *, partial: bool = False) -> tuple[list[App], str]:
    key = alias_key(phrase)
    aliases = store.aliases()
    if key in aliases:
        return [store.app(aliases[key])], "Псевдоним"
    apps = store.apps()
    direct = [a for a in apps if key in {norm(a.name), norm(a.path.stem)}]
    if direct:
        return direct, "Каталог"
    if key in {
        "код",
        "вс код",
        "вскод",
        "висуал студио код",
        "vs code",
        "vscode",
        "visual studio code",
        "редактор",
    }:
        return [a for a in apps if a.vscode], "Словарь"
    if key in {"студия", "studio"}:
        return [
            a
            for a in apps
            if a.vscode or a.path.name.casefold() == "devenv.exe" or "visual studio" in norm(a.name)
        ], "Словарь"
    if key in {"телега", "телеграм"}:
        return [a for a in apps if a.path.name.casefold() == "telegram.exe"], "Словарь"
    if key == "браузер":
        return [
            a
            for a in apps
            if a.path.name.casefold()
            in {"chrome.exe", "msedge.exe", "firefox.exe", "browser.exe", "opera.exe", "brave.exe"}
        ], "Словарь"
    if partial:
        return [a for a in apps if key in norm(a.name) or key in norm(a.path.stem)], "По имени"
    return [], "Каталог"
