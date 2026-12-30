"""Only the standard PortAudio build for x64 Windows."""

from pathlib import Path

from PyInstaller.utils.hooks import get_module_file_attribute

module_dir = Path(get_module_file_attribute("sounddevice")).parent
dest = "_sounddevice_data/portaudio-binaries"
binaries = [(str(module_dir / dest / "libportaudio64bit.dll"), dest)]
hiddenimports = ["_sounddevice", "_cffi_backend", "_sounddevice_data"]
