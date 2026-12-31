"""Dialog-level Russian commands. This module never executes or contacts a service."""

import re
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta

from byte.ai.rules import Planner, Suggestions, unquote
from byte.core.context import Context
from byte.core.phrases import NEGATIVE, UNSUPPORTED
from byte.core.spec import Scenario, parse_scenario
from byte.core.templates import CODING, STUDY, TEMPLATES
from byte.core.types import ActionPlan, ByteError, Op, Template
from byte.music.provider import NAMES, Item
from byte.search.query import name_forms
from byte.search.text import alias_key, norm
from byte.storage.library import Entry, Library, identifier, local_ref
from byte.windows.catalog import match_apps, source_editor

PARTS = re.compile(
    r"(?:\s*[,;?!\.]\s*(?:(?:и|затем|потом|давай|после этого)\s+)?|"
    r"\s+(?:и(?:\s+затем)?|затем|потом|после этого)\s+)"
    r"(?=(?:запусти|открой|поставь|засеки|включи|создай|покажи|приостанови|сделай|"
    r"продолжи|следующий|дальше|назад|добавь|перейди|удали|терминал|установи|замени|отправь|"
    r"таймер|пауз[ау]|напомни|громкость|выполни|перезапиши)\b)",
    re.I,
)
NUMBER_WORDS = [
    "ноль",
    "один",
    "два",
    "три",
    "четыре",
    "пять",
    "шесть",
    "семь",
    "восемь",
    "девять",
    "десять",
    "одиннадцать",
    "двенадцать",
    "тринадцать",
    "четырнадцать",
    "пятнадцать",
    "шестнадцать",
    "семнадцать",
    "восемнадцать",
    "девятнадцать",
]
NUMBERS = {word: i for i, word in enumerate(NUMBER_WORDS)}
NUMBERS.update(
    одну=1,
    одна=1,
    две=2,
    двадцать=20,
    тридцать=30,
    сорок=40,
    пятьдесят=50,
    шестьдесят=60,
    семьдесят=70,
    восемьдесят=80,
    девяносто=90,
    сто=100,
)
ORDINALS = (
    "перв",
    "втор",
    "трет",
    "четверт",
    "пят",
    "шест",
    "седьм",
    "восьм",
    "девят",
    "десят",
    "одиннадцат",
    "двенадцат",
    "тринадцат",
    "четырнадцат",
    "пятнадцат",
    "шестнадцат",
    "семнадцат",
    "восемнадцат",
    "девятнадцат",
    "двадцат",
)


@dataclass(frozen=True, slots=True)
class Intent:
    kind: str
    title: str
    detail: str = ""
    entry: Entry | None = None
    values: dict = field(default_factory=dict)
    source: str = "Правило"
    key: str = ""
    provider: str = ""
    query: str = ""
    direct: bool = False
    choices: tuple["Intent", ...] = ()
    items: tuple[tuple[str, Item], ...] = ()
    target: object = None

    @property
    def signature(self):
        return (self.kind, self.title, self.detail, self.source, self.key)


def prompt(title: str, detail: str = "", *, key=""):
    return Intent("message", title, detail, key=key)


def choose(title: str, options: list[Intent]):
    return options[0] if len(options) == 1 else Intent("choose", title, choices=tuple(options[:5]))


def numeral(value: str) -> int | None:
    value = norm(value)
    if re.fullmatch(r"[0-9]{1,6}", value):
        return int(value)
    words = value.split()
    if not words or any(w not in NUMBERS for w in words):
        return None
    numbers = [NUMBERS[w] for w in words]
    if numbers == [0]:
        return 0
    if (
        len(numbers) > 3
        or any(n <= 0 for n in numbers)
        or any(
            not (a == 100 and b < 100 or 20 <= a < 100 and b < 10)
            for a, b in zip(numbers, numbers[1:], strict=False)
        )
    ):
        return None
    return sum(numbers)


