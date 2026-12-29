import errno
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import date

import pytest

from byte.ai.rules import Planner
from byte.core.executor import Executor
from byte.core.types import ActionPlan, ByteError, Creation, Op, Preview, Rights, Template, root_ref
from byte.search.indexer import scan
from byte.windows import filesystem as fs
from byte.windows.catalog import inspect_app, target_from_string


@pytest.mark.parametrize(
    "name",
    [
        "",
        ".",
        "..",
        "../Идеи.md",
        r"..\Идеи.md",
        "C:Идеи.md",
        r"C:\Идеи.md",
        r"\\server\share\x.md",
        "abc.txt:stream",
        "CON.md",
        "con .txt",
        "Aux",
        "NUL",
        "com1.txt",
        "LPT¹.txt",
        "prn.tar.md",
        "CONIN$.txt",
        "Идеи.",
        "Папка ",
        "a\x00b",
        "abc\n.md",
        "?",
        "*",
        '"',
        "<",
        "a|b",
        "a\u202eb.txt",
        "🙋" * 128,
    ],
)
def test_windows_names_portably_blocked(name):
    with pytest.raises(ByteError) as err:
        fs.check_name(name)
    assert err.value.code == "name"


@pytest.mark.parametrize("name", ["Документы (2)", "ЛР4", "чай & кофе.md", "com10.txt", "A" * 255])
def test_windows_names_allowed(name):
    fs.check_name(name)


@pytest.mark.parametrize(
    "ext",
    [
        ".exe",
        ".lnk",
        ".cmd",
        ".ps1",
        ".docm",
        ".xlsm",
        ".html",
        ".vbs",
        ".bat",
        ".url",
        ".scr",
        ".svg",
        ".pdf.exe",
    ],
)
def test_no_executables_or_active_documents(store, executor, launcher, root, ext):
    path = root.path / ("danger" + ext)
    path.touch()
    ref = fs.snapshot(root, path.name, path.stat())
    with pytest.raises(ByteError) as err:
        executor.execute(ActionPlan(Op.OPEN, ref))
    assert err.value.code == "format"
    assert not launcher.calls


@pytest.mark.parametrize(
    "cmd",
    [
        "Не запускай браузер",
        "Байт, не открывай вс код",
        "Не надо запускать код",
        "Установи редактор",
        "Запусти код и удали отчёт",
        "Открой код и запусти браузер",
        "Создай заметку Идеи и удали папку",
        "Создай заметку Идеи и запусти код",
        "Создай заметку Идеи и открой браузер",
        "Удали заметки",
        "Выполни команду",
        "Перезапиши файл",
        "Отправь документ",
    ],
)
def test_negative_or_unsupported_never_offer_launch(store, root, cmd, app_factory):
    code = app_factory()
    store.bind("браузер", code.id)
    assert not Planner(store).suggest(cmd).items


@pytest.mark.parametrize(
    "name",
    [
        "cmd.exe",
        "PowerShell.exe",
        "powershell_ise.exe",
        "wscript.exe",
        "python3.12.exe",
        "node.exe",
        "wt.exe",
        "Install.exe",
        "VSCodeUserSetup-x64-1.exe",
        "start.lnk",
        "php.exe",
        "mshta.exe",
    ],
)
def test_block_unsafe_catalog_entries(tmp_path, name):
    path = tmp_path / name
    path.touch()
    with pytest.raises(ByteError):
        inspect_app(path, approve=True)


def test_discovery_only_accepts_argument_free_shortcuts(tmp_path):
    exe = tmp_path / "My Application.exe"
    assert target_from_string(f'"{exe}"') == exe
    assert target_from_string(str(exe), "--new-window") is None
    assert target_from_string(f'"{exe}" --new-window') is None
    assert target_from_string(f"{exe} {exe}") is None
    assert target_from_string("relative.exe") is None


def test_program_replacement_requires_explicit_approval(app_factory, launcher, executor, store):
    code = app_factory()
    plan = ActionPlan(Op.APP, app=code)
    code.path.write_bytes(b"new")
    found = store.save_app(inspect_app(code.path, source="Реестр"))
    assert found == code
    with pytest.raises(ByteError) as err:
        executor.execute(plan)
    assert err.value.code == "app_changed"
    assert not launcher.calls
    updated = store.save_app(inspect_app(code.path, approve=True))
    assert code.id == updated.id
    with pytest.raises(ByteError):
        executor.execute(plan)
    executor.execute(ActionPlan(Op.APP, app=updated))
    assert launcher.calls == [("launch", code.path, None)]


