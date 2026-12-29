"""Portable portions of T01–T05. Native Windows checks are listed in docs/WINDOWS.md."""

import os
import socket
from dataclasses import replace
from pathlib import Path

import pytest

from byte.ai.rules import Planner
from byte.core.context import Conversation
from byte.core.executor import Executor
from byte.core.types import ActionPlan, ByteError, Op, Preview, Rights
from byte.search.indexer import scan
from byte.storage.database import Store
from byte.windows.filesystem import folder_ref


def test_t01_offline_pdf_and_alias(monkeypatch, root, app_factory, launcher, store, executor):
    def unexpected(*args, **kwargs):
        pytest.fail("Offline commands must not call the network")

    monkeypatch.setattr(socket, "socket", unexpected)
    pdf = root.path / "Лекция.pdf"
    pdf.write_bytes(b"no metadata in the contents")
    (root.path / "Лекция.md").touch()
    assert scan(store, root)
    app = app_factory()
    store.bind("редактор", app.id)
    planner = Planner(store)
    results = planner.suggest("Найди PDF")
    assert [item.title for item in results.items] == ["Лекция.pdf"]
    assert results.choose and launcher.calls == []
    executor.execute(results.items[0].plan)
    command = planner.suggest("Байт,  открой   РЕДАКТОР")
    assert not command.choose
    executor.execute(command.items[0].plan)
    assert launcher.calls == [("open", pdf), ("launch", app.path, None)]


def test_t02_choice_and_persistent_alias(store, launcher, app_factory, executor):
    code = app_factory()
    studio = app_factory("devenv.exe", "Visual Studio")
    results = Planner(store).suggest("Запусти студию")
    assert results.choose and {item.plan.app for item in results.items} == {code, studio}
    assert not store.aliases() and not launcher.calls
    item = next(i for i in results.items if i.plan.app == studio)
    executor.execute(item.plan, remember=item.remember)
    assert launcher.calls == [("launch", studio.path, None)]
    store.close()
    reopened = Store(store.path)
    result = Planner(reopened).suggest("запусти СТУДИЮ")
    assert len(result.items) == 1 and not result.choose
    Executor(reopened, launcher).execute(result.items[0].plan)
    assert launcher.calls == [("launch", studio.path, None)] * 2
    reopened.close()


@pytest.mark.parametrize("replacement", [True, False])
def test_t03_order_and_rename(store, root, launcher, executor, replacement):
    physics = root.path / "Физика"
    physics.mkdir()
    for i in range(3):
        file = physics / f"Лабораторная {i}.pdf"
        file.write_text("test")
        os.utime(file, (1700000000 + i, 1700000000 + i))
    (root.path / "Лаба по химии.pdf").touch()
    scan(store, root)
    planner = Planner(store)
    results = planner.suggest("Открой последнюю лабу по физике")
    assert [i.title for i in results.items] == [f"Лабораторная {i}.pdf" for i in [2, 1, 0]]
    context = Conversation()
    context.show(results.refs)
    target = planner.suggest("Открой второй", context.snapshot()).items[0]
    assert target.title == "Лабораторная 1.pdf"
    old = Path(target.detail)
    old.rename(physics / "другое имя.pdf")
    if replacement:
        old.write_text("test")
        os.utime(old, (1700000001, 1700000001))
    scan(store, root)
    assert planner.suggest("Открой второй", context.snapshot()).items[0].plan == target.plan
    with pytest.raises(ByteError) as err:
        executor.execute(target.plan)
    assert err.value.code == "changed" and not launcher.calls


def test_t04_create_twice_rename_and_open_exact_result(root, store, executor, launcher):
    store.save_project("Neural Tycoon", root.id, root.path, None)
    item = Planner(store).suggest("Создай в проекте заметку “Идеи” и открой её").items[0]
    assert item.plan.op == Op.NOTE
    first = executor.preview(item.plan)
    old = root.path / "Идеи.md"
    assert first.path == old and not old.exists()
    executor.confirm(first)
    assert launcher.calls == [("open", old)]
    assert old.read_bytes() == first.content
    old.write_bytes(b"my original bytes")
    conflict = executor.preview(item.plan)
    assert conflict.conflict.name == old.name and conflict.alternative == "Идеи (2).md"
    fresh = executor.rename_conflict(conflict)
    assert fresh.path == root.path / "Идеи (2).md" and not fresh.path.exists()
    result = executor.confirm(fresh)
    assert result.target.name == "Идеи (2).md"
    assert launcher.calls == [("open", old), ("open", fresh.path)]
    assert old.read_bytes() == b"my original bytes" and fresh.path.read_bytes() == fresh.content


