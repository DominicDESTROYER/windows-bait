"""Isolated player for automated tests and the local self-check only."""

import tempfile
from dataclasses import replace
from pathlib import Path

from byte.core.types import ActionPlan, ByteError, Op
from byte.music.hub import MusicHub
from byte.music.provider import PLAYBACK, Device, Item, Links, State, issue
from byte.storage.database import Store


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


def _expect(condition):
    if not condition:
        raise RuntimeError("Unexpected simulated player state")


def matrix():
    result = {
        "environment": "simulation",
        "live_account": False,
        "network_requests": 0,
        "trials": [],
    }

    def never_browse(url):
        raise AssertionError("Unexpected browser action")

    with tempfile.TemporaryDirectory() as work:
        store = Store(Path(work) / "demo.sqlite3")
        clock = TestClock()
        hub = MusicHub(store, never_browse, MemoryVault(), clock=clock.now, sleep=clock.advance)
        try:
            for provider in ("yandex", "spotify"):
                player = Player(provider)
                hub.attach(player)
                _expect(hub.catalog(provider, "Пример", "artist"))
                item = hub.catalog(provider)[0]
                for device in ("desktop", "phone"):
                    if device == "phone":
                        stale = ActionPlan(Op.VOLUME, service=hub.snapshot(provider, percent=30))
                        count = len(player.controlled)
                        player.switch()
                        try:
                            hub.perform(stale)
                        except ByteError as exc:
                            _expect(
                                exc.code == "device_changed" and len(player.controlled) == count
                            )
                        else:
                            raise AssertionError("Device change was not detected")
                    hub.select(provider, device)
                    trial = {
                        "provider": provider,
                        "client_type": device,
                        "catalog": "ok",
                        "playlists": "ok",
                        "commands": {},
                    }
                    for op in (
                        Op.STATE,
                        Op.PAUSE,
                        Op.RESUME,
                        Op.NEXT,
                        Op.PREVIOUS,
                        Op.VOLUME,
                        Op.PLAY,
                    ):
                        args = (
                            {"item": item}
                            if op == Op.PLAY
                            else {"percent": 30}
                            if op == Op.VOLUME
                            else {}
                        )
                        plan = ActionPlan(op, service=hub.snapshot(provider, **args))
                        count = len(player.controlled)
                        if op == Op.PLAY and provider == "spotify":
                            if player.data.context == item.id:
                                item = hub.catalog(provider)[1]
                                plan = ActionPlan(op, service=hub.snapshot(provider, item=item))
                            hub.test_playlist(plan)
                            _expect(len(player.controlled) == count + 1)
                            trial["context_probe"] = "confirmed"
                            count += 1
                        try:
                            hub.perform(plan)
                            status = "confirmed"
                        except ByteError as exc:
                            status = exc.code
                        expected = (
                            "link"
                            if op == Op.PLAY and provider == "yandex"
                            else (
                                "unsupported"
                                if op == Op.VOLUME and device == "phone"
                                else "confirmed"
                            )
                        )
                        writes = len(player.controlled) - count
                        _expect(status == expected)
                        _expect(writes == int(status == "confirmed" and op != Op.STATE))
                        trial["commands"][op.value] = {"result": status, "writes": writes}
                    result["trials"].append(trial)
                hub.sign_out(provider)
                _expect(player.disconnected)
        finally:
            hub.close()
            store.close()
    return result