def test_discovered_app_cannot_run_or_receive_alias_without_consent(
    app_factory, store, executor, launcher
):
    app = app_factory(approved=False)
    with pytest.raises(ByteError):
        executor.execute(ActionPlan(Op.APP, app=replace(app, approved=True)))
    with pytest.raises(ByteError):
        store.bind("новое", app.id)
    assert not launcher.calls and not store.aliases()
    trusted = executor.approve(app)
    executor.execute(ActionPlan(Op.APP, app=trusted))
    assert launcher.calls == [("launch", trusted.path, None)]


def test_code_as_folder_editor_or_project(store, app_factory, root, executor, launcher):
    code = app_factory()
    folder = root.path / "Код"
    folder.mkdir()
    source = folder / "main.py"
    source.touch()
    scan(store, root)
    project = store.save_project("Тест", root.id, folder, code.id)
    planner = Planner(store)
    for command in [
        "Открой вс код",
        "Открой папку с кодом",
        "Открой этот проект в коде",
        "Открой main.py",
    ]:
        executor.execute(planner.suggest(command).items[0].plan)
    assert launcher.calls == [
        ("launch", code.path, None),
        ("open", folder),
        ("launch", code.path, folder),
        ("launch", code.path, source),
    ]
    store.remove_project(project.id)
    with pytest.raises(ByteError):
        executor.execute(ActionPlan(Op.PROJECT, project.folder, code, project))


def test_same_name_project_and_program_requires_type(store, root, app_factory):
    app = app_factory("Neural.exe", "Neural Tycoon")
    store.save_project(app.name, root.id, root.path, None)
    view = Planner(store).suggest("Открой Neural Tycoon")
    assert view.choose and {i.plan.op for i in view.items} == {Op.OPEN, Op.APP}
    assert [i.plan.op for i in Planner(store).suggest("Запусти Neural Tycoon").items] == [Op.APP]


def test_project_cannot_silently_switch_editors(store, root, app_factory, executor, launcher):
    stable = app_factory()
    insiders = app_factory("Code - Insiders.exe", "VS Code Insiders")
    project = store.save_project("Тест", root.id, root.path, stable.id)
    with pytest.raises(ByteError) as err:
        executor.execute(ActionPlan(Op.PROJECT, project.folder, insiders, project))
    assert err.value.code == "project" and not launcher.calls


def test_windows_launch_uses_distinct_arguments(monkeypatch, tmp_path):
    from byte.windows import launcher

    calls = []
    adapter = launcher.WindowsLauncher()
    monkeypatch.setattr(adapter, "_windows", lambda: None)
    monkeypatch.setattr(launcher.subprocess, "Popen", lambda *a, **k: calls.append((a, k)))
    exe = tmp_path / "VS Code" / "Code.exe"
    folder = tmp_path / "Проект & заметки (1)"
    adapter.launch(exe, folder)
    ((args, kwargs),) = calls
    assert args == ([str(exe), str(folder)],)
    assert kwargs["executable"] == str(exe) and kwargs["shell"] is False


def test_open_only_and_create_only(store, root, launcher, executor):
    root = store.update_root(root.id, Rights(False, False, True))
    plan = ActionPlan(Op.NOTE, root_ref(root), creation=Creation("Тест.txt", Template.EMPTY))
    with pytest.raises(ByteError):
        executor.preview(replace(plan, creation=replace(plan.creation, open_after=True)))
    result = executor.confirm(executor.preview(plan))
    assert (root.path / "Тест.txt").read_bytes() == b""
    for op in [Op.OPEN, Op.REVEAL]:
        with pytest.raises(ByteError):
            executor.execute(ActionPlan(op, result.target))
    new = store.update_root(root.id, Rights(False, True, False))
    with pytest.raises(ByteError):
        executor.preview(replace(plan, target=root_ref(new)))
    assert not launcher.calls


def test_cannot_execute_creation_without_exact_current_preview(store, root, executor):
    plan = ActionPlan(Op.NOTE, root_ref(root), creation=Creation("Заметка.md"))
    with pytest.raises(ByteError):
        executor.execute(plan)
    preview = executor.preview(plan)
    for changed in [
        replace(preview, path=root.path / "Другая.md"),
        replace(preview, content=b"changed"),
        replace(preview, token="forged"),
    ]:
        with pytest.raises(ByteError):
            executor.confirm(changed)
    executor.cancel()
    with pytest.raises(ByteError):
        executor.confirm(preview)
    before = executor.preview(plan)
    after = executor.preview(plan)
    with pytest.raises(ByteError):
        executor.confirm(before)
    assert not preview.path.exists()
    executor.confirm(after)
    with pytest.raises(ByteError):
        executor.confirm(after)


