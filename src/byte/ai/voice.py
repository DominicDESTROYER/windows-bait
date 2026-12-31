"""Push-to-talk only. PCM never leaves memory. Transcripts are returned for editing."""

import json
import os
import threading
from pathlib import Path

from byte.core.resources import resource
from byte.core.types import ByteError

MODEL_NAME = "vosk-model-small-ru-0.22"
MAX_SECONDS = 30


def _durations():
    # Separate phrases preserve transitions such as “на пятнадцать минут”.
    # A single list of numbers trains the recognizer to expect sequences of numbers.
    words = (
        "одну две три четыре пять шесть семь восемь девять десять одиннадцать двенадцать "
        "тринадцать четырнадцать пятнадцать шестнадцать семнадцать восемнадцать девятнадцать "
        "двадцать тридцать сорок пятьдесят шестьдесят семьдесят восемьдесят девяносто сто"
    )
    for word in words.split():
        unit = (
            "минуту"
            if word == "одну"
            else "минуты"
            if word in ("две", "три", "четыре")
            else "минут"
        )
        yield f"на {word} {unit}"


COMMANDS = (
    "открой",
    "найди",
    "открой папку",
    "запусти редактор",
    "покажи в папке",
    "открой браузер",
    "открой документы",
    "учёба",
    "проекты",
    "физика",
    "открой проект",
    "открой редактор",
    "пауза",
    "продолжи музыку",
    "что играет",
    "вперёд",
    "назад",
    "дальше",
    "поставь музыку на паузу",
    "пора работать",
    "сделай заметку",
    "таймер",
    "сколько осталось",
    "отмени таймер",
    "поставь таймер на",
    "не запускай",
    "не открывай",
    "никогда",
    "не хочу",
    "без",
    "[unk]",
    "перерыв",
    "пора учиться",
    "режим разработки",
    "пора отдохнуть",
    "открой первый",
    "открой второй",
    "открой третий",
    "открой четвёртый",
    "открой пятый",
    "покажи его в папке",
    "очистить контекст",
    "покажи сценарии",
    "избранное",
    "открой папку проекты",
    "открой папку учёба",
    "создай заметку",
    "создай папку",
    "найди документы",
    "засеки",
    "мои плейлисты",
    "найди последнюю лабу",
    "открой последнюю лабу",
    "по физике",
    "по математике",
    "найди файл",
    "найди папку",
    "не открывай браузер",
    "не открывай редактор",
    "не запускай редактор",
    "не запускай браузер",
    "не включай музыку",
    "отмена",
    "передумал",
    "стоп",
    "покажи в проводнике",
    "скопируй путь",
    "добавь музыку",
    "продолжи",
    "следующий трек",
    "предыдущий трек",
    "подготовь всё для лабы",
    "запусти студию",
    "открой код",
    "закрепи проект",
    "не",
    "никогда не",
    "не открывай проект",
    "не надо",
    "не запускай программу",
    "открой приложение",
    "я передумал",
    "завтра",
    "найди последний файл",
    "засеки время",
    *_durations(),
    "двадцать пять минут",
    "сорок пять минут",
)


def model_path():
    return resource("models") / MODEL_NAME


def _native_path(path: Path):
    if os.name == "nt" and not str(path).isascii():
        try:
            relative = path.relative_to(Path.cwd())
            if str(relative).isascii():
                return str(relative)
        except ValueError:
            pass
    return str(path)


class Transcriber:
    def __init__(self, path=None, *, commands=True):
        self.path = path or model_path()
        self.commands = commands
        self._lock = threading.Lock()
        self._model = None

    def available(self):
        return all(
            (self.path / f).is_file() for f in ("am/final.mdl", "graph/HCLr.fst", "conf/model.conf")
        )

    def decode(self, pcm, rate, *, cancelled=lambda: False, hints=None):
        if not self.available():
            raise ByteError(
                "voice_model",
                "Локальная русская модель Vosk отсутствует. Установите полную сборку.",
            )
        if not pcm or len(pcm) > rate * 2 * MAX_SECONDS or not 8000 <= rate <= 192000:
            raise ByteError("speech", "Удерживайте микрофон, пока говорите.")
        try:
            import vosk

            with self._lock:
                if cancelled():
                    return ""
                if self._model is None:
                    vosk.SetLogLevel(-1)
                    self._model = vosk.Model(_native_path(self.path))
                options = []
                if self.commands:
                    extra = hints.grammar(self._model) if hints is not None else ()
                    phrases = list(dict.fromkeys((*COMMANDS, *extra)))
                    options.append(json.dumps(phrases, ensure_ascii=False))
                recognizer = vosk.KaldiRecognizer(self._model, rate, *options)
                chunks = []
                for i in range(0, len(pcm), 8000):
                    if cancelled():
                        return ""
                    if recognizer.AcceptWaveform(bytes(pcm[i : i + 8000])):
                        chunks.append(json.loads(recognizer.Result()).get("text", ""))
                # A short tail of silence allows the recognizer to finish the last word.
                if recognizer.AcceptWaveform(b"\0" * rate):
                    chunks.append(json.loads(recognizer.Result()).get("text", ""))
                chunks.append(json.loads(recognizer.FinalResult()).get("text", ""))
                return " ".join(" ".join(chunks).replace("[unk]", "…").split())[:512]
        except Exception:
            raise ByteError(
                "voice_model", "Не удалось загрузить Vosk или распознать речь. Проверьте сборку."
            ) from None

    def unload(self):
        with self._lock:
            self._model = None


class Recording:
    """One bounded capture. Release stops new samples, cancellation also discards the result."""

    def __init__(self):
        self._released = threading.Event()
        self._cancelled = threading.Event()

    def release(self):
        self._released.set()

    def cancel(self):
        self._cancelled.set()
        self.release()

    @property
    def held(self):
        return not self._released.is_set()

    def capture(self, transcriber, *, audio=None):
        if not self.held:
            return ""
        if not transcriber.available():
            raise ByteError("voice_model", "Для голосового ввода установите сборку с моделью Vosk.")
        pcm = bytearray()
        try:
            if audio is None:
                import sounddevice as audio
            rate = int(audio.query_devices(kind="input")["default_samplerate"])
            if not 8000 <= rate <= 192000:
                raise ValueError()
            limit = rate * 2 * MAX_SECONDS

            def receive(data, frames, timing, status):
                if not self.held:
                    return
                pcm.extend(bytes(data)[: limit - len(pcm)])
                if len(pcm) >= limit:
                    self.release()

            with audio.RawInputStream(
                samplerate=rate,
                channels=1,
                dtype="int16",
                callback=receive,
                blocksize=max(128, rate // 20),
            ) as stream:
                if self.held:
                    self._released.wait(MAX_SECONDS)
                self.release()
                stream.abort()
            if self._cancelled.is_set():
                return ""
            result = transcriber.decode(pcm, rate, cancelled=self._cancelled.is_set)
            if self._cancelled.is_set():
                return ""
            if not result:
                raise ByteError(
                    "speech", "Речь не распознана. Попробуйте ещё раз или напечатайте запрос."
                )
            return result
        except ByteError:
            raise
        except Exception:
            raise ByteError(
                "microphone",
                "Микрофон недоступен. Проверьте устройство ввода и разрешения Windows.",
            ) from None
        finally:
            self.release()
            pcm.clear()
