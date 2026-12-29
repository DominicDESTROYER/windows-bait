import pytest

from byte.core.types import ByteError
from byte.windows.hotkey import MOD_NOREPEAT, Hotkey, parse


class Keys:
    def __init__(self):
        self.events = []
        self.free = True

    def register(self, key_id, mods, key):
        self.events.append(("register", key_id, mods, key))
        return self.free

    def release(self, key_id):
        self.events.append(("release", key_id))


def test_conflict_never_steals_or_forgets_working_key():
    backend = Keys()
    keys = Hotkey(backend)
    backend.free = False
    with pytest.raises(ByteError, match=r"Ctrl\+Alt\+Space"):
        keys.change("Alt+Space")
    assert keys.active is None
    backend.free = True
    assert keys.change("alt + Ctrl + space") == "Ctrl+Alt+Space"
    previous = keys.active
    assert backend.events[-1] == ("register", 101, 3 | MOD_NOREPEAT, 32)
    backend.free = False
    with pytest.raises(ByteError):
        keys.change("Alt+Z")
    assert keys.active == previous
    assert not any(e[0] == "release" for e in backend.events)
    backend.free = True
    assert keys.change("Ctrl+Shift+F8") == "Ctrl+Shift+F8"
    assert backend.events[-1] == ("release", 101)
    keys.disable()
    keys.disable()
    assert backend.events[-1] == ("release", 102)


@pytest.mark.parametrize("value", ["", "Space", "Alt+Alt+Q", "Ctrl+F12", "Win+Ctrl+", "Alt+Б"])
def test_invalid_shortcut(value):
    with pytest.raises(ByteError):
        parse(value)
