"""Metadata-only search. Calendar bounds are converted using the host's local zone."""

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from difflib import SequenceMatcher
from pathlib import Path

from byte.core.types import ByteError, FileRef, Root
from byte.search.text import norm, words
from byte.storage.database import Store, file_from
from byte.windows.filesystem import DOCUMENTS, SOURCES


@dataclass(frozen=True, slots=True)
class Query:
    text: str
    groups: tuple[tuple[str, ...], ...]
    root_ids: tuple[str, ...] = ()
    extension: str = ""
    is_dir: bool | None = None
    latest: bool = False
    since: int = 0
    before: int = 0
    history: bool = False


@dataclass(frozen=True, slots=True)
class Hit:
    ref: FileRef
    path: Path
    exact: bool
    fuzzy: bool = False
    opened: float = 0


def name_forms(name: str) -> set[str]:
    key = norm(name)
    forms = {key}
    if key.endswith(("а", "я")):
        forms.add(key[:-1] + "е")
    elif key and key[-1] not in "аеёиоуыэюя":
        forms.add(key + "е")
    return forms


def _group(word: str) -> tuple[str, ...]:
    if re.fullmatch(r"лаб(?:а|ы|у|е|ой|ораторн\w*)?", word):
        return ("лаб", "лр")
    for stem in (
        "дискрет",
        "физик",
        "математик",
        "электроник",
        "истори",
        "информатик",
        "презентаци",
        "заметк",
        "конспект",
        "отчет",
        "проект",
    ):
        if word.startswith(stem):
            return (stem,)
    if word in {"кодом", "кода"}:
        return ("код",)
    return (word,)


def _ns(day: date) -> int:
    return int(datetime.combine(day, time.min).timestamp()) * 1_000_000_000


def parse_query(
    text: str,
    roots: list[Root],
    *,
    today: date | None = None,
    is_dir: bool | None = None,
    history: bool = False,
) -> Query:
    text = norm(text).strip('«»"“”')
    text, opening = re.subn(r"\b(?:открыт\w*|открыва\w*)\s+(?:через\s+)?байт\w*\b", " ", text)
    if opening and not history:
        raise ByteError("history", "История открытий отключена. Доступен поиск по дате изменения.")
    today = today or date.today()
    monday = today - timedelta(days=today.weekday())
    since = before = 0
    for pattern, first, last in (
        (
            r"(?:за )?(?:прошлую неделю|прошлой неделе|предыдущую неделю)",
            monday - timedelta(7),
            monday,
        ),
        (r"(?:за )?(?:эту неделю|этой неделе)", monday, monday + timedelta(7)),
        (r"(?:за )?сегодня", today, today + timedelta(1)),
        (r"(?:за )?вчера", today - timedelta(1), today),
    ):
        text, count = re.subn(rf"\b{pattern}\b", " ", text, count=1)
        if count:
            since, before = _ns(first), _ns(last)
            break
    text, latest = re.subn(r"\b(?:последн(?:ий|яя|ее|ие|юю|его|ей)|новейш\w*|свеж\w*)\b", " ", text)
    text = norm(text)
    root_ids: tuple[str, ...] = ()
    for root in sorted(roots, key=lambda r: -len(r.name)):
        found = False
        for form in name_forms(root.name):
            location = rf'(?:^| )в (?:папке )?[«"“]?{re.escape(form)}[»"”]?(?:$| )'
            shortened, n = re.subn(location, " ", text, count=1)
            if n:
                text = shortened
                root_ids = tuple(r.id for r in roots if form in name_forms(r.name))
                found = True
                break
        if found:
            break

    if re.match(r"^(?:папк[уаи]|каталог)\b", text.strip()):
        is_dir = True
    elif re.match(r"^(?:файл[ыа]?|документ[ыа]?)\b", text.strip()):
        is_dir = False
    text = re.sub(r"^\s*(?:папк[уаи]|каталог|файл[ыа]?|документ[ыа]?)\b", "", text).strip()
    ext = ""
    formats = "|".join(sorted(x[1:] for x in DOCUMENTS | SOURCES))
    match = re.search(rf"(?<!\S)\.?({formats})(?!\S)", text)
    if match:
        ext = "." + match.group(1)
        text = text[: match.start()] + text[match.end() :]
    elif Path(text).suffix in DOCUMENTS | SOURCES:
        ext = Path(text).suffix
    text = norm(text).strip('«»"“”')
    tokens = [
        w
        for w in words(text).split()
        if w
        not in {
            "по",
            "в",
            "на",
            "за",
            "из",
            "с",
            "со",
            "для",
            "самый",
            "самую",
            "формате",
            "мне",
        }
    ]
    if len(tokens) > 16:
        raise ByteError("query", "Сократите запрос до 16 слов.")
    return Query(
        text,
        tuple(_group(w) for w in tokens),
        root_ids,
        ext,
        is_dir,
        bool(latest or opening),
        since,
        before,
        bool(opening),
    )


