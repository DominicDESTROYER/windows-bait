"""All transcripts and executables in these tests are fictitious."""

import os

import pytest

from byte.ai.personal import EXTRA_LIMIT, Dictation, Vocabulary
from byte.core.phrases import MAX_LENGTH, eligible
from byte.core.spec import parse_scenario
from byte.core.types import ByteError
from byte.search.text import norm
from byte.storage.database import Store
from byte.storage.library import Entry, Library
from byte.storage.voice import LIMIT, PROTECTED, Phrase, VoiceMemory


def test_persist_exact_correction_replace_and_retract(store):
    mem = VoiceMemory(store)
    source = "Открой  дискотеку"
    command = "Открой Discord"
    saved = mem.remember(source, command)
    assert saved == Phrase("Открой дискотеку", command) and saved.changed
    assert "дискотеку" not in repr(saved)
    assert mem.remember("открой дискотеку", command).uses == 2
    other = Store(store.path)
    try:
        new = VoiceMemory(other)
        assert len(new.entries()) == 1
        assert Vocabulary(other).suggest("  ОТКРОЙ  дискотеку ").text == command
        for raw in ("Дискотеку", "Не открой дискотеку", "Открой дискотеку и музыку"):
            assert Vocabulary(other).suggest(raw).text == raw
        # An existing mapping can be refined, but substitutions never cascade.
        first = new.remember(source, "Открой студию")
        second = new.remember("Открой студию", "Открой редактор")
        assert first.uses == 1 and mem.entries() == (second, first)
        assert Vocabulary(store).suggest(source).text == "Открой студию"
        mem.forget(saved)
        assert mem.entries() == (second, first)
        same = mem.remember(source, source)
        assert not same.changed
        assert not Vocabulary(other).suggest(source).source
        new.forget(same)
        assert mem.entries() == (second,)
        new.clear()
        assert not mem.entries()
    finally:
        other.close()


def test_disabled_neither_applies_nor_updates_and_reset_erases(store):
    mem = VoiceMemory(store)
    record = mem.remember("Передышка", "Поставь таймер на десять минут")
    store.put("voice.learn", "0")
    assert mem.remember("Передышка", "Включи музыку") is None
    model = Vocabulary(store)
    assert not model.learning and "передышка" not in model.extra
    assert model.suggest("передышка").text == "передышка"
    assert mem.entries() == (record,)
    store.put("voice.learn", "1")
    assert Vocabulary(store).suggest("передышка").text == record.command
    store.reset()
    assert not mem.entries() and not store.get("voice")


def test_recent_limit_and_sensitive_content(store):
    mem = VoiceMemory(store)
    for number in range(LIMIT + 1):
        mem.remember(f"задание {number}", f"открой проект {number}")
    assert len(mem.entries()) == LIMIT and mem.entries()[-1].heard == "задание 1"
    before = mem.entries()
    for text in (
        "",
        "… открой текст",
        "... запусти",
        "запиши пароль мой",
        "пароль один два",
        "Открой C:\\Windows",
        "запиши bla@example.org",
        "покажи https://example.ru",
        "ключ доступа",
        "токен а",
        "логин",
        "вход 12 34 56",
        "сохрани API_key",
        "Bearer abc",
        "найди 123456789",
        "нет",
        "не запускай блокнот",
        "удали документ",
        "отмени таймер",
        "передумал",
        "а" * (MAX_LENGTH + 1),
        "очисти историю",
    ):
        assert not eligible(text), text
        assert mem.remember("пора работать", text) is None
    assert mem.entries() == before
    assert mem.remember("задание 1", "открой проект 1").uses == 2
    assert len(mem.entries()) == LIMIT and mem.entries()[0].heard == "задание 1"


@pytest.mark.parametrize(
    "heard",
    [
        "… редактор",
        "не открывай браузер",
        "Открой",
        "Запусти приложение",
        "Открывай редактор",
        "Запускай браузер",
        "мой пароль слово",
    ],
)
def test_incomplete_or_private_input_can_never_trigger_a_correction(store, heard):
    mem = VoiceMemory(store)
    final = "Открой редактор"
    assert mem.remember(heard, final) == Phrase(final, final)
    result = Vocabulary(store).suggest(heard)
    assert result.text == heard and not result.source


def test_unreadable_dictionary_can_be_erased_without_replacing_it(store):
    mem = VoiceMemory(store)
    store.db.execute("INSERT INTO voice_memory VALUES(1, ?)", (b"broken",))
    with pytest.raises(ByteError, match="память голоса"):
        mem.entries()
    raw = "Запусти телеграм"
    result = Vocabulary(store).suggest(raw)
    assert result.error and not result.learning and result.text == raw
    with pytest.raises(ByteError):
        mem.remember(raw, raw)
    assert store.db.execute("SELECT content FROM voice_memory").fetchone()[0] == b"broken"
    mem.clear()
    assert not mem.entries()


