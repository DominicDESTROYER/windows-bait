"""Common language filters for requests and opt-in dictation memory."""

import re

from byte.core.spec import UNSAFE_TEXT
from byte.search.text import norm

MAX_LENGTH = 160
NEGATIVE = re.compile(
    r"\b(?:не|нет|нельзя|никогда|запрещаю|отмени|отказываюсь|без|отмена|передумал)\b", re.I
)
UNSUPPORTED = re.compile(
    r"\b(?:удал\w*|замени\w*|перезапиш\w*|установ\w*|выполни\w*|отправ\w*|командн\w+\s+строк\w*|терминал\w*|powershell|cmd|форматир\w*|сотри|снеси|деинстал\w*)\b",
    re.I,
)
# Avoid learning credentials, web addresses, identifiers and fragments of incomplete speech.
_PRIVATE = re.compile(
    r"[\x00-\x1f…@\\/\[\]{}=<>]|\.{3}|(?:\d[ -]*){6,}|[a-zа-я0-9_-]{30,}|"
    r"(?:\w+\.)+(?:ru|com|org|net|io|su|рф)\b|"
    r"\b(?:парол\w*|логин\w*|ключ\s+доступа|пин(?:-?код)?\w*|токен\w*|секрет\w*|"
    r"банковск\w*|паспорт\w*|снилс|password|passcode|secret|token|api[_ -]?key|"
    r"стоп|забудь|очисти\w*|отмен\w*|прекрати\w*|хватит|нет|no|not|stop)\b",
    re.I,
)


def eligible(text: str) -> bool:
    return bool(
        isinstance(text, str)
        and 0 < len(text) <= MAX_LENGTH
        and re.search("[а-яёa-z]", text, re.I)
        and len(text.split()) <= 24
        and not any(rule.search(text) for rule in (UNSAFE_TEXT, _PRIVATE, NEGATIVE, UNSUPPORTED))
    )


def pairable(text: str) -> bool:
    """Guard incomplete names and imperfectives from a dropped «не» in the grammar."""
    if isinstance(text, str) and re.search(r"\b(?:открывай|запускай|включай)\b", text, re.I):
        return False
    return eligible(text) and norm(text).strip(" .!?") not in {
        "байт",
        "запусти",
        "открой",
        "найди",
        "открыть",
        "запустить",
        "открой приложение",
        "открой папку",
        "пора",
        "запусти приложение",
        "включи",
        "поставь",
        "покажи",
        "создай",
        "сделай",
        "давай",
        "открой программу",
        "запусти программу",
        "таймер на",
        "поставь таймер",
        "поставь таймер на",
    }
