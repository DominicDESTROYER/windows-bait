"""Deterministic, entirely offline player. Never selected by application code."""

from dataclasses import replace

from byte.core.types import Op
from byte.music.provider import PLAYBACK, Device, Item, Links, State, issue


class TestClock:
    __test__ = False

    def __init__(self):
        self.value = 0.0

    def now(self):
        return self.value

    def advance(self, seconds):
        self.value += seconds


class MemoryVault:
    def __init__(self):
        self.data = {}

    def write(self, key, value):
        self.data[key] = value

    def read(self, key):
        return self.data.get(key, {})

    def delete(self, key):
        self.data.pop(key, None)


class Player(Links):
    def __init__(self, name="yandex"):
        self.id = name
        self.account = name + ":100"
        self.data = State("desktop", False, "1", "Трек", "Автор", 60000, 0.5)
        self.controlled = []
        self.list = [
            Device("desktop", "ПК", True, True, False, "Desktop"),
            Device("phone", "Телефон", False, False, False, "Phone"),
        ]
        self.frozen = False
        self.error = ""
        self.disconnected = False
        self.verified_device = ""
        self.product = "premium"

    def switch(self):
        self.list = [replace(d, active=not d.active) for d in self.list]
        self.data = replace(self.data, device=next(d.id for d in self.list if d.active))

    def connect(self):
        if self.error:
            raise issue(self.error)

    def disconnect(self):
        self.disconnected = True

    def devices(self):
        return self.list

    def capabilities(self, device):
        return (
            PLAYBACK
            | ({Op.VOLUME} if device.volume else set())
            | ({Op.PLAY} if self.verified_device == device.id else set())
        )

    def search(self, query, kind):
        if kind == "artist":
            return [Item(self.id, self.account, self.id + ":artist:1000", "Исполнитель")]
        return self.playlists()

    def playlists(self):
        return [
            Item(
                self.id,
                self.account,
                self.id + ":playlist:" + ("example:" if self.id == "yandex" else "") + str(i),
                "Для работы",
                "Автор " + str(i),
                i,
            )
            for i in [3, 5]
        ]

    def state(self, device, *, details=False):
        if self.data.device != device:
            raise issue("device_changed")
        return self.data

    def _effect(self, device, what, **kw):
        assert device == self.data.device
        self.controlled.append((what, device, kw))
        if not self.frozen:
            self.data = replace(self.data, **kw)

    def pause(self, device):
        self._effect(device, "pause", paused=True)

    def resume(self, device):
        self._effect(device, "resume", paused=False)

    def next(self, device):
        self._effect(device, "next", track_id=str(int(self.data.track_id) + 1))

    def previous(self, device):
        self._effect(device, "previous", track_id=str(int(self.data.track_id) - 1))

    def set_volume(self, device, volume):
        self._effect(device, "volume", volume=volume)

    def play_context(self, device, item_id):
        self._effect(device, "context", context=item_id, paused=False)

    def test_context(self, device, item_id):
        self.play_context(device, item_id)
