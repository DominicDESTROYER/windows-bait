import threading
from contextlib import contextmanager
from dataclasses import replace
from types import SimpleNamespace as Obj
from urllib.parse import parse_qs, urlsplit

import pytest

from byte.core.services import Services
from byte.core.spec import parse_scenario
from byte.core.types import ActionPlan, ByteError, Op
from byte.core.workflow import Runner
from byte.music.hub import MusicHub
from byte.music.provider import link_for
from byte.music.simulator import MemoryVault, Player, TestClock
from byte.music.spotify import (
    ACCOUNTS,
    API,
    CALLBACK_PORT,
    PRIVATE,
    REDIRECT,
    SCOPES,
    Login,
    challenge,
    login_spotify,
    request,
)
from byte.music.yandex import Yandex, complete_login, request_login, verification_url
from byte.storage.library import Entry
from byte.windows.secrets import Vault


@pytest.fixture
def rig(store, launcher):
    clock = TestClock()
    vault = MemoryVault()
    hub = MusicHub(store, launcher.browse, vault, clock=clock.now, sleep=clock.advance)
    player = Player()
    hub.attach(player)
    hub.select("yandex", "desktop")
    return hub, player, clock


def control(hub, op, name="yandex", **kwargs):
    return ActionPlan(op, service=hub.snapshot(name, **kwargs))


def test_t08_optional_disconnect_cancel_then_retry_only_one(rig, launcher, store, app_factory):
    hub, player, _ = rig
    app = app_factory()
    entry = Entry(
        parse_scenario(
            {
                "version": 1,
                "id": "music",
                "name": "Работа",
                "steps": [
                    {"id": "a", "op": "app.launch", "app": "app.a"},
                    {"id": "p", "op": "music.pause", "provider": "yandex", "on_error": "continue"},
                    {"id": "t", "op": "timer.start", "minutes": 3},
                ],
            }
        ),
        {"app.a": app.id},
    )
    runner = Runner(store, launcher, Services(store, launcher.browse, music=hub))
    plan = runner.prepare(entry)
    assert not player.controlled and not launcher.calls

    def progress(token, results):
        if len(results) == 1:
            player.error = "offline"
        elif len(results) == 2:
            runner.stop()

    report = runner.run(plan, progress=progress)
    assert [r.code for r in report.outcomes] == ["ok", "offline", "cancel"]
    assert report.state == "cancelled" and not runner.services.alarms.pending()
    assert len(launcher.calls) == 1 and not player.controlled
    player.error = ""
    retry = runner.retry(report, 1)
    assert len(retry.steps) == 1
    assert runner.run(retry).state == "done" and len(launcher.calls) == 1
    assert [c[0] for c in player.controlled] == ["pause"]


def test_t09_contract_only_catalog_one_write_and_idempotence(rig, store, launcher):
    hub, player, _ = rig
    assert "artist/1000" in hub.catalog("yandex", "автор", "artist")[0].url
    playlists = hub.catalog("yandex")
    assert len(playlists) == 2 and playlists[0].name == playlists[1].name
    assert playlists[0].subtitle != playlists[1].subtitle and not hub.saved("yandex")
    key = hub.remember(playlists[0], "Код")
    assert hub.saved("yandex")[0][0] == key
    state = hub.perform(control(hub, Op.STATE))
    assert "Автор" in state.message and "1:00" in state.message
    for op in [Op.PAUSE, Op.PAUSE, Op.RESUME, Op.RESUME, Op.NEXT, Op.PREVIOUS]:
        hub.perform(control(hub, op))
    assert [row[0] for row in player.controlled] == ["pause", "resume", "next", "previous"]
    assert not launcher.calls
    hub.vault.write("yandex", {"access_token": "fake-sensitive-for-test"})
    hub.sign_out("yandex")
    assert player.disconnected and not hub.saved("yandex") and not hub.vault.read("yandex")
    assert not hub.account("yandex") and not hub.selection("yandex")[0]
    assert "fake-sensitive" not in "\n".join(store.db.iterdump())


def test_t10_switch_device_volume_and_capabilities(rig):
    hub, player, _ = rig
    action = control(hub, Op.VOLUME, percent=30)
    player.switch()
    with pytest.raises(ByteError) as err:
        hub.perform(action)
    assert err.value.code == "device_changed" and not player.controlled
    assert not hub.selection("yandex")[0]
    with pytest.raises(ByteError):
        hub.select("yandex", "desktop")
    assert Op.VOLUME not in hub.select("yandex", "phone")
    with pytest.raises(ByteError):
        hub.perform(control(hub, Op.VOLUME, percent=30))
    player.switch()
    hub.select("yandex", "desktop")
    for value in (True, -1, 101, 0.3):
        with pytest.raises(ByteError):
            hub.perform(control(hub, Op.VOLUME, percent=value))
    hub.perform(control(hub, Op.VOLUME, percent=30))
    assert player.controlled == [("volume", "desktop", {"volume": 0.30})]


