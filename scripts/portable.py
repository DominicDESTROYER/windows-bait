"""Assemble a Windows x64 ZIP on Python 3.12, without cross-freezing with PyInstaller."""

import argparse
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
import zipfile
from pathlib import Path

import pefile
from release_files import BUILD, PACKAGING, PORTABLE, ROOT, add_documents, archive, sha
from voice_model import BASE as MODEL_DIR
from voice_model import NAME, prepare

EMBED = "python-3.12.10-embed-amd64.zip"
PYTHON_HASH = "4acbed6dd1c744b0376e3b1cf57ce906f9dc9e95e68824584c8099a63025a3c3"
MODULES = ("Core", "Gui", "Widgets", "Svg", "Network", "Xml")
QT_FILES = {
    "PySide6/__init__.py",
    "PySide6/_config.py",
    "PySide6/_git_pyside_version.py",
    "PySide6/pyside6.abi3.dll",
    "PySide6/plugins/platforms/qwindows.dll",
    "PySide6/plugins/platforms/qoffscreen.dll",
    "PySide6/plugins/imageformats/qico.dll",
    "PySide6/plugins/imageformats/qsvg.dll",
    "PySide6/translations/qtbase_ru.qm",
    *(f"PySide6/Qt6{x}.dll" for x in MODULES),
    *(f"PySide6/Qt{x}.pyd" for x in MODULES),
}
WIN_FILES = {
    "win32/_win32sysloader.pyd",
    "win32/win32api.pyd",
    "win32/win32cred.pyd",
    "win32/win32crypt.pyd",
    "win32/lib/pywintypes.py",
    "win32/lib/win32con.py",
    "win32/lib/win32timezone.py",
    "pythoncom.py",
    "win32com/__init__.py",
    "win32comext/shell/__init__.py",
    "win32comext/shell/shell.pyd",
    "win32comext/shell/shellcon.py",
    "win32/license.txt",
    "win32com/License.txt",
    "pywin32_system32/pythoncom312.dll",
    "pywin32_system32/pywintypes312.dll",
}


