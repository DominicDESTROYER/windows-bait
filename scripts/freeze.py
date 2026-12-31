"""Freeze the GUI with native PyInstaller on Windows, check startup and produce a ZIP."""

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
from importlib.metadata import distribution
from pathlib import Path

from release_files import BUILD, FROZEN, PACKAGING, ROOT, add_documents, archive, extras
from voice_model import NAME, prepare


def freeze(work: Path, *, offline=False) -> Path:
    prepare(BUILD / "models" / (NAME + ".zip") if offline else None)
    folder = work / "out" / "ByteAssistant"
    env = dict(os.environ, PYINSTALLER_CONFIG_DIR=str(BUILD / "pyi-cache"))
    subprocess.run(
        [
            sys.executable,
            "-m",
            "PyInstaller",
            "--onedir",
            "--windowed",
            "--noupx",
            "--name=ByteAssistant",
            f"--paths={ROOT / 'src'}",
            f"--additional-hooks-dir={PACKAGING / 'hooks'}",
            f"--icon={PACKAGING / 'ByteAssistant.ico'}",
            f"--manifest={PACKAGING / 'launcher.manifest'}",
            f"--version-file={PACKAGING / 'version_info.txt'}",
            f"--specpath={work}",
            f"--workpath={work / 'temp'}",
            f"--distpath={folder.parent}",
            "--hidden-import=win32timezone",
            "--hidden-import=win32cred",
            "--hidden-import=win32crypt",
            "--hidden-import=_cffi_backend",
            "--collect-binaries=vosk",
            "--collect-data=certifi",
            "--collect-data=docx",
            "--collect-data=reportlab",
            "--collect-submodules=yandex_music.ynison",
            "--collect-submodules=websockets.sync",
            "--collect-submodules=websockets.asyncio",
            "--exclude-module=pytest",
            "--exclude-module=tkinter",
            f"--add-data={ROOT / 'assets' / 'DejaVuSans.ttf'}:assets",
            f"--add-data={BUILD / 'models' / NAME}:models/{NAME}",
            "--hidden-import=win32com.shell.shell",
            "--hidden-import=win32com.shell.shellcon",
            str(ROOT / "scripts" / "byte_launcher.py"),
        ],
        cwd=ROOT,
        env=env,
        check=True,
    )
    subprocess.run(
        [str(folder / "ByteAssistant.exe"), "--check"], cwd=folder, check=True, timeout=150
    )
    print("Frozen GUI smoke check passed")
    return folder


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--offline", action="store_true", help="Require the cached Vosk model ZIP")
    args = parser.parse_args()
    if sys.platform != "win32" or sys.version_info[:2] != (3, 12) or sys.maxsize < 2**32:
        raise SystemExit("Use Windows CPython 3.12 x64 for PyInstaller.")
    BUILD.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=BUILD) as work:
        folder = freeze(Path(work), offline=args.offline)
        add_documents(folder)
        for package in extras():
            dist = distribution(package)
            for path in dist.files or []:
                if (
                    path.name.lower().startswith(("licen", "copying", "notice", "authors"))
                    and path.suffix.casefold() not in {".py", ".pyc"}
                    and ".." not in path.parts
                ):
                    target = folder / "licenses" / "python" / package / path.name
                    if not dist.locate_file(path).is_file():
                        continue
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(dist.locate_file(path), target)
        # Preserve distribution notices when PyInstaller collects only runtime modules.
        site = Path(sys.prefix) / "Lib" / "site-packages"
        for source, name in (
            (Path(sys.base_prefix) / "LICENSE.txt", "Python.txt"),
            (site / "win32" / "license.txt", "win32.txt"),
            (site / "win32com" / "License.txt", "win32com.txt"),
        ):
            shutil.copyfile(source, folder / "licenses" / name)
        bootloader = distribution("pyinstaller")
        notice = next(path for path in bootloader.files if path.name == "COPYING.txt")
        shutil.copyfile(bootloader.locate_file(notice), folder / "licenses" / "PyInstaller.txt")
        archive(folder, FROZEN)


if __name__ == "__main__":
    main()
