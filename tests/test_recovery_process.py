"""T12 at a real process boundary, including the SQLite WAL and unfinished step."""

import os
import subprocess
import sys
from pathlib import Path


def crash_only_in_fixture(base):
    from byte.core.spec import parse_scenario
    from byte.core.types import Rights
    from byte.core.workflow import Runner
    from byte.storage.database import Store
    from byte.storage.library import Entry

    class BlockLaunch:
        def browse(self, *_):
            raise AssertionError("Unexpected launch in crash fixture")

        open = launch = reveal = browse

    db = Store(base / "profile/byte.sqlite3")
    folder = base / "Учёба"
    folder.mkdir()
    target = db.add_root(folder, Rights(True, True, True))
    runner = Runner(db, BlockLaunch())
    scenario = parse_scenario(
        {
            "version": 1,
            "id": "crash",
            "name": "Проверка T12",
            "steps": [
                {"id": "a", "op": "note.create", "folder": "folder.dest", "name": "Идеи.md"},
                {"id": "b", "op": "document.open", "file": "result.a"},
                {"id": "c", "op": "timer.start", "minutes": 12},
            ],
        }
    )
    entry = runner.library.save(Entry(scenario, {"folder.dest": target.id}))

    def abort_after_write(*args):
        assert (folder / "Идеи.md").stat().st_size > 0
        # Simulate termination BEFORE the step completion transaction and
        # without unwinding Runner, sqlite3 or interpreter shutdown hooks.
        os._exit(73)

    runner.journal.result = abort_after_write
    runner.run(runner.prepare(entry))


def test_t12_unclean_exit_in_child_process(tmp_path, launcher):
    import byte
    from byte.core.workflow import Runner
    from byte.storage.database import Store

    module = Path(__file__).absolute()
    runner = [
        sys.executable,
        "-B",
        str(module),
        "--isolated-fixture",
        str(tmp_path),
        str(Path(byte.__file__).resolve().parents[1]),
    ]
    child = subprocess.run(runner, timeout=45, capture_output=True, check=False)
    assert child.returncode == 73, child.stderr.decode(errors="replace")[-512:]
    folder = tmp_path / "Учёба"
    document = folder / "Идеи.md"
    contents = document.read_bytes()
    assert contents
    db = Store(tmp_path / "profile/byte.sqlite3")
    try:
        service = Runner(db, launcher)
        assert service.journal.recover() == 1
        assert service.journal.recover() == 0
        rows = service.journal.rows()
        assert [row["state"] for row in rows] == ["interrupted", "skipped", "skipped"]
        assert {row["run_state"] for row in rows} == {"interrupted"}
        assert service.services.alarms.tick(resuming=True) == ([], [])
        assert not service.services.alarms.pending()
        assert not launcher.calls and list(folder.iterdir()) == [document]
        assert document.read_bytes() == contents
        assert db.db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    finally:
        db.close()


if __name__ == "__main__" and sys.argv[1:2] == ["--isolated-fixture"]:
    sys.path.insert(0, sys.argv[3])
    crash_only_in_fixture(Path(sys.argv[2]))