def search(
    store: Store, query: Query, *, limit: int = 5, cancelled: Callable[[], bool] = lambda: False
) -> list[Hit]:
    limit = min(5, max(1, limit))
    where = ["r.can_search=1", "r.state<>'offline'"]
    params: list = []
    if query.root_ids:
        where.append("r.id IN (" + ",".join("?" for _ in query.root_ids) + ")")
        params.extend(query.root_ids)
    if query.extension:
        where.append("f.extension=?")
        params.append(query.extension)
    if query.is_dir is not None:
        where.append("f.is_dir=?")
        params.append(query.is_dir)
    if query.since:
        where.append(
            "o.last_opened*1000000000>=? AND o.last_opened*1000000000<?"
            if query.history
            else "f.mtime_ns>=? AND f.mtime_ns<?"
        )
        params.extend((query.since, query.before))
    base = " FROM files f JOIN roots r ON f.root_id=r.id "
    if query.history:
        if store.get("history") != "1":
            raise ByteError("history", "История открытий отключена.")
        base += "JOIN opened o ON o.root_id=f.root_id AND o.identity=f.identity "
    base += "WHERE " + " AND ".join(where)
    fields = "f.root_id,f.relative,f.identity,f.is_dir,f.mtime_ns,f.size,r.path,r.revision"
    if query.history:
        fields += ",o.last_opened"

    def contains(column: str) -> str:
        return (
            " AND ".join(
                "(" + " OR ".join(f"instr(f.{column},?)>0" for _ in group) + ")"
                for group in query.groups
            )
            or "1"
        )

    tokens = [word for group in query.groups for word in group]
    order = ("f.mtime_ns DESC," if query.latest else "") + "rank DESC,r.path,f.relative"
    if query.history:
        order = "o.last_opened DESC,rank DESC,r.path,f.relative"
    ranking = (
        "CASE WHEN f.normalized=? OR f.stem=? THEN 4 WHEN "
        + contains("terms")
        + " THEN 3 WHEN instr(f.terms,?)>0 THEN 2 ELSE 1 END"
    )
    args = [query.text, query.text, *tokens, words(query.text), *params, *tokens, limit]
    sql = f"SELECT {fields},{ranking} AS rank {base} AND {contains('path_terms')} ORDER BY {order} LIMIT ?"
    db = store.db
    db.set_progress_handler(lambda: int(cancelled()), 2000)
    try:
        rows = db.execute(sql, args).fetchall()
        if rows:
            return [
                Hit(
                    file_from(row),
                    Path(row["path"]) / row["relative"],
                    row["rank"] == 4,
                    opened=row["last_opened"] if query.history else 0,
                )
                for row in rows
            ]
        if not query.groups or len(query.text) < 4 or cancelled():
            return []
        # Bound Python work even with a very large catalog. Fuzzy results always need a choice.
        pattern = words(query.text)
        if not pattern:
            return []
        candidates = db.execute(
            f"SELECT {fields},f.terms {base} AND (instr(f.terms,?)>0 OR instr(f.terms,?)>0)"
            " ORDER BY r.path,f.relative LIMIT 600",
            [*params, pattern[:2], pattern[-2:]],
        )
        scored = []
        for row in candidates:
            if cancelled():
                return []
            name = words(Path(row["relative"]).stem)
            ratio = SequenceMatcher(None, pattern, name, autojunk=False).ratio()
            if ratio >= 0.72:
                scored.append(
                    (
                        -ratio,
                        -row["mtime_ns"] if query.latest else 0,
                        row["path"],
                        row["relative"],
                        row,
                    )
                )
        return [
            Hit(file_from(row), Path(path) / relative, False, True)
            for _, _, path, relative, row in sorted(scored)[:limit]
        ]
    finally:
        db.set_progress_handler(None, 0)
