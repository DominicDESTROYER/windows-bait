"""Spotify Authorization Code with PKCE and Web API remote control only."""

import base64
import contextlib
import hashlib
import hmac
import os
import re
import secrets
import socket
import time
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlencode, urlsplit

from byte.core.types import ByteError, Op
from byte.music.provider import PLAYBACK, Device, Item, Links, State, clean, issue, link_for

CALLBACK_PORT = 43821
REDIRECT = f"http://127.0.0.1:{CALLBACK_PORT}/callback"
ACCOUNTS = "https://accounts.spotify.com"
API = "https://api.spotify.com/v1"
SCOPES = ("user-read-playback-state", "user-modify-playback-state")
PRIVATE = "playlist-read-private"


def challenge(verifier: str):
    return (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest())
        .rstrip(b"=")
        .decode()
    )


@dataclass(frozen=True, slots=True)
class Login:
    client_id: str
    private: bool = False
    verifier: str = field(default_factory=lambda: secrets.token_urlsafe(64), repr=False)
    state: str = field(default_factory=lambda: secrets.token_urlsafe(32), repr=False)

    def __post_init__(self):
        if not re.fullmatch(r"[a-zA-Z0-9]{32}", self.client_id):
            raise ByteError(
                "client_id", "Укажите публичный Client ID приложения Spotify из 32 символов."
            )

    @property
    def url(self):
        scope = (*SCOPES, PRIVATE) if self.private else SCOPES
        return (
            ACCOUNTS
            + "/authorize?"
            + urlencode(
                {
                    "response_type": "code",
                    "client_id": self.client_id,
                    "scope": " ".join(scope),
                    "code_challenge_method": "S256",
                    "code_challenge": challenge(self.verifier),
                    "state": self.state,
                    "redirect_uri": REDIRECT,
                }
            )
        )

    def callback(self, path: str, host: str) -> str:
        if (
            host != f"127.0.0.1:{CALLBACK_PORT}"
            or len(path) > 8192
            or not path.startswith("/callback?")
        ):
            raise issue("content")
        parsed = urlsplit(path)
        fields = parse_qs(parsed.query, keep_blank_values=True, max_num_fields=10)
        state = fields.get("state", [])
        if (
            parsed.path != "/callback"
            or parsed.netloc
            or parsed.fragment
            or len(state) != 1
            or not state[0].isascii()
            or not hmac.compare_digest(self.state, state[0])
        ):
            raise issue("content")
        if "error" in fields:
            raise issue("denied_login")
        code = fields.get("code", [])
        if len(code) != 1 or not code[0] or len(code[0]) > 4096:
            raise issue("content")
        return code[0]


def wait_for_code(login: Login, browse, cancel, timeout=180):
    # No path or query logging. Only the exact registered loopback host and state are accepted.
    result = []

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def setup(self):
            self.request.settimeout(0.75)
            super().setup()

        def log_message(self, *args):
            pass

        def do_GET(self):
            try:
                code = login.callback(self.path, self.headers.get("Host", ""))
                result.append(code)
                status = 200
                message = "Код получен. Вернитесь в Байт и проверьте завершение входа."
            except (ByteError, ValueError) as exc:
                status = 400
                message = "Вход не подтверждён. Вернитесь в Байт."
                if isinstance(exc, ByteError) and exc.code == "denied_login":
                    result.append(exc)
            page = message.encode()
            self.send_response(status)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(page)))
            self.end_headers()
            self.wfile.write(page)
            # Give the browser a chance to close first so that an immediate
            # retry after a denial does not run into a busy loopback port.
            if not self.close_connection:
                self.wfile.flush()
                with contextlib.suppress(TimeoutError, ConnectionError):
                    self.connection.recv(1)
                self.close_connection = True

    class Loopback(HTTPServer):
        # POSIX SO_REUSEADDR only allows rebinding a previous TIME_WAIT endpoint.
        # Windows has different semantics. Explicitly prohibit a competing listener.
        allow_reuse_address = os.name != "nt"

        def server_bind(self):
            from socketserver import TCPServer

            if os.name == "nt":
                self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            TCPServer.server_bind(self)

        def handle_error(self, request, client_address):
            pass

    try:
        server = Loopback(("127.0.0.1", CALLBACK_PORT), Handler)
    except OSError:
        raise ByteError(
            "port", f"Локальный порт {CALLBACK_PORT} занят. Повторите вход позже."
        ) from None
    with server:
        server.timeout = 0.25
        deadline = time.monotonic() + timeout
        if cancel.is_set():
            raise issue("cancel")
        browse(login.url)
        while not result and time.monotonic() < deadline and not cancel.is_set():
            server.handle_request()
        if cancel.is_set():
            raise issue("cancel")
        if not result or isinstance(result[0], Exception):
            raise issue("denied_login")
        return result[0]