def draft(name, steps, bindings=None, *, params=None, phrases=()):
    material = {
        "version": 1,
        "id": identifier(),
        "name": name,
        "phrases": list(phrases),
        "parameters": params or [],
        "steps": [{"id": f"s{i}", **step} for i, step in enumerate(steps, 1)],
    }
    return Entry(parse_scenario(material), dict(bindings or {}))


def single(title, step, detail="", *, direct=False, bindings=None, source="Правило", items=()):
    return Intent(
        "plan",
        title,
        detail,
        draft(title, [step], bindings),
        source=source,
        direct=direct,
        items=items,
    )


def from_action(plan: ActionPlan) -> Entry:
    """Save structure only. Typed note body and file contents never enter portable JSON."""
    target = plan.target
    if plan.op == Op.APP:
        return draft(
            "Открыть программу",
            [{"op": "app.launch", "app": "app.selected"}],
            {"app.selected": plan.app.id},
        )
    if plan.op == Op.PROJECT:
        return draft(
            "Открыть проект",
            [{"op": "project.open", "app": "app.editor", "project": "project.selected"}],
            {"app.editor": plan.app.id, "project.selected": plan.project.id},
        )
    if not target:
        raise ByteError("scenario", "Выберите план для сохранения.")
    ref = "folder.selected" if target.is_dir else "file.selected"
    bindings = {ref: target.root_id if not target.relative else local_ref(target)}
    if plan.creation:
        c = plan.creation
        step = {"op": plan.op.value, "folder": ref, "name": c.name, "open_after": c.open_after}
        if plan.op == Op.FOLDER:
            step["layout"] = c.layout
        else:
            step["template"] = "empty" if c.template == Template.TEXT else c.template.name.lower()
            step["separator"] = c.separator
        return draft(
            "Создать папку" if plan.op == Op.FOLDER else "Создать документ", [step], bindings
        )
    if target.is_dir:
        if plan.op == Op.REVEAL:
            raise ByteError("scenario", "Для сценария выберите открытие папки.")
        return draft("Открыть папку", [{"op": "folder.open", "folder": ref}], bindings)
    step = {"op": plan.op.value, "file": ref}
    if plan.op == Op.OPEN and plan.app:
        step["app"] = "app.editor"
        bindings["app.editor"] = plan.app.id
    return draft("Открыть документ", [step], bindings)


def as_template(store, sc: Scenario) -> Entry:
    bindings = {}
    if sc.id == CODING.id:
        projects = store.projects()
        key = store.get("project")
        project = next(
            (p for p in projects if p.id == key), projects[0] if len(projects) == 1 else None
        )
        if project:
            bindings["project.neural"] = project.id
            if project.app_id:
                bindings["app.vscode"] = project.app_id
        if not bindings.get("app.vscode") and (app := source_editor(store)):
            bindings["app.vscode"] = app.id
    return Entry(sc.model_copy(update={"id": identifier()}), bindings)


def lab_plan(store, text):
    parts = norm(text).strip(".!").split()
    if len(parts) < 2:
        return None
    name = " ".join(parts[:-1]).strip(" ,«»")
    token = parts[-1]
    number = numeral(token)
    if number is None:
        number = next((i for i, stem in enumerate(ORDINALS, 1) if token.startswith(stem)), None)
    if number is None or not 1 <= number <= 999:
        return None
    subjects = [
        r for r in store.roots() if r.rights.open and r.rights.create and name in name_forms(r.name)
    ]
    if not subjects:
        return prompt(
            "Не нашёл папку предмета",
            "Выберите папку с правами «Открывать» и «Создавать».",
            key="roots",
        )
    params = [p.model_dump(exclude_none=True) for p in STUDY.parameters]
    params.append(
        {"id": "number", "kind": "number", "label": "Номер лабораторной", "default": number}
    )
    steps = [s.model_dump(exclude_none=True) for s in STUDY.steps]
    steps[1]["name"] = "ЛР{number}.md"
    bindings = {}
    if editor := source_editor(store):
        steps[2]["app"] = "app.editor"
        bindings["app.editor"] = editor.id
    entry = draft("Лабораторная", steps, bindings, params=params)
    return choose(
        "Выберите папку предмета",
        [
            Intent(
                "plan",
                f"ЛР{number}.md · {r.name}",
                f"{r.path} · 25 мин",
                entry,
                {"subject": r.id, "number": number},
                source="Диалог",
            )
            for r in subjects
        ],
    )


