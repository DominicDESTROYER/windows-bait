import socket

from byte import diagnostics
from byte.core.types import ByteError
from byte.windows.launcher import WindowsLauncher
from byte.windows.secrets import Vault


def test_self_check_runs_in_an_empty_profile_without_external_actions(tmp_path, monkeypatch):
    attempted = []

    def external(*args, **kwargs):
        attempted.append(True)
        raise AssertionError("Unexpected external action")

    monkeypatch.setattr(diagnostics.tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(socket, "create_connection", external)
    for cls, methods in (
        (WindowsLauncher, ("open", "launch", "browse", "reveal")),
        (Vault, ("read", "write", "delete")),
    ):
        for method in methods:
            monkeypatch.setattr(cls, method, external)
    results = diagnostics.run_checks()
    assert len(results) == 8 and all(row.code == "ok" for row in results)
    output = diagnostics.summary(results)
    assert "8 из 8" in output and "Имитаторы" in output
    assert str(tmp_path) not in output and "Идеи" not in output
    assert not list(tmp_path.iterdir()) and not attempted


def test_self_check_never_returns_exception_text_and_can_cancel(monkeypatch):
    def broken():
        raise ByteError("private/имя", "Чувствительные данные")

    monkeypatch.setattr(diagnostics, "CHECKS", [("Проверка", broken), ("Отмена", broken)])
    cancelled = iter([False, True])
    results = diagnostics.run_checks(lambda: next(cancelled))
    assert len(results) == 1 and results[0].code == "check"
    assert "имя" not in diagnostics.summary(results)
    assert "Чувствительные данные" not in diagnostics.summary(results)
