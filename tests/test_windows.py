"""Win32-only adapter exercises. No real programs are launched, no real catalog is modified."""

import sys
import time

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Requires the Windows API")


def test_read_native_shell_links_only_without_arguments(tmp_path, monkeypatch):
    import pythoncom
    from win32com.shell import shell

    from byte.windows.catalog import _shortcuts

    target = tmp_path / "Программа.exe"
    target.touch()
    for title, arguments in (("Обычный", ""), ("С параметрами", "--open example")):
        shortcut = pythoncom.CoCreateInstance(
            shell.CLSID_ShellLink, None, pythoncom.CLSCTX_INPROC_SERVER, shell.IID_IShellLink
        )
        shortcut.SetPath(str(target))
        if arguments:
            shortcut.SetArguments(arguments)
        shortcut.QueryInterface(pythoncom.IID_IPersistFile).Save(str(tmp_path / f"{title}.lnk"), 1)
    monkeypatch.setattr(shell, "SHGetFolderPath", lambda *args: str(tmp_path))
    result = set(_shortcuts(lambda: False))
    assert result == {("Обычный", target, "Меню «Пуск»")}


@pytest.mark.parametrize("nested", [False, True])
def test_native_watch_and_recovery_of_missed_child_events(tmp_path, nested):
    from byte.windows.watch import DirectoryWatch

    sub = tmp_path / "Подпапка"
    sub.mkdir()
    watcher = DirectoryWatch(tmp_path)
    try:
        assert watcher.handle
        if nested:
            # Populate the same bounded fallback used by the scanner.
            watcher.track(sub, sub.stat().st_mtime_ns)
        ((sub if nested else tmp_path) / "новый.txt").touch()
        end = time.monotonic() + 3
        while not watcher.dirty():
            if time.monotonic() > end:
                pytest.fail("No directory notification")
            time.sleep(0.01)
    finally:
        watcher.close()


def test_windows_pins_refuse_parent_rename(tmp_path):
    from byte.windows.filesystem import pinned_directory

    folder = tmp_path / "Папка"
    folder.mkdir()
    new = tmp_path / "Новое имя"
    with pinned_directory(folder), pytest.raises(OSError):
        folder.rename(new)
    folder.rename(new)


def test_t05_windows_junction_is_not_an_allowed_folder(root, tmp_path, launcher, executor, store):
    """NTFS junctions work without granting the tests any extra privileges."""
    import _winapi

    from byte.ai.rules import Planner
    from byte.core.types import ByteError
    from byte.search.indexer import scan
    from byte.windows.filesystem import folder_ref

    outside = tmp_path / "Вне корня"
    outside.mkdir()
    (outside / "Конфиденциально.pdf").touch()
    link = root.path / "Соединение"
    try:
        _winapi.CreateJunction(str(outside), str(link))
    except OSError as exc:
        pytest.skip(f"NTFS directory junctions unavailable: {exc}")
    if not link.is_junction():
        pytest.skip("This filesystem did not create an NTFS junction")
    assert link.samefile(outside)
    assert scan(store, root)
    assert not Planner(store).suggest("Найди Конфиденциально").items
    with pytest.raises(ByteError):
        folder_ref(root, link)
    assert not launcher.calls


def test_duplicate_activates_first_instance(tmp_path, qtbot):
    from byte.ui.runtime import Instance

    first = Instance(tmp_path)
    second = Instance(tmp_path)
    try:
        assert first.acquire()
        with qtbot.waitSignal(first.activated, timeout=3000):
            assert not second.acquire()
    finally:
        first.close()
        second.close()


def test_real_qt_win32_message_and_registration(qapp, qtbot):
    """Run on a desktop or isolated virtual display, never in the offscreen plugin."""
    if qapp.platformName() != "windows":
        pytest.skip(f"Requires Qt native platform plugin, actual {qapp.platformName()!r}")
    import ctypes
    from ctypes import wintypes

    from byte.core.types import ByteError
    from byte.ui.runtime import NativeHost
    from byte.windows.hotkey import WM_HOTKEY

    first = NativeHost()
    second = NativeHost()
    qtbot.addWidget(first)
    qtbot.addWidget(second)
    try:
        try:
            first.hotkey.change("Ctrl+Alt+Shift+F9")
        except ByteError as exc:
            pytest.skip(f"Test key already reserved: {exc}")
        with pytest.raises(ByteError):
            second.hotkey.change("Ctrl+Alt+Shift+F9")
        user = ctypes.WinDLL("user32")
        user.PostMessageW.argtypes = (
            wintypes.HWND,
            wintypes.UINT,
            wintypes.WPARAM,
            wintypes.LPARAM,
        )
        # No keyboard injection. Check delivery of a synthetic WM_HOTKEY to our own HWND.
        with qtbot.waitSignal(first.activated, timeout=3000):
            assert user.PostMessageW(int(first.winId()), WM_HOTKEY, first.hotkey.key_id, 0)
        assert not first.shortcuts.sync({"focus": "Ctrl+Alt+Shift+F8"})
        key_id = next(iter(first.shortcuts.bindings))
        with qtbot.waitSignal(first.scenario, timeout=3000) as activation:
            assert user.PostMessageW(int(first.winId()), WM_HOTKEY, key_id, 0)
        assert activation.args == ["focus"]
        first.shortcuts.close()
        assert not first.shortcuts.target(key_id)
        first.hotkey.disable()
        assert second.hotkey.change("Ctrl+Alt+Shift+F9") == "Ctrl+Alt+Shift+F9"
    finally:
        first.release()
        second.release()
