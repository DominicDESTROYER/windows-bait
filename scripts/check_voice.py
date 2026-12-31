"""Offline Vosk benchmark using only synthetic Russian utterances. No microphone."""

import argparse
import ctypes
import io
import json
import sys
import time
import wave
from pathlib import Path

from byte.ai.voice import Transcriber
from byte.search.text import norm

FOLDER = Path(__file__).resolve().parents[1] / "build" / "voice-fixtures"
PHRASES = (
    "Открой папку Учёба",
    "Поставь таймер на пятнадцать минут",
    "Пауза",
    "Что играет",
    "Не запускай браузер",
    "Открой редактор",
    "Продолжи музыку",
    "Найди документы",
    "Покажи в папке",
    "Открой проект",
    "Поставь таймер на пять минут",
    "Поставь таймер на двадцать пять минут",
    "Поставь таймер на пятьдесят минут",
    "Поставь таймер на сорок минут",
    "Поставь таймер на одну минуту",
    "Сколько осталось",
    "Отмени таймер",
    "Пора кодить",
    "Учёба",
    "Перерыв",
    "Открой браузер",
    "Не открывай редактор",
    "Поставь музыку на паузу",
    "Дальше",
    "Покажи сценарии",
    "Очистить контекст",
    "Засеки десять минут",
    "Создай заметку",
    "Открой второй",
    "Покажи его в папке",
    "Найди последнюю лабу по физике",
    "Мои плейлисты",
)


def prepare(phrases=PHRASES, folder=FOLDER):
    """Requires the optional espeakng-loader package only for fixture preparation."""
    import espeakng_loader as loader

    lib = loader.load_library()
    data = str(Path(loader.get_data_path()).parent).encode()
    rate = lib.espeak_Initialize(2, 0, data, 0)
    if rate <= 0 or lib.espeak_SetVoiceByName(b"ru") != 0:
        raise RuntimeError("Russian eSpeak NG voice unavailable")
    samples = []

    @ctypes.CFUNCTYPE(ctypes.c_int, ctypes.POINTER(ctypes.c_short), ctypes.c_int, ctypes.c_void_p)
    def callback(pointer, count, _events):
        if pointer and count > 0:
            samples.append(ctypes.string_at(pointer, count * 2))
        return 0

    lib.espeak_SetSynthCallback(callback)
    lib.espeak_SetParameter(1, 145, 0)
    folder.mkdir(parents=True, exist_ok=True)
    for i, phrase in enumerate(phrases):
        samples.clear()
        text = phrase.encode("utf-8")
        if lib.espeak_Synth(text, len(text) + 1, 0, 1, 0, 1, None, None) != 0:
            raise RuntimeError("Synthetic voice generation failed")
        lib.espeak_Synchronize()
        data = io.BytesIO()
        with wave.open(data, "wb") as file:
            file.setparams((1, 2, rate, 0, "NONE", "not compressed"))
            file.writeframes(b"".join(samples))
        target = folder / f"rus-{i:02}.wav"
        if target.is_file() and target.read_bytes() == data.getvalue():
            continue
        with target.open("xb") as file:
            file.write(data.getvalue())


def measure(free=False):
    decoder = Transcriber(commands=not free)
    rows = []
    for i, phrase in enumerate(PHRASES):
        with wave.open(str(FOLDER / f"rus-{i:02}.wav"), "rb") as file:
            pcm, rate = file.readframes(file.getnframes()), file.getframerate()
        start = time.perf_counter()
        actual = decoder.decode(pcm, rate)
        rows.append(
            {
                "expected": phrase,
                "recognized": actual,
                "exact": norm(phrase) == norm(actual),
                "ms": round((time.perf_counter() - start) * 1000, 2),
            }
        )
    return {
        "input": "eSpeak NG 1.52.0 · espeakng-loader 0.2.4 · ru · 145 wpm",
        "model": decoder.path.name,
        "mode": "free" if free else "commands",
        "platform": sys.platform,
        "sampleRate": rate,
        "exact": sum(row["exact"] for row in rows),
        "phrases": rows,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prepare", action="store_true", help="Prepare eSpeak NG test fixtures")
    parser.add_argument("--free", action="store_true", help="Disable the command vocabulary")
    args = parser.parse_args()
    if args.prepare:
        prepare()
    sys.stdout.reconfigure(encoding="utf-8")
    print(json.dumps(measure(args.free), ensure_ascii=False, indent=2))