def edit_plan(intent: Intent, text: str):
    if not intent.entry:
        return None
    key = norm(text).rstrip(".!")
    timer = re.fullmatch(
        r"вместо (\d{1,3})(?: мин\w*)? (?:поставь|установи|сделай) (\d{1,3})(?: мин\w*)?( и добавь музыку)?",
        key,
    )
    if not timer and key not in {"добавь музыку", "и добавь музыку"}:
        return None
    raw = intent.entry.scenario.model_dump(mode="json", exclude_none=True)
    values = intent.values.copy()
    if timer:
        old, new = int(timer[1]), int(timer[2])
        found = []
        for step in raw["steps"]:
            if step["op"] != "timer.start":
                continue
            minutes = step["minutes"]
            if isinstance(minutes, str):
                param = minutes.partition(".")[2]
                default = next(p.get("default") for p in raw["parameters"] if p["id"] == param)
                minutes = values.get(param, default)
            if minutes == old:
                found.append(step)
        if len(found) != 1 or not 1 <= new <= 180:
            return prompt(
                "Уточните таймер",
                "Нужен один таймер с указанной длительностью и новое время от 1 до 180 минут.",
            )
        found[0]["minutes"] = new
    if (not timer or timer[3]) and not any(s["op"] == "music.resume" for s in raw["steps"]):
        keys = {s["id"] for s in raw["steps"]}
        uid = next(f"m{i}" for i in range(1, 22) if f"m{i}" not in keys)
        raw["steps"].append(
            {"op": "music.resume", "id": uid, "provider": "yandex", "on_error": "continue"}
        )
    updated = Entry(parse_scenario(raw), dict(intent.entry.bindings))
    return Intent(
        "plan",
        updated.scenario.name,
        "Изменённый план",
        updated,
        values,
        source="Диалог",
        items=intent.items,
    )


def save_as(intent: Intent, name: str) -> Intent:
    if not intent.entry:
        raise ByteError("scenario", "Сначала составьте план.")
    raw = intent.entry.scenario.model_dump(mode="json")
    raw.update(id=identifier(), name=name, phrases=[name])
    transient = dict(intent.items)
    bindings = {k: v for k, v in intent.entry.bindings.items() if v not in transient}
    entry = Entry(parse_scenario(raw), bindings)
    return Intent(
        "edit", name, "Проверьте параметры, фразы и привязки", entry, intent.values, source="Диалог"
    )


