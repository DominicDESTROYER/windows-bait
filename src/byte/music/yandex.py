"""MarshalX yandex-music 3.3.1. Device Flow, read-only catalog and Ynison v1 remote."""

import logging
import re
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from byte.core.types import ByteError, Op
from byte.music.provider import PLAYBACK, Device, Item, Links, State, clean, issue

VERSION = "3.3.1"


def translate(exc: Exception) -> ByteError:
    if isinstance(exc, ByteError):
        return exc
    kind = type(exc).__name__
    return issue(
        {
            "UnauthorizedError": "auth",
            "YnisonUnauthorizedError": "auth",
            "DeviceAuthError": "denied_login",
            "YnisonDeviceDisplacedError": "device_changed",
            "YnisonNoActiveDeviceError": "device",
            "YnisonQueueBoundaryError": "queue",
            "YnisonUnsupportedError": "unsupported",
            "YnisonProtocolError": "unsupported",
            "NotFoundError": "content",
            "ImportError": "unsupported",
            "ModuleNotFoundError": "unsupported",
        }.get(kind, "offline")
    )


@contextmanager
def guarded():
    try:
        yield
    except Exception as exc:
        raise translate(exc) from None


def _client(token=None):
    from yandex_music import Client
    from yandex_music.utils.request import Request

    class SafeRequest(Request):
        def _request_wrapper(self, *args, **kwargs):
            kwargs["allow_redirects"] = False
            return super()._request_wrapper(*args, **kwargs)

        def _handle_error_response(self, status_code, content):
            if status_code in (403, 429):
                raise issue("limit" if status_code == 429 else "permission")
            if 300 <= status_code < 400:
                raise issue("offline")
            return super()._handle_error_response(status_code, content)

    # The SDK's optional debug tracing can include method arguments.
    logging.getLogger("yandex_music").setLevel(logging.CRITICAL + 1)
    return Client(token, request=SafeRequest(timeout=6))


def verification_url(raw: str):
    try:
        parts = urlsplit(raw)
        allowed = {
            "ya.ru": {"/device", "/activate"},
            "yandex.ru": {"/device", "/activate"},
            "oauth.yandex.ru": {"/device", "/activate"},
            "oauth.yandex.com": {"/device", "/activate"},
        }
        if (
            parts.scheme != "https"
            or parts.netloc not in allowed
            or parts.path.rstrip("/") not in allowed[parts.netloc]
            or parts.query
            or parts.fragment
            or re.search(r"[\s\\\x00-\x1f]", raw)
        ):
            raise ValueError()
        return raw
    except (ValueError, TypeError):
        raise issue("content") from None


@dataclass(frozen=True, slots=True)
class DeviceLogin:
    display: str = field(repr=False)
    url: str
    expires: float
    interval: int
    _code: str = field(repr=False)
    _client: object = field(repr=False)


def request_login(factory=_client, clock=time.monotonic) -> DeviceLogin:
    with guarded():
        api = factory()
        code = api.request_device_code(device_name="Byte Assistant")
        if (
            not code.device_code
            or not re.fullmatch(r"[a-zA-Z0-9-]{4,16}", code.user_code)
            or not 1 <= code.expires_in <= 86400
        ):
            raise issue("content")
        return DeviceLogin(
            code.user_code,
            verification_url(code.verification_url),
            clock() + code.expires_in,
            max(1, int(code.interval or 5)),
            code.device_code,
            api,
        )


def complete_login(login: DeviceLogin, vault, cancel, *, factory=_client, clock=time.monotonic):
    with guarded():
        while clock() < login.expires:
            if cancel.wait(min(login.interval, max(0, login.expires - clock()))):
                raise issue("cancel")
            if clock() >= login.expires:
                break
            result = login._client.poll_device_token(login._code)
            if result is None:
                continue
            if cancel.is_set():
                raise issue("cancel")
            if not result.access_token:
                raise issue("auth")
            adapter = Yandex(vault, factory=factory)
            adapter.authenticate(result.access_token)
            if cancel.is_set():
                adapter.disconnect()
                raise issue("cancel")
            vault.write("yandex", {"access_token": result.access_token})
            return adapter
        raise issue("denied_login")


