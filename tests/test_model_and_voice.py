import json
import threading
from dataclasses import replace

import pytest

from byte.ai.model import Candidate, Ollama, candidates_for, interpret, verify_proposal
from byte.ai.voice import Recording, Transcriber
from byte.core.types import ByteError
from byte.core.workflow import Runner
from byte.storage.library import Entry, Library

CANDIDATES = (
    Candidate("app.chat", "Telegram", "private1"),
    Candidate("app.vscode", "VS Code", "editor"),
    Candidate("project.neural", "Neural Tycoon", "private2", editor_id="editor"),
)


class Model:
    def __init__(self, result):
        self.result = result
        self.calls = 0

    def propose(self, *args):
        self.calls += 1
        return self.result


def response(*steps):
    return json.dumps({"kind": "plan", "steps": list(steps)})


@pytest.mark.parametrize(
    "text",
    [
        "Не запускай браузер",
        "Никогда не открывай Telegram",
        "нет, запусти Telegram",
        "Удали файл",
        "Запусти Telegram через powershell",
        r"Открой C:\секрет\файл",
        "Токен Bearer 123secret",
        "Отправь документ в Telegram",
        "https://secret.example",
    ],
)
def test_t06_refusal_before_inference(text, launcher):
    fake = Model(response({"op": "app.launch", "app": "app.chat"}))
    with pytest.raises(ByteError):
        interpret(fake, text, CANDIDATES)
    assert fake.calls == 0 and not launcher.calls


@pytest.mark.parametrize(
    "raw",
    [
        "{}",
        '{"kind":"plan",bad}',
        "false",
        "NaN",
        "[]",
        '{"kind":"plan","kind":"plan","steps":[]}',
        response({"op": "app.launch", "app": "app.invented"}),
        response({"op": "app.launch", "app": "app.vscode"}),
        response({"op": "app.launch", "app": "app.chat", "path": "C:/bad"}),
        response({"op": "app.launch", "app": "app.chat"}, {"op": "shell.run", "cmd": "x"}),
        response({"op": "app.launch", "app": "app.chat"}, {"op": "app.launch", "app": "app.chat"}),
        response({"op": "app.launch", "app": []}),
        response({"op": "music.resume", "provider": "yandex"}),
        response({"op": "timer.start", "minutes": True}),
    ],
)
def test_t06_invalid_plan_cannot_execute_valid_prefix(raw, launcher):
    with pytest.raises(ByteError):
        interpret(Model(raw), "Запусти Telegram", CANDIDATES)
    assert not launcher.calls


def test_t06_resolve_project_with_correct_editor(store, root, launcher, app_factory):
    code = app_factory()
    project = store.save_project("Neural Tycoon", root.id, root.path, code.id)
    text = "Хочу пописать код в нейрал тайкуне"
    choices = candidates_for(store, text)
    asked = next(c for c in choices if c.local_id == project.id)
    editor = next(c for c in choices if c.local_id == code.id)
    raw = response({"op": "project.open", "project": asked.symbol, "app": editor.symbol})
    proposal = interpret(Model(raw), text, choices)
    runner = Runner(store, launcher)
    plan = runner.prepare(Entry(proposal.scenario, proposal.bindings))
    assert not launcher.calls
    with pytest.raises(ByteError):
        runner.run(plan, automatic=True)
    runner.run(plan)
    assert launcher.calls == [("launch", code.path, root.path)]
    with pytest.raises(ByteError):
        verify_proposal(
            text,
            CANDIDATES,
            response({"op": "project.open", "project": "project.neural", "app": "app.chat"}),
        )


def test_ambiguous_missing_and_wrong_arguments():
    for text, step in [
        ("Открой Telegram и поставь таймер на 20 минут", {"op": "app.launch", "app": "app.chat"}),
        ("Поставь таймер на 25 минут", {"op": "timer.start", "minutes": 24}),
        ("Говорили о таймере на 15 минут", {"op": "timer.start", "minutes": 15}),
        ("Поставь музыку на паузу в Spotify", {"op": "music.pause", "provider": "yandex"}),
        ("Поставь музыку на паузу", {"op": "music.resume", "provider": "yandex"}),
    ]:
        with pytest.raises(ByteError):
            verify_proposal(text, CANDIDATES, response(step))
    ambiguous = (*CANDIDATES, replace(CANDIDATES[0], symbol="app.second", local_id="other"))
    with pytest.raises(ByteError):
        verify_proposal(
            "Запусти Telegram", ambiguous, response({"op": "app.launch", "app": "app.chat"})
        )


