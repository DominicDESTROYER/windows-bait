"""Benchmark Russian application names with and without local vocabulary. No mic or launches."""

import argparse
import json
import sys
import wave
from pathlib import Path
from tempfile import TemporaryDirectory

import check_voice

from byte.ai.commands import Router
from byte.ai.personal import Vocabulary
from byte.ai.rules import Planner, Suggestions
from byte.ai.voice import Transcriber
from byte.core.context import Context
from byte.search.text import norm
from byte.storage.database import Store
from byte.storage.voice import VoiceMemory
from byte.windows.catalog import ingest

APPS = {
    "калькулятор": "Калькулятор",
    "блокнот": "Блокнот",
    "дискорд": "Discord",
    "телеграм": "Telegram",
    "стим": "Steam",
    "гугл хром": "Google Chrome",
    "фигма": "Figma",
    "пайчарм": "PyCharm",
    "хром": "Chrome",
    "фото": "Фото",
    "альбом": "Альбом",
    "почта": "Почта",
    "календарь": "Календарь",
    "музыка": "Музыка",
}
PAIRS = [
    (f"{verb} {word}", f"{verb} {name}")
    for word, name in APPS.items()
    for verb in ("открой", "запусти")
]
FOLDER = check_voice.FOLDER.with_name("personal-speech-fixtures")


def measure(db, root):
    decoder = Transcriber()
    router = Router(Planner(db))

    def decode(index, hints):
        with wave.open(str(FOLDER / f"rus-{index:02}.wav"), "rb") as file:
            pcm = file.readframes(file.getnframes())
            return decoder.decode(pcm, file.getframerate(), hints=hints)

    def routes_to(text, expected):
        view = router.route(text, Context())
        return isinstance(view, Suggestions) and any(
            c.plan.app is not None and c.plan.app.name == expected.split(" ", 1)[1]
            for c in view.items
        )

    candidates = []
    for index, name in enumerate(APPS.values()):
        path = root / f"testapp{index}.exe"
        path.touch()
        candidates.append((name, path, "Меню «Пуск»"))
    assert ingest(db, [candidates]) == len(APPS)
    first = Vocabulary(db)
    rows = []
    for index, (spoken, expected) in enumerate(PAIRS):
        base = decode(index, None)
        raw = decode(index, first)
        proposed = first.suggest(raw).text
        row = {
            "utterance": spoken,
            "target": expected,
            "base": base,
            "withCatalog": raw,
            "suggestion": proposed,
            "firstExact": norm(proposed) == norm(expected),
            "firstTarget": routes_to(proposed, expected),
        }
        # Simulate confirming the intended correction, without executing anything.
        if raw and not row["firstExact"]:
            saved = VoiceMemory(db).remember(raw, expected)
            row["storedCorrection"] = bool(saved and saved.changed)
        rows.append(row)
    db.close()
    second = Vocabulary(db)
    for index, row in enumerate(rows):
        transcript = second.suggest(decode(index, second))
        row["repeat"] = transcript.text
        row["repeatExact"] = norm(transcript.text) == norm(row["target"])
        row["repeatTarget"] = routes_to(transcript.text, row["target"])
    assert all(not app.approved for app in db.apps())
    return {
        "input": "eSpeak NG 1.52.0 · espeakng-loader 0.2.4 · ru · 145 wpm",
        "model": decoder.path.name,
        "platform": sys.platform,
        "total": len(rows),
        "baseSpokenExact": sum(norm(row["base"]) == norm(row["utterance"]) for row in rows),
        **{
            key: sum(row[key] for row in rows)
            for key in ("firstExact", "firstTarget", "repeatExact", "repeatTarget")
        },
        "phrases": rows,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prepare", action="store_true", help="Prepare eSpeak NG test fixtures")
    args = parser.parse_args()
    if args.prepare:
        check_voice.prepare([s for s, _ in PAIRS], FOLDER)
    sys.stdout.reconfigure(encoding="utf-8")
    with TemporaryDirectory() as demo:
        store = Store(Path(demo) / "data" / "catalog.sqlite")
        try:
            print(json.dumps(measure(store, Path(demo)), ensure_ascii=False, indent=2))
        finally:
            store.close()