def test_t11_unsupported_context_explicit_link_only(rig, launcher):
    hub, player, _ = rig
    item = hub.catalog("yandex")[0]
    with pytest.raises(ByteError) as err:
        hub.perform(control(hub, Op.PLAY, item=item))
    assert err.value.code == "link" and not launcher.calls
    result = hub.perform(control(hub, Op.PLAY, item=item, open_link=True))
    assert "не подтверждён" in result.warning
    assert launcher.calls == [("browse", item.url)] and not player.controlled
    with pytest.raises(ByteError):
        hub.open(replace(item, account="other"))
    with pytest.raises(ByteError):
        hub.snapshot("yandex", item=replace(item, provider="spotify"))
    hub.sign_out("yandex")
    with pytest.raises(ByteError):
        hub.open(item)


def test_t11_playlist_link_opt_in_without_a_pinned_device(rig, launcher):
    hub, player, _ = rig
    item = hub.catalog("yandex")[0]
    player.switch()
    hub.devices("yandex")
    assert not hub.selection("yandex")[0]
    with pytest.raises(ByteError) as err:
        control(hub, Op.PLAY, item=item)
    assert err.value.code == "device"
    link = control(hub, Op.PLAY, item=item, open_link=True)
    player.error = "offline"
    hub.probe(link)
    assert not launcher.calls
    assert "не подтверждён" in hub.perform(link).warning
    assert launcher.calls == [("browse", item.url)] and not player.controlled
    player.error = ""
    hub.select("yandex", "phone")
    with pytest.raises(ByteError) as err:
        hub.perform(link)
    assert err.value.code == "device_changed"
    assert len(launcher.calls) == 1 and not player.controlled


def test_t11_confirmation_deadline_no_repeat_and_spotify_probe(rig):
    hub, _, clock = rig
    spotify = Player("spotify")
    hub.attach(spotify)
    hub.select("spotify", "desktop")
    items = hub.catalog("spotify")
    test = control(hub, Op.PLAY, "spotify", item=items[0])
    with pytest.raises(ByteError, match="плейлиста"):
        hub.perform(test)
    assert not spotify.controlled
    spotify.frozen = True
    with pytest.raises(ByteError) as exc:
        hub.test_playlist(test)
    assert (
        exc.value.code == "play_unconfirmed" and len(spotify.controlled) == 1 and clock.now() == 5
    )
    assert not spotify.verified_device
    spotify.frozen = False
    assert "запущен" in hub.test_playlist(test).message
    assert spotify.verified_device == "desktop"
    assert hub.perform(control(hub, Op.PLAY, "spotify", item=items[1])).message
    assert spotify.data.context == items[1].id
    spotify.frozen = True
    with pytest.raises(ByteError, match="не подтверждено"):
        hub.perform(control(hub, Op.NEXT, "spotify"))
    assert [c[0] for c in spotify.controlled].count("next") == 1


@pytest.mark.parametrize("code", ["offline", "auth", "limit", "permission", "queue", "device"])
def test_remote_errors_no_retry_or_cross_service(rig, code):
    hub, player, _ = rig
    other = Player("spotify")
    hub.attach(other)
    player.error = code
    with pytest.raises(ByteError) as ex:
        hub.perform(control(hub, Op.NEXT))
    assert ex.value.code == code and not player.controlled and not other.controlled


@pytest.mark.parametrize(
    "url",
    [
        "http://ya.ru/device",
        "https://ya.ru.evil.org/device",
        "https://ya.ru@bad.example/device",
        "https://ya.ru/device?next=evil",
        "https://oauth.yandex.ru/other",
    ],
)
def test_device_flow_only_official_https(url):
    with pytest.raises(ByteError):
        verification_url(url)


def test_device_flow_success_cancel_and_no_secret_repr():
    vault = MemoryVault()
    clock = TestClock()

    class API:
        account_uid = 123
        polls = 0

        def __init__(self, token=None):
            self.token = token

        def init(self):
            return self

        def request_device_code(self, device_name):
            return Obj(
                user_code="1234AB",
                device_code="hidden",
                verification_url="https://ya.ru/device",
                expires_in=10,
                interval=2,
            )

        def poll_device_token(self, code):
            assert code == "hidden"
            self.polls += 1
            return Obj(access_token="only-in-vault") if self.polls == 2 else None

    class Cancel:
        def wait(self, n):
            clock.advance(n)
            return False

        def is_set(self):
            return False

    login = request_login(API, clock.now)
    assert "hidden" not in repr(login) and "1234AB" not in repr(login)
    cancelled = threading.Event()
    cancelled.set()
    with pytest.raises(ByteError) as ex:
        complete_login(login, vault, cancelled, factory=API, clock=clock.now)
    assert ex.value.code == "cancel" and not vault.data
    client = complete_login(login, vault, Cancel(), factory=API, clock=clock.now)
    assert clock.now() == 4 and client.account == "yandex:123"
    assert vault.data["yandex"] == {"access_token": "only-in-vault"}


