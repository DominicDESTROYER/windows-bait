"""Versioned, portable scenario format. No paths, executable arguments or local trust."""

import json
import re
from collections.abc import Mapping
from typing import Annotated, Literal, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    ValidationError,
    field_validator,
    model_validator,
)

from byte.core.types import ByteError
from byte.search.text import norm

Slug = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_-]{0,47}$")]
Label = Annotated[str, StringConstraints(min_length=1, max_length=100)]
Name = Annotated[str, StringConstraints(min_length=1, max_length=255)]
NumberRef = Annotated[str, StringConstraints(pattern=r"^param\.[a-z][a-z0-9_-]{0,47}$")]
Minutes = Annotated[int, Field(ge=1, le=180)]
Reference = Annotated[
    str,
    StringConstraints(
        pattern=r"^(app|project|folder|file|site|playlist|param|result)\.[a-z][a-z0-9_-]{0,47}$"
    ),
]
ProviderId = Literal["yandex", "spotify"]
MAX_JSON = 128 * 1024
SLOT = re.compile(r"\{([a-z][a-z0-9_-]{0,47})\}")
UNSAFE_TEXT = re.compile(
    r"[\x00-\x1f\x7f\u202a-\u202e\u2066-\u2069\ud800-\udfff]|"
    r"[a-z]:[\\/]|\\\\|(?:^|[\s('\"«])(?:\.\.?[\\/]|/\S)|(?:https?|file)://|(?:access_token|refresh_token|client_secret)\b|"
    r"\bBearer\s+\S+|(?:^|\s)y0_[a-z0-9_-]{12,}",
    re.I,
)


def safe_text(value: str) -> str:
    if not value.strip() or UNSAFE_TEXT.search(value):
        raise ValueError("Используйте обычный текст без путей, ссылок и секретов.")
    return value


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, str_strip_whitespace=True)

    @model_validator(mode="after")
    def check_text(self) -> Self:
        for field in type(self).model_fields:
            value = getattr(self, field)
            if isinstance(value, str):
                safe_text(value)
        return self


class Parameter(Strict):
    id: Slug
    kind: Literal["text", "number", "date", "project", "folder"]
    label: Label
    default: Label | int | None = None

    @model_validator(mode="after")
    def check_default(self) -> Self:
        if self.id == "today":
            raise ValueError("Имя today зарезервировано для текущей даты.")
        if self.default is not None:
            if self.kind in ("project", "folder") or (self.kind == "number") != isinstance(
                self.default, int
            ):
                raise ValueError("Тип значения по умолчанию не совпадает с параметром.")
            if self.kind == "date":
                from datetime import date

                date.fromisoformat(str(self.default))
        return self


class StepBase(Strict):
    id: Slug
    on_error: Literal["stop", "continue"] = "stop"


class LaunchStep(StepBase):
    op: Literal["app.launch"]
    app: Reference


class ProjectStep(StepBase):
    op: Literal["project.open"]
    project: Reference
    app: Reference | None = None


class FolderStep(StepBase):
    op: Literal["folder.open"]
    folder: Reference


class DocumentStep(StepBase):
    op: Literal["document.open"]
    file: Reference
    app: Reference | None = None


class RevealStep(StepBase):
    op: Literal["document.reveal"]
    file: Reference


class CreateStep(StepBase):
    op: Literal["note.create"]
    folder: Reference
    name: Name
    template: Literal["note", "empty", "tasks", "starter", "table"] = "note"
    open_after: bool = False
    separator: Literal[",", ";"] = ","


class MakeFolderStep(StepBase):
    op: Literal["folder.create"]
    folder: Reference
    name: Name
    layout: Literal["empty", "project", "study"] = "empty"
    open_after: bool = False


class TimerStep(StepBase):
    op: Literal["timer.start"]
    minutes: Minutes | NumberRef
    label: Label = "Таймер"


class ReminderStep(StepBase):
    op: Literal["reminder.add"]
    label: Label
    at: Label | None = None
    after_minutes: Annotated[int, Field(ge=1, le=525600)] | None = None
    app: Reference | None = None

    @model_validator(mode="after")
    def one_time(self) -> Self:
        if (self.at is None) == (self.after_minutes is None):
            raise ValueError("Выберите дату или интервал напоминания.")
        return self


class SiteStep(StepBase):
    op: Literal["site.open"]
    site: Reference


class PlaybackStep(StepBase):
    op: Literal["music.pause", "music.resume", "music.next", "music.previous", "music.state"]
    provider: ProviderId


class VolumeStep(StepBase):
    op: Literal["music.volume"]
    provider: ProviderId
    percent: Annotated[int, Field(ge=0, le=100)] | NumberRef


class PlaylistStep(StepBase):
    op: Literal["music.play_context"]
    provider: ProviderId
    playlist: Reference
    open_link: bool = False


Step = Annotated[
    LaunchStep
    | ProjectStep
    | FolderStep
    | DocumentStep
    | RevealStep
    | CreateStep
    | MakeFolderStep
    | TimerStep
    | ReminderStep
    | SiteStep
    | PlaybackStep
    | VolumeStep
    | PlaylistStep,
    Field(discriminator="op"),
]

