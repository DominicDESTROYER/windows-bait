from datetime import datetime

import pytest

from byte.ai.commands import Router, as_template, from_action
from byte.ai.rules import Planner, Suggestions
from byte.core.context import Context
from byte.core.spec import parse_scenario
from byte.core.templates import REST, STUDY
from byte.core.types import ActionPlan, ByteError, Creation, Op, Template, root_ref
from byte.core.workflow import Runner
from byte.storage.library import Entry, Library


@pytest.fixture
def router(store):
    return Router(Planner(store), lambda: datetime(2026, 1, 1, 13, 35))


def test_dialog_study_followup_edit_and_save(router, root, store, launcher):
    root = store.update_root(root.id, root.rights, name="Электроника")
    context = Context()
    first = router.route("Подготовь всё для лабы", context)
    assert first.kind == "study"
    second = router.route("Электроника, четвёртая", context, study=True)
    assert second.values == {"subject": root.id, "number": 4}
    runner = Runner(store, launcher)
    plan = runner.prepare(second.entry, second.values)
    assert plan.steps[1].preview.path.name == "ЛР4.md" and plan.steps[3].action.service.value == 25
    third = router.route("Вместо 25 поставь 40 и добавь музыку", context, second)
    revised = runner.prepare(third.entry, third.values)
    assert (
        revised.steps[3].action.service.value == 40 and revised.steps[4].step.op == "music.resume"
    )
    saved = router.route("Сохрани как “Лаба”", context, third)
    assert saved.kind == "edit" and saved.entry.scenario.name == "Лаба"
    assert saved.entry.scenario.parameters[1].id == "number"
    assert not runner.library.entries() and not launcher.calls and not list(root.path.iterdir())


def test_study_and_guided_lab_coexist(router, root, store, launcher, app_factory):
    root = store.update_root(root.id, root.rights, name="Электроника")
    editor = app_factory()
    runner = Runner(store, launcher)
    saved = runner.library.save(as_template(store, STUDY))
    assert router.route("Учёба", Context()).entry == saved
    assert router.route("Подготовь всё для лабы", Context()).kind == "study"
    intent = router.route("Электроника, четвёртая", Context(), study=True)
    preview = runner.prepare(intent.entry, intent.values)
    assert preview.steps[2].action.app == editor
    assert editor.name in preview.steps[2].detail
    assert not launcher.calls
    runner.run(preview)
    assert launcher.calls == [
        ("open", root.path),
        ("launch", editor.path, root.path / "ЛР4.md"),
    ]


def test_document_editor_is_limited_to_text_and_approved_adapter(
    router, root, store, launcher, app_factory
):
    root = store.update_root(root.id, root.rights, name="Электроника")
    app_factory()
    other = app_factory("Other.exe", "Приложение")
    runner = Runner(store, launcher)
    intent = router.route("Электроника, четвёртая", Context(), study=True)
    preview = runner.prepare(Entry(intent.entry.scenario, {"app.editor": other.id}), intent.values)
    assert preview.steps[2].code == "editor"
    raw = intent.entry.scenario.model_dump(mode="json", exclude_none=True)
    raw["steps"][1]["name"] = "Таблица.xlsx"
    preview = runner.prepare(Entry(parse_scenario(raw), intent.entry.bindings), intent.values)
    assert preview.steps[2].error and not launcher.calls
    raw["steps"][2]["op"] = "document.reveal"
    with pytest.raises(ByteError, match="Шаг 3"):
        parse_scenario(raw)


@pytest.mark.parametrize(
    ("cmd", "n"),
    [
        ("Поставь таймер на 15 минут", 15),
        ("Таймер 1 минуту", 1),
        ("засеки сто двадцать две минуты", 122),
        ("поставь таймер на пятнадцать минут", 15),
    ],
)
def test_numerical_timer(router, cmd, n):
    x = router.route(cmd, Context())
    assert x.entry.scenario.steps[0].minutes == n


def test_reminders_are_text(router):
    x = router.route("Завтра в 9 открыть расписание", Context())
    assert not x.direct and x.entry.scenario.steps[0].at == "2026-01-02T09:00"
    y = router.route("Через час сдать отчёт", Context())
    assert (
        y.entry.scenario.steps[0].after_minutes == 60
        and y.entry.scenario.steps[0].label == "сдать отчёт"
    )
    assert router.route("Отмени таймер", Context()).kind == "timer_cancel"
    assert router.route("Сколько осталось?", Context()).kind == "timer_info"
    assert router.route("Поставь таймер на 181 минуту", Context()).kind == "message"


def test_compound_and_negation(store, router, app_factory, root):
    app = app_factory()
    store.bind("редактор", app.id)
    c = router.route("Открой редактор и поставь таймер на 10 минут", Context())
    assert c.kind == "plan" and not c.direct and len(c.entry.scenario.steps) == 2
    unsupported = router.route("Открой редактор и удали файл", Context())
    assert unsupported.kind == "edit" and len(unsupported.entry.scenario.steps) == 1
    assert isinstance(
        router.route("Не открывай редактор и запусти браузер", Context()), Suggestions
    )
    created = router.route("Создай заметку Идеи и открой её", Context())
    assert created.items[0].plan.creation.open_after


def test_scenario_creation_and_exact_phrase_collision(store, router, app_factory, root):
    app = app_factory()
    project = store.save_project("Neural Tycoon", root.id, root.path, app.id)
    phrase = "Сделай сценарий, который открывает мой проект и включает музыку"
    intent = router.route(phrase, Context())
    assert intent.kind == "edit" and project.id in intent.entry.bindings.values()
    coding = router.route("Байт, пора кодить", Context())
    assert coding.entry.bindings == {"app.vscode": app.id, "project.neural": project.id}
    lib = Library(store)
    one = lib.save(Entry(REST, {}))
    for command in ("Выполни сценарий Перерыв", "Запусти сценарий «Перерыв»"):
        assert router.route(command, Context()).entry == one
    raw = one.scenario.model_dump(mode="json")
    raw.update(id="other", name="Разминка")
    lib.save(Entry(parse_scenario(raw), {}))
    assert router.route("Перерыв", Context()).kind == "choose"


def test_compound_music_and_playlists(router):
    result = router.route("Что играет? Давай следующий", Context())
    assert [s.op for s in result.entry.scenario.steps] == ["music.state", "music.next"]
    play = router.route("Включи плейлист для работы", Context())
    assert play.kind == "playlist" and play.query == "для работы"
    volume = router.route("Громкость музыки 30%", Context())
    assert volume.entry.scenario.steps[0].percent == 30
    for cmd in ("Мои плейлисты", "Найди исполнителя Тест"):
        assert router.route(cmd, Context()).kind == "catalog"
    site = Library(router.store).add_site("Репозиторий проекта", "https://example.org")
    assert (
        router.route("Открой репозиторий проекта", Context()).entry.bindings["site.selected"]
        == site.id
    )


def test_user_text_never_enters_save_as(root):
    plan = ActionPlan(
        Op.NOTE, root_ref(root), creation=Creation("План.md", Template.TEXT, "Секретные заметки")
    )
    entry = from_action(plan)
    assert (
        "Секретные" not in entry.scenario.export() and entry.scenario.steps[0].template == "empty"
    )