def request(method, url, **kwargs):
    import requests

    if not (url == ACCOUNTS + "/api/token" or url.startswith(API + "/")):
        raise issue("content")
    try:
        response = requests.request(method, url, timeout=(2, 3), allow_redirects=False, **kwargs)
    except requests.RequestException:
        raise issue("offline") from None
    status = response.status_code
    if status == 204:
        return {}
    if status in {401, 429, 404}:
        raise issue({401: "auth", 429: "limit", 404: "device"}[status])
    if status == 403:
        raise issue("premium" if "premium" in response.text.lower() else "permission")
    if status == 400 and url == ACCOUNTS + "/api/token":
        raise issue("auth")
    if not 200 <= status < 300:
        raise issue("offline" if status >= 500 else "permission")
    if not response.content:
        return {}
    try:
        obj = response.json()
    except ValueError:
        raise issue("content") from None
    if not isinstance(obj, dict):
        raise issue("content")
    return obj


def login_spotify(
    vault, client_id, private, browse, cancel, *, send=request, receive=wait_for_code
):
    flow = Login(client_id.strip(), private)
    code = receive(flow, browse, cancel)
    if cancel.is_set():
        raise issue("cancel")
    token = send(
        "POST",
        ACCOUNTS + "/api/token",
        data={
            "client_id": flow.client_id,
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": REDIRECT,
            "code_verifier": flow.verifier,
        },
    )
    adapter = Spotify(vault, send=send)
    adapter.client_id = flow.client_id
    adapter._credentials(token)
    adapter._identity()
    if cancel.is_set():
        adapter.disconnect()
        raise issue("cancel")
    adapter._save()
    return adapter


