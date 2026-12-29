"""Repeatable local benchmark. Uses only newly created, empty temporary files."""

import argparse
import json
import math
import platform
import sqlite3
import statistics
import tempfile
from pathlib import Path
from time import perf_counter

from byte.ai.rules import Planner
from byte.search.indexer import scan
from byte.storage.database import Store


def stats(measurements: list[float]) -> dict[str, float]:
    ordered = sorted(measurements)
    return {
        "median_ms": round(statistics.median(ordered), 2),
        "p95_ms": round(ordered[math.ceil(0.95 * len(ordered)) - 1], 2),
        "max_ms": round(ordered[-1], 2),
    }


def gui_benchmark(store, queries, runs):
    start = perf_counter()
    from PySide6 import __version__
    from PySide6.QtCore import QEventLoop, Qt, QTimer
    from PySide6.QtWidgets import QApplication

    from byte.core.executor import Executor
    from byte.ui.jobs import Jobs
    from byte.ui.palette import Palette
    from byte.ui.theme import apply_theme
    from byte.windows.launcher import WindowsLauncher

    app = QApplication([])
    apply_theme(app)
    jobs = Jobs(store.close)
    palette = Palette(store, Executor(store, WindowsLauncher()), jobs, tray=False)
    timings = []
    for _ in range(runs + 1):
        palette.present()
        app.processEvents()
        palette.repaint()
        assert palette.isVisible() and palette.width() <= 720
        timings.append((perf_counter() - start) * 1000)
        palette.hide()
        app.processEvents()
        start = perf_counter()
    # Include the 110 ms debounce, the worker, the queued callback and actual row painting.
    # This never presses Enter or delegates a document to the operating system.
    palette.present()
    app.processEvents()
    loop = QEventLoop()
    timeout = QTimer()
    timeout.setSingleShot(True)
    timeout.timeout.connect(loop.quit)
    jobs.done.connect(loop.quit, Qt.ConnectionType.QueuedConnection)
    live = []
    for i in range(-1, runs):
        timeout.start(30_000)
        start = perf_counter()
        palette.command.setText(queries[i % len(queries)])
        loop.exec()
        if not timeout.isActive():
            raise RuntimeError("The live query timed out")
        timeout.stop()
        app.processEvents()
        palette.repaint()
        elapsed = (perf_counter() - start) * 1000
        assert palette.mode == "suggestions" and len(palette.rows) == 5
        assert all(row.isVisible() for row in palette.rows)
        if i >= 0:
            live.append(elapsed)
    palette.hide()
    app.removeEventFilter(palette)
    jobs.close()
    return {
        "qt": __version__,
        "platform_plugin": app.platformName(),
        "import_to_first_paint_ms": round(timings[0], 2),
        "warm_show": stats(timings[1:]),
        "query_to_five_painted_rows": stats(live),
    }


def run(files: int, runs: int, gui: bool) -> dict:
    report = {
        "os": platform.platform(),
        "python": platform.python_version(),
        "sqlite": sqlite3.sqlite_version,
        "files": files,
        "runs": runs,
    }
    subjects = ("Физика", "Дискретная математика", "История", "Электроника")
    topics = ("Лабораторная", "Отчёт", "Конспект", "Презентация", "ЛР")
    formats = ("pdf", "docx", "md", "pptx", "txt")
    with tempfile.TemporaryDirectory(prefix="byte-bench-") as work:
        base = Path(work)
        library = base / "Учёба"
        library.mkdir()
        store = Store(base / "index.sqlite")
        try:
            root = store.add_root(library)
            for i in range(files):
                if i % 1000 == 0:
                    directory = library / f"Семестр {i // 1000:03d}"
                    directory.mkdir()
                subject = subjects[i % len(subjects)]
                topic = topics[i // len(subjects) % len(topics)]
                ext = formats[i // 20 % len(formats)]
                (directory / f"{topic} {i:06d} — {subject}.{ext}").touch(exist_ok=False)
            start = perf_counter()
            if not scan(store, root):
                raise RuntimeError("Initial indexing failed")
            report["initial_scan_s"] = round(perf_counter() - start, 3)
            report["rows"] = store.states()[0].count
            assert report["rows"] == files + math.ceil(files / 1000)
            planner = Planner(store)
            queries = [
                "Найди PDF",
                "Открой последнюю лабу по физике",
                "Найди PDF по дискретке в Учёбе",
                "Найди отчёт",
                "Найди конспект история",
            ]
            for query in queries:
                assert len(planner.suggest(query).items) == 5, query
            measurements = []
            for n in range(runs):
                query = queries[n % len(queries)]
                start = perf_counter()
                hits = planner.suggest(query)
                measurements.append((perf_counter() - start) * 1000)
                assert len(hits.items) == 5
            report["query_to_five_choices"] = stats(measurements)
            if gui:
                report["gui"] = gui_benchmark(store, queries, runs)
        finally:
            store.close()
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--files", type=int, default=100_000)
    parser.add_argument("--runs", type=int, default=100)
    parser.add_argument("--gui", action="store_true")
    args = parser.parse_args()
    if args.files < 1000 or args.runs < 1:
        parser.error("Use at least 1,000 files and one run")
    print(json.dumps(run(args.files, args.runs, args.gui), indent=2))
