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


def add_documents(folder: Path) -> None:
    shutil.copytree(PACKAGING / "legal", folder / "licenses")
    for doc in ("README.md", "docs/WINDOWS.md", "docs/TESTS.md"):
        target = folder / doc
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / doc, target)
    for directory, pattern in (("screenshots", "*.png"), ("benchmarks", "*.json")):
        for item in (ROOT / "docs" / directory).glob(pattern):
            target = folder / "docs" / directory / item.name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(item, target)


def archive(folder: Path, filename: str) -> Path:
    """Keep the previous output intact until every entry has passed its CRC check."""
    DIST.mkdir(exist_ok=True)
    output = DIST / filename
    with tempfile.TemporaryDirectory(dir=DIST) as work:
        temp = Path(work) / filename
        with zipfile.ZipFile(temp, "w", zipfile.ZIP_DEFLATED, compresslevel=7) as package:
            for file in sorted(folder.rglob("*")):
                if file.is_file():
                    package.write(file, file.relative_to(folder.parent).as_posix())
        with zipfile.ZipFile(temp) as package:
            if corrupt := package.testzip():
                raise ValueError(corrupt)
        temp.replace(output)
    print(f"{sha(output)}  {output.name}")
    return output
