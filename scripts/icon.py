"""Regenerate the Windows icon from the same pixel mark as the tray."""

import struct
from pathlib import Path

from PySide6.QtCore import QBuffer, QIODevice
from PySide6.QtWidgets import QApplication

from byte.ui.theme import cat


def generate() -> bytes:
    sizes = [16, 20, 24, 32, 40, 48, 64, 128, 256]
    header = bytearray(struct.pack("<HHH", 0, 1, len(sizes)))
    content = bytearray()
    for size in sizes:
        image = QBuffer()
        image.open(QIODevice.OpenModeFlag.WriteOnly)
        assert cat(size).save(image, "PNG")
        data = bytes(image.data())
        header.extend(
            struct.pack(
                "<BBBBHHII",
                size % 256,
                size % 256,
                0,
                0,
                1,
                32,
                len(data),
                6 + 16 * len(sizes) + len(content),
            )
        )
        content.extend(data)
    return bytes(header + content)


if __name__ == "__main__":
    app = QApplication([])
    (Path(__file__).resolve().parents[1] / "packaging" / "ByteAssistant.ico").write_bytes(
        generate()
    )