class Spotify(Links):
    id = "spotify"

    def __init__(self, vault, *, send=request, clock=time.time):
        self.vault = vault
        self.send = send
        self.clock = clock
        self.disconnect()

    def disconnect(self):
        self.account = ""
        self.client_id = ""
        self.product = ""
        self.access = ""
        self.refresh = ""
        self.scope = ""
        self.expires = 0
        self.verified_device = ""

    def _credentials(self, token):
        self.access = token.get("access_token", "")
        self.refresh = token.get("refresh_token") or self.refresh
        self.scope = token.get("scope", self.scope)
        if not self.access or not self.refresh or not isinstance(token.get("expires_in"), int):
            raise issue("auth")
        if not set(SCOPES).issubset(self.scope.split()):
            raise issue("permission")
        self.expires = self.clock() + token["expires_in"] - 30

    def _save(self):
        # Access tokens stay in process memory. Only the refresh secret is needed after a restart.
        self.vault.write(
            self.id,
            {"client_id": self.client_id, "scope": self.scope, "refresh_token": self.refresh},
        )

    def _renew(self):
        if self.access and self.clock() < self.expires:
            return
        if not self.refresh:
            saved = self.vault.read(self.id)
            self.client_id = saved.get("client_id", "")
            self.refresh = saved.get("refresh_token", "")
            self.scope = saved.get("scope", "")
        if not self.refresh or not self.client_id:
            raise issue("auth")
        token = self.send(
            "POST",
            ACCOUNTS + "/api/token",
            data={
                "grant_type": "refresh_token",
                "refresh_token": self.refresh,
                "client_id": self.client_id,
            },
        )
        self._credentials(token)
        self._save()

    def _api(self, method, path, **kwargs):
        self._renew()
        try:
            return self.send(
                method, API + path, headers={"Authorization": "Bearer " + self.access}, **kwargs
            )
        except ByteError as exc:
            if exc.code == "auth":
                self.expires = 0
            # A failed write is never silently replayed.
            raise

    def _identity(self):
        info = self._api("GET", "/me")
        if not info.get("id"):
            raise issue("auth")
        self.account = "spotify:" + str(info["id"])
        self.product = info.get("product", "")

    def connect(self):
        self._renew()
        if not self.account:
            self._identity()

    def devices(self):
        data = self._api("GET", "/me/player/devices")
        return [
            Device(
                d["id"],
                clean(d.get("name")) or "Spotify",
                bool(d.get("is_active")),
                bool(d.get("supports_volume", d.get("volume_percent") is not None)),
                bool(d.get("is_restricted")),
                clean(d.get("type")),
            )
            for d in data.get("devices", [])
            if d.get("id")
        ]

    def capabilities(self, device):
        if not device.active or device.restricted:
            return frozenset()
        if self.product and self.product != "premium":
            return frozenset({Op.STATE})
        ops = set(PLAYBACK)
        if device.volume:
            ops.add(Op.VOLUME)
        if self.verified_device and device.id == self.verified_device:
            ops.add(Op.PLAY)
        return frozenset(ops)

    def state(self, device, *, details=False):
        data = self._api("GET", "/me/player")
        d = data.get("device") or {}
        if not d.get("id") or not d.get("is_active", True):
            raise issue("device")
        if d["id"] != device:
            raise issue("device_changed")
        track = data.get("item") or {}
        artists = ", ".join(clean(x.get("name")) for x in track.get("artists") or [])
        volume = d.get("volume_percent")
        return State(
            device,
            not data.get("is_playing", False),
            clean(track.get("id")),
            clean(track.get("name")),
            artists,
            data.get("progress_ms"),
            volume / 100 if isinstance(volume, int) else None,
            clean((data.get("context") or {}).get("uri")),
        )

    def _send_player(self, device, path, method="PUT", **kwargs):
        if not device:
            raise issue("device")
        if self.product and self.product != "premium":
            raise issue("premium")
        params = kwargs.pop("params", {})
        self._api(method, "/me/player/" + path, params={**params, "device_id": device}, **kwargs)

    def pause(self, device):
        self._send_player(device, "pause")

    def resume(self, device):
        self._send_player(device, "play")

    def next(self, device):
        self._send_player(device, "next", "POST")

    def previous(self, device):
        self._send_player(device, "previous", "POST")

    def set_volume(self, device, volume):
        if not 0 <= volume <= 1:
            raise issue("content")
        self._send_player(device, "volume", params={"volume_percent": round(volume * 100)})

    def play_context(self, device, item_id):
        if self.verified_device != device:
            raise issue("link")
        self.test_context(device, item_id)

    def test_context(self, device, item_id):
        if not item_id.startswith("spotify:playlist:"):
            raise issue("content")
        link_for("spotify", item_id)
        self._send_player(device, "play", json={"context_uri": item_id})

    def _items(self, kind, data):
        result = []
        for obj in data.get("items") or []:
            if not isinstance(obj, dict) or not obj.get("id"):
                continue
            author = (obj.get("owner") or {}).get("display_name") or ", ".join(
                clean(x.get("name")) for x in obj.get("artists") or []
            )
            info = obj.get("tracks") or obj.get("items") or {}
            count = info.get("total") if isinstance(info, dict) else None
            result.append(
                Item(
                    self.id,
                    self.account,
                    f"spotify:{kind}:{obj['id']}",
                    clean(obj.get("name")),
                    clean(author),
                    count,
                )
            )
        return result

    def search(self, query, kind):
        data = self._api("GET", "/search", params={"q": query, "type": kind, "limit": 10})
        return self._items(kind, data.get(kind + "s") or {})

    def playlists(self):
        return self._items("playlist", self._api("GET", "/me/playlists", params={"limit": 50}))