REFERENCE_FIELDS = {
    "app": {"app"},
    "project": {"project"},
    "folder": {"folder", "project"},
    "file": {"file"},
    "site": {"site"},
    "playlist": {"playlist"},
    "minutes": {"number"},
    "percent": {"number"},
}


def references(step: Step) -> dict[str, str]:
    return {
        key: value
        for key in REFERENCE_FIELDS
        if isinstance((value := getattr(step, key, None)), str)
    }


class Scenario(Strict):
    version: Literal[1]
    id: Slug
    name: Label
    phrases: tuple[Label, ...] = Field(default=(), max_length=16)
    parameters: tuple[Parameter, ...] = Field(default=(), max_length=16)
    steps: tuple[Step, ...] = Field(min_length=1, max_length=20)

    @field_validator("version", mode="before")
    @classmethod
    def version_number(cls, data):
        if type(data) is not int:
            raise ValueError("Версия сценария должна быть числом 1.")
        return data

    @model_validator(mode="after")
    def check_links(self) -> Self:
        params = {p.id: p.kind for p in self.parameters}
        if len(params) != len(self.parameters):
            raise ValueError("У параметров должны быть разные ID.")
        if len({norm(safe_text(p)) for p in self.phrases}) != len(self.phrases):
            raise ValueError("Уберите повторяющиеся фразы.")
        previous = {}
        for i, step in enumerate(self.steps, 1):
            if step.id in previous:
                raise ValueError(f"Шаг {i}. Замените повторяющийся ID шага.")
            for key, ref in references(step).items():
                kind, identifier = ref.split(".", 1)
                if kind == "param":
                    kind = params.get(identifier)
                elif kind == "result":
                    kind = previous.get(identifier)
                    if key not in {"file", "folder"}:
                        kind = None
                if kind not in REFERENCE_FIELDS[key]:
                    raise ValueError(
                        f"Шаг {i}. Для {key} укажите подходящую привязку или результат предыдущего шага."
                    )
            for field in ("name", "label", "at"):
                value = getattr(step, field, None) or ""
                if any(
                    slot != "today" and params.get(slot) not in {"text", "number", "date"}
                    for slot in SLOT.findall(value)
                ):
                    raise ValueError(
                        f"Шаг {i}. Объявите недостающий параметр текста, даты или числа."
                    )
                if re.search(r"[{}]", SLOT.sub("", value)):
                    raise ValueError(f"Шаг {i}. Проверьте фигурные скобки в шаблоне.")
            previous[step.id] = {
                "note.create": "file",
                "folder.create": "folder",
                "project.open": "folder",
            }.get(step.op)
        return self

    def bindings(self) -> tuple[str, ...]:
        return tuple(
            dict.fromkeys(
                ref
                for step in self.steps
                for ref in references(step).values()
                if not ref.startswith(("param.", "result."))
            )
        )

    def export(self) -> str:
        # Only the public, validated description. Local settings are separate database columns.
        return self.model_dump_json(indent=2, exclude_none=True)


def no_duplicates(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Повторяющееся поле JSON.")
        result[key] = value
    return result


def read_json(raw: str | bytes):
    try:
        if len(raw) > MAX_JSON:
            raise ValueError()
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8-sig")
        return json.loads(
            raw,
            object_pairs_hook=no_duplicates,
            parse_constant=lambda _: (_ for _ in ()).throw(ValueError()),
        )
    except (ValueError, TypeError, RecursionError) as exc:
        raise ByteError(
            "json", "Проверьте синтаксис JSON, кодировку UTF-8 и размер до 128 КБ."
        ) from exc


def parse_scenario(raw: Mapping | bytes | str) -> Scenario:
    try:
        data = raw if isinstance(raw, Mapping) else read_json(raw)
        material = json.dumps(data, ensure_ascii=True, allow_nan=False)
        if len(material) > MAX_JSON:
            raise ValueError()
        return Scenario.model_validate_json(material)
    except ValidationError as exc:
        first = exc.errors(include_input=False, include_url=False)[0]
        loc = first["loc"]
        prefix = (
            f"Шаг {loc[1] + 1}. "
            if len(loc) > 1 and loc[0] == "steps" and isinstance(loc[1], int)
            else ""
        )
        if first["type"] == "value_error":
            reason = first["msg"].removeprefix("Value error, ")
            if not re.search("[а-яА-Я]", reason):
                reason = "Проверьте формат значения."
        else:
            field = (
                str(loc[-1])[:40]
                if loc and isinstance(loc[-1], str) and re.fullmatch(r"[a-z_]+", loc[-1])
                else "шага"
            )
            reason = {
                "extra_forbidden": "Удалите неизвестное поле.",
                "union_tag_invalid": "Выберите разрешённую операцию.",
                "union_tag_not_found": "Укажите тип операции op.",
                "missing": f"Заполните поле {field}.",
                "literal_error": f"Проверьте допустимые значения {field}.",
                "too_short": "Добавьте хотя бы один шаг.",
                "too_long": "Уменьшите число элементов. Допускается от 1 до 20 шагов.",
            }.get(first["type"], f"Проверьте тип, диапазон и формат поля {field}.")
        raise ByteError("scenario", prefix + reason) from exc
    except (ValueError, TypeError, RecursionError) as exc:
        raise ByteError("scenario", "Проверьте типы и размер сценария.") from exc
