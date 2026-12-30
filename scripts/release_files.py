"""Shared, explicit allowlist for both self-contained distributions."""

import hashlib
import shutil
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BUILD = ROOT / "build"
DIST = ROOT / "dist"
PACKAGING = ROOT / "packaging"
PORTABLE = "ByteAssistant-win-x64.zip"
FROZEN = "ByteAssistant-PyInstaller-x64.zip"


def sha(path: Path) -> str:
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def extras():
    for requirement in (ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines():
        if "==" not in requirement:
            continue
        name = requirement.partition("==")[0].partition("[")[0]
        if name.casefold() not in {"pyside6-essentials", "shiboken6", "pywin32"}:
            yield name


def documents():
    for source in sorted((PACKAGING / "legal").glob("*.txt")):
        yield source, Path("licenses") / source.name
    yield PACKAGING / "legal" / "THIRD_PARTY.md", Path("licenses/THIRD_PARTY.md")
    yield ROOT / "assets" / "DejaVu-LICENSE.txt", Path("licenses/DejaVu-LICENSE.txt")
    for doc in (
        "README.md",
        "docs/WINDOWS.md",
        "docs/TESTS.md",
        "docs/MUSIC.md",
        "docs/SCENARIOS.md",
        "requirements.txt",
    ):
        yield ROOT / doc, Path(doc)
    for directory, pattern in (
        ("docs/screenshots", "*.png"),
        ("docs/benchmarks", "*.json"),
        ("examples", "*.json"),
        ("schemas", "*.json"),
    ):
        for item in sorted((ROOT / directory).glob(pattern)):
            yield item, item.relative_to(ROOT)


def add_documents(folder: Path) -> None:
    for source, relative in documents():
        target = folder / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)


def archive(folder: Path, filename: str) -> Path:
    """Keep the previous output intact until every entry has passed its CRC check."""
    DIST.mkdir(exist_ok=True)
    output = DIST / filename
    with tempfile.TemporaryDirectory(dir=DIST) as work:
        temp = Path(work) / filename
        with zipfile.ZipFile(temp, "w", zipfile.ZIP_DEFLATED, compresslevel=7) as package:
            for file in sorted(folder.rglob("*")):
                if file.is_file() and file.name != "direct_url.json":
                    package.write(file, file.relative_to(folder.parent).as_posix())
        with zipfile.ZipFile(temp) as package:
            if corrupt := package.testzip():
                raise ValueError(corrupt)
        temp.replace(output)
    print(f"{sha(output)}  {output.name}")
    return output
