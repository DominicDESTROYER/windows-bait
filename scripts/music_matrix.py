"""Reproduce the *simulated* per-device matrix. Zero network, audio and account access."""

import json
import sys
import tempfile
from pathlib import Path

from byte.core.types import ActionPlan, ByteError, Op
from byte.music.hub import MusicHub
from byte.storage.database import Store


def matrix():
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))
    try:
        from player import MemoryVault, Player, TestClock
    finally:
        sys.path.pop(0)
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
                assert hub.catalog(provider, "Пример", "artist")
                item = hub.catalog(provider)[0]
                for device in ("desktop", "phone"):
                    if device == "phone":
                        stale = ActionPlan(Op.VOLUME, service=hub.snapshot(provider, percent=30))
                        count = len(player.controlled)
                        player.switch()
                        try:
                            hub.perform(stale)
                        except ByteError as exc:
                            assert exc.code == "device_changed" and len(player.controlled) == count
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
                            assert len(player.controlled) == count + 1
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
                        assert status == expected
                        assert writes == int(status == "confirmed" and op != Op.STATE)
                        trial["commands"][op.value] = {"result": status, "writes": writes}
                    result["trials"].append(trial)
                hub.sign_out(provider)
                assert player.disconnected
        finally:
            hub.close()
            store.close()
    return result


if __name__ == "__main__":
    print(json.dumps(matrix(), indent=2))
