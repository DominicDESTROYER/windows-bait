import csv
import io
import json
from dataclasses import replace
from datetime import date

import pytest

from byte.ai.rules import Planner
from byte.core.documents import FORMATS, generate, templates
from byte.core.types import ActionPlan, ByteError, Creation, Op, Template, root_ref
from byte.search.indexer import scan
from byte.storage.library import Library
from byte.windows.filesystem import SOURCES


@pytest.mark.parametrize("ext", list(FORMATS))
def test_round_trip_content_and_size(root, executor, store, launcher, ext):
    if ext in SOURCES:
        store.set_development(root.id, True)
        root = store.root(root.id)
    c = Creation("Заметки" + ext, Template.STARTER if ext in SOURCES else templates(ext)[0])
    preview = executor.preview(ActionPlan(Op.NOTE, root_ref(root), creation=c))
    assert not preview.path.exists()
    result = executor.confirm(preview)
    data = preview.path.read_bytes()
    assert data == preview.content and result.target.size == len(data) and not launcher.calls
    if ext == ".pdf":
        from pypdf import PdfReader

        pdf = PdfReader(io.BytesIO(data))
        assert "Заметки" in pdf.pages[0].extract_text() and "Задачи" in preview.sample
    elif ext == ".xlsx":
        import openpyxl

        book = openpyxl.load_workbook(io.BytesIO(data))
        assert book.active["A1"].value == "Задача"
        book.close()
    elif ext == ".docx":
        from docx import Document

        assert Document(io.BytesIO(data)).paragraphs[0].text == "Заметки"
    elif ext == ".json":
        assert json.loads(data) == {}
    else:
        assert data.decode("utf-8") == preview.sample


def test_safe_csv_and_xlsx():
    raw = 'Иван, "Пётр"\tВолга; Дон\t=1+2\n\tСолнце\t@'
    data, sample = generate(Creation("А.csv", Template.TEXT, raw, separator=";"), date.today())
    assert data.decode() == sample
    assert list(csv.reader(io.StringIO(sample), delimiter=";")) == [
        ['Иван, "Пётр"', "Волга; Дон", "'=1+2"],
        ["", "Солнце", "'@"],
    ]
    data, _ = generate(Creation("А.xlsx", Template.TEXT, raw), date.today())
    import openpyxl

    book = openpyxl.load_workbook(io.BytesIO(data))
    assert book.active["C1"].value == "=1+2" and book.active["C1"].data_type == "s"
    book.close()


@pytest.mark.parametrize("raw", ["{bad}", '{"a":1,"a":2}', "NaN", "1e9999", '{"a":1}{}'])
def test_json_invalid_no_write(root, executor, raw):
    with pytest.raises(ByteError):
        executor.preview(
            ActionPlan(Op.NOTE, root_ref(root), creation=Creation("1.json", Template.TEXT, raw))
        )
    assert not list(root.path.iterdir())


@pytest.mark.parametrize("ext", sorted(SOURCES))
def test_sources_require_dev_and_pinned_editor(store, root, app_factory, launcher, executor, ext):
    c = Creation("main" + ext, Template.STARTER, open_after=True)
    with pytest.raises(ByteError, match="разработки"):
        executor.preview(ActionPlan(Op.NOTE, root_ref(root), creation=c))
    store.set_development(root.id, True)
    plan = ActionPlan(Op.NOTE, root_ref(store.root(root.id)), creation=c)
    with pytest.raises(ByteError, match="VS Code"):
        executor.preview(plan)
    code = app_factory()
    with pytest.raises(ByteError):
        executor.preview(
            replace(plan, creation=replace(c, template=Template.TEXT, text="arbitrary"))
        )
    checked = executor.preview(plan)
    store.set_development(root.id, False)
    with pytest.raises(ByteError):
        executor.confirm(checked)
    assert not launcher.calls
    store.set_development(root.id, True)
    fresh = executor.preview(replace(plan, target=root_ref(store.root(root.id))))
    executor.confirm(fresh)
    assert launcher.calls == [("launch", code.path, fresh.path)]


def test_tree_and_exclusive_conflict(executor, root):
    plan = ActionPlan(Op.FOLDER, root_ref(root), creation=Creation("Код", layout="project"))
    preview = executor.preview(plan)
    assert all(x in preview.sample for x in ("src", "tests", "docs"))
    executor.confirm(preview)
    assert {p.name for p in preview.path.iterdir()} == {"src", "tests", "docs"}
    conflict = executor.preview(plan)
    assert conflict.conflict and conflict.alternative == "Код (2)"
    with pytest.raises(ByteError):
        executor.preview(replace(plan, creation=Creation("2", layout="../hello")))


def test_open_history_is_opt_in_and_clearable(executor, store, root):
    for name in ("А", "Б"):
        (root.path / (name + ".md")).write_text(name, encoding="utf-8")
    scan(store, root)
    planner = Planner(store)
    plans = [planner.suggest(f"Открой {n}.md").items[0].plan for n in ("А", "Б")]
    executor.execute(plans[1])
    assert not store.db.execute("SELECT * FROM opened").fetchall()
    store.put("history", "1")
    executor.execute(plans[0])
    last = planner.suggest("Открой последний открытый через Байта")
    assert last.items[0].plan.target.name == "А.md" and not last.choose
    store.clear_history()
    assert not store.db.execute("SELECT * FROM opened").fetchall()


@pytest.mark.parametrize(
    "url",
    [
        "http://example.org",
        "https://user:p@example.org",
        "https://x.ru\\@example.org",
        "file:///c:/broken",
        "https://x:outside",
        "https://x/%00",
    ],
)
def test_https_sites_only(store, url):
    with pytest.raises(ByteError):
        Library(store).add_site("Сайт", url)
