"""Optional build-time download. The installed Byte process never fetches a voice model."""

import argparse
import hashlib
import shutil
import tempfile
import zipfile
from pathlib import Path
from urllib.request import urlopen

NAME = "vosk-model-small-ru-0.22"
URL = f"https://alphacephei.com/vosk/models/{NAME}.zip"
SHA256 = "961d5ff98a17f4aa6de69864d0aa71fa5bac682301d2b5d17a3f24c5c99a46d4"
BASE = Path(__file__).resolve().parents[1] / "build" / "models"


def prepare(archive: Path | None = None):
    BASE.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=BASE) as td:
        if archive is None:
            archive = BASE / (NAME + ".zip")
            if not archive.exists():
                tmp = Path(td) / "model.zip"
                with urlopen(URL, timeout=45) as response, tmp.open("wb") as stream:
                    shutil.copyfileobj(response, stream)
                if hashlib.sha256(tmp.read_bytes()).hexdigest() != SHA256:
                    raise ValueError("Неверная контрольная сумма модели Vosk.")
                tmp.replace(archive)
        if hashlib.sha256(archive.read_bytes()).hexdigest() != SHA256:
            raise ValueError("Неверная контрольная сумма модели Vosk.")
        with zipfile.ZipFile(archive) as source:
            names = source.namelist()
            if any(not n.startswith(NAME + "/") or ".." in Path(n).parts for n in names):
                raise ValueError("Неправильная структура архива.")
            source.extractall(td)
        target = BASE / NAME
        shutil.copytree(Path(td) / NAME, target, dirs_exist_ok=True)
    print(NAME, "OK", SHA256)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path)
    prepare(parser.parse_args().archive)