class Yandex(Links):
    id = "yandex"

    def __init__(self, vault, *, factory=_client, remote_factory=None):
        self.vault = vault
        self.factory = factory
        self.remote_factory = remote_factory
        self.account = ""
        self.api = None
        self.remote = None
        self.session = None
        self._token = ""

    def authenticate(self, token):
        with guarded():
            if not token:
                raise issue("auth")
            api = self.factory(token).init()
            if not api.account_uid:
                raise issue("auth")
            self.account = "yandex:" + str(api.account_uid)
            self.api = api
            self._token = token

    def connect(self):
        if self.api is None:
            self.authenticate(self.vault.read(self.id).get("access_token"))

    def _stop_session(self):
        session, self.session = self.session, None
        self.remote = None
        if session:
            with guarded():
                session.__exit__(None, None, None)

    def disconnect(self):
        self.api = None
        self._token = ""
        self.account = ""
        self._stop_session()

    def _ensure_remote(self):
        with guarded():
            self.connect()
            if self.remote and self.remote.is_running:
                return
            self._stop_session()
            if self.remote_factory is None:
                from yandex_music.ynison import YnisonClient

                self.remote_factory = YnisonClient
            remote = self.remote_factory(
                self._token, device_title="Байт · пульт", max_reconnect_attempts=1, protocol="v1"
            )
            session = remote.session(timeout=7)
            session.__enter__()
            self.session, self.remote = session, remote

    def _frame(self):
        if (
            not self.remote
            or not self.remote.is_running
            or self.remote.connection_state.value not in {"active", "passive"}
        ):
            raise issue("offline")
        # Confirmation must use a frame received from Ynison. playback_state may contain
        # optimistic local changes from _mirror_request in the pinned SDK.
        frame = self.remote.latest_state
        if frame is None:
            raise issue("offline")
        return frame

    def devices(self):
        self._ensure_remote()
        with guarded():
            frame = self._frame()
            devices = []
            for d in frame.devices:
                k = d.info.device_id
                if (
                    k
                    and k != self.remote.device_id
                    and d.capabilities.can_be_player
                    and not d.is_offline
                ):
                    kind = clean(d.info.app_name or getattr(d.info.type, "name", ""))
                    devices.append(
                        Device(
                            k,
                            clean(d.info.title) or kind or "Плеер",
                            k == frame.active_device_id_optional,
                            d.capabilities.volume_granularity > 0,
                            False,
                            kind,
                        )
                    )
            return devices

    def capabilities(self, device):
        if not self.remote or not device.active or device.restricted:
            return frozenset()
        flags = {c.value for c in self.remote.capabilities}
        ops = set(PLAYBACK) if "playback" in flags else {Op.STATE}
        if device.volume and "volume" in flags:
            ops.add(Op.VOLUME)
        # START_SOURCE/PLAY_QUEUE alone do not prove remote playlist support for this client.
        return frozenset(ops)

    def _active(self, device):
        from yandex_music.ynison.utils import get_active_device

        frame = self._frame()
        current = get_active_device(frame)
        if not current or current.is_offline:
            raise issue("device")
        if current.info.device_id != device or device == self.remote.device_id:
            raise issue("device_changed")
        return frame, current

    def state(self, device, *, details=False):
        import betterproto
        from yandex_music.ynison.utils import get_current_playable

        with guarded():
            frame, active = self._active(device)
            status = frame.player_state.status
            song = get_current_playable(frame)
            key = clean(song.playable_id) if song else ""
            title = clean(song.title) if song else ""
            artist = ""
            volume = (
                active.volume_info.volume
                if betterproto.serialized_on_wire(active.volume_info)
                else active.volume
            )
            if details and key and re.fullmatch(r"\d+(?::\d+)?", key):
                tracks = self.api.tracks([key], timeout=4)
                if tracks and tracks[0]:
                    title = clean(tracks[0].title) or title
                    artist = ", ".join(clean(x.name) for x in (tracks[0].artists or []))
            return State(
                device, bool(status.paused), key, title, artist, status.progress_ms, volume
            )

    def _command(self, device, method, *args, **kwargs):
        with guarded():
            if not self.remote:
                raise issue("offline")
            # This reentrant SDK lock guards both incoming frames and command creation.
            # Fail closed on an incompatible SDK rather than addressing an unpinned player.
            lock = getattr(self.remote, "_session_lock", None)
            if lock is None:
                raise issue("unsupported")
            with lock:
                _, active = self._active(device)
                if method == "set_volume" and active.capabilities.volume_granularity <= 0:
                    raise issue("unsupported")
                getattr(self.remote, method)(*args, **kwargs)

    def pause(self, device):
        self._command(device, "pause")

    def resume(self, device):
        self._command(device, "resume")

    def next(self, device):
        self._command(device, "next_track")

    def previous(self, device):
        self._command(device, "previous_track")

    def set_volume(self, device, volume):
        if not 0 <= volume <= 1:
            raise issue("content")
        self._command(device, "set_volume", volume, target_device_id=device)

    def play_context(self, device, item_id):
        raise issue("link")

    def _item(self, kind, obj):
        if kind == "playlist":
            owner = getattr(obj, "owner", None)
            login = getattr(owner, "login", None) or getattr(owner, "uid", None) or obj.uid
            uid = getattr(obj, "playlist_uuid", None)
            identifier = f"uuid:{uid}" if uid else f"{login}:{obj.kind}"
            if not uid and (not login or obj.kind is None):
                return None
            return Item(
                self.id,
                self.account,
                "yandex:playlist:" + identifier,
                clean(obj.title),
                clean(getattr(owner, "name", None) or login),
                obj.track_count,
            )
        title = obj.name if kind == "artist" else obj.title
        artists = ", ".join(clean(a.name) for a in (getattr(obj, "artists", []) or []))
        return Item(self.id, self.account, f"yandex:{kind}:{obj.id}", clean(title), artists)

    def search(self, query, kind):
        with guarded():
            response = self.api.search(query, type_=kind)
            section = getattr(response, kind + "s", None)
            return [
                item
                for obj in (getattr(section, "results", None) or [])
                if (item := self._item(kind, obj))
            ]

    def playlists(self):
        with guarded():
            return [
                item
                for obj in self.api.users_playlists_list()
                if (item := self._item("playlist", obj))
            ]