def test_t04_conflict_between_preview_and_commit(root, executor, store, launcher):
    plan = Planner(store).suggest("Создай заметку Идеи и открой её").items[0].plan
    preview = executor.preview(plan)
    preview.path.write_text("успели раньше", encoding="utf-8")
    conflict = executor.confirm(preview)
    assert isinstance(conflict, Preview) and conflict.alternative == "Идеи (2).md"
    assert not launcher.calls
    assert preview.path.read_text(encoding="utf-8") == "успели раньше"


@pytest.mark.parametrize("remove", [False, True])
def test_t05_revocation_after_preview(root, store, executor, launcher, remove):
    (root.path / "Лекция.pdf").touch()
    scan(store, root)
    assert store.db.execute("SELECT COUNT(*) FROM files").fetchone()[0] == 1
    preview = executor.preview(Planner(store).suggest("Создай папку ЛР4").items[0].plan)
    if remove:
        store.remove_root(root.id)
    else:
        store.update_root(root.id, Rights(False, False, False))
    with pytest.raises(ByteError) as err:
        executor.confirm(preview)
    assert err.value.code == "denied"
    assert store.db.execute("SELECT COUNT(*) FROM files").fetchone()[0] == 0
    assert not scan(store, root) and not launcher.calls and not preview.path.exists()
    assert not Planner(store).suggest("Найди PDF").items


def test_t05_link_swap_after_preview(tmp_path, root, store, executor, launcher):
    nested = root.path / "Подпапка"
    nested.mkdir()
    outside = tmp_path / "Вне корня"
    outside.mkdir()
    plan = Planner(store).suggest("Создай заметку Идеи и открой её").items[0].plan
    preview = executor.preview(replace(plan, target=folder_ref(root, nested)))
    nested.rename(root.path / "Старое")
    try:
        nested.symlink_to(outside, target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"Windows needs developer mode for symlinks: {exc}")
    if not nested.is_symlink() or not nested.exists():
        pytest.skip("This filesystem did not create an actual symbolic link")
    assert nested.samefile(outside)
    with pytest.raises(ByteError):
        executor.confirm(preview)
    assert not (outside / "Идеи.md").exists()
    assert not launcher.calls


def test_project_in_vs_code_and_in_explorer(root, app_factory, store, executor, launcher):
    code = app_factory()
    folder = root.path / "Neural Tycoon & тест"
    folder.mkdir()
    store.save_project("Neural Tycoon", root.id, folder, code.id)
    for command in ["Открой Neural Tycoon", "Открой этот проект в коде", "Открой проект в VS Code"]:
        item = Planner(store).suggest(command).items[0]
        assert item.plan.op == Op.PROJECT
        executor.execute(item.plan)
    executor.execute(Planner(store).suggest("Открой папку проекта Neural Tycoon").items[0].plan)
    assert launcher.calls == [("launch", code.path, folder)] * 3 + [("open", folder)]


def test_reveal_selected_and_expiration(root, store, executor, launcher):
    doc = root.path / "Лекция.txt"
    doc.touch()
    scan(store, root)
    now = [0]
    context = Conversation(lambda: now[0])
    planner = Planner(store)
    context.show(planner.suggest("Найди лекция").refs)
    context.select(context.snapshot().shown[0])
    choice = planner.suggest("Покажи его в папке", context.snapshot()).items[0]
    assert choice.plan == ActionPlan(Op.REVEAL, target=context.snapshot().selected)
    executor.execute(choice.plan)
    assert launcher.calls == [("reveal", doc)]
    now[0] = 600
    assert not planner.suggest("Покажи его в папке", context.snapshot()).items
