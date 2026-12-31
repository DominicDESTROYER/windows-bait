"""A recording's vocabulary and editable transcript. Never an execution target."""

import re
from dataclasses import dataclass, field
from functools import lru_cache

from byte.core.phrases import eligible, pairable
from byte.core.types import ByteError
from byte.search.text import norm
from byte.storage.library import Library
from byte.storage.voice import VoiceMemory

_LABEL = re.compile(r"[а-яёa-z0-9][а-яёa-z0-9 .+-]{0,63}", re.I)
_CONNECTOR = re.compile(r"\b(?:и|потом|затем|запусти|открой|включи|создай|поставь)\b", re.I)
# Pronunciations are usable only when the corresponding local name actually exists.
_NAMES = {
    "discord": "дис корд",
    "telegram": "телеграм",
    "chrome": "хром",
    "google": "гугл",
    "opera": "опера",
    "steam": "стим",
    "visual": "визуал",
    "studio": "студио",
    "code": "код",
    "vs": "ви эс",
    "vscode": "ви эс код",
    "github": "гит хаб",
    "pycharm": "пай чарм",
    "figma": "фиг ма",
    "spotify": "спот и фай",
    "microsoft": "майкрософт",
    "word": "ворд",
    "excel": "эксель",
    "notepad": "блокнот",
    "photoshop": "фотошоп",
    "adobe": "адоб",
    "zoom": "зум",
    "skype": "скайп",
    "firefox": "файр фокс",
    "browser": "браузер",
    "yandex": "яндекс",
    "obs": "о би эс",
    "blender": "блендер",
    "notion": "ноушен",
    "whatsapp": "ватсап",
    "edge": "эдж",
    "дискорд": "дис корд",
    "фигма": "фиг ма",
    "пайчарм": "пай чарм",
    "спотифай": "спот и фай",
}
EXTRA_LIMIT = 180


def spoken(text):
    tokens = re.findall("[а-яёa-z0-9]+", text.casefold())
    return " ".join(_NAMES.get(word, word) for word in tokens)


def _app_names(apps):
    # No paths, file contents or arguments enter the recognition grammar.
    for app in apps:
        for name in dict.fromkeys((app.name, app.path.stem)):
            if _LABEL.fullmatch(name) and not _CONNECTOR.search(name):
                yield "запусти " + name
                yield "открой " + name


def _personal(entries):
    for phrase in entries:
        yield phrase.command
        if phrase.changed:
            yield phrase.heard


def _commands(store, entries):
    apps = store.apps(recent_first=True)
    # Reserve space for both recent corrections and newly installed programs,
    # even if the profile already contains hundreds of known Russian words.
    yield from _personal(entries[:16])
    yield from _app_names(apps[:12])
    for name in store.aliases():
        if _LABEL.fullmatch(name):
            yield "открой " + name
            yield "запусти " + name
    for entry in Library(store).entries(enabled=True):
        yield entry.scenario.name
        yield from entry.scenario.phrases
    for p in store.projects():
        if _LABEL.fullmatch(p.name):
            yield "открой проект " + p.name
    for root in store.roots():
        if root.rights.open and _LABEL.fullmatch(root.name):
            yield "открой папку " + root.name
    yield from _personal(entries[16:])
    yield from _app_names(sorted(apps[12:], key=lambda a: not a.approved))


@dataclass(frozen=True, slots=True)
class Transcript:
    heard: str = field(repr=False)
    text: str = field(repr=False)
    source: str = ""
    learning: bool = True
    error: str = ""


class Vocabulary:
    def __init__(self, store):
        memory = VoiceMemory(store)
        self.learning = memory.enabled()
        self.error = ""
        try:
            items = memory.entries() if self.learning else ()
        except ByteError as exc:
            self.error = str(exc)
            self.learning = False
            items = ()
        self.corrections = {
            norm(p.heard): p.command
            for p in items
            if p.changed and pairable(p.heard) and eligible(p.command)
        }
        self.forms: dict[str, str | None] = {}
        self.extra = []
        for command in _commands(store, items):
            if not eligible(command):
                continue
            pronunciation = spoken(command)
            if not pronunciation or not eligible(pronunciation):
                continue
            key = norm(pronunciation)
            if key in self.forms:
                if norm(self.forms[key] or "") != norm(command):
                    self.forms[key] = None
                continue
            self.forms[key] = command
            if re.fullmatch("[а-яё ]+", pronunciation) and len(pronunciation.split()) <= 16:
                self.extra.append(pronunciation)

    def grammar(self, model):
        # Vosk silently drops unknown words in a phrase. Discard the whole hint
        # instead so a missing object cannot turn text into a different action.
        @lru_cache(maxsize=1024)
        def known(word):
            return model.vosk_model_find_word(word) >= 0

        result = []
        for phrase in self.extra:
            if all(known(word) for word in phrase.split()):
                result.append(phrase)
                if len(result) >= EXTRA_LIMIT:
                    break
        return result

    def suggest(self, heard: str) -> Transcript:
        value = heard
        source = ""
        if eligible(heard):
            key = norm(heard)
            correction = self.corrections.get(key)
            match = self.forms.get(key)
            if correction:
                value, source = correction, "Ваше исправление"
            elif match and norm(match) != key:
                value, source = match, "По словарю"
        return Transcript(heard, value, source, self.learning, self.error)


class Dictation:
    """Resolve hints in the recording worker after releasing the audio device."""

    def __init__(self, store, transcriber):
        self.store = store
        self.transcriber = transcriber
        self._hints = None

    def available(self):
        return self.transcriber.available()

    @property
    def hints(self):
        if self._hints is None:
            self._hints = Vocabulary(self.store)
        return self._hints

    def decode(self, pcm, rate, *, cancelled):
        return self.transcriber.decode(pcm, rate, cancelled=cancelled, hints=self.hints)

    def listen(self, recording):
        raw = recording.capture(self)
        return self.hints.suggest(raw) if raw else None