def test_yandex_real_sdk_types_with_synthetic_frames(store, launcher):
    """Use actual 3.3.1 wire classes. No auth, HTTP or websocket traffic."""
    from yandex_music.ynison import YnisonClient
    from yandex_music.ynison.models import ynison_state as y
    from yandex_music.ynison.playback import Capability, ConnectionState

    api = Obj(
        account_uid=1, tracks=lambda *a, **kw: [Obj(title="Название", artists=[Obj(name="Автор")])]
    )
    api.init = lambda: api
    api.users_playlists_list = lambda: [
        Obj(owner=Obj(login="owner", name="Владелец"), kind=11, title="День", track_count=7)
    ]
    api.search = lambda text, type_: Obj(artists=Obj(results=[Obj(id=1, name="Артист")]))
    frame = y.PutYnisonStateResponse(
        active_device_id_optional="pc",
        devices=[
            y.Device(
                info=y.DeviceInfo(device_id="pc", title="ПК", app_name="desktop"),
                volume=0.5,
                capabilities=y.DeviceCapabilities(can_be_player=True, volume_granularity=100),
            )
        ],
        player_state=y.PlayerState(
            status=y.PlayingStatus(paused=False, progress_ms=2000),
            player_queue=y.PlayerQueue(
                playable_list=[y.Playable(playable_id="211", title="Трек")],
                current_playable_index=0,
            ),
        ),
    )
    calls = []

    class Remote:
        latest_state = frame
        is_running = True
        connection_state = ConnectionState.PASSIVE
        capabilities = frozenset(Capability)
        device_id = "byte"
        _session_lock = threading.RLock()

        def __init__(self, *args, **kwargs):
            assert kwargs["protocol"] == "v1"

        @contextmanager
        def session(self, timeout):
            yield self
            calls.append("closed")

        def pause(self):
            calls.append("pause")
            frame.player_state.status.paused = True

        def set_volume(self, volume, target_device_id):
            assert target_device_id == "pc"
            calls.append(volume)
            frame.devices[0].volume = volume

        def next_track(self):
            calls.append("next")
            frame.player_state.player_queue.playable_list[0].playable_id = "212"

    assert all(
        hasattr(YnisonClient, method)
        for method in ("pause", "resume", "next_track", "previous_track", "set_volume", "session")
    )
    adapter = Yandex(MemoryVault(), factory=lambda t: api, remote_factory=Remote)
    adapter.authenticate("synthetic")
    hub = MusicHub(store, launcher.browse, MemoryVault())
    hub.attach(adapter)
    assert Op.VOLUME in hub.select("yandex", "pc")
    assert hub.catalog("yandex")[0].url == "https://music.yandex.ru/users/owner/playlists/11"
    assert hub.catalog("yandex", "Автор", "artist")[0].name == "Артист"
    assert "Автор" in hub.perform(control(hub, Op.STATE)).message
    hub.perform(control(hub, Op.PAUSE))
    hub.perform(control(hub, Op.NEXT))
    hub.perform(control(hub, Op.VOLUME, percent=30))
    frame.active_device_id_optional = "mobile"
    with pytest.raises(ByteError):
        adapter.resume("pc")
    hub.sign_out("yandex")
    assert calls == ["pause", "next", 0.30, "closed"]


@pytest.mark.parametrize(
    ("provider", "key"),
    [
        ("spotify", "yandex:track:1"),
        ("spotify", "spotify:playlist:../bad"),
        ("yandex", "yandex:playlist://outside:2"),
        ("yandex", "javascript:test"),
    ],
)
def test_bad_music_links(provider, key):
    with pytest.raises(ByteError):
        link_for(provider, key)


