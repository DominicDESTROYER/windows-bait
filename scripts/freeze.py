"""Freeze the GUI with native PyInstaller on Windows, check startup and produce a ZIP."""

import os
import shutil
import subprocess
import sys
import tempfile
from importlib.metadata import distribution
from pathlib import Path

from release_files import BUILD, FROZEN, PACKAGING, ROOT, add_documents, archive


def freeze(work: Path) -> Path:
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
            f"--icon={PACKAGING / 'ByteAssistant.ico'}",
            f"--manifest={PACKAGING / 'launcher.manifest'}",
            f"--version-file={PACKAGING / 'version_info.txt'}",
            f"--specpath={work}",
            f"--workpath={work / 'temp'}",
            f"--distpath={folder.parent}",
            "--hidden-import=win32timezone",
            "--hidden-import=win32com.shell.shell",
            "--hidden-import=win32com.shell.shellcon",
            str(ROOT / "scripts" / "byte_launcher.py"),
        ],
        cwd=ROOT,
        env=env,
        check=True,
    )
    subprocess.run(
        [str(folder / "ByteAssistant.exe"), "--check"], cwd=folder, check=True, timeout=60
    )
    print("Frozen GUI smoke check passed")
    return folder


def main():
    if sys.platform != "win32" or sys.version_info[:2] != (3, 12) or sys.maxsize < 2**32:
        raise SystemExit("Use Windows CPython 3.12 x64 for PyInstaller.")
    BUILD.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=BUILD) as work:
        folder = freeze(Path(work))
        add_documents(folder)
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