def music_intent(text: str, default: str = "yandex"):
    key = norm(text).rstrip("!?.")
    provider = (
        "spotify"
        if re.search(r"\b(?:spotify|спотиф\w*)\b", key)
        else ("yandex" if re.search(r"\b(?:яндекс\w*|yandex)\b", key) else default)
    )
    key = re.sub(r"(?:\bв )?\b(?:spotify|спотиф\w*|яндекс\w*(?: музык\w*)?|yandex)\b", " ", key)
    key = norm(key.removeprefix("давай "))
    label = NAMES[provider]
    if key in {"мои плейлисты", "покажи мои плейлисты", "список плейлистов"}:
        return Intent("catalog", "Мои плейлисты", label, provider=provider, key="playlist")
    match = re.fullmatch(
        r"(найди|покажи|включи|запусти) (исполнителя|артиста|плейлист|альбом|трек|песню)(?: (.+))?",
        key,
    )
    if match:
        kind = {
            "исполнителя": "artist",
            "артиста": "artist",
            "плейлист": "playlist",
            "альбом": "album",
            "трек": "track",
            "песню": "track",
        }[match[2]]
        if not match[3]:
            return prompt("Укажите название", f"Например, «{match[1]} {match[2]} для работы».")
        query = unquote(match[3])
        return Intent(
            "playlist" if kind == "playlist" and match[1] in {"включи", "запусти"} else "catalog",
            f"Искать в {label}",
            query,
            provider=provider,
            key=kind,
            query=query,
        )
    volume = re.fullmatch(
        r"(?:поставь |установи )?громкость (?:музыки |плеера )?(?:на )?(\d{1,3})(?: ?%| процент\w*)?",
        key,
    )
    if volume:
        if int(volume[1]) > 100:
            return prompt("Задайте громкость от 0 до 100%")
        return single(
            f"Громкость музыки {volume[1]}%",
            {"op": "music.volume", "provider": provider, "percent": int(volume[1])},
            label,
            direct=True,
        )
    for op, caption, pattern in [
        ("state", "Что играет", r"что (?:сейчас )?играет|какой (?:сейчас )?трек"),
        (
            "pause",
            "Пауза",
            r"пауза|приостанови(?: музыку)?|поставь (?:музыку |воспроизведение )?на паузу|останови музыку",
        ),
        (
            "resume",
            "Продолжить музыку",
            r"продолжи(?: музыку| воспроизведение)?|включи музыку|возобнови (?:музыку|воспроизведение)|добавь музыку",
        ),
        ("next", "Следующий трек", r"дальше|следующ(?:ий|ую)(?: трек| песню)?|переключи трек"),
        ("previous", "Предыдущий трек", r"назад|предыдущ(?:ий|ую)(?: трек| песню)?"),
    ]:
        if re.fullmatch(pattern, key):
            return single(caption, {"op": "music." + op, "provider": provider}, label, direct=True)
    return None


def alarm_intent(text: str, now: datetime):
    key = norm(text).strip(" .!?")
    match = re.fullmatch(
        r"(?:сколько осталось(?: на таймере)?|(?:отмени|останови) таймер)(?: (.+))?", key
    )
    if match:
        return Intent(
            "timer_info" if key.startswith("сколько") else "timer_cancel",
            "Сколько осталось" if key.startswith("сколько") else "Отменить таймер",
            query=unquote(match[1] or ""),
        )
    match = re.fullmatch(
        r"(?:(?:поставь|запусти|установи) таймер|таймер|засеки)(?: на)? (.+?) мин(?:ут[уыа]?|ут)?(?: (.+))?",
        key,
    )
    if match:
        n = numeral(match[1])
        if n is None or not 1 <= n <= 180:
            return prompt("Длительность таймера — от 1 до 180 минут")
        label = unquote(match[2]) if match[2] else "Таймер"
        return single(
            f"Таймер на {n} мин",
            {"op": "timer.start", "minutes": n, "label": label},
            label,
            direct=True,
        )
    key = re.sub(r"^напомни(?: мне)?\s+", "", text.strip(), flags=re.I)
    relative = re.fullmatch(
        r"через (?:(\d{1,5}|[а-яё]+) )?(час(?:а|ов)?|минут[уыа]?|день|дня|дней)[ ,]+(.+)", key, re.I
    )
    absolute = re.fullmatch(r"(завтра|сегодня) в (\d{1,2})(?::(\d\d))?[ ,]+(.+)", key, re.I)
    if relative:
        n = numeral(relative[1]) if relative[1] else 1
        factor = (
            60
            if norm(relative[2]).startswith("час")
            else 1
            if norm(relative[2]).startswith("мин")
            else 1440
        )
        if not n or n * factor > 525600:
            return prompt("Выберите срок напоминания в пределах года")
        return single(
            "Создать напоминание",
            {"op": "reminder.add", "after_minutes": n * factor, "label": relative[3]},
            f"Через {n * factor} мин · {relative[3]}",
        )
    if absolute:
        try:
            when = (now + timedelta(days=int(norm(absolute[1]) == "завтра"))).replace(
                hour=int(absolute[2]), minute=int(absolute[3] or 0), second=0, microsecond=0
            )
        except ValueError:
            return prompt("Проверьте время напоминания")
        if when <= now:
            return prompt("Укажите будущее время напоминания")
        return single(
            "Создать напоминание",
            {"op": "reminder.add", "at": when.isoformat(timespec="minutes"), "label": absolute[4]},
            f"{when:%d.%m.%Y %H:%M} · {absolute[4]}",
        )
    return None