@pytest.mark.skipif(os.name != "nt", reason="Windows DPAPI")
def test_dpapi_ciphertext_round_trip_and_tampering(store):
    memory = VoiceMemory(store)
    heard = "открой мои черновики"
    command = "открой проекты"
    phrase = memory.remember(heard, command)
    blob = store.db.execute("SELECT content FROM voice_memory").fetchone()[0]
    assert blob.startswith(PROTECTED)
    for value in (heard, command):
        assert value.encode() not in blob and value.encode("utf-16le") not in blob
    store.close()
    assert memory.entries() == (phrase,)
    store.db.execute("UPDATE voice_memory SET content=?", (blob[:-17],))
    with pytest.raises(ByteError):
        memory.entries()


def test_fresh_vocabulary_for_every_recording_and_no_automatic_trust(store, app_factory, root):
    class Recording:
        def capture(self, decoder):
            assert "открой папку учеба" in map(norm, decoder.hints.extra)
            return "запусти дис корд"

    before = Dictation(store, None).listen(Recording())
    assert not before.source
    app = app_factory("Discord.exe", "Discord", approved=False)
    after = Dictation(store, None).listen(Recording())
    assert after.source == "По словарю" and after.text == "запусти Discord"
    assert not store.app(app.id).approved
    store.remove_app(app.id)
    assert not Dictation(store, None).listen(Recording()).source


def test_existing_alias_and_scenario_names_are_current_and_ambiguous_forms_are_preserved(
    store, app_factory
):
    studio = app_factory()
    store.bind("мастерская", studio.id)
    Library(store).save(
        Entry(
            parse_scenario(
                {
                    "version": 1,
                    "id": "daily",
                    "name": "Рабочий блок",
                    "phrases": ["пора писать"],
                    "steps": [{"id": "timer", "op": "timer.start", "minutes": 15}],
                }
            ),
            {},
        )
    )
    app_factory("Chrome.exe", "Chrome")
    vocab = Vocabulary(store)
    assert {"запусти мастерская", "открой мастерская", "пора писать", "рабочий блок"} <= set(
        vocab.extra
    )
    assert vocab.suggest("Открой хром").text == "открой Chrome"
    app_factory("Metal.exe", "Хром")
    assert not Vocabulary(store).suggest("Открой хром").source
    VoiceMemory(store).remember("Открой хром", "Открой мастерская")
    assert Vocabulary(store).suggest("Открой хром").text == "Открой мастерская"


def test_complete_known_hints_only_and_bounded(store, app_factory):
    class FakeModel:
        def vosk_model_find_word(self, word):
            return -1 if word == "проектор" else 1

    app_factory("Draw.exe", "Проектор")
    app_factory("Map.exe", "Карта")
    words = Vocabulary(store)
    assert "запусти проектор" in words.extra
    assert all("проектор" not in h for h in words.grammar(FakeModel()))
    assert "запусти карта" in words.grammar(FakeModel())
    words.extra += ["ещё слово"] * (EXTRA_LIMIT + 2)
    assert len(words.grammar(FakeModel())) == EXTRA_LIMIT


def test_decoder_receives_local_vocabulary_and_cancel(store):
    class Decoder:
        def available(self):
            return True

        def decode(self, pcm, rate, *, cancelled, hints):
            assert pcm == b"pcm" and rate == 16000 and not cancelled()
            assert "после обеда" in hints.extra
            return "после обеда"

    class Source:
        def capture(self, decoder):
            assert decoder.available()
            return decoder.decode(b"pcm", 16000, cancelled=lambda: False)

    VoiceMemory(store).remember("после обеда", "пора кодить")
    result = Dictation(store, Decoder()).listen(Source())
    assert result.heard == "после обеда" and result.text == "пора кодить"
    assert "обеда" not in repr(result)


def test_new_app_receives_hints_even_with_a_full_dictionary(store, app_factory):
    class Model:
        def vosk_model_find_word(self, word):
            return 1

    # Distinct Russian words, so all phrases pass the basic grammar filter.
    memory = VoiceMemory(store)
    for ix in range(LIMIT):
        suffix = chr(1072 + ix // 10) + chr(1072 + ix % 10)
        memory.remember("фраза " + suffix, "команда " + suffix)
    app_factory("New.exe", "Ежедневник", approved=False)
    vocab = Vocabulary(store)
    hints = vocab.grammar(Model())
    assert len(hints) == EXTRA_LIMIT
    assert {"открой ежедневник", "запусти ежедневник", "команда йй"} <= set(hints)


def test_exact_new_app_outranks_an_incomplete_music_request(store, app_factory):
    from byte.ai.commands import Router
    from byte.ai.rules import Planner
    from byte.core.context import Context

    router = Router(Planner(store))
    assert router.route("Запусти альбом", Context()).kind == "message"
    album = app_factory("Album.exe", "Альбом", approved=False)
    (item,) = router.route("Запусти альбом", Context()).items
    assert item.plan.app == album and not item.plan.app.approved
    assert router.route("Запусти альбом Лето", Context()).kind == "catalog"
