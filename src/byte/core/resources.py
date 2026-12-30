"""Locate read-only data inside either supported Windows distribution or source tree."""

import os
import sys
from pathlib import Path


def packaged() -> Path | None:
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return Path(sys._MEIPASS)
    runtime = Path(sys.executable).parent
    if (runtime / "python312._pth").is_file() and (runtime / "app" / "byte").is_dir():
        return runtime
    return None


def resource(name: str) -> Path:
    base = packaged()
    if base is None:
        base = Path(__file__).resolve().parents[3]
        if name == "models":
            base = base / "build"
    return base / name


def prepare_runtime():
    base = packaged()
    if base is not None:
        # The Windows Kaldi build can only resolve narrow paths. Anchor a relative
        # model path once before starting workers, even in a Unicode install directory.
        os.chdir(base)
