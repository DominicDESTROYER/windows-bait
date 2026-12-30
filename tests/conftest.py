import os
from pathlib import Path

import pytest

from byte.core.executor import Executor
from byte.core.types import Rights
from byte.storage.database import Store
from byte.windows.catalog import inspect_app

if os.name != "nt":
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


class Recorder:
    """Never delegates to the OS, even when running on Windows."""

    def __init__(self):
        self.calls = []

    def open(self, path: Path):
        self.calls.append(("open", path))

    def reveal(self, path: Path):
        self.calls.append(("reveal", path))

    def browse(self, url: str):
        self.calls.append(("browse", url))

    def launch(self, exe: Path, target: Path | None = None):
        self.calls.append(("launch", exe, target))


@pytest.fixture
def store(tmp_path):
    db = Store(tmp_path / "data" / "test.sqlite")
    yield db
    db.close()


@pytest.fixture
def root(store, tmp_path):
    folder = tmp_path / "Учёба"
    folder.mkdir()
    return store.add_root(folder, Rights(True, True, True))


@pytest.fixture
def launcher():
    return Recorder()


@pytest.fixture
def executor(store, launcher):
    return Executor(store, launcher)


@pytest.fixture
def app_factory(store, tmp_path):
    def make(filename="Code.exe", name="Visual Studio Code", *, approved=True):
        folder = tmp_path / "Программы"
        folder.mkdir(exist_ok=True)
        path = folder / filename
        path.write_bytes(b"synthetic test marker, no executable code")
        return store.save_app(inspect_app(path, name, approve=approved))

    return make