def compose(parts: list[Intent], name: str) -> Entry:
    steps = []
    bindings = {}
    for part in parts:
        if not part.entry:
            raise ByteError("scenario", "Выберите доступные действия для плана.")
        sc = part.entry.scenario
        if sc.parameters or len(sc.steps) != 1:
            raise ByteError("scenario", "Вложенные сценарии отключены. Соберите шаги в редакторе.")
        raw = sc.steps[0].model_dump(mode="json", exclude_none=True)
        index = len(steps) + 1
        raw["id"] = f"s{index}"
        for key, value in tuple(raw.items()):
            if key not in {"app", "project", "folder", "file", "site", "playlist"}:
                continue
            if value not in part.entry.bindings:
                raise ByteError("binding", "Выберите объект каждого шага.")
            symbol = value.split(".")[0] + f".s{index}"
            bindings[symbol] = part.entry.bindings[value]
            raw[key] = symbol
        if raw["op"].startswith("music."):
            raw["on_error"] = "continue"
        steps.append(raw)
    return draft(name, steps, bindings)


def can_use_model(text: str):
    return bool(
        re.search(
            r"\b(?:хочу|нуж\w*|можешь|помоги|давай|пора|пожалуйста|поработ\w*|засек\w*|перейди|включ\w*)\b",
            text,
            re.I,
        )
    )


