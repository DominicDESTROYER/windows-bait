"""Build a current-user MSI from the verified ZIP using Windows Python 3.12."""

import argparse
import sys
import tempfile
import zipfile
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

if sys.platform != "win32" or sys.version_info[:2] != (3, 12) or sys.maxsize < 2**32:
    raise SystemExit("Use Windows CPython 3.12 x64 for msilib.")

import msilib as msi
from msilib import add_data, schema, sequence

ROOT = Path(__file__).resolve().parents[1]
DIST = ROOT / "dist"
VERSION = "1.0.0"


def guid(name: str) -> str:
    return "{" + str(uuid5(NAMESPACE_URL, f"byte-assistant/desktop-x64/{name}")).upper() + "}"


def build_msi(source: Path, destination: Path):
    product = "Byte Assistant"
    db = msi.init_database(
        str(destination), schema, product, guid("product/" + VERSION), VERSION, product
    )
    msi.add_tables(db, sequence)
    # Find sibling releases before launch conditions. Remove an older per-user
    # product inside the transaction, before registering the new components.
    for table in ("InstallUISequence", "InstallExecuteSequence"):
        db.OpenView(
            f"UPDATE `{table}` SET `Sequence`=50 WHERE `Action`='FindRelatedProducts'"
        ).Execute(None)
    db.OpenView(
        "UPDATE `InstallExecuteSequence` SET `Sequence`=1520 WHERE `Action`='RemoveExistingProducts'"
    ).Execute(None)
    add_data(
        db,
        "Upgrade",
        [
            (guid("upgrade"), "0.0.0", VERSION, None, 256, "ALL", "BYTE_PREVIOUS"),
            (guid("upgrade"), VERSION, None, None, 2, None, "BYTE_NEWER"),
        ],
    )
    add_data(
        db,
        "LaunchCondition",
        [
            ("Installed OR NOT BYTE_NEWER", "A newer version of Byte Assistant is installed."),
            ("VersionNT64", "This package needs 64-bit Windows."),
        ],
    )
    summary = db.GetSummaryInformation(8)
    summary.SetProperty(msi.PID_TEMPLATE, "x64;1033")
    summary.SetProperty(msi.PID_PAGECOUNT, 500)
    # Long names, compressed files, no elevated privileges needed.
    summary.SetProperty(msi.PID_WORDCOUNT, 2 | 8)
    summary.Persist()
    add_data(
        db,
        "Property",
        [
            ("UpgradeCode", guid("upgrade")),
            ("INSTALLLEVEL", "1"),
            ("ARPPRODUCTICON", "ByteAssistant.ico"),
            ("ARPNOMODIFY", "1"),
            ("SecureCustomProperties", "BYTE_PREVIOUS;BYTE_NEWER"),
        ],
    )
    add_data(
        db,
        "Icon",
        [("ByteAssistant.ico", msi.Binary(str(ROOT / "packaging" / "ByteAssistant.ico")))],
    )
    cabinet = msi.CAB("Byte.cab")
    feature = msi.Feature(db, "Byte", product, None, 1)
    target = msi.Directory(db, cabinet, None, str(source), "TARGETDIR", "SourceDir")
    local = msi.Directory(db, cabinet, target, "", "LocalAppDataFolder", ".")
    programs = msi.Directory(db, cabinet, local, "", "ProgramsDir", "Programs")
    base = msi.Directory(db, cabinet, programs, "", "INSTALLDIR", "BYTEAS~1|ByteAssistant")
    msi.Directory(db, cabinet, target, "", "ProgramMenuFolder", ".")
    paths = {source: base}
    files = sorted(p for p in source.rglob("*") if p.is_file())
    directories = sorted({file.parent for file in files})
    # File components use HKCU key paths, never the application's settings or document folders.
    for index, path in enumerate(sorted(p for p in source.rglob("*") if p.is_dir())):
        parent = paths[path.parent]
        default = parent.make_short(path.name) + "|" + path.name
        paths[path] = msi.Directory(db, cabinet, parent, path.name, f"Folder{index}", default)
    for index, path in enumerate(directories):
        directory = paths[path]
        component = f"Files{index}"
        marker = f"Key{index}"
        ref = path.relative_to(source).as_posix()
        add_data(
            db,
            "Component",
            [(component, guid("component/" + ref), directory.logical, 256 | 4, None, marker)],
        )
        add_data(db, "FeatureComponents", [(feature.id, component)])
        add_data(
            db,
            "Registry",
            [
                (
                    marker,
                    1,
                    r"Software\ByteAssistant\Installer",
                    directory.logical,
                    VERSION,
                    component,
                )
            ],
        )
        add_data(db, "RemoveFile", [(f"Remove{index}", component, None, directory.logical, 2)])
        for file in sorted(p for p in path.iterdir() if p.is_file()):
            name = file.name
            number, file_id = cabinet.append(str(file), name, None)
            short = directory.make_short(name)
            add_data(
                db,
                "File",
                [
                    (
                        file_id,
                        component,
                        short + "|" + name,
                        file.stat().st_size,
                        None,
                        None,
                        512,
                        number,
                    )
                ],
            )
            if file == source / "ByteAssistant.exe":
                shortcut = (
                    "ByteStart",
                    "ProgramMenuFolder",
                    "BYTEAS~1|Byte Assistant",
                    component,
                    f"[#{file_id}]",
                    None,
                    product,
                    None,
                    None,
                    None,
                    1,
                    "INSTALLDIR",
                )
                add_data(
                    db,
                    "Shortcut",
                    [shortcut + (None,) * (len(schema.Shortcut.fields) - len(shortcut))],
                )
    cabinet.commit(db)
    db.Commit()
    print(f"Packaged {len(files)} files in {len(directories)} components.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--portable", action="store_true", help="Package the embedded CPython ZIP")
    args = parser.parse_args()
    archive = DIST / (
        "ByteAssistant-win-x64.zip" if args.portable else "ByteAssistant-PyInstaller-x64.zip"
    )
    runtime = "runtime/pythonw.exe" if args.portable else "_internal/python312.dll"
    with tempfile.TemporaryDirectory() as work:
        source = Path(work) / "ByteAssistant"
        with zipfile.ZipFile(archive) as package:
            package.extractall(work)
        if not (source / "ByteAssistant.exe").is_file() or not (source / runtime).is_file():
            raise ValueError("Invalid application ZIP")
        target = Path(work) / "ByteAssistant-Setup-x64.msi"
        build_msi(source, target)
        import shutil

        shutil.copyfile(target, DIST / target.name)


if __name__ == "__main__":
    main()