def test_two_confirms_only_one_write(root, store, executor, launcher):
    plan = ActionPlan(Op.NOTE, root_ref(root), creation=Creation("Заметка.md", open_after=True))
    preview = executor.preview(plan)
    gate = threading.Barrier(2)

    def try_confirm():
        gate.wait(5)
        try:
            executor.confirm(preview)
            return "created"
        except ByteError as exc:
            return exc.code

    with ThreadPoolExecutor(2) as pool:
        results = [pool.submit(try_confirm) for _ in range(2)]
        assert sorted(f.result() for f in results) == ["created", "expired"]
    assert launcher.calls == [("open", preview.path)]


def test_preview_expiry_and_exact_text(store, root, launcher):
    now = [0]
    executor = Executor(store, launcher, clock=lambda: now[0], today=lambda: date(2026, 12, 29))
    plan = ActionPlan(Op.NOTE, root_ref(root), creation=Creation("Заметка.md"))
    preview = executor.preview(plan)
    assert "# Заметка\n\n29.12.2026\n\n## Задачи" in preview.content.decode()
    now[0] += 600
    with pytest.raises(ByteError) as err:
        executor.confirm(preview)
    assert err.value.code == "expired" and not preview.path.exists()
    custom = replace(plan, creation=Creation("Текст.txt", Template.TEXT, "Привет\nВторая строка"))
    executor.confirm(executor.preview(custom))
    assert (root.path / "Текст.txt").read_bytes() == "Привет\nВторая строка".encode()


def test_folder_conflict_and_no_silent_overwrite(store, root, executor, launcher):
    plan = Planner(store).suggest("Создай папку ЛР4").items[0].plan
    first = executor.confirm(executor.preview(plan))
    assert first.target.is_dir
    sentinel = root.path / "ЛР4" / "remains.txt"
    sentinel.touch()
    second = executor.preview(plan)
    assert second.alternative == "ЛР4 (2)"
    executor.confirm(executor.rename_conflict(second))
    assert (root.path / "ЛР4 (2)").is_dir() and sentinel.exists() and not launcher.calls


def test_race_at_exclusive_open(monkeypatch, root, executor, launcher):
    real = fs.create_new
    plan = ActionPlan(Op.NOTE, root_ref(root), creation=Creation("Новая.md", open_after=True))
    preview = executor.preview(plan)

    def race(*args):
        preview.path.write_bytes(b"winner")
        return real(*args)

    monkeypatch.setattr(fs, "create_new", race)
    conflict = executor.confirm(preview)
    assert isinstance(conflict, Preview) and conflict.conflict.name == "Новая.md"
    assert preview.path.read_bytes() == b"winner"
    assert not launcher.calls


def test_failed_disk_flush_reports_partial_and_skips_open(monkeypatch, root, executor, launcher):
    def full(_):
        raise OSError(errno.ENOSPC, "simulated")

    monkeypatch.setattr(fs.os, "fsync", full)
    plan = ActionPlan(Op.NOTE, root_ref(root), creation=Creation("Новая.md", open_after=True))
    with pytest.raises(ByteError) as err:
        executor.confirm(executor.preview(plan))
    assert err.value.code == "partial" and not launcher.calls


def test_open_failure_does_not_invalidate_created_result(monkeypatch, root, executor, launcher):
    def fail(_):
        raise PermissionError

    monkeypatch.setattr(launcher, "open", fail)
    plan = ActionPlan(Op.NOTE, root_ref(root), creation=Creation("Новая.md", open_after=True))
    preview = executor.preview(plan)
    result = executor.confirm(preview)
    assert result.target.name == "Новая.md"
    assert result.warning and preview.path.read_bytes() == preview.content


def test_root_replaced_after_preview(store, root, executor, launcher):
    plan = ActionPlan(Op.FOLDER, root_ref(root), creation=Creation("Внутри"))
    preview = executor.preview(plan)
    root.path.rename(root.path.with_name("Старая"))
    root.path.mkdir()
    with pytest.raises(ByteError):
        executor.confirm(preview)
    assert not preview.path.exists() and not launcher.calls


def test_forged_target_paths_and_extra_arguments(store, root, executor, app_factory, launcher):
    app = app_factory()
    folder = root_ref(root)
    for plan in [
        ActionPlan(Op.OPEN, replace(folder, relative="../x")),
        ActionPlan(Op.OPEN, replace(folder, relative=r"C:\Windows")),
        ActionPlan(Op.APP, folder, app),
        ActionPlan(Op.OPEN, folder, app),
        ActionPlan(Op.PROJECT, folder, app),
        ActionPlan("unknown", folder),
    ]:
        with pytest.raises(ByteError):
            executor.execute(plan)
    assert not launcher.calls