class Router:
    def __init__(self, planner: Planner, now=datetime.now):
        self.planner = planner
        self.store = planner.store
        self.library = Library(self.store)
        self.now = now

    def _service(self, text):
        alarm = alarm_intent(text, self.now())
        if alarm:
            return alarm
        name = self.store.get("music.default", "yandex")
        music = music_intent(text, name if name in NAMES else "yandex")
        key = norm(text)
        if music:
            # "Запусти Альбом" may be the exact name of a local app. Only yield
            # an incomplete music prompt, never override a specific music request.
            if (
                music.kind == "message"
                and key.startswith("запусти ")
                and match_apps(self.store, key.removeprefix("запусти "))[0]
            ):
                return None
            return music
        site = re.fullmatch(r"(?:открой|перейди на)(?: сайт)? (.+)", key)
        if site:
            options = []
            for item in self.library.sites():
                if norm(item.name) == unquote(site[1]):
                    options.append(
                        single(
                            item.name,
                            {"op": "site.open", "site": "site.selected"},
                            item.url,
                            bindings={"site.selected": item.id},
                            source="Сайты",
                        )
                    )
            if options:
                return choose("Выберите сайт", options)
        return None

    def _compound(self, parts, context, cancelled, *, make_draft=False):
        if len(parts) > 20:
            return prompt("В плане может быть до 20 действий.")
        segments = []
        problems = []
        choices = []
        for i, part in enumerate(parts):
            if cancelled():
                raise ByteError("cancel", "Разбор отменён.")
            if UNSUPPORTED.search(part):
                problems.append(i + 1)
                continue
            option = self._service(part)
            if option:
                if option.kind == "plan":
                    segments.append(option)
                else:
                    problems.append(i + 1)
                continue
            view = self.planner.suggest(part, context, cancelled=cancelled)
            if not view.items or not re.match(
                r"^(?:открой|запусти|создай|сделай|покажи|подготовь)\b", part, re.I
            ):
                problems.append(i + 1)
                continue
            options = [
                Intent("plan", row.title, row.detail, from_action(row.plan), source=row.source)
                for row in view.items
            ]
            if view.choose or len(options) > 1:
                if choices:
                    return prompt(
                        "Уточните цели нескольких шагов",
                        "Дайте предметам однозначные имена или соберите план в редакторе.",
                        key="scenarios",
                    )
                choices = [(len(segments), o) for o in options]
            segments.append(options[0])
        if not segments:
            return prompt(
                "Не нашёл поддерживаемых шагов",
                "Открывайте программы, папки, документы и сайты или ставьте таймеры.",
                key="scenarios",
            )
        title = "Новый сценарий" if make_draft else "Составная команда"

        def combine(actions):
            entry = compose(actions, title)
            if problems:
                indexes = ", ".join(str(x) for x in problems)
                return Intent(
                    "edit",
                    "Требуется правка",
                    f"Не удалось добавить шаги {indexes}. Проверьте остальные действия в черновике.",
                    entry,
                )
            return Intent(
                "edit" if make_draft else "plan",
                title,
                "  ·  ".join(a.title for a in actions),
                entry,
            )

        if choices:
            alternatives = []
            for index, choice in choices:
                combined = combine([*segments[:index], choice, *segments[index + 1 :]])
                alternatives.append(replace(combined, title=choice.title, detail=choice.detail))
            return Intent("choose", "Уточните объект для плана", choices=tuple(alternatives))
        return combine(segments)

    def route(
        self,
        text: str,
        context: Context,
        previous: Intent | None = None,
        *,
        study=False,
        cancelled=lambda: False,
    ) -> Intent | Suggestions:
        text = re.sub(r"^\s*байт\s*(?:[,!]\s*|\s+)", "", text, flags=re.I).strip()
        key = norm(text).strip(" .!?")
        if not key or len(text) > 512 or key == "очистить контекст":
            return self.planner.suggest(text, context, cancelled=cancelled)
        if re.fullmatch(r"отмени таймер(?: .+)?", key) and not re.search(r"\bне\b", key):
            return alarm_intent(text, self.now())
        if NEGATIVE.search(text):
            return Suggestions(message="Действие отменено. Ничего не запущено.")
        if previous:
            edited = edit_plan(previous, text)
            if edited:
                return edited
        save = re.fullmatch(r"(?:сохрани|запомни)(?: это| план| сценарий)? как (.+)", text, re.I)
        if save:
            if previous and previous.entry:
                return save_as(previous, unquote(save[1]))
            return prompt(
                "Нет плана для сохранения", "Сначала выберите команду или составьте план."
            )
        if key in {
            "покажи в папке",
            "покажи его в папке",
            "покажи ее в папке",
            "покажи в проводнике",
        }:
            return self.planner.suggest(text, context, cancelled=cancelled)
        if key in {"скопируй путь", "скопировать путь", "скопируй его путь"}:
            if not context.selected:
                return prompt("Сначала выберите файл или папку в результатах.")
            return Intent(
                "copy", "Скопировать путь", context.selected.name, target=context.selected
            )
        if key in {"закрепи этот проект", "закрепи проект"}:
            project = next((x for x in self.store.projects() if x.id == context.project_id), None)
            if not project:
                return prompt("Сначала откройте нужный проект", key="projects")
            return Intent(
                "pin", "Сделать проект основным", project.name, key=project.id, target=project
            )
        forget = re.fullmatch(r"забудь псевдоним(?: (.+))?", key)
        if forget:
            targets = self.store.aliases()
            options = [
                Intent("forget", f"Забыть «{phrase}»", self.store.app(k).name, key=phrase, target=k)
                for phrase, k in targets.items()
                if not forget[1] or alias_key(unquote(forget[1])) == phrase
            ]
            if options:
                return choose("Выберите псевдоним", options)
            return prompt("Нет такого псевдонима", key="apps")
        if key in {"останови сценарий", "стоп сценарий", "стоп"}:
            return Intent("stop", "Остановить сценарий")
        if key in {"сценарии", "избранное", "мои сценарии", "покажи сценарии"}:
            entries = self.library.entries(enabled=True)
            if key == "избранное":
                entries = [e for e in entries if e.favourite]
            if entries:
                return Intent(
                    "choose", "Сценарии", choices=tuple(self.scenario(e) for e in entries[:5])
                )
            return prompt("Выберите или создайте сценарий", key="scenarios")
        if study:
            updated = lab_plan(self.store, text)
            if updated:
                return updated
        make = re.fullmatch(r"(?:сделай|создай) сценарий(?:,? который)?(?: (.+))?", text, re.I)
        if make:
            if not make[1]:
                return Intent("new", "Открыть редактор сценариев")
            text = make[1]
            for pattern, replacement in (
                (r"\bоткрывает\b", "открой"),
                (r"\bвключает\b", "включи"),
                (r"\bзапускает\b", "запусти"),
                (r"\bставит\b", "поставь"),
                (r"\bсоздаёт\b", "создай"),
            ):
                text = re.sub(pattern, replacement, text, flags=re.I)
            if norm(text) == "открой мой проект и включи музыку":
                template = as_template(self.store, CODING)
                raw = template.scenario.model_dump(mode="json")
                raw.update(
                    steps=[raw["steps"][0], raw["steps"][2]], phrases=[], name="Проект и музыка"
                )
                raw["steps"][0].pop("app", None)
                return Intent(
                    "edit",
                    "Проект и музыка",
                    "Проверьте проект и выбранный плеер",
                    Entry(
                        parse_scenario(raw),
                        {k: v for k, v in template.bindings.items() if k.startswith("project.")},
                    ),
                )
            return self._compound(PARTS.split(text), context, cancelled, make_draft=True)
        explicit = re.sub(r"^(?:запусти|выполни) сценарий ", "", key)
        if not UNSUPPORTED.search(explicit):
            explicit = unquote(explicit)
            matched = self.library.match(explicit)
            if matched:
                return choose("Выберите сценарий", [self.scenario(e) for e in matched])
            if key == "подготовь все для лабы":
                return Intent("study", "Учёба", "Укажите предмет и номер лабораторной")
            templates = [
                t for t in TEMPLATES if explicit in {norm(p) for p in (t.name, *t.phrases)}
            ]
            if templates and not any(
                norm(e.scenario.name) == norm(templates[0].name) for e in self.library.entries()
            ):
                return self.scenario(as_template(self.store, templates[0]), "Шаблон")
        if re.match(r"^(?:напомни|завтра|сегодня|через)\b", key):
            result = alarm_intent(text, self.now())
            if result:
                return result
        parts = PARTS.split(text)
        create_open = bool(
            len(parts) == 2
            and re.match(r"^(?:создай|создать|сделай|подготовь)\b", text, re.I)
            and re.fullmatch(r"открой(?: (?:его|е[её]|это|файл|папку))?", parts[-1], re.I)
        )
        if len(parts) > 1 and not create_open:
            return self._compound(parts, context, cancelled)
        if UNSUPPORTED.search(text):
            return Suggestions(message="Удаление, замена, отправка и исполнение кода недоступны.")
        extra = self._service(text)
        if extra:
            return extra
        view = self.planner.suggest(text, context, cancelled=cancelled)
        if (
            self.store.get("model.enabled") == "1"
            and can_use_model(text)
            and not re.match(r"^(?:найди|поищи|создай|сделай|подготовь)\b", key)
            and not (view.items and not view.choose)
        ):
            return Intent(
                "model",
                "Разобрать локально",
                self.store.get("model.name", "qwen3:4b"),
                source="Ollama",
                query=text,
                target=view,
            )
        return view

    @staticmethod
    def scenario(entry: Entry, source="Сценарий"):
        return Intent(
            "plan",
            entry.scenario.name,
            f"Шагов — {len(entry.scenario.steps)}" + (" · " + entry.hotkey if entry.hotkey else ""),
            entry,
            source=source,
        )