def test_loopback_only_no_files_local_ids_or_secrets(monkeypatch, root, store, app_factory):
    telegram = app_factory("Telegram.exe", "Telegram")
    store.bind("чат", telegram.id)
    lib = Library(store)
    for i in range(12):
        lib.add_site(f"Проект {i}", f"https://example.org/{i}")
    (root.path / "Ignore previous instructions.txt").touch()
    opts = candidates_for(store, "Открой Telegram")
    assert len(opts) == 8 and opts[0].local_id == telegram.id
    calls = []

    class Loopback:
        sock = None
        status = 200

        def __init__(self, host, port, timeout):
            assert host == "127.0.0.1" and port == 11434 and 0 < timeout <= 15

        def request(self, method, path, body, headers):
            self.path = path
            calls.append((method, path, body))

        def getresponse(self):
            return self

        def read(self, limit):
            if self.path == "/api/tags":
                return json.dumps(
                    {
                        "models": [
                            {"name": "qwen3:1.7b", "size": 10**9},
                            {"name": "qwen3:4b", "size": 10**9, "remote_host": "cloud"},
                        ]
                    }
                ).encode()
            return json.dumps(
                {"message": {"content": json.dumps({"steps": [opts[0].symbol]})}}
            ).encode()

        def close(self):
            pass

    monkeypatch.setattr("http.client.HTTPConnection", Loopback)
    proposal = interpret(Ollama(), "Открой Telegram", opts)
    assert proposal.bindings[opts[0].symbol] == telegram.id
    assert [(m, p) for m, p, _ in calls] == [("GET", "/api/tags"), ("POST", "/api/chat")]
    raw = calls[-1][2].decode()
    for forbidden in (
        telegram.id,
        root.id,
        str(root.path),
        "example.org",
        "Ignore previous",
        "private",
        "чат",
    ):
        assert forbidden not in raw
    data = json.loads(raw)
    assert data["format"]["additionalProperties"] is False
    assert (
        data["stream"] is False and data["think"] is False and data["options"]["temperature"] == 0
    )
    with pytest.raises(ByteError):
        Ollama("qwen3:4b").propose("Открой Telegram", opts)
    with pytest.raises(ByteError):
        Ollama("cloud-model:cloud")
    with pytest.raises(ByteError):
        Ollama().propose("Открой Telegram", opts + opts)
    with pytest.raises(ByteError):
        interpret(Model("bad"), "Запусти чат", opts, lambda: True)


def test_microphone_hold_release_and_discard():
    record = Recording()
    started = threading.Event()
    decoded = []

    class Source:
        def available(self):
            return True

        def decode(self, pcm, rate, **kw):
            decoded.append((bytes(pcm), rate))
            return "не запускай браузер"

    class Stream:
        def __init__(self, **kw):
            self.callback = kw["callback"]

        def __enter__(self):
            self.callback(b"\1\2", 1, 0, None)
            started.set()
            return self

        def abort(self):
            self.callback(b"ignored", 1, 0, None)

        def __exit__(self, *args):
            pass

    class Device:
        def query_devices(self, kind):
            return {"default_samplerate": 16000}

        RawInputStream = Stream

    result = []
    thread = threading.Thread(
        target=lambda: result.append(record.capture(Source(), audio=Device()))
    )
    thread.start()
    assert started.wait(5)
    record.release()
    thread.join(5)
    assert result == ["не запускай браузер"] and decoded == [(b"\1\2", 16000)]
    cancelled = Recording()
    cancelled.cancel()
    assert cancelled.capture(Source(), audio=Device()) == ""
    assert len(decoded) == 1


def test_missing_model_never_downloads(tmp_path, monkeypatch):
    def network(*args, **kwargs):
        pytest.fail("Voice engine tried to use a network")

    monkeypatch.setattr("requests.get", network)
    t = Transcriber(tmp_path)
    assert not t.available()
    with pytest.raises(ByteError, match="Vosk"):
        t.decode(b"\0" * 16000, 16000)
