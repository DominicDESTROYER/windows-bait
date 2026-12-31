"""Check the Windows ZIPs against the working copy before packaging the MSI."""

import argparse
import json
import posixpath
import re
import tomllib
import zipfile
from pathlib import PurePosixPath

import pefile
from release_files import DIST, FROZEN, PORTABLE, ROOT, documents, sha
from voice_model import NAME

PREFIX = "ByteAssistant/"
VARIANTS = {"PyInstaller": FROZEN, "Portable": PORTABLE}


def verify_gui(pe):
    if pe.OPTIONAL_HEADER.Subsystem != 2:
        raise ValueError("Expected Windows GUI subsystem")
    resources = {item.id: item for item in pe.DIRECTORY_ENTRY_RESOURCE.entries}
    if not {3, 14, 16, 24}.issubset(resources):
        raise ValueError("Icon, version or manifest missing")
    data = resources[24].directory.entries[0].directory.entries[0].data.struct
    manifest = pe.get_data(data.OffsetToData, data.Size)
    if b"asInvoker" not in manifest or b"PerMonitorV2" not in manifest:
        raise ValueError("Check Windows manifest")
    version = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"][
        "version"
    ]
    major, minor, patch = (int(x) for x in version.split("."))
    info = pe.VS_FIXEDFILEINFO[0]
    if (info.FileVersionMS, info.FileVersionLS) != (major * 65536 + minor, patch * 65536):
        raise ValueError(f"Expected version {version}")


def verify_docs(files):
    for source, relative in documents():
        name = relative.as_posix()
        if files.get(name) != source.read_bytes():
            raise ValueError(f"Missing or different document {name}")
        if name.endswith(".json"):
            json.loads(files[name].decode("utf-8"))
        if name.endswith(".md"):
            for ref in re.findall(r"\]\(([^)]+)\)", files[name].decode("utf-8")):
                if ref.startswith(("https://", "http://", "#")):
                    continue
                target = posixpath.normpath(
                    posixpath.join(posixpath.dirname(name), ref.split("#")[0])
                )
                if target not in files:
                    raise ValueError(f"Broken link from {name} to {target}")


def verify(variant):
    archive = DIST / VARIANTS[variant]
    docs = {rel.as_posix() for _, rel in documents()}
    data = {}
    native = 0
    with zipfile.ZipFile(archive) as package:
        entries = package.infolist()
        names = {p.filename.casefold() for p in entries}
        if len(entries) != len(names):
            raise ValueError("Duplicate or case-colliding ZIP entries")
        for entry in entries:
            name = entry.filename
            parts = PurePosixPath(name).parts
            if (
                not name.startswith(PREFIX)
                or ".." in parts
                or "\\" in name
                or ":" in name
                or "//" in name
                or entry.is_dir()
            ):
                raise ValueError("Invalid archive path")
            if (
                name.lower().endswith(
                    (
                        ".env",
                        ".db",
                        ".sqlite",
                        ".sqlite3",
                        ".log",
                        ".wav",
                        ".pyc",
                        ".pyo",
                        ".gguf",
                        "direct_url.json",
                        "-wal",
                        "-shm",
                    )
                )
                or {".git", "__pycache__", ".pytest_cache"} & set(parts)
                or "-asio.dll" in name.lower()
            ):
                raise ValueError(f"Unexpected data in archive {name}")
            relative = name.removeprefix(PREFIX)
            content = package.read(entry)  # includes the CRC check
            if relative in docs:
                data[relative] = content
            if relative.lower().endswith((".exe", ".dll", ".pyd")):
                gui = relative == "ByteAssistant.exe"
                with pefile.PE(data=content, fast_load=not gui) as pe:
                    if pe.FILE_HEADER.Machine != 0x8664:
                        raise ValueError(f"Expected Windows x64 module {relative}")
                    if gui:
                        verify_gui(pe)
                native += 1
        verify_docs(data)
        for required in (
            "ByteAssistant/ByteAssistant.exe",
            "libportaudio64bit.dll",
            "libvosk.dll",
            "win32cred.pyd",
            "win32crypt.pyd",
            "certifi/cacert.pem",
            "yandex_music/__init__.py",
            "qwindows.dll",
            f"models/{NAME}/am/final.mdl",
            f"models/{NAME}/graph/HCLr.fst",
            "assets/DejaVuSans.ttf",
        ):
            if not any(
                n.endswith("/" + required.casefold()) or n == required.casefold() for n in names
            ):
                raise ValueError(f"Missing runtime dependency {required}")
        if variant == "Portable":
            for source in (ROOT / "src/byte").rglob("*.py"):
                local = source.relative_to(ROOT / "src").as_posix()
                if package.read(PREFIX + "runtime/app/" + local) != source.read_bytes():
                    raise ValueError(f"Stale module {local}")
        size = sum(item.file_size for item in entries)
    return {
        "file": archive.name,
        "files": len(entries),
        "native_x64": native,
        "checked_documents": len(data),
        "unpacked_bytes": size,
        "bytes": archive.stat().st_size,
        "sha256": sha(archive),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--variant", choices=VARIANTS)
    arg = parser.parse_args()
    print(
        json.dumps(
            [verify(name) for name in ([arg.variant] if arg.variant else VARIANTS)], indent=2
        )
    )