def test_spotify_pkce_scope_and_state():
    flow = Login("a" * 32)
    assert len(flow.verifier) >= 43 and len(flow.verifier) <= 128
    query = parse_qs(urlsplit(flow.url).query)
    assert query["code_challenge"] == [challenge(flow.verifier)]
    assert query["code_challenge_method"] == ["S256"] and query["redirect_uri"] == [REDIRECT]
    assert (
        query["scope"] == [" ".join(SCOPES)]
        and "secret" not in flow.url
        and flow.verifier not in flow.url
    )
    assert PRIVATE in parse_qs(urlsplit(Login("b" * 32, True).url).query)["scope"][0]
    host = f"127.0.0.1:{CALLBACK_PORT}"
    correct = f"/callback?code=ok&state={flow.state}"
    assert flow.callback(correct, host) == "ok"
    for path, source in [
        (correct, "wrong"),
        (correct + "&state=wrong", host),
        ("/callback?state=x&code=ok", host),
        (correct.replace("callback", "other"), host),
        (correct + "&code=malicious", host),
    ]:
        with pytest.raises(ByteError):
            flow.callback(path, source)
    with pytest.raises(ByteError) as err:
        flow.callback(f"/callback?error=access_denied&state={flow.state}", host)
    assert err.value.code == "denied_login"


def test_spotify_login_refresh_and_exact_device_request():
    sent = []
    vault = MemoryVault()

    def send(method, url, **kwargs):
        sent.append((method, url, kwargs))
        if url == ACCOUNTS + "/api/token":
            assert "client_secret" not in kwargs["data"]
            if kwargs["data"]["grant_type"] == "authorization_code":
                assert kwargs["data"]["code_verifier"] and kwargs["data"]["code"] == "ok"
            else:
                assert kwargs["data"]["refresh_token"] == "refresh"
            return {
                "scope": " ".join(SCOPES),
                "access_token": "access",
                "refresh_token": "refresh",
                "expires_in": 3600,
            }
        assert kwargs["headers"]["Authorization"] == "Bearer access"
        if url == API + "/me":
            return {"id": "101", "product": "premium"}
        if url.endswith("/devices"):
            return {
                "devices": [
                    {"id": "PC", "name": "Desktop", "is_active": True, "volume_percent": 70}
                ]
            }
        if url.endswith("/player"):
            return {
                "device": {"id": "PC", "volume_percent": 70},
                "is_playing": True,
                "progress_ms": 5000,
                "context": {"uri": "spotify:playlist:abc"},
                "item": {"id": "s", "name": "Мелодия", "artists": [{"name": "А"}]},
            }
        return {}

    client = login_spotify(
        vault, "a" * 32, False, None, threading.Event(), send=send, receive=lambda *a: "ok"
    )
    assert (
        vault.data["spotify"]["refresh_token"] == "refresh"
        and "access_token" not in vault.data["spotify"]
    )
    assert client.account == "spotify:101"
    client.expires = 0
    assert client.devices()[0].volume
    assert client.state("PC").context == "spotify:playlist:abc"
    with pytest.raises(ByteError):
        client.state("PHONE")
    assert [a[2]["data"]["grant_type"] for a in sent if a[1].endswith("token")] == [
        "authorization_code",
        "refresh_token",
    ]
    client.set_volume("PC", 0.3)
    assert sent[-1][2]["params"] == {"volume_percent": 30, "device_id": "PC"}
    client.next("PC")
    assert sent[-1][:2] == ("POST", API + "/me/player/next")
    client.product = "free"
    with pytest.raises(ByteError, match="Premium"):
        client.resume("PC")
    client.disconnect()
    assert not client.access and not client.refresh and not client.account


@pytest.mark.parametrize(
    ("status", "reason", "code"),
    [
        (401, "", "auth"),
        (403, "premium required", "premium"),
        (403, "forbidden", "permission"),
        (404, "", "device"),
        (429, "", "limit"),
        (503, "", "offline"),
        (302, "", "permission"),
    ],
)
def test_spotify_http_mapping_no_follow(monkeypatch, status, reason, code):
    calls = []

    def fake(*a, **kw):
        assert not kw["allow_redirects"] and kw["timeout"]
        calls.append(a)
        return Obj(status_code=status, text=reason)

    monkeypatch.setattr("requests.request", fake)
    with pytest.raises(ByteError) as ex:
        request("POST", API + "/me/player/next")
    assert ex.value.code == code and len(calls) == 1


def test_windows_vault_no_plaintext_fallback():
    class Backend:
        CRED_TYPE_GENERIC = 1
        CRED_PERSIST_LOCAL_MACHINE = 2

        def CredWrite(self, values, flags):
            self.data = values

        def CredRead(self, *args):
            return {"CredentialBlob": self.data["CredentialBlob"].encode("utf-16-le")}

        def CredDelete(self, *args):
            self.data = None

    backend = Backend()
    vault = Vault(backend)
    item = {"access_token": "dummy", "доп": "пример"}
    vault.write("yandex", item)
    assert vault.read("yandex") == item and isinstance(backend.data["CredentialBlob"], str)
    assert backend.data["TargetName"] == "ByteAssistant/yandex"
    vault.delete("yandex")
    assert not backend.data
    with pytest.raises(ByteError):
        vault.write("yandex", {"access_token": "a" * 3000})
