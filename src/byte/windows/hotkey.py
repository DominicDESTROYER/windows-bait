"""Win32 registration only. No hooks, input monitoring or key interception."""

import os
from dataclasses import dataclass
from typing import Protocol

from byte.core.types import ByteError

MODIFIERS = {"alt": 1, "ctrl": 2, "shift": 4, "win": 8, "meta": 8}
KEYS = {"space": 0x20, "tab": 9, "home": 36, "end": 35, "insert": 45}
KEYS.update({f"f{n}": 0x6F + n for n in range(1, 25) if n != 12})  # F12 is reserved
KEYS.update({c.lower(): ord(c) for c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"})
WM_HOTKEY = 0x312
WM_WTSSESSION_CHANGE = 0x2B1
WTS_SESSION_LOCK = 7
MOD_NOREPEAT = 0x4000


@dataclass(frozen=True, slots=True)
class Combination:
    mods: int
    key: int

    @property
    def text(self) -> str:
        prefix = [
            mod for mod in ("Ctrl", "Alt", "Shift", "Win") if MODIFIERS[mod.lower()] & self.mods
        ]
        key = next(k for k, v in KEYS.items() if v == self.key)
        return "+".join([*prefix, key.capitalize()])


def parse(text: str) -> Combination:
    parts = [p.strip().lower() for p in text.split("+")]
    mods = 0
    for part in parts[:-1]:
        bit = MODIFIERS.get(part)
        if bit is None or mods & bit:
            raise ByteError("key", "Используйте Ctrl, Alt, Shift или Win без повторов.")
        mods |= bit
    key = KEYS.get(parts[-1])
    if not mods or key is None:
        raise ByteError("key", "Нужны модификатор и буква A–Z, цифра, Space или F1–F11.")
    return Combination(mods, key)


class Registration(Protocol):
    def register(self, key_id: int, mods: int, key: int) -> bool: ...
    def release(self, key_id: int) -> None: ...


class WindowsRegistration:
    def __init__(self, hwnd: int):
        self.hwnd = hwnd
        self.supported = os.name == "nt"
        if self.supported:
            import ctypes
            from ctypes import wintypes

            self.user = ctypes.WinDLL("user32")
            self.user.RegisterHotKey.argtypes = (
                wintypes.HWND,
                ctypes.c_int,
                wintypes.UINT,
                wintypes.UINT,
            )
            self.user.UnregisterHotKey.argtypes = (wintypes.HWND, ctypes.c_int)
            self.wts = ctypes.WinDLL("wtsapi32")
            self.wts.WTSRegisterSessionNotification.argtypes = (wintypes.HWND, wintypes.DWORD)
            self.wts.WTSUnRegisterSessionNotification.argtypes = (wintypes.HWND,)
            self.wts.WTSRegisterSessionNotification(hwnd, 0)

    def register(self, key_id: int, mods: int, key: int) -> bool:
        if not self.supported:
            raise ByteError("platform", "Глобальное сочетание доступно в Windows.")
        return bool(self.user.RegisterHotKey(self.hwnd, key_id, mods, key))

    def release(self, key_id: int) -> None:
        if self.supported:
            self.user.UnregisterHotKey(self.hwnd, key_id)

    def close(self) -> None:
        if self.supported:
            self.wts.WTSUnRegisterSessionNotification(self.hwnd)


class Hotkey:
    def __init__(self, backend: Registration):
        self.backend = backend
        self.active: Combination | None = None
        self.key_id = 0

    def change(self, text: str) -> str:
        wanted = parse(text)
        if wanted == self.active:
            return wanted.text
        new_id = 101 if self.key_id != 101 else 102
        if not self.backend.register(new_id, wanted.mods | MOD_NOREPEAT, wanted.key):
            fallback = (
                "Попробуйте Ctrl+Alt+Space."
                if wanted.text != "Ctrl+Alt+Space"
                else "Выберите другое."
            )
            raise ByteError(
                "occupied", f"Сочетание {wanted.text} занято или недоступно. {fallback}"
            )
        self.disable()
        self.key_id = new_id
        self.active = wanted
        return wanted.text

    def disable(self) -> None:
        if self.active:
            self.backend.release(self.key_id)
            self.active = None
            self.key_id = 0


class ScenarioKeys:
    """Register changes only. A queued WM_HOTKEY cannot activate a replacement binding."""

    def __init__(self, backend: Registration):
        self.backend = backend
        self.bindings: dict[int, tuple[str, Combination]] = {}
        self._counter = 199

    def sync(self, shortcuts: dict[str, str]) -> list[str]:
        desired = {}
        conflicts = []
        for key, text in shortcuts.items():
            try:
                desired[key] = parse(text)
            except ByteError:
                conflicts.append(text)
        for key_id, (key, combination) in list(self.bindings.items()):
            if desired.get(key) != combination:
                self.backend.release(key_id)
                del self.bindings[key_id]
            else:
                del desired[key]
        for key, combination in desired.items():
            if self._counter >= 0xBFFF:
                conflicts.append(combination.text)
                continue
            self._counter += 1
            if self.backend.register(
                self._counter, combination.mods | MOD_NOREPEAT, combination.key
            ):
                self.bindings[self._counter] = key, combination
            else:
                conflicts.append(combination.text)
        return conflicts

    def target(self, key_id: int) -> str:
        value = self.bindings.get(key_id)
        return value[0] if value else ""

    def close(self):
        self.sync({})