def inputs(offline: bool) -> tuple[Path, list[Path]]:
    embed = BUILD / EMBED
    wheel_dir = BUILD / "win-wheels"
    lock = PACKAGING / "win-wheels.txt"
    sources = PACKAGING / "portable-sources.txt"
    if not offline:
        if not embed.exists():
            url = f"https://www.python.org/ftp/python/3.12.10/{EMBED}"
            with urllib.request.urlopen(url, timeout=120) as response, embed.open("xb") as dest:
                shutil.copyfileobj(response, dest)
        subprocess.run(
            [
                sys.executable,
                "-m",
                "pip",
                "download",
                "--no-deps",
                "--only-binary=:all:",
                "--implementation",
                "cp",
                "--python-version",
                "312",
                "--platform",
                "win_amd64",
                "--abi",
                "cp312",
                "--dest",
                str(wheel_dir),
                "--require-hashes",
                "-r",
                str(lock),
            ],
            check=True,
        )
        subprocess.run(
            [
                sys.executable,
                "-m",
                "pip",
                "download",
                "--no-deps",
                "--no-binary=:all:",
                "--dest",
                str(wheel_dir),
                "--require-hashes",
                "-r",
                str(sources),
            ],
            check=True,
        )
    if sha(embed) != PYTHON_HASH:
        raise ValueError(f"Unexpected checksum: {EMBED}")
    pins = [
        line
        for p in (lock, sources)
        for line in p.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    hashes = {line.partition("--hash=sha256:")[2] for line in pins}
    files = {sha(p): p for p in wheel_dir.iterdir() if p.name.endswith((".whl", ".tar.gz"))}
    wanted = {
        re.sub(r"\[.*?\]", "", r.partition(";")[0]).replace("_", "-").casefold()
        for r in (ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines()
        if "==" in r
    }
    if {r.split()[0].casefold() for r in pins} != wanted or len(hashes) != len(pins):
        raise ValueError("Inconsistent runtime lock files")
    if not hashes.issubset(files):
        raise ValueError("Missing or modified Windows packages")
    return embed, [files[h] for h in sorted(hashes)]


def extract_python_sources(source, packages):
    """Only these three hash-pinned pure Python dependencies have no published wheel."""
    root = source.name.removesuffix(".tar.gz")
    with tarfile.open(source, "r:gz") as archive:
        for item in archive.getmembers():
            path = item.name.removeprefix(root + "/")
            if not item.isfile():
                continue
            if path in {
                "srt.py",
                "stringcase.py",
                "betterproto/__init__.py",
                "betterproto/casing.py",
            }:
                target = packages / path
            elif path in {"LICENSE", "PKG-INFO"}:
                target = packages / (root + ".egg-info") / path
            else:
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with archive.extractfile(item) as src:
                target.write_bytes(src.read())


def compile_launcher(destination: Path):
    env = dict(
        os.environ,
        ZIG_GLOBAL_CACHE_DIR=str(BUILD / "zig-global"),
        ZIG_LOCAL_CACHE_DIR=str(BUILD / "zig-cache"),
    )
    zig = [sys.executable, "-m", "ziglang"]
    res = BUILD / "launcher.res"
    subprocess.run([*zig, "rc", "/fo", str(res), "launcher.rc"], cwd=PACKAGING, env=env, check=True)
    subprocess.run(
        [
            *zig,
            "cc",
            "-target",
            "x86_64-windows-gnu",
            "-O2",
            "-s",
            "-municode",
            "-Wl,--subsystem,windows",
            "launcher.c",
            str(res),
            "-o",
            str(destination),
        ],
        cwd=PACKAGING,
        env=env,
        check=True,
    )


def assemble(folder: Path, embed: Path, wheels: list[Path]):
    folder.mkdir()
    compile_launcher(folder / "ByteAssistant.exe")
    runtime = folder / "runtime"
    with zipfile.ZipFile(embed) as archive:
        archive.extractall(runtime)
    packages = runtime / "Lib" / "site-packages"
    for wheel in wheels:
        if wheel.name.endswith(".tar.gz"):
            extract_python_sources(wheel, packages)
            continue
        compact = wheel.name.lower().startswith(("pyside6_essentials-", "pywin32-", "shiboken6-"))
        with zipfile.ZipFile(wheel) as archive:
            for name in archive.namelist():
                if "/__pycache__/" in name or name.endswith((".pyc", ".pyo", ".dylib")):
                    continue
                if (
                    name.startswith("_sounddevice_data/")
                    and name.endswith(".dll")
                    and not name.endswith("/libportaudio64bit.dll")
                ):
                    continue
                if (
                    not compact
                    or name in WIN_FILES
                    or name in QT_FILES
                    or name.startswith(
                        (
                            "shiboken6/",
                            "PySide6/support/",
                            "PySide6/msvcp",
                            "PySide6/vcruntime",
                        )
                    )
                    or ".dist-info/" in name
                ):
                    archive.extract(name, packages)
    for name in QT_FILES | WIN_FILES:
        if not (packages / name).is_file():
            raise ValueError(f"Wheel is missing {name}")
    # CPython embeddable distribution, explicit module paths, no user site or PYTHONPATH.
    for dll in (packages / "pywin32_system32").glob("*.dll"):
        shutil.move(dll, runtime / dll.name)
    (runtime / "python312._pth").write_text(
        "python312.zip\n.\napp\nLib\\site-packages\nLib\\site-packages\\win32\n"
        "Lib\\site-packages\\win32\\lib\n",
        encoding="ascii",
    )
    (runtime / "qt.conf").write_text(
        "[Paths]\nPrefix=Lib/site-packages/PySide6\nPlugins=plugins\nTranslations=translations\n",
        encoding="ascii",
    )
    src = ROOT / "src"
    for source in (src / "byte").rglob("*.py"):
        target = runtime / "app" / source.relative_to(src)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
    (runtime / "assets").mkdir()
    shutil.copyfile(ROOT / "assets" / "DejaVuSans.ttf", runtime / "assets" / "DejaVuSans.ttf")
    shutil.copytree(MODEL_DIR / NAME, runtime / "models" / NAME)
    add_documents(folder)


def verify(folder: Path):
    native = [p for p in folder.rglob("*") if p.suffix.lower() in {".dll", ".exe", ".pyd"}]
    names = {path.name.casefold() for path in native}
    expected = {
        "byteassistant.exe",
        "pythonw.exe",
        "python312.dll",
        "sqlite3.dll",
        "qwindows.dll",
        "qtwidgets.pyd",
        "shiboken.pyd",
        "shell.pyd",
        "win32cred.pyd",
        "libvosk.dll",
        "libportaudio64bit.dll",
    }
    if not expected.issubset(names):
        raise ValueError(f"Missing native dependencies: {expected - names}")
    for path in native:
        with pefile.PE(str(path), fast_load=True) as image:
            if image.FILE_HEADER.Machine != 0x8664:
                raise ValueError(f"Expected x64: {path.name}")
            if path.name == "ByteAssistant.exe" and image.OPTIONAL_HEADER.Subsystem != 2:
                raise ValueError("Not a Windows GUI binary")
            image.parse_data_directories(
                directories=[pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_IMPORT"]]
            )
            for dependency in getattr(image, "DIRECTORY_ENTRY_IMPORT", []):
                dll = dependency.dll.decode("ascii").lower()
                if (
                    dll.startswith(
                        (
                            "qt6",
                            "pyside",
                            "shiboken",
                            "python",
                            "pywin",
                            "vcruntime",
                            "msvcp140",
                            "libffi",
                            "sqlite3",
                            "libcrypto",
                            "libssl",
                        )
                    )
                    and dll not in names
                ):
                    raise ValueError(f"{path.name} requires {dll}")
    for path in (folder / "runtime" / "app").rglob("*.py"):
        compile(path.read_bytes(), str(path), "exec")
    print(f"Verified architecture and non-system imports of {len(native)} Windows PE files")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--offline", action="store_true", help="Use verified files already in build/"
    )
    args = parser.parse_args()
    BUILD.mkdir(exist_ok=True)
    prepare(MODEL_DIR / (NAME + ".zip") if args.offline else None)
    embed, wheels = inputs(args.offline)
    with tempfile.TemporaryDirectory(dir=BUILD) as work:
        folder = Path(work) / "ByteAssistant"
        assemble(folder, embed, wheels)
        verify(folder)
        archive(folder, PORTABLE)


if __name__ == "__main__":
    main()
